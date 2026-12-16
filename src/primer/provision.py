"""The provisioning state machine and every safety decision.

An arm record moves through these phases:

    armed      `primer arm` created it; nothing has happened yet
    booting    the machine network-booted, was identified and received a
               one-time installer token
    installing the installer re-verified the identity from inside Linux;
               it may now modify storage

Success deletes the arm record and writes a provisioned record. Any
failure, identity mismatch or interruption either deletes the arm record or
leaves it in a phase from which no new installation can start. Every
function raises Refused instead of guessing.
"""

from __future__ import annotations

import hmac
import secrets
from datetime import timedelta

from . import Error
from .config import Config, Machine, normalize_mac, normalize_uuid
from .state import State, now, parse_time, timestamp


class Refused(Error):
    """The request must not lead to an installation. str() is the reason."""


def expired(arm: dict) -> bool:
    """Return whether the arm record ARM has expired."""
    return now() >= parse_time(arm["expires_at"])


def arm(
    config: Config, state: State, name: str, ttl_minutes: int, reinstall: bool
) -> dict:
    """Authorize machine NAME to be installed for TTL_MINUTES; return the record."""
    machine = config.machine(name)
    with state.locked():
        done = state.read_provisioned(name)
        if done and not reinstall:
            raise Refused(
                f"{name} was already provisioned at {done.get('completed_at')}; "
                f"to erase it again, run `primer arm {name} --reinstall`"
            )
        record = {
            "machine": name,
            "uuid": machine.uuid,
            "hostname": machine.hostname,
            "profile": machine.profile,
            "fingerprint": config.fingerprint(machine),
            "phase": "armed",
            "armed_at": timestamp(),
            "expires_at": timestamp(now() + timedelta(minutes=ttl_minutes)),
            "reinstall": reinstall,
        }
        state.write_arm(name, record)
        state.event("armed", name, expires_at=record["expires_at"], reinstall=reinstall)
    return record


def disarm(state: State, name: str) -> bool:
    """Withdraw the authorization of NAME; return whether it was armed."""
    with state.locked():
        removed = state.remove_arm(name)
        if removed:
            state.event("disarmed", name)
    return removed


def _unchanged(config: Config, name: str, arm: dict) -> Machine:
    """Return the configured machine of an arm record, if unchanged since armed."""
    machine = config.machines.get(name)
    if machine is None:
        raise Refused(f"{name} is no longer in the configuration")
    if arm.get("fingerprint") != config.fingerprint(machine):
        raise Refused(
            f"configuration of {name} changed after it was armed; "
            "review the change, then arm it again"
        )
    return machine


def identify(config: Config, uuid: str, mac: str) -> Machine:
    """Map a booting machine's (UUID, boot MAC) to exactly one configured machine."""
    uuid_n, mac_n = normalize_uuid(uuid), normalize_mac(mac)
    if uuid_n is None or mac_n is None:
        raise Refused(f"no usable identity (uuid={uuid!r} mac={mac!r})")
    candidates = [m for m in config.machines.values() if m.uuid == uuid_n]
    if not candidates:
        raise Refused(f"unknown machine uuid={uuid_n} mac={mac_n}")
    matching = [m for m in candidates if not m.macs or mac_n in m.macs]
    if not matching:
        names = ", ".join(m.name for m in candidates)
        raise Refused(
            f"uuid={uuid_n} belongs to {names} but boot MAC {mac_n} is not listed"
        )
    if len(matching) > 1:
        raise Refused(f"uuid={uuid_n} mac={mac_n} matches several machines")
    return matching[0]


def authorize_boot(
    config: Config, state: State, uuid: str, mac: str, client: str
) -> tuple[Machine, str]:
    """Decide what iPXE does when it asks; return (machine, installer token)."""
    machine = identify(config, uuid, mac)
    with state.locked():
        arm = state.read_arm(machine.name)
        if arm is None:
            raise Refused(f"{machine.name} is not armed")
        _unchanged(config, machine.name, arm)
        if expired(arm):
            state.remove_arm(machine.name)
            state.event("expired", machine.name)
            raise Refused(
                f"authorization for {machine.name} expired at {arm['expires_at']}"
            )
        if arm["phase"] not in ("armed", "booting"):
            # The machine rebooted while (or after) its disk was being written.
            # We cannot know what state it is in, so do not start over.
            raise Refused(
                f"{machine.name} is in phase {arm['phase']!r}: an installation already "
                "started; inspect the machine, then arm it again"
            )
        if state.read_provisioned(machine.name) and not arm.get("reinstall"):
            raise Refused(
                f"{machine.name} is already provisioned and the arm is not a reinstall"
            )
        token = secrets.token_urlsafe(24)
        arm.update(
            phase="booting",
            token=token,
            boot_mac=normalize_mac(mac),
            boot_client=client,
            booted_at=timestamp(),
        )
        state.write_arm(machine.name, arm)
        state.event("boot_authorized", machine.name, client=client, mac=arm["boot_mac"])
    return machine, token


def _by_token(state: State, token: str) -> tuple[str, dict]:
    for name, arm in state.all_arms().items():
        stored = arm.get("token")
        if stored and hmac.compare_digest(stored.encode(), token.encode()):
            return name, arm
    raise Refused("unknown or revoked installer token")


def session(config: Config, state: State, token: str) -> Machine:
    """Look up the machine for an installer-script download (no state change)."""
    with state.locked():
        name, arm = _by_token(state, token)
        machine = _unchanged(config, name, arm)
        if arm["phase"] != "booting":
            raise Refused(f"{name} is in phase {arm['phase']!r}, not 'booting'")
        return machine


def verify(
    config: Config,
    state: State,
    token: str,
    uuid: str,
    macs: str,
    disk: str,
    client: str,
) -> Machine:
    """Second, independent identity check from inside the installer.

    Values come from the running Linux kernel (/sys/class/dmi, /sys/class/net)
    rather than from firmware/iPXE. Success is the only path to 'installing'
    and can happen once per token. A mismatch revokes the authorization.
    """
    with state.locked():
        name, arm = _by_token(state, token)

        def revoke(reason: str) -> Refused:
            state.remove_arm(name)
            state.event("verify_refused", name, reason=reason, client=client)
            return Refused(reason)

        if arm["phase"] != "booting":
            raise revoke(f"installer token already used (phase {arm['phase']!r})")
        try:
            machine = _unchanged(config, name, arm)
        except Refused as e:
            raise revoke(str(e)) from None
        if expired(arm):
            raise revoke(f"authorization expired at {arm['expires_at']}")
        if normalize_uuid(uuid) != machine.uuid:
            raise revoke(f"installer reports uuid {uuid!r}, expected {machine.uuid}")
        reported = {mac for m in macs.split(",") if (mac := normalize_mac(m))}
        if arm["boot_mac"] not in reported:
            raise revoke(
                f"boot MAC {arm['boot_mac']} not among installer's NICs {sorted(reported)}"
            )
        arm.update(
            phase="installing",
            verified_at=timestamp(),
            disk=disk,
            install_client=client,
        )
        state.write_arm(name, arm)
        state.event("install_started", name, disk=disk, client=client)
    return machine


def complete(state: State, token: str, client: str) -> str:
    """Record the install of TOKEN as completed; return the machine name."""
    with state.locked():
        name, arm = _by_token(state, token)
        if arm["phase"] != "installing":
            raise Refused(f"{name} is in phase {arm['phase']!r}, not 'installing'")
        state.write_provisioned(
            name,
            {
                "machine": name,
                "uuid": arm["uuid"],
                "hostname": arm.get("hostname"),
                "profile": arm.get("profile"),
                "disk": arm.get("disk"),
                "address": client,
                "started_at": arm.get("verified_at"),
                "completed_at": timestamp(),
            },
        )
        state.remove_arm(name)
        state.event("install_completed", name, client=client)
    return name


def fail(state: State, token: str, reason: str, client: str) -> str:
    """Record the install of TOKEN as failed; return the machine name."""
    with state.locked():
        name, arm = _by_token(state, token)
        state.remove_arm(name)
        state.event(
            "install_failed", name, phase=arm["phase"], reason=reason, client=client
        )
    return name


def progress(state: State, token: str, message: str) -> str:
    """Log a progress message of the install of TOKEN; return the machine name."""
    with state.locked():
        name, _ = _by_token(state, token)
        state.event("progress", name, message=message)
    return name

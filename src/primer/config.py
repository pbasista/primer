"""Persistent, human-edited configuration (primer.toml).

Validation is deliberately strict: unknown keys, duplicate identities and
unstable disk names are errors, because this file decides which disk gets
erased.
"""

from __future__ import annotations

import hashlib
import json
import re
import tomllib
from dataclasses import asdict, dataclass
from pathlib import Path
from types import ModuleType

from . import Error, distros, paths


class ConfigError(Error):
    """An invalid or missing configuration."""

    pass


UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
MAC_RE = re.compile(r"^[0-9a-f]{2}(:[0-9a-f]{2}){5}$")
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
HOSTNAME_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")
DISK_RE = re.compile(r"^/dev/disk/by-(id|path)/[^/\s]+$")
MAX_PORT = 65535

# Values some firmware ships instead of a real per-machine UUID. They are not
# identities, so such machines must additionally be pinned by MAC address.
PLACEHOLDER_UUIDS = frozenset(
    {
        "00000000-0000-0000-0000-000000000000",
        "ffffffff-ffff-ffff-ffff-ffffffffffff",
        "03000200-0400-0500-0006-000700080009",
    }
)


def normalize_uuid(value: str) -> str | None:
    """Return VALUE as a lowercase UUID, or None if it is not one."""
    value = value.strip().lower()
    return value if UUID_RE.match(value) else None


def normalize_mac(value: str) -> str | None:
    """Return VALUE as a lowercase colon-separated MAC address, or None."""
    value = value.strip().lower().replace("-", ":")
    return value if MAC_RE.match(value) else None


@dataclass(frozen=True)
class Server:
    """The [server] section of the configuration."""

    interface: str
    address: str | None
    http_port: int
    state_dir: Path
    assets_dir: Path
    arm_ttl_minutes: int


@dataclass(frozen=True)
class Profile:
    """A named installation profile."""

    name: str
    distro: str
    settings: dict

    @property
    def distro_module(self) -> ModuleType:
        """Return the distro module of the profile's distro."""
        return distros.DISTROS[self.distro]


@dataclass(frozen=True)
class Machine:
    """A machine primer may install."""

    name: str
    uuid: str
    macs: tuple[str, ...]
    hostname: str
    profile: str
    disk: str


@dataclass(frozen=True)
class Config:
    """A loaded and validated configuration."""

    path: Path
    server: Server
    profiles: dict[str, Profile]
    machines: dict[str, Machine]

    def machine(self, name: str) -> Machine:
        """Return the machine named NAME, or raise ConfigError."""
        try:
            return self.machines[name]
        except KeyError:
            raise ConfigError(f"no machine named {name!r} in {self.path}") from None

    def fingerprint(self, machine: Machine) -> str:
        """Hash of everything that determines what an install does.

        Stored when a machine is armed; installation is refused if the
        configuration changed in between.
        """
        profile = self.profiles[machine.profile]
        blob = json.dumps(
            {"machine": asdict(machine), "profile": asdict(profile)}, sort_keys=True
        )
        return hashlib.sha256(blob.encode()).hexdigest()


def load(path: Path) -> Config:
    """Read and validate the configuration file at PATH."""
    path = Path(path)
    try:
        data = tomllib.loads(path.read_text())
    except FileNotFoundError:
        raise ConfigError(f"configuration file {path} not found") from None
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{path}: {e}") from None

    unknown = set(data) - {"server", "profiles", "machines"}
    if unknown:
        raise ConfigError(f"{path}: unknown section(s): {', '.join(sorted(unknown))}")

    server = _server(data.get("server", {}), path.resolve().parent)
    profiles = {
        name: _profile(name, table) for name, table in data.get("profiles", {}).items()
    }
    machines: dict[str, Machine] = {}
    for name, table in data.get("machines", {}).items():
        machine = _machine(name, table, profiles)
        _check_unique(machine, machines.values())
        machines[name] = machine
    return Config(path=path, server=server, profiles=profiles, machines=machines)


def _take(table: dict, where: str, required: dict, optional: dict) -> dict:
    """Check keys/types of a TOML table; return values with defaults applied."""
    if not isinstance(table, dict):
        raise ConfigError(f"{where}: must be a table")
    unknown = set(table) - set(required) - set(optional)
    if unknown:
        raise ConfigError(f"{where}: unknown key(s): {', '.join(sorted(unknown))}")
    result = {}
    for key, kind in required.items():
        if key not in table:
            raise ConfigError(f"{where}: missing required key {key!r}")
        if not isinstance(table[key], kind):
            raise ConfigError(f"{where}: {key!r} has the wrong type")
        result[key] = table[key]
    for key, (kind, default) in optional.items():
        value = table.get(key, default)
        if value is not None and not isinstance(value, kind):
            raise ConfigError(f"{where}: {key!r} has the wrong type")
        result[key] = value
    return result


def _server(table: dict, base: Path) -> Server:
    s = _take(
        table,
        "[server]",
        {"interface": str},
        {
            "address": (str, None),
            "http_port": (int, 8080),
            "state_dir": (str, None),
            "assets_dir": (str, None),
            "arm_ttl_minutes": (int, 60),
        },
    )
    if not 0 < s["http_port"] <= MAX_PORT:
        raise ConfigError("[server]: http_port out of range")
    if not 0 < s["arm_ttl_minutes"] <= 24 * 60:
        raise ConfigError("[server]: arm_ttl_minutes must be between 1 and 1440")
    return Server(
        interface=s["interface"],
        address=s["address"],
        http_port=s["http_port"],
        state_dir=(
            paths.expand(s["state_dir"], base)
            if s["state_dir"]
            else paths.default_state_dir()
        ),
        assets_dir=(
            paths.expand(s["assets_dir"], base)
            if s["assets_dir"]
            else paths.default_assets_dir()
        ),
        arm_ttl_minutes=s["arm_ttl_minutes"],
    )


def _profile(name: str, table: dict) -> Profile:
    where = f"[profiles.{name}]"
    if not isinstance(table, dict) or not isinstance(table.get("distro"), str):
        raise ConfigError(f"{where}: must be a table with a 'distro' string")
    settings = dict(table)
    distro_name = settings.pop("distro")
    distro = distros.DISTROS.get(distro_name)
    if distro is None:
        raise ConfigError(f"{where}: unsupported distro {distro_name!r}")
    settings = _take(settings, where, {}, distro.PROFILE_SETTINGS)
    try:
        settings = distro.validate_profile(settings)
    except ValueError as e:
        raise ConfigError(f"{where}: {e}") from None
    return Profile(name=name, distro=distro_name, settings=settings)


def _machine(name: str, table: dict, profiles: dict[str, Profile]) -> Machine:
    where = f"[machines.{name}]"
    if not NAME_RE.match(name):
        raise ConfigError(f"{where}: machine names must match {NAME_RE.pattern}")
    m = _take(
        table,
        where,
        {"uuid": str, "profile": str, "disk": str},
        {"mac": (list, []), "hostname": (str, name)},
    )
    uuid = normalize_uuid(m["uuid"])
    if uuid is None:
        raise ConfigError(f"{where}: invalid uuid {m['uuid']!r}")
    macs = []
    for raw in m["mac"]:
        mac = normalize_mac(raw) if isinstance(raw, str) else None
        if mac is None:
            raise ConfigError(f"{where}: invalid MAC address {raw!r}")
        macs.append(mac)
    if uuid in PLACEHOLDER_UUIDS and not macs:
        raise ConfigError(
            f"{where}: uuid {uuid} is a firmware placeholder shared by many "
            "machines; list the machine's MAC address(es) under 'mac' as well"
        )
    if m["profile"] not in profiles:
        raise ConfigError(f"{where}: unknown profile {m['profile']!r}")
    if not HOSTNAME_RE.match(m["hostname"]):
        raise ConfigError(f"{where}: invalid hostname {m['hostname']!r}")
    if m["disk"] != "auto" and not DISK_RE.match(m["disk"]):
        raise ConfigError(
            f"{where}: disk must be a stable /dev/disk/by-id/... or "
            '/dev/disk/by-path/... name, or "auto" (exactly one internal disk); '
            "kernel names like /dev/sda can change between boots"
        )
    return Machine(
        name=name,
        uuid=uuid,
        macs=tuple(macs),
        hostname=m["hostname"],
        profile=m["profile"],
        disk=m["disk"],
    )


def _check_unique(machine: Machine, others) -> None:
    where = f"[machines.{machine.name}]"
    for other in others:
        # Machines sharing a placeholder UUID are told apart by their MACs.
        if machine.uuid == other.uuid and machine.uuid not in PLACEHOLDER_UUIDS:
            raise ConfigError(f"{where}: uuid already used by machine {other.name!r}")
        shared = set(machine.macs) & set(other.macs)
        if shared:
            raise ConfigError(
                f"{where}: MAC {min(shared)} already used by machine {other.name!r}"
            )

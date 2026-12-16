import json
from pathlib import Path

import pytest

from primer import config, provision
from primer.state import State, StateError

UUID = "11111111-2222-4333-8444-555555555555"
OTHER_UUID = "99999999-2222-3333-4444-555555555555"
MAC = "02:00:00:00:00:01"
PLACEHOLDER = "03000200-0400-0500-0006-000700080009"

CONFIG = f"""
[server]
interface = "eth0"

[profiles.p]
distro = "arch"
ssh_authorized_keys = ["ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExample admin@x"]

[machines.web1]
uuid = "{UUID.upper()}"
mac = ["{MAC.replace(":", "-")}"]
profile = "p"
disk = "auto"

[machines.nomac]
uuid = "11111111-2222-3333-4444-555555555555"
profile = "p"
disk = "/dev/disk/by-id/ata-DISK"

[machines.cheap1]
uuid = "{PLACEHOLDER}"
mac = ["aa:aa:aa:aa:aa:01"]
profile = "p"
disk = "auto"

[machines.cheap2]
uuid = "{PLACEHOLDER}"
mac = ["aa:aa:aa:aa:aa:02"]
profile = "p"
disk = "auto"
"""


def present(record: dict | None) -> dict:
    assert record is not None, "state record is missing"
    return record


class Env:
    """A configuration file and state directory in a temporary directory."""

    def __init__(self, directory: Path):
        self.path = directory / "primer.toml"
        self.state = State(directory / "state")
        self.write_config(CONFIG)

    def write_config(self, text: str) -> None:
        self.path.write_text(text)
        self.cfg = config.load(self.path)

    def arm(self, name="web1", ttl=60, reinstall=False):
        return provision.arm(self.cfg, self.state, name, ttl, reinstall)

    def boot(self, uuid=UUID, mac=MAC):
        return provision.authorize_boot(self.cfg, self.state, uuid, mac, "10.0.0.5")

    def verify(self, token, uuid=UUID, macs=f"{MAC},02:00:00:00:00:03"):
        return provision.verify(
            self.cfg, self.state, token, uuid, macs, "/dev/nvme0n1", "10.0.0.5"
        )

    def install(self) -> str:
        """Arm web1, boot it and pass verification; returns the session token."""
        self.arm()
        _, token = self.boot()
        self.verify(token)
        return token


@pytest.fixture
def env(tmp_path: Path) -> Env:
    return Env(tmp_path)


# Configuration validation


@pytest.mark.parametrize(
    "text",
    [
        pytest.param(
            CONFIG.replace("11111111-2222-3333-4444-555555555555", UUID),
            id="duplicate uuid",
        ),
        pytest.param(
            CONFIG.replace('mac = ["aa:aa:aa:aa:aa:02"]', ""),
            id="placeholder uuid without mac",
        ),
        pytest.param(
            CONFIG.replace("aa:aa:aa:aa:aa:02", "aa:aa:aa:aa:aa:01"),
            id="duplicate mac",
        ),
        pytest.param(
            CONFIG.replace("/dev/disk/by-id/ata-DISK", "/dev/sda"),
            id="kernel disk name",
        ),
        pytest.param(
            CONFIG.replace(
                'profile = "p"\ndisk = "auto"',
                'profile = "p"\ndisk = "auto"\nwipe = true',
                1,
            ),
            id="unknown key",
        ),
        pytest.param(
            CONFIG.replace(
                'ssh_authorized_keys = ["ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExample admin@x"]',
                "",
            ),
            id="no ssh key",
        ),
        pytest.param(
            CONFIG.replace('profile = "p"', 'profile = "q"', 1),
            id="unknown profile",
        ),
        pytest.param(
            CONFIG.replace('distro = "arch"', 'distro = "arch"\nuser = "admin"'),
            id="user without ssh key",
        ),
        pytest.param(
            CONFIG.replace(
                'distro = "arch"',
                'distro = "arch"\nuser = "root"\nuser_ssh_authorized_keys = '
                '["ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExample admin@x"]',
            ),
            id="root as regular user",
        ),
        pytest.param(
            CONFIG.replace('distro = "arch"', 'distro = "arch"\nuser_sudo = true'),
            id="user setting without user",
        ),
    ],
)
def test_config_rejects_ambiguous_or_unsafe_definitions(tmp_path: Path, text: str):
    path = tmp_path / "primer.toml"
    path.write_text(text)
    with pytest.raises(config.ConfigError):
        config.load(path)


def test_config_normalizes_identities(env: Env):
    assert env.cfg.machines["web1"].uuid == UUID
    assert env.cfg.machines["web1"].macs == (MAC,)


# Identification


@pytest.mark.parametrize(
    ("uuid", "mac"),
    [
        pytest.param(OTHER_UUID, MAC, id="unknown uuid"),
        pytest.param(UUID, "02:00:00:00:00:02", id="known uuid, wrong NIC"),
        pytest.param("", MAC, id="no SMBIOS uuid"),
        pytest.param(UUID, "garbage", id="invalid mac"),
    ],
)
def test_unknown_and_mismatched_machines_are_refused(env: Env, uuid: str, mac: str):
    env.arm()
    with pytest.raises(provision.Refused):
        env.boot(uuid, mac)
    assert present(env.state.read_arm("web1"))["phase"] == "armed"


def test_placeholder_uuid_is_resolved_by_mac(env: Env):
    env.arm("cheap2")
    with pytest.raises(provision.Refused):
        env.boot(PLACEHOLDER, "aa:aa:aa:aa:aa:01")  # cheap1: not armed
    machine, _ = env.boot(PLACEHOLDER, "aa-aa-aa-aa-aa-02")
    assert machine.name == "cheap2"


def test_machine_without_configured_mac_accepts_any_boot_nic(env: Env):
    env.arm("nomac")
    machine, _ = env.boot("11111111-2222-3333-4444-555555555555", "de:ad:be:ef:00:01")
    assert machine.name == "nomac"


# Authorization


def test_known_machine_is_not_installed_unless_armed(env: Env):
    with pytest.raises(provision.Refused, match="not armed"):
        env.boot()


def test_expired_arm_is_refused_and_removed(env: Env):
    env.arm(ttl=60)
    arm = present(env.state.read_arm("web1"))
    arm["expires_at"] = "2000-01-01T00:00:00+00:00"
    env.state.write_arm("web1", arm)
    with pytest.raises(provision.Refused, match="expired"):
        env.boot()
    assert env.state.read_arm("web1") is None


def test_config_change_after_arming_is_refused(env: Env):
    env.arm()
    env.write_config(
        CONFIG.replace('disk = "auto"', 'disk = "/dev/disk/by-id/ata-OTHER"', 1)
    )
    with pytest.raises(provision.Refused, match="changed after it was armed"):
        env.boot()


def test_disarm_revokes(env: Env):
    env.arm()
    assert provision.disarm(env.state, "web1")
    with pytest.raises(provision.Refused):
        env.boot()


def test_corrupt_state_is_refused(env: Env):
    env.arm()
    (env.state.arms / "web1.json").write_text("{not json")
    with pytest.raises(StateError):
        env.boot()


# Lifecycle


def test_successful_install_revokes_authorization(env: Env):
    env.arm()
    _, token = env.boot()
    assert provision.session(env.cfg, env.state, token).name == "web1"
    env.verify(token)
    assert provision.complete(env.state, token, "10.0.0.5") == "web1"

    assert env.state.read_arm("web1") is None
    assert present(env.state.read_provisioned("web1"))["address"] == "10.0.0.5"
    with pytest.raises(provision.Refused, match="not armed"):
        env.boot()
    with pytest.raises(provision.Refused):
        provision.complete(env.state, token, "10.0.0.5")


def test_provisioned_machine_needs_explicit_reinstall(env: Env):
    provision.complete(env.state, env.install(), "10.0.0.5")
    with pytest.raises(provision.Refused, match="--reinstall"):
        env.arm()
    env.arm(reinstall=True)
    env.boot()


def test_reboot_before_verification_gets_fresh_token(env: Env):
    env.arm()
    _, first = env.boot()
    _, second = env.boot()
    with pytest.raises(provision.Refused):
        env.verify(first)
    env.verify(second)


def test_verification_is_one_shot(env: Env):
    token = env.install()
    with pytest.raises(provision.Refused):
        env.verify(token)
    assert env.state.read_arm("web1") is None, "a replayed verify revokes the arm"


@pytest.mark.parametrize(
    "mismatch",
    [
        pytest.param({"uuid": OTHER_UUID}, id="uuid"),
        # The boot NIC is missing from the running system.
        pytest.param({"macs": "02:00:00:00:00:03"}, id="boot nic"),
    ],
)
def test_identity_mismatch_in_installer_revokes(env: Env, mismatch: dict):
    env.arm()
    _, token = env.boot()
    with pytest.raises(provision.Refused):
        env.verify(token, **mismatch)
    assert env.state.read_arm("web1") is None
    with pytest.raises(provision.Refused):
        provision.session(env.cfg, env.state, token)


def test_reboot_during_installation_does_not_restart_it(env: Env):
    env.install()
    with pytest.raises(provision.Refused, match="already started"):
        env.boot()
    assert present(env.state.read_arm("web1"))["phase"] == "installing"


def test_failure_revokes(env: Env):
    provision.fail(env.state, env.install(), "pacstrap failed", "10.0.0.5")
    assert env.state.read_arm("web1") is None
    assert env.state.read_provisioned("web1") is None
    with pytest.raises(provision.Refused):
        env.boot()


def test_events_are_logged(env: Env):
    provision.complete(env.state, env.install(), "10.0.0.5")
    lines = env.state.events_file.read_text().splitlines()
    assert [json.loads(line)["event"] for line in lines] == [
        "armed",
        "boot_authorized",
        "install_started",
        "install_completed",
    ]

import dataclasses
import json
import os
import tomllib
from pathlib import Path

import pytest

from primer import config, initconf
from primer.initconf import Choice, Host, Interface

ED25519 = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIEd25519Key me@laptop"
RSA = "ssh-rsa AAAAB3NzaC1yc2EAAAADAQABAAABgQRsaKey me@laptop"
AGENT = (
    "sk-ssh-ed25519@openssh.com AAAAGnNrLXNzaC1lZDI1NTE5QG9wZW5zc2guY29tAgentKey token"
)
MIRROR = "https://mirror.example.org/archlinux/$repo/os/$arch"


def host(**changes) -> Host:
    detected = Host(
        interfaces=[
            Interface("eth0", ("192.168.1.10/24", "192.168.1.11/24"), True),
            Interface("wlan0", ("10.0.0.7/24",), False),
        ],
        timezones=[Choice("Europe/Berlin", "/etc/localtime")],
        locales=[
            Choice("de_DE.UTF-8", "LANG in /etc/locale.conf"),
            Choice("en_US.UTF-8", "$LANG"),
        ],
        keymaps=[Choice("de-latin1", "KEYMAP in /etc/vconsole.conf")],
        ssh_keys=[
            Choice(ED25519, "~/.ssh/id_ed25519.pub"),
            Choice(AGENT, "ssh-agent"),
        ],
        mirrors=[Choice(MIRROR, "/etc/pacman.d/mirrorlist")],
        user="alice",
    )
    return dataclasses.replace(detected, **changes)


def load(tmp_path: Path, text: str) -> config.Config:
    path = tmp_path / "primer.toml"
    path.write_text(text)
    return config.load(path)


# Rendering


def test_first_alternative_is_active_and_the_others_are_commented_out(tmp_path):
    text = initconf.render(host())
    cfg = load(tmp_path, text)
    assert cfg.server.interface == "eth0"
    assert cfg.server.address == "192.168.1.10"
    settings = cfg.profiles["arch-server"].settings
    assert settings["timezone"] == "Europe/Berlin"
    assert settings["locale"] == "de_DE.UTF-8"
    assert settings["keymap"] == "de-latin1"
    assert settings["ssh_authorized_keys"] == [ED25519]
    assert settings["mirror"] == MIRROR
    assert cfg.machines == {}
    for alternative in (
        '# address = "192.168.1.11"',
        '# interface = "wlan0"',
        '# locale = "en_US.UTF-8"',
        f'# "{AGENT}",',
    ):
        assert alternative in text
    # A short key is not padded to the length of a longer one.
    assert f'\n    "{ED25519}",  # ~/.ssh/id_ed25519.pub\n' in text


def test_commented_alternative_interface_can_be_chosen(tmp_path):
    text = initconf.render(host())
    chosen = (
        text.replace('interface = "eth0"', '# interface = "eth0"')
        .replace('address = "192.168.1.10"', '# address = "192.168.1.10"')
        .replace('# interface = "wlan0"', 'interface = "wlan0"')
    )
    cfg = load(tmp_path, chosen)
    assert (cfg.server.interface, cfg.server.address) == ("wlan0", None)


def test_single_address_interface_needs_no_address(tmp_path):
    only = [Interface("eth0", ("192.168.1.10/24",), True)]
    cfg = load(tmp_path, initconf.render(host(interfaces=only)))
    assert (cfg.server.interface, cfg.server.address) == ("eth0", None)


def test_defaults_apply_where_nothing_was_detected(tmp_path):
    cfg = load(
        tmp_path,
        initconf.render(host(timezones=[], locales=[], keymaps=[], mirrors=[])),
    )
    settings = cfg.profiles["arch-server"].settings
    assert (settings["timezone"], settings["locale"], settings["keymap"]) == (
        "UTC",
        "en_US.UTF-8",
        "us",
    )
    assert settings["mirror"] is None


def test_detected_default_stays_commented_out_and_defaults_are_named(tmp_path):
    timezones = [Choice("UTC", "/etc/localtime"), Choice("Europe/Berlin", "$TZ")]
    text = initconf.render(host(timezones=timezones))
    lines = text.splitlines()
    # The default stays commented out; every line names the default, so that
    # it is still known after the value is changed.
    utc = next(line for line in lines if 'timezone = "UTC"' in line)
    assert utc.startswith("# ") and 'default: "UTC"' in utc
    berlin = next(line for line in lines if 'timezone = "Europe/Berlin"' in line)
    assert berlin.startswith("# ") and 'default: "UTC"' in berlin
    fs = next(line for line in lines if 'filesystem = "btrfs"' in line)
    assert fs.startswith("# ") and 'default: "btrfs"' in fs
    settings = load(tmp_path, text).profiles["arch-server"].settings
    assert (settings["timezone"], settings["filesystem"]) == ("UTC", "btrfs")
    chosen = text.replace('# timezone = "Europe/Berlin"', 'timezone = "Europe/Berlin"')
    assert load(tmp_path, chosen).profiles["arch-server"].settings["timezone"] == (
        "Europe/Berlin"
    )


@pytest.mark.parametrize(
    ("missing", "error"),
    [
        pytest.param({"interfaces": []}, "interface", id="no interface"),
        pytest.param({"ssh_keys": []}, "ssh_authorized_keys", id="no ssh key"),
    ],
)
def test_missing_essentials_fail_the_check(tmp_path, missing, error):
    text = initconf.render(host(**missing))
    tomllib.loads(text)  # still well-formed, ready to be filled in
    with pytest.raises(config.ConfigError, match=error):
        load(tmp_path, text)


def test_commented_user_account_can_be_enabled(tmp_path):
    text = initconf.render(host())
    for commented in (
        '# user = "alice"',
        "# user_ssh_authorized_keys = [",
        f'#     "{ED25519}",',
        "# ]",
        "# user_sudo = true",
    ):
        assert commented in text
        text = text.replace(commented, commented.removeprefix("# "), 1)
    settings = load(tmp_path, text).profiles["arch-server"].settings
    assert settings["user"] == "alice"
    assert settings["user_ssh_authorized_keys"] == [ED25519]
    assert settings["user_sudo"] is True


def test_values_are_quoted_for_toml():
    key = 'ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIQuote say "hi" \\ there'
    text = initconf.render(host(ssh_keys=[Choice(key, "~/.ssh/odd.pub")]))
    profile = tomllib.loads(text)["profiles"]["arch-server"]
    assert profile["ssh_authorized_keys"] == [key]


# Detection


def link(name, *addrs, state="UP", flags=("BROADCAST", "UP"), scope="global"):
    return {
        "ifname": name,
        "operstate": state,
        "flags": list(flags),
        "addr_info": [
            {"family": "inet", "local": a, "prefixlen": 24, "scope": scope}
            for a in addrs
        ],
    }


def test_interfaces_with_default_route_come_first_and_unusable_ones_are_skipped():
    addrs = [
        link(
            "lo", "127.0.0.1", state="UNKNOWN", flags=("LOOPBACK", "UP"), scope="host"
        ),
        link("docker0", "172.17.0.1", state="DOWN"),
        link("br0", "192.168.1.10", "192.168.1.11"),
        link("wlan0", "10.0.0.7"),
        link("eth1"),  # no IPv4 address
        link("wg0", "10.9.0.1", state="UNKNOWN"),
    ]
    routes = [
        {"dst": "default", "dev": "wlan0", "metric": 600},
        {"dst": "default", "dev": "br0", "metric": 100},
    ]
    found = initconf.interfaces(json.dumps(addrs), json.dumps(routes))
    assert found == [
        Interface("br0", ("192.168.1.10/24", "192.168.1.11/24"), True),
        Interface("wlan0", ("10.0.0.7/24",), True),
        Interface("wg0", ("10.9.0.1/24",), False),
    ]


def test_interfaces_without_ip_output():
    assert initconf.interfaces("", "") == []


def test_ssh_keys_prefer_key_files_then_agent_then_authorized_keys(tmp_path):
    ssh = tmp_path / ".ssh"
    ssh.mkdir()
    (ssh / "id_rsa.pub").write_text(RSA + "\n")
    (ssh / "id_ed25519.pub").write_text(ED25519 + "\n")
    (ssh / "id_ed25519-cert.pub").write_text(
        "ssh-ed25519-cert-v01@openssh.com AAAAIHNzaC1lZDI1NTE5LWNlcnQ me@laptop\n"
    )
    (ssh / "authorized_keys").write_text(
        "# admins\n"
        f"{ED25519}\n"  # duplicate of the key file
        'from="10.0.0.0/8",no-pty ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOther ops\n'
    )
    found = initconf.ssh_keys(tmp_path, f"{AGENT}\n{RSA}\n")
    assert found == [
        Choice(ED25519, "~/.ssh/id_ed25519.pub"),
        Choice(RSA, "~/.ssh/id_rsa.pub"),
        Choice(AGENT, "ssh-agent"),
        Choice(
            "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOther ops", "~/.ssh/authorized_keys"
        ),
    ]


def test_system_settings_are_read_and_normalized(tmp_path):
    etc = tmp_path / "etc"
    (etc / "pacman.d").mkdir(parents=True)
    (etc / "default").mkdir()
    os.symlink("/usr/share/zoneinfo/posix/Europe/Berlin", etc / "localtime")
    (etc / "locale.conf").write_text('LANG="de_DE.utf8"\nLC_TIME=en_DK.UTF-8\n')
    (etc / "vconsole.conf").write_text("KEYMAP=de-latin1\n")
    (etc / "default" / "keyboard").write_text('XKBLAYOUT="gb,de"\n')
    (etc / "pacman.d" / "mirrorlist").write_text(
        f"#Server = https://off.example.org/$repo/os/$arch\nServer = {MIRROR}\n"
        "Server = http://mirror.archlinuxarm.org/$arch/$repo\n"
    )
    env = {"LANG": "C", "TZ": ":Europe/Berlin"}

    assert initconf.timezones(tmp_path, env) == [
        Choice("Europe/Berlin", "/etc/localtime")
    ]
    assert [c.value for c in initconf.locales(tmp_path, env)] == [
        "de_DE.UTF-8",
        "en_DK.UTF-8",
    ]
    assert [c.value for c in initconf.keymaps(tmp_path)] == ["de-latin1", "uk", "de"]
    assert [c.value for c in initconf.mirrors(tmp_path)] == [MIRROR]


def test_nothing_to_read(tmp_path):
    assert initconf.timezones(tmp_path, {}) == []
    assert initconf.locales(tmp_path, {}) == []
    assert initconf.keymaps(tmp_path) == []
    assert initconf.mirrors(tmp_path) == []
    assert initconf.ssh_keys(tmp_path, "") == []

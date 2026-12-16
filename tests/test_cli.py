import os
from pathlib import Path

import pytest

from primer import cli, config, initconf
from primer.initconf import Choice, Host, Interface
from primer.state import State


@pytest.fixture(autouse=True)
def fixed_host(monkeypatch):
    detected = Host(
        interfaces=[Interface("eth0", ("192.168.1.10/24",), True)],
        timezones=[],
        locales=[],
        keymaps=[],
        ssh_keys=[
            Choice("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExample me@x", "ssh-agent")
        ],
        mirrors=[],
        user="alice",
    )
    monkeypatch.setattr(initconf, "detect", lambda: detected)


def test_init_creates_a_valid_configuration(tmp_path: Path, capsys):
    path = tmp_path / "primer.toml"
    assert cli.main(["-c", str(path), "init"]) == 0
    assert config.load(path).server.interface == "eth0"
    assert "eth0 (192.168.1.10/24)" in capsys.readouterr().out


def test_init_never_overwrites_an_existing_file(tmp_path: Path, capsys):
    path = tmp_path / "primer.toml"
    path.write_text("# mine\n")
    assert cli.main(["-c", str(path), "init"]) == 1
    assert path.read_text() == "# mine\n"
    assert "already exists" in capsys.readouterr().err


def test_refuses_to_run_through_sudo(tmp_path: Path, monkeypatch, capsys):
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setenv("SUDO_USER", "alice")
    path = tmp_path / "primer.toml"
    assert cli.main(["-c", str(path), "init"]) == 2
    assert not path.exists()
    assert "not through sudo" in capsys.readouterr().err


INVENTORY_CONFIG = """
[server]
interface = "eth0"
state_dir = "state"

[profiles.arch-server]
distro = "arch"
ssh_authorized_keys = ["ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExample admin@x"]

[machines.web1]
uuid = "11111111-2222-4333-8444-555555555555"
profile = "arch-server"
disk = "auto"

[machines.yes]
uuid = "11111111-2222-3333-4444-555555555555"
profile = "arch-server"
disk = "auto"

[machines.spare]
uuid = "22222222-2222-3333-4444-555555555555"
profile = "arch-server"
disk = "auto"
"""


@pytest.fixture
def installed(tmp_path: Path) -> Path:
    """Configuration in which web1 and yes (a YAML boolean) are installed."""
    path = tmp_path / "primer.toml"
    path.write_text(INVENTORY_CONFIG)
    state = State(tmp_path / "state")
    with state.locked():
        state.write_provisioned("web1", {"address": "192.168.1.20"})
        state.write_provisioned("yes", {"address": None})
    return path


def test_inventory_is_yaml_by_default(installed: Path, capsys):
    assert cli.main(["-c", str(installed), "inventory"]) == 0
    assert capsys.readouterr().out == (
        "all:\n"
        "  children:\n"
        "    arch_server:\n"
        "      hosts:\n"
        "        web1:\n"
        '          ansible_host: "192.168.1.20"\n'
        "          ansible_user: root\n"
        '        "yes":\n'
        '          ansible_host: "yes"\n'
        "          ansible_user: root\n"
    )


def test_inventory_in_ini_format(installed: Path, capsys):
    assert cli.main(["-c", str(installed), "inventory", "--format", "ini"]) == 0
    assert capsys.readouterr().out == (
        "[arch_server]\n"
        "web1 ansible_host=192.168.1.20 ansible_user=root\n"
        "yes ansible_host=yes ansible_user=root\n"
        "\n"
    )

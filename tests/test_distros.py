from pathlib import Path

import pytest

from primer import assets, config
from primer.distros import fedora, live, nixos

KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExample admin@x"


def load(tmp_path: Path, profile: str) -> config.Config:
    path = tmp_path / "primer.toml"
    path.write_text(
        f"""
[server]
interface = "eth0"
assets_dir = "assets"

[profiles.p]
ssh_authorized_keys = ["{KEY}"]
{profile}

[machines.web1]
uuid = "11111111-2222-4333-8444-555555555555"
profile = "p"
disk = "auto"
"""
    )
    return config.load(path)


@pytest.mark.parametrize(
    "profile",
    [
        'distro = "debian"\nrelease = "trixie"\npackages = ["python3", "g++"]',
        'distro = "fedora"\nrelease = 44\npackages = ["@development-tools", "NetworkManager-tui"]',
        'distro = "nixos"\nrelease = "26.05"\npackages = ["python3Packages.requests"]',
    ],
    ids=["debian", "fedora", "nixos"],
)
def test_distro_profiles_are_accepted(tmp_path, profile):
    load(tmp_path, profile)


@pytest.mark.parametrize(
    "profile",
    [
        pytest.param('distro = "nixos"', id="nixos without release"),
        pytest.param('distro = "nixos"\nrelease = "unstable"', id="nixos release name"),
        pytest.param('distro = "fedora"\nrelease = true', id="fedora boolean release"),
        pytest.param('distro = "fedora"\nrelease = "44"', id="fedora release string"),
        pytest.param('distro = "debian"\nrelease = "13.1"', id="debian point release"),
        pytest.param(
            'distro = "debian"\npackages = ["NetworkManager"]', id="debian uppercase"
        ),
        pytest.param(
            'distro = "nixos"\nrelease = "26.05"\npackages = ["a b"]', id="nix"
        ),
        pytest.param('distro = "fedora"\nmirror = "https://x/"', id="fedora mirror"),
        pytest.param('distro = "debian"\nmirror = "ftp://x/debian"', id="ftp mirror"),
        pytest.param('distro = "arch"\nfilesystem = "zfs"', id="unsupported fs"),
    ],
)
def test_invalid_distro_settings_are_rejected(tmp_path, profile):
    with pytest.raises(config.ConfigError):
        load(tmp_path, profile)


@pytest.mark.parametrize(
    ("profile", "tools"),
    [
        ('distro = "arch"', "btrfs-progs"),
        ('distro = "debian"\nfilesystem = "xfs"', "xfsprogs"),
        ('distro = "fedora"\nfilesystem = "ext4"', "e2fsprogs"),
    ],
)
def test_the_root_file_system_tools_are_installed(tmp_path, profile, tools):
    cfg = load(
        tmp_path,
        profile + '\npackages = ["sudo"]\nuser = "admin"\n'
        f'user_ssh_authorized_keys = ["{KEY}"]\nuser_sudo = true',
    )
    profile_ = cfg.profiles["p"]
    packages = profile_.distro_module.installer_vars(
        cfg.machines["web1"], profile_.settings
    )["OS_PACKAGES"]
    assert tools in packages
    assert packages.count("sudo") == 1


def test_every_distro_needs_the_live_system_and_its_own_files(tmp_path):
    cfg = load(tmp_path, 'distro = "fedora"')
    missing = assets.missing(cfg)
    root = cfg.server.assets_dir
    assert root / live.DIRECTORY / live.ROOT_IMAGE in missing
    assert root / "fedora" / fedora.ROOTFS in missing
    assert not any(p.is_relative_to(root / "nixos") for p in missing)


@pytest.mark.parametrize(
    ("directory", "name", "served"),
    [
        ("arch", live.KERNEL, True),
        ("fedora", fedora.ROOTFS, True),
        ("nixos", nixos.NIX_TARBALL, True),
        ("debian", fedora.ROOTFS, False),
        ("fedora", "../primer.toml", False),
        ("ipxe", "snponly.efi", False),
    ],
)
def test_only_boot_files_are_served(directory, name, served):
    assert assets.served(directory, name) is served


@pytest.mark.parametrize(
    ("locale", "packages"),
    [
        ("de_DE.UTF-8", ["glibc-langpack-de"]),
        ("sr_RS@latin.UTF-8", ["glibc-langpack-sr"]),
        ("C.UTF-8", []),
    ],
)
def test_fedora_installs_the_language_pack_of_the_locale(locale, packages):
    assert fedora.langpack(locale) == packages


def test_nixos_configuration_quotes_profile_values(tmp_path):
    hostile = KEY + ' "${builtins.abort "x"}" \\'
    cfg = load(
        tmp_path,
        f'distro = "nixos"\nrelease = "26.05"\nuser = "admin"\n'
        f"user_ssh_authorized_keys = ['{hostile}']\nuser_sudo = true",
    )
    text = nixos.configuration(cfg.machines["web1"], cfg.profiles["p"].settings)
    escaped = KEY + r" \"\${builtins.abort \"x\"}\" \\"
    assert f'openssh.authorizedKeys.keys = [ "{escaped}" ];' in text
    assert 'users = [ "admin" ];' in text
    assert 'system.stateVersion = "26.05";' in text

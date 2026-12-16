"""Distribution-specific installation logic.

The network-provisioning side (identity, authorization, iPXE, dnsmasq) knows
nothing about any distribution. Every installation runs in the Arch Linux
live system (live.py); a distro module provides what differs:

    ASSETS                      files (relative to <assets_dir>/<distro>/) that
                                must exist before serving, in addition to the
                                live system; may be empty
    fetch_assets(dest, force)   download ASSETS into dest (only if ASSETS)
    PROFILE_SETTINGS            [profiles.*] keys: name -> (type, default),
                                common.SETTINGS and the distro's own
    validate_profile(settings)  check the values; return them normalized
                                (raise ValueError)
    installer_vars(machine, settings)
                                shell variables for the installer
    INSTALLER                   path of the bash file defining distro_install()

The installer script is common.sh and system.sh from ../installer/, then
INSTALLER; distro_install() builds on the helpers in system.sh.
"""

from types import ModuleType

from . import arch, debian, fedora, nixos

DISTROS: dict[str, ModuleType] = {
    "arch": arch,
    "debian": debian,
    "fedora": fedora,
    "nixos": nixos,
}

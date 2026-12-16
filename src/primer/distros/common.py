"""Profile settings that every distribution shares, and their validation.

Each distro module extends SETTINGS with its own keys and validates the
package names with its own pattern; everything else -- root file system,
time zone, locale, keyboard, SSH keys and the optional regular account --
means the same on every distribution.
"""

from __future__ import annotations

import re
from typing import Any

# [profiles.*] settings: name -> (type, default).
SETTINGS: dict[str, tuple[type, Any]] = {
    "filesystem": (str, "btrfs"),
    "timezone": (str, "UTC"),
    "locale": (str, "en_US.UTF-8"),
    "keymap": (str, "us"),
    "packages": (list, []),
    "ssh_authorized_keys": (list, []),
    "user": (str, None),
    "user_ssh_authorized_keys": (list, []),
    "user_sudo": (bool, False),
}

# Root file system -> the package of its tools, which has this name on Arch
# Linux, Debian and Fedora alike (NixOS adds them by itself).
FILESYSTEMS = {"btrfs": "btrfs-progs", "ext4": "e2fsprogs", "xfs": "xfsprogs"}

TIMEZONE_RE = re.compile(r"^[A-Za-z0-9_+-]+(/[A-Za-z0-9_+-]+)*$")
LOCALE_RE = re.compile(r"^[A-Za-z_]+(@[a-z]+)?\.[A-Za-z0-9-]+$")
KEYMAP_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
SSH_KEY_RE = re.compile(r"^(ssh-|ecdsa-|sk-)[a-z0-9@.-]+ [A-Za-z0-9+/=]+( [^\n\r]*)?$")
MIRROR_RE = re.compile(r"^https?://\S+$")
USER_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")


def validate(settings: dict, package_re: re.Pattern[str]) -> dict:
    """Check the shared settings of a profile; return them normalized.

    The types and defaults are already applied. Raises ValueError.
    """
    if settings["filesystem"] not in FILESYSTEMS:
        raise ValueError(
            f"invalid filesystem {settings['filesystem']!r}; use one of "
            + ", ".join(FILESYSTEMS)
        )
    for key, pattern in (
        ("timezone", TIMEZONE_RE),
        ("locale", LOCALE_RE),
        ("keymap", KEYMAP_RE),
    ):
        if not pattern.match(settings[key]):
            raise ValueError(f"invalid {key} {settings[key]!r}")
    if not all(
        isinstance(p, str) and package_re.match(p) for p in settings["packages"]
    ):
        raise ValueError("'packages' must be a list of package names")
    keys = _ssh_keys(settings["ssh_authorized_keys"], "ssh_authorized_keys", "root")
    user = settings["user"]
    if user is None:
        if settings["user_ssh_authorized_keys"] or settings["user_sudo"]:
            raise ValueError(
                "'user_ssh_authorized_keys' and 'user_sudo' require 'user'"
            )
        user_keys = []
    else:
        if not USER_RE.match(user) or user == "root":
            raise ValueError(f"invalid user name {user!r}")
        user_keys = _ssh_keys(
            settings["user_ssh_authorized_keys"], "user_ssh_authorized_keys", user
        )
    return {
        **settings,
        "ssh_authorized_keys": keys,
        "user_ssh_authorized_keys": user_keys,
    }


def _ssh_keys(keys: list, key: str, account: str) -> list[str]:
    if not keys:
        raise ValueError(
            f"'{key}' must list at least one public key; {account} has no "
            "password, so SSH is the only way to log in"
        )
    for k in keys:
        if not isinstance(k, str) or not SSH_KEY_RE.match(k.strip()):
            raise ValueError(f"not an OpenSSH public key: {k!r}")
    return [k.strip() for k in keys]


def validate_mirror(mirror: str | None, example: str) -> None:
    """Check an optional mirror URL; EXAMPLE shows the expected form."""
    if mirror is not None and not MIRROR_RE.match(mirror):
        raise ValueError(f"'mirror' must be an http(s) URL such as {example}")


def installer_vars(machine, settings: dict, packages: list[str]) -> dict:
    """Shell variables of the shared settings, for every distro's installer."""
    return {
        "OS_HOSTNAME": machine.hostname,
        "OS_FILESYSTEM": settings["filesystem"],
        "OS_TIMEZONE": settings["timezone"],
        "OS_LOCALE": settings["locale"],
        "OS_KEYMAP": settings["keymap"],
        "OS_PACKAGES": packages,
        "OS_SSH_KEYS": settings["ssh_authorized_keys"],
        "OS_USER": settings["user"] or "",
        "OS_USER_SSH_KEYS": settings["user_ssh_authorized_keys"],
        "OS_USER_SUDO": "1" if settings["user_sudo"] else "",
    }


def system_packages(settings: dict) -> list[str]:
    """Return the profile's packages, the root file system's tools and sudo.

    Sudo is added only if the regular user may use it.
    """
    packages = [FILESYSTEMS[settings["filesystem"]], *settings["packages"]]
    if settings["user_sudo"]:
        packages.append("sudo")
    return list(dict.fromkeys(packages))

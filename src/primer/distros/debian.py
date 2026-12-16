"""Debian, installed with debootstrap and then the installed system's apt.

debootstrap is not part of the live system: the installer puts it, with
Debian's archive keyring, into a separate directory with pacstrap and runs
it from there, so that nothing in the live system itself is upgraded.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from . import common

ASSETS: list[str] = []  # the live system is all it needs

INSTALLER = Path(__file__).with_name("debian.sh")

DEFAULT_MIRROR = "http://deb.debian.org/debian"

PROFILE_SETTINGS: dict[str, tuple[type, Any]] = {
    **common.SETTINGS,
    "release": (str, "stable"),
    "mirror": (str, None),
}

PACKAGE_RE = re.compile(r"^[a-z0-9][a-z0-9.+-]+$")
RELEASE_RE = re.compile(r"^[a-z]+$")


def validate_profile(settings: dict) -> dict:
    """Check the values of a profile whose types and defaults are already applied."""
    if not RELEASE_RE.match(settings["release"]):
        raise ValueError(
            f"invalid release {settings['release']!r}; use a suite or code name "
            'such as "stable" or "trixie"'
        )
    common.validate_mirror(settings["mirror"], DEFAULT_MIRROR)
    return common.validate(settings, PACKAGE_RE)


def installer_vars(machine, settings: dict) -> dict:
    """Return the installer variables for a Debian install."""
    return {
        **common.installer_vars(machine, settings, common.system_packages(settings)),
        "DEBIAN_RELEASE": settings["release"],
        "DEBIAN_MIRROR": settings["mirror"] or DEFAULT_MIRROR,
    }

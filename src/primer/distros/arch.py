"""Arch Linux, installed with pacstrap from the live system's own pacman."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from . import common

ASSETS: list[str] = []  # the live system is all it needs

INSTALLER = Path(__file__).with_name("arch.sh")

PROFILE_SETTINGS: dict[str, tuple[type, Any]] = {
    **common.SETTINGS,
    "mirror": (str, None),
}

PACKAGE_RE = re.compile(r"^[a-z0-9@._+-]+$")


def validate_profile(settings: dict) -> dict:
    """Check the values of a profile whose types and defaults are already applied."""
    common.validate_mirror(settings["mirror"], "https://host/archlinux/$repo/os/$arch")
    return common.validate(settings, PACKAGE_RE)


def installer_vars(machine, settings: dict) -> dict:
    """Return the installer variables for an Arch Linux install."""
    return {
        **common.installer_vars(machine, settings, common.system_packages(settings)),
        "ARCH_MIRROR": settings["mirror"] or "",
    }

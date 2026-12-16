"""The boot files primer serves: iPXE, the live system and distro files."""

from __future__ import annotations

from pathlib import Path

from . import download
from .config import Config
from .distros import DISTROS, live

IPXE_URL = "https://boot.ipxe.org/x86_64-efi/snponly.efi"


def ipxe_binary(cfg: Config) -> Path:
    """Return the path of the iPXE binary in the assets directory."""
    return cfg.server.assets_dir / "ipxe" / "snponly.efi"


def _distros(cfg: Config) -> dict:
    """Distro name -> module, for the distros the profiles use, by name."""
    used = {p.distro: p.distro_module for p in cfg.profiles.values()}
    return dict(sorted(used.items()))


def missing(cfg: Config) -> list[Path]:
    """Return the boot assets the configuration needs that are not downloaded."""
    needed = [ipxe_binary(cfg)]
    if cfg.profiles:
        needed += [cfg.server.assets_dir / live.DIRECTORY / rel for rel in live.ASSETS]
    for name, distro in _distros(cfg).items():
        needed += [cfg.server.assets_dir / name / rel for rel in distro.ASSETS]
    return [p for p in needed if not p.is_file()]


def fetch(cfg: Config, force: bool, arch_source: str | None) -> None:
    """Download iPXE, the live system and the assets of the distros in use."""
    print("iPXE")
    download.fetch(IPXE_URL, ipxe_binary(cfg), force=force)
    if cfg.profiles:
        live.fetch_assets(cfg.server.assets_dir / live.DIRECTORY, arch_source, force)
    for name, distro in _distros(cfg).items():
        if distro.ASSETS:
            distro.fetch_assets(cfg.server.assets_dir / name, force)


def served(directory: str, name: str) -> bool:
    """Whether /assets/DIRECTORY/NAME is a boot file that may be served."""
    if directory == live.DIRECTORY and name in live.ASSETS:
        return True
    distro = DISTROS.get(directory)
    return distro is not None and name in distro.ASSETS

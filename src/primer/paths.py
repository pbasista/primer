"""Default file locations, following the XDG Base Directory specification.

configuration  $XDG_CONFIG_HOME/primer/primer.toml  (~/.config/primer/primer.toml)
state          $XDG_STATE_HOME/primer               (~/.local/state/primer)
boot assets    $XDG_CACHE_HOME/primer               (~/.cache/primer)
"""

from __future__ import annotations

import os
from pathlib import Path


def _xdg(variable: str, fallback: str) -> Path:
    # The specification says to ignore relative values.
    value = os.environ.get(variable, "")
    return Path(value) if os.path.isabs(value) else Path.home() / fallback


def default_config() -> Path:
    """Return the default configuration file path."""
    return _xdg("XDG_CONFIG_HOME", ".config") / "primer" / "primer.toml"


def default_state_dir() -> Path:
    """Return the default state directory."""
    return _xdg("XDG_STATE_HOME", ".local/state") / "primer"


def default_assets_dir() -> Path:
    """Return the default assets directory."""
    return _xdg("XDG_CACHE_HOME", ".cache") / "primer"


def expand(value: str, base: Path) -> Path:
    """Resolve a configured directory: `~/` is home, relative is under BASE."""
    if value == "~" or value.startswith("~/"):
        return Path.home() / value[2:]
    return base / value


def show(path: Path) -> str:
    """PATH with the home directory abbreviated to `~`."""
    try:
        return f"~/{path.relative_to(Path.home())}"
    except ValueError:
        return str(path)


def make_dirs(path: Path) -> None:
    """Run mkdir -p; the directory itself is private (0700)."""
    path.mkdir(mode=0o700, parents=True, exist_ok=True)

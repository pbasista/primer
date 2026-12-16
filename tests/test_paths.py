from pathlib import Path

import pytest

from primer import config, paths


@pytest.fixture
def home(monkeypatch, tmp_path) -> Path:
    for name in ("XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    return tmp_path / "home"


def test_defaults_follow_xdg(home):
    assert paths.default_config() == home / ".config/primer/primer.toml"
    assert paths.default_state_dir() == home / ".local/state/primer"
    assert paths.default_assets_dir() == home / ".cache/primer"


def test_absolute_xdg_variables_win_and_relative_ones_are_ignored(
    home, monkeypatch, tmp_path
):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_STATE_HOME", "relative/state")
    assert paths.default_config() == tmp_path / "cfg/primer/primer.toml"
    assert paths.default_state_dir() == home / ".local/state/primer"


def test_configured_directories(home, tmp_path):
    path = tmp_path / "conf/primer.toml"
    path.parent.mkdir()
    base = """
[server]
interface = "eth0"
"""
    path.write_text(base)
    cfg = config.load(path)
    assert cfg.server.state_dir == home / ".local/state/primer"
    assert cfg.server.assets_dir == home / ".cache/primer"

    path.write_text(base + 'state_dir = "state"\nassets_dir = "~/boot"\n')
    cfg = config.load(path)
    assert cfg.server.state_dir == tmp_path / "conf/state"
    assert cfg.server.assets_dir == home / "boot"

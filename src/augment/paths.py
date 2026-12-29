"""Cross-platform path resolution for Augment runtime data, packaged assets, and Herdr config."""

from __future__ import annotations

import os
import sys
from pathlib import Path


def _platform(platform: str | None = None) -> str:
    return (platform or sys.platform).lower()


def repo_root() -> Path:
    """Return the Augment repository root when running from a source checkout."""
    return Path(__file__).resolve().parents[2]


def _packaged_assets_dir() -> Path:
    """Return bundled asset directory inside installed wheels (`augment/_assets`)."""
    return Path(__file__).resolve().parent / "_assets"


def augment_home(*, platform: str | None = None) -> Path:
    """Return Augment runtime data directory across macOS, Linux, and Windows.

    Resolution order:
      1. $AUGMENT_HOME if set
      2. Windows: %LOCALAPPDATA%\\augment (fallback ~/AppData/Local/augment)
      3. macOS / Linux: $XDG_DATA_HOME/augment (fallback ~/.local/share/augment)
    """
    env = os.environ.get("AUGMENT_HOME")
    if env:
        return Path(env).expanduser().resolve()
    plat = _platform(platform)
    if plat.startswith("win"):
        local_appdata = os.environ.get("LOCALAPPDATA")
        base = Path(local_appdata) if local_appdata else (Path.home() / "AppData" / "Local")
        return (base / "augment").resolve()
    xdg_data = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg_data).expanduser() if xdg_data else (Path.home() / ".local" / "share")
    return (base / "augment").resolve()


def db_path(home: Path | None = None) -> Path:
    return (home or augment_home()) / "augment.db"


def ui_state_path(home: Path | None = None) -> Path:
    return (home or augment_home()) / "ui_state.json"


def quests_root(home: Path | None = None) -> Path:
    return (home or augment_home()) / "quests"


def quest_dir(quest_id: str, home: Path | None = None) -> Path:
    return quests_root(home) / quest_id


def seed_file() -> Path:
    """Locate quests_seed/seed.json from source checkout or packaged wheel."""
    dev_path = repo_root() / "quests_seed" / "seed.json"
    if dev_path.exists():
        return dev_path
    return _packaged_assets_dir() / "quests_seed" / "seed.json"


def herdr_dir() -> Path:
    """Locate herdr/ layout + mods bundle from source checkout or packaged wheel."""
    dev_path = repo_root() / "herdr"
    if (dev_path / "layouts" / "augment.json").exists():
        return dev_path
    return _packaged_assets_dir() / "herdr"


def herdr_app_home(*, platform: str | None = None) -> Path:
    """Return Herdr desktop app configuration directory across macOS, Linux, and Windows.

    Resolution order:
      1. $HERDR_APP_HOME if set
      2. Windows: %APPDATA%\\herdr-app (unless ~/.config/herdr-app exists and %APPDATA%\\herdr-app does not)
      3. macOS / Linux: ~/.config/herdr-app (or $XDG_CONFIG_HOME/herdr-app if it exists)
    """
    env = os.environ.get("HERDR_APP_HOME")
    if env:
        return Path(env).expanduser().resolve()
    plat = _platform(platform)
    if plat.startswith("win"):
        appdata = os.environ.get("APPDATA")
        roaming = (Path(appdata) if appdata else (Path.home() / "AppData" / "Roaming")) / "herdr-app"
        dot_config = Path.home() / ".config" / "herdr-app"
        if dot_config.exists() and not roaming.exists():
            return dot_config.resolve()
        return roaming.resolve()
    xdg_cfg = os.environ.get("XDG_CONFIG_HOME")
    if xdg_cfg:
        xdg_candidate = Path(xdg_cfg).expanduser() / "herdr-app"
        if xdg_candidate.exists():
            return xdg_candidate.resolve()
    return (Path.home() / ".config" / "herdr-app").resolve()

"""Path resolution for Augment runtime data, repository assets, and Herdr config."""

from __future__ import annotations

import os
from pathlib import Path


def repo_root() -> Path:
    """Return the Augment repository root (parent of src/augment)."""
    return Path(__file__).resolve().parents[2]


def augment_home() -> Path:
    """Return Augment runtime data directory (~/.local/share/augment or $AUGMENT_HOME)."""
    env = os.environ.get("AUGMENT_HOME")
    if env:
        return Path(env).expanduser().resolve()
    return (Path.home() / ".local" / "share" / "augment").resolve()


def db_path(home: Path | None = None) -> Path:
    return (home or augment_home()) / "augment.db"


def ui_state_path(home: Path | None = None) -> Path:
    return (home or augment_home()) / "ui_state.json"


def quests_root(home: Path | None = None) -> Path:
    return (home or augment_home()) / "quests"


def quest_dir(quest_id: str, home: Path | None = None) -> Path:
    return quests_root(home) / quest_id


def seed_file() -> Path:
    return repo_root() / "quests_seed" / "seed.json"


def herdr_dir() -> Path:
    return repo_root() / "herdr"


def herdr_app_home() -> Path:
    env = os.environ.get("HERDR_APP_HOME")
    if env:
        return Path(env).expanduser().resolve()
    return (Path.home() / ".config" / "herdr-app").resolve()

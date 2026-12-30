"""Cross-platform path resolution and importlib.resources asset loading for Augment."""

from __future__ import annotations

import os
import sys
from contextlib import contextmanager
from importlib import resources
from pathlib import Path
from typing import Iterator


def _platform(platform: str | None = None) -> str:
    return (platform or sys.platform).lower()


def augment_home(*, platform: str | None = None) -> Path:
    """Return Augment runtime data directory for macOS and Windows."""
    env = os.environ.get("AUGMENT_HOME")
    if env:
        return Path(env).expanduser().resolve()
    plat = _platform(platform)
    if plat.startswith("win"):
        local_appdata = os.environ.get("LOCALAPPDATA")
        base = Path(local_appdata) if local_appdata else (Path.home() / "AppData" / "Local")
        return (base / "augment").resolve()
    return (Path.home() / ".local" / "share" / "augment").resolve()


def db_path(home: Path | None = None) -> Path:
    return (home or augment_home()) / "augment.db"


def ui_state_path(home: Path | None = None) -> Path:
    return (home or augment_home()) / "ui_state.json"


def learning_profile_path(home: Path | None = None) -> Path:
    return (home or augment_home()) / "learning_profile.md"


def bridge_skill_path(home: Path | None = None) -> Path:
    return (home or augment_home()) / "SKILL.md"


def quests_root(home: Path | None = None) -> Path:
    return (home or augment_home()) / "quests"


def quest_dir(quest_id: str, home: Path | None = None) -> Path:
    return quests_root(home) / quest_id


def _dev_checkout_root() -> Path | None:
    """Return source checkout root if running from an editable repo checkout."""
    candidate = Path(__file__).resolve().parents[2]
    if (candidate / "pyproject.toml").is_file() and (candidate / "quests_seed" / "seed.json").is_file():
        return candidate
    return None


def read_seed_json_text(seed_path: Path | None = None) -> str:
    """Read built-in quests_seed/seed.json via importlib.resources (or dev checkout / explicit path)."""
    if seed_path is not None:
        if not seed_path.is_file():
            raise FileNotFoundError(f"找不到指定的种子课题文件: {seed_path}")
        return seed_path.read_text(encoding="utf-8")

    # Prefer packaged wheel resource via importlib.resources.
    pkg_seed = resources.files("augment").joinpath("_assets", "quests_seed", "seed.json")
    if pkg_seed.is_file():
        return pkg_seed.read_text(encoding="utf-8")

    dev_root = _dev_checkout_root()
    if dev_root is not None:
        return (dev_root / "quests_seed" / "seed.json").read_text(encoding="utf-8")

    raise FileNotFoundError("内置种子课题文件 quests_seed/seed.json 缺失，请重新安装 augment。")


def read_bridge_skill_text() -> str | None:
    """Read built-in skills/augment-bridge/SKILL.md via dev checkout or importlib.resources."""
    dev_root = _dev_checkout_root()
    if dev_root is not None:
        dev_skill = dev_root / "skills" / "augment-bridge" / "SKILL.md"
        if dev_skill.is_file():
            return dev_skill.read_text(encoding="utf-8")

    pkg_skill = resources.files("augment").joinpath("_assets", "skills", "augment-bridge", "SKILL.md")
    if pkg_skill.is_file():
        return pkg_skill.read_text(encoding="utf-8")

    return None


@contextmanager
def herdr_assets_dir(source_root: Path | None = None) -> Iterator[Path]:
    """Yield a filesystem Path to the herdr/ layout+mods bundle via importlib.resources."""
    if source_root is not None:
        resolved = source_root.resolve()
        if not (resolved / "layouts" / "augment.json").is_file():
            raise FileNotFoundError(f"无效的 Herdr 扩展目录: {resolved}")
        yield resolved
        return

    dev_root = _dev_checkout_root()
    if dev_root is not None and (dev_root / "herdr" / "layouts" / "augment.json").is_file():
        yield (dev_root / "herdr").resolve()
        return

    pkg_herdr = resources.files("augment").joinpath("_assets", "herdr")
    if pkg_herdr.is_dir():
        with resources.as_file(pkg_herdr) as materialized:
            yield materialized
            return

    raise FileNotFoundError("内置 Herdr 扩展资源缺失，请重新安装 augment。")


def herdr_app_home(*, platform: str | None = None) -> Path:
    """Return Herdr desktop app configuration directory for macOS and Windows."""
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
    return (Path.home() / ".config" / "herdr-app").resolve()

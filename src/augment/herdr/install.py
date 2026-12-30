"""Installation, auto-sync, keybinding merge, and light/dark theme switching for Herdr assets."""

from __future__ import annotations

import json
import os
import shutil
import signal
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from augment.herdr.client import HerdrClient, HerdrError, RunnerFn, default_runner
from augment.paths import herdr_app_home, herdr_assets_dir
from augment.platform import platform_keybindings

AUGMENT_LAYOUT_NAME = "augment"
AUGMENT_SPACE_NAME = "Augment"
AUGMENT_DOJO_TAB_NAME = "Study"
AUGMENT_MODS = ("augment-map", "augment-add", "augment-review")
AUGMENT_THEMES = ("augment-light", "augment-dark")


@dataclass
class KeyMergePlan:
    additions: list[tuple[str, str, Any]] = field(default_factory=list)
    conflicts: list[tuple[str, str, Any, Any]] = field(default_factory=list)
    already_set: list[tuple[str, str]] = field(default_factory=list)


@dataclass
class InstallReport:
    layout_path: Path
    mod_paths: dict[str, Path]
    key_plan: KeyMergePlan
    checks: dict[str, tuple[bool, str]]


def compute_key_merge_plan(source_keys: dict[str, Any], target_keys: dict[str, Any]) -> KeyMergePlan:
    plan = KeyMergePlan()
    for section, bindings in source_keys.items():
        if not isinstance(bindings, dict):
            continue
        existing_section = target_keys.get(section)
        if not isinstance(existing_section, dict):
            existing_section = {}
        for key, action in bindings.items():
            if key not in existing_section:
                plan.additions.append((section, key, action))
            elif existing_section[key] == action:
                plan.already_set.append((section, key))
            else:
                plan.conflicts.append((section, key, existing_section[key], action))
    return plan


def apply_key_merge(
    source_keys: dict[str, Any],
    target_path: Path,
    *,
    overwrite_conflicts: bool = False,
) -> dict[str, Any]:
    current = json.loads(target_path.read_text(encoding="utf-8")) if target_path.exists() else {}
    for section, bindings in source_keys.items():
        if not isinstance(bindings, dict):
            continue
        dest = current.setdefault(section, {})
        for key, action in bindings.items():
            if key not in dest or overwrite_conflicts:
                dest[key] = action
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = target_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(current, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(target_path)
    return current


def _read_mod_version(mod_dir: Path) -> str | None:
    manifest = mod_dir / "mod.json"
    if not manifest.is_file():
        return None
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
        val = data.get("version")
        return str(val) if val is not None else None
    except (json.JSONDecodeError, OSError):
        return None


def sync_herdr_files(
    *,
    source_root: Path | None = None,
    target_home: Path | None = None,
) -> tuple[Path, dict[str, Path]]:
    """Copy layout, themes, and mods from packaged/dev `herdr/` into Herdr config directory."""
    dst = (target_home or herdr_app_home()).resolve()
    with herdr_assets_dir(source_root) as src:
        src_layout = src / "layouts" / f"{AUGMENT_LAYOUT_NAME}.json"
        if not src_layout.exists():
            raise HerdrError(f"缺少 Layout 源文件: {src_layout}")

        dst_layouts = dst / "layouts"
        dst_layouts.mkdir(parents=True, exist_ok=True)
        dst_layout = dst_layouts / f"{AUGMENT_LAYOUT_NAME}.json"
        shutil.copy2(src_layout, dst_layout)

        src_preview = src / "preview.png"
        if src_preview.exists():
            shutil.copy2(src_preview, dst_layouts / f"{AUGMENT_LAYOUT_NAME}.png")

        src_themes = src / "themes"
        if src_themes.is_dir():
            dst_themes = dst / "themes"
            dst_themes.mkdir(parents=True, exist_ok=True)
            for theme_file in sorted(src_themes.glob("*.json")):
                shutil.copy2(theme_file, dst_themes / theme_file.name)

        mod_paths: dict[str, Path] = {}
        dst_mods = dst / "mods"
        dst_mods.mkdir(parents=True, exist_ok=True)
        for mod_name in AUGMENT_MODS:
            src_mod = src / "mods" / mod_name
            if not src_mod.exists():
                raise HerdrError(f"缺少 Mod 源目录: {src_mod}")
            dst_mod = dst_mods / mod_name
            if dst_mod.exists():
                shutil.rmtree(dst_mod)
            shutil.copytree(src_mod, dst_mod)
            mod_paths[mod_name] = dst_mod

    return dst_layout, mod_paths


def check_installed_mods(
    mod_paths: dict[str, Path],
    runner: RunnerFn = default_runner,
) -> dict[str, tuple[bool, str]]:
    client = HerdrClient(runner)
    return {name: client.check_mod(path) for name, path in mod_paths.items()}


def install_herdr_assets(
    *,
    source_root: Path | None = None,
    target_home: Path | None = None,
    merge_keys: bool = False,
    overwrite_conflicts: bool = False,
    run_checks: bool = True,
    runner: RunnerFn = default_runner,
    platform: str | None = None,
) -> InstallReport:
    """Install layout + themes + 3 mods, optionally merge keys.json, and check mods."""
    dst = (target_home or herdr_app_home(platform=platform)).resolve()
    layout_path, mod_paths = sync_herdr_files(source_root=source_root, target_home=dst)

    with herdr_assets_dir(source_root) as src:
        src_keys_path = src / "keys.json"
        raw_keys = json.loads(src_keys_path.read_text(encoding="utf-8")) if src_keys_path.exists() else {}

    dst_keys_path = dst / "keys.json"
    desired_keys = platform_keybindings(raw_keys, platform=platform)
    dst_keys = json.loads(dst_keys_path.read_text(encoding="utf-8")) if dst_keys_path.exists() else {}
    plan = compute_key_merge_plan(desired_keys, dst_keys)

    if merge_keys and (plan.additions or (overwrite_conflicts and plan.conflicts)):
        apply_key_merge(desired_keys, dst_keys_path, overwrite_conflicts=overwrite_conflicts)

    checks = check_installed_mods(mod_paths, runner=runner) if run_checks else {}
    return InstallReport(
        layout_path=layout_path,
        mod_paths=mod_paths,
        key_plan=plan,
        checks=checks,
    )


def ensure_herdr_mods_up_to_date(
    *,
    source_root: Path | None = None,
    target_home: Path | None = None,
) -> bool:
    """Auto-sync layout, themes, and mods if missing or mod.json version mismatches."""
    dst = (target_home or herdr_app_home()).resolve()
    layout_exists = (dst / "layouts" / f"{AUGMENT_LAYOUT_NAME}.json").is_file()
    themes_exist = all((dst / "themes" / f"{name}.json").is_file() for name in AUGMENT_THEMES)
    needs_sync = not layout_exists or not themes_exist

    if not needs_sync:
        with herdr_assets_dir(source_root) as src:
            for mod_name in AUGMENT_MODS:
                installed_dir = dst / "mods" / mod_name
                if not (installed_dir / "main.js").is_file():
                    needs_sync = True
                    break
                want_ver = _read_mod_version(src / "mods" / mod_name)
                have_ver = _read_mod_version(installed_dir)
                if want_ver is not None and have_ver != want_ver:
                    needs_sync = True
                    break

    if needs_sync:
        sync_herdr_files(source_root=source_root, target_home=dst)
        return True
    return False


def switch_herdr_theme(
    mode: str = "toggle",
    *,
    target_home: Path | None = None,
    runner: RunnerFn = default_runner,
    signal_emacs: bool = True,
) -> dict[str, Any]:
    """Switch Herdr between `augment-light` and `augment-dark`, syncing live Emacs panes."""
    from augment.coach import detect_herdr_appearance
    from augment.herdr.dojo import _emacs_server_name, _emacsclient_eval, _is_emacs_editor, _normalize_proc_name

    dst = (target_home or herdr_app_home()).resolve()
    ensure_herdr_mods_up_to_date(target_home=dst)

    clean = (mode or "toggle").strip().lower()
    if clean == "toggle":
        current = detect_herdr_appearance(dst)
        target_mode = "light" if current == "dark" else "dark"
    elif clean in {"light", "white", "day"}:
        target_mode = "light"
    elif clean in {"dark", "black", "night"}:
        target_mode = "dark"
    else:
        raise ValueError(f"不支持的主题模式 '{mode}'（仅支持 light / dark / toggle）。")

    theme_name = "augment-light" if target_mode == "light" else "augment-dark"

    settings_path = dst / "settings.json"
    try:
        settings_data = json.loads(settings_path.read_text(encoding="utf-8")) if settings_path.is_file() else {}
        if not isinstance(settings_data, dict):
            settings_data = {}
    except (OSError, json.JSONDecodeError):
        settings_data = {}
    settings_data["appearance"] = target_mode
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = settings_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(settings_data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(settings_path)

    client = HerdrClient(runner)
    herdr_applied = client.do_flags("app.theme", "--name", theme_name).returncode == 0

    emacs_signaled: list[int] = []
    sig = getattr(signal, "SIGUSR1", None)
    if signal_emacs:
        for term in client.hc_ls_by_role("notes", include_all=False):
            if term.get("state") != "live":
                continue
            fg = term.get("foreground") or {}
            if not isinstance(fg, dict):
                continue
            fg_name = _normalize_proc_name(fg.get("name"))
            pid = fg.get("pid")
            if not (_is_emacs_editor(fg_name) and isinstance(pid, int) and pid > 0):
                continue
            server = _emacs_server_name(term)
            if server and _emacsclient_eval(server, "(augment--apply-theme t)", runner).returncode == 0:
                emacs_signaled.append(pid)
            elif sig is not None:
                try:
                    os.kill(pid, sig)
                    emacs_signaled.append(pid)
                except OSError:
                    pass

    return {
        "ok": True,
        "appearance": target_mode,
        "theme": theme_name,
        "herdr_applied": herdr_applied,
        "emacs_signaled": emacs_signaled,
    }

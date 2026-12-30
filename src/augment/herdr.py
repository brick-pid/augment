"""Cross-platform Herdr desktop app (`herdr-app`) and `herdr-core` (`hc`) Single-Dojo bridge."""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from augment.coach import build_coach_argv, build_notes_argv, normalize_agent_name, sync_coach_instructions
from augment.db import AugmentDB
from augment.models import Quest
from augment.paths import herdr_app_home, herdr_assets_dir, quest_dir, quests_root
from augment.workspace import ensure_quest_workspace

AUGMENT_LAYOUT_NAME = "augment"
AUGMENT_SPACE_NAME = "Augment"
AUGMENT_DOJO_TAB_NAME = "Study"
AUGMENT_MODS = ("augment-map", "augment-add", "augment-review")
AUGMENT_THEMES = ("augment-light", "augment-dark")

_VIM_EDITORS = frozenset({"vim", "nvim", "vi"})
_KNOWN_SHELLS = frozenset({"", "zsh", "bash", "sh", "fish", "pwsh", "powershell", "cmd", "shell", "hc", "ls"})
_VIM_ERROR_RE = re.compile(
    r"\bE\d+:|readonly|read-only|Can't open file|No write since last change"
    r"|Save file|Really exit|Permission denied|Cannot write|Saving file failed",
    re.IGNORECASE,
)


def _is_emacs_editor(name: str) -> bool:
    return name in {"emacs", "emacsclient"} or name.startswith("emacs-")


class HerdrError(RuntimeError):
    """Raised when a herdr-app or hc operation fails."""


class CoachBusyError(HerdrError):
    """Raised when switching quests while the active Coach agent is still working."""

    def __init__(self, coach_terminal: str, message: str = "Coach 正在回答中，请确认后再切换课题。") -> None:
        super().__init__(message)
        self.coach_terminal = coach_terminal


class NotesSaveError(HerdrError):
    """Raised when auto-saving notes.md before switching quests fails."""

    def __init__(self, notes_terminal: str, editor: str, detail: str = "") -> None:
        suffix = f"（{detail}）" if detail else ""
        super().__init__(f"自动保存 {editor} 中的 notes.md 失败，已中止切换课题{suffix}。")
        self.notes_terminal = notes_terminal
        self.editor = editor
        self.detail = detail


class NotesUnsavedError(HerdrError):
    """Raised when an unrecognized editor is open in the notes pane and requires user confirmation."""

    def __init__(self, notes_terminal: str, editor: str) -> None:
        super().__init__(f"检测到 {editor} 正在编辑 notes.md，请先保存后再切换课题。")
        self.notes_terminal = notes_terminal
        self.editor = editor


@dataclass
class CommandOutput:
    returncode: int
    stdout: str
    stderr: str


RunnerFn = Callable[[list[str]], CommandOutput]


def default_runner(argv: list[str]) -> CommandOutput:
    proc = subprocess.run(argv, capture_output=True, text=True, check=False)
    return CommandOutput(returncode=proc.returncode, stdout=proc.stdout, stderr=proc.stderr)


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
    keys_merged: bool
    checks: dict[str, tuple[bool, str]]


@dataclass
class StudyLaunchResult:
    quest_id: str
    space_id: str
    tab_id: str
    notes_pane: str | None = None
    notes_terminal: str | None = None
    coach_pane: str | None = None
    coach_terminal: str | None = None
    lab_pane: str | None = None
    killed_coaches: list[str] = field(default_factory=list)
    resumed_session_id: str | None = None


@dataclass
class AgyConversation:
    id: str
    status: str
    title: str


_AGY_CONV_LINE_RE = re.compile(
    r"^([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\s+.*?\s+(active|idle)\s+(.*)$",
    re.IGNORECASE,
)


def parse_agy_conversations(stdout: str) -> list[AgyConversation]:
    """Parse `agy conversations list --sort age --limit 0` into ordered conversations (oldest -> newest)."""
    items: list[AgyConversation] = []
    for line in stdout.splitlines():
        m = _AGY_CONV_LINE_RE.match(line.strip())
        if m:
            items.append(AgyConversation(id=m.group(1), status=m.group(2).lower(), title=m.group(3).strip()))
    return items


def _agy_binary(*, platform: str | None = None) -> str:
    plat = (platform or sys.platform).lower()
    if not plat.startswith("win"):
        local_agy = Path.home() / ".local" / "bin" / "agy"
        if local_agy.exists():
            return str(local_agy)
    return shutil.which("agy") or "agy"


def list_agy_conversations(
    runner: RunnerFn = default_runner,
    *,
    platform: str | None = None,
) -> list[AgyConversation]:
    """Query `agy conversations list --sort age --limit 0` safely (returns [] if unavailable)."""
    out = runner([_agy_binary(platform=platform), "conversations", "list", "--sort", "age", "--limit", "0"])
    if out.returncode != 0 or not out.stdout:
        return []
    return parse_agy_conversations(out.stdout)


def capture_pending_coach_session(
    db: AugmentDB,
    *,
    quest_id: str | None = None,
    runner: RunnerFn = default_runner,
    platform: str | None = None,
) -> str | None:
    """Detect and bind a newly created `agy` conversation UUID to its quest before switching/exiting."""
    pending_quest = db.get_meta("herdr_coach_pending_quest")
    pending_agent = db.get_meta("herdr_coach_pending_agent")
    target_quest = quest_id or pending_quest
    if not target_quest or (pending_quest and target_quest != pending_quest):
        return None
    if pending_agent != "agy":
        return None
    if db.get_quest(target_quest) is None:
        db.set_meta("herdr_coach_pending_quest", None)
        db.set_meta("herdr_coach_pending_agent", None)
        db.set_meta("herdr_coach_pre_ids", None)
        return None

    try:
        pre_ids = set(json.loads(db.get_meta("herdr_coach_pre_ids") or "[]"))
    except json.JSONDecodeError:
        pre_ids = set()

    convs = list_agy_conversations(runner, platform=platform)
    new_convs = [c for c in convs if c.id not in pre_ids]
    if not new_convs:
        return None

    active_new = [c for c in new_convs if c.status == "active"]
    picked = active_new[-1] if active_new else new_convs[-1]
    db.set_quest_session(target_quest, "agy", picked.id, sync_ui=False)
    db.set_meta("herdr_coach_pending_quest", None)
    db.set_meta("herdr_coach_pending_agent", None)
    db.set_meta("herdr_coach_pre_ids", None)
    return picked.id


def _run_json(argv: list[str], runner: RunnerFn = default_runner) -> dict[str, Any]:
    out = runner(argv)
    raw = (out.stdout or "").strip()
    if out.returncode != 0:
        err_detail = (out.stderr or raw or f"exit {out.returncode}").strip()
        raise HerdrError(f"命令执行失败 {' '.join(argv)}: {err_detail}")
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise HerdrError(f"无法解析 JSON 输出 ({' '.join(argv)}): {raw}") from exc


def herdr_status(runner: RunnerFn = default_runner) -> dict[str, Any] | None:
    out = runner(["herdr-app", "status"])
    if out.returncode != 0:
        return None
    try:
        return json.loads(out.stdout)
    except json.JSONDecodeError:
        return None


def _launch_herdr_app(*, platform: str | None = None) -> None:
    plat = (platform or sys.platform).lower()
    herdr_bin = shutil.which("herdr-app")

    if plat == "darwin":
        for app_bundle in (Path.home() / "Applications" / "Herdr.app", Path("/Applications/Herdr.app")):
            if app_bundle.exists():
                subprocess.Popen(
                    ["open", "-a", str(app_bundle)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                return
        if herdr_bin:
            subprocess.Popen(
                [herdr_bin],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return
        raise HerdrError("未找到 herdr-app 或 Herdr.app，请先从 https://herdr.dev 安装 Herdr 桌面版。")

    if plat.startswith("win"):
        exe = herdr_bin
        if not exe:
            local_appdata = os.environ.get("LOCALAPPDATA")
            if local_appdata:
                candidate = Path(local_appdata) / "Programs" / "herdr-app" / "herdr-app.exe"
                if candidate.exists():
                    exe = str(candidate)
        if not exe:
            raise HerdrError("未找到 herdr-app，请先从 https://herdr.dev 安装 Herdr 桌面版。")
        creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(
            subprocess, "DETACHED_PROCESS", 0
        )
        subprocess.Popen(
            [exe],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creationflags,
        )
        return

    raise HerdrError(f"当前平台 {plat} 不在支持列表中，Augment 目前仅支持 macOS 和 Windows。")


def ensure_herdr_running(
    *,
    timeout: float = 10.0,
    runner: RunnerFn = default_runner,
    platform: str | None = None,
) -> dict[str, Any]:
    status = herdr_status(runner)
    if status is None:
        _launch_herdr_app(platform=platform)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            time.sleep(0.4)
            status = herdr_status(runner)
            if status is not None:
                break
        if status is None:
            raise HerdrError("启动 Herdr 桌面版超时，请先手动打开 Herdr 后重试。")

    overlays = status.get("overlays") or []
    if "frame-welcome" in overlays:
        runner(["herdr-app", "do", "overlay.close", "--id", "frame-welcome"])
        status = herdr_status(runner) or status
    return status


def platform_keybindings(
    source_keys: dict[str, Any],
    *,
    platform: str | None = None,
) -> dict[str, Any]:
    """Adapt portable ctrl-shift-* bindings to macOS cmd-* conventions on darwin."""
    plat = (platform or sys.platform).lower()
    if plat != "darwin":
        return source_keys

    mac_map = {
        "ctrl-shift-a": "cmd-shift-a",
        "ctrl-shift-r": "cmd-shift-r",
        "ctrl-shift-b": "cmd-b",
    }
    adapted: dict[str, Any] = {}
    for section, bindings in source_keys.items():
        if not isinstance(bindings, dict):
            adapted[section] = bindings
            continue
        adapted[section] = {mac_map.get(k, k): v for k, v in bindings.items()}
    return adapted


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
    if target_path.exists():
        current = json.loads(target_path.read_text(encoding="utf-8"))
    else:
        current = {}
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
    """Copy layout and mods from packaged/dev `herdr/` into Herdr config directory."""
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
    results: dict[str, tuple[bool, str]] = {}
    for name, path in mod_paths.items():
        out = runner(["herdr-app", "check", str(path)])
        msg = (out.stdout or out.stderr or "ok").strip()
        results[name] = (out.returncode == 0, msg)
    return results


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
    """Install layout + 3 mods, optionally merge keys.json, and check mods."""
    dst = (target_home or herdr_app_home(platform=platform)).resolve()
    layout_path, mod_paths = sync_herdr_files(source_root=source_root, target_home=dst)

    with herdr_assets_dir(source_root) as src:
        src_keys_path = src / "keys.json"
        raw_keys = json.loads(src_keys_path.read_text(encoding="utf-8")) if src_keys_path.exists() else {}

    dst_keys_path = dst / "keys.json"
    desired_keys = platform_keybindings(raw_keys, platform=platform)
    dst_keys = json.loads(dst_keys_path.read_text(encoding="utf-8")) if dst_keys_path.exists() else {}
    plan = compute_key_merge_plan(desired_keys, dst_keys)

    merged = False
    if merge_keys and (plan.additions or (overwrite_conflicts and plan.conflicts)):
        apply_key_merge(desired_keys, dst_keys_path, overwrite_conflicts=overwrite_conflicts)
        merged = True

    checks = check_installed_mods(mod_paths, runner=runner) if run_checks else {}
    return InstallReport(
        layout_path=layout_path,
        mod_paths=mod_paths,
        key_plan=plan,
        keys_merged=merged,
        checks=checks,
    )


def ensure_herdr_mods_up_to_date(
    *,
    source_root: Path | None = None,
    target_home: Path | None = None,
) -> bool:
    """Auto-sync layout and mods if missing or if installed mod.json version mismatches package version."""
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
    """Switch Herdr between Augment's light ('augment-light') and dark ('augment-dark') themes.

    - Ensures both theme JSON files are installed in Herdr's `themes/` directory.
    - Atomically updates `settings.json` (`appearance`: 'light' | 'dark').
    - Applies `herdr-app do app.theme --name augment-<mode>` live if Herdr is running.
    - On POSIX, sends SIGUSR1 (dark) / SIGUSR2 (light) to any live Emacs notes pane so
      the open Emacs buffer flips theme immediately without restarting or losing unsaved edits.
    """
    from augment.coach import detect_herdr_appearance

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

    herdr_applied = False
    res = runner(["herdr-app", "do", "app.theme", "--name", theme_name])
    if res.returncode == 0:
        herdr_applied = True

    emacs_signaled: list[int] = []
    # Always send SIGUSR1 (never SIGUSR2, which Emacs reserves for debug-on-event);
    # emacs-augment.el re-reads Herdr's settings.json on SIGUSR1 and switches light/dark live.
    sig = getattr(signal, "SIGUSR1", None)
    if signal_emacs and sig is not None:
        for term in _list_hc_terminals_by_role("notes", runner, include_all=False):
            if term.get("state") != "live":
                continue
            fg = term.get("foreground") or {}
            if not isinstance(fg, dict):
                continue
            fg_name = _normalize_proc_name(fg.get("name"))
            pid = fg.get("pid")
            if _is_emacs_editor(fg_name) and isinstance(pid, int) and pid > 0:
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


def _list_hc_terminals_by_role(role: str, runner: RunnerFn, *, include_all: bool = False) -> list[dict[str, Any]]:
    """Query `hc ls --label augment.role=<role> --json` and hydrate full details via `hc get`."""
    argv = ["hc", "ls"]
    if include_all:
        argv.append("--all")
    argv.extend(["--label", f"augment.role={role}", "--json"])
    out = runner(argv)
    if out.returncode != 0 or not out.stdout.strip():
        return []
    try:
        data = json.loads(out.stdout)
    except json.JSONDecodeError:
        return []
    result: list[dict[str, Any]] = []
    for item in data.get("terminals") or []:
        addr = str(item.get("address") or "")
        if not addr:
            continue
        detail = _get_hc_terminal(addr, runner)
        if detail is not None:
            result.append(detail)
        else:
            # Fallback if detail fetch fails
            merged = dict(item)
            merged.setdefault("labels", {"augment.role": role})
            result.append(merged)
    return result


def _list_hc_augment_terminals(runner: RunnerFn) -> list[dict[str, Any]]:
    seen: set[str] = set()
    result: list[dict[str, Any]] = []
    for role, include_all in (("coach", True), ("notes", False), ("lab", False)):
        for term in _list_hc_terminals_by_role(role, runner, include_all=include_all):
            addr = str(term.get("address") or "")
            if addr and addr not in seen:
                seen.add(addr)
                result.append(term)
    return result


def _terminal_is_working(term: dict[str, Any]) -> bool:
    if term.get("state") != "live":
        return False
    status = term.get("status")
    if isinstance(status, dict):
        return status.get("state") == "working"
    return status == "working"


def _find_augment_space(ls_data: dict[str, Any], saved_space_id: str | None) -> dict[str, Any] | None:
    spaces = ls_data.get("spaces") or []
    if saved_space_id:
        for sp in spaces:
            if sp.get("id") == saved_space_id:
                return sp
    for sp in spaces:
        if sp.get("name") == AUGMENT_SPACE_NAME:
            return sp
    return None


def _find_dojo_tab(space: dict[str, Any], saved_tab_id: str | None) -> dict[str, Any] | None:
    tabs = space.get("tabs") or []
    if saved_tab_id:
        for tab in tabs:
            if tab.get("id") == saved_tab_id:
                return tab
    for tab in tabs:
        if tab.get("name") in {AUGMENT_DOJO_TAB_NAME, "练功房"}:
            return tab
    return tabs[0] if tabs else None


def _normalize_proc_name(raw: str | None) -> str:
    text = (raw or "").strip()
    if not text:
        return ""
    name = text.replace("\\", "/").rsplit("/", 1)[-1].lower()
    if name.endswith(".exe"):
        name = name[:-4]
    return name


def _get_hc_terminal(address: str, runner: RunnerFn) -> dict[str, Any] | None:
    out = runner(["hc", "get", address, "--json"])
    if out.returncode != 0 or not out.stdout.strip():
        return None
    try:
        return json.loads(out.stdout)
    except json.JSONDecodeError:
        return None


def _detect_active_editor(term_info: dict[str, Any]) -> str | None:
    """Return active editor basename if a notes terminal is currently running an editor, else None."""
    if term_info.get("state") != "live":
        return None
    fg = term_info.get("foreground") or {}
    fg_name = _normalize_proc_name(fg.get("name") if isinstance(fg, dict) else str(fg))
    labels = term_info.get("labels") or {}
    label_ed = _normalize_proc_name(labels.get("augment.editor") if isinstance(labels, dict) else None)

    if fg_name and fg_name not in _KNOWN_SHELLS:
        return fg_name
    if label_ed and label_ed not in _KNOWN_SHELLS:
        return label_ed
    return None


def _save_notes_before_switch(
    notes_terminals: list[str],
    *,
    force: bool = False,
    runner: RunnerFn = default_runner,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> list[str]:
    """Ensure unsaved notes.md buffers are safely written before replacing the notes pane.

    - Vim / Neovim / Vi: send Esc Esc then ZZ (`shift+z shift+z`) via `hc keys` (avoiding bracketed paste),
      then poll until the editor exits cleanly; raise NotesSaveError if save fails.
    - Emacs / emacsclient: send C-g C-g (cancel minibuffer), C-x C-s (save), C-x C-c (quit);
      abort with NotesSaveError if Emacs stays open (e.g. read-only buffer or unsaved extra buffer prompt).
    - micro: send Ctrl-S to save, then Ctrl-Q to quit; abort if micro does not exit.
    - Other unrecognized editors: raise NotesUnsavedError unless `force=True`.
    - Returns the list of terminal addresses that were auto-saved.
    """
    saved: list[str] = []
    seen: set[str] = set()
    for addr in notes_terminals:
        if not addr or addr in seen:
            continue
        seen.add(addr)
        info = _get_hc_terminal(addr, runner)
        if not info:
            continue
        editor = _detect_active_editor(info)
        if not editor:
            continue

        if editor in _VIM_EDITORS or editor == "micro" or _is_emacs_editor(editor):
            if editor == "micro":
                sequence = [
                    (["ctrl+s"], "无法向编辑器发送保存指令"),
                    (["ctrl+q"], "无法向编辑器发送退出指令"),
                ]
            elif _is_emacs_editor(editor):
                sequence = [
                    (["ctrl+g", "ctrl+g"], "无法取消 Emacs 当前输入状态"),
                    (["ctrl+x", "ctrl+s"], "无法向 Emacs 发送保存指令"),
                    (["ctrl+x", "ctrl+c"], "无法向 Emacs 发送退出指令"),
                ]
            else:
                sequence = [
                    (["esc", "esc"], "无法向编辑器发送 Esc"),
                    (["shift+z", "shift+z"], "无法向编辑器发送保存退出指令"),
                ]
            for step, (keys, error) in enumerate(sequence):
                if step:
                    sleep_fn(0.12)
                sent = runner(["hc", "keys", addr, *keys])
                if sent.returncode != 0:
                    detail = (sent.stderr or sent.stdout).strip()
                    raise NotesSaveError(addr, editor, detail or error)

            exited = False
            max_polls = 50 if _is_emacs_editor(editor) else 25
            for _ in range(max_polls):
                sleep_fn(0.1)
                after = _get_hc_terminal(addr, runner)
                if after is None or after.get("state") != "live" or _detect_active_editor(after) is None:
                    exited = True
                    break
            if not exited:
                tail_out = runner(["hc", "read", addr, "--lines", "6"])
                tail_lines = [
                    ln.strip()
                    for ln in (tail_out.stdout or "").splitlines()
                    if ln.strip() and not ln.strip().startswith("[hc]")
                ]
                detail = ""
                for ln in reversed(tail_lines):
                    if _VIM_ERROR_RE.search(ln):
                        detail = ln
                        break
                if not detail and tail_lines:
                    detail = tail_lines[-1][:80]
                raise NotesSaveError(addr, editor, detail or "编辑器未退出，可能存在未保存的多缓冲区或只读限制")
            saved.append(addr)
        else:
            if not force:
                raise NotesUnsavedError(addr, editor)
    return saved


def _sweep_extra_coaches(keep_address: str | None, runner: RunnerFn) -> list[str]:
    """Kill and remove any leftover Augment Coach hc terminals other than keep_address."""
    killed: list[str] = []
    for term in _list_hc_augment_terminals(runner):
        labels = term.get("labels") or {}
        addr = str(term.get("address") or "")
        if labels.get("augment.role") != "coach" or not addr or addr == keep_address:
            continue
        if term.get("state") == "live":
            runner(["hc", "kill", addr])
            killed.append(addr)
        runner(["hc", "rm", addr])
    return killed


def flush_notes_in_herdr(
    quest_id: str,
    *,
    runner: RunnerFn = default_runner,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> list[str]:
    """Best-effort in-place save (without quitting) for a live Emacs/micro pane before `finish` writes notes.md.

    Ensures any handwritten edits in Emacs/micro are flushed to disk first so:
    1) `upsert_notes_summary` preserves them, and
    2) the editor buffer becomes unmodified and immediately auto-reverts to show the new summary.
    """
    flushed: list[str] = []
    if not shutil.which("hc") and runner is default_runner:
        return flushed
    for term in _list_hc_terminals_by_role("notes", runner, include_all=False):
        if term.get("state") != "live":
            continue
        labels = term.get("labels") or {}
        if labels.get("augment.quest") != quest_id:
            continue
        addr = str(term.get("address") or "")
        editor = _detect_active_editor(term)
        if not addr or not editor:
            continue
        if _is_emacs_editor(editor):
            if runner(["hc", "keys", addr, "ctrl+g", "ctrl+g"]).returncode == 0:
                sleep_fn(0.08)
                if runner(["hc", "keys", addr, "ctrl+x", "ctrl+s"]).returncode == 0:
                    sleep_fn(0.25)
                    flushed.append(addr)
        elif editor == "micro":
            if runner(["hc", "keys", addr, "ctrl+s"]).returncode == 0:
                sleep_fn(0.2)
                flushed.append(addr)
    return flushed


def save_active_notes_in_herdr(
    db: AugmentDB,
    *,
    force: bool = False,
    runner: RunnerFn = default_runner,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> list[str]:
    """Auto-save any open micro/Vim/Neovim notes.md buffer and capture pending Coach session before completing."""
    capture_pending_coach_session(db, runner=runner)
    notes_terms = _list_hc_terminals_by_role("notes", runner, include_all=False)
    addrs = [str(t.get("address") or "") for t in notes_terms if t.get("state") == "live"]
    saved_notes_term = db.get_meta("herdr_notes_terminal")
    if saved_notes_term and saved_notes_term not in addrs:
        addrs.append(saved_notes_term)
    return _save_notes_before_switch(addrs, force=force, runner=runner, sleep_fn=sleep_fn)


def request_coach_summary_in_herdr(
    db: AugmentDB,
    quest: Quest,
    *,
    runner: RunnerFn = default_runner,
) -> dict[str, Any]:
    """Send a one-click wrap-up prompt to the live Coach terminal so it drafts notes.md + cards."""
    sync_coach_instructions(db, quest, sync_workspace_root=True)
    coaches = [t for t in _list_hc_terminals_by_role("coach", runner, include_all=False) if t.get("state") == "live"]
    target: dict[str, Any] | None = None
    for c in coaches:
        if (c.get("labels") or {}).get("augment.quest") == quest.id:
            target = c
            break
    if target is None:
        saved_addr = db.get_meta("herdr_coach_terminal")
        if saved_addr:
            info = _get_hc_terminal(saved_addr, runner)
            if info and info.get("state") == "live":
                target = info
    if target is None and len(coaches) == 1:
        target = coaches[0]
    if target is None:
        raise HerdrError("当前没有运行中的 Coach，请先点「开始学习」打开工作区。")

    addr = str(target.get("address") or "")
    if _terminal_is_working(target):
        raise CoachBusyError(addr, "Coach 正在回答中，请等它回复完再请求写总结。")

    if quest.heptabase_card_id:
        hb_step = (
            f"如当前环境已启用 `heptabase-mcp`，读取并原地更新已绑定的 Heptabase 笔记卡 `{quest.heptabase_card_id}`"
            "（`read_object` + `edit_note_card_content`），保持动机、实现机制与核心问答同步，不要重复建卡。"
        )
    else:
        hb_step = (
            "如当前环境已启用 `heptabase-mcp`，同步保存为 1 张 Heptabase 笔记卡（包含动机、实现机制总结与核心问答）："
            "先调用 `read_space_instructions` 遵循我的空间分类规则，再用 `create_object(objectType='card')` 建卡、"
            "用 `place_whiteboard_objects(destination={'type': 'auto'})` 放入最匹配的 `Topics` 子白板（拿不准时在回复里提议 1–2 个候选白板），"
            f"最后调用 `augment _coach link-heptabase {quest.id} --card-id <id> --whiteboard-id <wb_id>` 绑定。"
        )

    notes_path = quest_dir(quest.id, db.home) / "notes.md"
    if quest.is_done:
        prompt = (
            f"我刚补充聊完已通关课题「{quest.title}」(`{quest.id}`)，已授权你直接执行本次「提炼总结」："
            f"1) 把刚才新讨论的核心收获补充整理进 `{notes_path}`（务必保留我已有的笔记内容，方便我微调）；"
            "2) 如有新的关键盲点或概念，补充提炼 1–2 张核心复习卡片调用 `augment _coach add-card` 写入 FSRS 复习库；"
            f"3) {hb_step}"
            "完成后简短汇报你补充的要点及 Heptabase 同步位置即可。"
        )
    else:
        prompt = (
            f"我懂了，已授权你直接执行当前课题「{quest.title}」(`{quest.id}`) 的一键「提炼总结」收尾（请遵循最新 AGENTS.md，无需再次追问确认）："
            f"1) 基于我们刚才讨论的核心动机（Motivation）与实现机制（Mechanism），起草一份精炼总结写入 `{notes_path}`"
            "（务必保留我已手写的内容，方便我在中栏直接微调）；"
            "2) 提炼 1–2 张核心复习卡片（思想卡/结构卡，每张严格 1 个问号、答案 ≤ 120 字），直接调用 `augment _coach add-card` 写入 FSRS 复习库；"
            "3) 直接调用 `augment _coach pass`（传 `--motivation` 与 `--mechanism`，可选 `--assumptions`/`--boundaries`）将本课题标记为已完成；"
            f"4) {hb_step}"
            "全部完成后简短汇报总结要点、卡片清单与 Heptabase 同步结果即可。"
        )
    sent = runner(["hc", "send", addr, prompt])
    if sent.returncode != 0:
        detail = (sent.stderr or sent.stdout or f"exit {sent.returncode}").strip()
        raise HerdrError(f"向 Coach 发送收尾请求失败: {detail}")

    runner(["herdr-app", "do", "pane.focus", "--terminal", addr])
    return {"ok": True, "quest_id": quest.id, "coach_terminal": addr}


def _cleanup_replaced_terminals(old_terminals: list[str], keep: set[str], runner: RunnerFn) -> None:
    """Clean up detached hc terminals whose panes were just replaced."""
    for addr in old_terminals:
        if not addr or addr in keep:
            continue
        info = _get_hc_terminal(addr, runner)
        if info is None:
            continue
        if info.get("state") == "live":
            runner(["hc", "kill", addr])
        runner(["hc", "rm", addr])



def notes_pane_label(db: AugmentDB, quest: Quest) -> str:
    """Visible middle-pane label: tree order plus title. The file on disk stays notes.md."""
    title = quest.title.strip() or quest.id
    parent = db.get_quest(quest.parent_id) if quest.parent_id else None
    if parent is not None and parent.parent_id:
        prefix = f"{parent.order_index}.{quest.order_index}"
    else:
        prefix = str(quest.order_index)
    return f"{prefix} {title}"


def open_study_in_herdr(
    db: AugmentDB,
    quest: Quest,
    *,
    agent: str | None = None,
    editor: str | None = None,
    open_lab: bool = False,
    force: bool = False,
    new_session: bool = False,
    runner: RunnerFn = default_runner,
    platform: str | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> StudyLaunchResult:
    """Single-workspace switch: one Augment space, one preserved 'Study' tab, at most one live Coach globally.

    Protects unsaved notes.md edits before replacing panes, never closes the dojo tab,
    and binds/resumes each quest's Coach CLI session automatically.
    """
    ensure_herdr_mods_up_to_date()
    qdir = ensure_quest_workspace(db, quest.id)
    coach_root = quests_root(db.home)
    coach_root.mkdir(parents=True, exist_ok=True)
    coach_name = normalize_agent_name(agent or db.get_coach_agent())
    sync_coach_instructions(db, quest, agent=coach_name, sync_workspace_root=True)

    # 1. Guard: refuse to interrupt a working Coach unless confirmed (`force=True`).
    existing_terms = _list_hc_augment_terminals(runner)
    if not force:
        for t in existing_terms:
            labels = t.get("labels") or {}
            if labels.get("augment.role") == "coach" and _terminal_is_working(t):
                raise CoachBusyError(str(t.get("address") or ""))

    # 2. Capture any unbound Coach session for the previous quest BEFORE closing its terminal!
    capture_pending_coach_session(db, runner=runner, platform=platform)

    # 3. Protect notes.md BEFORE touching any pane or closing anything.
    live_notes_terms = [
        str(t.get("address") or "")
        for t in existing_terms
        if t.get("state") == "live" and (t.get("labels") or {}).get("augment.role") == "notes"
    ]
    saved_notes_term = db.get_meta("herdr_notes_terminal")
    if saved_notes_term and saved_notes_term not in live_notes_terms:
        live_notes_terms.append(saved_notes_term)
    _save_notes_before_switch(live_notes_terms, force=force, runner=runner, sleep_fn=sleep_fn)

    # 4. Resolve bound Coach session (resume previous conversation unless --new-session).
    if new_session:
        db.clear_quest_session(quest.id, coach_name, sync_ui=False)

    resume_session_id: str | None = None
    new_session_id: str | None = None
    agy_pre_ids: list[str] | None = None
    bound_id = db.get_quest_session(quest.id, coach_name)

    if coach_name == "agy":
        convs = list_agy_conversations(runner, platform=platform)
        existing_ids = {c.id for c in convs}
        if bound_id and bound_id in existing_ids:
            resume_session_id = bound_id
        else:
            if bound_id:
                db.clear_quest_session(quest.id, coach_name, sync_ui=False)
            agy_pre_ids = [c.id for c in convs]
    elif coach_name in {"claude", "pi"}:
        if bound_id:
            resume_session_id = bound_id
        else:
            new_session_id = str(uuid.uuid4())
    elif coach_name in {"gemini", "codex"}:
        if bound_id:
            resume_session_id = bound_id

    status = ensure_herdr_running(runner=runner, platform=platform)
    if status.get("layout") != AUGMENT_LAYOUT_NAME:
        _run_json(["herdr-app", "do", "layout.switch", "--name", AUGMENT_LAYOUT_NAME], runner=runner)

    ls_data = _run_json(["herdr-app", "ls"], runner=runner)
    saved_space_id = db.get_meta("herdr_space_id")
    saved_tab_id = db.get_meta("herdr_dojo_tab_id")
    space = _find_augment_space(ls_data, saved_space_id)

    chosen_editor = (editor if editor is not None else db.get_notes_editor())
    notes_argv = build_notes_argv(quest, db.home, editor=chosen_editor, platform=platform)
    coach_argv = build_coach_argv(
        db,
        quest,
        agent=coach_name,
        platform=platform,
        resume_session_id=resume_session_id,
        new_session_id=new_session_id,
    )
    old_panes: list[str] = []
    old_terminals: list[str] = []

    if space is None:
        created = _run_json(
            [
                "herdr-app",
                "do",
                "space.new",
                json.dumps(
                    {
                        "name": AUGMENT_SPACE_NAME,
                        "folder": str(qdir),
                        "tab": AUGMENT_DOJO_TAB_NAME,
                        "argv": notes_argv,
                    }
                ),
            ],
            runner=runner,
        )
        space_id = str(created["space"])
        tab_id = str(created["tab"])
        notes_pane = str(created.get("pane") or "")
        notes_terminal = str(created.get("terminal") or "")
        db.set_meta("herdr_space_id", space_id)
    else:
        space_id = str(space["id"])
        db.set_meta("herdr_space_id", space_id)
        if not space.get("active"):
            _run_json(["herdr-app", "do", "space.select", "--id", space_id], runner=runner)

        dojo_tab = _find_dojo_tab(space, saved_tab_id)
        existing_entries = (dojo_tab.get("terminals") or []) if dojo_tab else []
        old_panes = [str(item["pane"]) for item in existing_entries if item.get("pane")]
        old_terminals = [str(item["terminal"]) for item in existing_entries if item.get("terminal")]

        if dojo_tab is not None and old_panes:
            # Preserve the existing 'Study' tab: open new notes & Coach panes in it, then close old panes.
            tab_id = str(dojo_tab["id"])
            if not dojo_tab.get("active"):
                _run_json(["herdr-app", "do", "tab.select", "--id", tab_id], runner=runner)
            if dojo_tab.get("name") != AUGMENT_DOJO_TAB_NAME:
                runner(["herdr-app", "do", "tab.rename", "--id", tab_id, "--name", AUGMENT_DOJO_TAB_NAME])

            runner(["herdr-app", "do", "pane.focus", "--pane", old_panes[-1]])
            notes_created = _run_json(
                [
                    "herdr-app",
                    "do",
                    "terminal.open",
                    json.dumps(
                        {
                            "place": "right",
                            "folder": str(qdir),
                            "name": notes_pane_label(db, quest),
                            "argv": notes_argv,
                        }
                    ),
                ],
                runner=runner,
            )
            notes_pane = str(notes_created.get("pane") or "")
            notes_terminal = str(notes_created.get("terminal") or "")
        else:
            created = _run_json(
                [
                    "herdr-app",
                    "do",
                    "tab.new",
                    json.dumps(
                        {
                            "space": space_id,
                            "name": AUGMENT_DOJO_TAB_NAME,
                            "folder": str(qdir),
                            "argv": notes_argv,
                        }
                    ),
                ],
                runner=runner,
            )
            tab_id = str(created["tab"])
            notes_pane = str(created.get("pane") or "")
            notes_terminal = str(created.get("terminal") or "")

    if not notes_pane or not notes_terminal:
        ls_after = _run_json(["herdr-app", "ls"], runner=runner)
        sp_after = _find_augment_space(ls_after, space_id)
        if sp_after:
            tb_after = _find_dojo_tab(sp_after, tab_id)
            if tb_after:
                entries = tb_after.get("terminals") or []
                if entries:
                    if not notes_pane:
                        notes_pane = str(entries[-1].get("pane") or "")
                    if not notes_terminal:
                        notes_terminal = str(entries[-1].get("terminal") or "")
    if not notes_pane:
        st_after = herdr_status(runner) or {}
        notes_pane = str(st_after.get("focused_pane") or "")
    if notes_pane:
        runner(["herdr-app", "do", "pane.rename", "--pane", notes_pane, "--name", notes_pane_label(db, quest)])
    if notes_terminal:
        runner(["hc", "label", notes_terminal, "augment.role=notes", f"augment.quest={quest.id}"])

    # Close previous panes BEFORE opening Coach so `notes_pane` expands to 100% width first
    # (preserving the 'Study' tab because `notes_pane` is already inside it). Splitting Coach
    # from a full-width `notes_pane` guarantees a clean 50/50 split on every quest switch
    # instead of shrinking Coach into a narrow sliver.
    for old_pane in old_panes:
        if old_pane and old_pane != notes_pane:
            runner(["herdr-app", "do", "pane.close", "--pane", old_pane])

    if notes_pane:
        runner(["herdr-app", "do", "pane.focus", "--pane", notes_pane])

    # Open Coach pane to the right of the full-width notes pane (50/50 split),
    # rooted in the shared `quests/` workspace so the user only grants folder trust ONCE.
    coach_created = _run_json(
        [
            "herdr-app",
            "do",
            "terminal.open",
            json.dumps(
                {
                    "place": "right",
                    "folder": str(coach_root),
                    "name": f"Coach · {coach_name}",
                    "argv": coach_argv,
                }
            ),
        ],
        runner=runner,
    )
    coach_pane = str(coach_created.get("pane") or "")
    coach_terminal = str(coach_created.get("terminal") or "")
    if coach_pane:
        runner(["herdr-app", "do", "pane.rename", "--pane", coach_pane, "--name", f"Coach · {coach_name}"])
    if coach_terminal:
        runner(["hc", "label", coach_terminal, "augment.role=coach", f"augment.quest={quest.id}"])

    # Optionally open a lab/ shell beneath notes.md.
    lab_pane: str | None = None
    lab_terminal: str | None = None
    if open_lab and notes_pane:
        runner(["herdr-app", "do", "pane.focus", "--pane", notes_pane])
        lab_dir = quest_dir(quest.id, db.home) / "lab"
        lab_dir.mkdir(parents=True, exist_ok=True)
        lab_created = _run_json(
            [
                "herdr-app",
                "do",
                "terminal.open",
                json.dumps({"place": "down", "folder": str(lab_dir), "name": "lab/"}),
            ],
            runner=runner,
        )
        lab_pane = str(lab_created.get("pane") or "") or None
        lab_terminal = str(lab_created.get("terminal") or "") or None
        if lab_pane:
            runner(["herdr-app", "do", "pane.rename", "--pane", lab_pane, "--name", "lab/"])
        if lab_terminal:
            runner(["hc", "label", lab_terminal, "augment.role=lab", f"augment.quest={quest.id}"])

    # Sweep extra Coaches and clean up replaced pane terminals so no ghost shells/Coaches remain.
    killed_coaches = _sweep_extra_coaches(coach_terminal or None, runner)
    keep_terms = {t for t in (notes_terminal, coach_terminal, lab_terminal) if t}
    _cleanup_replaced_terminals(old_terminals, keep_terms, runner)

    if coach_pane:
        runner(["herdr-app", "do", "pane.focus", "--pane", coach_pane])

    # Persist session binding or pending capture snapshot for the newly launched Coach.
    if coach_name == "agy":
        if agy_pre_ids is not None:
            db.set_meta("herdr_coach_pending_quest", quest.id)
            db.set_meta("herdr_coach_pending_agent", "agy")
            db.set_meta("herdr_coach_pre_ids", json.dumps(agy_pre_ids))
        else:
            db.set_meta("herdr_coach_pending_quest", None)
            db.set_meta("herdr_coach_pending_agent", None)
            db.set_meta("herdr_coach_pre_ids", None)
    elif new_session_id:
        db.set_quest_session(quest.id, coach_name, new_session_id, sync_ui=False)
    elif coach_name == "gemini" and not resume_session_id:
        db.set_quest_session(quest.id, coach_name, "latest", sync_ui=False)
    elif coach_name == "codex" and not resume_session_id:
        db.set_quest_session(quest.id, coach_name, "last", sync_ui=False)

    db.set_meta("herdr_dojo_tab_id", tab_id)
    db.set_meta("herdr_notes_terminal", notes_terminal or None)
    db.set_meta("herdr_coach_terminal", coach_terminal or None)
    db.set_current_quest_id(quest.id, sync_ui=True)
    return StudyLaunchResult(
        quest_id=quest.id,
        space_id=space_id,
        tab_id=tab_id,
        notes_pane=notes_pane or None,
        notes_terminal=notes_terminal or None,
        coach_pane=coach_pane or None,
        coach_terminal=coach_terminal or None,
        lab_pane=lab_pane,
        killed_coaches=killed_coaches,
        resumed_session_id=resume_session_id,
    )

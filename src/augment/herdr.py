"""Cross-platform Herdr desktop app (`herdr-app`) and `herdr-core` (`hc`) integration."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from augment.coach import build_coach_argv, build_notes_argv, normalize_agent_name, sync_coach_instructions
from augment.db import AugmentDB
from augment.models import Quest
from augment.paths import herdr_app_home, herdr_dir, quest_dir
from augment.workspace import ensure_quest_workspace

AUGMENT_LAYOUT_NAME = "augment"
AUGMENT_SPACE_NAME = "Augment"
AUGMENT_MODS = ("augment-map", "augment-add", "augment-review")


class HerdrError(RuntimeError):
    """Raised when a herdr-app or hc operation fails."""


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
    reused_tab: bool
    notes_pane: str | None = None
    notes_terminal: str | None = None
    coach_pane: str | None = None
    coach_terminal: str | None = None
    lab_pane: str | None = None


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
    """Return `herdr-app status` JSON, or None if the app window is not running."""
    out = runner(["herdr-app", "status"])
    if out.returncode != 0:
        return None
    try:
        return json.loads(out.stdout)
    except json.JSONDecodeError:
        return None


def _launch_herdr_app(*, platform: str | None = None) -> None:
    """Launch Herdr desktop app in a platform-appropriate detached manner."""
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
        raise HerdrError("未找到 `herdr-app` 或 Herdr.app，请先从 https://herdr.dev 安装 Herdr 桌面版。")

    if plat.startswith("win"):
        exe = herdr_bin
        if not exe:
            local_appdata = os.environ.get("LOCALAPPDATA")
            if local_appdata:
                candidate = Path(local_appdata) / "Programs" / "herdr-app" / "herdr-app.exe"
                if candidate.exists():
                    exe = str(candidate)
        if not exe:
            raise HerdrError("未找到 `herdr-app`，请先从 https://herdr.dev 安装 Herdr 桌面版。")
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

    # Linux and other Unix platforms
    if not herdr_bin:
        raise HerdrError("未找到 `herdr-app`，请先从 https://herdr.dev 安装 Herdr 桌面版。")
    subprocess.Popen(
        [herdr_bin],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def ensure_herdr_running(
    *,
    timeout: float = 10.0,
    runner: RunnerFn = default_runner,
    platform: str | None = None,
) -> dict[str, Any]:
    """Ensure Herdr desktop app is running and responsive."""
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
    """Translate keys.json shortcuts to the host platform's Herdr modifier convention.

    `herdr/keys.json` stores portable `ctrl-shift-*` defaults (valid on Windows,
    Linux, and macOS). On macOS, `augment install-herdr` maps them to native
    `cmd-shift-*` / `cmd-b` to match Herdr's macOS default keys.json.
    """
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
    """Compare desired Augment keybindings against existing Herdr keys.json."""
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
    """Merge Augment keybindings into target keys.json and write atomically."""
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


def sync_herdr_files(
    *,
    source_root: Path | None = None,
    target_home: Path | None = None,
) -> tuple[Path, dict[str, Path]]:
    """Copy layout and mods from `herdr/` into the Herdr app config directory."""
    src = (source_root or herdr_dir()).resolve()
    dst = (target_home or herdr_app_home()).resolve()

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
    """Run `herdr-app check` against every installed Augment mod."""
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
    src = (source_root or herdr_dir()).resolve()
    dst = (target_home or herdr_app_home(platform=platform)).resolve()
    layout_path, mod_paths = sync_herdr_files(source_root=src, target_home=dst)

    src_keys_path = src / "keys.json"
    dst_keys_path = dst / "keys.json"
    raw_keys = json.loads(src_keys_path.read_text(encoding="utf-8")) if src_keys_path.exists() else {}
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


def ensure_herdr_installed_minimal(
    *,
    source_root: Path | None = None,
    target_home: Path | None = None,
) -> None:
    """Ensure layout and mods exist in Herdr config home without touching keys.json."""
    dst = (target_home or herdr_app_home()).resolve()
    layout_ok = (dst / "layouts" / f"{AUGMENT_LAYOUT_NAME}.json").exists()
    mods_ok = all((dst / "mods" / m / "main.js").exists() for m in AUGMENT_MODS)
    if not (layout_ok and mods_ok):
        sync_herdr_files(source_root=source_root, target_home=dst)


def _tab_name_for_quest(quest: Quest) -> str:
    short = quest.title if len(quest.title) <= 24 else quest.title[:23] + "…"
    return f"[{quest.id}] {short}"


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


def _find_quest_tab(space: dict[str, Any], quest: Quest) -> dict[str, Any] | None:
    tabs = space.get("tabs") or []
    if quest.herdr_tab_id:
        for tab in tabs:
            if tab.get("id") == quest.herdr_tab_id:
                return tab
    prefix = f"[{quest.id}] "
    for tab in tabs:
        name = tab.get("name") or ""
        if name == quest.id or name.startswith(prefix):
            return tab
    return None


def open_study_in_herdr(
    db: AugmentDB,
    quest: Quest,
    *,
    agent: str | None = None,
    open_lab: bool = False,
    runner: RunnerFn = default_runner,
    platform: str | None = None,
) -> StudyLaunchResult:
    """Switch Herdr to the 3-column Augment layout and open/select the quest's tab."""
    ensure_herdr_installed_minimal()
    qdir = ensure_quest_workspace(db, quest.id)
    coach_name = normalize_agent_name(agent or db.get_coach_agent())
    sync_coach_instructions(db, quest, agent=coach_name)

    status = ensure_herdr_running(runner=runner, platform=platform)
    if status.get("layout") != AUGMENT_LAYOUT_NAME:
        _run_json(["herdr-app", "do", "layout.switch", "--name", AUGMENT_LAYOUT_NAME], runner=runner)

    ls_data = _run_json(["herdr-app", "ls"], runner=runner)
    saved_space_id = db.get_meta("herdr_space_id")
    space = _find_augment_space(ls_data, saved_space_id)

    if space is not None:
        space_id = str(space["id"])
        db.set_meta("herdr_space_id", space_id)
        if not space.get("active"):
            _run_json(["herdr-app", "do", "space.select", "--id", space_id], runner=runner)
        existing_tab = _find_quest_tab(space, quest)
        if existing_tab is not None:
            tab_id = str(existing_tab["id"])
            if not existing_tab.get("active"):
                _run_json(["herdr-app", "do", "tab.select", "--id", tab_id], runner=runner)
            db.update_quest(quest.id, herdr_tab_id=tab_id, sync_ui=False)
            db.set_current_quest_id(quest.id, sync_ui=True)
            return StudyLaunchResult(
                quest_id=quest.id,
                space_id=space_id,
                tab_id=tab_id,
                reused_tab=True,
                coach_terminal=quest.coach_terminal,
            )

    tab_name = _tab_name_for_quest(quest)
    notes_argv = build_notes_argv(quest, db.home, platform=platform)
    coach_argv = build_coach_argv(db, quest, agent=coach_name, platform=platform)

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
                        "tab": tab_name,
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
        created = _run_json(
            [
                "herdr-app",
                "do",
                "tab.new",
                json.dumps(
                    {
                        "space": space_id,
                        "name": tab_name,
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

    if not notes_pane:
        st_after = herdr_status(runner) or {}
        notes_pane = str(st_after.get("focused_pane") or "")
    if notes_pane:
        runner(["herdr-app", "do", "pane.rename", "--pane", notes_pane, "--name", "notes.md"])
    if notes_terminal:
        runner(["hc", "label", notes_terminal, "augment.role=notes", f"augment.quest={quest.id}"])

    # Open Coach pane on the right (full height of the tab).
    coach_created = _run_json(
        [
            "herdr-app",
            "do",
            "terminal.open",
            json.dumps(
                {
                    "place": "right",
                    "folder": str(qdir),
                    "name": f"Coach ({coach_name})",
                    "argv": coach_argv,
                }
            ),
        ],
        runner=runner,
    )
    coach_pane = str(coach_created.get("pane") or "")
    coach_terminal = str(coach_created.get("terminal") or "")
    if coach_pane:
        runner(
            ["herdr-app", "do", "pane.rename", "--pane", coach_pane, "--name", f"Coach ({coach_name})"]
        )
    if coach_terminal:
        runner(["hc", "label", coach_terminal, "augment.role=coach", f"augment.quest={quest.id}"])

    # Optionally open a dedicated lab/ shell right under notes.md.
    lab_pane: str | None = None
    if open_lab and notes_pane:
        runner(["herdr-app", "do", "pane.focus", "--pane", notes_pane])
        lab_dir = quest_dir(quest.id, db.home) / "lab"
        lab_dir.mkdir(parents=True, exist_ok=True)
        lab_created = _run_json(
            [
                "herdr-app",
                "do",
                "terminal.open",
                json.dumps(
                    {
                        "place": "down",
                        "folder": str(lab_dir),
                        "name": "lab/",
                    }
                ),
            ],
            runner=runner,
        )
        lab_pane = str(lab_created.get("pane") or "") or None
        if lab_pane:
            runner(["herdr-app", "do", "pane.rename", "--pane", lab_pane, "--name", "lab/"])

    if coach_pane:
        runner(["herdr-app", "do", "pane.focus", "--pane", coach_pane])

    db.update_quest(
        quest.id,
        herdr_tab_id=tab_id,
        coach_terminal=coach_terminal or None,
        sync_ui=False,
    )
    db.set_current_quest_id(quest.id, sync_ui=True)
    return StudyLaunchResult(
        quest_id=quest.id,
        space_id=space_id,
        tab_id=tab_id,
        reused_tab=False,
        notes_pane=notes_pane or None,
        notes_terminal=notes_terminal or None,
        coach_pane=coach_pane or None,
        coach_terminal=coach_terminal or None,
        lab_pane=lab_pane,
    )

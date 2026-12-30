"""Single-Dojo orchestration: quest switching, Coach launch/session binding, and notes protection."""

from __future__ import annotations

import json
import re
import shutil
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable

from augment.coach import (
    build_coach_argv,
    build_notes_argv,
    build_opening_prompt,
    ensure_shared_coach_instructions,
    normalize_agent_name,
)
from augment.db import AugmentDB
from augment.herdr.client import AgyConversation, HerdrClient, HerdrError, RunnerFn, default_runner
from augment.herdr.install import (
    AUGMENT_DOJO_TAB_NAME,
    AUGMENT_LAYOUT_NAME,
    AUGMENT_SPACE_NAME,
    ensure_herdr_mods_up_to_date,
)
from augment.models import Quest
from augment.paths import quest_dir, quests_root
from augment.platform import emacsclient_binary
from augment.workspace import ensure_quest_workspace

_VIM_EDITORS = frozenset({"vim", "nvim", "vi"})
_KNOWN_SHELLS = frozenset({"", "zsh", "bash", "sh", "fish", "pwsh", "powershell", "cmd", "shell", "hc", "ls"})
_SOCKET_MISSING_RE = re.compile(r"can't find socket|no such file|not found|connection refused", re.IGNORECASE)
_VIM_ERROR_RE = re.compile(
    r"\bE\d+:|readonly|read-only|Can't open file|No write since last change"
    r"|Save file|Really exit|Permission denied|Cannot write|Saving file failed",
    re.IGNORECASE,
)


def _is_emacs_editor(name: str) -> bool:
    return name in {"emacs", "emacsclient"} or name.startswith("emacs-")


def _emacs_server_name(term_info: dict[str, Any]) -> str | None:
    fg = term_info.get("foreground")
    if isinstance(fg, dict):
        pid = fg.get("pid")
        if isinstance(pid, int) and pid > 0:
            return f"augment-{pid}"
    return None


def _emacsclient_eval(server: str, expr: str, runner: RunnerFn) -> CommandOutput:
    return runner([emacsclient_binary(), "-s", server, "--eval", expr])


def _normalize_proc_name(raw: str | None) -> str:
    text = (raw or "").strip()
    if not text:
        return ""
    name = text.replace("\\", "/").rsplit("/", 1)[-1].lower()
    return name[:-4] if name.endswith(".exe") else name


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


def _agy_title_matches_opening(title: str, opening: str) -> bool:
    """Verify a newly created agy conversation title matches the start of our opening prompt."""
    clean_title = " ".join(title.split()).strip().lower().rstrip(".… ")
    clean_opening = " ".join(opening.split()).strip().lower()
    if not clean_title or not clean_opening:
        return False
    prefix_len = min(12, len(clean_opening), len(clean_title))
    return clean_opening.startswith(clean_title) or clean_title.startswith(clean_opening[:prefix_len])


def _parse_agy_modified_at(raw: str) -> datetime | None:
    clean = (raw or "").strip()
    if not clean:
        return None
    try:
        local_tz = datetime.now().astimezone().tzinfo
        return datetime.strptime(clean, "%Y-%m-%d %H:%M").replace(tzinfo=local_tz)
    except ValueError:
        return None


def _is_modified_after_launch(conv: AgyConversation, started_at_iso: str) -> bool:
    """Check whether agy's minute-precision local timestamp is at or after the launch minute."""
    if not started_at_iso:
        return False
    mod_dt = _parse_agy_modified_at(conv.modified_at)
    if mod_dt is None:
        return False
    try:
        started = datetime.fromisoformat(started_at_iso)
        started = started.replace(tzinfo=mod_dt.tzinfo) if started.tzinfo is None else started.astimezone(mod_dt.tzinfo)
    except ValueError:
        return False
    return mod_dt >= started.replace(second=0, microsecond=0)


def _clear_pending_coach_meta(db: AugmentDB) -> None:
    db.set_meta("herdr_coach_pending_quest", None)
    db.set_meta("herdr_coach_pending_agent", None)
    db.set_meta("herdr_coach_pre_ids", None)
    db.set_meta("herdr_coach_pending_opening", None)
    db.set_meta("herdr_coach_pending_started_at", None)


def _agy_titles_equal(title_a: str, title_b: str) -> bool:
    """Compare two agy titles (tolerating whitespace normalization and trailing ellipsis truncation)."""
    a = " ".join(title_a.split()).strip().lower().rstrip(".… ")
    b = " ".join(title_b.split()).strip().lower().rstrip(".… ")
    if not a or not b:
        return False
    return a == b or a.startswith(b) or b.startswith(a)


def _live_terminal_title(client: HerdrClient, terminal_addr: str | None) -> str:
    if not terminal_addr:
        return ""
    info = client.hc_get(terminal_addr)
    if not isinstance(info, dict):
        return ""
    status = info.get("status")
    if isinstance(status, dict) and isinstance(status.get("title"), str):
        return status["title"].strip()
    return ""


def _agy_conv_matches(conv: AgyConversation, *, opening: str, live_title: str) -> bool:
    if live_title and _agy_titles_equal(conv.title, live_title):
        return True
    return _agy_title_matches_opening(conv.title, opening)


def _poll_bind_agy_session(
    client: HerdrClient,
    coach_terminal: str,
    pre_ids: set[str],
    opening: str,
    *,
    sleep_fn: Callable[[float], None] = time.sleep,
    max_attempts: int = 20,
    interval: float = 0.5,
) -> str | None:
    """Short-poll `agy conversations list` right after `hc send` matching opening prefix or live `hc get` title."""
    for attempt in range(max_attempts):
        if attempt > 0:
            sleep_fn(interval)
        live_title = _live_terminal_title(client, coach_terminal)
        convs = client.list_agy_conversations()
        matched = [
            c for c in convs
            if c.id not in pre_ids and _agy_conv_matches(c, opening=opening, live_title=live_title)
        ]
        if matched:
            active_new = [c for c in matched if c.status == "active"]
            return (active_new[-1] if active_new else matched[-1]).id
    return None


def capture_pending_coach_session(
    db: AugmentDB,
    *,
    quest_id: str | None = None,
    runner: RunnerFn = default_runner,
    platform: str | None = None,
) -> str | None:
    """Fallback bind on quest switch: match live hc title / opening prefix, or bind if 1 post-launch session appeared."""
    pending_quest = db.get_meta("herdr_coach_pending_quest")
    pending_agent = db.get_meta("herdr_coach_pending_agent")
    pending_opening = db.get_meta("herdr_coach_pending_opening") or ""
    pending_started_at = db.get_meta("herdr_coach_pending_started_at") or ""
    target_quest = quest_id or pending_quest
    if not target_quest or (pending_quest and target_quest != pending_quest):
        return None
    if pending_agent != "agy":
        return None
    if db.get_quest(target_quest) is None:
        _clear_pending_coach_meta(db)
        return None

    try:
        pre_ids = set(json.loads(db.get_meta("herdr_coach_pre_ids") or "[]"))
    except json.JSONDecodeError:
        pre_ids = set()

    client = HerdrClient(runner, platform=platform)
    live_title = _live_terminal_title(client, db.get_meta("herdr_coach_terminal"))
    convs = client.list_agy_conversations()
    new_convs = [c for c in convs if c.id not in pre_ids]
    if not new_convs:
        return None

    matched = [c for c in new_convs if _agy_conv_matches(c, opening=pending_opening, live_title=live_title)]
    if matched:
        active_new = [c for c in matched if c.status == "active"]
        picked = active_new[-1] if active_new else matched[-1]
    elif len(new_convs) == 1 and _is_modified_after_launch(new_convs[0], pending_started_at):
        picked = new_convs[0]
    else:
        return None

    db.set_quest_session(target_quest, "agy", picked.id)
    _clear_pending_coach_meta(db)
    return picked.id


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


def _wait_editor_exit(
    client: HerdrClient,
    addr: str,
    editor: str,
    max_polls: int,
    sleep_fn: Callable[[float], None],
) -> None:
    for _ in range(max_polls):
        sleep_fn(0.1)
        after = client.hc_get(addr)
        if after is None or after.get("state") != "live" or _detect_active_editor(after) is None:
            return
    tail_out = client.hc_read(addr, lines=6)
    tail_lines = [
        ln.strip()
        for ln in (tail_out.stdout or "").splitlines()
        if ln.strip() and not ln.strip().startswith("[hc]")
    ]
    detail = next((ln for ln in reversed(tail_lines) if _VIM_ERROR_RE.search(ln)), "")
    if not detail and tail_lines:
        detail = tail_lines[-1][:80]
    raise NotesSaveError(addr, editor, detail or "编辑器未退出，可能存在未保存缓冲区或只读限制")


def _send_key_sequence(
    client: HerdrClient,
    addr: str,
    editor: str,
    sequence: list[tuple[list[str], str]],
    sleep_fn: Callable[[float], None],
) -> None:
    for step, (keys, error) in enumerate(sequence):
        if step:
            sleep_fn(0.12)
        sent = client.hc_keys(addr, *keys)
        if sent.returncode != 0:
            detail = (sent.stderr or sent.stdout).strip()
            raise NotesSaveError(addr, editor, detail or error)


def _save_notes_before_switch(
    notes_terminals: list[str],
    *,
    force: bool = False,
    runner: RunnerFn = default_runner,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> list[str]:
    """Ensure unsaved notes.md buffers are safely written before replacing the notes pane.

    Emacs uses explicit `emacsclient -s augment-<pid> --eval "(augment--save-and-quit)"`
    (falling back to keystrokes only when the server socket is unavailable).
    micro and vim/nvim keep minimal basic support.
    """
    client = HerdrClient(runner)
    saved: list[str] = []
    seen: set[str] = set()
    for addr in notes_terminals:
        if not addr or addr in seen:
            continue
        seen.add(addr)
        info = client.hc_get(addr)
        if not info:
            continue
        editor = _detect_active_editor(info)
        if not editor:
            continue

        if _is_emacs_editor(editor):
            server = _emacs_server_name(info)
            used_client = False
            if server:
                eval_res = _emacsclient_eval(server, "(augment--save-and-quit)", runner)
                if eval_res.returncode == 0:
                    used_client = True
                else:
                    err_text = (eval_res.stderr or eval_res.stdout).strip()
                    if err_text and not _SOCKET_MISSING_RE.search(err_text):
                        raise NotesSaveError(addr, editor, err_text)
            if not used_client:
                _send_key_sequence(
                    client,
                    addr,
                    editor,
                    [
                        (["ctrl+g", "ctrl+g"], "无法取消 Emacs 当前输入状态"),
                        (["ctrl+x", "ctrl+s"], "无法向 Emacs 发送保存指令"),
                        (["ctrl+x", "ctrl+c"], "无法向 Emacs 发送退出指令"),
                    ],
                    sleep_fn,
                )
            _wait_editor_exit(client, addr, editor, 50, sleep_fn)
            saved.append(addr)
        elif editor in _VIM_EDITORS or editor == "micro":
            seq = (
                [(["ctrl+s"], "无法向编辑器发送保存指令"), (["ctrl+q"], "无法向编辑器发送退出指令")]
                if editor == "micro"
                else [(["esc", "esc"], "无法向编辑器发送 Esc"), (["shift+z", "shift+z"], "无法向编辑器发送保存退出指令")]
            )
            _send_key_sequence(client, addr, editor, seq, sleep_fn)
            _wait_editor_exit(client, addr, editor, 25, sleep_fn)
            saved.append(addr)
        elif not force:
            raise NotesUnsavedError(addr, editor)
    return saved


def flush_notes_in_herdr(
    quest_id: str,
    *,
    runner: RunnerFn = default_runner,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> list[str]:
    """Best-effort in-place save (without quitting) for a live Emacs/micro pane before `finish` writes notes.md."""
    flushed: list[str] = []
    if not shutil.which("hc") and runner is default_runner:
        return flushed
    client = HerdrClient(runner)
    for term in client.hc_ls_by_role("notes", include_all=False):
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
            server = _emacs_server_name(term)
            if server and _emacsclient_eval(server, "(augment--save-notes-now)", runner).returncode == 0:
                flushed.append(addr)
                continue
            if client.hc_keys(addr, "ctrl+g", "ctrl+g").returncode == 0:
                sleep_fn(0.08)
                if client.hc_keys(addr, "ctrl+x", "ctrl+s").returncode == 0:
                    sleep_fn(0.25)
                    flushed.append(addr)
        elif editor == "micro":
            if client.hc_keys(addr, "ctrl+s").returncode == 0:
                sleep_fn(0.2)
                flushed.append(addr)
    return flushed


def _sweep_extra_coaches(keep_address: str | None, client: HerdrClient) -> list[str]:
    killed: list[str] = []
    for term in client.hc_list_augment_terminals():
        labels = term.get("labels") or {}
        addr = str(term.get("address") or "")
        if labels.get("augment.role") != "coach" or not addr or addr == keep_address:
            continue
        if term.get("state") == "live":
            client.hc_kill(addr)
            killed.append(addr)
        client.hc_rm(addr)
    return killed


def _cleanup_replaced_terminals(old_terminals: list[str], keep: set[str], client: HerdrClient) -> None:
    for addr in old_terminals:
        if not addr or addr in keep:
            continue
        info = client.hc_get(addr)
        if info is None:
            continue
        if info.get("state") == "live":
            client.hc_kill(addr)
        client.hc_rm(addr)


def notes_pane_label(db: AugmentDB, quest: Quest) -> str:
    """Visible middle-pane label: tree order plus title. The file on disk stays notes.md."""
    title = quest.title.strip() or quest.id
    parent = db.get_quest(quest.parent_id) if quest.parent_id else None
    prefix = f"{parent.order_index}.{quest.order_index}" if (parent is not None and parent.parent_id) else str(quest.order_index)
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
    """Single-workspace switch: one Augment space, one preserved 'Study' tab, at most one live Coach globally."""
    ensure_herdr_mods_up_to_date()
    qdir = ensure_quest_workspace(db, quest.id)
    coach_root = quests_root(db.home)
    coach_root.mkdir(parents=True, exist_ok=True)
    coach_name = normalize_agent_name(agent or db.get_coach_agent())
    ensure_shared_coach_instructions(db.home, agent=coach_name)

    client = HerdrClient(runner, platform=platform)

    # 1. Guard: refuse to interrupt a working Coach unless confirmed (`force=True`).
    existing_terms = client.hc_list_augment_terminals()
    if not force:
        for t in existing_terms:
            labels = t.get("labels") or {}
            if labels.get("augment.role") == "coach" and _terminal_is_working(t):
                raise CoachBusyError(str(t.get("address") or ""))

    # 2. Capture any unbound Coach session for the previous quest BEFORE closing its terminal.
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
        db.clear_quest_session(quest.id, coach_name)

    resume_session_id: str | None = None
    new_session_id: str | None = None
    agy_pre_ids: list[str] | None = None
    bound_id = db.get_quest_session(quest.id, coach_name)

    if coach_name == "agy":
        convs = client.list_agy_conversations()
        existing_ids = {c.id for c in convs}
        if bound_id and bound_id in existing_ids:
            resume_session_id = bound_id
        else:
            if bound_id:
                db.clear_quest_session(quest.id, coach_name)
            agy_pre_ids = [c.id for c in convs]
    elif coach_name in {"claude", "pi"}:
        if bound_id:
            resume_session_id = bound_id
        else:
            new_session_id = str(uuid.uuid4())
    elif coach_name in {"gemini", "codex"} and bound_id:
        resume_session_id = bound_id

    status = client.ensure_running()
    if status.get("layout") != AUGMENT_LAYOUT_NAME:
        client.do_flags("layout.switch", "--name", AUGMENT_LAYOUT_NAME, required=True)

    ls_data = client.ls()
    saved_space_id = db.get_meta("herdr_space_id")
    saved_tab_id = db.get_meta("herdr_dojo_tab_id")
    space = _find_augment_space(ls_data, saved_space_id)

    chosen_editor = editor if editor is not None else db.get_notes_editor()
    notes_argv = build_notes_argv(quest, db.home, editor=chosen_editor, platform=platform)
    coach_argv = build_coach_argv(
        coach_name,
        resume_session_id=resume_session_id,
        new_session_id=new_session_id,
    )
    opening_prompt = None if resume_session_id else build_opening_prompt(db, quest)
    old_panes: list[str] = []
    old_terminals: list[str] = []

    if space is None:
        created = client.do(
            "space.new",
            {
                "name": AUGMENT_SPACE_NAME,
                "folder": str(qdir),
                "tab": AUGMENT_DOJO_TAB_NAME,
                "argv": notes_argv,
            },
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
            client.do_flags("space.select", "--id", space_id, required=True)

        dojo_tab = _find_dojo_tab(space, saved_tab_id)
        existing_entries = (dojo_tab.get("terminals") or []) if dojo_tab else []
        old_panes = [str(item["pane"]) for item in existing_entries if item.get("pane")]
        old_terminals = [str(item["terminal"]) for item in existing_entries if item.get("terminal")]

        if dojo_tab is not None and old_panes:
            tab_id = str(dojo_tab["id"])
            if not dojo_tab.get("active"):
                client.do_flags("tab.select", "--id", tab_id, required=True)
            if dojo_tab.get("name") != AUGMENT_DOJO_TAB_NAME:
                client.do_flags("tab.rename", "--id", tab_id, "--name", AUGMENT_DOJO_TAB_NAME)

            client.do_flags("pane.focus", "--pane", old_panes[-1])
            notes_created = client.do(
                "terminal.open",
                {
                    "place": "right",
                    "folder": str(qdir),
                    "name": notes_pane_label(db, quest),
                    "argv": notes_argv,
                },
            )
            notes_pane = str(notes_created.get("pane") or "")
            notes_terminal = str(notes_created.get("terminal") or "")
        else:
            created = client.do(
                "tab.new",
                {
                    "space": space_id,
                    "name": AUGMENT_DOJO_TAB_NAME,
                    "folder": str(qdir),
                    "argv": notes_argv,
                },
            )
            tab_id = str(created["tab"])
            notes_pane = str(created.get("pane") or "")
            notes_terminal = str(created.get("terminal") or "")

    if not notes_pane or not notes_terminal:
        ls_after = client.ls()
        sp_after = _find_augment_space(ls_after, space_id)
        tb_after = _find_dojo_tab(sp_after, tab_id) if sp_after else None
        entries = (tb_after.get("terminals") or []) if tb_after else []
        if entries:
            notes_pane = notes_pane or str(entries[-1].get("pane") or "")
            notes_terminal = notes_terminal or str(entries[-1].get("terminal") or "")
    if not notes_pane:
        notes_pane = str((client.status() or {}).get("focused_pane") or "")
    if notes_pane:
        client.do_flags("pane.rename", "--pane", notes_pane, "--name", notes_pane_label(db, quest))
    if notes_terminal:
        client.hc_label(notes_terminal, "augment.role=notes", f"augment.quest={quest.id}")

    # Close previous panes BEFORE opening Coach so `notes_pane` expands to 100% width first
    # (keeping the single 'Study' tab alive) and splitting Coach guarantees an exact 50/50 split.
    for old_pane in old_panes:
        if old_pane and old_pane != notes_pane:
            client.do_flags("pane.close", "--pane", old_pane)

    if notes_pane:
        client.do_flags("pane.focus", "--pane", notes_pane)

    coach_started_at = datetime.now().astimezone().isoformat()
    immediate_agy_sid: str | None = None
    coach_created = client.do(
        "terminal.open",
        {
            "place": "right",
            "folder": str(coach_root),
            "name": f"Coach · {coach_name}",
            "argv": coach_argv,
        },
    )
    coach_pane = str(coach_created.get("pane") or "")
    coach_terminal = str(coach_created.get("terminal") or "")
    if coach_pane:
        client.do_flags("pane.rename", "--pane", coach_pane, "--name", f"Coach · {coach_name}")
    if coach_terminal:
        client.hc_label(coach_terminal, "augment.role=coach", f"augment.quest={quest.id}")
        if opening_prompt:
            client.hc_wait(coach_terminal, timeout=15)
            send_res = client.hc_send(coach_terminal, opening_prompt)
            if send_res.returncode == 0 and coach_name == "agy" and agy_pre_ids is not None:
                immediate_agy_sid = _poll_bind_agy_session(
                    client,
                    coach_terminal,
                    set(agy_pre_ids),
                    opening_prompt,
                    sleep_fn=sleep_fn,
                )

    lab_pane: str | None = None
    lab_terminal: str | None = None
    if open_lab and notes_pane:
        client.do_flags("pane.focus", "--pane", notes_pane)
        lab_dir = quest_dir(quest.id, db.home) / "lab"
        lab_dir.mkdir(parents=True, exist_ok=True)
        lab_created = client.do("terminal.open", {"place": "down", "folder": str(lab_dir), "name": "lab/"})
        lab_pane = str(lab_created.get("pane") or "") or None
        lab_terminal = str(lab_created.get("terminal") or "") or None
        if lab_pane:
            client.do_flags("pane.rename", "--pane", lab_pane, "--name", "lab/")
        if lab_terminal:
            client.hc_label(lab_terminal, "augment.role=lab", f"augment.quest={quest.id}")

    killed_coaches = _sweep_extra_coaches(coach_terminal or None, client)
    keep_terms = {t for t in (notes_terminal, coach_terminal, lab_terminal) if t}
    _cleanup_replaced_terminals(old_terminals, keep_terms, client)

    if coach_pane:
        client.do_flags("pane.focus", "--pane", coach_pane)

    with db.unit_of_work():
        if coach_name == "agy":
            if immediate_agy_sid:
                db.set_quest_session(quest.id, "agy", immediate_agy_sid)
                _clear_pending_coach_meta(db)
            elif agy_pre_ids is not None:
                db.set_meta("herdr_coach_pending_quest", quest.id)
                db.set_meta("herdr_coach_pending_agent", "agy")
                db.set_meta("herdr_coach_pre_ids", json.dumps(agy_pre_ids))
                db.set_meta("herdr_coach_pending_opening", opening_prompt or "")
                db.set_meta("herdr_coach_pending_started_at", coach_started_at)
            else:
                _clear_pending_coach_meta(db)
        elif new_session_id:
            db.set_quest_session(quest.id, coach_name, new_session_id)
        elif coach_name == "gemini" and not resume_session_id:
            db.set_quest_session(quest.id, coach_name, "latest")
        elif coach_name == "codex" and not resume_session_id:
            db.set_quest_session(quest.id, coach_name, "last")

        db.set_meta("herdr_dojo_tab_id", tab_id)
        db.set_meta("herdr_notes_terminal", notes_terminal or None)
        db.set_meta("herdr_coach_terminal", coach_terminal or None)
        db.set_current_quest_id(quest.id)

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

"""Tests for Herdr installation, mod version auto-sync, Single Dojo switching, and Coach busy guard."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from augment import workflow
from augment.db import AugmentDB
from augment.herdr import (
    CoachBusyError,
    CommandOutput,
    NotesSaveError,
    NotesUnsavedError,
    apply_key_merge,
    compute_key_merge_plan,
    ensure_herdr_mods_up_to_date,
    install_herdr_assets,
    open_study_in_herdr,
    parse_agy_conversations,
)


def test_key_merge_plan_and_apply(tmp_path: Path) -> None:
    source = {
        "global": {
            "cmd-shift-a": "mod.open:augment-add",
            "cmd-shift-r": "mod.open:augment-review",
        },
        "layout:augment": {
            "cmd-b": "layout.toggle:augment-map",
        },
    }
    target = {
        "global": {
            "cmd-shift-a": "existing.action",
            "cmd-q": "app.quit",
        }
    }
    plan = compute_key_merge_plan(source, target)
    assert ("global", "cmd-shift-r", "mod.open:augment-review") in plan.additions
    assert ("layout:augment", "cmd-b", "layout.toggle:augment-map") in plan.additions
    assert ("global", "cmd-shift-a", "existing.action", "mod.open:augment-add") in plan.conflicts

    keys_file = tmp_path / "keys.json"
    keys_file.write_text(json.dumps(target), encoding="utf-8")
    merged = apply_key_merge(source, keys_file, overwrite_conflicts=False)
    assert merged["global"]["cmd-shift-a"] == "existing.action"
    assert merged["global"]["cmd-shift-r"] == "mod.open:augment-review"
    assert merged["layout:augment"]["cmd-b"] == "layout.toggle:augment-map"


def test_install_and_version_auto_sync(tmp_path: Path) -> None:
    calls: list[list[str]] = []

    def fake_runner(argv: list[str]) -> CommandOutput:
        calls.append(argv)
        return CommandOutput(0, "check passed", "")

    report = install_herdr_assets(
        target_home=tmp_path,
        merge_keys=True,
        run_checks=True,
        runner=fake_runner,
    )
    assert report.layout_path == tmp_path / "layouts" / "augment.json"
    assert set(report.mod_paths.keys()) == {"augment-map", "augment-add", "augment-review"}
    assert all(ok for ok, _ in report.checks.values())
    assert len(calls) == 3

    # Already current -> no sync needed
    assert ensure_herdr_mods_up_to_date(target_home=tmp_path) is False

    # Downgrade installed mod.json version -> auto-sync triggers
    mod_manifest = tmp_path / "mods" / "augment-map" / "mod.json"
    data = json.loads(mod_manifest.read_text(encoding="utf-8"))
    data["version"] = "0.1.0"
    mod_manifest.write_text(json.dumps(data), encoding="utf-8")

    assert ensure_herdr_mods_up_to_date(target_home=tmp_path) is True
    updated = json.loads(mod_manifest.read_text(encoding="utf-8"))
    from augment import __version__

    assert updated["version"] == __version__


def _make_fake_herdr_runner(state: dict):
    def fake_runner(argv: list[str]) -> CommandOutput:
        state.setdefault("calls", []).append(argv)
        if argv == ["herdr-app", "status"]:
            return CommandOutput(
                0,
                json.dumps({"layout": state["layout"], "overlays": [], "focused_pane": state.get("focused_pane", "p-t1")}),
                "",
            )
        if argv[:3] == ["herdr-app", "do", "layout.switch"]:
            state["layout"] = "augment"
            return CommandOutput(0, json.dumps({"ok": True}), "")
        if argv == ["herdr-app", "ls"]:
            return CommandOutput(0, json.dumps({"spaces": state["spaces"], "recent": []}), "")
        if argv[:2] == ["hc", "ls"]:
            include_all = "--all" in argv
            label_filter = None
            if "--label" in argv:
                idx = argv.index("--label")
                if idx + 1 < len(argv) and "=" in argv[idx + 1]:
                    label_filter = tuple(argv[idx + 1].split("=", 1))
            matched = []
            for t in state["hc_terminals"]:
                if not include_all and t.get("state") != "live":
                    continue
                if label_filter:
                    k, v = label_filter
                    if (t.get("labels") or {}).get(k) != v:
                        continue
                # Mirror real `hc ls --json` behavior: omit labels from ls output!
                matched.append({"address": t["address"], "state": t["state"]})
            return CommandOutput(0, json.dumps({"terminals": matched}), "")
        if argv[:2] == ["hc", "get"]:
            addr = argv[2]
            for t in state["hc_terminals"]:
                if t["address"] == addr:
                    return CommandOutput(0, json.dumps(t), "")
            return CommandOutput(1, "", "not found")
        if argv[:2] == ["hc", "keys"]:
            addr = argv[2]
            keys = argv[3:]
            state.setdefault("keys_sent", []).append((addr, keys))
            if keys == ["shift+z", "shift+z"] and not state.get("vim_fail_save"):
                for t in state["hc_terminals"]:
                    if t["address"] == addr:
                        t["labels"]["augment.editor"] = "shell"
                        t["foreground"] = {"name": "zsh"}
            return CommandOutput(0, "", "")
        if argv[:2] == ["hc", "wait"]:
            state.setdefault("hc_waits", []).append(argv[2])
            return CommandOutput(0, "", "")
        if argv[:2] == ["hc", "send"]:
            state.setdefault("hc_sent", []).append((argv[2], argv[3]))
            hook = state.get("on_hc_send")
            if callable(hook):
                hook(argv[2], argv[3])
            return CommandOutput(0, "", "")
        if argv[:2] == ["hc", "read"]:
            return CommandOutput(0, state.get("hc_read_tail", "E45: 'readonly' option is set"), "")
        if argv[:3] == ["herdr-app", "do", "space.new"]:
            payload = json.loads(argv[3])
            tid = f"tb{state['next_tab']}"
            state["next_tab"] += 1
            term_id = f"t{state['next_term']}"
            state["next_term"] += 1
            pane_id = f"p-{term_id}"
            state["focused_pane"] = pane_id
            state["spaces"] = [
                {
                    "id": "sp1",
                    "name": payload["name"],
                    "active": True,
                    "tabs": [
                        {
                            "id": tid,
                            "name": payload["tab"],
                            "active": True,
                            "terminals": [{"pane": pane_id, "terminal": term_id}],
                        }
                    ],
                }
            ]
            state["hc_terminals"].append(
                {"address": term_id, "state": "live", "labels": {"augment.editor": "vim"}, "foreground": {"name": "zsh"}, "status": None}
            )
            return CommandOutput(0, json.dumps({"space": "sp1", "tab": tid, "pane": pane_id, "terminal": term_id}), "")
        if argv[:3] == ["herdr-app", "do", "terminal.open"]:
            payload = json.loads(argv[3])
            state.setdefault("opened_argvs", []).append(payload.get("argv"))
            state.setdefault("opened_folders", []).append((payload.get("name"), payload.get("folder")))
            term_id = f"t{state['next_term']}"
            state["next_term"] += 1
            pane_id = f"p-{term_id}"
            state["focused_pane"] = pane_id
            state["spaces"][0]["tabs"][0]["terminals"].append({"pane": pane_id, "terminal": term_id})
            state["hc_terminals"].append(
                {"address": term_id, "state": "live", "labels": {}, "foreground": {"name": "zsh"}, "status": {"state": "idle"}}
            )
            return CommandOutput(0, json.dumps({"pane": pane_id, "terminal": term_id}), "")
        if len(argv) >= 3 and argv[1:3] == ["conversations", "list"]:
            from datetime import datetime

            now_str = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M")
            lines = ["ID                                    SIZE      MODIFIED          STATUS  TITLE"]
            for conv in state.get("agy_conversations", []):
                mod = conv.get("modified", now_str)
                lines.append(f"{conv['id']}  512.0 KB  {mod}  {conv['status']:<6}  {conv['title']}")
            return CommandOutput(0, "\n".join(lines) + "\n", "")
        if argv[:3] == ["herdr-app", "do", "pane.close"]:
            close_pane = argv[4]
            for tab in state["spaces"][0]["tabs"]:
                tab["terminals"] = [e for e in tab["terminals"] if e["pane"] != close_pane]
            return CommandOutput(0, json.dumps({"ok": True}), "")
        if argv[:3] == ["herdr-app", "do", "tab.close"]:
            state["tab_close_called"] = True
            return CommandOutput(0, json.dumps({"ok": True}), "")
        if argv[:2] == ["hc", "label"]:
            addr = argv[2]
            for t in state["hc_terminals"]:
                if t["address"] == addr:
                    for kv in argv[3:]:
                        k, v = kv.split("=", 1)
                        t["labels"][k] = v
            return CommandOutput(0, "", "")
        if argv[:2] == ["hc", "kill"]:
            addr = argv[2]
            for t in state["hc_terminals"]:
                if t["address"] == addr:
                    t["state"] = "finished"
            return CommandOutput(0, "", "")
        if argv[:2] == ["hc", "rm"]:
            addr = argv[2]
            state["hc_terminals"] = [t for t in state["hc_terminals"] if t["address"] != addr]
            return CommandOutput(0, "", "")
        return CommandOutput(0, json.dumps({"ok": True}), "")

    return fake_runner


def test_single_dojo_preserves_tab_saves_vim_and_guards_working(tmp_path: Path, monkeypatch) -> None:
    herdr_home = tmp_path / "herdr-app"
    monkeypatch.setenv("HERDR_APP_HOME", str(herdr_home))

    state: dict = {
        "layout": "main",
        "spaces": [],
        "hc_terminals": [],
        "next_tab": 1,
        "next_term": 1,
    }
    fake_runner = _make_fake_herdr_runner(state)

    with AugmentDB(home=tmp_path / "data") as db:
        q1 = workflow.add_quest(db, question="First question?", title="First Quest")
        q2 = workflow.add_quest(db, question="Second question?", title="Second Quest")

        r1 = open_study_in_herdr(db, q1, runner=fake_runner, sleep_fn=lambda _: None)
        assert len(state["spaces"][0]["tabs"]) == 1
        assert r1.coach_terminal == "t2"

        # Mark Coach as working -> switching without force must raise CoachBusyError
        for t in state["hc_terminals"]:
            if t["address"] == r1.coach_terminal:
                t["status"] = {"state": "working"}
        with pytest.raises(CoachBusyError):
            open_study_in_herdr(db, q2, runner=fake_runner, force=False, sleep_fn=lambda _: None)

        # Force switch saves vim via Esc Esc + ZZ, keeps the SAME dojo tab (never tab.close), and replaces panes
        pre_switch_calls = len(state["calls"])
        r2 = open_study_in_herdr(db, q2, runner=fake_runner, force=True, sleep_fn=lambda _: None)
        assert not state.get("tab_close_called")
        assert len(state["spaces"][0]["tabs"]) == 1
        assert r2.tab_id == r1.tab_id
        assert (r1.notes_terminal, ["esc", "esc"]) in state["keys_sent"]
        assert (r1.notes_terminal, ["shift+z", "shift+z"]) in state["keys_sent"]

        # Old panes MUST be closed BEFORE opening the new Coach pane so Coach splits a 100%-width
        # notes pane cleanly 50/50 instead of being squeezed into a narrow sliver.
        switch_calls = state["calls"][pre_switch_calls:]
        close_indices = [i for i, c in enumerate(switch_calls) if c[:3] == ["herdr-app", "do", "pane.close"]]
        open_indices = [i for i, c in enumerate(switch_calls) if c[:3] == ["herdr-app", "do", "terminal.open"]]
        assert len(open_indices) == 2 and len(close_indices) == 2
        assert open_indices[0] < min(close_indices) < max(close_indices) < open_indices[1]

        # Only the new notes and coach panes remain in the preserved tab
        remaining_panes = [e["pane"] for e in state["spaces"][0]["tabs"][0]["terminals"]]
        assert remaining_panes == [r2.notes_pane, r2.coach_pane]

        live_coaches = [
            t for t in state["hc_terminals"]
            if t["state"] == "live" and t["labels"].get("augment.role") == "coach"
        ]
        assert len(live_coaches) == 1
        assert live_coaches[0]["address"] == r2.coach_terminal
        assert r1.coach_terminal in r2.killed_coaches

        # Coach always launches in the shared `quests/` workspace root (trust once for all quests!)
        # with one static shared `quests/AGENTS.md` (no per-quest AGENTS.md).
        shared_root = str((tmp_path / "data" / "quests").resolve())
        coach_folders = [folder for name, folder in state["opened_folders"] if name and name.startswith("Coach")]
        assert len(coach_folders) == 2 and all(f == shared_root for f in coach_folders)
        root_agents = (tmp_path / "data" / "quests" / "AGENTS.md").read_text(encoding="utf-8")
        assert "augment _api get" in root_agents
        assert not (tmp_path / "data" / "quests" / q2.id / "AGENTS.md").exists()


def test_notes_save_failure_and_unknown_editor_abort_switch(tmp_path: Path, monkeypatch) -> None:
    herdr_home = tmp_path / "herdr-app"
    monkeypatch.setenv("HERDR_APP_HOME", str(herdr_home))

    state: dict = {
        "layout": "augment",
        "spaces": [],
        "hc_terminals": [],
        "next_tab": 1,
        "next_term": 1,
    }
    fake_runner = _make_fake_herdr_runner(state)

    with AugmentDB(home=tmp_path / "data") as db:
        q1 = workflow.add_quest(db, question="First question?", title="First Quest")
        q2 = workflow.add_quest(db, question="Second question?", title="Second Quest")

        r1 = open_study_in_herdr(db, q1, runner=fake_runner, sleep_fn=lambda _: None)

        # Case 1: Vim refuses to exit (e.g. readonly file) -> raises NotesSaveError and aborts switch!
        state["vim_fail_save"] = True
        with pytest.raises(NotesSaveError, match="readonly"):
            open_study_in_herdr(db, q2, runner=fake_runner, force=True, sleep_fn=lambda _: None)
        assert db.get_current_quest_id() == q1.id

        # Case 2: Unrecognized editor (nano) -> raises NotesUnsavedError when force=False
        state["vim_fail_save"] = False
        for t in state["hc_terminals"]:
            if t["address"] == r1.notes_terminal:
                t["labels"]["augment.editor"] = "nano"
        with pytest.raises(NotesUnsavedError) as exc_info:
            open_study_in_herdr(db, q2, runner=fake_runner, force=False, sleep_fn=lambda _: None)
        assert exc_info.value.editor == "nano"
        assert db.get_current_quest_id() == q1.id

        # After user confirms (`force=True`), switch proceeds and preserves dojo tab
        r2 = open_study_in_herdr(db, q2, runner=fake_runner, force=True, sleep_fn=lambda _: None)
        assert r2.tab_id == r1.tab_id
        assert db.get_current_quest_id() == q2.id


def test_parse_agy_conversations_and_quest_session_binding_resume(tmp_path: Path, monkeypatch) -> None:
    sample = (
        "Saved conversations: 2 (total 2.1 MB)\n\n"
        "ID                                    SIZE      MODIFIED          STATUS  TITLE\n"
        "ea6e902c-8f9c-4c63-8897-b41879a00c6d  1.6 MB    2026-12-30 12:49  idle    Explain code agent steer\n"
        "d84b08ec-9df5-4ed5-b9fb-54202ac60b43  512.0 KB  2026-12-30 13:01  active  Steer v2\n"
    )
    parsed = parse_agy_conversations(sample)
    assert [(c.id, c.modified_at, c.status) for c in parsed] == [
        ("ea6e902c-8f9c-4c63-8897-b41879a00c6d", "2026-12-30 12:49", "idle"),
        ("d84b08ec-9df5-4ed5-b9fb-54202ac60b43", "2026-12-30 13:01", "active"),
    ]

    herdr_home = tmp_path / "herdr-app"
    monkeypatch.setenv("HERDR_APP_HOME", str(herdr_home))

    u_pre = "00000000-0000-4000-8000-000000000001"
    u_q1 = "11111111-1111-4000-8000-111111111111"
    u_q2 = "22222222-2222-4000-8000-222222222222"
    u_q3_a = "33333333-3333-4000-8000-333333333331"
    u_q3_b = "33333333-3333-4000-8000-333333333332"

    state: dict = {
        "layout": "augment",
        "spaces": [],
        "hc_terminals": [],
        "next_tab": 1,
        "next_term": 1,
        "agy_conversations": [{"id": u_pre, "status": "idle", "title": "Old unrelated", "modified": "2025-01-01 00:00"}],
    }
    fake_runner = _make_fake_herdr_runner(state)

    with AugmentDB(home=tmp_path / "data") as db:
        q1 = workflow.add_quest(db, question="First topic?", title="Topic One")
        q2 = workflow.add_quest(db, question="Second topic?", title="Topic Two")
        q3 = workflow.add_quest(db, question="Third topic?", title="Topic Three")

        # Scenario 1 (Primary short-poll): agy creates session immediately after `hc send` with opening prefix -> bound at once!
        def emit_q1(_addr: str, text: str) -> None:
            state["agy_conversations"].append({"id": u_q1, "status": "active", "title": text[:36]})

        state["on_hc_send"] = emit_q1
        r1 = open_study_in_herdr(db, q1, agent="agy", runner=fake_runner, sleep_fn=lambda _: None)
        assert r1.resumed_session_id is None
        assert state["opened_argvs"][-1] == ["agy"]
        assert db.get_quest_session(q1.id, "agy") == u_q1

        # Scenario 1b: agy immediately summarizes title and broadcasts it via `hc get` status.title -> still binds even with concurrent chat!
        q4 = workflow.add_quest(db, question="Fourth topic?", title="Topic Four")
        u_q4 = "44444444-4444-4000-8000-444444444444"
        u_other = "55555555-5555-4000-8000-555555555555"

        def emit_q4_summarized(addr: str, _text: str) -> None:
            for t in state["hc_terminals"]:
                if t["address"] == addr:
                    t["status"] = {"app": "antigravity", "state": "working", "title": "初始化 topic-four 课题讨论"}
            state["agy_conversations"].append({"id": u_other, "status": "active", "title": "Unrelated other chat"})
            state["agy_conversations"].append({"id": u_q4, "status": "active", "title": "初始化 topic-four 课题讨论"})

        state["on_hc_send"] = emit_q4_summarized
        r_live = open_study_in_herdr(db, q4, agent="agy", runner=fake_runner, sleep_fn=lambda _: None)
        assert r_live.resumed_session_id is None
        assert db.get_quest_session(q4.id, "agy") == u_q4
        # Mark q4's Coach idle before switching to q2
        for t in state["hc_terminals"]:
            if t["address"] == r_live.coach_terminal:
                t["status"]["state"] = "idle"

        # Scenario 2 (Fallback on switch): short-poll misses, agy later rewrites title, but EXACTLY 1 new post-launch session exists -> binds!
        state["on_hc_send"] = None
        r2 = open_study_in_herdr(db, q2, agent="agy", runner=fake_runner, sleep_fn=lambda _: None)
        assert db.get_quest_session(q2.id, "agy") is None
        state["agy_conversations"][-1]["status"] = "idle"
        state["agy_conversations"].append({"id": u_q2, "status": "active", "title": "Discuss Topic Two summary"})

        # Switch to q3 -> captures & binds u_q2 via single-new-session fallback!
        r3 = open_study_in_herdr(db, q3, agent="agy", runner=fake_runner, sleep_fn=lambda _: None)
        assert db.get_quest_session(q2.id, "agy") == u_q2

        # Scenario 3 (Ambiguous fallback): title rewritten AND 2 new sessions appeared -> refuses to bind!
        state["agy_conversations"].append({"id": u_q3_a, "status": "idle", "title": "Discuss Topic Three"})
        state["agy_conversations"].append({"id": u_q3_b, "status": "active", "title": "Unrelated concurrent chat"})

        # Revisit q1 -> q3 remains UNBOUND (2 ambiguous sessions), while q1 resumes u_q1 via direct argv!
        sent_before_resume = len(state["hc_sent"])
        r4 = open_study_in_herdr(db, q1, agent="agy", runner=fake_runner, sleep_fn=lambda _: None)
        assert db.get_quest_session(q3.id, "agy") is None
        assert r4.resumed_session_id == u_q1
        assert state["opened_argvs"][-1] == ["agy", "--resume", u_q1]
        assert len(state["hc_sent"]) == sent_before_resume

        # UI state reflects bound sessions
        from augment.projections import build_ui_state

        ui = build_ui_state(db)
        assert next(n for n in ui.quests if n.id == q1.id).has_coach_session is True
        assert next(n for n in ui.quests if n.id == q2.id).has_coach_session is True
        assert next(n for n in ui.quests if n.id == q3.id).has_coach_session is False

        # Explicit `new_session=True` clears binding and launches fresh ["agy"] + hc send
        r5 = open_study_in_herdr(db, q1, agent="agy", new_session=True, runner=fake_runner, sleep_fn=lambda _: None)
        assert r5.resumed_session_id is None
        assert state["opened_argvs"][-1] == ["agy"]
        assert len(state["hc_sent"]) == sent_before_resume + 1

        # Claude pre-generates UUID via --session-id directly (no agy conversation diffing)
        r6 = open_study_in_herdr(db, q1, agent="claude", runner=fake_runner, sleep_fn=lambda _: None)
        assert r6.resumed_session_id is None
        claude_argv = state["opened_argvs"][-1]
        assert claude_argv[:2] == ["claude", "--session-id"]
        claude_sid = claude_argv[2]
        assert db.get_quest_session(q1.id, "claude") == claude_sid
        r7 = open_study_in_herdr(db, q1, agent="claude", runner=fake_runner, sleep_fn=lambda _: None)
        assert r7.resumed_session_id == claude_sid
        assert state["opened_argvs"][-1] == ["claude", "--resume", claude_sid]

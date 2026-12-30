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
    request_coach_summary_in_herdr,
    save_active_notes_in_herdr,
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
            lines = ["ID                                    SIZE      MODIFIED          STATUS  TITLE"]
            for conv in state.get("agy_conversations", []):
                lines.append(f"{conv['id']}  512.0 KB  2026-12-30 13:00  {conv['status']:<6}  {conv['title']}")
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
        # while `quests/AGENTS.md` tracks the active quest (`q2`).
        shared_root = str((tmp_path / "data" / "quests").resolve())
        coach_folders = [folder for name, folder in state["opened_folders"] if name and name.startswith("Coach")]
        assert len(coach_folders) == 2 and all(f == shared_root for f in coach_folders)
        root_agents = (tmp_path / "data" / "quests" / "AGENTS.md").read_text(encoding="utf-8")
        assert q2.id in root_agents and str(tmp_path / "data" / "quests" / q2.id / "notes.md") in root_agents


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


def test_request_coach_summary_and_save_notes_before_complete(tmp_path: Path, monkeypatch) -> None:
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
        q1 = workflow.add_quest(db, question="Why steer works?", title="Steer")
        r1 = open_study_in_herdr(db, q1, runner=fake_runner, sleep_fn=lambda _: None)

        # Request summary sends one-shot wrap-up prompt (notes.md + add-card + pass + Heptabase create/place)
        res = request_coach_summary_in_herdr(db, q1, runner=fake_runner)
        assert res["ok"] is True
        assert res["coach_terminal"] == r1.coach_terminal
        send_calls = [c for c in state["calls"] if c[:2] == ["hc", "send"]]
        assert len(send_calls) == 1
        assert send_calls[0][2] == r1.coach_terminal
        assert "notes.md" in send_calls[0][3]
        assert "augment _coach pass" in send_calls[0][3]
        assert "augment _coach add-card" in send_calls[0][3]
        assert "heptabase-mcp" in send_calls[0][3]
        assert "create_object" in send_calls[0][3]

        # When already linked to a Heptabase card, prompt instructs in-place update (`edit_note_card_content`)
        linked_q1 = db.set_quest_heptabase(q1.id, "11111111-2222-4333-8444-555555555555")
        request_coach_summary_in_herdr(db, linked_q1, runner=fake_runner)
        send_calls2 = [c for c in state["calls"] if c[:2] == ["hc", "send"]]
        assert "edit_note_card_content" in send_calls2[-1][3]
        assert "11111111-2222-4333-8444-555555555555" in send_calls2[-1][3]

        # If Coach is working, requesting summary raises CoachBusyError
        for t in state["hc_terminals"]:
            if t["address"] == r1.coach_terminal:
                t["status"] = {"state": "working"}
        with pytest.raises(CoachBusyError):
            request_coach_summary_in_herdr(db, q1, runner=fake_runner)

        # save_active_notes_in_herdr auto-saves Vim buffer cleanly before completion
        saved = save_active_notes_in_herdr(db, runner=fake_runner, sleep_fn=lambda _: None)
        assert r1.notes_terminal in saved


def test_parse_agy_conversations_and_quest_session_binding_resume(tmp_path: Path, monkeypatch) -> None:
    sample = (
        "Saved conversations: 2 (total 2.1 MB)\n\n"
        "ID                                    SIZE      MODIFIED          STATUS  TITLE\n"
        "ea6e902c-8f9c-4c63-8897-b41879a00c6d  1.6 MB    2026-12-30 12:49  idle    Explain code agent steer\n"
        "d84b08ec-9df5-4ed5-b9fb-54202ac60b43  512.0 KB  2026-12-30 13:01  active  Steer v2\n"
    )
    parsed = parse_agy_conversations(sample)
    assert [(c.id, c.status) for c in parsed] == [
        ("ea6e902c-8f9c-4c63-8897-b41879a00c6d", "idle"),
        ("d84b08ec-9df5-4ed5-b9fb-54202ac60b43", "active"),
    ]

    herdr_home = tmp_path / "herdr-app"
    monkeypatch.setenv("HERDR_APP_HOME", str(herdr_home))

    u_pre = "00000000-0000-4000-8000-000000000001"
    u_q1 = "11111111-1111-4000-8000-111111111111"
    u_q2 = "22222222-2222-4000-8000-222222222222"

    state: dict = {
        "layout": "augment",
        "spaces": [],
        "hc_terminals": [],
        "next_tab": 1,
        "next_term": 1,
        "agy_conversations": [{"id": u_pre, "status": "idle", "title": "Old unrelated"}],
    }
    fake_runner = _make_fake_herdr_runner(state)

    with AugmentDB(home=tmp_path / "data") as db:
        q1 = workflow.add_quest(db, question="First topic?", title="Topic One")
        q2 = workflow.add_quest(db, question="Second topic?", title="Topic Two")

        # 1. Launch q1 -> new session (`-i`), simulates agy creating u_q1
        r1 = open_study_in_herdr(db, q1, agent="agy", runner=fake_runner, sleep_fn=lambda _: None)
        assert r1.resumed_session_id is None
        assert "-i " in state["opened_argvs"][-1][-1]
        state["agy_conversations"].append({"id": u_q1, "status": "active", "title": "Topic One"})

        # 2. Switch to q2 -> automatically captures & binds u_q1 to q1 BEFORE closing old Coach!
        r2 = open_study_in_herdr(db, q2, agent="agy", runner=fake_runner, sleep_fn=lambda _: None)
        assert r2.resumed_session_id is None
        assert db.get_quest_session(q1.id, "agy") == u_q1
        state["agy_conversations"][-1]["status"] = "idle"
        state["agy_conversations"].append({"id": u_q2, "status": "active", "title": "Topic Two"})

        # 3. Revisit q1 -> binds u_q2 to q2 AND resumes q1 via `--resume u_q1`!
        r3 = open_study_in_herdr(db, q1, agent="agy", runner=fake_runner, sleep_fn=lambda _: None)
        assert db.get_quest_session(q2.id, "agy") == u_q2
        assert r3.resumed_session_id == u_q1
        assert f"--resume {u_q1}" in state["opened_argvs"][-1][-1]
        assert "-i " not in state["opened_argvs"][-1][-1]

        # UI state reflects bound sessions
        ui = db.build_ui_state()
        q1_node = next(n for n in ui.quests if n.id == q1.id)
        assert q1_node.has_coach_session is True
        assert q1_node.coach_session_id == u_q1

        # 4. Explicit `new_session=True` clears binding and launches fresh `-i`
        r4 = open_study_in_herdr(db, q1, agent="agy", new_session=True, runner=fake_runner, sleep_fn=lambda _: None)
        assert r4.resumed_session_id is None
        assert "-i " in state["opened_argvs"][-1][-1]

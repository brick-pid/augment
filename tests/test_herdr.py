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
    apply_key_merge,
    compute_key_merge_plan,
    ensure_herdr_mods_up_to_date,
    install_herdr_assets,
    open_study_in_herdr,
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
    assert updated["version"] == "0.3.0"


def test_single_dojo_restarts_coach_and_guards_working(tmp_path: Path, monkeypatch) -> None:
    herdr_home = tmp_path / "herdr-app"
    monkeypatch.setenv("HERDR_APP_HOME", str(herdr_home))

    state: dict = {
        "layout": "main",
        "spaces": [],
        "hc_terminals": [],
        "next_tab": 1,
        "next_term": 1,
    }

    def fake_runner(argv: list[str]) -> CommandOutput:
        if argv == ["herdr-app", "status"]:
            return CommandOutput(
                0,
                json.dumps({"layout": state["layout"], "overlays": [], "focused_pane": "p-notes"}),
                "",
            )
        if argv[:3] == ["herdr-app", "do", "layout.switch"]:
            state["layout"] = "augment"
            return CommandOutput(0, json.dumps({"ok": True}), "")
        if argv == ["herdr-app", "ls"]:
            return CommandOutput(0, json.dumps({"spaces": state["spaces"], "recent": []}), "")
        if argv == ["hc", "ls", "--json"]:
            return CommandOutput(0, json.dumps({"terminals": state["hc_terminals"]}), "")
        if argv[:3] == ["herdr-app", "do", "space.new"]:
            payload = json.loads(argv[3])
            tid = f"tb{state['next_tab']}"
            state["next_tab"] += 1
            term_id = f"t{state['next_term']}"
            state["next_term"] += 1
            state["spaces"] = [
                {"id": "sp1", "name": payload["name"], "active": True, "tabs": [{"id": tid, "name": payload["tab"], "active": True}]}
            ]
            state["hc_terminals"].append({"address": term_id, "state": "live", "labels": {}, "status": None})
            return CommandOutput(0, json.dumps({"space": "sp1", "tab": tid, "terminal": term_id}), "")
        if argv[:3] == ["herdr-app", "do", "tab.new"]:
            payload = json.loads(argv[3])
            tid = f"tb{state['next_tab']}"
            state["next_tab"] += 1
            term_id = f"t{state['next_term']}"
            state["next_term"] += 1
            state["spaces"][0]["tabs"].append({"id": tid, "name": payload["name"], "active": True})
            state["hc_terminals"].append({"address": term_id, "state": "live", "labels": {}, "status": None})
            return CommandOutput(0, json.dumps({"tab": tid, "terminal": term_id}), "")
        if argv[:3] == ["herdr-app", "do", "terminal.open"]:
            term_id = f"t{state['next_term']}"
            state["next_term"] += 1
            state["hc_terminals"].append({"address": term_id, "state": "live", "labels": {}, "status": {"state": "idle"}})
            return CommandOutput(0, json.dumps({"pane": f"p-{term_id}", "terminal": term_id}), "")
        if argv[:3] == ["herdr-app", "do", "tab.close"]:
            close_id = argv[4]
            state["spaces"][0]["tabs"] = [t for t in state["spaces"][0]["tabs"] if t["id"] != close_id]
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

    with AugmentDB(home=tmp_path / "data") as db:
        q1 = workflow.add_quest(db, question="First question?", title="First Quest")
        q2 = workflow.add_quest(db, question="Second question?", title="Second Quest")

        r1 = open_study_in_herdr(db, q1, runner=fake_runner)
        assert len(state["spaces"][0]["tabs"]) == 1
        assert r1.coach_terminal == "t2"

        # Mark Coach as working -> switching without force must raise CoachBusyError
        for t in state["hc_terminals"]:
            if t["address"] == r1.coach_terminal:
                t["status"] = {"state": "working"}
        with pytest.raises(CoachBusyError):
            open_study_in_herdr(db, q2, runner=fake_runner, force=False)

        # Force switch closes old tab and sweeps old Coach -> strictly <= 1 live Coach & 1 Tab!
        r2 = open_study_in_herdr(db, q2, runner=fake_runner, force=True)
        assert len(state["spaces"][0]["tabs"]) == 1
        assert state["spaces"][0]["tabs"][0]["id"] == r2.tab_id
        live_coaches = [
            t for t in state["hc_terminals"]
            if t["state"] == "live" and t["labels"].get("augment.role") == "coach"
        ]
        assert len(live_coaches) == 1
        assert live_coaches[0]["address"] == r2.coach_terminal
        assert r1.coach_terminal in r2.killed_coaches

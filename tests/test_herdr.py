"""Tests for Herdr asset installation, key merge planning, and study tab orchestration."""

from __future__ import annotations

import json
from pathlib import Path

from augment.db import AugmentDB
from augment.herdr import (
    CommandOutput,
    apply_key_merge,
    compute_key_merge_plan,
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


def test_install_herdr_assets_isolated(tmp_path: Path) -> None:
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
    assert report.layout_path.exists()
    assert set(report.mod_paths.keys()) == {"augment-map", "augment-add", "augment-review"}
    assert report.keys_merged is True
    assert all(ok for ok, _ in report.checks.values())
    assert len(calls) == 3


def test_open_study_in_herdr_creates_and_reuses_tab(tmp_path: Path, monkeypatch) -> None:
    herdr_home = tmp_path / "herdr-app"
    monkeypatch.setenv("HERDR_APP_HOME", str(herdr_home))
    calls: list[list[str]] = []
    state = {"layout": "main", "spaces": []}

    def fake_runner(argv: list[str]) -> CommandOutput:
        calls.append(argv)
        if argv == ["herdr-app", "status"]:
            return CommandOutput(
                0,
                json.dumps({"layout": state["layout"], "overlays": [], "focused_pane": "p1"}),
                "",
            )
        if argv[:3] == ["herdr-app", "do", "layout.switch"]:
            state["layout"] = "augment"
            return CommandOutput(0, json.dumps({"ok": True}), "")
        if argv == ["herdr-app", "ls"]:
            return CommandOutput(0, json.dumps({"spaces": state["spaces"], "recent": []}), "")
        if argv[:3] == ["herdr-app", "do", "space.new"]:
            payload = json.loads(argv[3])
            state["spaces"] = [
                {
                    "id": "sp1",
                    "name": payload["name"],
                    "active": True,
                    "tabs": [{"id": "tb1", "name": payload["tab"], "active": True}],
                }
            ]
            return CommandOutput(0, json.dumps({"space": "sp1", "tab": "tb1", "terminal": "t1"}), "")
        if argv[:3] == ["herdr-app", "do", "terminal.open"]:
            return CommandOutput(0, json.dumps({"pane": "p2", "terminal": "t2"}), "")
        return CommandOutput(0, json.dumps({"ok": True}), "")

    with AugmentDB(home=tmp_path / "data") as db:
        q = db.create_quest(title="Test Quest", question="Why does X work?")
        res1 = open_study_in_herdr(db, q, runner=fake_runner)
        assert res1.reused_tab is False
        assert res1.space_id == "sp1"
        assert res1.tab_id == "tb1"
        assert res1.coach_terminal == "t2"

        # Second call reuses the existing tab instead of spawning duplicates
        q_updated = db.get_quest(q.id)
        assert q_updated is not None
        res2 = open_study_in_herdr(db, q_updated, runner=fake_runner)
        assert res2.reused_tab is True
        assert res2.tab_id == "tb1"

"""CLI integration tests covering the 4 visible commands and strict internal Coach constraints."""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from augment.cli import app

runner = CliRunner()


def test_cli_visible_commands_strictly_four() -> None:
    res = runner.invoke(app, ["--help"])
    assert res.exit_code == 0, res.output
    for expected in ("add", "study", "review"):
        assert expected in res.output
    assert "install-herdr" not in res.output
    assert "_coach" not in res.output
    assert "_api" not in res.output


def test_cli_coach_status_removed() -> None:
    res = runner.invoke(app, ["_coach", "status", "root", "--status", "done"])
    assert res.exit_code != 0


def test_cli_end_to_end_without_herdr(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("AUGMENT_HOME", str(tmp_path))

    # 1. Default status command seeds DB: 8 split containers + 25 todo leaf quests
    res = runner.invoke(app, ["--json"])
    assert res.exit_code == 0, res.output
    state = json.loads(res.output)
    assert state["stats"]["total_quests"] == 33
    assert state["stats"]["split_quests"] == 8
    assert state["stats"]["todo_quests"] == 25

    # Study on a domain or goal container must fail cleanly with child suggestions
    bad_study = runner.invoke(app, ["study", "agent-loop", "--no-herdr", "--json"])
    assert bad_study.exit_code == 1
    bad_payload = json.loads(bad_study.output)
    assert bad_payload["ok"] is False
    assert "react-vs-cot" in bad_payload["error"]

    # 2. Add a real quest -> readable slug ID
    res = runner.invoke(
        app,
        ["add", "RRF 常数 k 增大为什么会弱化头部排名优势？", "--parent", "memory-rag", "--title", "RRF Smoothing k", "--json"],
    )
    assert res.exit_code == 0, res.output
    added = json.loads(res.output)
    qid = added["id"]
    assert qid == "rrf-smoothing-k"
    assert added["parent_id"] == "memory-rag"

    # 3. Study (--no-herdr) -> active & AGENTS.md + notes.md
    res = runner.invoke(app, ["study", qid, "--no-herdr", "--json"])
    assert res.exit_code == 0, res.output
    assert json.loads(res.output)["status"] == "active"
    assert (tmp_path / "quests" / qid / "AGENTS.md").exists()
    assert (tmp_path / "quests" / qid / "notes.md").exists()

    # 4. Coach split into 2 subquests
    res = runner.invoke(
        app,
        [
            "_coach",
            "split",
            qid,
            "--sub",
            "Weight Curve::1/(k+r) 在 r=1 和 r=10 处的比值如何随 k 变化？",
            "--sub",
            "Cross-Retriever Robustness::为什么平滑头部比值能降低单路检索误召回的影响？",
        ],
    )
    assert res.exit_code == 0, res.output
    split_data = json.loads(res.output)
    assert split_data["parent"]["status"] == "split"
    sub1, sub2 = split_data["children"][0]["id"], split_data["children"][1]["id"]

    # Attempting to pass parent with children must fail
    bad_pass = runner.invoke(app, ["_coach", "pass", qid, "--conclusion", "bypass"])
    assert bad_pass.exit_code != 0

    # Study and pass both children -> parent automatically becomes ready
    assert runner.invoke(app, ["study", sub1, "--no-herdr", "--json"]).exit_code == 0
    assert runner.invoke(app, ["_coach", "pass", sub1, "--conclusion", "k 越大头部比值越接近 1。"]).exit_code == 0
    assert runner.invoke(app, ["study", sub2, "--no-herdr", "--json"]).exit_code == 0
    res_p2 = runner.invoke(app, ["_coach", "pass", sub2, "--conclusion", "压平头部后多路共识更容易胜出。"])
    assert res_p2.exit_code == 0
    assert json.loads(res_p2.output)["parent"]["status"] == "ready"

    # Merge parent with synthesis
    res_merge = runner.invoke(
        app,
        ["_coach", "merge", qid, "--synthesis", "k 控制头部陡峭度：k 增大压平高排名差距，更偏好跨路共识而非单路置顶。"],
    )
    assert res_merge.exit_code == 0
    assert json.loads(res_merge.output)["quest"]["status"] == "done"

    # Card quality gate rejects invalid cards
    bad_card = runner.invoke(
        app,
        ["_coach", "add-card", qid, "--type", "idea", "--question", "无问号卡片", "--answer", "短答"],
    )
    assert bad_card.exit_code != 0

    # Valid card succeeds
    res_card = runner.invoke(
        app,
        [
            "_coach",
            "add-card",
            qid,
            "--type",
            "idea",
            "--question",
            "RRF 中平滑常数 k 增大时，融合结果更偏向什么？",
            "--answer",
            "弱化单路排名第一的权重优势，更偏向多路共同召回的共识文档。",
        ],
    )
    assert res_card.exit_code == 0
    cid = json.loads(res_card.output)["card"]["id"]

    # Park & resume work on another quest
    assert runner.invoke(app, ["_coach", "park", "bm25-saturation"]).exit_code == 0
    res_resume = runner.invoke(app, ["_coach", "resume", "bm25-saturation"])
    assert res_resume.exit_code == 0
    assert json.loads(res_resume.output)["quest"]["status"] == "active"

    # Review API
    due_data = json.loads(runner.invoke(app, ["_api", "due"]).output)
    assert due_data["due_count"] == 1
    assert due_data["cards"][0]["id"] == cid

    rate_data = json.loads(runner.invoke(app, ["_api", "rate", cid, "3", "--duration-ms", "1500"]).output)
    assert rate_data["ok"] is True
    assert rate_data["remaining_due"] == 0

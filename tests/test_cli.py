"""CLI integration tests using Typer CliRunner and isolated AUGMENT_HOME."""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from augment.cli import app

runner = CliRunner()


def test_cli_end_to_end_without_herdr(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("AUGMENT_HOME", str(tmp_path))

    # 1. Default status command seeds DB
    res = runner.invoke(app, ["--json"])
    assert res.exit_code == 0, res.output
    state = json.loads(res.output)
    assert state["stats"]["total_quests"] >= 30

    # 2. Add a real quest
    res = runner.invoke(
        app,
        ["add", "RRF 常数 k 增大为什么会弱化头部排名优势？", "--parent", "memory-rag", "--json"],
    )
    assert res.exit_code == 0, res.output
    added = json.loads(res.output)
    qid = added["id"]
    assert added["parent_id"] == "memory-rag"

    # 3. Study (--no-herdr) marks in_progress and writes AGENTS.md
    res = runner.invoke(app, ["study", qid, "--no-herdr", "--json"])
    assert res.exit_code == 0, res.output
    studied = json.loads(res.output)
    assert studied["status"] == "in_progress"
    assert (tmp_path / "quests" / qid / "AGENTS.md").exists()
    assert (tmp_path / "quests" / qid / "notes.md").exists()

    # 4. Coach internal commands: split -> pass -> pass -> merge -> add-card
    res = runner.invoke(
        app,
        [
            "_coach",
            "split",
            qid,
            "--sub",
            "倒数权重曲线::1/(k+r) 在 r=1 和 r=10 处的比值如何随 k 变化？",
            "--sub",
            "跨路噪声鲁棒性::为什么平滑头部比值能降低单路检索误召回的影响？",
        ],
    )
    assert res.exit_code == 0, res.output
    split_data = json.loads(res.output)
    sub1, sub2 = split_data["children"][0]["id"], split_data["children"][1]["id"]

    assert runner.invoke(app, ["_coach", "pass", sub1, "--conclusion", "k 越大，(k+10)/(k+1) 越接近 1。"]).exit_code == 0
    res_p2 = runner.invoke(app, ["_coach", "pass", sub2, "--conclusion", "头部权重压平后，多路共同出现的文档更容易胜出。"])
    assert res_p2.exit_code == 0
    assert json.loads(res_p2.output)["parent"]["status"] == "ready_to_merge"

    res_merge = runner.invoke(
        app,
        ["_coach", "merge", qid, "--synthesis", "k 控制头部陡峭度：k 增大压平高排名差距，更偏好跨路共识而非单路置顶。"],
    )
    assert res_merge.exit_code == 0
    assert json.loads(res_merge.output)["quest"]["status"] == "passed"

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
    card_data = json.loads(res_card.output)
    cid = card_data["card"]["id"]
    assert card_data["quest"]["status"] == "mastered"

    # 5. Internal Mod APIs: due & rate
    res_due = runner.invoke(app, ["_api", "due"])
    assert res_due.exit_code == 0
    due_data = json.loads(res_due.output)
    assert due_data["due_count"] == 1
    assert due_data["cards"][0]["id"] == cid

    res_rate = runner.invoke(app, ["_api", "rate", cid, "3", "--duration-ms", "1500"])
    assert res_rate.exit_code == 0
    rate_data = json.loads(res_rate.output)
    assert rate_data["ok"] is True
    assert rate_data["remaining_due"] == 0

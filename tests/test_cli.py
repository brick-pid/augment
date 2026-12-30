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


def test_atomic_agent_crud_primitives_get_create_update_delete(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("AUGMENT_HOME", str(tmp_path))

    # 1. GET full tree
    res_tree = runner.invoke(app, ["_api", "get"])
    assert res_tree.exit_code == 0, res_tree.output
    assert json.loads(res_tree.output)["stats"]["total_quests"] == 33

    # 2. CREATE a new capability domain and a quest under it
    res_dom = runner.invoke(
        app,
        [
            "_api",
            "create",
            "多模态 Agent",
            "--kind",
            "domain",
            "--question",
            "为什么视觉-动作闭环比纯文本工具调用更容易出现状态漂移？",
            "--id",
            "multimodal-agent",
        ],
    )
    assert res_dom.exit_code == 0, res_dom.output
    assert json.loads(res_dom.output)["quest"]["kind"] == "domain"

    res_q = runner.invoke(
        app,
        [
            "_api",
            "create",
            "GUI Grounding 误差",
            "--kind",
            "quest",
            "--question",
            "为什么坐标定位误差会在多步 GUI 交互中指数放大？",
            "--parent",
            "multimodal-agent",
            "--ref",
            "OSWorld::https://arxiv.org/abs/2404.07972",
        ],
    )
    assert res_q.exit_code == 0, res_q.output
    qid = json.loads(res_q.output)["quest"]["id"]

    # Adding child automatically transitioned the new domain to `split`
    dom_detail = json.loads(runner.invoke(app, ["_api", "get", "multimodal-agent"]).output)
    assert dom_detail["quest"]["status"] == "split"
    assert len(dom_detail["children"]) == 1

    # 3. UPDATE atomically edits title, appends ref, sets order, AND reparents to `agent-loop`
    res_upd = runner.invoke(
        app,
        [
            "_api",
            "update",
            qid,
            "--title",
            "GUI Grounding 漂移分析",
            "--parent",
            "agent-loop",
            "--order",
            "0",
            "--ref",
            "SeeClick::https://arxiv.org/abs/2401.10935",
        ],
    )
    assert res_upd.exit_code == 0, res_upd.output
    upd_payload = json.loads(res_upd.output)
    assert upd_payload["old_parent_id"] == "multimodal-agent"
    assert upd_payload["new_parent_id"] == "agent-loop"
    assert upd_payload["quest"]["title"] == "GUI Grounding 漂移分析"
    assert len(upd_payload["quest"]["refs"]) == 2

    # Cycle protection: cannot move parent under its own descendant
    bad_cycle = runner.invoke(app, ["_api", "update", "agent-loop", "--parent", qid])
    assert bad_cycle.exit_code == 1
    assert "环" in json.loads(bad_cycle.output)["error"]

    # 4. DELETE rejects non-empty domain without --recursive, succeeds with leaf or --recursive, preserves notes.md
    runner.invoke(app, ["study", qid, "--no-herdr", "--json"])
    notes_file = tmp_path / "quests" / qid / "notes.md"
    notes_file.write_text("# My handwritten note\n", encoding="utf-8")

    # Move back under multimodal-agent to test recursive guard
    assert runner.invoke(app, ["_api", "update", qid, "--parent", "multimodal-agent"]).exit_code == 0
    bad_del = runner.invoke(app, ["_api", "delete", "multimodal-agent"])
    assert bad_del.exit_code == 1
    assert "--recursive" in json.loads(bad_del.output)["error"]

    ok_del = runner.invoke(app, ["_api", "delete", "multimodal-agent", "--recursive"])
    assert ok_del.exit_code == 0, ok_del.output
    del_payload = json.loads(ok_del.output)
    assert set(del_payload["removed_ids"]) == {"multimodal-agent", qid}
    # Handwritten notes.md is NEVER destroyed on disk!
    assert notes_file.is_file() and "handwritten" in notes_file.read_text(encoding="utf-8")
    # ui_state.json and learning_profile.md are synced immediately
    assert "multimodal-agent" not in (tmp_path / "learning_profile.md").read_text(encoding="utf-8")

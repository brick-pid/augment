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


def test_cli_coach_namespace_removed() -> None:
    res = runner.invoke(app, ["_coach", "finish", "root"])
    assert res.exit_code != 0


def test_cli_auto_generated_command_docs_from_typer_registry() -> None:
    from augment.cli_docs import render_api_command_docs

    docs = render_api_command_docs()
    for cmd in ("augment _api get", "augment _api create", "augment _api update", "augment _api delete",
                "augment _api split", "augment _api merge", "augment _api finish", "augment _api link-heptabase",
                "augment _api rate"):
        assert cmd in docs
    assert "_coach" not in docs


def test_cli_end_to_end_without_herdr(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("AUGMENT_HOME", str(tmp_path))

    # 1. Default status command seeds DB: 4 split containers + 17 todo leaf quests
    res = runner.invoke(app, ["--json"])
    assert res.exit_code == 0, res.output
    state = json.loads(res.output)
    assert state["stats"]["total_quests"] == 21
    assert state["stats"]["todo_quests"] == 17

    # Study on a domain or goal container must fail cleanly with child suggestions
    bad_study = runner.invoke(app, ["study", "agent-loop", "--no-herdr", "--json"])
    assert bad_study.exit_code == 1
    bad_payload = json.loads(bad_study.output)
    assert bad_payload["ok"] is False
    assert "codex-code-agent" in bad_payload["error"]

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

    # 3. Study (--no-herdr) -> active & shared quests/AGENTS.md + per-quest notes.md (no per-quest AGENTS.md)
    res = runner.invoke(app, ["study", qid, "--no-herdr", "--json"])
    assert res.exit_code == 0, res.output
    assert json.loads(res.output)["status"] == "active"
    assert (tmp_path / "quests" / "AGENTS.md").exists()
    assert not (tmp_path / "quests" / qid / "AGENTS.md").exists()
    assert (tmp_path / "quests" / qid / "notes.md").exists()

    # 4. Split into 2 subquests via unified `_api split`
    res = runner.invoke(
        app,
        [
            "_api",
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

    # Attempting to finish parent with children must fail
    bad_finish = runner.invoke(app, ["_api", "finish", qid, "--conclusion", "bypass"])
    assert bad_finish.exit_code != 0

    # Study and finish both children (with card quality gate check + valid card) -> parent becomes ready
    assert runner.invoke(app, ["study", sub1, "--no-herdr", "--json"]).exit_code == 0
    bad_card = runner.invoke(
        app,
        ["_api", "finish", sub1, "--conclusion", "k 越大头部比值越接近 1。", "--card", "idea::无问号卡片::短答"],
    )
    assert bad_card.exit_code != 0

    res_f1 = runner.invoke(
        app,
        [
            "_api",
            "finish",
            sub1,
            "--conclusion",
            "k 越大头部比值越接近 1。",
            "--card",
            "idea::RRF 中平滑常数 k 增大时，融合结果更偏向什么？::弱化单路排名第一的权重优势，更偏向多路共同召回的共识文档。",
        ],
    )
    assert res_f1.exit_code == 0, res_f1.output
    cid = json.loads(res_f1.output)["cards_created"][0]["id"]

    assert runner.invoke(app, ["study", sub2, "--no-herdr", "--json"]).exit_code == 0
    res_p2 = runner.invoke(app, ["_api", "finish", sub2, "--conclusion", "压平头部后多路共识更容易胜出。"])
    assert res_p2.exit_code == 0, res_p2.output
    assert json.loads(res_p2.output)["parent"]["status"] == "ready"

    # Merge parent with synthesis
    res_merge = runner.invoke(
        app,
        ["_api", "merge", qid, "--synthesis", "k 控制头部陡峭度：k 增大压平高排名差距，更偏好跨路共识而非单路置顶。"],
    )
    assert res_merge.exit_code == 0
    assert json.loads(res_merge.output)["quest"]["status"] == "done"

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
    assert json.loads(res_tree.output)["stats"]["total_quests"] == 21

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


def test_atomic_coach_finish_preserves_handwritten_notes_and_is_idempotent(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("AUGMENT_HOME", str(tmp_path))

    # Start studying self-alias-resolution and add handwritten notes
    assert runner.invoke(app, ["study", "self-alias-resolution", "--no-herdr", "--json"]).exit_code == 0
    notes_path = tmp_path / "quests" / "self-alias-resolution" / "notes.md"
    notes_path.write_text("# 本人识别与别名归并\n\n## 我的手写笔记\n- 关键直觉：先观察再想下一步。\n", encoding="utf-8")

    # 1. Atomic failure: bad card (no question mark) must reject upfront without touching notes.md or quest status
    bad = runner.invoke(
        app,
        [
            "_api",
            "finish",
            "self-alias-resolution",
            "--motivation",
            "避免长程规划失真",
            "--mechanism",
            "Thought-Action-Observation 交替闭环",
            "--notes-summary",
            "这段总结不应写入",
            "--card",
            "idea::没有问号的坏卡片::简短回答",
        ],
    )
    assert bad.exit_code == 1
    assert "问号" in json.loads(bad.output)["error"]
    assert "这段总结不应写入" not in notes_path.read_text(encoding="utf-8")
    assert json.loads(runner.invoke(app, ["_api", "get", "self-alias-resolution"]).output)["quest"]["status"] == "active"

    # 2. First valid finish: upserts summary block, keeps handwritten lines, creates 2 cards, marks done, returns Heptabase payload
    res1 = runner.invoke(
        app,
        [
            "_api",
            "finish",
            "self-alias-resolution",
            "--motivation",
            "纯推理易产生幻觉，需要外部环境反馈纠偏",
            "--mechanism",
            "将 Thought 推理轨迹与 Action/Observation 工具执行交替耦合",
            "--notes-summary",
            "- 动机：用环境观测校准每步推理。\n- 机制：Thought -> Action -> Observation 循环。",
            "--card",
            "idea::为什么 ReAct 比纯 CoT 更不容易在多步任务中产生事实幻觉？::因为每步推理后都会通过 Action 获取真实环境 Observation，及时纠正错误假设。",
            "--card",
            "structure::ReAct 在执行循环中如何把推理和行动耦合起来？::交替生成 Thought、Action 并在执行后将 Observation 拼回上下文作为下一步输入。",
        ],
    )
    assert res1.exit_code == 0, res1.output
    data1 = json.loads(res1.output)
    assert data1["ok"] is True
    assert data1["quest"]["status"] == "done"
    assert data1["notes_updated"] is True
    assert len(data1["cards_created"]) == 2
    assert data1["next_quest_id"] == "progressive-disclosure"

    hb1 = data1["heptabase_sync"]
    assert hb1["action"] == "create_and_place"
    assert hb1["card_id"] is None
    assert "纯推理易产生幻觉" in hb1["suggested_markdown"]
    assert "Thought 推理轨迹" in hb1["suggested_markdown"]
    assert "为什么 ReAct 比纯 CoT" in hb1["suggested_markdown"]

    notes_after_1 = notes_path.read_text(encoding="utf-8")
    assert "我的手写笔记" in notes_after_1
    assert "先观察再想下一步" in notes_after_1
    assert "<!-- augment:summary:start -->" in notes_after_1
    assert "用环境观测校准每步推理" in notes_after_1

    # 3. Link Heptabase card and run finish a second time: updates summary block in-place (no duplicate block),
    # keeps handwritten text intact, and switches heptabase_sync action to update_in_place
    card_uuid = "11111111-2222-4333-8444-555555555555"
    wb_uuid = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
    res2 = runner.invoke(
        app,
        [
            "_api",
            "finish",
            "self-alias-resolution",
            "--motivation",
            "动态环境下需要观测闭环纠偏",
            "--mechanism",
            "Thought-Action-Observation 交替循环并写回上下文",
            "--notes-summary",
            "- 更新版总结：交替循环让推理始终锚定在真实观测上。",
            "--heptabase-card-id",
            card_uuid,
            "--heptabase-whiteboard-id",
            wb_uuid,
        ],
    )
    assert res2.exit_code == 0, res2.output
    data2 = json.loads(res2.output)
    assert data2["quest"]["status"] == "done"
    assert data2["heptabase_sync"]["action"] == "update_in_place"
    assert data2["heptabase_sync"]["card_id"] == card_uuid
    assert data2["heptabase_sync"]["whiteboard_id"] == wb_uuid

    notes_after_2 = notes_path.read_text(encoding="utf-8")
    assert "先观察再想下一步" in notes_after_2
    assert notes_after_2.count("<!-- augment:summary:start -->") == 1
    assert "更新版总结" in notes_after_2
    assert "用环境观测校准每步推理" not in notes_after_2

    # learning_profile.md and SKILL.md reflect auto-generated `_api` command reference
    profile = (tmp_path / "learning_profile.md").read_text(encoding="utf-8")
    assert "self-alias-resolution" in profile and "Heptabase 已同步" in profile
    assert "augment _api finish" in profile
    skill_text = (tmp_path / "SKILL.md").read_text(encoding="utf-8")
    assert "augment _api finish" in skill_text
    assert "_coach" not in skill_text

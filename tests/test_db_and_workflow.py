"""Comprehensive tests for state machine, slug IDs, seed strictness, card quality, rework, and timers."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from augment import workflow
from augment.coach import build_opening_prompt, render_coach_instructions
from augment.db import AugmentDB
from augment.models import CardType, QuestKind, QuestStatus, validate_transition
from augment.paths import ui_state_path
from augment.workspace import ensure_quest_workspace, ensure_seeded


def test_pytest_isolation_guard_rejects_unset_home(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AUGMENT_HOME", raising=False)
    with pytest.raises(RuntimeError, match="AUGMENT_HOME"):
        AugmentDB()


def test_seed_strictness_and_all_todo_with_refs(tmp_path: Path) -> None:
    # Missing seed file must raise, never silently return 0
    with AugmentDB(home=tmp_path / "missing") as db:
        with pytest.raises(FileNotFoundError):
            ensure_seeded(db, seed_path=tmp_path / "does-not-exist.json")

    # Malformed seed JSON must raise
    bad_seed = tmp_path / "bad.json"
    bad_seed.write_text("{not valid json", encoding="utf-8")
    with AugmentDB(home=tmp_path / "bad") as db:
        with pytest.raises(ValueError, match="JSON"):
            ensure_seeded(db, seed_path=bad_seed)

    # Valid built-in seed loads 21 quests: 4 container nodes (goal + 3 domains) are `split`, 17 leaf quests are `todo`
    with AugmentDB(home=tmp_path / "ok") as db:
        count = ensure_seeded(db)
        assert count == 21
        assert ensure_seeded(db) == 0

        quests = db.list_quests()
        containers = [q for q in quests if q.kind in {QuestKind.GOAL, QuestKind.DOMAIN}]
        leaves = [q for q in quests if q.kind == QuestKind.QUEST]
        assert len(containers) == 4
        assert len(leaves) == 17
        assert all(q.status == QuestStatus.SPLIT for q in containers)
        assert all(q.status == QuestStatus.TODO for q in leaves)
        assert all(len(q.refs) >= 1 for q in quests)
        assert len(db.list_cards()) == 0

        snap = json.loads(ui_state_path(tmp_path / "ok").read_text(encoding="utf-8"))
        assert snap["stats"]["total_quests"] == 21
        assert snap["stats"]["split_quests"] == 4
        assert snap["stats"]["todo_quests"] == 17
        assert snap["stats"]["total_cards"] == 0
        assert snap["today_recommended_quest_id"] == "self-alias-resolution"


def test_slug_id_generation(tmp_path: Path) -> None:
    with AugmentDB(home=tmp_path) as db:
        q1 = workflow.add_quest(db, question="为什么 RRF Fusion 在混合检索中有效？", title="RRF Fusion")
        q2 = workflow.add_quest(db, question="RRF Fusion 失效边界？", title="RRF Fusion")
        q3 = workflow.add_quest(db, question="为什么上下文压缩会丢信息？", title="上下文压缩损失")
        assert q1.id == "rrf-fusion"
        assert q2.id == "rrf-fusion-2"
        assert q3.id == "compress-context" or "context" in q3.id or "compress" in q3.id
        assert not q1.id.startswith("q1")


def test_state_transition_table_legal_and_illegal() -> None:
    # Legal transitions
    assert validate_transition(QuestStatus.TODO, QuestStatus.ACTIVE) == QuestStatus.ACTIVE
    assert validate_transition(QuestStatus.ACTIVE, QuestStatus.DONE) == QuestStatus.DONE
    assert validate_transition(QuestStatus.ACTIVE, QuestStatus.SPLIT) == QuestStatus.SPLIT
    assert validate_transition(QuestStatus.SPLIT, QuestStatus.READY, allow_system_ready=True) == QuestStatus.READY
    assert validate_transition(QuestStatus.READY, QuestStatus.DONE) == QuestStatus.DONE
    assert validate_transition(QuestStatus.ACTIVE, QuestStatus.PARKED) == QuestStatus.PARKED
    assert validate_transition(QuestStatus.PARKED, QuestStatus.ACTIVE) == QuestStatus.ACTIVE

    # Illegal transitions
    with pytest.raises(ValueError, match="ready"):
        validate_transition(QuestStatus.SPLIT, QuestStatus.READY, allow_system_ready=False)
    with pytest.raises(ValueError, match="不允许"):
        validate_transition(QuestStatus.TODO, QuestStatus.DONE)
    with pytest.raises(ValueError, match="不允许"):
        validate_transition(QuestStatus.TODO, QuestStatus.READY, allow_system_ready=True)
    with pytest.raises(ValueError, match="不允许"):
        validate_transition(QuestStatus.SPLIT, QuestStatus.DONE)
    with pytest.raises(ValueError, match="不允许"):
        validate_transition(QuestStatus.DONE, QuestStatus.PARKED)
    with pytest.raises(ValueError, match="不允许"):
        validate_transition(QuestStatus.PARKED, QuestStatus.DONE)


def test_workflow_constraints_split_pass_merge_park_resume(tmp_path: Path) -> None:
    with AugmentDB(home=tmp_path) as db:
        ensure_seeded(db)
        parent = workflow.add_quest(
            db,
            question="Self-consistency 为什么在偏差下失效？",
            title="SC Bias Analysis",
            parent_ref="eval-pref",
        )
        assert parent.id == "sc-bias-analysis"

        # Cannot pass a todo quest directly (must study -> active first)
        with pytest.raises(ValueError, match="不允许"):
            workflow.pass_quest(db, parent.id, conclusion="skip")

        # Start study -> active
        workflow.prepare_study(db, parent.id)
        assert db.get_quest(parent.id).status == QuestStatus.ACTIVE  # type: ignore[union-attr]

        # Split enforces 2..4 subquests
        with pytest.raises(ValueError, match="2 到 4"):
            workflow.split_quest(db, parent.id, [("Only one", "Single subquest")])
        with pytest.raises(ValueError, match="2 到 4"):
            workflow.split_quest(db, parent.id, [(f"S{i}", f"Q{i}") for i in range(5)])

        updated_parent, children = workflow.split_quest(
            db,
            parent.id,
            [
                ("Independent Voting", "独立误差下为什么收敛？"),
                ("Correlated Bias", "系统偏差下为什么锁定错答？"),
            ],
        )
        assert updated_parent.status == QuestStatus.SPLIT
        c1, c2 = children

        # Parent with children CANNOT be passed directly
        with pytest.raises(ValueError, match="禁止直接 pass"):
            workflow.pass_quest(db, parent.id, conclusion="bypass")

        # Solve child 1 with core motivation + mechanism only (assumptions & boundaries optional!)
        workflow.prepare_study(db, c1.id)
        passed1, p_after_1 = workflow.pass_quest(
            db,
            c1.id,
            motivation="利用独立路径抵消随机错误",
            mechanism="多数投票取众数",
        )
        assert passed1.status == QuestStatus.DONE
        assert "动机" in passed1.conclusion and "机制" in passed1.conclusion
        assert "假设" not in passed1.conclusion and "边界" not in passed1.conclusion
        assert p_after_1 is not None and p_after_1.status == QuestStatus.SPLIT

        # Solve child 2 -> parent automatically becomes READY
        workflow.prepare_study(db, c2.id)
        _, p_after_2 = workflow.pass_quest(db, c2.id, conclusion="系统偏差让错误答案成为众数。")
        assert p_after_2 is not None and p_after_2.status == QuestStatus.READY

        # Daily recommendation prioritizes READY quest
        assert db.recommend_quest_id() == parent.id

        # Opening prompt for READY parent mentions merge review back to parent
        opening = build_opening_prompt(db, p_after_2)
        assert "合并复盘" in opening and "父题" in opening

        # Merge rejects empty synthesis
        with pytest.raises(ValueError, match="synthesis"):
            workflow.merge_quest(db, parent.id, synthesis="   ")

        # Valid merge transitions READY -> DONE
        merged, _ = workflow.merge_quest(db, parent.id, synthesis="独立分散决定收敛速度，众数正确决定收敛目标。")
        assert merged.status == QuestStatus.DONE

        # Park & resume on another leaf quest
        leaf = db.get_quest("dreaming-conflict")
        assert leaf is not None
        workflow.prepare_study(db, leaf.id)
        parked = workflow.park_quest(db, leaf.id)
        assert parked.status == QuestStatus.PARKED
        resumed = workflow.resume_quest(db, leaf.id)
        assert resumed.status == QuestStatus.ACTIVE


def test_card_quality_gate_rework_and_study_duration(tmp_path: Path) -> None:
    t0 = datetime(2026, 12, 30, 10, 0, 0, tzinfo=timezone.utc)
    with AugmentDB(home=tmp_path) as db:
        ensure_seeded(db)
        q = workflow.prepare_study(db, "rlm-memory-read", now=t0)

        # Reject 0 question marks
        with pytest.raises(ValueError, match="1 个问号"):
            workflow.add_card(db, q.id, card_type=CardType.IDEA, question="描述 RLM 的递归机制", answer="拆分外置历史")
        # Reject 2 question marks
        with pytest.raises(ValueError, match="1 个问号"):
            workflow.add_card(db, q.id, card_type=CardType.IDEA, question="RLM 怎么拆？何时退化？", answer="固定目标容易退化")
        # Reject >120 char answer
        with pytest.raises(ValueError, match="120"):
            workflow.add_card(db, q.id, card_type=CardType.IDEA, question="RLM 何时容易退化？", answer="字" * 121)

        # Valid card succeeds and does NOT introduce a 'mastered' status
        card, refreshed_q = workflow.add_card(
            db,
            q.id,
            card_type=CardType.IDEA,
            question="RLM 把长历史放进外部环境后，为什么在固定每日出卡链路里容易退化？",
            answer="目标固定时无需动态探索，容易退化成廉价小模型过滤器。",
        )
        assert refreshed_q.status == QuestStatus.ACTIVE

        # Two consecutive Again ratings trigger needs_rework
        c_after_1, _ = workflow.review_card(db, card.id, 1, now=t0)
        assert c_after_1.consecutive_again == 1
        assert db.build_ui_state(now=t0).stats.rework_quests == 0

        c_after_2, _ = workflow.review_card(db, card.id, 1, now=t0 + timedelta(minutes=2))
        assert c_after_2.consecutive_again == 2
        state = db.build_ui_state(now=t0 + timedelta(minutes=2))
        rlm_node = next(n for n in state.quests if n.id == "rlm-memory-read")
        assert rlm_node.needs_rework is True
        assert card.id in rlm_node.rework_card_ids

        # Coach opening prompt prioritizes rework card
        rework_prompt = build_opening_prompt(db, db.get_quest("rlm-memory-read"))  # type: ignore[arg-type]
        assert "回炉" in rework_prompt and card.id in rework_prompt

        # Rating Good resets rework flag
        c_after_3, _ = workflow.review_card(db, card.id, 3, now=t0 + timedelta(minutes=5))
        assert c_after_3.consecutive_again == 0

        # Study duration >= 30 min triggers split nudge in Coach instructions & opening prompt
        workflow.prepare_study(db, "dreaming-conflict", now=t0 + timedelta(minutes=35))
        rlm_flushed = db.get_quest("rlm-memory-read")
        assert rlm_flushed is not None
        assert rlm_flushed.study_seconds >= 35 * 60
        instructions = render_coach_instructions(db, rlm_flushed)
        assert "35 分钟" in instructions and "拆" in instructions
        opening_30 = build_opening_prompt(db, rlm_flushed)
        assert "35 分钟" in opening_30 and "拆" in opening_30

        # Workspace quest.md includes refs
        qdir = ensure_quest_workspace(db, "rlm-memory-read")
        assert "Recursive Language Models" in (qdir / "quest.md").read_text(encoding="utf-8")


def test_coach_instructions_enforce_confirm_and_readonly_notes(tmp_path: Path) -> None:
    from augment.coach import build_coach_argv

    with AugmentDB(home=tmp_path) as db:
        ensure_seeded(db)
        q = db.get_quest("self-alias-resolution")
        assert q is not None
        instructions = render_coach_instructions(db, q)
        assert "augment _coach" in instructions
        assert "确认" in instructions
        assert "notes.md" in instructions and "保留用户已手写的内容" in instructions
        assert "augment _coach finish" in instructions
        assert "具体场景、真实 case、反例" in instructions
        assert "苏格拉底式引导" in instructions
        assert "不要纯抛抽象问题" in build_opening_prompt(db, q)
        # Auto mode preserved on default agy launch
        argv = build_coach_argv(db, q, agent="agy", platform="darwin")
        assert "agy" in argv[2] and "-i" in argv[2]


def test_complete_quest_from_notes_and_extract_conclusion(tmp_path: Path) -> None:
    with AugmentDB(home=tmp_path) as db:
        ensure_seeded(db)
        q = workflow.prepare_study(db, "self-alias-resolution")
        notes_path = tmp_path / "quests" / q.id / "notes.md"

        # Blank template produces a clean fallback conclusion
        blank_conc = workflow.extract_conclusion_from_notes(notes_path)
        assert "已完成学习" in blank_conc

        # Populated notes.md extracts meaningful lines without HTML comments or empty stubs
        notes_path.write_text(
            "# 本人识别\n\n> 问题：测试\n\n<!-- comment -->\n\n## 2. 讲回去草稿\n\n"
            "- 动机（为什么这样设计）：交替耦合减少长程规划漂移。\n"
            "- 机制（具体怎么实现）：Thought -> Action -> Observation 闭环。\n"
            "- 延伸追问（可选：假设 / 边界 / Follow-up）：\n",
            encoding="utf-8",
        )
        updated, _parent, next_id = workflow.complete_quest_from_notes(db, q.id)
        assert updated.status == QuestStatus.DONE
        assert "交替耦合减少长程规划漂移" in updated.conclusion
        assert "Thought -> Action -> Observation" in updated.conclusion
        assert "comment" not in updated.conclusion
        assert next_id == "progressive-disclosure"


def test_heptabase_card_binding_and_coach_sync_instructions(tmp_path: Path) -> None:
    with AugmentDB(home=tmp_path) as db:
        ensure_seeded(db)
        q = db.get_quest("self-alias-resolution")
        assert q is not None
        assert q.heptabase_card_id is None

        # Before linking: instructions describe create_object + place_whiteboard_objects + link-heptabase
        instr_before = render_coach_instructions(db, q)
        assert "heptabase-mcp" in instr_before
        assert "read_space_instructions" in instr_before
        assert "create_object" in instr_before
        assert "place_whiteboard_objects" in instr_before
        assert "link-heptabase self-alias-resolution" in instr_before
        assert "尚未同步" in instr_before

        # Link Heptabase card + whiteboard
        card_uuid = "11111111-2222-4333-8444-555555555555"
        wb_uuid = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
        linked = db.set_quest_heptabase(q.id, card_uuid, whiteboard_id=wb_uuid)
        assert linked.heptabase_card_id == card_uuid
        assert linked.heptabase_whiteboard_id == wb_uuid

        # Persists in ui_state.json, quest.md, and Coach instructions
        ui = db.build_ui_state()
        node = next(n for n in ui.quests if n.id == q.id)
        assert node.heptabase_card_id == card_uuid
        assert node.heptabase_whiteboard_id == wb_uuid

        qdir = ensure_quest_workspace(db, q.id)
        assert card_uuid in (qdir / "quest.md").read_text(encoding="utf-8")
        instr_after = render_coach_instructions(db, linked)
        assert card_uuid in instr_after
        assert "edit_note_card_content" in instr_after


def test_learning_profile_auto_sync_for_personal_agents(tmp_path: Path) -> None:
    from augment.paths import bridge_skill_path, learning_profile_path

    t0 = datetime(2026, 12, 30, 12, 0, 0, tzinfo=timezone.utc)
    with AugmentDB(home=tmp_path) as db:
        ensure_seeded(db)
        # Pass one quest and link Heptabase, activate another, and create a rework card
        workflow.prepare_study(db, "self-alias-resolution", now=t0)
        workflow.pass_quest(
            db,
            "self-alias-resolution",
            motivation="避免一次性全盘规划在动态环境失真",
            mechanism="推理与工具观察交替闭环",
            now=t0,
        )
        db.set_quest_heptabase("self-alias-resolution", "11111111-2222-4333-8444-555555555555")

        workflow.prepare_study(db, "dreaming-conflict", now=t0)
        card, _ = workflow.add_card(
            db,
            "dreaming-conflict",
            card_type=CardType.IDEA,
            question="离线 Dreaming 为什么可能悄悄覆盖正确旧判断？",
            answer="仅按时间取最新会误把后来的噪声推断当成新真值。",
        )
        workflow.review_card(db, card.id, 1, now=t0)
        workflow.review_card(db, card.id, 1, now=t0 + timedelta(minutes=1))

        profile_file = learning_profile_path(tmp_path)
        skill_file = bridge_skill_path(tmp_path)
        assert profile_file.is_file()
        assert skill_file.is_file()
        assert "augment-bridge" in skill_file.read_text(encoding="utf-8")
        text = profile_file.read_text(encoding="utf-8")
        assert "# Augment Learning Profile" in text
        assert "## 1. 当前学习中" in text and "dreaming-conflict" in text
        assert "## 2. 需回炉补强" in text and "离线 Dreaming 为什么可能悄悄覆盖正确旧判断？" in text
        assert "## 4. 已掌握" in text and "self-alias-resolution" in text and "Heptabase 已同步" in text
        assert "避免一次性全盘规划" in text
        assert "## 5. 能力域与课题目录" in text and "memory-rag" in text
        assert "augment _api create" in text
        assert "augment _api update" in text
        assert "augment _api delete" in text
        assert len(text.encode("utf-8")) < 8192


def test_migration_todo_with_children_to_split_and_study_rejects_groups(tmp_path: Path) -> None:
    # Seed DB, then manually regress root & agent-loop back to `todo` to simulate v0.3.0 DB
    with AugmentDB(home=tmp_path) as db:
        ensure_seeded(db)
        db.conn.execute("UPDATE quests SET status = 'todo' WHERE id IN ('root', 'agent-loop')")
        db.conn.commit()

    # Re-opening DB triggers one-time migration: any `todo` node with children becomes `split`
    with AugmentDB(home=tmp_path) as db:
        assert db.get_quest("root").status == QuestStatus.SPLIT  # type: ignore[union-attr]
        assert db.get_quest("agent-loop").status == QuestStatus.SPLIT  # type: ignore[union-attr]
        assert db.get_quest("codex-code-agent").status == QuestStatus.TODO  # type: ignore[union-attr]

        # `prepare_study` must reject goal and domain nodes with child suggestions
        with pytest.raises(ValueError, match="长期目标") as exc_root:
            workflow.prepare_study(db, "root")
        assert "agent-loop" in str(exc_root.value)

        with pytest.raises(ValueError, match="能力域") as exc_dom:
            workflow.prepare_study(db, "agent-loop")
        assert "codex-code-agent" in str(exc_dom.value)

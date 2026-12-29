"""Tests for AugmentDB, quest tree workflow (split -> pass -> ready_to_merge -> merge -> distill), and ui_state.json."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from augment.db import AugmentDB
from augment.models import CardType, QuestKind, QuestStatus
from augment.paths import ui_state_path
from augment.workspace import ensure_quest_workspace, ensure_seeded


def test_seed_and_tree_structure(tmp_path: Path) -> None:
    with AugmentDB(home=tmp_path) as db:
        count = ensure_seeded(db)
        assert count >= 30
        # Calling again is a no-op
        assert ensure_seeded(db) == 0

        root = db.get_quest("root")
        assert root is not None
        assert root.kind == QuestKind.GOAL
        assert root.title == "Agent 与 Harness 的算法思想"

        domains = db.get_children("root")
        assert len(domains) == 7
        assert all(d.kind == QuestKind.DOMAIN for d in domains)

        # ui_state.json was exported atomically
        snap_path = ui_state_path(tmp_path)
        assert snap_path.exists()
        snap = json.loads(snap_path.read_text(encoding="utf-8"))
        assert snap["stats"]["total_quests"] == count
        assert snap["coach_agent"] == "agy"


def test_full_learning_workflow(tmp_path: Path) -> None:
    with AugmentDB(home=tmp_path) as db:
        ensure_seeded(db)

        # 1. Add a real question under test-time-compute
        parent = db.create_quest(
            title="Self-consistency 的多数投票机制",
            question="Self-consistency 的多数投票为什么能提升准确率？",
            parent_id="test-time-compute",
        )
        assert parent.id == "q1"
        assert parent.status == QuestStatus.TODO

        # 2. Split into 2 subquests
        updated_parent, children = db.split_quest(
            parent.id,
            [
                ("独立误差下的收敛", "单次正确率 p>0.5 时为什么多数投票随 N 增大趋近 1？"),
                ("相关性与系统偏差", "当错误集中到同一错误答案时会发生什么？"),
            ],
        )
        assert updated_parent.status == QuestStatus.DECOMPOSED
        assert len(children) == 2
        c1, c2 = children

        # Cannot pass parent while children are incomplete
        with pytest.raises(ValueError, match="未通关的子题"):
            db.pass_quest(parent.id, conclusion=" premature ")

        # 3. Pass first child -> parent still decomposed
        db.pass_quest(c1.id, conclusion="Hoeffding 集中不等式。")
        assert db.get_quest(parent.id).status == QuestStatus.DECOMPOSED  # type: ignore[union-attr]

        # 4. Pass second child -> parent automatically becomes ready_to_merge
        db.pass_quest(c2.id, conclusion="偏差导致错误集中时投票会锁定误答。")
        refreshed_parent = db.get_quest(parent.id)
        assert refreshed_parent is not None
        assert refreshed_parent.status == QuestStatus.READY_TO_MERGE

        # 5. Merge back into parent
        merged = db.merge_quest(parent.id, synthesis="众数正确且错误分散才有效。")
        assert merged.status == QuestStatus.PASSED
        assert merged.conclusion == "众数正确且错误分散才有效。"

        # 6. Distill idea + structure cards -> parent promoted to mastered
        idea_card = db.create_card(
            quest_id=parent.id,
            card_type=CardType.IDEA,
            question="Self-consistency 失效的关键条件是什么？",
            answer="错误不分散，系统性偏差使某错误答案成为众数。",
        )
        struct_card = db.create_card(
            quest_id=parent.id,
            card_type=CardType.STRUCTURE,
            question="分析多数投票收益可拆为哪两块？",
            answer="独立集中速度 + 错误分布相关性。",
        )
        assert idea_card.id == "c1"
        assert struct_card.id == "c2"
        assert db.get_quest(parent.id).status == QuestStatus.MASTERED  # type: ignore[union-attr]

        # 7. Workspace files reflect quest metadata without overwriting notes.md
        qdir = ensure_quest_workspace(db, parent.id)
        notes = qdir / "notes.md"
        notes.write_text("# My custom notes\n", encoding="utf-8")
        ensure_quest_workspace(db, parent.id)
        assert notes.read_text(encoding="utf-8") == "# My custom notes\n"
        quest_md = (qdir / "quest.md").read_text(encoding="utf-8")
        assert "众数正确且错误分散才有效" in quest_md
        assert "思想卡" in quest_md
        assert "结构卡" in quest_md
        assert (qdir / "lab").is_dir()

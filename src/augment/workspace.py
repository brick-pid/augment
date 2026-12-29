"""Quest workspace file management (quest.md, notes.md, lab/) and seed loading."""

from __future__ import annotations

import json
from pathlib import Path

from augment.db import AugmentDB
from augment.models import Quest, QuestKind, QuestStatus
from augment.paths import quest_dir, seed_file

STATUS_ZH: dict[QuestStatus, str] = {
    QuestStatus.TODO: "待开始",
    QuestStatus.IN_PROGRESS: "学习中",
    QuestStatus.DECOMPOSED: "已拆题",
    QuestStatus.READY_TO_MERGE: "待合并",
    QuestStatus.PASSED: "已通关",
    QuestStatus.MASTERED: "已沉淀",
}


def render_quest_md(db: AugmentDB, quest: Quest) -> str:
    """Render quest.md with question, parent lineage, children status, and cards."""
    ancestors = db.get_ancestors(quest.id)
    children = db.get_children(quest.id)
    cards = db.list_cards(quest_id=quest.id)

    lines: list[str] = [
        f"# {quest.title}",
        "",
        f"- **ID**: `{quest.id}`",
        f"- **类型**: `{quest.kind.value}`",
        f"- **状态**: {STATUS_ZH.get(quest.status, quest.status.value)} (`{quest.status.value}`)",
    ]
    if ancestors:
        crumb = " → ".join(f"{a.title} (`{a.id}`)" for a in ancestors)
        lines.append(f"- **父题路径**: {crumb}")
        parent = ancestors[-1]
        lines.append(f"- **直接父题**: {parent.title} (`{parent.id}`)")
        lines.append(f"  - 父题问题：{parent.question}")
    else:
        lines.append("- **父题**: 无（根课题）")

    lines.extend(
        [
            "",
            "## 核心问题",
            "",
            quest.question,
            "",
        ]
    )

    if quest.conclusion:
        lines.extend(
            [
                "## 当前结论 / 合并总结",
                "",
                quest.conclusion,
                "",
            ]
        )

    if children:
        lines.append("## 子题进度")
        lines.append("")
        for child in children:
            mark = "x" if child.is_completed else " "
            zh = STATUS_ZH.get(child.status, child.status.value)
            tail = f" — 结论：{child.conclusion}" if child.conclusion else ""
            lines.append(f"- [{mark}] `{child.id}` **{child.title}** ({zh}){tail}")
        lines.append("")

    if cards:
        lines.append("## 已提炼卡片")
        lines.append("")
        for c in cards:
            ctype = "思想卡" if c.card_type.value == "idea" else "结构卡"
            lines.append(f"- `{c.id}` [{ctype}] **问**：{c.question}")
            lines.append(f"  - **答**：{c.answer}")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def default_notes_md(quest: Quest) -> str:
    """Initial template for notes.md (never overwritten once user edits it)."""
    return (
        f"# {quest.title} — 理解笔记\n\n"
        f"> 问题：{quest.question}\n\n"
        "## 1. 我的直觉与尝试推导\n\n"
        "<!-- 用自己的话写下直觉、假设与推导；卡住的地方直接标出来。 -->\n\n"
        "## 2. 讲回去（Teach-back）草稿\n\n"
        "<!-- 把核心机制讲给 Coach 听，记录 Coach 指出的漏洞。 -->\n\n"
        "## 3. 拆题与子题结论\n\n"
        "<!-- 卡住时记下拆法；子题通关后在此汇总，再合并推出父结论。 -->\n\n"
        "## 4. 合并与提炼\n\n"
        "<!-- 最终结论、适用边界、以及待提炼的思想卡 / 结构卡。 -->\n"
    )


def ensure_quest_workspace(db: AugmentDB, quest_id: str) -> Path:
    """Ensure quests/<id>/{quest.md, notes.md, lab/} exists and quest.md is up to date."""
    quest = db.get_quest(quest_id)
    if quest is None:
        raise KeyError(f"课题不存在: {quest_id}")
    qdir = quest_dir(quest.id, db.home)
    lab_dir = qdir / "lab"
    qdir.mkdir(parents=True, exist_ok=True)
    lab_dir.mkdir(parents=True, exist_ok=True)

    # quest.md is control-plane generated metadata, always kept fresh.
    (qdir / "quest.md").write_text(render_quest_md(db, quest), encoding="utf-8")

    # notes.md belongs to the learner — create only if missing.
    notes_path = qdir / "notes.md"
    if not notes_path.exists():
        notes_path.write_text(default_notes_md(quest), encoding="utf-8")

    return qdir


def sync_quest_and_parent_files(db: AugmentDB, quest_id: str) -> None:
    """Refresh quest.md for quest_id and its parent (if any)."""
    quest = db.get_quest(quest_id)
    if quest is None:
        return
    ensure_quest_workspace(db, quest.id)
    if quest.parent_id and db.get_quest(quest.parent_id) is not None:
        ensure_quest_workspace(db, quest.parent_id)


def ensure_seeded(db: AugmentDB, seed_path: Path | None = None) -> int:
    """Populate built-in quests from quests_seed/seed.json if the database has no quests yet."""
    if db.count_quests() > 0:
        return 0
    path = seed_path or seed_file()
    if not path.exists():
        return 0
    payload = json.loads(path.read_text(encoding="utf-8"))
    items = payload.get("quests", [])
    created = 0
    for idx, item in enumerate(items):
        db.create_quest(
            quest_id=item["id"],
            parent_id=item.get("parent_id"),
            kind=QuestKind(item.get("kind", "quest")),
            title=item["title"],
            question=item.get("question") or item["title"],
            status=QuestStatus(item.get("status", "todo")),
            order_index=item.get("order_index", idx),
            sync_ui=False,
        )
        created += 1

    # Ensure root & direct quest workspace files are lazily ready; create root immediately.
    if db.get_quest("root") is not None:
        ensure_quest_workspace(db, "root")
    db.export_ui_state()
    return created

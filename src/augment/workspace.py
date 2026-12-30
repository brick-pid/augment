"""Quest workspace file management (quest.md, notes.md, lab/) and strict seed loading."""

from __future__ import annotations

import json
from pathlib import Path

from augment.db import AugmentDB, _live_study_seconds
from augment.models import Quest, QuestKind, QuestRef, QuestStatus, utc_now
from augment.paths import quest_dir, read_seed_json_text

STATUS_ZH: dict[QuestStatus, str] = {
    QuestStatus.TODO: "未开始",
    QuestStatus.ACTIVE: "学习中",
    QuestStatus.SPLIT: "已拆题",
    QuestStatus.READY: "待合并",
    QuestStatus.DONE: "已通关",
    QuestStatus.PARKED: "已搁置",
}


def render_quest_md(db: AugmentDB, quest: Quest) -> str:
    """Render quest.md with core question, lineage, refs, rework alerts, children, and cards."""
    ancestors = db.get_ancestors(quest.id)
    children = db.get_children(quest.id)
    cards = db.list_cards(quest_id=quest.id)
    rework_cards = [c for c in cards if c.consecutive_again >= 2]
    study_mins = _live_study_seconds(quest, utc_now()) // 60

    lines: list[str] = [
        f"# {quest.title}",
        "",
        f"- **ID**: `{quest.id}`",
        f"- **类型**: `{quest.kind.value}`",
        f"- **状态**: {STATUS_ZH.get(quest.status, quest.status.value)} (`{quest.status.value}`)",
        f"- **累计学习时长**: {study_mins} 分钟",
    ]
    if quest.heptabase_card_id:
        wb_tail = f"（白板 `{quest.heptabase_whiteboard_id}`）" if quest.heptabase_whiteboard_id else ""
        lines.append(f"- **Heptabase 笔记卡**: `{quest.heptabase_card_id}`{wb_tail}")
    if ancestors:
        crumb = " → ".join(f"{a.title} (`{a.id}`)" for a in ancestors)
        lines.append(f"- **父题路径**: {crumb}")
        parent = ancestors[-1]
        lines.append(f"- **直接父题**: {parent.title} (`{parent.id}`)")
        lines.append(f"  - 父题问题：{parent.question}")
    else:
        lines.append("- **父题**: 无")

    lines.extend(["", "## 核心问题", "", quest.question, ""])

    if quest.refs:
        lines.append("## 参考资料")
        lines.append("")
        for ref in quest.refs:
            lines.append(f"- [{ref.title}]({ref.url})")
        lines.append("")

    if rework_cards:
        lines.append("## 需要回炉的卡片")
        lines.append("")
        for c in rework_cards:
            lines.append(f"- `{c.id}` 连续重来 {c.consecutive_again} 次：**问** {c.question}")
        lines.append("")

    if quest.conclusion:
        lines.extend(["## 结论与合并总结", "", quest.conclusion, ""])

    if children:
        lines.append("## 子题进度")
        lines.append("")
        for child in children:
            mark = "x" if child.is_done else " "
            zh = STATUS_ZH.get(child.status, child.status.value)
            tail = f" — 结论：{child.conclusion}" if child.conclusion else ""
            lines.append(f"- [{mark}] `{child.id}` **{child.title}** [{zh}]{tail}")
        lines.append("")

    if cards:
        lines.append("## 已提炼卡片")
        lines.append("")
        for c in cards:
            ctype = "思想卡" if c.card_type.value == "idea" else "结构卡"
            rework_flag = " [需回炉]" if c.consecutive_again >= 2 else ""
            lines.append(f"- `{c.id}` [{ctype}]{rework_flag} **问**：{c.question}")
            lines.append(f"  - **答**：{c.answer}")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def default_notes_md(quest: Quest) -> str:
    """Initial template for notes.md (created once, never overwritten)."""
    return (
        f"# {quest.title}\n\n"
        f"> 问题：{quest.question}\n\n"
        "## 1. 直觉与推导\n\n"
        "<!-- 用自己的话写下直觉、假设与推导；卡住的地方直接标出。 -->\n\n"
        "## 2. 讲回去草稿\n\n"
        "- 动机（为什么这样设计）：\n"
        "- 机制（具体怎么实现）：\n"
        "- 延伸追问（可选：假设 / 边界 / Follow-up）：\n\n"
        "## 3. 拆题与子题结论\n\n"
        "<!-- 卡住时记下拆法；子题通关后在此汇总并推出父结论。 -->\n\n"
        "## 4. 缺口与卡片草稿\n\n"
        "<!-- 优先从卡住或出错的地方提炼思想卡与结构卡。 -->\n"
    )


def ensure_quest_workspace(db: AugmentDB, quest_id: str) -> Path:
    """Ensure quests/<id>/{quest.md, notes.md, lab/} exists and quest.md is fresh."""
    quest = db.get_quest(quest_id)
    if quest is None:
        raise KeyError(f"课题不存在: {quest_id}")
    qdir = quest_dir(quest.id, db.home)
    lab_dir = qdir / "lab"
    qdir.mkdir(parents=True, exist_ok=True)
    lab_dir.mkdir(parents=True, exist_ok=True)

    (qdir / "quest.md").write_text(render_quest_md(db, quest), encoding="utf-8")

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
    """Load built-in quests from quests_seed/seed.json on an empty DB.

    Raises explicitly if seed loading fails instead of silently returning 0.
    """
    if db.count_quests() > 0:
        return 0

    raw_text = read_seed_json_text(seed_path)
    try:
        payload = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"种子课题 JSON 格式错误: {exc}") from exc

    items = payload.get("quests")
    if not isinstance(items, list) or not items:
        raise ValueError("种子课题文件缺少有效的 quests 列表。")

    created = 0
    for idx, item in enumerate(items):
        refs = [QuestRef(**r) for r in (item.get("refs") or [])]
        db.create_quest(
            quest_id=item["id"],
            parent_id=item.get("parent_id"),
            kind=QuestKind(item.get("kind", "quest")),
            title=item["title"],
            question=item.get("question") or item["title"],
            status=QuestStatus(item.get("status", "todo")),
            refs=refs,
            order_index=item.get("order_index", idx),
            sync_ui=False,
        )
        created += 1

    if db.get_quest("root") is not None:
        ensure_quest_workspace(db, "root")
    db.export_ui_state()
    return created

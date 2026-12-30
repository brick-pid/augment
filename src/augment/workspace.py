"""Quest workspace file management (notes.md, lab/) and strict seed loading."""

from __future__ import annotations

import json
from pathlib import Path

from augment.db import AugmentDB
from augment.models import Quest, QuestKind, QuestRef, QuestStatus
from augment.paths import quest_dir, read_seed_json_text

STATUS_ZH: dict[QuestStatus, str] = {
    QuestStatus.TODO: "未开始",
    QuestStatus.ACTIVE: "学习中",
    QuestStatus.SPLIT: "已拆题",
    QuestStatus.READY: "待合并",
    QuestStatus.DONE: "已通关",
}


def default_notes_md(quest: Quest) -> str:
    """Initial template for notes.md (created once, never overwritten)."""
    refs_block = ""
    if quest.refs:
        items = "\n".join(f"- [{ref.title}]({ref.url})" for ref in quest.refs)
        refs_block = f"## 0. 参考资料\n\n{items}\n\n"
    return (
        f"# {quest.title}\n\n"
        f"> 问题：{quest.question}\n\n"
        f"{refs_block}"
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
    """Ensure quests/<id>/{notes.md, lab/} exists (never overwrites existing notes.md)."""
    quest = db.get_quest(quest_id)
    if quest is None:
        raise KeyError(f"课题不存在: {quest_id}")
    qdir = quest_dir(quest.id, db.home)
    (qdir / "lab").mkdir(parents=True, exist_ok=True)
    notes_path = qdir / "notes.md"
    if not notes_path.exists():
        notes_path.write_text(default_notes_md(quest), encoding="utf-8")
    return qdir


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
    with db.unit_of_work() as uow:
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
            )
            created += 1
        uow.touch("root")
    return created

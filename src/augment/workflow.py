"""Core learning workflow operations separated from CLI presentation."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
import re
from typing import Iterable

from augment.coach import SUPPORTED_AGENTS, normalize_agent_name, sync_coach_instructions
from augment.db import AugmentDB
from augment.models import (
    Card,
    CardType,
    Quest,
    QuestKind,
    QuestRef,
    QuestStatus,
    ReviewLogRecord,
)
from augment.paths import quest_dir
from augment.workspace import ensure_quest_workspace, sync_quest_and_parent_files

MAX_CARD_ANSWER_CHARS = 120
_HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_EMPTY_BULLET_RE = re.compile(r"^[-*]\s*[^:：]{1,32}(?:（[^）]*）|\([^)]*\))?[:：]\s*$")


def validate_card_quality(question: str, answer: str) -> None:
    """Enforce atomic flashcard quality rules before writing to SQLite."""
    clean_q = question.strip()
    clean_a = answer.strip()
    if not clean_q:
        raise ValueError("卡片问题不能为空。")
    q_marks = clean_q.count("?") + clean_q.count("？")
    if q_marks != 1:
        raise ValueError(
            f"一张卡只问一件事：问题必须且只能包含 1 个问号（当前检测到 {q_marks} 个），请拆卡或改写。"
        )
    if not clean_a:
        raise ValueError("卡片答案不能为空。")
    if len(clean_a) > MAX_CARD_ANSWER_CHARS:
        raise ValueError(
            f"卡片答案不能超过 {MAX_CARD_ANSWER_CHARS} 字（当前 {len(clean_a)} 字），请提炼为简明结论。"
        )


def add_quest(
    db: AugmentDB,
    *,
    question: str,
    parent_ref: str | None = None,
    title: str | None = None,
    goal: bool = False,
    quest_id: str | None = None,
    refs: Iterable[QuestRef] | None = None,
) -> Quest:
    """Add a quest or top-level long-term goal and sync workspace files + ui_state.json."""
    clean_q = question.strip()
    if not clean_q:
        raise ValueError("课题问题不能为空。")

    parent_id: str | None = None
    if not goal:
        if parent_ref:
            parent_id = db.resolve_quest(parent_ref).id
        else:
            root = db.get_quest("root")
            if root is not None:
                parent_id = root.id

    clean_title = title.strip() if title and title.strip() else clean_q[:48]
    kind = QuestKind.GOAL if goal else QuestKind.QUEST
    quest = db.create_quest(
        title=clean_title,
        question=clean_q,
        parent_id=parent_id,
        kind=kind,
        quest_id=quest_id,
        refs=refs,
        sync_ui=False,
    )
    sync_quest_and_parent_files(db, quest.id)
    db.export_ui_state()
    return quest


def create_node(
    db: AugmentDB,
    *,
    title: str,
    question: str | None = None,
    kind: QuestKind = QuestKind.QUEST,
    parent_ref: str | None = None,
    quest_id: str | None = None,
    refs: Iterable[QuestRef] | None = None,
    order_index: int | None = None,
) -> Quest:
    """Atomic CREATE primitive: create any quest, domain, or goal node and sync UI."""
    clean_title = title.strip()
    clean_q = (question or clean_title).strip()
    if not clean_title and not clean_q:
        raise ValueError("节点标题或核心问题不能为空。")
    if not clean_title:
        clean_title = clean_q[:48]

    parent_id: str | None = None
    if kind != QuestKind.GOAL:
        if parent_ref is not None:
            if parent_ref.strip().lower() not in {"none", "null"}:
                parent_id = db.resolve_quest(parent_ref).id
        else:
            root = db.get_quest("root")
            if root is not None:
                parent_id = root.id

    node = db.create_quest(
        title=clean_title,
        question=clean_q,
        parent_id=parent_id,
        kind=kind,
        status=QuestStatus.TODO,
        quest_id=quest_id,
        refs=refs,
        order_index=order_index,
        sync_ui=False,
    )
    sync_quest_and_parent_files(db, node.id)
    db.export_ui_state()
    return node


def update_node(
    db: AugmentDB,
    quest_ref: str,
    *,
    title: str | None = None,
    question: str | None = None,
    parent_ref: str | None = None,
    kind: QuestKind | None = None,
    refs: Iterable[QuestRef] | None = None,
    replace_refs: bool = False,
    order_index: int | None = None,
) -> tuple[Quest, str | None]:
    """Atomic UPDATE primitive: edit metadata, kind, refs, order, and/or reparent in one call."""
    if all(v is None for v in (title, question, parent_ref, kind, refs, order_index)):
        raise ValueError("请至少提供一个需要更新的字段（--title / --question / --parent / --kind / --ref / --order）。")

    quest = db.resolve_quest(quest_ref)
    old_parent_id = quest.parent_id
    updated = quest

    if any(v is not None for v in (title, question, kind, refs)) or (order_index is not None and parent_ref is None):
        updated = db.update_quest_fields(
            quest.id,
            title=title,
            question=question,
            kind=kind,
            refs=refs,
            replace_refs=replace_refs,
            order_index=order_index if parent_ref is None else None,
            sync_ui=False,
        )

    if parent_ref is not None:
        new_parent_id = None if parent_ref.strip().lower() in {"none", "null"} else db.resolve_quest(parent_ref).id
        updated, old_parent_id = db.move_quest(
            quest.id,
            new_parent_id,
            order_index=order_index,
            sync_ui=False,
        )

    sync_quest_and_parent_files(db, updated.id)
    if old_parent_id and old_parent_id != updated.parent_id and db.get_quest(old_parent_id) is not None:
        ensure_quest_workspace(db, old_parent_id)
    if (quest_dir(updated.id, db.home) / "AGENTS.md").exists():
        sync_coach_instructions(db, updated)
    db.export_ui_state()
    return updated, old_parent_id


def delete_node(
    db: AugmentDB,
    quest_ref: str,
    *,
    recursive: bool = False,
) -> tuple[Quest, list[str]]:
    """Atomic DELETE primitive: remove a leaf or recursive subtree (preserving notes.md on disk)."""
    quest = db.resolve_quest(quest_ref)
    old_parent_id = quest.parent_id
    deleted, removed_ids = db.delete_quest(quest.id, recursive=recursive, sync_ui=False)
    if old_parent_id and db.get_quest(old_parent_id) is not None:
        ensure_quest_workspace(db, old_parent_id)
    db.export_ui_state()
    return deleted, removed_ids


def pick_default_quest(db: AugmentDB) -> Quest | None:
    """Pick the best quest to resume/start when `augment study` is called without an ID."""
    current_id = db.get_current_quest_id()
    if current_id:
        current = db.get_quest(current_id)
        if current is not None and current.status in {QuestStatus.READY, QuestStatus.ACTIVE}:
            return current
    rec_id = db.recommend_quest_id()
    return db.get_quest(rec_id) if rec_id else None


def prepare_study(
    db: AugmentDB,
    quest_ref: str | None = None,
    *,
    agent: str | None = None,
    now: datetime | None = None,
) -> Quest:
    """Select quest, validate/advance state, start study timer, and sync workspace + Coach instructions."""
    if agent:
        norm = normalize_agent_name(agent)
        if norm not in SUPPORTED_AGENTS:
            raise ValueError(f"不支持的 Coach Agent: {agent}（可选: {', '.join(SUPPORTED_AGENTS)}）")
        db.set_coach_agent(norm, sync_ui=False)

    if quest_ref:
        quest = db.resolve_quest(quest_ref)
    else:
        picked = pick_default_quest(db)
        if picked is None:
            raise ValueError("没有可学习的课题，请先运行 `augment add` 添加。")
        quest = picked

    if quest.kind in {QuestKind.GOAL, QuestKind.DOMAIN}:
        kind_zh = "长期目标" if quest.kind == QuestKind.GOAL else "能力域"
        children = db.get_children(quest.id)
        if children:
            choices = "\n".join(f"  - {c.id}  {c.title}" for c in children[:8])
            raise ValueError(
                f"「{quest.title}」({quest.id}) 是{kind_zh}分组节点，不能直接启动 Coach。"
                f"请从中选择一个具体课题：\n{choices}"
            )
        raise ValueError(
            f"「{quest.title}」({quest.id}) 是{kind_zh}分组节点，请先运行 `augment add --parent {quest.id}` 添加具体课题。"
        )

    # Advance TODO/PARKED into appropriate working state; keep READY/SPLIT/DONE intact unless rework needed.
    rework = bool(db.list_rework_cards(quest_id=quest.id))
    if quest.status == QuestStatus.TODO:
        quest = db.transition_status(quest.id, QuestStatus.ACTIVE, now=now, sync_ui=False)
    elif quest.status == QuestStatus.PARKED:
        quest = resume_quest(db, quest.id, now=now, sync_ui=False)
    elif quest.status == QuestStatus.DONE and rework:
        quest = db.transition_status(quest.id, QuestStatus.ACTIVE, now=now, sync_ui=False)

    quest = db.start_study_timer(quest.id, now=now)
    ensure_quest_workspace(db, quest.id)
    sync_coach_instructions(db, quest, agent=agent, sync_workspace_root=True)
    db.set_current_quest_id(quest.id, sync_ui=True)
    return quest


def split_quest(
    db: AugmentDB,
    quest_ref: str,
    subquests: Iterable[tuple[str, str | None]],
    *,
    now: datetime | None = None,
) -> tuple[Quest, list[Quest]]:
    """Decompose a quest into 2–4 subquests and transition parent to `split`."""
    parent = db.resolve_quest(quest_ref)
    items = [(t.strip(), (q or t).strip()) for t, q in subquests if (t or q or "").strip()]
    if not (2 <= len(items) <= 4):
        raise ValueError(f"拆题需要 2 到 4 个子题（当前 {len(items)} 个），确保每个子题可在 30 分钟内想通。")

    updated_parent = db.transition_status(
        parent.id,
        QuestStatus.SPLIT,
        flush_timer=True,
        now=now,
        sync_ui=False,
    )

    child_kind = QuestKind.DOMAIN if parent.kind == QuestKind.GOAL else QuestKind.QUEST
    created: list[Quest] = []
    for title, question in items:
        child = db.create_quest(
            title=title,
            question=question,
            parent_id=parent.id,
            kind=child_kind,
            status=QuestStatus.TODO,
            sync_ui=False,
        )
        ensure_quest_workspace(db, child.id)
        sync_coach_instructions(db, child)
        created.append(child)

    sync_quest_and_parent_files(db, updated_parent.id)
    sync_coach_instructions(db, updated_parent)
    db.export_ui_state(now=now)
    refreshed_parent = db.get_quest(updated_parent.id) or updated_parent
    return refreshed_parent, created


def format_teachback_conclusion(
    *,
    conclusion: str = "",
    mechanism: str = "",
    motivation: str = "",
    assumptions: str = "",
    boundaries: str = "",
) -> str:
    """Format teach-back summary (core motivation + mechanism, optional assumptions + boundaries)."""
    dims = [
        ("动机", motivation.strip()),
        ("机制", mechanism.strip()),
        ("假设", assumptions.strip()),
        ("边界", boundaries.strip()),
    ]
    present = [(label, val) for label, val in dims if val]
    if present:
        dim_text = "\n".join(f"- **{label}**：{val}" for label, val in present)
        if conclusion.strip():
            return f"{conclusion.strip()}\n\n{dim_text}"
        return dim_text
    return conclusion.strip()


def pass_quest(
    db: AugmentDB,
    quest_ref: str,
    *,
    conclusion: str = "",
    mechanism: str = "",
    motivation: str = "",
    assumptions: str = "",
    boundaries: str = "",
    now: datetime | None = None,
) -> tuple[Quest, Quest | None]:
    """Pass a leaf quest after teach-back. Strictly rejects quests that have children."""
    quest = db.resolve_quest(quest_ref)
    children = db.get_children(quest.id)
    if children:
        raise ValueError("该课题已拆出子题，禁止直接 pass；请等全部子题通关后使用 merge 合并。")

    final_conclusion = format_teachback_conclusion(
        conclusion=conclusion,
        mechanism=mechanism,
        motivation=motivation,
        assumptions=assumptions,
        boundaries=boundaries,
    )
    if not final_conclusion:
        raise ValueError("pass 通关需要提供结论（--conclusion 或 --motivation / --mechanism 摘要）。")

    updated = db.transition_status(
        quest.id,
        QuestStatus.DONE,
        conclusion=final_conclusion,
        flush_timer=True,
        now=now,
        sync_ui=False,
    )
    sync_quest_and_parent_files(db, updated.id)
    sync_coach_instructions(db, updated)
    parent = db.get_quest(updated.parent_id) if updated.parent_id else None
    if parent is not None:
        sync_coach_instructions(db, parent)
    db.export_ui_state(now=now)
    return updated, parent


def merge_quest(
    db: AugmentDB,
    quest_ref: str,
    *,
    synthesis: str,
    now: datetime | None = None,
) -> tuple[Quest, Quest | None]:
    """Merge completed child conclusions back into a `ready` parent quest."""
    quest = db.resolve_quest(quest_ref)
    clean_synthesis = synthesis.strip()
    if not clean_synthesis:
        raise ValueError("合并回父题必须提供非空的 --synthesis 推导结论。")

    children = db.get_children(quest.id)
    if not children:
        raise ValueError(f"课题 {quest.id} 没有子题，请使用 pass 通关。")

    incomplete = [c for c in children if not c.is_done]
    if incomplete:
        names = ", ".join(f"{c.id}({c.status.value})" for c in incomplete)
        raise ValueError(f"仍有子题未通关，不能合并: {names}")

    if quest.status != QuestStatus.READY:
        raise ValueError(f"课题当前状态为 {quest.status.value}，仅 ready 状态可以合并。")

    updated = db.transition_status(
        quest.id,
        QuestStatus.DONE,
        conclusion=clean_synthesis,
        flush_timer=True,
        now=now,
        sync_ui=False,
    )
    sync_quest_and_parent_files(db, updated.id)
    sync_coach_instructions(db, updated)
    parent = db.get_quest(updated.parent_id) if updated.parent_id else None
    if parent is not None:
        sync_coach_instructions(db, parent)
    db.export_ui_state(now=now)
    return updated, parent


def extract_conclusion_from_notes(notes_path: Path, *, max_chars: int = 800) -> str:
    """Extract a concise non-empty conclusion from notes.md, ignoring blank template stubs."""
    if not notes_path.is_file():
        return "已完成学习与对话复盘（可在 notes.md 中补充总结）。"

    raw = _HTML_COMMENT_RE.sub("", notes_path.read_text(encoding="utf-8"))
    meaningful: list[str] = []
    pending_heading: str | None = None

    for raw_line in raw.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("# "):
            continue
        if line.startswith("> 问题：") or line.startswith("> 问题:"):
            continue
        if line.startswith("##"):
            pending_heading = line
            continue
        if _EMPTY_BULLET_RE.match(line):
            continue
        if pending_heading is not None:
            meaningful.append(pending_heading)
            pending_heading = None
        meaningful.append(line)

    if not meaningful:
        return "已完成学习与对话复盘（可在 notes.md 中补充总结）。"

    text = "\n".join(meaningful).strip()
    if len(text) > max_chars:
        text = text[: max_chars - 1].rstrip() + "…"
    return text


def complete_quest_from_notes(
    db: AugmentDB,
    quest_ref: str,
    *,
    now: datetime | None = None,
) -> tuple[Quest, Quest | None, str | None]:
    """Complete a leaf quest directly from notes.md (one-click '完成本节' flow)."""
    quest = db.resolve_quest(quest_ref)
    if quest.kind in {QuestKind.GOAL, QuestKind.DOMAIN}:
        raise ValueError(f"「{quest.title}」是分组节点，不能直接标记完成。")
    if db.get_children(quest.id):
        raise ValueError("该课题已拆出子题，请等子题全部完成后使用 merge 合并。")

    notes_path = quest_dir(quest.id, db.home) / "notes.md"
    conclusion = extract_conclusion_from_notes(notes_path)

    if quest.status == QuestStatus.TODO:
        quest = db.transition_status(quest.id, QuestStatus.ACTIVE, now=now, sync_ui=False)
    elif quest.status == QuestStatus.PARKED:
        quest = resume_quest(db, quest.id, now=now, sync_ui=False)

    if quest.status == QuestStatus.DONE:
        updated = db.transition_status(
            quest.id,
            QuestStatus.DONE,
            conclusion=conclusion,
            flush_timer=True,
            now=now,
            sync_ui=False,
        )
        sync_quest_and_parent_files(db, updated.id)
        sync_coach_instructions(db, updated)
        parent = db.get_quest(updated.parent_id) if updated.parent_id else None
        db.export_ui_state(now=now)
        return updated, parent, db.recommend_quest_id()

    updated, parent = pass_quest(db, quest.id, conclusion=conclusion, now=now)
    return updated, parent, db.recommend_quest_id()


_AUTO_SUMMARY_START = "<!-- augment:summary:start -->"
_AUTO_SUMMARY_END = "<!-- augment:summary:end -->"


def upsert_notes_summary(notes_path: Path, summary_markdown: str) -> bool:
    """Safely insert or replace the marked summary block in notes.md without wiping handwritten notes."""
    clean = summary_markdown.strip()
    if not clean:
        return False

    block = f"{_AUTO_SUMMARY_START}\n## 提炼总结\n\n{clean}\n{_AUTO_SUMMARY_END}\n"
    notes_path.parent.mkdir(parents=True, exist_ok=True)
    if not notes_path.exists():
        notes_path.write_text(block, encoding="utf-8")
        return True

    existing = notes_path.read_text(encoding="utf-8")
    if _AUTO_SUMMARY_START in existing and _AUTO_SUMMARY_END in existing:
        pattern = re.compile(
            re.escape(_AUTO_SUMMARY_START) + r".*?" + re.escape(_AUTO_SUMMARY_END) + r"\n?",
            re.DOTALL,
        )
        updated = pattern.sub(block, existing, count=1)
    else:
        sep = "\n\n" if existing.strip() else ""
        updated = existing.rstrip() + sep + block
    notes_path.write_text(updated, encoding="utf-8")
    return True


def render_heptabase_card_markdown(
    quest: Quest,
    *,
    motivation: str = "",
    mechanism: str = "",
    assumptions: str = "",
    boundaries: str = "",
    notes_summary: str = "",
    cards: Iterable[Card] = (),
) -> str:
    """Render ready-to-save Hepta Markdown for a single evergreen concept card."""
    lines: list[str] = [
        f"# {quest.title}",
        "",
        f"> 来源：Augment 课题 `{quest.id}`",
        f"> 核心问题：{quest.question}",
        "",
    ]
    if motivation.strip():
        lines.extend(["## 动机（Motivation）", "", motivation.strip(), ""])
    if mechanism.strip():
        lines.extend(["## 实现机制（Mechanism / Implementation）", "", mechanism.strip(), ""])
    if notes_summary.strip() and not (motivation.strip() and mechanism.strip()):
        lines.extend(["## 核心总结", "", notes_summary.strip(), ""])
    elif notes_summary.strip():
        lines.extend(["## 补充笔记", "", notes_summary.strip(), ""])

    optional_bits: list[str] = []
    if assumptions.strip():
        optional_bits.append(f"- **前提假设**：{assumptions.strip()}")
    if boundaries.strip():
        optional_bits.append(f"- **失效边界**：{boundaries.strip()}")
    if optional_bits:
        lines.extend(["## 延伸（假设与边界）", "", *optional_bits, ""])

    card_list = list(cards)
    if card_list:
        lines.extend(["## 核心复习问答", ""])
        for c in card_list:
            lines.append(f"- **Q**：{c.question}")
            lines.append(f"  - **A**：{c.answer}")
        lines.append("")

    if quest.refs:
        lines.extend(["## 参考资料", ""])
        for ref in quest.refs:
            lines.append(f"- [{ref.title}]({ref.url})")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def finish_quest(
    db: AugmentDB,
    quest_ref: str,
    *,
    motivation: str = "",
    mechanism: str = "",
    assumptions: str = "",
    boundaries: str = "",
    conclusion: str = "",
    notes_summary: str = "",
    cards: Iterable[tuple[CardType, str, str]] = (),
    heptabase_card_id: str | None = None,
    heptabase_whiteboard_id: str | None = None,
    now: datetime | None = None,
) -> dict[str, object]:
    """Atomic one-shot Agent wrap-up: upsert notes.md summary + validate/create cards + pass quest + prepare Heptabase payload."""
    quest = db.resolve_quest(quest_ref)
    if quest.kind in {QuestKind.GOAL, QuestKind.DOMAIN}:
        raise ValueError(f"「{quest.title}」是分组节点，不能直接收尾通关。")
    if db.get_children(quest.id):
        raise ValueError("该课题已拆出子题，请等子题全部完成后使用 merge 合并。")

    card_specs = list(cards)
    # Validate ALL cards upfront so partial writes never happen on a bad card.
    for _ctype, q_text, a_text in card_specs:
        validate_card_quality(q_text, a_text)

    final_conclusion = format_teachback_conclusion(
        conclusion=conclusion,
        mechanism=mechanism,
        motivation=motivation,
        assumptions=assumptions,
        boundaries=boundaries,
    )
    if not final_conclusion and notes_summary.strip():
        final_conclusion = notes_summary.strip()[:800]
    if not final_conclusion:
        raise ValueError("finish 收尾需要提供 --motivation / --mechanism、--conclusion 或 --notes-summary。")

    qdir = ensure_quest_workspace(db, quest.id)
    summary_body = notes_summary.strip() or final_conclusion
    notes_updated = upsert_notes_summary(qdir / "notes.md", summary_body)

    created_cards: list[Card] = []
    for ctype, q_text, a_text in card_specs:
        created_cards.append(
            db.create_card(
                quest_id=quest.id,
                card_type=ctype,
                question=q_text,
                answer=a_text,
                sync_ui=False,
            )
        )

    if quest.status == QuestStatus.TODO:
        quest = db.transition_status(quest.id, QuestStatus.ACTIVE, now=now, sync_ui=False)
    elif quest.status == QuestStatus.PARKED:
        quest = resume_quest(db, quest.id, now=now, sync_ui=False)

    updated = db.transition_status(
        quest.id,
        QuestStatus.DONE,
        conclusion=final_conclusion,
        flush_timer=True,
        now=now,
        sync_ui=False,
    )
    if heptabase_card_id:
        updated = db.set_quest_heptabase(
            updated.id,
            heptabase_card_id,
            whiteboard_id=heptabase_whiteboard_id,
            sync_ui=False,
        )

    sync_quest_and_parent_files(db, updated.id)
    sync_coach_instructions(db, updated)
    parent = db.get_quest(updated.parent_id) if updated.parent_id else None
    if parent is not None:
        sync_coach_instructions(db, parent)
    db.export_ui_state(now=now)

    all_cards = db.list_cards(quest_id=updated.id)
    hb_markdown = render_heptabase_card_markdown(
        updated,
        motivation=motivation,
        mechanism=mechanism,
        assumptions=assumptions,
        boundaries=boundaries,
        notes_summary=notes_summary,
        cards=all_cards,
    )
    next_id = db.recommend_quest_id()
    next_q = db.get_quest(next_id) if next_id else None
    return {
        "ok": True,
        "quest": updated.model_dump(),
        "parent": parent.model_dump() if parent else None,
        "notes_path": str(qdir / "notes.md"),
        "notes_updated": notes_updated,
        "cards_created": [c.model_dump() for c in created_cards],
        "next_quest_id": next_id,
        "next_quest_title": next_q.title if next_q else None,
        "heptabase_sync": {
            "action": "update_in_place" if updated.heptabase_card_id else "create_and_place",
            "card_id": updated.heptabase_card_id,
            "whiteboard_id": updated.heptabase_whiteboard_id,
            "suggested_markdown": hb_markdown,
        },
    }


def park_quest(db: AugmentDB, quest_ref: str, *, now: datetime | None = None) -> Quest:
    """Park a non-done quest."""
    quest = db.resolve_quest(quest_ref)
    updated = db.transition_status(
        quest.id,
        QuestStatus.PARKED,
        flush_timer=True,
        now=now,
        sync_ui=False,
    )
    sync_quest_and_parent_files(db, updated.id)
    sync_coach_instructions(db, updated)
    db.export_ui_state(now=now)
    return updated


def resume_quest(
    db: AugmentDB,
    quest_ref: str,
    *,
    now: datetime | None = None,
    sync_ui: bool = True,
) -> Quest:
    """Resume a parked (or done-for-rework) quest into its appropriate state."""
    quest = db.resolve_quest(quest_ref)
    if quest.status not in {QuestStatus.PARKED, QuestStatus.DONE}:
        raise ValueError(f"课题 {quest.id} 当前状态为 {quest.status.value}，仅 parked 或 done 可 resume。")

    children = db.get_children(quest.id)
    if children and all(c.is_done for c in children) and quest.status == QuestStatus.PARKED:
        target = QuestStatus.READY
        allow_ready = True
    elif children and not all(c.is_done for c in children):
        target = QuestStatus.SPLIT
        allow_ready = False
    else:
        target = QuestStatus.ACTIVE
        allow_ready = False

    updated = db.transition_status(
        quest.id,
        target,
        allow_system_ready=allow_ready,
        now=now,
        sync_ui=False,
    )
    sync_quest_and_parent_files(db, updated.id)
    sync_coach_instructions(db, updated)
    if sync_ui:
        db.export_ui_state(now=now)
    return updated


def add_card(
    db: AugmentDB,
    quest_ref: str,
    *,
    card_type: CardType,
    question: str,
    answer: str,
) -> tuple[Card, Quest]:
    """Validate card quality and add an idea or structure flashcard."""
    validate_card_quality(question, answer)
    quest = db.resolve_quest(quest_ref)
    card = db.create_card(
        quest_id=quest.id,
        card_type=card_type,
        question=question,
        answer=answer,
        sync_ui=False,
    )
    refreshed = db.get_quest(quest.id)
    assert refreshed is not None
    sync_quest_and_parent_files(db, refreshed.id)
    sync_coach_instructions(db, refreshed)
    db.export_ui_state()
    return card, refreshed


def review_card(
    db: AugmentDB,
    card_id: str,
    rating: int,
    *,
    now: datetime | None = None,
    duration_ms: int | None = None,
) -> tuple[Card, ReviewLogRecord]:
    """Record a card review and sync quest files if rework flag changes."""
    updated, log = db.review_card(
        card_id,
        rating,
        now=now,
        duration_ms=duration_ms,
        sync_ui=False,
    )
    quest = db.get_quest(updated.quest_id)
    if quest is not None:
        sync_quest_and_parent_files(db, quest.id)
        sync_coach_instructions(db, quest)
    db.export_ui_state(now=now)
    return updated, log

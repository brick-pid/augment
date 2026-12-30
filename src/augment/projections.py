"""Unified read-model & file projection pipeline triggered once after each UnitOfWork commit."""

from __future__ import annotations

import os
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from augment.db import AugmentDB, _live_study_seconds
from augment.models import Card, Quest, QuestStatus, UiQuestNode, UiState, UiStats, iso_utc, parse_iso_utc, utc_now
from augment.paths import quest_dir, ui_state_path
from augment.profile import write_learning_profile


def build_ui_state(db: AugmentDB, *, now: datetime | None = None) -> UiState:
    """Build the immutable UiState read model from current SQLite storage."""
    ts = now or utc_now()
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    tree = db.list_tree_ordered()
    all_cards = db.list_cards()
    children_map: dict[str, list[Quest]] = defaultdict(list)
    for q, _ in tree:
        if q.parent_id:
            children_map[q.parent_id].append(q)

    cards_by_quest: dict[str, list[Card]] = defaultdict(list)
    due_by_quest: dict[str, int] = defaultdict(int)
    rework_quest_ids: set[str] = set()
    due_count = 0
    for card in all_cards:
        cards_by_quest[card.quest_id].append(card)
        if card.consecutive_again >= 2:
            rework_quest_ids.add(card.quest_id)
        if parse_iso_utc(card.due_at) <= ts:
            due_by_quest[card.quest_id] += 1
            due_count += 1

    coach_agent = db.get_coach_agent()
    sessions_by_quest = db.list_quest_sessions(agent=coach_agent)

    nodes: list[UiQuestNode] = []
    status_counts: dict[QuestStatus, int] = defaultdict(int)
    rework_quests = 0
    for q, depth in tree:
        status_counts[q.status] += 1
        kids = children_map.get(q.id, [])
        needs_rework = q.id in rework_quest_ids
        if needs_rework:
            rework_quests += 1
        qdir = quest_dir(q.id, db.home)
        nodes.append(
            UiQuestNode(
                id=q.id,
                parent_id=q.parent_id,
                kind=q.kind.value,
                title=q.title,
                question=q.question,
                status=q.status.value,
                conclusion=q.conclusion,
                refs=q.refs,
                depth=depth,
                order_index=q.order_index,
                children_total=len(kids),
                children_done=sum(1 for c in kids if c.is_done),
                cards_count=len(cards_by_quest.get(q.id, [])),
                due_cards_count=due_by_quest.get(q.id, 0),
                needs_rework=needs_rework,
                study_minutes=_live_study_seconds(q, ts) // 60,
                has_coach_session=bool(sessions_by_quest.get(q.id)),
                heptabase_card_id=q.heptabase_card_id,
                heptabase_whiteboard_id=q.heptabase_whiteboard_id,
                quest_dir=str(qdir),
                notes_path=str(qdir / "notes.md"),
                lab_dir=str(qdir / "lab"),
                updated_at=q.updated_at,
            )
        )

    stats = UiStats(
        due_cards=due_count,
        total_cards=len(all_cards),
        total_quests=len(tree),
        todo_quests=status_counts[QuestStatus.TODO],
        active_quests=status_counts[QuestStatus.ACTIVE],
        ready_quests=status_counts[QuestStatus.READY],
        done_quests=status_counts[QuestStatus.DONE],
        rework_quests=rework_quests,
        reviews_today=db.count_reviews_today(now=ts),
    )

    return UiState(
        updated_at=iso_utc(ts),
        augment_home=str(db.home),
        current_quest_id=db.get_current_quest_id(),
        today_recommended_quest_id=db.recommend_quest_id(tree),
        coach_agent=coach_agent,
        stats=stats,
        quests=nodes,
    )


def export_ui_state(db: AugmentDB, *, now: datetime | None = None) -> UiState:
    """Atomically write ui_state.json, learning_profile.md, and SKILL.md."""
    state = build_ui_state(db, now=now)
    target = ui_state_path(db.home)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.parent / f".{target.name}.{os.getpid()}.tmp"
    tmp.write_text(state.model_dump_json(indent=2), encoding="utf-8")
    os.replace(tmp, target)
    write_learning_profile(db.home, state, rework_cards=db.list_rework_cards())
    return state


def sync_after_commit(
    db: AugmentDB,
    touched_quest_ids: Iterable[str] = (),
    now: datetime | None = None,
) -> UiState:
    """Materialize derived snapshots (ui_state.json + learning_profile.md) once per UnitOfWork commit."""
    _ = touched_quest_ids  # Quest notes.md/lab/ are created lazily on add/study/split/finish.
    return export_ui_state(db, now=now)


def open_db(home: Path | None = None) -> AugmentDB:
    """Open AugmentDB with the projection commit hook explicitly registered."""
    return AugmentDB(home=home, on_commit=sync_after_commit)

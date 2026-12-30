"""Pydantic domain models and centralized Quest state machine.

Only three statuses are persisted in SQLite (`todo`, `active`, `done`).
`split` (has children, not all done) and `ready` (all children done, parent not yet merged)
are derived on read via `compute_effective_status`.
"""

from __future__ import annotations

from datetime import datetime, timezone
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso_utc(dt: datetime | None = None) -> str:
    value = dt or utc_now()
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def parse_iso_utc(raw: str) -> datetime:
    dt = datetime.fromisoformat(raw)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class QuestKind(StrEnum):
    GOAL = "goal"
    DOMAIN = "domain"
    QUEST = "quest"


class QuestStatus(StrEnum):
    TODO = "todo"
    ACTIVE = "active"
    SPLIT = "split"  # Derived: stored != done and has incomplete children
    READY = "ready"  # Derived: stored != done and all children are done
    DONE = "done"


STORED_STATUSES: frozenset[QuestStatus] = frozenset(
    {QuestStatus.TODO, QuestStatus.ACTIVE, QuestStatus.DONE}
)

# Legal transitions between persisted statuses (`todo`, `active`, `done`).
ALLOWED_TRANSITIONS: dict[QuestStatus, frozenset[QuestStatus]] = {
    QuestStatus.TODO: frozenset({QuestStatus.ACTIVE}),
    QuestStatus.ACTIVE: frozenset({QuestStatus.DONE}),
    QuestStatus.DONE: frozenset({QuestStatus.ACTIVE}),
}


def compute_effective_status(
    stored: QuestStatus,
    *,
    children_total: int = 0,
    children_done: int = 0,
) -> QuestStatus:
    """Compute effective QuestStatus from persisted status (`todo`/`active`/`done`) and child counts."""
    if stored == QuestStatus.DONE:
        return QuestStatus.DONE
    if children_total > 0:
        return QuestStatus.READY if children_done == children_total else QuestStatus.SPLIT
    return stored


def validate_transition(
    current: QuestStatus,
    target: QuestStatus,
    *,
    is_ready_parent: bool = False,
) -> QuestStatus:
    """Validate a persisted quest status transition against the central transition table."""
    if target not in STORED_STATUSES:
        raise ValueError(f"状态 {target.value} 由子节点实时派生，不能直接写入存储层。")
    if current == target:
        return target
    if is_ready_parent and target == QuestStatus.DONE:
        return target
    allowed = ALLOWED_TRANSITIONS.get(current, frozenset())
    if target not in allowed:
        raise ValueError(f"不允许从状态 {current.value} 转换到 {target.value}。")
    return target


class CardType(StrEnum):
    IDEA = "idea"  # 思想卡
    STRUCTURE = "structure"  # 结构卡


class QuestRef(BaseModel):
    title: str
    url: str


class Quest(BaseModel):
    id: str
    parent_id: str | None = None
    kind: QuestKind = QuestKind.QUEST
    title: str
    question: str
    status: QuestStatus = QuestStatus.TODO
    conclusion: str = ""
    refs: list[QuestRef] = Field(default_factory=list)
    order_index: int = 0
    study_seconds: int = 0
    active_session_started_at: str | None = None
    heptabase_card_id: str | None = None
    heptabase_whiteboard_id: str | None = None
    created_at: str = Field(default_factory=iso_utc)
    updated_at: str = Field(default_factory=iso_utc)

    @property
    def is_done(self) -> bool:
        return self.status == QuestStatus.DONE


class Card(BaseModel):
    id: str
    quest_id: str
    card_type: CardType
    question: str
    answer: str
    fsrs_card_json: str
    state: int = 1
    due_at: str = Field(default_factory=iso_utc)
    stability: float | None = None
    difficulty: float | None = None
    reps: int = 0
    lapses: int = 0
    consecutive_again: int = 0
    last_review_at: str | None = None
    created_at: str = Field(default_factory=iso_utc)
    updated_at: str = Field(default_factory=iso_utc)


class ReviewLogRecord(BaseModel):
    id: int | None = None
    card_id: str
    rating: int  # 1=Again, 2=Hard, 3=Good, 4=Easy
    reviewed_at: str = Field(default_factory=iso_utc)
    duration_ms: int | None = None
    previous_due: str | None = None
    new_due: str
    fsrs_log_json: str


class UiQuestNode(BaseModel):
    id: str
    parent_id: str | None
    kind: str
    title: str
    question: str
    status: str
    conclusion: str
    refs: list[QuestRef] = Field(default_factory=list)
    depth: int
    order_index: int
    children_total: int
    children_done: int
    cards_count: int
    due_cards_count: int
    needs_rework: bool = False
    study_minutes: int = 0
    has_coach_session: bool = False
    heptabase_card_id: str | None = None
    heptabase_whiteboard_id: str | None = None
    quest_dir: str
    notes_path: str
    lab_dir: str
    updated_at: str


class UiStats(BaseModel):
    due_cards: int
    total_cards: int
    total_quests: int
    todo_quests: int
    active_quests: int
    ready_quests: int
    done_quests: int
    rework_quests: int
    reviews_today: int


class UiState(BaseModel):
    updated_at: str = Field(default_factory=iso_utc)
    augment_home: str
    current_quest_id: str | None = None
    today_recommended_quest_id: str | None = None
    coach_agent: str = "agy"
    stats: UiStats
    quests: list[UiQuestNode] = Field(default_factory=list)
    meta: dict[str, Any] = Field(default_factory=dict)

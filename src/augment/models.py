"""Pydantic domain models for Augment."""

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
    IN_PROGRESS = "in_progress"
    DECOMPOSED = "decomposed"
    READY_TO_MERGE = "ready_to_merge"
    PASSED = "passed"
    MASTERED = "mastered"


COMPLETED_STATUSES = frozenset({QuestStatus.PASSED, QuestStatus.MASTERED})


class CardType(StrEnum):
    IDEA = "idea"  # 思想卡：记结论与直觉
    STRUCTURE = "structure"  # 结构卡：记拆法与合法


class Quest(BaseModel):
    id: str
    parent_id: str | None = None
    kind: QuestKind = QuestKind.QUEST
    title: str
    question: str
    status: QuestStatus = QuestStatus.TODO
    conclusion: str = ""
    merge_notes: str = ""
    order_index: int = 0
    herdr_tab_id: str | None = None
    coach_terminal: str | None = None
    created_at: str = Field(default_factory=iso_utc)
    updated_at: str = Field(default_factory=iso_utc)

    @property
    def is_completed(self) -> bool:
        return self.status in COMPLETED_STATUSES


class Card(BaseModel):
    id: str
    quest_id: str
    card_type: CardType
    question: str
    answer: str
    fsrs_card_json: str
    state: int = 1  # fsrs.State.Learning
    due_at: str = Field(default_factory=iso_utc)
    stability: float | None = None
    difficulty: float | None = None
    reps: int = 0
    lapses: int = 0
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
    depth: int
    order_index: int
    children_total: int
    children_passed: int
    cards_count: int
    due_cards_count: int
    quest_dir: str
    quest_path: str
    notes_path: str
    lab_dir: str
    herdr_tab_id: str | None
    coach_terminal: str | None
    updated_at: str


class UiStats(BaseModel):
    due_cards: int
    total_cards: int
    total_quests: int
    in_progress_quests: int
    decomposed_quests: int
    ready_to_merge_quests: int
    passed_quests: int
    mastered_quests: int
    reviews_today: int


class UiDueCardPreview(BaseModel):
    id: str
    quest_id: str
    quest_title: str
    card_type: str
    question: str
    due_at: str


class UiState(BaseModel):
    version: int = 1
    updated_at: str = Field(default_factory=iso_utc)
    augment_home: str
    current_quest_id: str | None = None
    coach_agent: str = "agy"
    stats: UiStats
    quests: list[UiQuestNode] = Field(default_factory=list)
    due_preview: list[UiDueCardPreview] = Field(default_factory=list)
    meta: dict[str, Any] = Field(default_factory=dict)

"""FSRS spaced-repetition scheduler wrapper using the `fsrs` library."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone

import fsrs as fsrs_lib

from augment.models import Card, ReviewLogRecord, iso_utc, parse_iso_utc, utc_now

RATING_MAP: dict[int, fsrs_lib.Rating] = {
    1: fsrs_lib.Rating.Again,
    2: fsrs_lib.Rating.Hard,
    3: fsrs_lib.Rating.Good,
    4: fsrs_lib.Rating.Easy,
}

RATING_LABELS: dict[int, str] = {
    1: "Again (重来)",
    2: "Hard (困难)",
    3: "Good (良好)",
    4: "Easy (简单)",
}

STATE_LABELS: dict[int, str] = {
    1: "Learning",
    2: "Review",
    3: "Relearning",
}


def make_scheduler(enable_fuzzing: bool = False) -> fsrs_lib.Scheduler:
    """Create the default FSRS scheduler."""
    return fsrs_lib.Scheduler(enable_fuzzing=enable_fuzzing)


def new_fsrs_card_dict(now: datetime | None = None) -> dict:
    """Create an initial serialized FSRS card dictionary due immediately."""
    ts = now or utc_now()
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    card = fsrs_lib.Card(due=ts)
    return card.to_dict()


def deserialize_fsrs_card(card: Card) -> fsrs_lib.Card:
    data = json.loads(card.fsrs_card_json)
    return fsrs_lib.Card.from_dict(data)


def format_interval(delta_seconds: float) -> str:
    """Format a review interval into concise Chinese/human text."""
    seconds = max(0, int(round(delta_seconds)))
    if seconds < 60:
        return f"{seconds}秒"
    minutes = seconds / 60
    if minutes < 60:
        return f"{int(round(minutes))}分钟"
    hours = minutes / 60
    if hours < 24:
        return f"{hours:.1f}小时" if hours < 10 else f"{int(round(hours))}小时"
    days = hours / 24
    if days < 30:
        return f"{days:.1f}天" if days < 10 else f"{int(round(days))}天"
    months = days / 30
    if months < 12:
        return f"{months:.1f}月"
    years = days / 365
    return f"{years:.1f}年"


@dataclass(frozen=True)
class RatingPreview:
    rating: int
    label: str
    interval_text: str
    next_due: str


def preview_ratings(card: Card, now: datetime | None = None) -> list[RatingPreview]:
    """Compute next due intervals for all four ratings without mutating the card."""
    ts = now or utc_now()
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    scheduler = make_scheduler(enable_fuzzing=False)
    previews: list[RatingPreview] = []
    for rating_int, rating_enum in RATING_MAP.items():
        fsrs_card = deserialize_fsrs_card(card)
        next_card, _ = scheduler.review_card(fsrs_card, rating_enum, review_datetime=ts)
        delta = (next_card.due - ts).total_seconds()
        previews.append(
            RatingPreview(
                rating=rating_int,
                label=RATING_LABELS[rating_int],
                interval_text=format_interval(delta),
                next_due=iso_utc(next_card.due),
            )
        )
    return previews


def apply_review(
    card: Card,
    rating: int,
    *,
    now: datetime | None = None,
    duration_ms: int | None = None,
    enable_fuzzing: bool = False,
) -> tuple[Card, ReviewLogRecord]:
    """Apply an FSRS rating (1..4) to a Card and return (updated_card, review_log)."""
    if rating not in RATING_MAP:
        raise ValueError(f"Invalid rating {rating!r}; expected 1 (Again), 2 (Hard), 3 (Good), or 4 (Easy).")
    ts = now or utc_now()
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)

    scheduler = make_scheduler(enable_fuzzing=enable_fuzzing)
    fsrs_card = deserialize_fsrs_card(card)
    previous_due = card.due_at
    next_card, fsrs_log = scheduler.review_card(
        fsrs_card,
        RATING_MAP[rating],
        review_datetime=ts,
        review_duration=duration_ms,
    )
    next_dict = next_card.to_dict()
    next_due_iso = iso_utc(next_card.due)
    reviewed_iso = iso_utc(ts)

    lapses = card.lapses + (1 if rating == 1 and card.reps > 0 else 0)
    updated = card.model_copy(
        update={
            "fsrs_card_json": json.dumps(next_dict, ensure_ascii=False),
            "state": int(next_card.state.value),
            "due_at": next_due_iso,
            "stability": next_card.stability,
            "difficulty": next_card.difficulty,
            "reps": card.reps + 1,
            "lapses": lapses,
            "last_review_at": reviewed_iso,
            "updated_at": reviewed_iso,
        }
    )
    log_record = ReviewLogRecord(
        card_id=card.id,
        rating=rating,
        reviewed_at=reviewed_iso,
        duration_ms=duration_ms,
        previous_due=previous_due,
        new_due=next_due_iso,
        fsrs_log_json=json.dumps(fsrs_log.to_dict(), ensure_ascii=False),
    )
    return updated, log_record


def is_due(card: Card, now: datetime | None = None) -> bool:
    ts = now or utc_now()
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return parse_iso_utc(card.due_at) <= ts

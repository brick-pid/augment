"""Tests for FSRS card scheduling and review logs."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from augment.db import AugmentDB
from augment.fsrs import format_interval, is_due, preview_ratings
from augment.models import CardType, parse_iso_utc


def test_fsrs_review_and_scheduling(tmp_path: Path) -> None:
    t0 = datetime(2026, 12, 30, 10, 0, 0, tzinfo=timezone.utc)
    with AugmentDB(home=tmp_path) as db:
        q = db.create_quest(title="IB 信息瓶颈", question="IB 目标中 beta 增大时 T 偏向什么？")
        card = db.create_card(
            quest_id=q.id,
            card_type=CardType.IDEA,
            question="IB 目标 min I(X;T) - β I(T;Y) 中，β 增大时 T 更偏向什么？",
            answer="保留更多关于 Y 的信息，压缩变弱。",
            due_at=t0,
        )
        assert is_due(card, now=t0)
        assert len(db.list_due_cards(now=t0)) == 1

        previews = preview_ratings(card, now=t0)
        assert [p.rating for p in previews] == [1, 2, 3, 4]
        assert all(p.interval_text for p in previews)

        # Rate Good (3) -> due moves into the future
        updated, log = db.review_card(card.id, 3, now=t0, duration_ms=4200)
        assert updated.reps == 1
        assert updated.lapses == 0
        assert log.rating == 3
        assert log.duration_ms == 4200
        assert parse_iso_utc(updated.due_at) > t0
        assert not is_due(updated, now=t0)
        assert len(db.list_due_cards(now=t0)) == 0

        # After due passes, rate Again (1) -> increments lapses
        t1 = parse_iso_utc(updated.due_at) + timedelta(minutes=1)
        assert is_due(updated, now=t1)
        lapsed, _ = db.review_card(card.id, 1, now=t1)
        assert lapsed.reps == 2
        assert lapsed.lapses == 1
        assert len(db.list_review_logs(card_id=card.id)) == 2

        with pytest.raises(ValueError):
            db.review_card(card.id, 5, now=t1)


def test_format_interval() -> None:
    assert format_interval(45) == "45秒"
    assert format_interval(600) == "10分钟"
    assert format_interval(7200) == "2.0小时"
    assert format_interval(86400 * 4) == "4.0天"

"""SQLite storage layer and atomic ui_state.json synchronization for Augment."""

from __future__ import annotations

import json
import os
import sqlite3
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from augment.fsrs import apply_review, new_fsrs_card_dict
from augment.models import (
    COMPLETED_STATUSES,
    Card,
    CardType,
    Quest,
    QuestKind,
    QuestStatus,
    ReviewLogRecord,
    UiDueCardPreview,
    UiQuestNode,
    UiState,
    UiStats,
    iso_utc,
    parse_iso_utc,
    utc_now,
)
from augment.paths import augment_home, db_path, quest_dir, ui_state_path

SCHEMA_SQL = """
PRAGMA foreign_keys = ON;
PRAGMA journal_mode = WAL;

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS quests (
    id TEXT PRIMARY KEY,
    parent_id TEXT REFERENCES quests(id) ON DELETE CASCADE,
    kind TEXT NOT NULL DEFAULT 'quest',
    title TEXT NOT NULL,
    question TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'todo',
    conclusion TEXT NOT NULL DEFAULT '',
    merge_notes TEXT NOT NULL DEFAULT '',
    order_index INTEGER NOT NULL DEFAULT 0,
    herdr_tab_id TEXT,
    coach_terminal TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_quests_parent ON quests(parent_id, order_index);
CREATE INDEX IF NOT EXISTS idx_quests_status ON quests(status);

CREATE TABLE IF NOT EXISTS cards (
    id TEXT PRIMARY KEY,
    quest_id TEXT NOT NULL REFERENCES quests(id) ON DELETE CASCADE,
    card_type TEXT NOT NULL,
    question TEXT NOT NULL,
    answer TEXT NOT NULL,
    fsrs_card_json TEXT NOT NULL,
    state INTEGER NOT NULL DEFAULT 1,
    due_at TEXT NOT NULL,
    stability REAL,
    difficulty REAL,
    reps INTEGER NOT NULL DEFAULT 0,
    lapses INTEGER NOT NULL DEFAULT 0,
    last_review_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_cards_quest ON cards(quest_id);
CREATE INDEX IF NOT EXISTS idx_cards_due ON cards(due_at);

CREATE TABLE IF NOT EXISTS review_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    card_id TEXT NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
    rating INTEGER NOT NULL,
    reviewed_at TEXT NOT NULL,
    duration_ms INTEGER,
    previous_due TEXT,
    new_due TEXT NOT NULL,
    fsrs_log_json TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_review_logs_card ON review_logs(card_id, reviewed_at);
CREATE INDEX IF NOT EXISTS idx_review_logs_date ON review_logs(reviewed_at);
"""


def _row_to_quest(row: sqlite3.Row) -> Quest:
    return Quest(
        id=row["id"],
        parent_id=row["parent_id"],
        kind=QuestKind(row["kind"]),
        title=row["title"],
        question=row["question"],
        status=QuestStatus(row["status"]),
        conclusion=row["conclusion"],
        merge_notes=row["merge_notes"],
        order_index=row["order_index"],
        herdr_tab_id=row["herdr_tab_id"],
        coach_terminal=row["coach_terminal"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _row_to_card(row: sqlite3.Row) -> Card:
    return Card(
        id=row["id"],
        quest_id=row["quest_id"],
        card_type=CardType(row["card_type"]),
        question=row["question"],
        answer=row["answer"],
        fsrs_card_json=row["fsrs_card_json"],
        state=row["state"],
        due_at=row["due_at"],
        stability=row["stability"],
        difficulty=row["difficulty"],
        reps=row["reps"],
        lapses=row["lapses"],
        last_review_at=row["last_review_at"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


class AugmentDB:
    """SQLite-backed store for Augment quests, cards, and review logs."""

    def __init__(self, home: Path | None = None) -> None:
        self.home = (home or augment_home()).resolve()
        self.home.mkdir(parents=True, exist_ok=True)
        self.path = db_path(self.home)
        self.conn = sqlite3.connect(self.path)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA_SQL)
        self.conn.commit()
        if self.get_meta("coach_agent") is None:
            from augment.coach import pick_default_agent

            self.set_meta("coach_agent", pick_default_agent())

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> AugmentDB:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    # ------------------------------------------------------------------
    # Meta helpers
    # ------------------------------------------------------------------
    def get_meta(self, key: str, default: str | None = None) -> str | None:
        row = self.conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else default

    def set_meta(self, key: str, value: str | None) -> None:
        if value is None:
            self.conn.execute("DELETE FROM meta WHERE key = ?", (key,))
        else:
            self.conn.execute(
                "INSERT INTO meta (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )
        self.conn.commit()

    def get_current_quest_id(self) -> str | None:
        qid = self.get_meta("current_quest_id")
        if qid and self.get_quest(qid) is not None:
            return qid
        return None

    def set_current_quest_id(self, quest_id: str | None, *, sync_ui: bool = True) -> None:
        if quest_id is not None and self.get_quest(quest_id) is None:
            raise KeyError(f"Quest not found: {quest_id}")
        self.set_meta("current_quest_id", quest_id)
        if sync_ui:
            self.export_ui_state()

    def get_coach_agent(self) -> str:
        return self.get_meta("coach_agent", "agy") or "agy"

    def set_coach_agent(self, agent: str, *, sync_ui: bool = True) -> None:
        self.set_meta("coach_agent", agent)
        if sync_ui:
            self.export_ui_state()

    # ------------------------------------------------------------------
    # Quest CRUD & tree operations
    # ------------------------------------------------------------------
    def next_quest_id(self, prefix: str = "q") -> str:
        rows = self.conn.execute("SELECT id FROM quests WHERE id LIKE ?", (f"{prefix}%",)).fetchall()
        max_num = 0
        for row in rows:
            suffix = row["id"][len(prefix) :]
            if suffix.isdigit():
                max_num = max(max_num, int(suffix))
        return f"{prefix}{max_num + 1}"

    def next_card_id(self) -> str:
        rows = self.conn.execute("SELECT id FROM cards WHERE id LIKE 'c%'").fetchall()
        max_num = 0
        for row in rows:
            suffix = row["id"][1:]
            if suffix.isdigit():
                max_num = max(max_num, int(suffix))
        return f"c{max_num + 1}"

    def count_quests(self) -> int:
        row = self.conn.execute("SELECT COUNT(*) AS n FROM quests").fetchone()
        return int(row["n"])

    def get_quest(self, quest_id: str) -> Quest | None:
        row = self.conn.execute("SELECT * FROM quests WHERE id = ?", (quest_id,)).fetchone()
        return _row_to_quest(row) if row else None

    def resolve_quest(self, query: str) -> Quest:
        """Resolve a quest by exact ID, unique ID prefix, or unique title substring."""
        exact = self.get_quest(query)
        if exact is not None:
            return exact
        all_quests = self.list_quests()
        prefix_matches = [q for q in all_quests if q.id.startswith(query)]
        if len(prefix_matches) == 1:
            return prefix_matches[0]
        if len(prefix_matches) > 1:
            ids = ", ".join(q.id for q in prefix_matches[:5])
            raise ValueError(f"课题 ID 前缀 '{query}' 不唯一，匹配: {ids}")
        q_lower = query.lower()
        title_matches = [q for q in all_quests if q_lower in q.title.lower()]
        if len(title_matches) == 1:
            return title_matches[0]
        if len(title_matches) > 1:
            ids = ", ".join(f"{q.id}({q.title})" for q in title_matches[:5])
            raise ValueError(f"课题名称 '{query}' 匹配多个课题: {ids}")
        raise KeyError(f"未找到课题: {query}")

    def list_quests(self) -> list[Quest]:
        rows = self.conn.execute(
            "SELECT * FROM quests ORDER BY COALESCE(parent_id, ''), order_index ASC, created_at ASC"
        ).fetchall()
        return [_row_to_quest(r) for r in rows]

    def get_children(self, parent_id: str | None) -> list[Quest]:
        if parent_id is None:
            rows = self.conn.execute(
                "SELECT * FROM quests WHERE parent_id IS NULL ORDER BY order_index ASC, created_at ASC"
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT * FROM quests WHERE parent_id = ? ORDER BY order_index ASC, created_at ASC",
                (parent_id,),
            ).fetchall()
        return [_row_to_quest(r) for r in rows]

    def get_ancestors(self, quest_id: str) -> list[Quest]:
        """Return ancestors from root down to direct parent."""
        ancestors: list[Quest] = []
        seen: set[str] = set()
        curr = self.get_quest(quest_id)
        while curr and curr.parent_id and curr.parent_id not in seen:
            seen.add(curr.parent_id)
            parent = self.get_quest(curr.parent_id)
            if parent is None:
                break
            ancestors.append(parent)
            curr = parent
        ancestors.reverse()
        return ancestors

    def list_tree_ordered(self) -> list[tuple[Quest, int]]:
        """Return all quests in depth-first tree order as (quest, depth)."""
        all_quests = self.list_quests()
        by_parent: dict[str | None, list[Quest]] = defaultdict(list)
        by_id = {q.id: q for q in all_quests}
        for q in all_quests:
            parent_key = q.parent_id if (q.parent_id and q.parent_id in by_id) else None
            by_parent[parent_key].append(q)
        for children in by_parent.values():
            children.sort(key=lambda item: (item.order_index, item.created_at, item.id))

        ordered: list[tuple[Quest, int]] = []
        visited: set[str] = set()

        def dfs(parent_key: str | None, depth: int) -> None:
            for item in by_parent.get(parent_key, []):
                if item.id in visited:
                    continue
                visited.add(item.id)
                ordered.append((item, depth))
                dfs(item.id, depth + 1)

        dfs(None, 0)
        return ordered

    def create_quest(
        self,
        *,
        title: str,
        question: str | None = None,
        parent_id: str | None = None,
        kind: QuestKind = QuestKind.QUEST,
        status: QuestStatus = QuestStatus.TODO,
        quest_id: str | None = None,
        order_index: int | None = None,
        sync_ui: bool = True,
    ) -> Quest:
        if parent_id is not None and self.get_quest(parent_id) is None:
            raise KeyError(f"父课题不存在: {parent_id}")
        qid = quest_id or self.next_quest_id()
        if self.get_quest(qid) is not None:
            raise ValueError(f"课题 ID 已存在: {qid}")
        if order_index is None:
            siblings = self.get_children(parent_id)
            order_index = max((s.order_index for s in siblings), default=-1) + 1
        now = iso_utc()
        quest = Quest(
            id=qid,
            parent_id=parent_id,
            kind=kind,
            title=title.strip(),
            question=(question or title).strip(),
            status=status,
            order_index=order_index,
            created_at=now,
            updated_at=now,
        )
        self.conn.execute(
            """
            INSERT INTO quests (
                id, parent_id, kind, title, question, status, conclusion, merge_notes,
                order_index, herdr_tab_id, coach_terminal, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                quest.id,
                quest.parent_id,
                quest.kind.value,
                quest.title,
                quest.question,
                quest.status.value,
                quest.conclusion,
                quest.merge_notes,
                quest.order_index,
                quest.herdr_tab_id,
                quest.coach_terminal,
                quest.created_at,
                quest.updated_at,
            ),
        )
        self.conn.commit()
        if sync_ui:
            self.export_ui_state()
        return quest

    def update_quest(
        self,
        quest_id: str,
        *,
        title: str | None = None,
        question: str | None = None,
        parent_id: str | None = ...,  # type: ignore[assignment]
        status: QuestStatus | None = None,
        conclusion: str | None = None,
        merge_notes: str | None = None,
        herdr_tab_id: str | None = ...,  # type: ignore[assignment]
        coach_terminal: str | None = ...,  # type: ignore[assignment]
        sync_ui: bool = True,
    ) -> Quest:
        existing = self.get_quest(quest_id)
        if existing is None:
            raise KeyError(f"课题不存在: {quest_id}")
        updates: dict[str, object] = {"updated_at": iso_utc()}
        if title is not None:
            updates["title"] = title.strip()
        if question is not None:
            updates["question"] = question.strip()
        if parent_id is not ...:
            if parent_id is not None:
                if parent_id == quest_id:
                    raise ValueError("课题不能作为自己的父课题")
                if self.get_quest(parent_id) is None:
                    raise KeyError(f"父课题不存在: {parent_id}")
            updates["parent_id"] = parent_id
        if status is not None:
            updates["status"] = status.value
        if conclusion is not None:
            updates["conclusion"] = conclusion.strip()
        if merge_notes is not None:
            updates["merge_notes"] = merge_notes.strip()
        if herdr_tab_id is not ...:
            updates["herdr_tab_id"] = herdr_tab_id
        if coach_terminal is not ...:
            updates["coach_terminal"] = coach_terminal

        set_clause = ", ".join(f"{col} = ?" for col in updates)
        params = list(updates.values()) + [quest_id]
        self.conn.execute(f"UPDATE quests SET {set_clause} WHERE id = ?", params)
        self.conn.commit()
        updated = self.get_quest(quest_id)
        assert updated is not None
        self._refresh_parent_merge_readiness(updated.parent_id)
        if sync_ui:
            self.export_ui_state()
        return self.get_quest(quest_id) or updated

    def split_quest(
        self,
        parent_id: str,
        subquests: Iterable[tuple[str, str | None]],
        *,
        sync_ui: bool = True,
    ) -> tuple[Quest, list[Quest]]:
        """Decompose a quest into child quests and mark parent as `decomposed`."""
        parent = self.get_quest(parent_id)
        if parent is None:
            raise KeyError(f"课题不存在: {parent_id}")
        items = list(subquests)
        if not items:
            raise ValueError("拆题至少需要一个子题")

        created: list[Quest] = []
        for title, question in items:
            child = self.create_quest(
                title=title,
                question=question or title,
                parent_id=parent_id,
                kind=QuestKind.DOMAIN if parent.kind == QuestKind.GOAL else QuestKind.QUEST,
                status=QuestStatus.TODO,
                sync_ui=False,
            )
            created.append(child)

        updated_parent = self.update_quest(
            parent_id,
            status=QuestStatus.DECOMPOSED,
            sync_ui=False,
        )
        if sync_ui:
            self.export_ui_state()
        return updated_parent, created

    def pass_quest(
        self,
        quest_id: str,
        *,
        conclusion: str = "",
        sync_ui: bool = True,
    ) -> Quest:
        """Mark a leaf quest (or ready_to_merge parent) as passed after teach-back."""
        quest = self.get_quest(quest_id)
        if quest is None:
            raise KeyError(f"课题不存在: {quest_id}")
        children = self.get_children(quest_id)
        incomplete_children = [c for c in children if not c.is_completed]
        if incomplete_children:
            names = ", ".join(f"{c.id}({c.status.value})" for c in incomplete_children)
            raise ValueError(f"仍有未通关的子题，无法直接通关父题: {names}")

        has_cards = len(self.list_cards(quest_id=quest_id)) > 0
        target_status = QuestStatus.MASTERED if has_cards else QuestStatus.PASSED
        updated = self.update_quest(
            quest_id,
            status=target_status,
            conclusion=conclusion or quest.conclusion,
            sync_ui=False,
        )
        if sync_ui:
            self.export_ui_state()
        return updated

    def merge_quest(
        self,
        quest_id: str,
        *,
        synthesis: str,
        sync_ui: bool = True,
    ) -> Quest:
        """Merge completed child conclusions back into parent after final teach-back."""
        quest = self.get_quest(quest_id)
        if quest is None:
            raise KeyError(f"课题不存在: {quest_id}")
        children = self.get_children(quest_id)
        if not children:
            raise ValueError(f"课题 {quest_id} 没有子题，请直接使用 pass 通关。")
        incomplete = [c for c in children if not c.is_completed]
        if incomplete:
            names = ", ".join(f"{c.id}({c.title})" for c in incomplete)
            raise ValueError(f"以下子题尚未通关，无法合并: {names}")

        has_cards = len(self.list_cards(quest_id=quest_id)) > 0
        target_status = QuestStatus.MASTERED if has_cards else QuestStatus.PASSED
        updated = self.update_quest(
            quest_id,
            status=target_status,
            conclusion=synthesis,
            merge_notes=synthesis,
            sync_ui=False,
        )
        if sync_ui:
            self.export_ui_state()
        return updated

    def _refresh_parent_merge_readiness(self, parent_id: str | None) -> None:
        if parent_id is None:
            return
        parent = self.get_quest(parent_id)
        if parent is None:
            return
        children = self.get_children(parent_id)
        if not children:
            return
        all_done = all(c.is_completed for c in children)
        if all_done and parent.status == QuestStatus.DECOMPOSED:
            self.conn.execute(
                "UPDATE quests SET status = ?, updated_at = ? WHERE id = ?",
                (QuestStatus.READY_TO_MERGE.value, iso_utc(), parent_id),
            )
            self.conn.commit()
        elif not all_done and parent.status == QuestStatus.READY_TO_MERGE:
            self.conn.execute(
                "UPDATE quests SET status = ?, updated_at = ? WHERE id = ?",
                (QuestStatus.DECOMPOSED.value, iso_utc(), parent_id),
            )
            self.conn.commit()

    # ------------------------------------------------------------------
    # Cards & FSRS reviews
    # ------------------------------------------------------------------
    def create_card(
        self,
        *,
        quest_id: str,
        card_type: CardType,
        question: str,
        answer: str,
        card_id: str | None = None,
        due_at: datetime | None = None,
        sync_ui: bool = True,
    ) -> Card:
        quest = self.get_quest(quest_id)
        if quest is None:
            raise KeyError(f"课题不存在: {quest_id}")
        cid = card_id or self.next_card_id()
        now_dt = due_at or utc_now()
        fsrs_dict = new_fsrs_card_dict(now=now_dt)
        now_iso = iso_utc()
        due_iso = iso_utc(now_dt)
        card = Card(
            id=cid,
            quest_id=quest_id,
            card_type=card_type,
            question=question.strip(),
            answer=answer.strip(),
            fsrs_card_json=json.dumps(fsrs_dict, ensure_ascii=False),
            state=int(fsrs_dict["state"]),
            due_at=due_iso,
            stability=fsrs_dict["stability"],
            difficulty=fsrs_dict["difficulty"],
            reps=0,
            lapses=0,
            last_review_at=None,
            created_at=now_iso,
            updated_at=now_iso,
        )
        self.conn.execute(
            """
            INSERT INTO cards (
                id, quest_id, card_type, question, answer, fsrs_card_json,
                state, due_at, stability, difficulty, reps, lapses,
                last_review_at, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                card.id,
                card.quest_id,
                card.card_type.value,
                card.question,
                card.answer,
                card.fsrs_card_json,
                card.state,
                card.due_at,
                card.stability,
                card.difficulty,
                card.reps,
                card.lapses,
                card.last_review_at,
                card.created_at,
                card.updated_at,
            ),
        )
        # If the quest was already passed, distilling cards promotes it to mastered.
        if quest.status == QuestStatus.PASSED:
            self.conn.execute(
                "UPDATE quests SET status = ?, updated_at = ? WHERE id = ?",
                (QuestStatus.MASTERED.value, now_iso, quest_id),
            )
            self.conn.commit()
            self._refresh_parent_merge_readiness(quest.parent_id)
        else:
            self.conn.commit()
        if sync_ui:
            self.export_ui_state()
        return card

    def get_card(self, card_id: str) -> Card | None:
        row = self.conn.execute("SELECT * FROM cards WHERE id = ?", (card_id,)).fetchone()
        return _row_to_card(row) if row else None

    def list_cards(self, *, quest_id: str | None = None) -> list[Card]:
        if quest_id is not None:
            rows = self.conn.execute(
                "SELECT * FROM cards WHERE quest_id = ? ORDER BY created_at ASC",
                (quest_id,),
            ).fetchall()
        else:
            rows = self.conn.execute("SELECT * FROM cards ORDER BY due_at ASC, created_at ASC").fetchall()
        return [_row_to_card(r) for r in rows]

    def list_due_cards(self, *, now: datetime | None = None, limit: int | None = None) -> list[Card]:
        ts = now or utc_now()
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        cards = self.list_cards()
        due = [c for c in cards if parse_iso_utc(c.due_at) <= ts]
        due.sort(key=lambda c: (parse_iso_utc(c.due_at), c.created_at))
        if limit is not None:
            return due[:limit]
        return due

    def review_card(
        self,
        card_id: str,
        rating: int,
        *,
        now: datetime | None = None,
        duration_ms: int | None = None,
        enable_fuzzing: bool = False,
        sync_ui: bool = True,
    ) -> tuple[Card, ReviewLogRecord]:
        card = self.get_card(card_id)
        if card is None:
            raise KeyError(f"卡片不存在: {card_id}")
        updated, log = apply_review(
            card,
            rating,
            now=now,
            duration_ms=duration_ms,
            enable_fuzzing=enable_fuzzing,
        )
        self.conn.execute(
            """
            UPDATE cards
            SET fsrs_card_json = ?, state = ?, due_at = ?, stability = ?, difficulty = ?,
                reps = ?, lapses = ?, last_review_at = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                updated.fsrs_card_json,
                updated.state,
                updated.due_at,
                updated.stability,
                updated.difficulty,
                updated.reps,
                updated.lapses,
                updated.last_review_at,
                updated.updated_at,
                updated.id,
            ),
        )
        cur = self.conn.execute(
            """
            INSERT INTO review_logs (
                card_id, rating, reviewed_at, duration_ms, previous_due, new_due, fsrs_log_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                log.card_id,
                log.rating,
                log.reviewed_at,
                log.duration_ms,
                log.previous_due,
                log.new_due,
                log.fsrs_log_json,
            ),
        )
        self.conn.commit()
        log_with_id = log.model_copy(update={"id": cur.lastrowid})
        if sync_ui:
            self.export_ui_state()
        return updated, log_with_id

    def count_reviews_today(self, *, now: datetime | None = None) -> int:
        ts = (now or utc_now()).astimezone()
        start_local = ts.replace(hour=0, minute=0, second=0, microsecond=0)
        start_utc = start_local.astimezone(timezone.utc)
        rows = self.conn.execute("SELECT reviewed_at FROM review_logs").fetchall()
        return sum(1 for r in rows if parse_iso_utc(r["reviewed_at"]) >= start_utc)

    def list_review_logs(self, *, card_id: str | None = None) -> list[ReviewLogRecord]:
        if card_id is not None:
            rows = self.conn.execute(
                "SELECT * FROM review_logs WHERE card_id = ? ORDER BY reviewed_at DESC",
                (card_id,),
            ).fetchall()
        else:
            rows = self.conn.execute("SELECT * FROM review_logs ORDER BY reviewed_at DESC").fetchall()
        return [
            ReviewLogRecord(
                id=r["id"],
                card_id=r["card_id"],
                rating=r["rating"],
                reviewed_at=r["reviewed_at"],
                duration_ms=r["duration_ms"],
                previous_due=r["previous_due"],
                new_due=r["new_due"],
                fsrs_log_json=r["fsrs_log_json"],
            )
            for r in rows
        ]

    # ------------------------------------------------------------------
    # ui_state.json snapshot export
    # ------------------------------------------------------------------
    def build_ui_state(self, *, now: datetime | None = None) -> UiState:
        ts = now or utc_now()
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        tree = self.list_tree_ordered()
        all_cards = self.list_cards()
        children_map: dict[str, list[Quest]] = defaultdict(list)
        quest_map: dict[str, Quest] = {}
        for q, _ in tree:
            quest_map[q.id] = q
            if q.parent_id:
                children_map[q.parent_id].append(q)

        cards_by_quest: dict[str, list[Card]] = defaultdict(list)
        due_by_quest: dict[str, int] = defaultdict(int)
        due_cards: list[Card] = []
        for card in all_cards:
            cards_by_quest[card.quest_id].append(card)
            if parse_iso_utc(card.due_at) <= ts:
                due_by_quest[card.quest_id] += 1
                due_cards.append(card)

        due_cards.sort(key=lambda c: (parse_iso_utc(c.due_at), c.created_at))

        nodes: list[UiQuestNode] = []
        status_counts: dict[QuestStatus, int] = defaultdict(int)
        for q, depth in tree:
            status_counts[q.status] += 1
            kids = children_map.get(q.id, [])
            qdir = quest_dir(q.id, self.home)
            nodes.append(
                UiQuestNode(
                    id=q.id,
                    parent_id=q.parent_id,
                    kind=q.kind.value,
                    title=q.title,
                    question=q.question,
                    status=q.status.value,
                    conclusion=q.conclusion,
                    depth=depth,
                    order_index=q.order_index,
                    children_total=len(kids),
                    children_passed=sum(1 for c in kids if c.is_completed),
                    cards_count=len(cards_by_quest.get(q.id, [])),
                    due_cards_count=due_by_quest.get(q.id, 0),
                    quest_dir=str(qdir),
                    quest_path=str(qdir / "quest.md"),
                    notes_path=str(qdir / "notes.md"),
                    lab_dir=str(qdir / "lab"),
                    herdr_tab_id=q.herdr_tab_id,
                    coach_terminal=q.coach_terminal,
                    updated_at=q.updated_at,
                )
            )

        stats = UiStats(
            due_cards=len(due_cards),
            total_cards=len(all_cards),
            total_quests=len(tree),
            in_progress_quests=status_counts[QuestStatus.IN_PROGRESS],
            decomposed_quests=status_counts[QuestStatus.DECOMPOSED],
            ready_to_merge_quests=status_counts[QuestStatus.READY_TO_MERGE],
            passed_quests=status_counts[QuestStatus.PASSED],
            mastered_quests=status_counts[QuestStatus.MASTERED],
            reviews_today=self.count_reviews_today(now=ts),
        )

        due_preview = [
            UiDueCardPreview(
                id=c.id,
                quest_id=c.quest_id,
                quest_title=quest_map[c.quest_id].title if c.quest_id in quest_map else c.quest_id,
                card_type=c.card_type.value,
                question=c.question,
                due_at=c.due_at,
            )
            for c in due_cards[:10]
        ]

        return UiState(
            version=1,
            updated_at=iso_utc(ts),
            augment_home=str(self.home),
            current_quest_id=self.get_current_quest_id(),
            coach_agent=self.get_coach_agent(),
            stats=stats,
            quests=nodes,
            due_preview=due_preview,
        )

    def export_ui_state(self, *, now: datetime | None = None) -> Path:
        """Atomically write ~/.local/share/augment/ui_state.json."""
        state = self.build_ui_state(now=now)
        target = ui_state_path(self.home)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.parent / f".{target.name}.{os.getpid()}.tmp"
        tmp.write_text(state.model_dump_json(indent=2), encoding="utf-8")
        os.replace(tmp, target)
        return target

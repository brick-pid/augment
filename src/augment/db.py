"""SQLite storage layer and atomic ui_state.json snapshot synchronization."""

from __future__ import annotations

import json
import os
import re
import sqlite3
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from augment.models import (
    LEGACY_STATUS_MAP,
    Card,
    CardType,
    Quest,
    QuestKind,
    QuestRef,
    QuestStatus,
    ReviewLogRecord,
    UiDueCardPreview,
    UiQuestNode,
    UiState,
    UiStats,
    iso_utc,
    parse_iso_utc,
    utc_now,
    validate_transition,
)
from augment.paths import augment_home, db_path, quest_dir, ui_state_path

MAX_SESSION_FLUSH_SECONDS = 7200  # Cap a single unattended session at 2 hours.

# Compact Chinese keyword -> ASCII slug hints for readable IDs on pure-Chinese titles.
_ZH_SLUG_HINTS: tuple[tuple[str, str], ...] = (
    ("信息瓶颈", "ib"),
    ("信息论", "info-theory"),
    ("贝叶斯", "bayes"),
    ("博弈论", "game-theory"),
    ("纳什", "nash"),
    ("多数投票", "majority-vote"),
    ("投票", "voting"),
    ("辩论", "debate"),
    ("压缩", "compress"),
    ("摘要", "summary"),
    ("上下文", "context"),
    ("渐进式披露", "progressive-disclosure"),
    ("隔离", "isolation"),
    ("长期记忆", "long-memory"),
    ("记忆", "memory"),
    ("多跳", "multihop"),
    ("检索", "retrieval"),
    ("融合", "fusion"),
    ("路由", "routing"),
    ("错误恢复", "error-recovery"),
    ("恢复", "recovery"),
    ("工具", "tool"),
    ("协作", "collab"),
    ("编排", "orchestrator"),
    ("反思", "reflexion"),
    ("规划", "planning"),
    ("循环", "loop"),
    ("搜索", "search"),
    ("验证", "verify"),
    ("校准", "calibration"),
    ("偏好", "preference"),
    ("轨迹", "trajectory"),
    ("评测", "eval"),
    ("探索", "explore"),
    ("推理", "reasoning"),
    ("误差", "error"),
    ("偏差", "bias"),
)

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
    refs_json TEXT NOT NULL DEFAULT '[]',
    order_index INTEGER NOT NULL DEFAULT 0,
    study_seconds INTEGER NOT NULL DEFAULT 0,
    active_session_started_at TEXT,
    heptabase_card_id TEXT,
    heptabase_whiteboard_id TEXT,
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
    consecutive_again INTEGER NOT NULL DEFAULT 0,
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

CREATE TABLE IF NOT EXISTS quest_sessions (
    quest_id TEXT NOT NULL REFERENCES quests(id) ON DELETE CASCADE,
    agent TEXT NOT NULL,
    session_id TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (quest_id, agent)
);
"""


def slugify_title(title: str) -> str:
    """Derive a concise, ASCII-safe slug from a quest title."""
    ascii_tokens = re.findall(r"[a-zA-Z0-9]+", title.lower())
    # Drop isolated filler words if other meaningful tokens exist.
    stop = {"a", "an", "the", "of", "in", "on", "to", "for", "and", "or", "is", "are", "why", "how"}
    meaningful = [t for t in ascii_tokens if t not in stop] or ascii_tokens
    if meaningful:
        slug = "-".join(meaningful[:3])[:28].strip("-")
        if slug:
            return slug

    zh_parts: list[str] = []
    for needle, token in _ZH_SLUG_HINTS:
        if needle in title and token not in zh_parts:
            zh_parts.append(token)
            if len(zh_parts) >= 2:
                break
    if zh_parts:
        return "-".join(zh_parts)[:28].strip("-")
    return "topic"


def _row_to_quest(row: sqlite3.Row) -> Quest:
    raw_status = row["status"]
    status = LEGACY_STATUS_MAP.get(raw_status, QuestStatus.TODO)
    refs_raw = row["refs_json"] if "refs_json" in row.keys() else "[]"
    try:
        refs = [QuestRef(**item) for item in json.loads(refs_raw or "[]")]
    except (json.JSONDecodeError, TypeError, ValueError):
        refs = []
    return Quest(
        id=row["id"],
        parent_id=row["parent_id"],
        kind=QuestKind(row["kind"]),
        title=row["title"],
        question=row["question"],
        status=status,
        conclusion=row["conclusion"],
        refs=refs,
        order_index=row["order_index"],
        study_seconds=int(row["study_seconds"]) if "study_seconds" in row.keys() and row["study_seconds"] else 0,
        active_session_started_at=(
            row["active_session_started_at"] if "active_session_started_at" in row.keys() else None
        ),
        heptabase_card_id=row["heptabase_card_id"] if "heptabase_card_id" in row.keys() else None,
        heptabase_whiteboard_id=row["heptabase_whiteboard_id"] if "heptabase_whiteboard_id" in row.keys() else None,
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
        consecutive_again=int(row["consecutive_again"]) if "consecutive_again" in row.keys() else 0,
        last_review_at=row["last_review_at"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _live_study_seconds(quest: Quest, now: datetime) -> int:
    total = quest.study_seconds
    if quest.active_session_started_at:
        started = parse_iso_utc(quest.active_session_started_at)
        elapsed = max(0, int((now - started).total_seconds()))
        total += min(elapsed, MAX_SESSION_FLUSH_SECONDS)
    return total


class AugmentDB:
    """SQLite-backed store for Augment quests, cards, and FSRS review logs."""

    def __init__(self, home: Path | None = None) -> None:
        if home is None and os.environ.get("PYTEST_CURRENT_TEST"):
            env_home = os.environ.get("AUGMENT_HOME")
            if not env_home:
                raise RuntimeError("pytest 环境下必须设置临时 AUGMENT_HOME，禁止接触真实用户数据。")
            real_default = (Path.home() / ".local" / "share" / "augment").resolve()
            if Path(env_home).expanduser().resolve() == real_default:
                raise RuntimeError("pytest 禁止指向真实 ~/.local/share/augment 目录。")

        self.home = (home or augment_home()).resolve()
        self.home.mkdir(parents=True, exist_ok=True)
        self.path = db_path(self.home)
        self.conn = sqlite3.connect(self.path)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA_SQL)
        self._migrate_if_needed()
        self.conn.commit()
        if self.get_meta("coach_agent") is None:
            from augment.coach import pick_default_agent

            self.set_meta("coach_agent", pick_default_agent())

    def _migrate_if_needed(self) -> None:
        q_cols = {r["name"] for r in self.conn.execute("PRAGMA table_info(quests)").fetchall()}
        if "refs_json" not in q_cols:
            self.conn.execute("ALTER TABLE quests ADD COLUMN refs_json TEXT NOT NULL DEFAULT '[]'")
        if "study_seconds" not in q_cols:
            self.conn.execute("ALTER TABLE quests ADD COLUMN study_seconds INTEGER NOT NULL DEFAULT 0")
        if "active_session_started_at" not in q_cols:
            self.conn.execute("ALTER TABLE quests ADD COLUMN active_session_started_at TEXT")
        if "heptabase_card_id" not in q_cols:
            self.conn.execute("ALTER TABLE quests ADD COLUMN heptabase_card_id TEXT")
        if "heptabase_whiteboard_id" not in q_cols:
            self.conn.execute("ALTER TABLE quests ADD COLUMN heptabase_whiteboard_id TEXT")

        c_cols = {r["name"] for r in self.conn.execute("PRAGMA table_info(cards)").fetchall()}
        if "consecutive_again" not in c_cols:
            self.conn.execute("ALTER TABLE cards ADD COLUMN consecutive_again INTEGER NOT NULL DEFAULT 0")

        # Normalize any legacy status strings cleanly.
        for old, new in (
            ("in_progress", "active"),
            ("decomposed", "split"),
            ("ready_to_merge", "ready"),
            ("passed", "done"),
            ("mastered", "done"),
        ):
            self.conn.execute("UPDATE quests SET status = ? WHERE status = ?", (new, old))

        # One-time consistency migration: any node with children must not remain `todo`.
        self.conn.execute(
            """
            UPDATE quests
            SET status = 'split'
            WHERE status = 'todo'
              AND EXISTS (SELECT 1 FROM quests c WHERE c.parent_id = quests.id)
            """
        )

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
            raise KeyError(f"课题不存在: {quest_id}")
        self.set_meta("current_quest_id", quest_id)
        if sync_ui:
            self.export_ui_state()

    def get_coach_agent(self) -> str:
        return self.get_meta("coach_agent", "agy") or "agy"

    def set_coach_agent(self, agent: str, *, sync_ui: bool = True) -> None:
        self.set_meta("coach_agent", agent)
        if sync_ui:
            self.export_ui_state()

    def get_notes_editor(self) -> str | None:
        val = (self.get_meta("notes_editor") or "").strip()
        return val or None

    def set_notes_editor(self, editor: str | None, *, sync_ui: bool = True) -> str | None:
        clean = (editor or "").strip()
        if not clean or clean.lower() == "auto":
            self.set_meta("notes_editor", None)
            saved: str | None = None
        else:
            self.set_meta("notes_editor", clean)
            saved = clean
        if sync_ui:
            self.export_ui_state()
        return saved

    # ------------------------------------------------------------------
    # Quest <-> Coach CLI session bindings
    # ------------------------------------------------------------------
    def get_quest_session(self, quest_id: str, agent: str | None = None) -> str | None:
        chosen = agent or self.get_coach_agent()
        row = self.conn.execute(
            "SELECT session_id FROM quest_sessions WHERE quest_id = ? AND agent = ?",
            (quest_id, chosen),
        ).fetchone()
        return str(row["session_id"]) if row else None

    def set_quest_session(
        self,
        quest_id: str,
        agent: str,
        session_id: str,
        *,
        sync_ui: bool = True,
    ) -> None:
        if self.get_quest(quest_id) is None:
            raise KeyError(f"课题不存在: {quest_id}")
        clean_sid = session_id.strip()
        if not clean_sid:
            raise ValueError("session_id 不能为空。")
        self.conn.execute(
            """
            INSERT INTO quest_sessions (quest_id, agent, session_id, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(quest_id, agent) DO UPDATE SET
                session_id = excluded.session_id,
                updated_at = excluded.updated_at
            """,
            (quest_id, agent, clean_sid, iso_utc()),
        )
        self.conn.commit()
        if sync_ui:
            self.export_ui_state()

    def clear_quest_session(
        self,
        quest_id: str,
        agent: str,
        *,
        sync_ui: bool = True,
    ) -> None:
        self.conn.execute(
            "DELETE FROM quest_sessions WHERE quest_id = ? AND agent = ?",
            (quest_id, agent),
        )
        self.conn.commit()
        if sync_ui:
            self.export_ui_state()

    def list_quest_sessions(self, *, agent: str | None = None) -> dict[str, str]:
        chosen = agent or self.get_coach_agent()
        rows = self.conn.execute(
            "SELECT quest_id, session_id FROM quest_sessions WHERE agent = ?",
            (chosen,),
        ).fetchall()
        return {str(r["quest_id"]): str(r["session_id"]) for r in rows}

    def set_quest_heptabase(
        self,
        quest_id: str,
        card_id: str,
        *,
        whiteboard_id: str | None = None,
        sync_ui: bool = True,
    ) -> Quest:
        """Bind a synced Heptabase note card (and optional whiteboard) to a quest."""
        existing = self.get_quest(quest_id)
        if existing is None:
            raise KeyError(f"课题不存在: {quest_id}")
        clean_card = card_id.strip()
        if not clean_card:
            raise ValueError("card_id 不能为空。")
        clean_wb = whiteboard_id.strip() if whiteboard_id and whiteboard_id.strip() else existing.heptabase_whiteboard_id
        self.conn.execute(
            "UPDATE quests SET heptabase_card_id = ?, heptabase_whiteboard_id = ?, updated_at = ? WHERE id = ?",
            (clean_card, clean_wb, iso_utc(), quest_id),
        )
        self.conn.commit()
        if sync_ui:
            self.export_ui_state()
        updated = self.get_quest(quest_id)
        assert updated is not None
        return updated

    # ------------------------------------------------------------------
    # ID generation
    # ------------------------------------------------------------------
    def generate_quest_id(self, title: str) -> str:
        """Generate a unique readable slug ID from title (e.g., rrf-fusion, rrf-fusion-2)."""
        base = slugify_title(title)
        if self.get_quest(base) is None:
            return base
        n = 2
        while self.get_quest(f"{base}-{n}") is not None:
            n += 1
        return f"{base}-{n}"

    def next_card_id(self) -> str:
        rows = self.conn.execute("SELECT id FROM cards WHERE id LIKE 'c%'").fetchall()
        max_num = 0
        for row in rows:
            suffix = row["id"][1:]
            if suffix.isdigit():
                max_num = max(max_num, int(suffix))
        return f"c{max_num + 1}"

    # ------------------------------------------------------------------
    # Quest CRUD & tree queries
    # ------------------------------------------------------------------
    def count_quests(self) -> int:
        row = self.conn.execute("SELECT COUNT(*) AS n FROM quests").fetchone()
        return int(row["n"])

    def get_quest(self, quest_id: str) -> Quest | None:
        row = self.conn.execute("SELECT * FROM quests WHERE id = ?", (quest_id,)).fetchone()
        return _row_to_quest(row) if row else None

    def resolve_quest(self, query: str) -> Quest:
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
        refs: Iterable[QuestRef] | None = None,
        order_index: int | None = None,
        sync_ui: bool = True,
    ) -> Quest:
        if parent_id is not None and self.get_quest(parent_id) is None:
            raise KeyError(f"父课题不存在: {parent_id}")
        clean_title = title.strip()
        qid = quest_id or self.generate_quest_id(clean_title)
        if self.get_quest(qid) is not None:
            raise ValueError(f"课题 ID 已存在: {qid}")
        if order_index is None:
            siblings = self.get_children(parent_id)
            order_index = max((s.order_index for s in siblings), default=-1) + 1
        ref_list = list(refs or [])
        now = iso_utc()
        quest = Quest(
            id=qid,
            parent_id=parent_id,
            kind=kind,
            title=clean_title,
            question=(question or clean_title).strip(),
            status=status,
            refs=ref_list,
            order_index=order_index,
            created_at=now,
            updated_at=now,
        )
        self.conn.execute(
            """
            INSERT INTO quests (
                id, parent_id, kind, title, question, status, conclusion, refs_json,
                order_index, study_seconds, active_session_started_at, created_at, updated_at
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
                json.dumps([r.model_dump() for r in ref_list], ensure_ascii=False),
                quest.order_index,
                quest.study_seconds,
                quest.active_session_started_at,
                quest.created_at,
                quest.updated_at,
            ),
        )
        self.conn.commit()
        if parent_id is not None:
            parent_q = self.get_quest(parent_id)
            if parent_q is not None and parent_q.status in {QuestStatus.TODO, QuestStatus.ACTIVE}:
                validate_transition(parent_q.status, QuestStatus.SPLIT)
                self.conn.execute(
                    "UPDATE quests SET status = ?, updated_at = ? WHERE id = ?",
                    (QuestStatus.SPLIT.value, now, parent_id),
                )
                self.conn.commit()
            self.recompute_parent_ready(parent_id)
        if sync_ui:
            self.export_ui_state()
        return quest

    def transition_status(
        self,
        quest_id: str,
        target: QuestStatus,
        *,
        conclusion: str | None = None,
        allow_system_ready: bool = False,
        flush_timer: bool = False,
        start_timer: bool = False,
        now: datetime | None = None,
        sync_ui: bool = True,
    ) -> Quest:
        """Apply a validated state transition through the central transition table."""
        existing = self.get_quest(quest_id)
        if existing is None:
            raise KeyError(f"课题不存在: {quest_id}")
        validate_transition(existing.status, target, allow_system_ready=allow_system_ready)

        ts = now or utc_now()
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        now_iso = iso_utc(ts)

        study_seconds = existing.study_seconds
        session_start = existing.active_session_started_at
        if flush_timer and session_start:
            study_seconds = _live_study_seconds(existing, ts)
            session_start = None
        if start_timer:
            if session_start:
                study_seconds = _live_study_seconds(existing, ts)
            session_start = now_iso

        new_conclusion = existing.conclusion if conclusion is None else conclusion.strip()
        self.conn.execute(
            """
            UPDATE quests
            SET status = ?, conclusion = ?, study_seconds = ?, active_session_started_at = ?, updated_at = ?
            WHERE id = ?
            """,
            (target.value, new_conclusion, study_seconds, session_start, now_iso, quest_id),
        )
        self.conn.commit()
        if existing.parent_id is not None:
            self.recompute_parent_ready(existing.parent_id, now=ts)
        if sync_ui:
            self.export_ui_state(now=ts)
        updated = self.get_quest(quest_id)
        assert updated is not None
        return updated

    def flush_all_active_timers(self, *, except_quest_id: str | None = None, now: datetime | None = None) -> None:
        """Flush elapsed study time on any previously running quest session."""
        ts = now or utc_now()
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        rows = self.conn.execute(
            "SELECT * FROM quests WHERE active_session_started_at IS NOT NULL"
        ).fetchall()
        changed = False
        for row in rows:
            q = _row_to_quest(row)
            if q.id == except_quest_id:
                continue
            total = _live_study_seconds(q, ts)
            self.conn.execute(
                "UPDATE quests SET study_seconds = ?, active_session_started_at = NULL WHERE id = ?",
                (total, q.id),
            )
            changed = True
        if changed:
            self.conn.commit()

    def start_study_timer(self, quest_id: str, *, now: datetime | None = None) -> Quest:
        """Ensure timer is running for quest_id and flush any other running quest timers."""
        ts = now or utc_now()
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        self.flush_all_active_timers(except_quest_id=quest_id, now=ts)
        quest = self.get_quest(quest_id)
        if quest is None:
            raise KeyError(f"课题不存在: {quest_id}")
        if quest.active_session_started_at is None:
            self.conn.execute(
                "UPDATE quests SET active_session_started_at = ?, updated_at = ? WHERE id = ?",
                (iso_utc(ts), iso_utc(ts), quest_id),
            )
            self.conn.commit()
        updated = self.get_quest(quest_id)
        assert updated is not None
        return updated

    def recompute_parent_ready(self, parent_id: str | None, *, now: datetime | None = None) -> None:
        """Automatically transition a parent between SPLIT/TODO and READY based on children."""
        if parent_id is None:
            return
        parent = self.get_quest(parent_id)
        if parent is None:
            return
        children = self.get_children(parent_id)
        if not children:
            return
        all_done = all(c.is_done for c in children)
        ts = now or utc_now()
        now_iso = iso_utc(ts)

        if all_done and parent.status == QuestStatus.SPLIT:
            validate_transition(parent.status, QuestStatus.READY, allow_system_ready=True)
            self.conn.execute(
                "UPDATE quests SET status = ?, updated_at = ? WHERE id = ?",
                (QuestStatus.READY.value, now_iso, parent_id),
            )
            self.conn.commit()
        elif not all_done and parent.status == QuestStatus.READY:
            validate_transition(parent.status, QuestStatus.SPLIT)
            self.conn.execute(
                "UPDATE quests SET status = ?, updated_at = ? WHERE id = ?",
                (QuestStatus.SPLIT.value, now_iso, parent_id),
            )
            self.conn.commit()

    def _reconcile_parent_after_child_removed(self, parent_id: str | None, *, now: datetime | None = None) -> None:
        if parent_id is None:
            return
        parent = self.get_quest(parent_id)
        if parent is None:
            return
        children = self.get_children(parent_id)
        if not children:
            if parent.kind == QuestKind.QUEST and parent.status in {QuestStatus.SPLIT, QuestStatus.READY}:
                self.conn.execute(
                    "UPDATE quests SET status = ?, updated_at = ? WHERE id = ?",
                    (QuestStatus.TODO.value, iso_utc(now or utc_now()), parent_id),
                )
                self.conn.commit()
            return
        self.recompute_parent_ready(parent_id, now=now)

    def update_quest_fields(
        self,
        quest_id: str,
        *,
        title: str | None = None,
        question: str | None = None,
        kind: QuestKind | None = None,
        refs: Iterable[QuestRef] | None = None,
        replace_refs: bool = False,
        order_index: int | None = None,
        sync_ui: bool = True,
    ) -> Quest:
        """Edit quest metadata (title, core question, kind, refs, or sibling order)."""
        existing = self.get_quest(quest_id)
        if existing is None:
            raise KeyError(f"课题不存在: {quest_id}")

        new_title = existing.title if title is None else title.strip()
        if not new_title:
            raise ValueError("课题标题不能为空。")
        new_question = existing.question if question is None else question.strip()
        if not new_question:
            raise ValueError("课题核心问题不能为空。")
        new_kind = existing.kind if kind is None else kind

        if refs is not None:
            incoming = list(refs)
            if replace_refs:
                new_refs = incoming
            else:
                seen_urls = {r.url for r in existing.refs}
                new_refs = list(existing.refs) + [r for r in incoming if r.url not in seen_urls]
        else:
            new_refs = list(existing.refs)

        new_order = existing.order_index if order_index is None else int(order_index)
        now_iso = iso_utc()
        self.conn.execute(
            """
            UPDATE quests
            SET title = ?, question = ?, kind = ?, refs_json = ?, order_index = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                new_title,
                new_question,
                new_kind.value,
                json.dumps([r.model_dump() for r in new_refs], ensure_ascii=False),
                new_order,
                now_iso,
                quest_id,
            ),
        )
        self.conn.commit()
        if sync_ui:
            self.export_ui_state()
        updated = self.get_quest(quest_id)
        assert updated is not None
        return updated

    def move_quest(
        self,
        quest_id: str,
        new_parent_id: str | None,
        *,
        order_index: int | None = None,
        sync_ui: bool = True,
    ) -> tuple[Quest, str | None]:
        """Reparent a quest safely (prevents cycles and reconciles both old and new parents)."""
        quest = self.get_quest(quest_id)
        if quest is None:
            raise KeyError(f"课题不存在: {quest_id}")

        if new_parent_id is not None:
            if new_parent_id == quest.id:
                raise ValueError("不能将课题移动到自己下面。")
            target_parent = self.get_quest(new_parent_id)
            if target_parent is None:
                raise KeyError(f"目标父节点不存在: {new_parent_id}")
            ancestor_ids = {a.id for a in self.get_ancestors(new_parent_id)}
            if quest.id in ancestor_ids:
                raise ValueError(f"不能将课题 `{quest.id}` 移动到其子孙节点 `{new_parent_id}` 下面（会形成环）。")

        old_parent_id = quest.parent_id
        if order_index is None:
            siblings = [s for s in self.get_children(new_parent_id) if s.id != quest.id]
            new_order = max((s.order_index for s in siblings), default=-1) + 1
        else:
            new_order = int(order_index)

        now_iso = iso_utc()
        self.conn.execute(
            "UPDATE quests SET parent_id = ?, order_index = ?, updated_at = ? WHERE id = ?",
            (new_parent_id, new_order, now_iso, quest.id),
        )
        self.conn.commit()

        if new_parent_id is not None:
            new_parent = self.get_quest(new_parent_id)
            if new_parent is not None and new_parent.status in {QuestStatus.TODO, QuestStatus.ACTIVE}:
                validate_transition(new_parent.status, QuestStatus.SPLIT)
                self.conn.execute(
                    "UPDATE quests SET status = ?, updated_at = ? WHERE id = ?",
                    (QuestStatus.SPLIT.value, now_iso, new_parent_id),
                )
                self.conn.commit()
            self.recompute_parent_ready(new_parent_id)

        if old_parent_id != new_parent_id:
            self._reconcile_parent_after_child_removed(old_parent_id)

        if sync_ui:
            self.export_ui_state()
        updated = self.get_quest(quest.id)
        assert updated is not None
        return updated, old_parent_id

    def delete_quest(
        self,
        quest_id: str,
        *,
        recursive: bool = False,
        sync_ui: bool = True,
    ) -> tuple[Quest, list[str]]:
        """Delete a quest (and optionally its entire subtree), preserving notes.md files on disk."""
        quest = self.get_quest(quest_id)
        if quest is None:
            raise KeyError(f"课题不存在: {quest_id}")

        direct_children = self.get_children(quest.id)
        if direct_children and not recursive:
            names = ", ".join(f"{c.id}({c.title})" for c in direct_children[:6])
            raise ValueError(
                f"课题 `{quest.id}` 下仍有 {len(direct_children)} 个子节点（{names}）；"
                "请先移走子节点，或明确加上 `--recursive` 递归删除整棵子树。"
            )

        # Collect all IDs to be deleted via DFS so we can clean current_quest_id accurately.
        to_delete: list[str] = []
        stack = [quest.id]
        while stack:
            nid = stack.pop()
            to_delete.append(nid)
            for child in self.get_children(nid):
                stack.append(child.id)

        old_parent_id = quest.parent_id
        current_id = self.get_meta("current_quest_id")
        if current_id in set(to_delete):
            self.set_meta("current_quest_id", None)

        self.conn.execute("DELETE FROM quests WHERE id = ?", (quest.id,))
        self.conn.commit()

        self._reconcile_parent_after_child_removed(old_parent_id)
        if sync_ui:
            self.export_ui_state()
        return quest, to_delete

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
        from augment.fsrs import new_fsrs_card_dict

        if self.get_quest(quest_id) is None:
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
            consecutive_again=0,
            last_review_at=None,
            created_at=now_iso,
            updated_at=now_iso,
        )
        self.conn.execute(
            """
            INSERT INTO cards (
                id, quest_id, card_type, question, answer, fsrs_card_json,
                state, due_at, stability, difficulty, reps, lapses, consecutive_again,
                last_review_at, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                card.consecutive_again,
                card.last_review_at,
                card.created_at,
                card.updated_at,
            ),
        )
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

    def list_rework_cards(self, *, quest_id: str | None = None) -> list[Card]:
        """Return cards rated Again >= 2 times consecutively."""
        cards = self.list_cards(quest_id=quest_id)
        return [c for c in cards if c.consecutive_again >= 2]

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
        from augment.fsrs import apply_review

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
                reps = ?, lapses = ?, consecutive_again = ?, last_review_at = ?, updated_at = ?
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
                updated.consecutive_again,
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
    # Daily recommendation & ui_state.json export
    # ------------------------------------------------------------------
    def recommend_quest_id(self, ordered: list[tuple[Quest, int]] | None = None) -> str | None:
        """Recommend next playable quest for '今日': priority ready > active > next leaf todo."""
        items = [q for q, _ in (ordered if ordered is not None else self.list_tree_ordered())]
        playable = [q for q in items if q.kind == QuestKind.QUEST]
        for q in playable:
            if q.status == QuestStatus.READY:
                return q.id
        for q in playable:
            if q.status == QuestStatus.ACTIVE:
                return q.id
        for q in playable:
            if q.status == QuestStatus.TODO:
                return q.id
        return playable[0].id if playable else (items[0].id if items else None)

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
        rework_by_quest: dict[str, list[str]] = defaultdict(list)
        due_cards: list[Card] = []
        for card in all_cards:
            cards_by_quest[card.quest_id].append(card)
            if card.consecutive_again >= 2:
                rework_by_quest[card.quest_id].append(card.id)
            if parse_iso_utc(card.due_at) <= ts:
                due_by_quest[card.quest_id] += 1
                due_cards.append(card)

        due_cards.sort(key=lambda c: (parse_iso_utc(c.due_at), c.created_at))

        coach_agent = self.get_coach_agent()
        sessions_by_quest = self.list_quest_sessions(agent=coach_agent)

        nodes: list[UiQuestNode] = []
        status_counts: dict[QuestStatus, int] = defaultdict(int)
        rework_quests = 0
        for q, depth in tree:
            status_counts[q.status] += 1
            kids = children_map.get(q.id, [])
            rework_ids = rework_by_quest.get(q.id, [])
            if rework_ids:
                rework_quests += 1
            qdir = quest_dir(q.id, self.home)
            bound_sid = sessions_by_quest.get(q.id)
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
                    needs_rework=bool(rework_ids),
                    rework_card_ids=rework_ids,
                    study_minutes=_live_study_seconds(q, ts) // 60,
                    has_coach_session=bool(bound_sid),
                    coach_session_id=bound_sid,
                    heptabase_card_id=q.heptabase_card_id,
                    heptabase_whiteboard_id=q.heptabase_whiteboard_id,
                    quest_dir=str(qdir),
                    quest_path=str(qdir / "quest.md"),
                    notes_path=str(qdir / "notes.md"),
                    lab_dir=str(qdir / "lab"),
                    updated_at=q.updated_at,
                )
            )

        stats = UiStats(
            due_cards=len(due_cards),
            total_cards=len(all_cards),
            total_quests=len(tree),
            todo_quests=status_counts[QuestStatus.TODO],
            active_quests=status_counts[QuestStatus.ACTIVE],
            split_quests=status_counts[QuestStatus.SPLIT],
            ready_quests=status_counts[QuestStatus.READY],
            done_quests=status_counts[QuestStatus.DONE],
            parked_quests=status_counts[QuestStatus.PARKED],
            rework_quests=rework_quests,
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
                consecutive_again=c.consecutive_again,
            )
            for c in due_cards[:10]
        ]

        return UiState(
            version=2,
            updated_at=iso_utc(ts),
            augment_home=str(self.home),
            current_quest_id=self.get_current_quest_id(),
            today_recommended_quest_id=self.recommend_quest_id(tree),
            coach_agent=self.get_coach_agent(),
            stats=stats,
            quests=nodes,
            due_preview=due_preview,
        )

    def export_ui_state(self, *, now: datetime | None = None) -> Path:
        """Atomically write ui_state.json and compact learning_profile.md."""
        from augment.profile import write_learning_profile

        state = self.build_ui_state(now=now)
        target = ui_state_path(self.home)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.parent / f".{target.name}.{os.getpid()}.tmp"
        tmp.write_text(state.model_dump_json(indent=2), encoding="utf-8")
        os.replace(tmp, target)
        write_learning_profile(self.home, state, rework_cards=self.list_rework_cards())
        return target

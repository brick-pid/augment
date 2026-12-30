"""Tests for Agent-CLI parent-node recommendation (`agy`/`claude` JSON schema) and local fallback."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from augment.ai import SUGGEST_PARENT_JSON_SCHEMA, suggest_parent
from augment.db import AugmentDB
from augment.herdr.client import CommandOutput
from augment.workspace import ensure_seeded


def test_suggest_parent_via_agy_json_schema_and_invalid_id_filtering(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("AUGMENT_AI_OFFLINE", raising=False)
    captured: dict[str, Any] = {}

    def fake_runner(argv: list[str], timeout: float) -> CommandOutput:
        captured["argv"] = argv
        captured["timeout"] = timeout
        payload = {
            "conversation_id": "11111111-2222-4333-8444-555555555555",
            "status": "SUCCESS",
            "structured_output": {
                "suggested_title": "KV Cache 压缩信息损失",
                "recommendations": [
                    {"parent_id": "non-existent-id", "reason": "hallucinated"},
                    {"parent_id": "agent-loop", "reason": "聚焦 Agent Harness 压缩与上下文运行机制"},
                    {"parent_id": "context-compression", "reason": "上下文压缩的直接深入子题"},
                ],
            },
        }
        return CommandOutput(0, json.dumps(payload, ensure_ascii=False), "")

    with AugmentDB(home=tmp_path / "data") as db:
        ensure_seeded(db)
        res = suggest_parent(
            db,
            "为什么 KV Cache 压缩会丢掉远距离依赖？",
            agent="agy",
            runner=fake_runner,
        )
        assert res.source == "ai"
        assert res.model == "agy"
        argv = captured["argv"]
        assert "--output-format" in argv and "json" in argv
        assert "--json-schema" in argv
        schema_arg = argv[argv.index("--json-schema") + 1]
        assert json.loads(schema_arg) == SUGGEST_PARENT_JSON_SCHEMA
        assert "-p" in argv

        # Hallucinated ID filtered out; valid IDs preserved in order
        assert [r.parent_id for r in res.recommendations] == ["agent-loop", "context-compression"]
        assert res.recommendations[0].title == "Agent Harness 运行机制"
        assert res.suggested_title == "KV Cache 压缩信息损失"


def test_suggest_parent_via_claude_and_offline_or_error_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with AugmentDB(home=tmp_path / "data") as db:
        ensure_seeded(db)

        # 1. Offline mode (set by conftest) -> local lexical fallback
        local_res = suggest_parent(db, "为什么个人长期记忆需要把 World State 索引和原始证据分开维护？")
        assert local_res.source == "local"
        assert len(local_res.recommendations) >= 1
        top_ids = [r.parent_id for r in local_res.recommendations]
        assert "memory-rag" in top_ids or "progressive-disclosure" in top_ids or "anchor-evidence" in top_ids

        # 2. Claude CLI structured output happy path
        monkeypatch.delenv("AUGMENT_AI_OFFLINE", raising=False)
        seen_argv: list[str] = []

        def fake_claude(argv: list[str], _timeout: float) -> CommandOutput:
            seen_argv.extend(argv)
            return CommandOutput(
                0,
                json.dumps(
                    {
                        "structured_output": {
                            "suggested_title": "辩论从众偏差",
                            "recommendations": [{"parent_id": "eval-pref", "reason": "属于评测与偏差分析"}],
                        }
                    },
                    ensure_ascii=False,
                ),
                "",
            )

        claude_res = suggest_parent(db, "为什么多 Agent 辩论会产生从众偏差？", agent="claude", runner=fake_claude)
        assert claude_res.source == "ai"
        assert seen_argv[:2] == ["claude", "-p"]
        assert "--json-schema" in seen_argv
        assert claude_res.recommendations[0].parent_id == "eval-pref"

        # 3. CLI non-zero exit -> graceful fallback to local lexical match
        def failing_runner(_argv: list[str], _timeout: float) -> CommandOutput:
            return CommandOutput(1, "", "not logged in")

        err_res = suggest_parent(db, "为什么多 Agent 辩论会产生从众偏差？", agent="agy", runner=failing_runner)
        assert err_res.source == "local"
        assert err_res.fallback_reason is not None and "not logged in" in err_res.fallback_reason
        assert len(err_res.recommendations) >= 1

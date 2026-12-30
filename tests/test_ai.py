"""Tests for AI smart parent-node recommendation, key loading, model aliases, and fallback."""

from __future__ import annotations

import json
import urllib.error
from pathlib import Path
from typing import Any

import pytest

from augment.ai import (
    DEFAULT_GEMINI_MODEL,
    load_google_api_key,
    resolve_gemini_model,
    suggest_parent,
)
from augment.db import AugmentDB
from augment.workspace import ensure_seeded


def test_model_alias_resolution(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AUGMENT_GEMINI_MODEL", raising=False)
    assert resolve_gemini_model() == DEFAULT_GEMINI_MODEL == "gemini-4-helium"
    assert resolve_gemini_model("helium") == "gemini-4-helium"
    assert resolve_gemini_model("neon") == "gemini-4-neon"
    assert resolve_gemini_model("models/gemini-4-neon") == "gemini-4-neon"
    monkeypatch.setenv("AUGMENT_GEMINI_MODEL", "neon")
    assert resolve_gemini_model() == "gemini-4-neon"


def test_load_google_api_key_sources(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AUGMENT_AI_OFFLINE", raising=False)
    monkeypatch.delenv("AUGMENT_API_KEY_FILE", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)

    # Reads single-line key from AUGMENT_HOME/.key
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    (home_dir / ".key").write_text("  FAKE_KEY_12345  \n", encoding="utf-8")
    key, src = load_google_api_key(home_dir)
    assert key == "FAKE_KEY_12345"
    assert src == "home:.key"

    # Explicit key_file takes precedence
    explicit = tmp_path / "custom.key"
    explicit.write_text("EXPLICIT_KEY_999\n", encoding="utf-8")
    key2, src2 = load_google_api_key(home_dir, key_file=explicit)
    assert key2 == "EXPLICIT_KEY_999"
    assert src2 == "key_file"

    # Offline mode disables key discovery cleanly
    monkeypatch.setenv("AUGMENT_AI_OFFLINE", "1")
    assert load_google_api_key(home_dir, key_file=explicit) == (None, None)


def test_suggest_parent_ai_happy_path_and_invalid_id_filtering(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("AUGMENT_AI_OFFLINE", raising=False)
    key_file = tmp_path / "test.key"
    key_file.write_text("SECRET_TEST_KEY\n", encoding="utf-8")

    captured: dict[str, Any] = {}

    def fake_post(url: str, headers: dict[str, str], payload: dict[str, Any], timeout: float) -> dict[str, Any]:
        captured["url"] = url
        captured["headers"] = headers
        captured["payload"] = payload
        return {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "text": json.dumps(
                                    {
                                        "recommendations": [
                                            {"parent_id": "non-existent-id", "reason": "hallucinated"},
                                            {"parent_id": "agent-loop", "reason": "聚焦 Agent Harness 压缩与上下文运行机制"},
                                            {"parent_id": "context-compression", "reason": "上下文压缩的直接深入子题"},
                                        ],
                                        "suggested_title": "KV Cache 压缩信息损失",
                                    },
                                    ensure_ascii=False,
                                )
                            }
                        ]
                    }
                }
            ]
        }

    with AugmentDB(home=tmp_path / "data") as db:
        ensure_seeded(db)
        res = suggest_parent(
            db,
            "为什么 KV Cache 压缩会丢掉远距离依赖？",
            model="neon",
            key_file=key_file,
            http_post=fake_post,
        )
        assert res.source == "ai"
        assert res.model == "gemini-4-neon"
        assert "models/gemini-4-neon:generateContent" in captured["url"]
        # Key must be sent in header, NEVER in URL query string
        assert "SECRET_TEST_KEY" not in captured["url"]
        assert captured["headers"]["x-goog-api-key"] == "SECRET_TEST_KEY"
        assert captured["payload"]["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "LOW"}

        # Hallucinated ID filtered out; valid IDs preserved in order
        assert [r.parent_id for r in res.recommendations] == ["agent-loop", "context-compression"]
        assert res.recommendations[0].title == "Agent Harness 运行机制"
        assert res.suggested_title == "KV Cache 压缩信息损失"


def test_suggest_parent_offline_and_http_error_fallback(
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

        # 2. HTTP error -> graceful fallback without leaking API key
        monkeypatch.delenv("AUGMENT_AI_OFFLINE", raising=False)
        key_file = tmp_path / "test.key"
        key_file.write_text("TOP_SECRET_KEY_XYZ\n", encoding="utf-8")

        def failing_post(url: str, headers: dict[str, str], payload: dict[str, Any], timeout: float) -> dict[str, Any]:
            raise RuntimeError("boom TOP_SECRET_KEY_XYZ failed")

        err_res = suggest_parent(db, "为什么多 Agent 辩论会产生从众偏差？", key_file=key_file, http_post=failing_post)
        assert err_res.source == "local"
        assert err_res.fallback_reason is not None
        assert "TOP_SECRET_KEY_XYZ" not in err_res.fallback_reason
        assert len(err_res.recommendations) >= 1

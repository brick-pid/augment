"""Smart parent-node recommendation via the configured Coach Agent CLI (with offline lexical fallback).

Reuses the user's existing Coach CLI login (e.g. `agy --output-format json --json-schema`),
eliminating standalone REST clients and API key management.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from typing import Any, Callable

from pydantic import BaseModel, Field

from augment.coach import normalize_agent_name
from augment.db import AugmentDB
from augment.herdr.client import CommandOutput
from augment.models import Quest, QuestKind
from augment.platform import agy_binary

DEFAULT_TIMEOUT_SECONDS = 25.0

SUGGEST_PARENT_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "suggested_title": {"type": "string"},
        "recommendations": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "parent_id": {"type": "string"},
                    "reason": {"type": "string"},
                },
                "required": ["parent_id", "reason"],
            },
            "minItems": 1,
            "maxItems": 3,
        },
    },
    "required": ["suggested_title", "recommendations"],
}


class ParentRecommendation(BaseModel):
    parent_id: str
    title: str
    kind: str
    reason: str


class ParentSuggestionResult(BaseModel):
    ok: bool = True
    source: str  # "ai" | "local"
    model: str | None = None
    suggested_title: str = ""
    recommendations: list[ParentRecommendation] = Field(default_factory=list)
    fallback_reason: str | None = None


CliRunnerFn = Callable[[list[str], float], CommandOutput]


def _default_cli_runner(argv: list[str], timeout: float) -> CommandOutput:
    proc = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)
    return CommandOutput(returncode=proc.returncode, stdout=proc.stdout, stderr=proc.stderr)


def _tokenize(text: str) -> set[str]:
    lower = text.lower()
    tokens: set[str] = set(re.findall(r"[a-z0-9][a-z0-9_-]*", lower))
    for run in re.findall(r"[\u4e00-\u9fff]+", lower):
        if len(run) == 1:
            tokens.add(run)
        else:
            for i in range(len(run) - 1):
                tokens.add(run[i : i + 2])
    return tokens


def _local_suggest_parents(
    question: str,
    candidates: list[Quest],
    *,
    fallback_reason: str | None = None,
    max_results: int = 3,
) -> ParentSuggestionResult:
    """Fast offline lexical fallback when Agent CLI is unavailable or offline."""
    q_tokens = _tokenize(question)
    scored: list[tuple[float, Quest]] = []

    for node in candidates:
        title_tokens = _tokenize(f"{node.title} {node.id}")
        body_tokens = _tokenize(node.question)
        score = len(q_tokens & title_tokens) * 3.0 + len(q_tokens & body_tokens)
        if node.kind == QuestKind.DOMAIN and score > 0:
            score += 1.5
        elif node.kind == QuestKind.GOAL:
            score *= 0.4
        scored.append((score, node))

    scored.sort(key=lambda item: (-item[0], 0 if item[1].kind == QuestKind.DOMAIN else 1, item[1].order_index))

    recs: list[ParentRecommendation] = []
    for score, node in scored:
        if score <= 0 and recs:
            break
        reason = (
            f"与「{node.title}」关键词主题高度相关"
            if score > 0
            else ("未命中具体子域，默认挂接在长期目标下" if node.kind == QuestKind.GOAL else f"可作为「{node.title}」下的扩展课题")
        )
        recs.append(ParentRecommendation(parent_id=node.id, title=node.title, kind=node.kind.value, reason=reason))
        if len(recs) >= max_results:
            break

    if not recs and candidates:
        first = next((c for c in candidates if c.id == "root"), candidates[0])
        recs.append(ParentRecommendation(parent_id=first.id, title=first.title, kind=first.kind.value, reason="默认挂接在根目标下"))

    return ParentSuggestionResult(
        ok=True,
        source="local",
        model=None,
        suggested_title=question.strip()[:24],
        recommendations=recs,
        fallback_reason=fallback_reason,
    )


def _build_prompt(question: str, ordered: list[tuple[Quest, int]]) -> str:
    lines = [
        f"{'  ' * depth}- id=`{quest.id}` | kind={quest.kind.value} | title={quest.title} | question={quest.question.replace(chr(10), ' ')[:90]}"
        for quest, depth in ordered
    ]
    return (
        "你是 Augment 学习树的课题分类助手。根据下面现有课题树，为用户新课题推荐 1–3 个最匹配的父节点（从高到低排序）。\n"
        "规则：优先推荐能力域（kind=domain），若是已有课题的深入子问题也可推荐该课题；仅当全新方向时才推荐长期目标（kind=goal）；"
        "parent_id 必须是树中真实存在的 id；每条 reason 用一句简明中文（≤28字）；suggested_title ≤20字。\n\n"
        f"现有课题树：\n{chr(10).join(lines)}\n\n"
        f"用户新课题：\n{question.strip()}"
    )


def _build_agent_suggest_argv(
    agent: str,
    prompt: str,
    *,
    model: str | None = None,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> list[str] | None:
    schema_json = json.dumps(SUGGEST_PARENT_JSON_SCHEMA, ensure_ascii=False, separators=(",", ":"))
    chosen = normalize_agent_name(agent)
    if chosen == "agy":
        argv = [
            agy_binary(),
            "--output-format",
            "json",
            "--json-schema",
            schema_json,
            "--effort",
            "low",
            "--disable-slash-commands",
            "--print-timeout",
            f"{max(5, int(timeout))}s",
        ]
        if model:
            argv.extend(["--model", model])
        argv.extend(["-p", prompt])
        return argv
    if chosen == "claude":
        argv = ["claude", "-p", prompt, "--output-format", "json", "--json-schema", schema_json]
        if model:
            argv.extend(["--model", model])
        return argv
    if chosen == "gemini":
        return ["gemini", "-p", prompt, "--output-format", "json"]
    return None


def _strip_json_fences(raw: str) -> str:
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    return text.strip()


def _parse_agent_payload(stdout: str) -> dict[str, Any]:
    data = json.loads(_strip_json_fences(stdout))
    if not isinstance(data, dict):
        raise ValueError("Agent 输出不是 JSON 对象")
    for key in ("structured_output", "result", "response"):
        val = data.get(key)
        if isinstance(val, dict):
            return val
        if isinstance(val, str) and val.strip():
            try:
                parsed = json.loads(_strip_json_fences(val))
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError:
                pass
    return data


def suggest_parent(
    db: AugmentDB,
    question: str,
    *,
    agent: str | None = None,
    model: str | None = None,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    runner: CliRunnerFn = _default_cli_runner,
) -> ParentSuggestionResult:
    """Recommend 1–3 best parent nodes via Coach Agent CLI structured output (with local fallback)."""
    clean_q = question.strip()
    if not clean_q:
        raise ValueError("课题问题不能为空。")

    ordered = db.list_tree_ordered()
    candidates = [q for q, _ in ordered]
    if not candidates:
        return ParentSuggestionResult(ok=True, source="local", suggested_title=clean_q[:24], recommendations=[])

    if os.environ.get("AUGMENT_AI_OFFLINE") == "1":
        return _local_suggest_parents(clean_q, candidates, fallback_reason="离线模式，已使用本地匹配")

    chosen_agent = normalize_agent_name(agent or db.get_coach_agent())
    argv = _build_agent_suggest_argv(chosen_agent, _build_prompt(clean_q, ordered), model=model, timeout=timeout)
    if argv is None:
        return _local_suggest_parents(clean_q, candidates, fallback_reason=f"Agent {chosen_agent} 暂不支持单次结构化推荐，已使用本地匹配")

    if runner is _default_cli_runner and not (os.path.isfile(argv[0]) or shutil.which(argv[0])):
        return _local_suggest_parents(clean_q, candidates, fallback_reason=f"未检测到 {chosen_agent} CLI，已使用本地匹配")

    try:
        out = runner(argv, timeout + 5.0)
        if out.returncode != 0 or not out.stdout.strip():
            detail = (out.stderr or out.stdout or f"exit {out.returncode}").strip()[:100]
            return _local_suggest_parents(clean_q, candidates, fallback_reason=f"{chosen_agent} 推荐失败（{detail}），已回退本地匹配")
        parsed = _parse_agent_payload(out.stdout)
    except Exception as exc:
        return _local_suggest_parents(clean_q, candidates, fallback_reason=f"AI 推荐暂不可用（{str(exc)[:100]}），已回退本地匹配")

    by_id = {q.id: q for q in candidates}
    recs: list[ParentRecommendation] = []
    seen: set[str] = set()
    for item in parsed.get("recommendations") or []:
        if not isinstance(item, dict):
            continue
        pid = str(item.get("parent_id") or "").strip()
        if not pid or pid not in by_id or pid in seen:
            continue
        seen.add(pid)
        node = by_id[pid]
        reason = str(item.get("reason") or "").strip()[:48] or f"主题归属「{node.title}」"
        recs.append(ParentRecommendation(parent_id=node.id, title=node.title, kind=node.kind.value, reason=reason))
        if len(recs) >= 3:
            break

    if not recs:
        return _local_suggest_parents(clean_q, candidates, fallback_reason="AI 未返回有效父节点，已回退本地匹配")

    suggested_title = str(parsed.get("suggested_title") or "").strip()[:32]
    return ParentSuggestionResult(
        ok=True,
        source="ai",
        model=model or chosen_agent,
        suggested_title=suggested_title or clean_q[:24],
        recommendations=recs,
    )

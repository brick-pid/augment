"""Smart AI parent-node recommendation for new Augment quests (Gemini 4 Helium / Neon)."""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

from pydantic import BaseModel, Field

from augment.db import AugmentDB
from augment.models import Quest, QuestKind
from augment.paths import _dev_checkout_root, augment_home

DEFAULT_GEMINI_MODEL = "gemini-4-helium"
DEFAULT_GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
DEFAULT_TIMEOUT_SECONDS = 15.0

MODEL_ALIASES: dict[str, str] = {
    "helium": "gemini-4-helium",
    "neon": "gemini-4-neon",
    "carbon": "gemini-4-carbon",
    "hydrogen": "gemini-4-hydrogen",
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


HttpPostFn = Callable[[str, dict[str, str], dict[str, Any], float], dict[str, Any]]


def resolve_gemini_model(model: str | None = None) -> str:
    raw = (model or os.environ.get("AUGMENT_GEMINI_MODEL") or DEFAULT_GEMINI_MODEL).strip()
    if not raw:
        return DEFAULT_GEMINI_MODEL
    lower = raw.lower()
    if lower in MODEL_ALIASES:
        return MODEL_ALIASES[lower]
    if raw.startswith("models/"):
        return raw.split("/", 1)[1]
    return raw


def _read_first_line(path: Path) -> str | None:
    try:
        if not path.is_file():
            return None
        for line in path.read_text(encoding="utf-8").splitlines():
            clean = line.strip()
            if clean:
                return clean
    except OSError:
        return None
    return None


def load_google_api_key(
    home: Path | None = None,
    *,
    key_file: Path | None = None,
) -> tuple[str | None, str | None]:
    """Load a Google Gemini API key from explicit file, env vars, AUGMENT_HOME/.key, or local .key.

    Never raises and never exposes the raw key in source labels.
    """
    if os.environ.get("AUGMENT_AI_OFFLINE") == "1":
        return None, None

    if key_file is not None:
        val = _read_first_line(key_file.expanduser())
        if val:
            return val, "key_file"

    env_file = os.environ.get("AUGMENT_API_KEY_FILE")
    if env_file:
        val = _read_first_line(Path(env_file).expanduser())
        if val:
            return val, "env_file"

    for env_name in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
        val = (os.environ.get(env_name) or "").strip()
        if val:
            return val, f"env:{env_name}"

    data_dir = (home or augment_home()).resolve()
    for name in (".key", "gemini.key"):
        val = _read_first_line(data_dir / name)
        if val:
            return val, f"home:{name}"

    dev_root = _dev_checkout_root()
    if dev_root is not None:
        val = _read_first_line(dev_root / ".key")
        if val:
            return val, "workspace:.key"

    val = _read_first_line(Path.cwd() / ".key")
    if val:
        return val, "cwd:.key"

    return None, None


def _default_http_post(
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
    timeout: float,
) -> dict[str, Any]:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _tokenize(text: str) -> set[str]:
    lower = text.lower()
    tokens: set[str] = set(re.findall(r"[a-z0-9][a-z0-9_-]*", lower))
    cjk_runs = re.findall(r"[\u4e00-\u9fff]+", lower)
    for run in cjk_runs:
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
    """Fast offline lexical fallback when no API key is configured or network is unavailable."""
    q_tokens = _tokenize(question)
    scored: list[tuple[float, Quest]] = []

    for node in candidates:
        title_tokens = _tokenize(f"{node.title} {node.id}")
        body_tokens = _tokenize(node.question)
        overlap_title = len(q_tokens & title_tokens)
        overlap_body = len(q_tokens & body_tokens)
        score = overlap_title * 3.0 + overlap_body * 1.0
        # Prefer capability domains as clean default parents when scores are close.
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
        if score > 0:
            reason = f"与「{node.title}」关键词主题高度相关"
        elif node.kind == QuestKind.GOAL:
            reason = "未命中具体子域，默认挂接在长期目标下"
        else:
            reason = f"可作为「{node.title}」下的扩展课题"
        recs.append(
            ParentRecommendation(
                parent_id=node.id,
                title=node.title,
                kind=node.kind.value,
                reason=reason,
            )
        )
        if len(recs) >= max_results:
            break

    if not recs and candidates:
        first = next((c for c in candidates if c.id == "root"), candidates[0])
        recs.append(
            ParentRecommendation(
                parent_id=first.id,
                title=first.title,
                kind=first.kind.value,
                reason="默认挂接在根目标下",
            )
        )

    return ParentSuggestionResult(
        ok=True,
        source="local",
        model=None,
        suggested_title=question.strip()[:24],
        recommendations=recs,
        fallback_reason=fallback_reason,
    )


def _build_prompt(question: str, ordered: list[tuple[Quest, int]]) -> str:
    lines: list[str] = []
    for quest, depth in ordered:
        indent = "  " * depth
        q_brief = quest.question.replace("\n", " ")[:90]
        lines.append(f"{indent}- id=`{quest.id}` | kind={quest.kind.value} | title={quest.title} | question={q_brief}")
    tree_text = "\n".join(lines)
    return (
        "你是 Augment 算法思想练功房的课题分类助手。\n"
        "用户正准备添加一个新课题，请你根据下面的现有课题树，推荐最适合挂载的 1 到 3 个父节点（按匹配度从高到低排序）。\n\n"
        "规则：\n"
        "1. 优先推荐最贴合的能力域（kind=domain）；如果新问题明显是某个已有具体课题（kind=quest）的深入延伸或子问题，也可以推荐该具体课题。\n"
        "2. 只有当问题跨越所有现有能力域或属于全新方向时，才推荐根目标（kind=goal）。\n"
        "3. `parent_id` 必须严格使用课题树中真实存在的 id。\n"
        "4. 每条 `reason` 用一句简明中文说明理由（不超过 28 字）。\n"
        "5. 同时给出一个简洁标题 `suggested_title`（不超过 20 字）。\n"
        '6. 只输出合法 JSON，格式：{"recommendations": [{"parent_id": "...", "reason": "..."}], "suggested_title": "..."}\n\n'
        f"现有课题树：\n{tree_text}\n\n"
        f"用户新课题：\n{question.strip()}"
    )


def _extract_response_text(response_json: dict[str, Any]) -> str:
    candidates = response_json.get("candidates") or []
    if not candidates:
        raise ValueError("模型未返回候选结果")
    parts = (candidates[0].get("content") or {}).get("parts") or []
    texts = [str(p.get("text") or "") for p in parts if isinstance(p, dict) and p.get("text")]
    raw = "\n".join(texts).strip()
    if not raw:
        raise ValueError("模型返回内容为空")
    # Strip optional markdown json fences if a model wraps output.
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*", "", raw)
        raw = re.sub(r"\s*```$", "", raw)
    return raw.strip()


def suggest_parent(
    db: AugmentDB,
    question: str,
    *,
    model: str | None = None,
    key_file: Path | None = None,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    http_post: HttpPostFn = _default_http_post,
) -> ParentSuggestionResult:
    """Recommend 1–3 best parent nodes for a new quest using Gemini 4 Helium/Neon (with local fallback)."""
    clean_q = question.strip()
    if not clean_q:
        raise ValueError("课题问题不能为空。")

    ordered = db.list_tree_ordered()
    candidates = [q for q, _ in ordered]
    if not candidates:
        return ParentSuggestionResult(ok=True, source="local", suggested_title=clean_q[:24], recommendations=[])

    by_id = {q.id: q for q in candidates}
    api_key, _source = load_google_api_key(db.home, key_file=key_file)
    if not api_key:
        return _local_suggest_parents(clean_q, candidates, fallback_reason="未配置 Google API Key，已使用本地匹配")

    chosen_model = resolve_gemini_model(model)
    base_url = (os.environ.get("AUGMENT_GEMINI_BASE_URL") or DEFAULT_GEMINI_BASE_URL).rstrip("/")
    url = f"{base_url}/models/{chosen_model}:generateContent"

    gen_config: dict[str, Any] = {
        "responseMimeType": "application/json",
        "temperature": 0.1,
    }
    if chosen_model.startswith("gemini-4-") or chosen_model.startswith("gemini-3"):
        gen_config["thinkingConfig"] = {"thinkingLevel": "LOW"}

    payload: dict[str, Any] = {
        "contents": [{"role": "user", "parts": [{"text": _build_prompt(clean_q, ordered)}]}],
        "generationConfig": gen_config,
    }
    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": api_key,
    }

    try:
        resp_json = http_post(url, headers, payload, timeout)
        raw_text = _extract_response_text(resp_json)
        parsed = json.loads(raw_text)
    except urllib.error.HTTPError as exc:
        reason = f"Gemini API 返回 HTTP {exc.code}，已回退本地匹配"
        return _local_suggest_parents(clean_q, candidates, fallback_reason=reason)
    except Exception as exc:
        # Sanitize in case exception string ever echoed sensitive data.
        msg = str(exc).replace(api_key, "***")[:100]
        return _local_suggest_parents(clean_q, candidates, fallback_reason=f"AI 推荐暂不可用（{msg}），已回退本地匹配")

    raw_recs = parsed.get("recommendations") if isinstance(parsed, dict) else None
    recs: list[ParentRecommendation] = []
    seen: set[str] = set()
    if isinstance(raw_recs, list):
        for item in raw_recs:
            if not isinstance(item, dict):
                continue
            pid = str(item.get("parent_id") or "").strip()
            if not pid or pid not in by_id or pid in seen:
                continue
            seen.add(pid)
            node = by_id[pid]
            reason = str(item.get("reason") or "").strip()[:48] or f"主题归属「{node.title}」"
            recs.append(
                ParentRecommendation(
                    parent_id=node.id,
                    title=node.title,
                    kind=node.kind.value,
                    reason=reason,
                )
            )
            if len(recs) >= 3:
                break

    if not recs:
        return _local_suggest_parents(clean_q, candidates, fallback_reason="AI 未返回有效父节点，已回退本地匹配")

    suggested_title = str(parsed.get("suggested_title") or "").strip()[:32] if isinstance(parsed, dict) else ""
    return ParentSuggestionResult(
        ok=True,
        source="ai",
        model=chosen_model,
        suggested_title=suggested_title or clean_q[:24],
        recommendations=recs,
    )

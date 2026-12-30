"""Compact Markdown learning profile automatically synced for external Personal Agents."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Sequence

from augment.models import Card, QuestStatus, UiQuestNode, UiState
from augment.paths import bridge_skill_path, learning_profile_path, read_bridge_skill_text

_MARKDOWN_HEADING_RE = re.compile(r"^#+\s*")
_STATUS_ICON: dict[str, str] = {
    QuestStatus.TODO.value: "○",
    QuestStatus.ACTIVE.value: "●",
    QuestStatus.SPLIT.value: "◇",
    QuestStatus.READY.value: "★",
    QuestStatus.DONE.value: "✓",
    QuestStatus.PARKED.value: "◌",
}


def _concise_summary(text: str, max_chars: int = 120) -> str:
    """Collapse a multi-line conclusion into a crisp single-line digest for Agent prompts."""
    parts: list[str] = []
    for raw in (text or "").splitlines():
        line = _MARKDOWN_HEADING_RE.sub("", raw.strip()).lstrip("-*• ").strip()
        line = line.replace("**", "").strip()
        if not line:
            continue
        parts.append(line)
        if sum(len(p) for p in parts) >= max_chars:
            break
    joined = "；".join(parts)
    if len(joined) > max_chars:
        return joined[: max_chars - 1].rstrip() + "…"
    return joined


def render_learning_profile(
    state: UiState,
    *,
    rework_cards: Sequence[Card] = (),
) -> str:
    """Render a compact (~2-3 KB) Markdown learning digest for Muse, Gemini, Claude, etc."""
    st = state.stats
    quests = state.quests
    by_id: dict[str, UiQuestNode] = {q.id: q for q in quests}

    active_nodes = [q for q in quests if q.status == QuestStatus.ACTIVE.value and q.kind == "quest"]
    ready_nodes = [q for q in quests if q.status == QuestStatus.READY.value]
    done_nodes = [q for q in quests if q.status == QuestStatus.DONE.value and q.kind == "quest"]

    lines: list[str] = [
        "# Augment Learning Profile",
        "",
        (
            f"> 自动同步于 `{state.updated_at}` · 共 {st.total_quests} 个节点"
            f"（已通关 {st.done_quests} / 学习中 {st.active_quests} / 待合并 {st.ready_quests} / 未开始 {st.todo_quests}）"
            f" · 复习卡片 {st.total_cards} 张（当前到期 {st.due_cards}）"
        ),
        "> 供外部 Personal Agent（Muse / Gemini / Antigravity / Claude / Codex）低成本读取学习前沿与盲区，结合日常上下文推荐不重复、高价值的新课题。",
        "",
        "## 1. 当前学习中",
        "",
    ]

    if active_nodes:
        for q in active_nodes:
            parent_label = f"`{q.parent_id}`" if q.parent_id else "root"
            lines.append(f"- `{q.id}` **{q.title}**（所属：{parent_label}）")
            lines.append(f"  - 核心问题：{q.question}")
    else:
        lines.append("- （当前无进行中课题）")

    lines.extend(["", "## 2. 需回炉补强（连续重来 ≥ 2 次的薄弱点）", ""])
    if rework_cards:
        for c in rework_cards:
            q = by_id.get(c.quest_id)
            q_label = f"`{c.quest_id}` {q.title}" if q else f"`{c.quest_id}`"
            lines.append(f"- {q_label}：卡片 `{c.id}`（连续重来 {c.consecutive_again} 次）— {c.question}")
    else:
        lines.append("- （暂无需回炉卡片）")

    if ready_nodes:
        lines.extend(["", "## 3. 待合并父课题", ""])
        for q in ready_nodes:
            lines.append(f"- `{q.id}` **{q.title}**（子题 {q.children_done}/{q.children_total} 已全部通关，待归纳合并）")

    lines.extend(["", "## 4. 已掌握（勿重复推基础概念，可推更深层进阶追问）", ""])
    if done_nodes:
        for q in done_nodes:
            hb_tag = " · Heptabase 已同步" if q.heptabase_card_id else ""
            lines.append(f"- `{q.id}` **{q.title}**（所属：`{q.parent_id or 'root'}`{hb_tag}）")
            digest = _concise_summary(q.conclusion)
            if digest:
                lines.append(f"  - 结论摘要：{digest}")
    else:
        lines.append("- （尚未通关课题）")

    lines.extend(["", "## 5. 能力域与课题目录（推荐前先查重）", ""])
    children_map: dict[str | None, list[UiQuestNode]] = {}
    for q in quests:
        children_map.setdefault(q.parent_id, []).append(q)

    domains = [q for q in quests if q.kind == "domain"]
    if domains:
        for dom in domains:
            lines.append(f"### `{dom.id}` {dom.title}（{dom.children_done}/{dom.children_total}）")
            for child in children_map.get(dom.id, []):
                icon = _STATUS_ICON.get(child.status, "○")
                lines.append(f"- [{icon}] `{child.id}` {child.title}")
            lines.append("")
        # Also include any non-domain direct children of goals (if user added directly under root/goal).
        goal_ids = {q.id for q in quests if q.kind == "goal"}
        loose = [q for q in quests if q.kind == "quest" and (q.parent_id in goal_ids or q.parent_id is None)]
        if loose:
            lines.append("### 其它顶层课题")
            for q in loose:
                icon = _STATUS_ICON.get(q.status, "○")
                lines.append(f"- [{icon}] `{q.id}` {q.title}")
            lines.append("")
    else:
        for q in quests:
            icon = _STATUS_ICON.get(q.status, "○")
            indent = "  " * min(q.depth, 4)
            lines.append(f"{indent}- [{icon}] `{q.id}` {q.title}")
        lines.append("")

    lines.extend(
        [
            "## 6. 外部 Agent 原子 CRUD 接口（正交无重叠，写入后 Herdr 实时刷新）",
            "",
            "- **原则**：不要直接编辑 `augment.db`、`ui_state.json` 或本文件；写操作前先在对话中向用户说明方案并确认。",
            "- **查 (`get`)**：`augment _api get [id]`（不传 ID 查整棵树，传 ID 查单节点上下文/子题/卡片；笔记见 `quests/<id>/notes.md`）",
            "- **增 (`create`)**：`augment _api create \"<标题>\" --kind quest|domain|goal [--question \"<核心问题>\"] [--parent <id>|auto|none] [--ref \"标题::URL\"] [--order N]`",
            "- **改/移 (`update`)**：`augment _api update <id> [--title \"...\"] [--question \"...\"] [--parent <new_parent>|none] [--kind quest|domain|goal] [--order N] [--ref \"标题::URL\"] [--replace-refs]`",
            "- **删 (`delete`)**：`augment _api delete <id> [--recursive]`（保留本地 `notes.md` 不物理删盘）",
            "",
        ]
    )
    return "\n".join(lines)


def sync_bridge_skill(home: Path) -> Path | None:
    """Keep SKILL.md synced right beside learning_profile.md inside the Augment data directory."""
    content = read_bridge_skill_text()
    if not content:
        return None
    target = bridge_skill_path(home)
    try:
        if target.is_file() and target.read_text(encoding="utf-8") == content:
            return target
    except OSError:
        pass
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.parent / f".{target.name}.{os.getpid()}.tmp"
    tmp.write_text(content, encoding="utf-8")
    os.replace(tmp, target)
    return target


def write_learning_profile(
    home: Path,
    state: UiState,
    *,
    rework_cards: Sequence[Card] = (),
) -> Path:
    """Atomically write learning_profile.md and sync SKILL.md beside ui_state.json."""
    target = learning_profile_path(home)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.parent / f".{target.name}.{os.getpid()}.tmp"
    tmp.write_text(render_learning_profile(state, rework_cards=rework_cards), encoding="utf-8")
    os.replace(tmp, target)
    sync_bridge_skill(home)
    return target

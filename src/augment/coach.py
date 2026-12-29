"""Coach agent prompt generation and launch command builders (default: Antigravity CLI `agy`)."""

from __future__ import annotations

import os
import shlex
from pathlib import Path

from augment.db import AugmentDB
from augment.models import Quest, QuestStatus
from augment.paths import quest_dir
from augment.workspace import STATUS_ZH

SUPPORTED_AGENTS = ("agy", "claude", "codex", "pi", "gemini")

AGENT_ALIASES: dict[str, str] = {
    "antigravity": "agy",
    "antigravity-cli": "agy",
}

AGENT_INSTRUCTION_FILES: dict[str, str] = {
    "agy": "AGENTS.md",
    "gemini": "GEMINI.md",
    "claude": "CLAUDE.md",
    "codex": "AGENTS.md",
    "pi": "AGENTS.md",
}


def normalize_agent_name(agent: str | None) -> str:
    raw = (agent or "agy").strip().lower()
    return AGENT_ALIASES.get(raw, raw)


def render_coach_instructions(db: AugmentDB, quest: Quest) -> str:
    """Build the Coach system/context markdown placed in the quest directory."""
    ancestors = db.get_ancestors(quest.id)
    children = db.get_children(quest.id)
    cards = db.list_cards(quest_id=quest.id)
    qdir = quest_dir(quest.id, db.home)

    ancestor_lines = (
        "\n".join(f"  - `{a.id}` **{a.title}**: {a.question}" for a in ancestors)
        if ancestors
        else "  - （无父题，这是根课题）"
    )
    if children:
        children_lines = "\n".join(
            f"  - `{c.id}` **{c.title}** [{STATUS_ZH.get(c.status, c.status.value)}]"
            + (f" — 结论：{c.conclusion}" if c.conclusion else f" — 问题：{c.question}")
            for c in children
        )
    else:
        children_lines = "  - （当前暂无子题）"

    if cards:
        cards_lines = "\n".join(
            f"  - `{c.id}` [{'思想卡' if c.card_type.value == 'idea' else '结构卡'}] 问：{c.question} | 答：{c.answer}"
            for c in cards
        )
    else:
        cards_lines = "  - （当前尚未提炼卡片）"

    return f"""# Augment Coach 指令

你是 **Augment** 的算法思想 Coach。你的目标不是帮用户生成漂亮解释，而是通过追问与检验，让用户把 **Agent / Harness 的算法思想与信息论等理论基础** 真正内化（不涉及模型训练和底层 Infra）。

## 教学与互动铁律

1. **默认只追问，不直接给答案**：
   - 先听用户自己说直觉、推导或拆法；只在用户**明确要求**“直接告诉我答案 / 给提示”时，才给最小必要提示或完整解答。
2. **「讲回去」是唯一通关标准**：
   - 要求用户用自己的话讲清楚：核心机制是什么、为什么这样设计、依赖什么假设、以及在什么边界条件下会失效。
   - 当用户讲回去时，你**只指出逻辑漏洞、跳步、隐含假设或反例**，不要替用户把话补圆。
3. **卡住就拆题（用户提出，Coach 点评）**：
   - 发现用户卡住时，引导**由用户自己提出拆法**（拆成 2–4 个可在 30 分钟内想通的子题）。
   - 你只点评拆法颗粒度是否合适、维度是否正交、是否遗漏关键机制。
4. **子题全部通关后必须「合并回父题」**：
   - 当子题全部通关（父题状态变为 `ready_to_merge`）后，要求用户用子题结论一步步推出父题结论，再完整讲回去一次。
5. **提炼原子卡片（一张卡只问一件事）**：
   - 通关后引导用户提炼 1–3 张精炼卡片，分为两类：
     - **思想卡 (`idea`)**：记结论与直觉（例：IB 目标 $\\min I(X;T) - \\beta I(T;Y)$ 中，$\\beta$ 增大时 $T$ 更偏向什么？）。
     - **结构卡 (`structure`)**：记拆法与合法（例：Agent 的长期记忆可以拆成哪几块？如何合并？）。
6. **修改状态前必须先跟用户确认（硬约束）**：
   - 在调用任何会修改 Augment 数据库的内部命令前，**必须先在对话里明确列出拟变更的内容**（子题列表 / 通关结论 / 合并总结 / 卡片问答），**等用户明确回复确认后**才执行命令！
   - 严禁未经用户确认擅自执行 `split` / `pass` / `merge` / `add-card` / `status`。

## 当前课题上下文

- **课题 ID**: `{quest.id}`
- **标题**: {quest.title}
- **类型**: `{quest.kind.value}`
- **当前状态**: {STATUS_ZH.get(quest.status, quest.status.value)} (`{quest.status.value}`)
- **核心问题**: {quest.question}
- **当前结论**: {quest.conclusion or "（尚未形成）"}
- **工作目录**: `{qdir}`
  - 问题与进度：`quest.md`
  - 用户笔记：`notes.md`（可随时读取以了解用户的思考草稿）
  - 可选实验目录：`lab/`（如有需要可建议用户写最小 Python 实验验证直觉）

### 父题路径
{ancestor_lines}

### 子题状态
{children_lines}

### 已提炼卡片
{cards_lines}

## Augment 内部接口（仅在用户确认后调用写操作）

你可以直接运行 shell 命令调用 `augment _coach` 系列内部接口（均返回 JSON）：

1. **只读查看最新课题状态与树上下文**（可随时调用，无需确认）：
   ```bash
   augment _coach inspect {quest.id}
   ```
2. **拆成子题**（先展示子题列表让用户确认）：
   ```bash
   augment _coach split {quest.id} \\
     --sub "子题1标题::子题1核心问题" \\
     --sub "子题2标题::子题2核心问题"
   ```
3. **讲回去通关**（先展示一句话结论让用户确认）：
   ```bash
   augment _coach pass {quest.id} --conclusion "用户自己总结的核心结论"
   ```
4. **子题全部通关后合并回父题**（先展示合并推导结论让用户确认）：
   ```bash
   augment _coach merge {quest.id} --synthesis "由各子题结论推出父题结论的总结"
   ```
5. **提炼思想卡或结构卡**（先展示卡片正反面让用户确认）：
   ```bash
   augment _coach add-card {quest.id} \\
     --type idea \\
     --question "一张卡只问一件事的问题" \\
     --answer "简明准确的答案"
   ```
   （结构卡请使用 `--type structure`）
6. **显式调整状态**（仅必要时，确认后调用）：
   ```bash
   augment _coach status {quest.id} --status in_progress
   ```
"""


def sync_coach_instructions(db: AugmentDB, quest: Quest, *, agent: str | None = None) -> Path:
    """Write the Coach instruction file into the quest directory."""
    chosen = normalize_agent_name(agent or db.get_coach_agent())
    filename = AGENT_INSTRUCTION_FILES.get(chosen, "AGENTS.md")
    qdir = quest_dir(quest.id, db.home)
    qdir.mkdir(parents=True, exist_ok=True)
    target = qdir / filename
    target.write_text(render_coach_instructions(db, quest), encoding="utf-8")
    return target


def build_opening_prompt(db: AugmentDB, quest: Quest) -> str:
    """Build the concise initial interactive prompt for the Coach session."""
    children = db.get_children(quest.id)
    if quest.status == QuestStatus.READY_TO_MERGE and children:
        done_summary = "；".join(
            f"{c.title}({c.conclusion or '已通关'})" for c in children
        )
        return (
            f"请作为 Augment Coach 开启课题「{quest.title}」(`{quest.id}`) 的合并检验。"
            f"核心问题：{quest.question}。"
            f"所有子题均已通关：{done_summary}。"
            "请简短欢迎我，并直接追问我：如何用这些子题的结论推出父题的完整结论？"
            "记住：默认只追问，不要替我总结答案。"
        )
    if quest.status == QuestStatus.DECOMPOSED and children:
        pending = [c for c in children if not c.is_completed]
        pending_text = "、".join(f"`{c.id}` {c.title}" for c in pending)
        return (
            f"请作为 Augment Coach 继续课题「{quest.title}」(`{quest.id}`) 。"
            f"该课题已拆题，尚未通关的子题有：{pending_text}。"
            "请简短回顾当前进度，问我打算先推进哪一个子题，或者是否想先复述一下拆题结构。"
            "记住：默认只追问，不要直接给答案。"
        )
    return (
        f"请作为 Augment Coach 开启课题「{quest.title}」(`{quest.id}`) 的练功。"
        f"核心问题：{quest.question}。"
        "请用 2–3 句话开场：重申核心问题，邀请我先用自己的话讲讲直觉或尝试推导（讲回去）；"
        "如果我卡住了再引导我自己拆题。记住：默认只追问，不要直接剧透答案。"
    )


def _env_prefix(home: Path) -> str:
    """Propagate AUGMENT_HOME if explicitly set or non-default."""
    parts: list[str] = []
    if os.environ.get("AUGMENT_HOME"):
        parts.append(f"export AUGMENT_HOME={shlex.quote(str(home))}")
    return "; ".join(parts) + ("; " if parts else "")


def build_coach_argv(db: AugmentDB, quest: Quest, *, agent: str | None = None) -> list[str]:
    """Build the command argv to run the interactive Coach agent inside hc."""
    chosen = normalize_agent_name(agent or db.get_coach_agent())
    opening = build_opening_prompt(db, quest)
    prefix = _env_prefix(db.home)

    if chosen == "agy":
        # Prefer ~/.local/bin/agy ahead of any stale Antigravity 1.0 symlink.
        local_agy = Path.home() / ".local" / "bin" / "agy"
        agy_bin = shlex.quote(str(local_agy)) if local_agy.exists() else "agy"
        cmd = f"{prefix}{agy_bin} -i {shlex.quote(opening)}; exec ${{SHELL:-/bin/zsh}} -l"
    elif chosen == "gemini":
        cmd = f"{prefix}gemini -i {shlex.quote(opening)}; exec ${{SHELL:-/bin/zsh}} -l"
    elif chosen == "claude":
        cmd = f"{prefix}claude {shlex.quote(opening)}; exec ${{SHELL:-/bin/zsh}} -l"
    elif chosen == "codex":
        cmd = f"{prefix}codex --no-daemon {shlex.quote(opening)}; exec ${{SHELL:-/bin/zsh}} -l"
    elif chosen == "pi":
        cmd = f"{prefix}pi {shlex.quote(opening)}; exec ${{SHELL:-/bin/zsh}} -l"
    else:
        cmd = f"{prefix}{shlex.quote(chosen)} {shlex.quote(opening)}; exec ${{SHELL:-/bin/zsh}} -l"

    return ["/bin/zsh", "-lc", cmd]


def build_notes_argv(quest: Quest, home: Path) -> list[str]:
    """Build the command argv for the middle pane ($EDITOR notes.md + lab/ shell)."""
    prefix = _env_prefix(home)
    banner = (
        f"printf '\\n=== Augment 练功区: [{quest.id}] {quest.title} ===\\n"
        "提示：退出编辑器后可直接在此运行 lab/ 下的 Python 实验（如 python3 lab/exp.py）。\\n\\n'"
    )
    cmd = (
        f"{prefix}"
        "${EDITOR:-vim} notes.md; "
        f"{banner}; "
        "ls -la; "
        "exec ${SHELL:-/bin/zsh} -l"
    )
    return ["/bin/zsh", "-lc", cmd]

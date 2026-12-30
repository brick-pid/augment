"""Cross-platform Coach prompt generation and launch command builders (macOS and Windows)."""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import sys
from pathlib import Path

from augment.db import AugmentDB, _live_study_seconds
from augment.models import Quest, QuestStatus, utc_now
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

# Single Agent -> (binary, pre-prompt flags) table shared across macOS and Windows.
AGENT_COMMAND_SPECS: dict[str, tuple[str, tuple[str, ...]]] = {
    "agy": ("agy", ("-i",)),
    "gemini": ("gemini", ("-i",)),
    "claude": ("claude", ()),
    "codex": ("codex", ("--no-daemon",)),
    "pi": ("pi", ()),
}


def normalize_agent_name(agent: str | None) -> str:
    raw = (agent or "agy").strip().lower()
    return AGENT_ALIASES.get(raw, raw)


def detect_available_agents() -> list[str]:
    """Return supported Coach CLI names currently discoverable on this machine."""
    found: list[str] = []
    local_agy = Path.home() / ".local" / "bin" / ("agy.exe" if sys.platform.startswith("win") else "agy")
    for name in SUPPORTED_AGENTS:
        if name == "agy" and local_agy.exists():
            found.append(name)
        elif shutil.which(name):
            found.append(name)
    return found


def pick_default_agent() -> str:
    """Choose the default Coach agent from env, installed CLIs, or fallback 'agy'."""
    env = os.environ.get("AUGMENT_COACH_AGENT")
    if env:
        norm = normalize_agent_name(env)
        if norm in SUPPORTED_AGENTS:
            return norm
    available = detect_available_agents()
    return available[0] if available else "agy"


def render_coach_instructions(db: AugmentDB, quest: Quest) -> str:
    """Build Coach workspace instructions (motivation + mechanism core, optional follow-ups, refs, rework)."""
    ancestors = db.get_ancestors(quest.id)
    children = db.get_children(quest.id)
    cards = db.list_cards(quest_id=quest.id)
    rework_cards = [c for c in cards if c.consecutive_again >= 2]
    study_mins = _live_study_seconds(quest, utc_now()) // 60
    qdir = quest_dir(quest.id, db.home)

    ancestor_lines = (
        "\n".join(f"  - `{a.id}` **{a.title}**：{a.question}" for a in ancestors)
        if ancestors
        else "  - 无父题"
    )
    if children:
        children_lines = "\n".join(
            f"  - `{c.id}` **{c.title}** [{STATUS_ZH.get(c.status, c.status.value)}]"
            + (f" — 结论：{c.conclusion}" if c.conclusion else f" — 问题：{c.question}")
            for c in children
        )
    else:
        children_lines = "  - 暂无子题"

    if cards:
        cards_lines = "\n".join(
            f"  - `{c.id}` [{'思想卡' if c.card_type.value == 'idea' else '结构卡'}]"
            + (f" [需回炉: 连续重来 {c.consecutive_again} 次]" if c.consecutive_again >= 2 else "")
            + f" 问：{c.question} | 答：{c.answer}"
            for c in cards
        )
    else:
        cards_lines = "  - 尚未提炼卡片"

    if quest.refs:
        refs_lines = "\n".join(f"  - {r.title}: {r.url}" for r in quest.refs)
    else:
        refs_lines = "  - 无内置参考链接"

    rework_section = ""
    if rework_cards:
        items = "\n".join(f"  - `{c.id}` 问：{c.question}（已连续重来 {c.consecutive_again} 次）" for c in rework_cards)
        rework_section = f"\n### 优先回炉提醒\n以下卡片连续两次评了重来，请开场先针对这些薄弱点追问：\n{items}\n"

    duration_hint = ""
    if not quest.is_done and study_mins >= 30:
        duration_hint = (
            f"\n### 时长提醒\n当前课题已累计学习 **{study_mins} 分钟** 且尚未通关，请主动建议用户拆题，拆成 2–4 个可在 30 分钟内想通的子题。\n"
        )

    return f"""# Augment Coach 指令

你是 **Augment** 的算法思想 Coach，聚焦 **Agent / Harness 的算法思想与信息论等理论基础**（不涉及训练和底层 Infra）。

## 教学铁律

1. **默认只追问，不直接给答案**：先听用户自己讲直觉、推导或拆法；只在用户明确要求时才给最小提示或答案。
2. **讲回去核心检验（动机 + 实现机制即可通关）**：
   - 通关只要求用户用自己的话讲清楚以下**两项核心**，**不必把四个维度面面俱到**：
     - **动机（Motivation）**：为什么这样设计？解决了什么痛点，相比其它方案权衡了什么？
     - **机制（Mechanism / Implementation）**：它具体是怎么实现的？核心流程、数据结构或关键不变量是什么？
   - **假设与边界为可选延伸**：不要用假设/边界卡住通关；可在互动中顺带提一句启发，或留给用户作为后续 follow-up 追问与拆题。若对话中自然聊到了，可在 `pass` 时顺手记录，没聊到直接省略。
   - **保持互动感，不逼用户「交作业」**：对话过程中用户已经逐块讲明白了动机与机制，即可直接列出拟写入的精炼结论请用户确认 `pass`，**不要**强迫用户把全部内容再重新拼成一段长总结复述一遍。
3. **卡住就拆题（用户提出，Coach 点评）**：
   - 引导由用户提出拆法，拆成 **2 到 4 个**可在 30 分钟内想通的子题；你只点评颗粒度与正交性。
   - 若单题累计超过 30 分钟仍未通关，主动建议拆题。
4. **子题全部通关后必须合并回父题**：
   - 父题进入 `ready` 状态后，要求用户用各子题结论推出父题结论，再完整讲回去一次。
   - 有子题的课题禁止直接 `pass`，必须使用 `merge` 并提供非空 `--synthesis`。
5. **从真实缺口提炼卡片**：
   - 优先从用户在讲回去中**出错、跳步或卡住的地方**提炼卡片，而不是复述定义。
   - 分为**思想卡 (`idea`)**（结论与直觉）和**结构卡 (`structure`)**（拆法与合法）。
   - 卡片写入 Augment 本地 FSRS 复习库（在左侧「今日 → 复习」或 `augment review` 中间隔复习），不会修改 `notes.md`。
   - 质量门禁：问题必须且只能包含 **1 个问号**；答案不超过 **120 字**。
6. **执行写命令的确认规则**：
   - 平时讨论中调用会修改状态的 `augment _coach` 写命令前，必须先在对话中列出拟变更内容，**等待用户明确回复确认后再执行**。
   - **自然对话一键收尾授权（无需按钮、无需二次确认）**：当用户在对话中直接表达「我学会了 / 懂了 / 提炼总结 / 帮我总结 / 收尾 / 结束这节」时，即视为已授权一次性完成全部收尾，直接按以下 2 步执行并简短汇报结果，不要再反问「是否确认执行」：
     1. 调用原子收尾接口 **`augment _coach finish {quest.id}`**，一次性把核心**动机 + 实现机制**总结安全写入 `notes.md`（自动保留用户手写内容，不清空覆盖）、写入 1–2 张核心 FSRS 复习卡片（严格 1 个问号、答案 ≤ 120 字）并将课题标记为 `✓ 已通关`；该命令还会返回可直接同步的 `heptabase_sync` 载荷（含现成的 `suggested_markdown` 与 `action`）。
     2. 若当前会话可用 `heptabase-mcp`，直接用返回的 `heptabase_sync` 同步为 1 张 Heptabase 笔记卡（`create_and_place` 时读 `read_space_instructions` → `create_object` → `place_whiteboard_objects(destination={{"type": "auto"}})` → `augment _coach link-heptabase`；`update_in_place` 时 `read_object` → `edit_note_card_content`）。
7. **`notes.md` 的协作边界（学习中不乱改，收尾时帮写总结草稿）**：
   - 平时讨论过程中不要擅自改动 `notes.md`；
   - 仅当用户表达「学会了 / 提炼总结 / 帮我写总结」时，把精炼总结写入 `notes.md`（保留用户已手写的内容），方便用户在中栏微调。
8. **Heptabase 知识库同步（当会话中可用 `heptabase-mcp` 时自动生效）**：
   - 若当前会话未挂载 `heptabase-mcp`，直接跳过此步，不报错。
   - 若可用，在用户触发收尾/提炼总结时把本课题同步为 **1 张 Heptabase 笔记卡**（Hepta Markdown，以精炼 `# 标题` 开头，包含：核心问题、动机 Motivation、实现机制 Mechanism、核心复习问答，以及可选延伸/参考资料）：
     - **首次同步（`Heptabase 卡片 ID` 为空）**：
       1. 先调用 `read_space_instructions`（遵循用户自己的 Space Instructions 分类与白板放置规则）；
       2. 调用 `create_object(objectType="card", content=...)` 创建笔记卡；
       3. 按 Space Instructions 选出最匹配的现有子白板，调用 `place_whiteboard_objects`（`destination: {{"type": "auto"}}`）放入该白板（若无法明确匹配，不擅自新建白板，仅在回复末尾提议 1–2 个候选白板）；
       4. 调用 `augment _coach link-heptabase {quest.id} --card-id <card_id> --whiteboard-id <whiteboard_id>` 绑定卡片 ID，防止后续重复建卡。
     - **已有绑定卡片（`Heptabase 卡片 ID` 非空）**：先 `read_object`，再调用 `edit_note_card_content` **原地更新**原卡片，不要重复创建新卡。

## 当前课题上下文

- **课题 ID**: `{quest.id}`
- **标题**: {quest.title}
- **类型**: `{quest.kind.value}`
- **状态**: {STATUS_ZH.get(quest.status, quest.status.value)} (`{quest.status.value}`)
- **累计学习时长**: {study_mins} 分钟
- **Heptabase 卡片 ID**: {f"`{quest.heptabase_card_id}`" + (f"（白板 `{quest.heptabase_whiteboard_id}`）" if quest.heptabase_whiteboard_id else "") if quest.heptabase_card_id else "尚未同步"}
- **核心问题**: {quest.question}
- **当前结论**: {quest.conclusion or "尚未形成"}
- **工作目录**: `{qdir}`（含 `quest.md`、`notes.md`、`lab/`）
{rework_section}{duration_hint}
### 父题路径
{ancestor_lines}

### 参考资料（核对事实用）
{refs_lines}

### 子题状态
{children_lines}

### 已提炼卡片
{cards_lines}

## Augment 内部接口（写操作前必须先确认）

1. **只读查看最新课题状态**（无需确认）：
   ```bash
   augment _coach inspect {quest.id}
   ```
2. **拆成 2–4 个子题**（确认后调用）：
   ```bash
   augment _coach split {quest.id} --sub "子题1标题::子题1核心问题" --sub "子题2标题::子题2核心问题"
   ```
3. **一键收尾原子接口（推荐：写 `notes.md` 总结 + 建 FSRS 卡片 + 标记通关 + 返回 Heptabase 同步载荷）**：
   ```bash
   augment _coach finish {quest.id} \\
     --motivation "一句话设计动机" \\
     --mechanism "一句话实现机制" \\
     --notes-summary "写入 notes.md 的精炼总结（保留用户手写内容）" \\
     --card "idea::只问一件事的问题？::不超过120字的简明结论" \\
     --card "structure::另一张核心结构卡问题？::不超过120字的简明结论"
   ```
   （如聊到了前提假设或失效边界，可追加 `--assumptions "..."` / `--boundaries "..."`；若仅需单独通关或单独加卡，也可用 `augment _coach pass` / `augment _coach add-card`。）
4. **子题全部通关后合并回父题**（仅 `ready` 状态；确认后调用）：
   ```bash
   augment _coach merge {quest.id} --synthesis "由子题结论推出的父题完整结论"
   ```
5. **提炼卡片**（确认后调用；问题严格 1 个问号，答案 ≤ 120 字）：
   ```bash
   augment _coach add-card {quest.id} --type idea --question "只问一件事的问题？" --answer "不超过120字的简明结论"
   ```
   结构卡使用 `--type structure`。
6. **搁置 / 恢复课题**（确认后调用）：
   ```bash
   augment _coach park {quest.id}
   augment _coach resume {quest.id}
   ```
7. **记录已同步的 Heptabase 卡片 ID**（同步 Heptabase 后调用，避免重复建卡）：
   ```bash
   augment _coach link-heptabase {quest.id} --card-id "<heptabase_card_uuid>" --whiteboard-id "<whiteboard_uuid>"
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
    """Build a concise state-aware initial prompt for the Coach session."""
    children = db.get_children(quest.id)
    rework_cards = db.list_rework_cards(quest_id=quest.id)
    study_mins = _live_study_seconds(quest, utc_now()) // 60
    notes_path = quest_dir(quest.id, db.home) / "notes.md"
    notes_hint = (
        f"开始前请先阅读本课题笔记 `{notes_path}`（当前工作目录下的 notes.md）。"
        "用其中「## 0. 学习上下文与资料导读」里的工作锚点、核心概念和资料导读来组织苏格拉底式追问，"
        "但不要把资料里的结论或答案提前讲出来。"
    )

    if rework_cards:
        first = rework_cards[0]
        return (
            f"请作为 Augment Coach 开启课题「{quest.title}」(`{quest.id}`) 的回炉复盘。"
            f"卡片 `{first.id}` 已连续重来 {first.consecutive_again} 次，问题是：{first.question}。"
            "请简短说明这是回炉复盘，并直接针对这张卡追问我的理解漏洞。默认只追问，不要直接给答案。"
         + notes_hint)
    if quest.status == QuestStatus.READY and children:
        done_summary = "；".join(
            f"{c.title}：{c.conclusion or '已通关'}" for c in children
        )
        return (
            f"请作为 Augment Coach 开启课题「{quest.title}」(`{quest.id}`) 的合并检验。"
            f"父题核心问题：{quest.question}。"
            f"所有子题均已通关：{done_summary}。"
            "请你第一句话就直接要求我用这些子题结论推出父题的完整结论，重点检验核心动机与实现机制是否串通。"
            "默认只追问，不要替我总结答案。"
         + notes_hint)
    if quest.status == QuestStatus.SPLIT and children:
        pending = [c for c in children if not c.is_done]
        pending_text = "、".join(f"`{c.id}` {c.title}" for c in pending)
        return (
            f"请作为 Augment Coach 继续已拆题课题「{quest.title}」(`{quest.id}`)。"
            f"尚未通关的子题：{pending_text}。"
            "请简短确认当前拆题进度，问我先攻克哪一个子题。默认只追问，不直接给答案。"
         + notes_hint)
    if not quest.is_done and study_mins >= 30:
        return (
            f"请作为 Augment Coach 继续课题「{quest.title}」(`{quest.id}`)。"
            f"核心问题：{quest.question}。该课题已累计学习 {study_mins} 分钟仍未通关。"
            "请提醒时间已超 30 分钟，主动建议我把它拆成 2–4 个更小的子题，或先讲讲目前卡在哪一环。"
            "默认只追问，不直接剧透答案。"
         + notes_hint)
    return (
        f"请作为 Augment Coach 开启课题「{quest.title}」(`{quest.id}`) 的练功。"
        f"核心问题：{quest.question}。"
        "请用 2–3 句话开场：重申问题，邀请我先用自己的话聊直觉（聊透核心动机与实现机制后，我直接跟你说「学会了，提炼总结」你就帮我写笔记、生卡、通关并同步 Heptabase；假设与边界作为可选 follow-up）；"
        "如果我卡住再引导我自己拆题。默认只追问，不要直接剧透答案。"
     + notes_hint)


def _ps_quote(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def _posix_shell() -> str:
    user_shell = os.environ.get("SHELL", "")
    if user_shell and Path(user_shell).name in {"zsh", "bash"} and Path(user_shell).is_file():
        return user_shell
    for candidate in ("/bin/zsh", "/bin/bash", "/bin/sh"):
        if Path(candidate).is_file():
            return candidate
    return "sh"


def _windows_shell() -> str:
    return "pwsh" if shutil.which("pwsh") else "powershell"


def _unix_env_prefix(home: Path) -> str:
    if os.environ.get("AUGMENT_HOME"):
        return f"export AUGMENT_HOME={shlex.quote(str(home))}; "
    return ""


def _windows_env_prefix(home: Path) -> str:
    if os.environ.get("AUGMENT_HOME"):
        return f"$env:AUGMENT_HOME = {_ps_quote(str(home))}; "
    return ""


def _agent_arg_tokens(
    chosen: str,
    opening: str,
    *,
    resume_session_id: str | None = None,
    new_session_id: str | None = None,
) -> tuple[str, list[str]]:
    """Build (binary_name, args_list) from AGENT_COMMAND_SPECS for new or resumed sessions."""
    binary, flags = AGENT_COMMAND_SPECS.get(chosen, (chosen, ()))
    if resume_session_id:
        if chosen in {"agy", "claude", "gemini"}:
            return binary, ["--resume", resume_session_id]
        if chosen == "pi":
            return binary, ["--session", resume_session_id]
        if chosen == "codex":
            if resume_session_id == "last":
                return binary, ["resume", "--last"]
            return binary, ["resume", resume_session_id]
        return binary, ["--resume", resume_session_id]

    args = list(flags)
    if new_session_id and chosen in {"claude", "pi"}:
        args.extend(["--session-id", new_session_id])
    args.append(opening)
    return binary, args


def _resolve_agent_binary(binary: str, chosen: str, *, platform: str) -> str:
    if not platform.startswith("win") and chosen == "agy":
        local_agy = Path.home() / ".local" / "bin" / "agy"
        if local_agy.exists():
            return str(local_agy)
    return binary


def build_coach_argv(
    db: AugmentDB,
    quest: Quest,
    *,
    agent: str | None = None,
    platform: str | None = None,
    resume_session_id: str | None = None,
    new_session_id: str | None = None,
) -> list[str]:
    """Build macOS or Windows command argv to start or resume the interactive Coach agent inside hc."""
    plat = (platform or sys.platform).lower()
    chosen = normalize_agent_name(agent or db.get_coach_agent())
    opening = build_opening_prompt(db, quest)
    raw_bin, args = _agent_arg_tokens(
        chosen,
        opening,
        resume_session_id=resume_session_id,
        new_session_id=new_session_id,
    )
    binary = _resolve_agent_binary(raw_bin, chosen, platform=plat)
    post_bind = chosen == "agy" and not resume_session_id

    if plat.startswith("win"):
        ps = _windows_shell()
        prefix = _windows_env_prefix(db.home)
        bin_token = binary if binary in AGENT_COMMAND_SPECS else _ps_quote(binary)
        quoted_args = [a if a.startswith("-") or a == "resume" else _ps_quote(a) for a in args]
        invoke = f"& {bin_token} {' '.join(quoted_args)}"
        bind_tail = (
            f"; augment _api bind-session {_ps_quote(quest.id)} --agent agy 2>$null | Out-Null"
            if post_bind
            else ""
        )
        return [ps, "-NoExit", "-Command", f"{prefix}{invoke}{bind_tail}"]

    shell = _posix_shell()
    prefix = _unix_env_prefix(db.home)
    bin_token = binary if binary == chosen else shlex.quote(binary)
    quoted_args = [a if a.startswith("-") or a == "resume" else shlex.quote(a) for a in args]
    run_part = f"{bin_token} {' '.join(quoted_args)}"
    bind_tail = (
        f"; augment _api bind-session {shlex.quote(quest.id)} --agent agy >/dev/null 2>&1 || true"
        if post_bind
        else ""
    )
    exec_tail = f"exec {shlex.quote(shell)} -l" if Path(shell).name in {"zsh", "bash"} else "exec /bin/sh"
    return [shell, "-lc", f"{prefix}{run_part}{bind_tail}; {exec_tail}"]


def detect_herdr_appearance(target_home: Path | None = None) -> str:
    """Read Herdr's configured appearance ('dark' or 'light') from settings.json; default 'dark'."""
    from augment.paths import herdr_app_home

    settings_path = (target_home or herdr_app_home()) / "settings.json"
    try:
        data = json.loads(settings_path.read_text(encoding="utf-8"))
        val = str(data.get("appearance") or "").strip().lower()
        if val in {"dark", "light"}:
            return val
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        pass
    return "dark"


def _elisp_string(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def render_emacs_helper_elisp(*, herdr_home: Path | None = None) -> str:
    """Render clean, lexically-bound Emacs helper file (`emacs-augment.el`) for Augment's notes pane.

    - Disables `confirm-kill-emacs` for this pane only so switching quests saves & exits cleanly.
    - Enables 1s `global-auto-revert-mode` so Coach wrap-up summaries reload live.
    - Syncs terminal theme with Herdr's `settings.json` (`appearance`: 'light' | 'dark'),
      using built-in `modus-operandi` / `modus-vivendi` and transparent `unspecified-bg`.
    - Watches Herdr's config directory via built-in `file-notify-add-watch` (macOS + Windows)
      AND binds `SIGUSR1` (never `SIGUSR2`, which Emacs reserves for `debug-on-event`) so live
      Emacs panes switch theme immediately without restarting or losing unsaved edits.
    - Collapses any Emacs 31+ `*Warnings*` popup window without discarding the buffer.
    """
    from augment.paths import herdr_app_home

    settings_file = (herdr_home or herdr_app_home()).resolve() / "settings.json"
    settings_lit = _elisp_string(settings_file.as_posix() if os.name != "nt" else str(settings_file))
    return f""";;; emacs-augment.el --- Augment Herdr notes pane integration -*- lexical-binding: t; -*-

(require 'filenotify nil t)
(require 'subr-x nil t)

(defvar augment--herdr-settings-file {settings_lit})
(defvar augment--last-appearance nil)
(defvar augment--settings-watch nil)

(defun augment--read-herdr-appearance ()
  "Read Herdr's appearance (\\"light\\" or \\"dark\\") from settings.json."
  (or
   (ignore-errors
     (when (file-readable-p augment--herdr-settings-file)
       (with-temp-buffer
         (insert-file-contents augment--herdr-settings-file)
         (let* ((data (json-parse-string (buffer-string) :object-type 'hash-table))
                (val (gethash "appearance" data)))
           (when (member val '("light" "dark"))
             val)))))
   "dark"))

(defun augment--enable-markdown ()
  "Render Markdown nicely in notes.md via markdown-mode/gfm-mode, or built-in font-lock fallback."
  (when (and buffer-file-name
             (string-match-p "\\\\.md\\\\'" buffer-file-name))
    (cond
     ((or (fboundp 'gfm-mode) (require 'markdown-mode nil t))
      (setq markdown-fontify-code-blocks-natively t
            markdown-hide-urls t
            markdown-hide-markup t
            markdown-header-scaling nil)
      (unless (derived-mode-p 'markdown-mode)
        (if (fboundp 'gfm-mode) (gfm-mode) (markdown-mode)))
      (when (fboundp 'markdown-toggle-url-hiding)
        (markdown-toggle-url-hiding 1))
      (when (fboundp 'markdown-toggle-markup-hiding)
        (markdown-toggle-markup-hiding 1))
      (font-lock-ensure))
     (t
      (when (eq major-mode 'fundamental-mode)
        (text-mode))
      (font-lock-add-keywords
       nil
       '(("^# .*" 0 'outline-1 t)
         ("^## .*" 0 'outline-2 t)
         ("^###+ .*" 0 'outline-3 t)
         ("^>.*" 0 'font-lock-doc-face t)
         ("<!--.*?-->" 0 'font-lock-comment-face t)
         ("`[^`\\n]+`" 0 'font-lock-constant-face t)
         ("\\\\*\\\\*[^*\\n]+\\\\*\\\\*" 0 'bold prepend)
         ("^\\\\s-*\\\\([-*+]\\\\|[0-9]+\\\\.\\\\)\\\\s-+" 1 'font-lock-builtin-face t)
         ("\\\\[\\\\([^]\\n]+\\\\)\\\\](\\\\([^)\\n]+\\\\))" (1 'link t) (2 'shadow t))))
      (font-lock-mode 1)
      (font-lock-ensure)))))

(defun augment--apply-theme (&optional force)
  "Sync terminal Emacs theme with Herdr's current light/dark appearance."
  (interactive)
  (let ((override (string-trim (or (getenv "AUGMENT_EMACS_THEME") ""))))
    (unless (member (downcase override) '("none" "keep" "off"))
      (let* ((appearance (augment--read-herdr-appearance))
             (theme-sym (if (and (not (string-empty-p override))
                                 (string-match-p "\\\\`[A-Za-z0-9_-]+\\\\'" override))
                            (intern override)
                          (if (string= appearance "light")
                              'modus-operandi
                            'modus-vivendi))))
        (when (or force (not (equal appearance augment--last-appearance)))
          (setq augment--last-appearance appearance)
          (mapc #'disable-theme custom-enabled-themes)
          (ignore-errors (load-theme theme-sym t))
          (ignore-errors (set-face-background 'default "unspecified-bg"))
          (ignore-errors (set-face-background 'line-number "unspecified-bg"))
          (ignore-errors (set-face-background 'fringe "unspecified-bg"))
          (ignore-errors (redraw-frame (selected-frame))))))))

(defun augment--setup-pane ()
  "Configure Augment notes pane: live reload, Markdown rendering, non-blocking quit, and theme sync."
  (setq confirm-kill-emacs nil
        auto-revert-interval 1
        auto-revert-verbose nil)
  (global-auto-revert-mode 1)
  (augment--apply-theme t)
  (dolist (buf (buffer-list))
    (with-current-buffer buf
      (augment--enable-markdown)))
  (ignore-errors (delete-windows-on "*Warnings*"))
  (when (and (fboundp 'file-notify-add-watch)
             (not augment--settings-watch))
    (let ((dir (file-name-directory augment--herdr-settings-file)))
      (when (and dir (file-directory-p dir))
        (setq augment--settings-watch
              (ignore-errors
                (file-notify-add-watch
                 dir '(change)
                 (lambda (event)
                   (let ((f1 (nth 2 event))
                         (f2 (nth 3 event)))
                     (when (or (and (stringp f1) (string= (file-name-nondirectory f1) "settings.json"))
                               (and (stringp f2) (string= (file-name-nondirectory f2) "settings.json")))
                       (augment--apply-theme)))))))))))

(setq confirm-kill-emacs nil
      auto-revert-interval 1
      auto-revert-verbose nil)
(global-auto-revert-mode 1)
(add-hook 'find-file-hook #'augment--enable-markdown)
(ignore-errors
  (define-key special-event-map [sigusr1]
    (lambda () (interactive) (augment--apply-theme t))))
(add-hook 'emacs-startup-hook #'augment--setup-pane)
"""


def ensure_emacs_helper_file(home: Path, *, herdr_home: Path | None = None) -> Path:
    """Write/update `<augment_home>/emacs-augment.el` and return its path."""
    target = home / "emacs-augment.el"
    target.parent.mkdir(parents=True, exist_ok=True)
    content = render_emacs_helper_elisp(herdr_home=herdr_home)
    if not target.is_file() or target.read_text(encoding="utf-8") != content:
        target.write_text(content, encoding="utf-8")
    return target


def build_notes_argv(
    quest: Quest,
    home: Path,
    *,
    editor: str | None = None,
    herdr_home: Path | None = None,
    platform: str | None = None,
) -> list[str]:
    """Build macOS or Windows command argv for the middle pane (notes.md editor + lab/ shell).

    - Editor priority: explicit `editor` (from `--editor` / DB `notes_editor`), then `AUGMENT_EDITOR`,
      `$EDITOR`, `$VISUAL`, and finally auto-detection (`micro`, `nvim`, `vim`, `nano`, `vi`).
    - Marks active editor state via `hc label $HC_TERMINAL_ID augment.editor=<name|shell>`
      so switching/completing quests can safely auto-save Emacs, micro, Vim, or Neovim,
      or prompt for other editors.
    - Emacs launches in terminal mode (`-nw`) loading `<augment_home>/emacs-augment.el` for
      1s `global-auto-revert-mode`, live Herdr light/dark theme sync (`filenotify` + `SIGUSR1`),
      and `confirm-kill-emacs nil` (scoped to this pane only).
    - Defaults to micro with soft wrapping and automatic reload. Vim/Neovim use `autoread` +
      `checktime`, so Coach wrap-up summaries written to `notes.md` appear in the middle pane.
    """
    plat = (platform or sys.platform).lower()
    configured_editor = (editor or "").strip()
    emacs_helper = ensure_emacs_helper_file(home, herdr_home=herdr_home)
    if plat.startswith("win"):
        ps = _windows_shell()
        prefix = _windows_env_prefix(home)
        title_line = _ps_quote(f"=== Augment 练功房: [{quest.id}] {quest.title} ===")
        hint_line = _ps_quote("退出编辑器后可直接在此运行 lab\\ 下的 Python 实验。")
        emacs_helper_ps = _ps_quote(str(emacs_helper))
        ed_select = (
            f"$ed = {_ps_quote(configured_editor)}; "
            if configured_editor
            else (
                "$ed = if ($env:AUGMENT_EDITOR) { $env:AUGMENT_EDITOR } "
                "elseif ($env:EDITOR) { $env:EDITOR } "
                "elseif ($env:VISUAL) { $env:VISUAL } "
                "else { foreach ($c in 'micro','nvim','vim','nano','vi') { if (Get-Command $c -ErrorAction SilentlyContinue) { $c; break } } }; "
            )
        )
        script = (
            f"{prefix}"
            f"{ed_select}"
            "if ($ed) { "
            "$edParts = $ed -split '\\s+'; "
            "$edName = [System.IO.Path]::GetFileNameWithoutExtension($edParts[0]).ToLower(); "
            "if ($env:HC_TERMINAL_ID) { hc label $env:HC_TERMINAL_ID \"augment.editor=$edName\" 2>$null }; "
            "$extraArgs = if ($edName -in 'vim','nvim') { @('-c', 'set autoread updatetime=800', '-c', 'autocmd FocusGained,BufEnter,CursorHold,CursorHoldI * silent! checktime') } "
            "elseif ($edName -eq 'micro') { @('-softwrap', 'true', '-reload', 'auto') } "
            f"elseif ($edName -eq 'emacs' -or $edName -like 'emacs-*') {{ $nw = if ($edParts -contains '-nw' -or $edParts -contains '--no-window-system' -or $edName -eq 'emacs-nw') {{ @() }} else {{ @('-nw') }}; $nw + @('-l', {emacs_helper_ps}) }} "
            "elseif ($edName -eq 'emacsclient') { if ($edParts -contains '-t' -or $edParts -contains '-nw' -or $edParts -contains '--tty') { @() } else { @('-t') } } "
            "else { @() }; "
            "$baseArgs = if ($edParts.Length -gt 1) { $edParts[1..($edParts.Length-1)] } else { @() }; "
            "& $edParts[0] @($baseArgs + $extraArgs + @('notes.md')); "
            "if ($env:HC_TERMINAL_ID) { hc label $env:HC_TERMINAL_ID 'augment.editor=shell' 2>$null }; "
            "} else { Get-Content quest.md }; "
            f"Write-Host ''; Write-Host {title_line}; Write-Host {hint_line}; Get-ChildItem"
        )
        return [ps, "-NoExit", "-Command", script]

    shell = _posix_shell()
    prefix = _unix_env_prefix(home)
    banner = (
        f"printf '\\n=== Augment 练功房: [{quest.id}] {quest.title} ===\\n"
        "退出编辑器后可直接在此运行 lab/ 下的 Python 实验。\\n\\n'"
    )
    ed_init = (
        f"ed={shlex.quote(configured_editor)}; "
        if configured_editor
        else (
            'ed="${AUGMENT_EDITOR:-${EDITOR:-${VISUAL:-}}}"; '
            'if [ -z "$ed" ]; then '
            'for c in micro nvim vim nano vi; do command -v "$c" >/dev/null 2>&1 && { ed="$c"; break; }; done; '
            "fi; "
        )
    )
    editor_pick = (
        'hc_bin="$(command -v hc 2>/dev/null || ([ -x "$HOME/.local/bin/hc" ] && printf %s "$HOME/.local/bin/hc"))"; '
        f"augment_el={shlex.quote(str(emacs_helper))}; "
        f"{ed_init}"
        'if [ -n "$ed" ]; then '
        'ed_bin="${ed%% *}"; '
        'ed_name="$(printf %s "${ed_bin##*/}" | tr \'[:upper:]\' \'[:lower:]\')"; '
        '[ -n "$HC_TERMINAL_ID" ] && [ -n "$hc_bin" ] && "$hc_bin" label "$HC_TERMINAL_ID" "augment.editor=$ed_name" >/dev/null 2>&1 || true; '
        'if [ "$ed_name" = "vim" ] || [ "$ed_name" = "nvim" ]; then '
        'eval "$ed -c \'set autoread updatetime=800\' -c \'autocmd FocusGained,BufEnter,CursorHold,CursorHoldI * silent! checktime\' notes.md"; '
        'elif [ "$ed_name" = "micro" ]; then '
        'eval "$ed -softwrap true -reload auto notes.md"; '
        'elif [ "$ed_name" = "emacs" ] || [ "${ed_name#emacs-}" != "$ed_name" ]; then '
        'emacs_nw="-nw"; '
        'case " $ed " in *" -nw "*|*" --no-window-system "*) emacs_nw="" ;; esac; '
        '[ "$ed_name" = "emacs-nw" ] && emacs_nw=""; '
        'eval "$ed $emacs_nw -l \\"\\$augment_el\\" notes.md"; '
        'elif [ "$ed_name" = "emacsclient" ]; then '
        'ec_tty="-t"; '
        'case " $ed " in *" -t "*|*" -nw "*|*" --tty "*) ec_tty="" ;; esac; '
        'eval "$ed $ec_tty notes.md"; '
        'else eval "$ed notes.md"; fi; '
        '[ -n "$HC_TERMINAL_ID" ] && [ -n "$hc_bin" ] && "$hc_bin" label "$HC_TERMINAL_ID" "augment.editor=shell" >/dev/null 2>&1 || true; '
        "else cat quest.md; fi"
    )
    exec_tail = f"exec {shlex.quote(shell)} -l" if Path(shell).name in {"zsh", "bash"} else "exec /bin/sh"
    return [shell, "-lc", f"{prefix}{editor_pick}; {banner}; ls -la; {exec_tail}"]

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
from augment.paths import quest_dir, quests_root
from augment.platform import posix_shell, windows_shell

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


def render_coach_instructions() -> str:
    """Render static shared Coach instructions written once to `<augment_home>/quests/AGENTS.md`.

    Dynamic quest context is pulled on demand via `augment _api get <quest_id>`, and the command
    reference is auto-generated from Typer's `_api` registry so docs never drift.
    """
    from augment.cli_docs import render_api_command_docs

    cmd_docs = render_api_command_docs(("查", "拆题 / 合并 / 收尾"))
    return f"""# Augment Coach 协作指南

你是用户在 **Augment** 中的研究对话 Agent，采用**基于具体场景/例子的苏格拉底式引导**与用户一起把当前课题想透，同时保持自然对话感，不要套用僵硬的考试流程。

## 1. 上下文按需拉取

- 开场时请根据开场白中的 `<quest_id>` 运行 `augment _api get <quest_id>` 获取当前课题的完整实时上下文（核心问题、父题路径、参考资料、子题进度、已提炼卡片、回炉提醒、累计时长与已绑定的 Heptabase 卡片 ID），并读取该课题的 `notes.md`。

## 2. 协作方式

1. **场景驱动的循循善诱（带 case 引导，不纯提问、不急着剧透结论）**：
   - 讨论新观点或推进核心推导时，**先不要直接抛出完整结论和答案**，也**不要干巴巴地纯抛抽象反问或一次连发多个问题**。
   - 优先结合一个**具体场景、真实 case、反例或对比例子**铺好上下文，再抛出 **1 个聚焦的问题**引导用户自己做出判断或推导；每次根据用户的回答顺势拆解、肯定到位的地方，再递进到下一个关键节点。
   - 如果用户明确要求直接解释某个概念、查资料、看背景或写实验代码，痛快给出清晰直接的回答，不要硬憋着不说。
2. **`notes.md` 与写操作边界**：
   - 可随时读取当前课题的 `notes.md` 来构造贴近实际的 case；平时讨论不要擅自改写 `notes.md`，仅在用户要求写总结或收尾时写入（务必保留用户已手写的内容）。
   - 调用会修改状态的内部命令前先征得用户确认；**唯独当用户明确说「学会了 / 懂了 / 提炼总结 / 帮我总结 / 收尾」时，视为已授权一键收尾（无需二次确认）**：
     1. 调用 `augment _api finish <quest_id>`，把核心总结（重点围绕动机与实现机制，假设/边界如聊到可顺带记录）安全写入 `notes.md`、可选生成 1–2 张核心复习卡（严格 1 个问号、答案 ≤ 120 字）、标记本节完成，并拿到 `heptabase_sync` 载荷。
     2. 若当前会话可用 `heptabase-mcp`，直接用返回的 `heptabase_sync` 同步为 1 张 Heptabase 笔记卡：
        - 首次同步（`card_id` 为空）：`read_space_instructions` → `create_object(objectType="card")` → `place_whiteboard_objects(destination={{"type": "auto"}})` → `augment _api link-heptabase <quest_id> --card-id <id> --whiteboard-id <wb_id>`；
        - 已有 `card_id`：先 `read_object` 再 `edit_note_card_content` 原地更新，绝不重复建卡；未挂载则跳过。

## 3. 内部命令（自动生成自 `augment _api`）

{cmd_docs}
"""


def ensure_shared_coach_instructions(home: Path, *, agent: str = "agy") -> Path:
    """Write the single static instruction file to `<home>/quests/<AGENTS|CLAUDE|GEMINI>.md` if changed.

    No per-quest `AGENTS.md` files are generated; keeping one static shared `quests/` root lets
    the user trust a single folder once and eliminates write amplification.
    """
    chosen = normalize_agent_name(agent)
    filename = AGENT_INSTRUCTION_FILES.get(chosen, "AGENTS.md")
    content = render_coach_instructions()
    root = quests_root(home)
    root.mkdir(parents=True, exist_ok=True)
    target = root / filename
    if not target.is_file() or target.read_text(encoding="utf-8") != content:
        target.write_text(content, encoding="utf-8")
    return target


def build_opening_prompt(db: AugmentDB, quest: Quest) -> str:
    """Build a concise case-anchored Socratic opening prompt that pulls live context via `_api get`."""
    children = db.get_children(quest.id)
    rework_cards = db.list_rework_cards(quest_id=quest.id)
    study_mins = _live_study_seconds(quest, utc_now()) // 60
    notes_path = quest_dir(quest.id, db.home) / "notes.md"
    ctx_cue = f"请先运行 `augment _api get {quest.id}` 获取课题上下文并读一下 `{notes_path}`"

    if rework_cards:
        first = rework_cards[0]
        return (
            f"课题「{quest.title}」({quest.id})：卡片 `{first.id}` 需要回炉复习（问题：{first.question}）。"
            f"{ctx_cue}，用一个具体场景或反例引出这个薄弱点，再抛出 1 个聚焦问题带我重新想通，不要急着直接给答案。"
        )
    if quest.status == QuestStatus.READY and children:
        done_summary = "；".join(f"{c.title}：{c.conclusion or '已通关'}" for c in children)
        return (
            f"课题「{quest.title}」({quest.id}) 的子题已全部完成（{done_summary}），父题核心问题是：{quest.question}。"
            f"{ctx_cue}，给一个具体场景，引导我把这些子题结论自己串回父题做合并复盘。"
        )
    if quest.status == QuestStatus.SPLIT and children:
        pending = [c for c in children if not c.is_done]
        pending_text = "、".join(f"`{c.id}` {c.title}" for c in pending)
        return (
            f"课题「{quest.title}」({quest.id})：继续推进，目前未完成的子题有：{pending_text}。"
            f"{ctx_cue}，简单同步下背景，问我想先从哪个子题切入。"
        )
    if not quest.is_done and study_mins >= 30:
        return (
            f"课题「{quest.title}」({quest.id})：{quest.question}（已累计学习 {study_mins} 分钟）。"
            f"{ctx_cue}，结合一个具体场景或例子循循善诱带我接着推进；如果范围偏大也可以提议拆题。"
        )
    return (
        f"课题「{quest.title}」({quest.id})：{quest.question}。"
        f"{ctx_cue}，用 2–3 句话结合一个具体场景或真实 case 开场，抛出 1 个聚焦问题引导我先讲直觉（不要纯抛抽象问题，也先别直接剧透结论）。"
    )


def _ps_quote(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def _unix_env_prefix(home: Path) -> str:
    if os.environ.get("AUGMENT_HOME"):
        return f"export AUGMENT_HOME={shlex.quote(str(home))}; "
    return ""


def _windows_env_prefix(home: Path) -> str:
    if os.environ.get("AUGMENT_HOME"):
        return f"$env:AUGMENT_HOME = {_ps_quote(str(home))}; "
    return ""


def build_coach_argv(
    agent: str | None = None,
    *,
    resume_session_id: str | None = None,
    new_session_id: str | None = None,
) -> list[str]:
    """Build direct cross-platform argv for Herdr `terminal.open` (no shell wrapping or quoting).

    Herdr loads the login-shell PATH and launches `argv` directly; for new sessions, the opening
    prompt is delivered via `hc send` after launch rather than interpolated into shell strings.
    """
    chosen = normalize_agent_name(agent)
    if resume_session_id:
        if chosen == "pi":
            return ["pi", "--session", resume_session_id]
        if chosen == "codex":
            if resume_session_id == "last":
                return ["codex", "resume", "--last"]
            return ["codex", "resume", resume_session_id]
        return [chosen, "--resume", resume_session_id]

    if chosen == "codex":
        return ["codex", "--no-daemon"]
    if new_session_id and chosen in {"claude", "pi"}:
        return [chosen, "--session-id", new_session_id]
    return [chosen]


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
(require 'server nil t)
(require 'subr-x nil t)

(defvar augment--herdr-settings-file {settings_lit})
(defvar augment--last-appearance nil)
(defvar augment--settings-watch nil)
(defvar-local augment--last-summary-hash nil)

(defun augment--extract-summary-hash ()
  "Return a hash of the Augment summary block in the current buffer, or nil."
  (save-excursion
    (goto-char (point-min))
    (when (search-forward "<!-- augment:summary:start -->" nil t)
      (let ((start (match-beginning 0)))
        (when (search-forward "<!-- augment:summary:end -->" nil t)
          (secure-hash 'md5 (buffer-substring-no-properties start (point))))))))

(defun augment--on-after-revert ()
  "When notes.md reloads with a new or updated Coach summary, scroll it into view."
  (when (and buffer-file-name
             (string-match-p "\\\\.md\\\\'" buffer-file-name))
    (let ((new-hash (augment--extract-summary-hash)))
      (when (and new-hash (not (equal new-hash augment--last-summary-hash)))
        (setq augment--last-summary-hash new-hash)
        (goto-char (point-min))
        (when (search-forward "<!-- augment:summary:start -->" nil t)
          (forward-line 1)
          (let ((win (get-buffer-window (current-buffer) t)))
            (when win
              (with-selected-window win
                (goto-char (point))
                (recenter 2))))
          (message "已同步 Coach 提炼总结"))))))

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
      (font-lock-ensure)))
    (setq augment--last-summary-hash (augment--extract-summary-hash))
    (add-hook 'after-revert-hook #'augment--on-after-revert nil t)))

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

(defun augment--save-notes-silently ()
  "Silently save modified Markdown notes buffers in the Augment pane."
  (dolist (buf (buffer-list))
    (with-current-buffer buf
      (when (and buffer-file-name
                 (buffer-modified-p)
                 (not buffer-read-only)
                 (string-match-p "\\\\.md\\\\'" buffer-file-name))
        (let ((inhibit-message t)
              (save-silently t))
          (ignore-errors (basic-save-buffer)))))))

(defun augment--save-notes-now ()
  "Explicitly save all modified file-visiting buffers (called via emacsclient --eval)."
  (save-some-buffers t)
  "ok")

(defun augment--save-and-quit ()
  "Save all modified buffers, then terminate this Emacs pane cleanly (called via emacsclient --eval)."
  (save-some-buffers t)
  (run-at-time 0.05 nil #'kill-emacs)
  "ok")

(defun augment--on-focus-change ()
  "Auto-save notes.md whenever focus leaves Emacs (e.g. clicking into Coach)."
  (when (and (fboundp 'frame-focus-state)
             (not (frame-focus-state)))
    (augment--save-notes-silently)))

(defun augment--setup-pane ()
  "Configure Augment notes pane: named server, auto-save, live reload, Markdown rendering, and theme sync."
  (setq confirm-kill-emacs nil
        auto-revert-interval 1
        auto-revert-verbose nil
        auto-save-visited-interval 1
        save-silently t)
  (setq server-name (format "augment-%d" (emacs-pid)))
  (unless (and (fboundp 'server-running-p) (server-running-p server-name))
    (ignore-errors (server-start)))
  (setq auto-save-visited-predicate
        (lambda ()
          (and buffer-file-name
               (not buffer-read-only)
               (string-match-p "\\\\.md\\\\'" buffer-file-name))))
  (when (fboundp 'auto-save-visited-mode)
    (auto-save-visited-mode 1))
  (when (boundp 'after-focus-change-function)
    (add-function :after after-focus-change-function #'augment--on-focus-change))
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
      auto-revert-verbose nil
      auto-save-visited-interval 1
      save-silently t)
(when (fboundp 'auto-save-visited-mode)
  (auto-save-visited-mode 1))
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
        ps = windows_shell()
        prefix = _windows_env_prefix(home)
        title_line = _ps_quote(f"=== Augment: [{quest.id}] {quest.title} ===")
        hint_line = _ps_quote("退出编辑器后可直接在此运行 lab\\ 下的 Python 实验。")
        emacs_helper_ps = _ps_quote(str(emacs_helper))
        ed_select = (
            f"$ed = {_ps_quote(configured_editor)}; "
            if configured_editor
            else (
                "$ed = if ($env:AUGMENT_EDITOR) { $env:AUGMENT_EDITOR } "
                "elseif ($env:EDITOR) { $env:EDITOR } "
                "elseif ($env:VISUAL) { $env:VISUAL } "
                "else { foreach ($c in 'emacs','micro','nvim','vim','nano','vi') { if (Get-Command $c -ErrorAction SilentlyContinue) { $c; break } } }; "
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
            "} else { Get-Content notes.md }; "
            f"Write-Host ''; Write-Host {title_line}; Write-Host {hint_line}; Get-ChildItem"
        )
        return [ps, "-NoExit", "-Command", script]

    shell = posix_shell()
    prefix = _unix_env_prefix(home)
    banner = (
        f"printf '\\n=== Augment: [{quest.id}] {quest.title} ===\\n"
        "退出编辑器后可直接在此运行 lab/ 下的 Python 实验。\\n\\n'"
    )
    ed_init = (
        f"ed={shlex.quote(configured_editor)}; "
        if configured_editor
        else (
            'ed="${AUGMENT_EDITOR:-${EDITOR:-${VISUAL:-}}}"; '
            'if [ -z "$ed" ]; then '
            'for c in emacs micro nvim vim nano vi; do command -v "$c" >/dev/null 2>&1 && { ed="$c"; break; }; done; '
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
        "else cat notes.md; fi"
    )
    exec_tail = f"exec {shlex.quote(shell)} -l" if Path(shell).name in {"zsh", "bash"} else "exec /bin/sh"
    return [shell, "-lc", f"{prefix}{editor_pick}; {banner}; ls -la; {exec_tail}"]

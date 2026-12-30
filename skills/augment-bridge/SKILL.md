---
name: augment-bridge
description: >-
  Connect personal AI agents (Muse, Antigravity, Gemini CLI, Claude Code, Codex)
  to the user's local Augment learning dojo using four orthogonal atomic CRUD
  primitives (get, create, update, delete) with real-time Herdr sidebar sync.
  Use when the user wants learning recommendations from daily context, wants to
  inspect their mastered/weak topics, or wants an agent to restructure their
  learning tree.
---

# Augment Bridge Skill

This `SKILL.md` lives right beside `learning_profile.md` inside the user's Augment data directory (`~/.local/share/augment/` on macOS, `%LOCALAPPDATA%\augment\` on Windows, or `$AUGMENT_HOME/`). Any agent with access to this folder gets both the live learning profile and the minimal atomic API.

## 1. Read First (Zero-Cost Context)

Always read `learning_profile.md` (~4 KB) before recommending or restructuring anything:
- Check **当前学习中**, **需回炉补强** (weak cards rated Again ≥ 2), **已掌握** (avoid re-explaining basics), and **能力域与课题目录** (strict deduplication).
- For deep detail on any specific node, run `augment _api get <id>` or read `quests/<id>/notes.md`.

## 2. Four Orthogonal Atomic Primitives (`augment _api`)

**Never edit `augment.db`, `ui_state.json`, or `learning_profile.md` directly.** Every `augment _api` write atomically updates SQLite + `ui_state.json` + `learning_profile.md`, so Herdr's sidebar refreshes live within milliseconds.

Unless the user explicitly asked for direct execution, **summarize proposed tree changes in chat and wait for confirmation before running write commands**.

### 1) `get` — Read the tree or a single node
```bash
augment _api get                # Full tree, stats, and due preview (JSON)
augment _api get <id>           # Single node with ancestors, children, cards, and notes_path
```

### 2) `create` — Create any node (`quest`, `domain`, or `goal`)
```bash
# Create a quest with AI-recommended parent (`--parent auto`) or explicit parent ID
augment _api create "<20字内精炼标题>" \
  --kind quest \
  --question "<聚焦动机与实现机制的具体核心问题>" \
  --parent auto \
  [--ref "资料标题::https://..."] \
  [--order <整数>]

# Create a capability domain under root (or another goal)
augment _api create "<能力域名称>" \
  --kind domain \
  --question "<该领域的核心主线问题>" \
  [--parent root] [--id <slug>]

# Create a top-level long-term goal
augment _api create "<长期目标名称>" --kind goal --question "<目标描述>"
```

### 3) `update` — Edit metadata, reparent, reorder, or change node kind in one atomic call
```bash
augment _api update <id> \
  [--title "<新标题>"] \
  [--question "<新核心问题>"] \
  [--parent <new_parent_id|none>] \
  [--kind quest|domain|goal] \
  [--order <整数>] \
  [--ref "资料标题::https://..."] \
  [--replace-refs]
```
- Reparenting (`--parent`) prevents cycles automatically and reconciles both old and new parent `split`/`ready` states.

### 4) `delete` — Remove obsolete nodes safely
```bash
augment _api delete <id>               # Leaf node (fails safely if children exist)
augment _api delete <id> --recursive   # Subtree (ONLY after explicit user confirmation!)
```
- Deleting removes the node from the tree while **preserving `quests/<id>/notes.md` on disk** so handwritten notes are never lost irreversibly.

### 5) `finish` — One-shot atomic wrap-up when the user finishes learning a quest
```bash
augment _coach finish <id> \
  --motivation "<一句话设计动机>" \
  --mechanism "<一句话实现机制>" \
  [--notes-summary "<精炼 Markdown 总结，安全写入 notes.md 且保留用户手写内容>"] \
  [--card "idea::<只含1个问号的问题？>::<≤120字简明答案>"] \
  [--card "structure::<只含1个问号的问题？>::<≤120字简明答案>"]
```
- Atomically updates `notes.md`, creates validated FSRS cards, marks the quest `done`, refreshes Herdr live, and returns a ready-to-sync `heptabase_sync` payload (`action` + `suggested_markdown`).

## 3. Recommendation & Restructuring Principles

1. **Signal over noise**: Recommend at most **1–2** sharp questions framed around **Motivation + Implementation Mechanism** (never vague keywords like "学习 RAG").
2. **Reinforce weak spots first**: Connect the user's live code/papers/conversations to `需回炉补强` gaps or next-level follow-ups on `已掌握` quests.
3. **Never touch `notes.md` unasked** and never run `--recursive` delete without listing every affected node for user approval.

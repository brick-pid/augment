---
name: augment-bridge
description: >-
  Connect personal AI agents (Muse, Antigravity, Gemini CLI, Claude Code, Codex)
  to the user's local Augment learning workspace using the unified `augment _api`
  primitives with real-time Herdr sidebar sync.
  Use when the user wants learning recommendations from daily context, wants to
  inspect their mastered/weak topics, or wants an agent to restructure their
  learning tree.
---

# Augment Bridge Skill

This `SKILL.md` lives right beside `learning_profile.md` inside the user's Augment data directory (`~/.local/share/augment/` on macOS, `%LOCALAPPDATA%\augment\` on Windows, or `$AUGMENT_HOME/`). Any agent with access to this folder gets both the live learning profile and the unified `augment _api` interface.

## 1. Read First (Zero-Cost Context)

Always read `learning_profile.md` (~4 KB) before recommending or restructuring anything:
- Check **当前学习中**, **需回炉补强** (weak cards rated Again ≥ 2), **已掌握** (avoid re-explaining basics), and **能力域与课题目录** (strict deduplication).
- For deep detail on any specific node, run `augment _api get <id>` or read `quests/<id>/notes.md`.

## 2. Unified Internal API (`augment _api`)

**Never edit `augment.db`, `ui_state.json`, or `learning_profile.md` directly.** Every `augment _api` write commits through `unit_of_work()` and atomically updates SQLite + `ui_state.json` + `learning_profile.md`, so Herdr's sidebar refreshes live within milliseconds.

Unless the user explicitly asked for direct execution, **summarize proposed tree changes in chat and wait for confirmation before running write commands**.

<!-- augment:commands:start -->
### 查
- `augment _api get [quest_ref]` — 查看整棵课题树，或传 ID 查看单节点完整上下文、子题与卡片。
- `augment _api due [--limit <LIMIT>]` — 返回到期卡片列表与 FSRS 间隔预览。
- `augment _api suggest-parent <question> [--model <MODEL>]` — 推荐最适合挂载的 1–3 个父节点（离线自动回退本地匹配）。

### 增 / 改 / 删
- `augment _api create <title> [--kind <KIND>] [--question <QUESTION>] [--parent <PARENT>] [--quest-id <QUEST_ID>] [--ref <REF>] [--order <ORDER>]` — 新建 quest / domain / goal 节点并实时同步 Herdr。
- `augment _api update <quest_ref> [--title <TITLE>] [--question <QUESTION>] [--parent <PARENT>] [--kind <KIND>] [--ref <REF>] [--replace-refs] [--order <ORDER>]` — 更新节点标题、问题、父节点、类型、参考资料或排序。
- `augment _api delete <quest_ref> [--recursive]` — 从课题树删除节点（保留磁盘上的 notes.md）。

### 拆题 / 合并 / 收尾
- `augment _api split <quest_ref> --sub <SUB>` — 将课题拆成 2–4 个子题。
- `augment _api merge <quest_ref> --synthesis <SYNTHESIS>` — 子题全部通关后合并回父题。
- `augment _api finish <quest_ref> [--motivation <MOTIVATION>] [--mechanism <MECHANISM>] [--assumptions <ASSUMPTIONS>] [--boundaries <BOUNDARIES>] [--conclusion <CONCLUSION>] [--notes-summary <NOTES_SUMMARY>] [--card <CARD>] [--heptabase-card-id <HEPTABASE_CARD_ID>] [--heptabase-whiteboard-id <HEPTABASE_WHITEBOARD_ID>]` — 一键收尾：写入 notes.md 总结 + 建 FSRS 卡片 + 标记通关 + 返回 Heptabase 载荷。
- `augment _api link-heptabase <quest_ref> --card-id <CARD_ID> [--whiteboard-id <WHITEBOARD_ID>]` — 绑定课题与已同步的 Heptabase 笔记卡 ID。

### 复习
- `augment _api rate <card_id> <rating> [--duration-ms <DURATION_MS>]` — 提交卡片 FSRS 评分。
<!-- augment:commands:end -->

## 3. Recommendation & Restructuring Principles

1. **Signal over noise**: Recommend at most **1–2** sharp questions framed around **Motivation + Implementation Mechanism** (never vague keywords like "学习 RAG").
2. **Reinforce weak spots first**: Connect the user's live code/papers/conversations to `需回炉补强` gaps or next-level follow-ups on `已掌握` quests.
3. **Never touch `notes.md` unasked** and never run `--recursive` delete without listing every affected node for user approval.

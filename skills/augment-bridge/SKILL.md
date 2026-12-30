---
name: augment-bridge
description: >-
  Connect personal AI agents (Muse, Antigravity, Gemini CLI, Claude Code, Codex)
  to the user's local Augment learning dojo. Use when the user asks what they
  should study next, wants learning recommendations based on their daily work,
  code, papers, or conversations, wants to check what they have already mastered
  or need to review in Augment, or wants to add a newly discovered topic into
  Augment without duplicating existing quests.
---

# Augment Bridge Skill

This skill lets any local personal agent read the user's **Augment** learning frontier and recommend high-signal, non-duplicate algorithmic/engineering quests without cluttering the quest tree.

## 1. Read the User's Learning Profile First

This `SKILL.md` lives right alongside `learning_profile.md` inside the user's Augment data directory (any agent with read access to this folder gets both the skill instructions and live profile together):

- **macOS**: `~/.local/share/augment/` (`SKILL.md` + `learning_profile.md`)
- **Windows**: `%LOCALAPPDATA%\augment\` (`SKILL.md` + `learning_profile.md`)
- **Custom override**: `$AUGMENT_HOME/`

Always read `learning_profile.md` before recommending anything (fast, ~4 KB, zero CLI startup). If the file does not exist yet, initialize/refresh it once with `augment --json`.

For deeper context on a specific quest (e.g., to check what nuances the user already understood before proposing a deeper follow-up), read:

- `<augment_home>/quests/<quest_id>/notes.md`
- `<augment_home>/quests/<quest_id>/quest.md`

## 2. How to Recommend High-Signal Topics

Cross-reference the user's **daily context** (recent codebases, papers, debugging sessions, Heptabase notes, or active conversation) against `learning_profile.md`:

1. **Strict deduplication**: Check Sections 1, 4, and 5 of `learning_profile.md`. Never recommend a topic already in `todo`, `active`, or `done` as a basic intro.
2. **Prioritize high-leverage angles**:
   - **Reinforce weak spots (`需回炉补强`)**: If a topic connects to a card rated Again ≥ 2 times, frame a concrete counterexample or intuition-building angle.
   - **Build on mastered nodes (`已掌握`)**: Don't re-explain basics the user already passed; propose a deeper **follow-up** mechanism or cross-system comparison.
   - **Bridge live work to core principles**: Turn concrete engineering friction or paper ideas the user just encountered into a sharp **Motivation + Implementation Mechanism** question (not a vague keyword like "学习 RAG").
3. **Keep recommendations minimal (1–2 candidates)**:
   For each candidate, present:
   - **精炼标题**（≤ 20 字）
   - **核心问题**（一句话问清「为什么这样设计 + 底层机制是什么」）
   - **建议父节点**（从能力域 `domain` 或某个已有 `quest` 中挑选）
   - **推荐理由**（一句话关联到用户当前的上下文或学习画像）

## 3. Add Quests Cleanly (Confirm First)

Unless the user explicitly asks you to add directly (e.g., "直接帮我加进 Augment"), **always propose 1–2 candidates in chat first** and wait for confirmation before writing — never bulk-dump unconfirmed items into the quest tree.

Once confirmed, add via the `augment` CLI (Herdr's sidebar refreshes live automatically):

```bash
# Let Augment's AI recommend and attach to the best parent automatically
augment add "<具体核心问题>" --title "<20字内精炼标题>" --auto --json

# Or attach to a specific domain or parent quest ID from learning_profile.md
augment add "<具体核心问题>" --parent <parent_id> --title "<20字内精炼标题>" --json
```

## 4. Check Due Reviews / Status When Helpful

- If `learning_profile.md` shows `当前到期 > 0`, you may briefly remind the user they have due FSRS cards (`augment review` or `⌘⇧R` in Herdr).
- Never modify `augment.db` directly and never overwrite `<quest_id>/notes.md` without explicit user instruction.

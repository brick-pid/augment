# Augment

A three-column algorithmic-thinking dojo layout for Herdr: on the left sits the Augment quest tree and FSRS due-card panel (`augment-map`), in the center runs `$EDITOR notes.md` (with an interactive shell underneath for `lab/` Python experiments), and on the right runs the interactive Coach terminal (`agy` / Antigravity CLI) that probes understanding, critiques decompositions, verifies merges, and distills flashcards.

![Augment](preview.png)

## What you see

From left to right, the window uses the native system title bar and splits horizontally into two layout blocks (`root` is a `row` with `chrome` background and a 1 px `border` divider that turns `accent` on hover/drag):

1. **Left sidebar (`augment-map`, 296 px, resizable 220–480 px, `chrome` background):**
   - **Header**: Title `Augment 练功房`, subtitle `Coach: agy · N 课题`, `+ 课题` button, and `↻` manual refresh button.
   - **Due-cards banner**: Rounded card showing `到期卡片：N 张` (highlighted with `accent` border/tint when `N > 0`, muted `surface` when cleared), total cards & today's review count, and a `复习` pill button.
   - **Ready-to-merge banner (conditional)**: Shown in `blocked` tint when one or more decomposed parent quests have all children passed (`★ N 个父题子题已通关，待合并回父题`).
   - **Filter strip**: Four filter pills (`全部`, `进行中`, `待合并`, `已通关`).
   - **Scrollable quest tree**: Indented rows (`depth * 12` px) with fold chevrons (`▾`/`▸`), status icons (`○` dim `todo`, `●` accent `in_progress`, `◇` working `decomposed`, `★` blocked `ready_to_merge`, `✓` done `passed`, `✦` done `mastered`), child completion counts (`2/3`), and per-quest due-card badges. The active quest row highlights in `selected`.
   - **Footer**: Truncated core question of the active quest, shortcut reminder (`⌘⇧A 加题 · ⌘⇧R 复习`), and `回默认视图` link back to `main`.
2. **Workspace area (`main`, remaining width, `{ "tab": "active" }`):**
   - Each studied quest lives in its own tab (`[<id>] <title>`) inside the `Augment` space, split side by side with 1 px pane gaps, `accent` focus borders, 0.12 unfocused veil, and 32 px `sheet-pane` headers:
     - **Middle pane (`notes.md`)**: Terminal rooted at `~/.local/share/augment/quests/<id>/`, opening `${EDITOR:-vim} notes.md` and dropping into an interactive login shell for `lab/` Python experiments after exiting the editor.
     - **Right pane (`Coach (agy)`)**: Terminal managed by `herdr-core` (`hc`), running Antigravity CLI (`agy -i ...`) with `~/.local/share/augment/quests/<id>/AGENTS.md` loaded as workspace Coach instructions.
3. **Dialogs (`augment-add` & `augment-review`):**
   - **`augment-add`** (560×380 `dialog` overlay, `popover` background): Toggle between `具体课题` and `长期目标 (--goal)`, focused `Input` box, scrollable parent-node selector, inline error text, and `取消` / `添加并学习` / `添加课题` buttons.
   - **`augment-review`** (640×460 `dialog` overlay, `popover` background): Header with card progress (`1 / N`), card-type badge (`思想卡 · 结论与直觉` in `accent` or `结构卡 · 拆法与合法` in `working`), quest breadcrumb, scrollable question/answer cards, `显示答案 (Space / Enter)` button, and four FSRS rating cards (`1 重来`, `2 困难`, `3 良好`, `4 简单`) with live next-interval previews.

## How it behaves

- **Agent status**: Rendered natively by the shipped `sheet-pane` header on every terminal pane — spinning `working` indicator while Coach is reasoning, `Needs you` pill in `blocked` when Coach awaits tool/confirmation input, `done` dot when a turn finishes in the background, and quiet header when `idle`.
- **Clicks in `augment-map`**:
  - Click any quest row → executes `augment study <id> --json`, switching Herdr to (or creating) that quest's tab in the `Augment` space.
  - Click `▾`/`▸` chevron → toggles subtree folding (persisted in `localStorage` under `augment.map.collapsed`) without switching quests (`cx.stop_propagation()`).
  - Click `+ 课题` → `run("mod.open", { name: "augment-add" })`.
  - Click due-cards banner → `run("mod.open", { name: "augment-review" })`.
  - Click `回默认视图` → `run("layout.switch", { name: "main" })`.
- **Clicks & keys in `augment-add`**: `Enter` submits via `augment add ... --json` and closes the overlay; `Esc` closes the overlay; `添加并学习` additionally calls `augment study <created.id> --json`.
- **Clicks & keys in `augment-review`**: `Space` or `Enter` reveals the answer; keys `1`–`4` (or clicking the 4 rating cards) call `augment _api rate <card_id> <1..4> --duration-ms <ms>` and advance to the next card; `Esc` closes the overlay.
- **Global shortcuts (`keys.json`) & Command Palette**:
  - `cmd-shift-a` / palette `Augment: 添加课题` → opens `augment-add`.
  - `cmd-shift-r` / palette `Augment: 复习到期卡片` → opens `augment-review`.
  - `cmd-b` (in `layout:augment`) → toggles `augment-map`.
  - `cmd-shift-l` (`ctrl-shift-l` on Linux/Windows) → switches back to `main` or other layouts.
- **Live refresh**: `augment-map` watches `~/.local/share/augment` with `watchFolder` (debounced 120 ms) and also refreshes every 15 s while `window()?.visible !== false`.

## Built from

- **Layout (`layouts/augment.json`)**:
  - `root` (`row`, `title: "Augment"`, `preview: "layouts/augment.png"`, `background: "chrome"`, `terminal_padding: [6, 14]`)
    - `augment-map` (`block`, `size: { px: 296 }`, `min: 220`, `max: 480`, `content: { mod: "augment-map" }`)
    - `main` (`block`, `background: "border"`, `content: { tab: "active", pane: { gap: 1, background: "background", border: 1px background, focus: 1px accent, focus_lone: false, veil: 0.12, lone: true, header: { mod: "sheet-pane", program_background: true, height: 32 } } }`)
- **Custom Mods**:
  - `mods/augment-map/` (`place: "none"`, `focusable: true`): calls `exec("augment", ["_api", "state"])`, `exec("augment", ["study", id, "--json"])`, `watchFolder`, `run`, `notify`, `theme`, `home`, `window`, `checking`.
  - `mods/augment-add/` (`place: "none"`, `overlay: dialog 560×380`, `palette` entry): uses `InputState`/`Input`/`ScrollHandle`, calls `exec("augment", ["_api", "state"])`, `exec("augment", ["add", ...])`, `exec("augment", ["study", ...])`, `closeOverlay`, `notify`, `props`, `theme`, `checking`.
  - `mods/augment-review/` (`place: "none"`, `overlay: dialog 640×460`, `palette` entry): uses `ScrollHandle`, calls `exec("augment", ["_api", "due"])`, `exec("augment", ["_api", "rate", ...])`, `closeOverlay`, `props`, `theme`, `checking`.
- **Shipped Mods reused**: `sheet-pane` for terminal pane headers.
- **External programs**: `augment` CLI (installed globally via `uv tool install`), `hc` (`herdr-core`), `${EDITOR:-vim}`, and `agy` (Antigravity CLI, or configured Coach agent).
- **Art**: `preview.png` captured via `herdr-app shot` and copied to `layouts/augment.png`.

## Watch out

- **`checking()` guard**: All three mods call `if (checking()) return;` in `init()` before `exec`, `watchFolder`, `focus()`, or timers so `herdr-app check` stays side-effect free with zero warnings.
- **Pane renaming after `space.new` / `tab.new`**: `herdr-app do space.new` returns `{ space, tab, terminal }` without `pane`; `augment study` reads `herdr-app status`'s `focused_pane` before calling `pane.rename` so the middle pane cleanly displays `notes.md`.
- **Mac `PATH` & `agy` binary**: Ensure `augment` (`~/.local/bin/augment`) and `agy` (`~/.local/bin/agy`) are installed and reachable from login shells.
- **Data directory**: State lives in `~/.local/share/augment` (SQLite `augment.db`, `ui_state.json`, `quests/<id>/`), never inside iCloud Drive.
- **Platform keybindings**: `keys.json` ships macOS `cmd-shift-a` / `cmd-shift-r` / `cmd-b`; Linux/Windows users may bind `ctrl-shift-a` / `ctrl-shift-r` / `ctrl-shift-b` instead.

## Done when

1. `herdr-app check ~/.config/herdr-app/mods/augment-map`, `augment-add`, and `augment-review` all exit 0 with `check passed`.
2. `augment study` switches Herdr to `layout: "augment"`, opens the 3-column window (`augment-map` | `notes.md` | `Coach (agy)`), and `herdr-app status` reports `"errors": []`.
3. Clicking another quest in `augment-map` switches tabs/quests and updates the highlighted active row; clicking a previously opened quest reuses its tab.
4. Command palette (`Augment: 添加课题`, `Augment: 复习到期卡片`) and shortcuts (`cmd-shift-a`, `cmd-shift-r`) open both dialogs cleanly, and submissions/ratings refresh `augment-map` automatically via `watchFolder`.

# Augment

A cross-platform (macOS, Linux, Windows) three-column algorithmic-thinking dojo layout for Herdr: on the left sits the Augment quest tree and FSRS due-card panel (`augment-map`), in the center runs `$EDITOR notes.md` (dropping into an interactive shell for optional `lab/` Python experiments), and on the right runs an interactive Coach coding agent (`agy`, `claude`, `codex`, `pi`, or `gemini`) that probes understanding, critiques decompositions, verifies merges, and distills flashcards.

![Augment](preview.png)

## What you see

From left to right, the window uses the native system title bar and splits horizontally into two layout blocks (`root` is a `row` with `chrome` background and a 1 px `border` divider that turns `accent` on hover/drag):

1. **Left sidebar (`augment-map`, 296 px, resizable 220–480 px, `chrome` background):**
   - **Header**: Title `Augment 练功房`, subtitle `Coach: <agent> · N 课题`, `+ 课题` button, and `↻` manual refresh button.
   - **Due-cards banner**: Rounded card showing `到期卡片：N 张` (highlighted with `accent` border/tint when `N > 0`, muted `surface` when cleared), total cards & today's review count, and a `复习` pill button.
   - **Ready-to-merge banner (conditional)**: Shown in `blocked` tint when one or more decomposed parent quests have all children passed (`★ N 个父题子题已通关，待合并回父题`).
   - **Filter strip**: Four filter pills (`全部`, `进行中`, `待合并`, `已通关`).
   - **Scrollable quest tree**: Indented rows (`depth * 12` px) with fold chevrons (`▾`/`▸`), status icons (`○` dim `todo`, `●` accent `in_progress`, `◇` working `decomposed`, `★` blocked `ready_to_merge`, `✓` done `passed`, `✦` done `mastered`), child completion counts (`2/3`), and per-quest due-card badges. The active quest row highlights in `selected`.
   - **Missing-CLI onboarding card**: If `augment` is not yet installed on the machine, displays the one-line install command (`uv tool install git+https://github.com/brick-pid/augment`) instead of an empty error.
   - **Footer**: Truncated core question of the active quest, OS-aware shortcut reminder (`⌘⇧A 加题 · ⌘⇧R 复习` on macOS; `Ctrl+Shift+A 加题 · R 复习` on Windows/Linux), and `回默认视图` link back to `main`.
2. **Workspace area (`main`, remaining width, `{ "tab": "active" }`):**
   - Each studied quest lives in its own tab (`[<id>] <title>`) inside the `Augment` space, split side by side with 1 px pane gaps, `accent` focus borders, 0.12 unfocused veil, and 32 px `sheet-pane` headers:
     - **Middle pane (`notes.md`)**: Terminal rooted at the quest folder, opening `$EDITOR notes.md` (with automatic editor fallback across macOS, Linux, and Windows PowerShell) and staying in an interactive shell for `lab/` Python experiments after exiting.
     - **Right pane (`Coach (<agent>)`)**: Terminal managed by `herdr-core` (`hc`), running the configured Coach CLI (auto-detected from installed `agy`, `claude`, `codex`, `pi`, `gemini`) with workspace Coach instructions (`AGENTS.md` / `CLAUDE.md` / `GEMINI.md`).
3. **Dialogs (`augment-add` & `augment-review`):**
   - **`augment-add`** (560×380 `dialog` overlay, `popover` background): Toggle between `具体课题` and `长期目标 (--goal)`, focused `Input` box, scrollable parent-node selector, inline error text, and `取消` / `添加并学习` / `添加课题` buttons.
   - **`augment-review`** (640×460 `dialog` overlay, `popover` background): Header with card progress (`1 / N`), card-type badge (`思想卡 · 结论与直觉` in `accent` or `结构卡 · 拆法与合法` in `working`), quest breadcrumb, scrollable question/answer cards, `显示答案 (Space / Enter)` button, and four FSRS rating cards (`1 重来`, `2 困难`, `3 良好`, `4 简单`) with live next-interval previews.

## How it behaves

- **Agent status**: Rendered natively by the shipped `sheet-pane` header on every terminal pane — spinning `working` indicator while Coach is reasoning, `Needs you` pill in `blocked` when Coach awaits input/approval, `done` dot when a turn finishes in the background, and quiet header when `idle`.
- **Clicks in `augment-map`**:
  - Click any quest row → executes `augment study <id> --json`, switching Herdr to (or creating) that quest's tab in the `Augment` space.
  - Click `▾`/`▸` chevron → toggles subtree folding (persisted in `localStorage` under `augment.map.collapsed`) without switching quests (`cx.stop_propagation()`).
  - Click `+ 课题` → `run("mod.open", { name: "augment-add" })`.
  - Click due-cards banner → `run("mod.open", { name: "augment-review" })`.
  - Click `回默认视图` → `run("layout.switch", { name: "main" })`.
- **Clicks & keys in `augment-add`**: `Enter` submits via `augment add ... --json` and closes the overlay; `Esc` closes the overlay; `添加并学习` additionally calls `augment study <created.id> --json`.
- **Clicks & keys in `augment-review`**: `Space` or `Enter` reveals the answer; keys `1`–`4` (or clicking the 4 rating cards) call `augment _api rate <card_id> <1..4> --duration-ms <ms>` and advance to the next card; `Esc` closes the overlay.
- **Global shortcuts (`keys.json`) & Command Palette**:
  - Windows & Linux (`keys.json` defaults): `ctrl-shift-a` → `augment-add`, `ctrl-shift-r` → `augment-review`, `ctrl-shift-b` (in `layout:augment`) → toggle `augment-map`.
  - macOS (`augment install-herdr` automatically maps to native modifiers): `cmd-shift-a` → `augment-add`, `cmd-shift-r` → `augment-review`, `cmd-b` (in `layout:augment`) → toggle `augment-map`.
  - Command Palette (`Augment: 添加课题` and `Augment: 复习到期卡片`) works on every platform without needing custom shortcuts.
- **Live refresh**: `augment-map` watches the exact `augment_home` path returned by `augment _api state` via `watchFolder` (debounced 120 ms) and falls back to 15 s polling while `window()?.visible !== false`.

## Built from

- **Layout (`layouts/augment.json`)**:
  - `root` (`row`, `title: "Augment"`, `preview: "layouts/augment.png"`, `background: "chrome"`, `terminal_padding: [6, 14]`)
    - `augment-map` (`block`, `size: { px: 296 }`, `min: 220`, `max: 480`, `content: { mod: "augment-map" }`)
    - `main` (`block`, `background: "border"`, `content: { tab: "active", pane: { gap: 1, background: "background", border: 1px background, focus: 1px accent, focus_lone: false, veil: 0.12, lone: true, header: { mod: "sheet-pane", program_background: true, height: 32 } } }`)
- **Custom Mods**:
  - `mods/augment-map/` (`place: "none"`, `focusable: true`): calls `exec("augment", ["_api", "state"])`, `exec("augment", ["study", id, "--json"])`, `watchFolder`, `run`, `notify`, `theme`, `window`, `checking`.
  - `mods/augment-add/` (`place: "none"`, `overlay: dialog 560×380`, `palette` entry): uses `InputState`/`Input`/`ScrollHandle`, calls `exec("augment", ["_api", "state"])`, `exec("augment", ["add", ...])`, `exec("augment", ["study", ...])`, `closeOverlay`, `notify`, `props`, `theme`, `checking`.
  - `mods/augment-review/` (`place: "none"`, `overlay: dialog 640×460`, `palette` entry): uses `ScrollHandle`, calls `exec("augment", ["_api", "due"])`, `exec("augment", ["_api", "rate", ...])`, `closeOverlay`, `props`, `theme`, `checking`.
- **Shipped Mods reused**: `sheet-pane` for terminal pane headers.
- **External programs**: `augment` CLI (`uv tool install git+https://github.com/brick-pid/augment`), `hc` (`herdr-core`), system editor (`$EDITOR` / `nvim` / `vim` / `nano`), and any installed Coach CLI (`agy`, `claude`, `codex`, `pi`, or `gemini`).
- **Art**: `preview.png` captured via `herdr-app shot` and copied to `layouts/augment.png`.

## Watch out

- **Cross-platform paths**: `augment-map` never hardcodes `~/.local/share/augment`; it watches `state.augment_home` returned by `augment _api state` (`%LOCALAPPDATA%\augment` on Windows, `${XDG_DATA_HOME:-~/.local/share}/augment` on macOS/Linux, or `$AUGMENT_HOME`).
- **`checking()` guard**: All three mods call `if (checking()) return;` in `init()` before `exec`, `watchFolder`, `focus()`, or timers so `herdr-app check` stays side-effect free with zero warnings.
- **Pane renaming after `space.new` / `tab.new`**: `herdr-app do space.new` returns `{ space, tab, terminal }` without `pane`; `augment study` reads `herdr-app status`'s `focused_pane` before calling `pane.rename` so the middle pane cleanly displays `notes.md`.
- **Windows shell & editor**: On Windows, `augment study` launches PowerShell (`pwsh` or `powershell`) with `-NoExit -Command` instead of `/bin/zsh`; if `$env:EDITOR` is unset and no terminal editor is installed, it displays `quest.md` and leaves the shell ready in the quest folder.
- **Prerequisite CLI**: Installing only the Herdr layout/mods from `herdr.dev/layouts` without the Python CLI shows an in-panel install prompt for `uv tool install git+https://github.com/brick-pid/augment`.

## Done when

1. `herdr-app check` passes on `mods/augment-map`, `mods/augment-add`, and `mods/augment-review` with exit code 0.
2. `augment study` switches Herdr to `layout: "augment"`, opens the 3-column window (`augment-map` | `notes.md` | `Coach`), and `herdr-app status` reports `"errors": []`.
3. Clicking another quest in `augment-map` switches tabs/quests and updates the highlighted active row; clicking a previously opened quest reuses its tab.
4. Command palette (`Augment: 添加课题`, `Augment: 复习到期卡片`) and OS shortcuts open both dialogs cleanly, and submissions/ratings refresh `augment-map` automatically via `watchFolder`.

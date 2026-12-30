# Augment

A macOS & Windows three-column learning and research dojo layout for Herdr: on the left sits the Augment quest tree and "今日" panel (`augment-map`), in the center runs **Emacs** (preferred default, with explicit `emacsclient --eval` save/theme control + 1s auto-save + `gfm-mode`, plus basic support for `micro`/`nvim`/`vim` and an interactive shell for `lab/` experiments), and on the right runs a single interactive Coach CLI agent (`agy`, `claude`, `codex`, `pi`, or `gemini`) launched directly via Herdr `argv` + `hc send`, pulling live context via `augment _api get <id>`, with one-shot `augment _api finish` wrap-up and optional Heptabase MCP sync.

![Augment](preview.png)

## What you see

From left to right, the window uses the native system title bar and pairs two custom themes (`augment-light` & `augment-dark`, declared via `"theme": { "light": "augment-light", "dark": "augment-dark" }`) across two layout blocks (`root` is a `row` with `chrome` background and a 1 px `border` divider that turns `accent` on hover/drag):

1. **Left sidebar (`augment-map`, 296 px, resizable 220–480 px, `chrome` background):**
   - **Header**: `Augment`, subtitle `Coach <agent> · N 课题`, `+ 课题` button, one-click **`☀` / `☾`** light/dark theme toggle (switches Herdr + live Emacs pane in place), and `↻` refresh button.
   - **"今日" card**: Due-card count with `复习` button, today's review count, and either the active quest (`● 当前学习中`, click to scroll/focus in the tree) or the next recommended quest (`下一题建议` + `开始`).
   - **Inline guard banner (conditional)**: Appears when switching quests while Coach is `working` or while an unrecognized editor has `notes.md` open (`取消` / `确认`).
   - **Filter strip**: `全部` / `进行中` / `待合并` / `已通关`.
   - **Scrollable quest tree**: Indented rows (`depth * 12` px) with auto-expanded active ancestors, fold chevrons (`▾`/`▸`), 5 distinct status icons (`○` 未开始 `dim`, `●` 学习中 `accent`, `◇` 已拆题 `working`, `★` 待合并 `blocked`, `✓` 已通关 `done`), `回炉` badge when a card hits 2 consecutive Again ratings, child completion ratio (`2/3`), and card/due count chips.
   - **Minimalist bottom quest bar**: For the currently open quest, shows quiet status + a one-line cue (`聊懂后在右侧说「学会了，提炼总结」自动收尾` — zero redundant button, since telling Coach directly in chat triggers `augment _api finish`: `notes.md` summary preserving handwritten text, 1–2 FSRS cards, `done` transition, and optional Heptabase sync); for other quests, shows `继续原对话` + `新开` when a Coach session is bound, or `开始学习` / `开始合并` otherwise.
   - **Legend & shortcuts footer**: Compact 5-icon status legend, keyboard hint (`j/k 移动 · ↵ 学习 · a 加题 · r 复习`), and `回默认视图`.
2. **Single Dojo workspace (`main`, remaining width, `{ "tab": "active" }`):**
   - The `Augment` space preserves a **single tab named `Study`** across quest switches (closing replaced panes before opening the new Coach pane so every switch produces a clean **50/50 split** without ever closing the tab) with two side-by-side panes (1 px gap, `accent` focus border, 0.12 veil, 32 px `sheet-pane` headers):
     - **Middle pane (`<order> <title>`)**: Terminal rooted at the active quest folder running **Emacs** (preferred default, or persisted via `augment study --editor <name>`). Emacs runs `emacs-augment.el` with a per-PID server (`augment-<pid>`), `gfm-mode` Markdown rendering + zero-dependency fallback, 1s `auto-save-visited-mode`, focus-out save, live Herdr light/dark sync (`emacsclient --eval`, `filenotify`, `SIGUSR1`), and explicit `emacsclient -s augment-<pid> --eval "(augment--save-and-quit)"` on switch; `micro`/`vim`/`nvim` keep basic support. Drops to an interactive shell for `lab/` experiments after editor exit.
     - **Right pane (`Coach · <agent>`)**: Globally at most one live Coach terminal managed by `herdr-core` (`hc`), launched with direct Herdr `argv` + `hc send` in the shared `quests/` root (with one static `AGENTS.md`), automatically resuming each quest's session (`agy --resume <uuid>` with opening-title verification, `claude`/`pi --session-id`).
3. **Dialogs (`augment-add` & `augment-review`):**
   - **`augment-add`** (580×540 `dialog`, `popover` background): `具体课题` / `长期目标` toggle, auto-focused `Input` on `surface` background, `✦ 智能推荐` parent recommendation (via Coach CLI `--output-format json --json-schema` with offline lexical fallback — zero standalone API key needed), parent tree list defaulting to the active quest's capability domain (≥ 6 rows with zero clipping), and `取消` / `添加并学习` / `添加课题`.
   - **`augment-review`** (640×460 `dialog`, `popover` background): Progress badge, `思想卡` / `结构卡` chip, `需回炉` badge when applicable, clickable `前往课题：<title>` link to jump straight to that quest, scrollable Q&A cards, `显示答案` button, and 4 FSRS rating cards (`1 重来`, `2 困难`, `3 良好`, `4 简单`) with live interval previews.

## How it behaves

- **Zero idle polling**: `augment-map` reads `ui_state.json` directly with `readTextFile` and listens with `watchFolder` (filtering strictly for `ui_state.json` changes and comparing raw content before re-rendering). Zero Python processes spawn while idle; a 10 s `readTextFile` fallback activates only if `watchFolder` fails.
- **One-click theme switching**: Clicking `☀` / `☾` runs `augment _api theme <light|dark>`, updating `settings.json`, invoking `app.theme`, and sending `SIGUSR1` (alongside Emacs `filenotify`) so live Emacs panes flip between `modus-operandi` and `modus-vivendi` with transparent `unspecified-bg` without restarting.
- **Single-click vs start**: Clicking a goal or domain toggles fold without launching Coach. Single-clicking a leaf quest selects it for preview; double-click, `Enter`, or clicking `开始学习` / `继续原对话` switches the Single Dojo.
- **Keyboard navigation in `augment-map`**: `j`/`k` (or `↑`/`↓`) moves selection and scrolls into view; `Enter` starts study (or toggles fold); `←`/`→` (or `h`/`l`) folds/expands or jumps parent/child; `a` opens `augment-add`; `r` opens `augment-review`.
- **Keyboard in dialogs**: `augment-add` focuses its text input immediately (`Enter` submits, `Esc` blurs and closes). `augment-review` focuses immediately (`Space`/`Enter` reveals answer, `1`–`4` submits FSRS rating, `Esc` closes).
- **Agent status**: Shown natively by `sheet-pane` headers (`working` spinner, `blocked` badge, `done` dot, `idle` quiet header).
- **Global shortcuts (`keys.json`) & Command Palette**: `cmd-shift-a` / `cmd-shift-r` / `cmd-b` on macOS (`ctrl-shift-a` / `ctrl-shift-r` / `ctrl-shift-b` on Windows), plus `Augment: 添加课题` and `Augment: 复习到期卡片` in the Command Palette.

## Built from

- **Layout (`layouts/augment.json`)**: `root` (`row`, `theme: { light: "augment-light", dark: "augment-dark" }`, `chrome` bg) → `augment-map` (`block`, 296 px, min 220, max 480) + `main` (`block`, `{ tab: "active" }` with `sheet-pane` 32 px headers).
- **Themes (`themes/augment-light.json`, `themes/augment-dark.json`)**: Paired warm-paper light and obsidian dark palettes with tuned 16-color ANSI tables and semantic UI tokens.
- **Custom Mods (v0.12.0, pure semantic `theme()` colors only)**:
  - `mods/augment-map/` (`main.js` + `lib.js`, `focusable: true`): `readTextFile`, `watchFolder`, `exec` (writes & theme toggle only), `terminals`, `nextCommand`, `run`, `notify`, `theme`, `home`, `window`, `checking`.
  - `mods/augment-add/` (`overlay: dialog 580×540`, `palette` entry): `readTextFile`, `exec`, `closeOverlay`, `notify`, `props`, `theme`, `home`, `window`, `checking`.
  - `mods/augment-review/` (`overlay: dialog 640×460`, `palette` entry): `exec`, `closeOverlay`, `notify`, `props`, `theme`, `checking`.
- **Shipped Mods reused**: `sheet-pane`.
- **External programs**: `augment` CLI (`uv tool install git+https://github.com/brick-pid/augment`), `hc` (`herdr-core`), system editor (`emacs`, `micro`, `nvim`, `vim`), and any installed Coach CLI (`agy`, `claude`, `codex`, `pi`, `gemini`).

## Watch out

- **SQLite WAL feedback loop**: Never call `augment` CLI from a `watchFolder` handler on the database directory — opening SQLite touches `-wal`/`-shm` files and triggers infinite loops. Read `ui_state.json` via `readTextFile` and ignore non-snapshot watch events.
- **50/50 split preservation**: Always close previous panes *after* opening the new notes pane and *before* opening the new Coach pane, so the single tab stays alive while the new notes pane expands to 100% before splitting 50/50 with Coach.
- **Emacs signal safety**: Never send `SIGUSR2` to GNU Emacs (it triggers `debug-on-event` / `Quit`); use `SIGUSR1` + `file-notify-add-watch` on `settings.json` for live light/dark theme sync.
- **Hybrid light/dark themes (`win98`)**: Use `theme().surface` (not `theme().background`, which is the terminal background and stays black in Win98) for text inputs so foreground ink remains legible across dark, light, and Win98 themes.
- **Mod & theme auto-sync**: `augment study` checks installed theme files and each `mod.json` `"version"` against the packaged assets and auto-updates when out of date.
- **`checking()` guard**: All three mods guard `init()` side effects with `if (checking()) return;`.

## Done when

1. Idle for 60 seconds with `augment-map` visible: 0 `augment` process launches, and idle Herdr CPU matches `main` layout within 2 percentage points.
2. Unsaved edits in Emacs / micro / Vim `notes.md` survive quest switching intact while preserving the single `Study` tab (`tab_id` unchanged), 50/50 Notes/Coach split, and ≤ 1 live Coach.
3. All three mods pass `herdr-app check` and render cleanly across `augment-light`, `augment-dark`, `graphite`, `paper`, and `win98` themes with zero hardcoded hex colors in mod JS.
4. `augment-add` shows ≥ 6 parent options without clipping and supports AI parent recommendation via Coach CLI structured output (with offline local fallback).

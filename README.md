# Augment

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

运行在 **Herdr 桌面版**（支持 **macOS / Linux / Windows**）上的算法思想练功房，聚焦 **Agent / Harness 算法思想**与**信息论等理论基础**（不涉及训练和 Infra）。

![Augment Preview](herdr/preview.png)

## 快速安装（macOS / Linux / Windows 通用）

前置依赖：[Herdr 桌面版](https://herdr.dev/)、[uv](https://docs.astral.sh/uv/)，以及任意一个终端 Coding Agent（支持 `agy` / Antigravity CLI、`claude`、`codex`、`pi`、`gemini`）。

### 一键安装

```bash
# 1. 直接从 GitHub 安装全局 augment 命令行（内置 quests_seed 与 herdr 扩展）
uv tool install git+https://github.com/brick-pid/augment

# 2. 自动安装 Herdr Layout 与三个 Mod，并确认合并当前系统对应的快捷键
augment install-herdr
```

<details>
<summary>从源码安装（本地开发 / 自定义课题树）</summary>

```bash
git clone https://github.com/brick-pid/augment.git
cd augment
uv tool install --editable .
augment install-herdr
```

</details>

### 各平台默认路径与快捷键

| 平台 | 数据目录（可用 `AUGMENT_HOME` 覆盖） | Herdr 配置目录（可用 `HERDR_APP_HOME` 覆盖） | 默认快捷键（加题 / 复习 / 折叠左栏） |
| :--- | :--- | :--- | :--- |
| **macOS** | `~/.local/share/augment` | `~/.config/herdr-app` | `⌘⇧A` / `⌘⇧R` / `⌘B` |
| **Linux** | `${XDG_DATA_HOME:-~/.local/share}/augment` | `~/.config/herdr-app` | `Ctrl+Shift+A` / `Ctrl+Shift+R` / `Ctrl+Shift+B` |
| **Windows** | `%LOCALAPPDATA%\augment` | `%APPDATA%\herdr-app` | `Ctrl+Shift+A` / `Ctrl+Shift+R` / `Ctrl+Shift+B` |

> 也可以在任意平台通过 Herdr 命令面板直接搜索 `Augment: 添加课题` 或 `Augment: 复习到期卡片` 打开弹窗。

## 常用命令

| 命令 | 作用 |
| :--- | :--- |
| `augment` | 显示当前课题、到期卡片数、待合并父题与完整课题树 |
| `augment add "问题..." [--parent id] [--goal]` | 添加课题或顶层长期目标，挂到课题树上 |
| `augment study [id] [--lab] [--agent ...]` | 切入 Herdr 三栏练功 Layout（不带 id 继续上次） |
| `augment review [--minutes 2]` | 复习到期卡片（FSRS 调度，默认 2 分钟） |
| `augment install-herdr` | 安装/更新 Herdr Layout、三个 Mod 并确认合并快捷键 |

### 选择 Coach Agent

首次初始化会自动检测本机已安装的 Coding Agent（优先顺序：`agy` → `claude` → `codex` → `pi` → `gemini`），也可以随时通过参数或环境变量切换：

```bash
augment study --agent agy      # Antigravity CLI
augment study --agent claude   # Claude Code
augment study --agent codex    # OpenAI Codex CLI
augment study --agent pi       # Pi
augment study --agent gemini   # Gemini CLI
```

## 练功主线

```mermaid
flowchart TD
    A["课题"] --> B["尝试理解"]
    B --> C{"讲回去"}
    C -- 通过 --> F["合并回父题"]
    C -- 卡住 --> D["拆成子题"]
    D --> E["逐个解决子题"]
    E --> F
    F --> G["提炼卡片"]
    G --> H["间隔复习"]
```

1. **尝试理解与讲回去**：中栏在 `$EDITOR` 中打开 `notes.md`（退出编辑器后可直接在同目录运行 `lab/` 下的 Python 实验），右栏用自己的话讲给 Coach 听；Coach 默认只追问、只指出漏洞。
2. **卡住就拆题**：由你提出拆法，Coach 点评并经你确认后调用 `augment _coach split` 拆成子题。
3. **合并回父题**：子题全部通关后父题自动变为 `ready_to_merge`；回到父题用子结论推出父结论再讲回去一次，确认后调用 `augment _coach merge`。
4. **提炼卡片与 FSRS 复习**：提炼**思想卡**（结论与直觉）与**结构卡**（拆法与合法），用 `augment review` 或 Herdr 弹窗每天复习 2 分钟。

## 分享到 Herdr 社区（`herdr.dev/layouts`）

本仓库中的 [herdr/](herdr/) 目录严格遵循 Herdr 社区 Layout 规范，包含：
- `herdr/layouts/augment.json`
- `herdr/mods/augment-map/`、`herdr/mods/augment-add/`、`herdr/mods/augment-review/`
- `herdr/keys.json`
- `herdr/RECIPE.md`
- `herdr/preview.png`

仓库已添加 GitHub topic `herdr-layout`，可被 [herdr.dev/layouts](https://herdr.dev/layouts) 收录，也可以直接把仓库链接分享给其他 Herdr 用户或 Agent 按 `herdr/RECIPE.md` 安装。

## 开发与测试

```bash
uv sync
uv run pytest -v
```

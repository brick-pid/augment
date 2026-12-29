# Augment

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

运行在 **Herdr 桌面版**（支持 **macOS / Linux / Windows**）上的算法思想练功房，聚焦 **Agent / Harness 算法思想**与**信息论等理论基础**（不涉及训练和 Infra）。

![Augment Preview](herdr/preview.png)

## 快速安装（macOS / Linux / Windows 通用）

前置依赖：[Herdr 桌面版](https://herdr.dev/)、[uv](https://docs.astral.sh/uv/)，以及任意一个终端 Coding Agent（默认 `agy` / Antigravity CLI，也支持 `claude`、`codex`、`pi`、`gemini`）。

```bash
# 1. 从 GitHub 安装全局 augment 命令行（内置种子课题与 Herdr 扩展）
uv tool install git+https://github.com/brick-pid/augment

# 2. 首次启动会自动安装/同步 Herdr Layout 与三个 Mod（也可按需运行安装快捷键）
augment study
```

如需合并全局快捷键（`⌘⇧A` / `⌘⇧R` 或 Windows/Linux 的 `Ctrl+Shift+A` / `Ctrl+Shift+R`），执行一次 `augment install-herdr` 并确认即可；不绑快捷键也可以随时通过 Herdr 命令面板打开 `Augment: 添加课题` 与 `Augment: 复习到期卡片`。

<details>
<summary>从源码开发（macOS iCloud 目录请把 .venv 放在 iCloud 之外）</summary>

```bash
git clone https://github.com/brick-pid/augment.git
cd augment
# 避免 macOS iCloud 给 .venv 内的 .pth 文件打上 UF_HIDDEN 标记
export UV_PROJECT_ENVIRONMENT="$HOME/.local/share/uv-envs/augment"
uv sync
uv tool install --editable .
uv run pytest -v
```

</details>

## 四个用户命令

用户只需要记住 4 个命令：

| 命令 | 作用 |
| :--- | :--- |
| `augment` | 显示当前状态、今日建议、到期卡片与课题树 |
| `augment add "问题..." [--parent id] [--goal]` | 添加课题或顶层长期目标 |
| `augment study [id] [--lab] [--agent ...]` | 切入 Herdr 单练功房学习；不带 id 继续上次 |
| `augment review [--minutes 2]` | 复习到期卡片（FSRS 调度，默认 2 分钟） |

拆题、讲回去检验、合并回父题、提炼卡片与搁置/恢复都在和 Coach 的对话里完成，由 Coach 在你确认后调用内部接口更新状态。

## 练功主线与设计约束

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

- **单练功房架构**：Augment 空间全局只维护一个「练功房」Tab 和最多一个存活的 Coach 进程；切换课题时自动重启 Coach 并按最新状态生成开场白（正常练功 / 合并检验 / 回炉复盘 / 超 30 分钟拆题提醒）。如果 Coach 正在回答，切换前先弹出确认。
- **六态状态机**：`todo`（未开始）→ `active`（学习中）→ `split`（已拆题）→ `ready`（待合并，子题全部通关时系统自动计算）→ `done`（已通关），以及 `parked`（已搁置）。有子题的课题禁止直接 `pass`，必须等全部子题通关后用 `merge` 合并。
- **四维讲回去检验**：Coach 每次按「机制、动机、假设、边界」四维给出缺口清单，四项讲清才建议通关。
- **卡片质量门禁与回炉联动**：优先从讲回去中卡住或出错的地方提炼**思想卡**与**结构卡**；问题严格只包含 1 个问号、答案不超过 120 字。连续两次评「重来」的卡片会自动标记课题「需回炉」，下次进入该课题时 Coach 先针对薄弱卡片追问。
- **零空闲轮询**：左栏 `augment-map` 直接通过 `readTextFile` 读取 `ui_state.json` 并用 `watchFolder` 增量监听，空闲时每分钟 `augment` 进程启动次数为 0。

## 课题树键盘操作

在 `augment-map` 获得焦点时支持完整键盘操作：

- `j` / `k`（或 `↑` / `↓`）：上下移动选中课题
- `Enter`：开始学习选中课题（能力域与长期目标为折叠/展开）
- `←` / `→`（或 `h` / `l`）：折叠 / 展开分组或跳转父子节点
- `a`：打开添加课题弹窗
- `r`：打开间隔复习弹窗

## 各平台默认路径与快捷键

| 平台 | 数据目录（`AUGMENT_HOME` 可覆盖） | Herdr 配置目录（`HERDR_APP_HOME` 可覆盖） | 默认快捷键（加题 / 复习 / 折叠左栏） |
| :--- | :--- | :--- | :--- |
| **macOS** | `~/.local/share/augment` | `~/.config/herdr-app` | `⌘⇧A` / `⌘⇧R` / `⌘B` |
| **Linux** | `${XDG_DATA_HOME:-~/.local/share}/augment` | `~/.config/herdr-app` | `Ctrl+Shift+A` / `Ctrl+Shift+R` / `Ctrl+Shift+B` |
| **Windows** | `%LOCALAPPDATA%\augment` | `%APPDATA%\herdr-app` | `Ctrl+Shift+A` / `Ctrl+Shift+R` / `Ctrl+Shift+B` |

## 分享到 Herdr 社区

[herdr/](herdr/) 目录符合 [herdr.dev/layouts](https://herdr.dev/layouts) 规范（含 `layouts/augment.json`、三个 `mods/`、`keys.json`、`RECIPE.md` 与 `preview.png`），仓库已带 `herdr-layout` topic。

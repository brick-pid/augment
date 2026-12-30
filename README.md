# Augment

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

运行在 **Herdr 桌面版**（支持 **macOS / Windows**）上的算法思想练功房，聚焦 **Agent / Harness 算法思想**与**信息论等理论基础**（不涉及训练和 Infra）。

![Augment Preview](herdr/preview.png)

## 快速安装（macOS / Windows）

前置依赖：[Herdr 桌面版](https://herdr.dev/)、[uv](https://docs.astral.sh/uv/)，以及任意一个终端 Coding Agent（默认 `agy` / Antigravity CLI，也支持 `claude`、`codex`、`pi`、`gemini`）。

```bash
# 1. 从 GitHub 安装全局 augment 命令行（内置种子课题与 Herdr 扩展）
uv tool install git+https://github.com/brick-pid/augment

# 2. 首次启动会自动安装/同步 Herdr Layout 与三个 Mod（也可按需运行安装快捷键）
augment study
```

如需合并全局快捷键（macOS 的 `⌘⇧A` / `⌘⇧R` / `⌘B`，或 Windows 的 `Ctrl+Shift+A` / `Ctrl+Shift+R` / `Ctrl+Shift+B`），执行一次 `augment install-herdr` 并确认即可；不绑快捷键也可以随时通过 Herdr 命令面板打开 `Augment: 添加课题` 与 `Augment: 复习到期卡片`。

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
| `augment add "问题..." [--parent id] [--auto] [--goal]` | 添加课题或顶层长期目标；不指定父节点时支持 AI 智能推荐 |
| `augment study [id] [--lab] [--agent ...] [--editor ...]` | 切入 Herdr 单练功房学习；不带 id 继续上次；`--editor` 可切换并记住中栏编辑器（如 `emacs`、`micro`、`nvim`、`vim`） |
| `augment review [--minutes 2]` | 复习到期卡片（FSRS 调度，默认 2 分钟） |

拆题、讲回去检验、合并回父题、提炼卡片与搁置/恢复都在和 Coach 的对话里完成，由 Coach 在你确认后调用内部接口更新状态。

## AI 智能推荐父节点（可选）

添加具体课题时，在 `augment-add` 弹窗中输入问题后会自动（或点击「✦ 智能推荐」）推荐最合适的 1–3 个挂载父节点并附带理由；命令行运行 `augment add "问题..."`（或加 `--auto`）同样支持。

- **默认模型**：`gemini-4-helium`（可通过环境变量 `AUGMENT_GEMINI_MODEL=neon` 切换为 `gemini-4-neon`）。
- **API Key 配置（任选其一，请勿提交到仓库）**：
  - 将单行 Google API Key 放入 `~/.local/share/augment/.key`（Windows：`%LOCALAPPDATA%\augment\.key`），或设置 `AUGMENT_API_KEY_FILE` / `GEMINI_API_KEY` / `GOOGLE_API_KEY`。
  - 未配置 Key 或离线时，自动回退到本地关键词匹配，不影响正常使用。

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

- **课题与 Coach 会话绑定**：每个课题自动绑定对应的 Coach CLI 会话 ID（`agy` 自动捕获并 `--resume <id>`，`claude`/`pi`/`gemini`/`codex` 均支持恢复）。完成并跳到下一题后，以后双击历史课题会直接恢复原来的对话接着聊；如需全新对话，可点左下角「新开」或传 `--new-session`。
- **自然对话一键收尾（极简无多余按钮）**：在右栏与 Coach 聊懂后，直接对 Coach 说一句「**学会了，提炼总结**」，Coach 即一次性把核心动机与实现机制总结写入中栏 `notes.md`（保留手写内容，Vim 自动 `autoread` 实时刷新）、提炼 1–2 张复习卡片存入 FSRS 库、标记本节 `✓ 已通关`，并在 `heptabase-mcp` 可用时同步到 Heptabase；左栏只保留最干净的状态与课题切换入口。
- **可选 Heptabase 同步（零侵入）**：若你的 Coach CLI（如 `agy` / `claude`）已配置 `heptabase-mcp`，在对话中让 Coach 提炼总结时会自动将本课题整理成 1 张 Heptabase 笔记卡（含动机、实现机制与核心问答），按你 Heptabase 里的 Space Instructions 放入最匹配的 `Topics` 子白板并记录卡片 ID；后续补充讨论再提炼总结会原地更新原卡，不会重复建卡。未配置 Heptabase MCP 时自动跳过。
- **黑白双主题一键切换**：内置 `augment-light`（优雅暖白）与 `augment-dark`（深邃暗黑）两套 Herdr 主题（同步匹配终端 16 色 ANSI 调色板与中栏 Emacs `modus-operandi`/`modus-vivendi` 配色）。点击左栏顶部 `☀ / ☾` 图标（或运行 `augment _api theme light|dark|toggle`）即可实时切换整套界面及运行中的 Emacs 笔记窗格。
- **单练功房与笔记保护**：Augment 空间全局只保留一个「练功房」Tab（切换课题时不关闭 Tab，仅替换内部窗格）和最多一个存活的 Coach 进程。中栏编辑器默认自动选择 `micro`/`nvim`/`vim`/`nano`/`vi`，也可通过 `augment study --editor emacs`（或 `AUGMENT_EDITOR` / `$EDITOR`）切换为 **Emacs**（终端 `-nw` 模式，自动启用 `global-auto-revert-mode` 实时同步 Coach 总结）。切换或完成前自动为 `emacs`/`emacsclient`/`micro`/`vim`/`nvim` 安全保存并退出未存盘的 `notes.md`；遇到其它编辑器则弹窗确认，保存失败或取消时中止操作。
- **Coach 行为约束**：Coach 默认使用 Auto 模式，执行任何 `augment _coach` 写命令前必须先列出拟变更内容并等待用户确认；平时讨论不乱改 `notes.md`，仅在用户要求收尾时协助起草总结。
- **六态状态机**：`todo`（未开始）→ `active`（学习中）→ `split`（已拆题）→ `ready`（待合并，子题全部通关时系统自动计算）→ `done`（已通关），以及 `parked`（已搁置）。根课题与能力域初始状态为 `split`，命令行 `study` 拒绝直接启动分组节点。
- **核心双维讲回去检验**：通关聚焦「动机（Motivation）」与「实现机制（Mechanism）」两项核心，保持互动探讨而不强迫一次性背诵长总结；假设与边界留作可选 follow-up 追问。
- **卡片质量门禁与回炉联动**：优先从讲回去中卡住或出错的地方提炼**思想卡**与**结构卡**；问题严格只包含 1 个问号、答案不超过 120 字。连续两次评「重来」的卡片会自动标记课题「需回炉」，下次进入该课题时 Coach 先针对薄弱卡片追问。
- **零空闲轮询**：左栏 `augment-map` 直接通过 `readTextFile` 读取 `ui_state.json` 并用 `watchFolder` 增量监听，空闲时每分钟 `augment` 进程启动次数为 0。

## 课题树键盘操作

在 `augment-map` 获得焦点时支持完整键盘操作：

- `j` / `k`（或 `↑` / `↓`）：上下移动选中课题
- `Enter`：开始学习选中课题（能力域与长期目标为折叠/展开）
- `←` / `→`（或 `h` / `l`）：折叠 / 展开分组或跳转父子节点
- `a`：打开添加课题弹窗
- `r`：打开间隔复习弹窗

## 与 Personal Agent 联动（Muse / Gemini / Antigravity / Claude）

Augment 每次状态变化时都会在本地数据目录自动同步两份给外部 Agent 读取的文件，放在同一个目录下，任意 Agent 访问该目录即可同时读到使用协议与最新学习状态：

- **macOS**：`~/.local/share/augment/`（`SKILL.md` + `learning_profile.md`）
- **Windows**：`%LOCALAPPDATA%\augment\`（`SKILL.md` + `learning_profile.md`）

只需把该目录交给你的 Personal Agent，Agent 就能通过 `SKILL.md` 与 `learning_profile.md` 低成本读取你的学习前沿、结合日常上下文推荐不重复的高价值问题，并通过 4 个正交原子命令（`augment _api get / create / update / delete`）安全地增删改查和重构整棵学习树，每次变更都会实时反映在 Herdr 左侧栏。

## 平台支持与默认路径

| 平台 | 数据目录（`AUGMENT_HOME` 可覆盖） | Herdr 配置目录（`HERDR_APP_HOME` 可覆盖） | 默认快捷键（加题 / 复习 / 折叠左栏） | 验证状态 |
| :--- | :--- | :--- | :--- | :--- |
| **macOS** | `~/.local/share/augment` | `~/.config/herdr-app` | `⌘⇧A` / `⌘⇧R` / `⌘B` | 已在真机端到端验证 |
| **Windows** | `%LOCALAPPDATA%\augment` | `%APPDATA%\herdr-app` | `Ctrl+Shift+A` / `Ctrl+Shift+R` / `Ctrl+Shift+B` | 路径、PowerShell 命令构造与快捷键合并已由单元测试覆盖，尚未在 Windows 真机端到端实测 |

## 分享到 Herdr 社区

[herdr/](herdr/) 目录符合 [herdr.dev/layouts](https://herdr.dev/layouts) 规范（含 `layouts/augment.json`、三个 `mods/`、`keys.json`、`RECIPE.md` 与 `preview.png`），仓库已带 `herdr-layout` topic。

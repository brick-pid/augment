# Augment

[![License: MITNC-1.0](https://img.shields.io/badge/License-MITNC--1.0-red.svg)](LICENSE)

运行在 **[Herdr 桌面版](https://herdr.dev/)**（支持 **macOS / Windows**）上的极简三栏研究与学习工作台。

- 背闪卡能记住定义，但说不清**为什么这样设计**；
- 问 Agent 能得到漂亮的解释，但**自己推一遍就卡住**。

Augment 用三栏结构让理解真正沉淀下来：

- **左栏（课题树）**：`augment-map` 展示结构化课题树、今日复习与进度，纯文件监听零空闲轮询，右上角 `☀ / ☾` 一键切换黑白双主题。
- **中栏（笔记与实验）**：打开课题目录的 `notes.md`（原生支持 **Emacs / micro / Neovim / Vim**，自动热重载与切题安全保存），退出编辑器后直接停留在终端做 `lab/` 实验。
- **右栏（对话 Agent）**：接入你本地的终端 Coding Agent（默认 **Antigravity CLI `agy`**，也支持 `claude`、`codex`、`pi`、`gemini`），按课题自动绑定并恢复历史会话，采用**具体场景 / case 驱动的苏格拉底式循循善诱**与你一起想透问题。

![Augment Preview](herdr/preview.png)

## 快速开始（macOS / Windows）

前置依赖：[Herdr 桌面版](https://herdr.dev/)、[uv](https://docs.astral.sh/uv/)，以及任意一个终端 Coding Agent（默认 `agy`）。

```bash
# 1. 从 GitHub 安装全局 augment 命令（内置种子课题、Herdr Layout/Mod/双主题与 Agent Skill）
uv tool install git+https://github.com/brick-pid/augment

# 2. 启动工作台（首次运行自动安装/同步 Herdr Layout、三个 Mod 与黑白双主题）
augment study
```

如需合并全局快捷键（macOS：`⌘⇧A` 加题 / `⌘⇧R` 复习 / `⌘B` 折叠左栏；Windows：`Ctrl+Shift+A/R/B`），执行一次 `augment install-herdr` 确认即可；不绑快捷键也可随时通过 Herdr 命令面板打开 `Augment: 添加课题` 与 `Augment: 复习到期卡片`。

<details>
<summary>从源码开发（macOS iCloud 目录建议把 .venv 放在 iCloud 之外）</summary>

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

## 四个核心命令

用户日常只需要记住 4 个命令：

| 命令 | 作用 |
| :--- | :--- |
| `augment` | 查看当前进度、今日建议、到期卡片与课题树 |
| `augment add "问题..." [--parent id] [--auto] [--goal]` | 添加课题或长期目标；不指定父节点时支持 AI 智能推荐 |
| `augment study [id] [--editor ...] [--agent ...] [--lab] [--new-session]` | 进入 Herdr 学习工作区；不带 `id` 继续上次 |
| `augment review [--minutes 2]` | 复习到期卡片（FSRS 间隔重复调度，默认 2 分钟） |

拆题、合并回父题、写总结、提炼复习卡与 Heptabase 同步都在右侧与 Agent 的自然对话里完成。

## 核心特性

### 1. 场景驱动的苏格拉底对话 + 自然对话一键收尾
- **带 Case 的循循善诱**：工作区只维护一份静态共享的 `quests/AGENTS.md`，Coach 开场时按需执行 `augment _api get <id>` 拉取实时上下文并阅读 `notes.md`，优先用**具体场景、真实 case 或反例 + 1 个聚焦问题**引导推导（不纯抛抽象反问、不急着剧透结论）；当你主动要求查资料、讲概念或写代码时则直接给出清晰回答。
- **按课题绑定并恢复会话**：每个课题独立绑定 Coach CLI 会话 ID（`agy` 自动捕获并校验标题前缀匹配开场白后 `--resume <id>`，`claude`/`pi` 直接预分配 `--session-id <uuid>`，`gemini`/`codex` 亦支持恢复）。学完跳到下一题后，以后双击历史课题会无缝回到原来的对话接着聊；如需全新对话，点左下角「新开」或传 `--new-session`。
- **说一句「学会了，提炼总结」自动收尾（极简无多余按钮）**：聊透核心**动机（Motivation）**与**实现机制（Mechanism）**后，直接在右侧对 Agent 说「学会了，提炼总结」，Agent 会调用单一原子接口 `augment _api finish <id>` 一次性完成：
  1. 以 `<!-- augment:summary:start/end -->` 标记区幂等写入/更新 `notes.md` 总结（**完整保留你手写的笔记内容**，中栏编辑器自动热重载）；
  2. 提炼 1–2 张核心复习卡片（思想卡 `idea` / 结构卡 `structure`，质量门禁严格 1 个问号、答案 ≤ 120 字）存入本地 FSRS 复习库；
  3. 标记本节 `✓ 已通关` 并实时刷新 Herdr 左栏与 `learning_profile.md`；
  4. 若当前 Agent 会话已挂载 `heptabase-mcp`，自动按你的 Space Instructions 创建 1 张 Heptabase 笔记卡并放入最匹配的 `Topics` 子白板（已同步过的课题则原地更新，绝不重复建卡；未配置时自动跳过）。

### 2. 黑白双主题与多编辑器原生支持
- **黑白双主题一键切换**：内置 `augment-light`（护眼暖白纸底 `#fafaf7` + 墨黑字）与 `augment-dark`（深邃黑曜石底 `#121316` + 柔白字）两套 Herdr 主题，同步调校了终端 16 色 ANSI 调色板与中栏 Emacs 配色。点击左栏顶部 **`☀` / `☾`** 图标（或运行 `augment _api theme light|dark|toggle`）即可实时切换，已打开的 Emacs 笔记窗格无需重启即可原位换色。
- **中栏编辑器（Emacs 首选）与安全保存**：
  - 默认优先自动探测 **`emacs`**（次选 `micro → nvim → vim → nano → vi`），也可通过 `augment study --editor emacs` 固定偏好（传 `auto` 恢复自动探测），或设置 `AUGMENT_EDITOR` / `$EDITOR` / `$VISUAL`。
  - **Emacs 一等支持**：终端 `-nw` 模式自动加载 `emacs-augment.el` 并启动独立命名 Server（`augment-<pid>`），启用 `gfm-mode` Markdown 渲染（未装 `markdown-mode` 时自动回退内置零依赖高亮）、**停笔 1 秒及失焦自动保存**（`auto-save-visited-mode`）、1 秒 `global-auto-revert-mode` 热重载（收到 Coach 总结时自动滚屏定位到 `## 提炼总结`）；收尾落盘、切题保存退出与黑白主题切换均优先通过明确的 **`emacsclient -s augment-<pid> --eval`** 接口执行（零按键注入，跨平台同步 `modus-operandi`/`modus-vivendi`）。
  - **micro / Vim / Neovim 基础支持**：保留开箱可用的软换行/自动重载与基本切题保存；遇到未识别编辑器会弹窗确认，保存失败立即中止切题防丢稿。
- **单工作区 & 稳定 50/50 分屏**：全局只维护一个 `Study` Tab（切题不关 Tab）与最多一个存活的 Coach 进程；切题时先清理旧窗格再居中二分，保证每次打开都是整洁的 **50% 笔记 | 50% 对话**，中栏标题自动带树序号（如 `1.1 课题标题`）。

### 3. 五态学习闭环、AI 父节点推荐与 FSRS 回炉
```mermaid
flowchart TD
    A["课题 (todo / active)"] --> B["结合场景与 Agent 探讨"]
    B --> C{"想透动机与机制？"}
    C -- 聊透 --> D["说「学会了，提炼总结」"]
    C -- 范围太大 --> E["拆成 2–4 个子题 (split)"]
    E --> F["逐个攻克子题 → 自动待合并 (ready)"]
    F --> D
    D --> G["notes.md + FSRS 卡片 + 可选 Heptabase"]
    G --> H["FSRS 间隔复习 (连续 2 次重来 → 自动标记回炉)"]
```

- **两类精选复习卡**（每卡只问 1 件事，答案 ≤ 120 字，FSRS 调度每天复习 2 分钟）：
  - **思想卡 (`idea`)** 记结论与直觉 — 例：*问：IB 目标 $\min I(X;T) - \beta I(T;Y)$ 中，$\beta$ 增大时 $T$ 更偏向什么？答：保留更多关于 $Y$ 的信息，压缩变弱。*
  - **结构卡 (`structure`)** 记拆法与合法 — 例：*问：Agent 的长期记忆可以拆成哪几块？如何合并？答：写入、组织、读取、维护；读取场景决定写入和组织方式。*

- **AI 智能父节点推荐（免单独 API Key）**：在 `augment-add` 弹窗或 `augment add "问题..."` 中直接调用当前 Coach CLI 的结构化单次输出（如 `agy --output-format json --json-schema` / `claude -p --json-schema`），复用已有登录态推荐 1–3 个最匹配的父节点与标题；离线或 CLI 不可用时自动回退本地关键词匹配。
- **FSRS 间隔复习与回炉联动**：连续两次评「重来」的卡片会自动给对应课题挂上「回炉」标记，下次进入该课题时 Agent 优先结合反例带你重新理清薄弱点。
- **零空闲轮询**：左栏直接通过 `readTextFile` + `watchFolder` 增量读取 `ui_state.json`，空闲时每分钟 CLI 启动次数为 `0`。

## 与 Personal Agent 联动（Muse / Gemini / Antigravity / Claude）

每次状态变更时，Augment 都会在本地数据目录同级自动同步两份面向外部 Agent 的文件，任意 Personal Agent 只要能读该目录即可直接联动：

- **macOS**：`~/.local/share/augment/`（`SKILL.md` + `learning_profile.md`）
- **Windows**：`%LOCALAPPDATA%\augment\`（`SKILL.md` + `learning_profile.md`）

外部 Agent 既能低成本读取你的学习前沿并结合日常上下文推荐不重复的高价值问题，也能调用统一的 `augment _api` 内部接口安全操作学习树与收尾（所有写入经 `unit_of_work` 统一提交并实时反映到 Herdr 左栏，命令参考由 Typer 注册表自动同步生成至 `AGENTS.md`、`learning_profile.md` 与 `SKILL.md`）：

- `augment _api get [id]` — 查看整棵学习树或单节点完整上下文
- `augment _api create` — 新建长期目标、能力域或具体课题
- `augment _api update <id>` — 修改标题/问题/参考资料/顺序或安全换父节点（防环校验）
- `augment _api delete <id> [--recursive]` — 删除节点（保留磁盘上的 `notes.md` 手写笔记）
- `augment _api split <id>` / `merge <id>` / `finish <id>` / `link-heptabase <id>` — 拆题、合并、一键收尾（写总结 + 建卡 + 标记通关 + 返回 Heptabase 载荷）与绑定 Heptabase 卡片

## 课题树键盘操作

在 `augment-map` 获得焦点时支持全键盘导航：

- `j` / `k`（或 `↑` / `↓`）：上下移动选中课题
- `Enter`：开始/继续学习选中课题（能力域与长期目标为折叠/展开）
- `←` / `→`（或 `h` / `l`）：折叠 / 展开分组或跳转父子节点
- `a`：打开添加课题弹窗（`augment-add`）
- `r`：打开间隔复习弹窗（`augment-review`）

## 常用配置速查

| 需求 | 方式 |
| :--- | :--- |
| 切换中栏编辑器 | `augment study --editor emacs`（或 `micro` / `nvim` / `vim` / `auto`） |
| 切换黑白主题 | 点击左栏顶部 `☀ / ☾`，或 `augment _api theme light\|dark\|toggle` |
| 自定义 Emacs 终端主题 | 环境变量 `AUGMENT_EMACS_THEME=keep`（保持 `init.el` 主题）或指定主题名 |
| 切换 Coach Agent | `augment study --agent agy`（支持 `agy` / `claude` / `codex` / `pi` / `gemini`） |
| 新开独立 Coach 对话 | 点左下角「新开」，或 `augment study <id> --new-session` |

## 平台支持与默认路径

| 平台 | 数据目录（`AUGMENT_HOME` 可覆盖） | Herdr 配置目录（`HERDR_APP_HOME` 可覆盖） | 默认快捷键（加题 / 复习 / 折叠左栏） | 验证状态 |
| :--- | :--- | :--- | :--- | :--- |
| **macOS** | `~/.local/share/augment` | `~/.config/herdr-app` | `⌘⇧A` / `⌘⇧R` / `⌘B` | 真机端到端验证通过 |
| **Windows** | `%LOCALAPPDATA%\augment` | `%APPDATA%\herdr-app` | `Ctrl+Shift+A` / `Ctrl+Shift+R` / `Ctrl+Shift+B` | 路径、PowerShell 命令构造与快捷键合并已由单元测试覆盖，尚未在 Windows 真机实测 |

## 分享到 Herdr 社区

[herdr/](herdr/) 目录符合 [herdr.dev/layouts](https://herdr.dev/layouts) 规范（含 `layouts/augment.json`、`themes/augment-{light,dark}.json`、三个 `mods/`、`keys.json`、`RECIPE.md` 与 `preview.png`），仓库已带 `herdr-layout` topic。

## 协议

本项目采用 **[MIT + NO CLAUDE License (MITNC-1.0)](LICENSE)**（SPDX：`LicenseRef-MITNC-1.0`）。

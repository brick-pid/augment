# Augment

运行在 Herdr 桌面版上的算法思想练功房，聚焦 **Agent / Harness 算法思想**与**信息论等理论基础**（不涉及训练和 Infra）。

## 安装与初始化

```bash
# 1. 全局安装 augment 命令行（Python 3.12 + uv）
uv tool install --python 3.12 --editable .

# 2. 将 Layout 与三个 Mod 安装到 ~/.config/herdr-app/（合并快捷键前会先确认）
augment install-herdr
```

默认 Coach 使用 **Antigravity CLI (`agy`)**，可通过 `augment study --agent agy|claude|codex|pi|gemini` 切换。

## 常用命令

| 命令 | 作用 |
| :--- | :--- |
| `augment` | 显示当前课题、到期卡片数、待合并父题与完整课题树 |
| `augment add "问题..." [--parent id] [--goal]` | 添加课题或顶层长期目标，挂到课题树上 |
| `augment study [id] [--lab] [--agent ...]` | 切入 Herdr 三栏练功 Layout（不带 id 继续上次） |
| `augment review [--minutes 2]` | 复习到期卡片（FSRS 调度，默认 2 分钟） |
| `augment install-herdr` | 安装/更新 Herdr Layout、三个 Mod 并确认合并快捷键 |

## 练功主线

1. **尝试理解与讲回去**：在中间栏写 `notes.md`（退出编辑器后可直接在当前目录跑 `lab/` Python 实验），在右栏向 Coach（`agy`）用自己的话讲一遍；Coach 默认只追问、只指漏洞。
2. **卡住就拆题**：由你提出拆法，Coach 点评并经你确认后调用 `augment _coach split` 拆成子题。
3. **合并回父题**：子题全部通关（`augment _coach pass`）后父题自动变为 `ready_to_merge`；回到父题用子结论推出父结论再讲回去一次，确认后调用 `augment _coach merge`。
4. **提炼卡片与复习**：确认后调用 `augment _coach add-card` 提炼**思想卡**（结论与直觉）或**结构卡**（拆法与合法），随后用 `augment review` 或 Herdr 快捷键 `⌘⇧R` 每天复习 2 分钟。

## Herdr 快捷键与命令面板

- `⌘⇧A` / 命令面板 `Augment: 添加课题`：打开 `augment-add` 对话框
- `⌘⇧R` / 命令面板 `Augment: 复习到期卡片`：打开 `augment-review` 对话框
- `⌘B`（在 `augment` Layout 中）：折叠/展开左栏 `augment-map`
- `⌘⇧L`：切换回默认 Layout

## 目录结构

```text
~/.local/share/augment/
├── augment.db            # SQLite：课题树、卡片、FSRS 复习记录
├── ui_state.json         # 原子快照（触发 watchFolder 实时刷新）
└── quests/<id>/
    ├── quest.md          # 问题、父题路径、子题进度与卡片
    ├── notes.md          # 你的理解笔记、拆题与合并草稿
    ├── AGENTS.md         # Coach (agy) 工作区指令与上下文
    └── lab/              # 可选 Python 实验目录

Code/augment/
├── pyproject.toml
├── src/augment/          # cli、models、db、fsrs、herdr、coach、workspace、paths
├── quests_seed/          # 内置课题树（Agent 与 Harness 的算法思想 + 7 大能力域）
├── herdr/                # Layout、三个 gpui-kit Mod、keys.json、RECIPE.md、preview.png
└── tests/                # pytest 单元测试与集成测试
```

## 运行测试

```bash
uv run pytest -v
```

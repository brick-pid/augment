# Augment Proposal v2.0

> **定位**：运行在 Herdr 上的算法思想练功房
> **范围**：Agent 与 Harness 的算法思想，以及信息论等理论基础。不涉及训练和 Infra
> **形态**：Python 命令行 + Herdr 桌面版 Layout 与 Mod
> **平台**：macOS、Windows

## 1. 为什么做

- 背闪卡能记住定义，但说不清为什么这样设计。
- 问 Agent 能得到漂亮的解释，但自己推一遍就卡住。

Augment 要让理解真正沉淀下来。

## 2. 学习主线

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

- **课题**是一个具体问题，例如"Self-consistency 的多数投票为什么能提升准确率？"
- **讲回去**：用自己的话讲给 Coach 听，Coach 只指出漏洞。这是唯一的通关标准。
- **拆题**由我提出，Coach 点评。拆到 30 分钟内能想通为止。
- **合并**：子题全部通关后，用子结论推出父结论，再讲回去一次。
- **Coach** 默认只追问，我要求时才给答案。
- **长期目标**也是课题，只是更大。第一次拆出来的就是能力域。

## 3. 卡片

一张卡只问一件事，用 FSRS 调度，每天复习 2 分钟。

**思想卡**：记结论与直觉。

> **问**：IB 目标 $\min I(X;T) - \beta I(T;Y)$ 中，β 增大时 T 更偏向什么？
> **答**：保留更多关于 Y 的信息，压缩变弱。

**结构卡**：记拆法与合法。

> **问**：Agent 的长期记忆可以拆成哪几块？如何合并？
> **答**：写入、组织、读取、维护。读取场景决定写入和组织方式。

## 4. 命令

| 命令 | 作用 |
| :--- | :--- |
| `augment` | 显示当前状态与待办 |
| `augment add "..."` | 添加课题或长期目标 |
| `augment study [id]` | 进入练功房学习，不带 id 继续上次 |
| `augment review` | 复习到期卡片 |

拆题、检验、合并、提炼卡片都在和 Coach 的对话中完成，由 Coach 调用内部接口更新状态，改状态前先跟我确认。

## 5. Herdr 桌面版集成

Augment 由两部分组成：

| 部分 | 内容 | 安装位置 |
| :--- | :--- | :--- |
| `augment` 命令行 | Python 实现的全部逻辑 | `uv tool install`，全局可用 |
| Herdr 界面 | 一个 Layout 加三个 Mod | `~/.config/herdr-app/` |

Mod 只负责显示和点击，通过 `exec("augment", ...)` 调用命令行，通过 `watchFolder` 监听数据目录刷新。

| Mod | 位置 | 作用 |
| :--- | :--- | :--- |
| `augment-map` | 左栏 | 课题树与到期卡片数，点击切换课题 |
| `augment-add` | dialog | 输入一个问题，提交后关闭 |
| `augment-review` | dialog | 复习到期卡片 |

`augment-add` 和 `augment-review` 在 `mod.json` 里注册命令面板入口，并在 `keys.json` 绑定快捷键，日常工作中随时打开。

练功 Layout `augment.json`，由 `augment study` 通过 `layout.switch` 切入，`ctrl-shift-l` 切回：

```text
+------------------+---------------------------+------------------+
| augment-map      | 终端：$EDITOR notes.md     | 终端：Coach       |
| 课题树           | lab/ 可选 Python 实验      | 追问、检验、拆题  |
| 到期卡片数       |                           |                  |
+------------------+---------------------------+------------------+
```

终端与 Coach 进程由 `hc` 启动和管理。

## 6. 技术与目录

- **命令行**：Python 3.12、uv、typer、pydantic、sqlite3、fsrs
- **界面**：gpui-kit 编写的 JavaScript Mod，不承载业务逻辑
- **Coach**：用哪个 Agent 实现，开工前确定
- **参考**：`~/.config/herdr-app/AGENTS.md`、`gpui-kit.d.ts`、`herdr.d.ts`，以及 `hc --help`。三者每次启动 Herdr 时更新，以它们为准

```text
~/.local/share/augment/
├── augment.db            课题树、卡片、复习记录
└── quests/<id>/
    ├── quest.md          问题与父题
    ├── notes.md          理解过程、拆题、合并
    └── lab/              可选实验

Code/augment/
├── pyproject.toml
├── src/augment/          cli、models、db、fsrs、herdr、coach
├── quests_seed/          内置课题树
└── herdr/
    ├── layouts/augment.json
    ├── mods/
    │   ├── augment-map/
    │   ├── augment-add/
    │   └── augment-review/
    ├── keys.json         需要合并进用户 keys.json 的快捷键
    ├── RECIPE.md
    └── preview.png
```

安装：`augment install-herdr` 把 `herdr/` 下的 Layout 和 Mod 复制到 `~/.config/herdr-app/`，合并快捷键前先确认。按 Herdr 规范附带 `RECIPE.md` 和 `preview.png`，可发布到 herdr.dev/layouts。

## 7. 首期目标

**Agent 与 Harness 的算法思想**，内置为 `quests_seed/` 的根课题。能力域草案：

| 能力域 | 主题 |
| :--- | :--- |
| Agent 循环与规划 | ReAct、Reflexion、Tree of Thoughts、LATS |
| 上下文工程 | 压缩与摘要、渐进式披露、子 Agent 隔离 |
| 记忆与检索 | 记忆写入与整合、BM25、HNSW、RRF、多跳检索 |
| 工具与多 Agent 协作 | 工具路由、错误恢复、Orchestrator-Worker、辩论与投票 |
| 测试时计算与验证 | Self-consistency、Best-of-N、Verifier |
| 评测与偏好 | LLM-as-Judge 校准、Bradley–Terry、轨迹评测 |
| 理论基础 | 信息论、IB、贝叶斯推断、Bandit、搜索算法、博弈论入门 |

## 8. 完成标准

1. `augment add` 添加一个真实问题，挂到课题树上。
2. 对它完整走一遍：讲回去、拆题、解决子题、合并、提炼卡片、复习。
3. 三个 Mod 均通过 `herdr-app check`。
4. `augment study` 切入练功 Layout，`herdr-app shot` 截图确认三栏布局，点击课题树可切换课题。
5. 命令面板和快捷键能打开 `augment-add` 与 `augment-review`。

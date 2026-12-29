"""Typer CLI for Augment: user commands, Coach internal interface, and Mod JSON API."""

from __future__ import annotations

import json
import time
from typing import Annotated, Optional

import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.tree import Tree

from augment.coach import SUPPORTED_AGENTS, normalize_agent_name, sync_coach_instructions
from augment.db import AugmentDB
from augment.fsrs import format_interval, preview_ratings
from augment.herdr import HerdrError, install_herdr_assets, open_study_in_herdr
from augment.models import CardType, Quest, QuestKind, QuestStatus, parse_iso_utc, utc_now
from augment.paths import quest_dir
from augment.workspace import (
    STATUS_ZH,
    ensure_quest_workspace,
    ensure_seeded,
    sync_quest_and_parent_files,
)

console = Console()
err_console = Console(stderr=True)

app = typer.Typer(
    name="augment",
    help="运行在 Herdr 上的算法思想练功房。",
    invoke_without_command=True,
    no_args_is_help=False,
)

coach_app = typer.Typer(help="内部接口：供 Coach 在用户确认后更新课题与卡片状态。")
api_app = typer.Typer(help="内部接口：供 Herdr Mod 查询与触发动作。")
app.add_typer(coach_app, name="_coach", hidden=True)
app.add_typer(api_app, name="_api", hidden=True)

STATUS_STYLE: dict[QuestStatus, tuple[str, str]] = {
    QuestStatus.TODO: ("○", "dim"),
    QuestStatus.IN_PROGRESS: ("●", "cyan"),
    QuestStatus.DECOMPOSED: ("◇", "yellow"),
    QuestStatus.READY_TO_MERGE: ("★", "magenta bold"),
    QuestStatus.PASSED: ("✓", "green"),
    QuestStatus.MASTERED: ("✦", "bright_green bold"),
}


def _open_db() -> AugmentDB:
    db = AugmentDB()
    ensure_seeded(db)
    return db


def _pick_default_quest(db: AugmentDB) -> Quest | None:
    current_id = db.get_current_quest_id()
    if current_id:
        q = db.get_quest(current_id)
        if q is not None:
            return q
    ordered = [q for q, _ in db.list_tree_ordered()]
    for preferred in (QuestStatus.READY_TO_MERGE, QuestStatus.IN_PROGRESS):
        for q in ordered:
            if q.status == preferred:
                return q
    for q in ordered:
        if q.kind == QuestKind.QUEST and q.status == QuestStatus.TODO:
            return q
    return ordered[0] if ordered else None


def _render_dashboard(db: AugmentDB) -> None:
    state = db.build_ui_state()
    current = db.get_quest(state.current_quest_id) if state.current_quest_id else None

    header_lines: list[str] = []
    if current:
        icon, style = STATUS_STYLE[current.status]
        header_lines.append(
            f"当前课题: [{style}]{icon} \\[{current.id}] {current.title}[/{style}]"
            f"  ({STATUS_ZH[current.status]})"
        )
        header_lines.append(f"核心问题: {current.question}")
    else:
        header_lines.append("当前课题: 尚未开始（运行 `augment study` 开始第一个课题）")

    due = state.stats.due_cards
    due_color = "yellow bold" if due > 0 else "green"
    header_lines.append(
        f"到期卡片: [{due_color}]{due}[/{due_color}] / {state.stats.total_cards}"
        f"  |  今日已复习: {state.stats.reviews_today}"
        f"  |  Coach: [cyan]{state.coach_agent}[/cyan]"
    )

    ready_nodes = [q for q in state.quests if q.status == QuestStatus.READY_TO_MERGE.value]
    if ready_nodes:
        ready_text = "、".join(f"\\[{q.id}] {q.title}" for q in ready_nodes)
        header_lines.append(f"[magenta bold]★ 待合并回父题[/magenta bold]: {ready_text}")

    console.print(Panel("\n".join(header_lines), title="Augment 练功房", border_style="blue"))

    # Build Rich tree of quests
    nodes_by_parent: dict[str | None, list[Quest]] = {}
    for q, _ in db.list_tree_ordered():
        nodes_by_parent.setdefault(q.parent_id, []).append(q)

    node_meta = {n.id: n for n in state.quests}

    def format_node(q: Quest) -> str:
        icon, style = STATUS_STYLE[q.status]
        meta = node_meta[q.id]
        parts = [f"[{style}]{icon}[/{style}] [bold]{q.title}[/bold] [dim]\\[{q.id}][/dim]"]
        if state.current_quest_id == q.id:
            parts.append("[black on cyan] 当前 [/black on cyan]")
        if meta.children_total > 0:
            parts.append(f"[dim]({meta.children_passed}/{meta.children_total})[/dim]")
        if meta.cards_count > 0:
            card_tag = f"🃏{meta.cards_count}"
            if meta.due_cards_count > 0:
                card_tag += f" [yellow]({meta.due_cards_count}到期)[/yellow]"
            parts.append(card_tag)
        return " ".join(parts)

    def add_children(branch: Tree, parent_id: str) -> None:
        for child in nodes_by_parent.get(parent_id, []):
            sub = branch.add(format_node(child))
            add_children(sub, child.id)

    roots = nodes_by_parent.get(None, [])
    for root in roots:
        tree = Tree(format_node(root))
        add_children(tree, root.id)
        console.print(tree)

    tips: list[str] = []
    if due > 0:
        tips.append("`augment review` 复习到期卡片")
    tips.append("`augment study \\[id]` 进入练功房")
    tips.append('`augment add "问题..."` 添加新课题')
    console.print(f"\n[dim]下一步: {'  ·  '.join(tips)}[/dim]")


@app.callback()
def main(
    ctx: typer.Context,
    as_json: Annotated[bool, typer.Option("--json", help="以 JSON 输出当前状态")] = False,
) -> None:
    """显示当前状态与待办。"""
    if ctx.invoked_subcommand is not None:
        return
    with _open_db() as db:
        if as_json:
            typer.echo(db.build_ui_state().model_dump_json(indent=2))
        else:
            _render_dashboard(db)


@app.command("add")
def cmd_add(
    question: Annotated[str, typer.Argument(help="具体问题，或长期目标描述")],
    parent: Annotated[Optional[str], typer.Option("--parent", "-p", help="父课题 ID（默认挂到根课题或当前能力域）")] = None,
    title: Annotated[Optional[str], typer.Option("--title", "-t", help="简短标题（默认取问题前文）")] = None,
    goal: Annotated[bool, typer.Option("--goal", "-g", help="作为顶层长期目标添加")] = False,
    quest_id: Annotated[Optional[str], typer.Option("--id", help="自定义课题 ID")] = None,
    as_json: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """添加课题或长期目标，并挂到课题树上。"""
    with _open_db() as db:
        parent_id: str | None = None
        if not goal:
            if parent:
                try:
                    parent_quest = db.resolve_quest(parent)
                except (KeyError, ValueError) as exc:
                    err_console.print(f"[red]错误:[/red] {exc}")
                    raise typer.Exit(1) from exc
                parent_id = parent_quest.id
            else:
                # Prefer root if present so new questions hang cleanly on the quest tree.
                root = db.get_quest("root")
                if root is not None:
                    parent_id = root.id

        clean_q = question.strip()
        clean_title = (title.strip() if title else clean_q[:48])
        kind = QuestKind.GOAL if goal else QuestKind.QUEST
        try:
            quest = db.create_quest(
                title=clean_title,
                question=clean_q,
                parent_id=parent_id,
                kind=kind,
                quest_id=quest_id,
                sync_ui=False,
            )
        except (KeyError, ValueError) as exc:
            err_console.print(f"[red]错误:[/red] {exc}")
            raise typer.Exit(1) from exc

        sync_quest_and_parent_files(db, quest.id)
        db.export_ui_state()

        if as_json:
            typer.echo(quest.model_dump_json(indent=2))
            return

        parent_label = f"`{quest.parent_id}`" if quest.parent_id else "顶层长期目标"
        console.print(
            f"[green]✓ 已添加课题[/green] [bold]\\[{quest.id}][/bold] {quest.title}\n"
            f"  挂接位置: {parent_label}\n"
            f"  工作目录: {quest_dir(quest.id, db.home)}\n"
            f"  [dim]运行 `augment study {quest.id}` 开始学习[/dim]"
        )


@app.command("study")
def cmd_study(
    quest_ref: Annotated[Optional[str], typer.Argument(help="课题 ID 或标题关键词；留空继续上次课题")] = None,
    no_herdr: Annotated[bool, typer.Option("--no-herdr", help="仅切换本地状态并准备文件，不操作 Herdr 窗口")] = False,
    lab: Annotated[bool, typer.Option("--lab", help="在中间栏下方同时打开 lab/ 终端")] = False,
    agent: Annotated[Optional[str], typer.Option("--agent", help="覆盖 Coach Agent (agy/claude/codex/pi/gemini)")] = None,
    as_json: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """进入练功房学习，自动切换到 Herdr 三栏 Layout；不带 id 继续上次。"""
    with _open_db() as db:
        if agent:
            norm = normalize_agent_name(agent)
            if norm not in SUPPORTED_AGENTS:
                err_console.print(f"[red]不支持的 Coach Agent:[/red] {agent}（可选: {', '.join(SUPPORTED_AGENTS)}）")
                raise typer.Exit(1)
            db.set_coach_agent(norm, sync_ui=False)
            agent = norm

        if quest_ref:
            try:
                quest = db.resolve_quest(quest_ref)
            except (KeyError, ValueError) as exc:
                err_console.print(f"[red]错误:[/red] {exc}")
                raise typer.Exit(1) from exc
        else:
            quest = _pick_default_quest(db)
            if quest is None:
                err_console.print("[red]没有可学习的课题，请先运行 `augment add` 添加。[/red]")
                raise typer.Exit(1)

        if quest.status == QuestStatus.TODO:
            quest = db.update_quest(quest.id, status=QuestStatus.IN_PROGRESS, sync_ui=False)

        qdir = ensure_quest_workspace(db, quest.id)
        sync_coach_instructions(db, quest)
        db.set_current_quest_id(quest.id, sync_ui=True)

        launch_info = None
        if not no_herdr:
            try:
                launch_info = open_study_in_herdr(db, quest, agent=agent, open_lab=lab)
            except HerdrError as exc:
                if as_json:
                    typer.echo(json.dumps({"ok": False, "quest_id": quest.id, "error": str(exc)}, ensure_ascii=False))
                    raise typer.Exit(1) from exc
                err_console.print(f"[yellow]Herdr 切换失败:[/yellow] {exc}")
                err_console.print(f"[dim]本地课题目录已准备好: {qdir}[/dim]")
                raise typer.Exit(1) from exc

        payload = {
            "ok": True,
            "quest_id": quest.id,
            "title": quest.title,
            "status": quest.status.value,
            "quest_dir": str(qdir),
            "coach_agent": db.get_coach_agent(),
            "herdr": (
                {
                    "space_id": launch_info.space_id,
                    "tab_id": launch_info.tab_id,
                    "reused_tab": launch_info.reused_tab,
                    "coach_terminal": launch_info.coach_terminal,
                }
                if launch_info
                else None
            ),
        }
        if as_json:
            typer.echo(json.dumps(payload, indent=2, ensure_ascii=False))
            return

        mode_text = "已切回已有练功 Tab" if (launch_info and launch_info.reused_tab) else "已打开三栏练功房"
        if no_herdr:
            mode_text = "已准备本地练功目录（--no-herdr）"
        console.print(
            Panel(
                f"[bold]{quest.title}[/bold] [dim]\\[{quest.id}][/dim]\n"
                f"问题: {quest.question}\n"
                f"目录: {qdir}\n"
                f"Coach: {db.get_coach_agent()}  |  状态: {mode_text}",
                title="Augment Study",
                border_style="cyan",
            )
        )


@app.command("review")
def cmd_review(
    minutes: Annotated[float, typer.Option("--minutes", "-m", help="目标复习时长（分钟，默认 2 分钟）")] = 2.0,
    limit: Annotated[Optional[int], typer.Option("--limit", "-n", help="最多复习卡片数")] = None,
    card_id: Annotated[Optional[str], typer.Option("--card-id", help="非交互模式：指定卡片 ID")] = None,
    rating: Annotated[Optional[int], typer.Option("--rating", help="非交互模式：评分 1=Again 2=Hard 3=Good 4=Easy")] = None,
    as_json: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """复习到期卡片（FSRS 调度，默认 2 分钟轻复习）。"""
    with _open_db() as db:
        # Non-interactive single-card rating mode
        if card_id is not None:
            if rating is None:
                err_console.print("[red]指定 --card-id 时必须同时提供 --rating (1..4)。[/red]")
                raise typer.Exit(1)
            try:
                updated, log = db.review_card(card_id, rating)
            except (KeyError, ValueError) as exc:
                err_console.print(f"[red]错误:[/red] {exc}")
                raise typer.Exit(1) from exc
            if as_json:
                typer.echo(
                    json.dumps(
                        {
                            "card": updated.model_dump(),
                            "log": log.model_dump(),
                            "remaining_due": len(db.list_due_cards()),
                        },
                        indent=2,
                        ensure_ascii=False,
                    )
                )
                return
            delta = (parse_iso_utc(updated.due_at) - utc_now()).total_seconds()
            console.print(
                f"[green]✓ 已复习卡片 {updated.id}[/green]  下次复习: {format_interval(delta)}"
            )
            return

        due_cards = db.list_due_cards(limit=limit)
        if as_json:
            typer.echo(
                json.dumps(
                    {
                        "due_count": len(due_cards),
                        "cards": [c.model_dump() for c in due_cards],
                    },
                    indent=2,
                    ensure_ascii=False,
                )
            )
            return

        if not due_cards:
            console.print("[green]✓ 当前没有到期卡片，今天已清空！[/green]")
            return

        console.print(
            f"[bold cyan]开始 FSRS 复习[/bold cyan]：共 {len(due_cards)} 张到期卡片"
            f"（目标 {minutes:g} 分钟，输入 q 可随时结束）\n"
        )
        session_start = time.monotonic()
        budget_sec = max(10.0, minutes * 60.0)
        reviewed = 0

        for idx, card in enumerate(due_cards, start=1):
            elapsed = time.monotonic() - session_start
            if reviewed > 0 and elapsed >= budget_sec:
                cont = typer.confirm(
                    f"已复习 {reviewed} 张（用时 {elapsed / 60:.1f} 分钟），是否继续下一张？",
                    default=False,
                )
                if not cont:
                    break

            quest = db.get_quest(card.quest_id)
            quest_label = f"{quest.title} \\[{quest.id}]" if quest else card.quest_id
            ctype = "思想卡" if card.card_type == CardType.IDEA else "结构卡"
            badge_color = "cyan" if card.card_type == CardType.IDEA else "magenta"

            console.print(
                Panel(
                    f"[{badge_color}]\\[{ctype}][/{badge_color}] [dim]{quest_label}[/dim]\n\n"
                    f"[bold]问：[/bold]{card.question}",
                    title=f"卡片 {idx}/{len(due_cards)} ({card.id})",
                    border_style=badge_color,
                )
            )
            card_start = time.monotonic()
            reveal = typer.prompt("按回车显示答案（输入 q 退出）", default="", show_default=False).strip().lower()
            if reveal == "q":
                break

            console.print(Panel(f"[bold green]答：[/bold green]{card.answer}", border_style="green"))

            previews = preview_ratings(card)
            preview_line = "   ".join(f"[bold]{p.rating}[/bold]: {p.label} ({p.interval_text})" for p in previews)
            console.print(preview_line)

            choice_rating: int | None = None
            while choice_rating is None:
                raw = typer.prompt("评分 [1/2/3/4, q退出]", default="3").strip().lower()
                if raw == "q":
                    break
                if raw in {"1", "2", "3", "4"}:
                    choice_rating = int(raw)
                else:
                    console.print("[yellow]请输入 1、2、3、4 或 q[/yellow]")

            if choice_rating is None:
                break

            duration_ms = int((time.monotonic() - card_start) * 1000)
            updated, _ = db.review_card(card.id, choice_rating, duration_ms=duration_ms)
            reviewed += 1
            delta = (parse_iso_utc(updated.due_at) - utc_now()).total_seconds()
            console.print(f"[dim]已记录，下次复习约 {format_interval(delta)} 后。[/dim]\n")

        total_sec = time.monotonic() - session_start
        remaining = len(db.list_due_cards())
        console.print(
            f"[bold green]复习结束[/bold green]：本次复习 {reviewed} 张，用时 {total_sec:.0f} 秒，剩余到期 {remaining} 张。"
        )


@app.command("install-herdr")
def cmd_install_herdr(
    yes: Annotated[bool, typer.Option("--yes", "-y", help="不交互确认，直接合并快捷键")] = False,
    overwrite_keys: Annotated[bool, typer.Option("--overwrite-keys", help="遇到冲突快捷键时覆盖旧绑定")] = False,
    skip_check: Annotated[bool, typer.Option("--skip-check", help="跳过 herdr-app check")] = False,
    target: Annotated[Optional[str], typer.Option("--target", help="自定义 Herdr 配置目录（默认自动识别当前系统）")] = None,
) -> None:
    """将 Layout 与三个 Mod 安装到 Herdr 配置目录（支持 macOS / Linux / Windows），合并快捷键前先确认。"""
    from pathlib import Path

    target_home = Path(target).expanduser().resolve() if target else None
    try:
        report = install_herdr_assets(
            target_home=target_home,
            merge_keys=False,
            run_checks=not skip_check,
        )
    except HerdrError as exc:
        err_console.print(f"[red]安装失败:[/red] {exc}")
        raise typer.Exit(1) from exc

    keys_path = report.layout_path.parent.parent / "keys.json"
    console.print(f"[green]✓ Layout 已复制:[/green] {report.layout_path}")
    for name, path in report.mod_paths.items():
        console.print(f"[green]✓ Mod 已复制:[/green] {name} -> {path}")

    plan = report.key_plan
    if plan.additions or plan.conflicts:
        table = Table(title=f"待合并的 Herdr 快捷键 ({keys_path})")
        table.add_column("Section")
        table.add_column("Key")
        table.add_column("Action")
        table.add_column("状态")
        for sec, key, act in plan.additions:
            table.add_row(sec, key, str(act), "[green]新增[/green]")
        for sec, key, old, new in plan.conflicts:
            table.add_row(sec, key, f"{old} -> {new}", "[yellow]冲突[/yellow]")
        console.print(table)

        do_merge = yes or typer.confirm(f"是否将以上快捷键合并到 {keys_path}？", default=True)
        if do_merge:
            allow_overwrite = overwrite_keys
            if plan.conflicts and not overwrite_keys and not yes:
                allow_overwrite = typer.confirm("存在冲突绑定，是否覆盖已有快捷键？", default=False)
            install_herdr_assets(
                target_home=target_home,
                merge_keys=True,
                overwrite_conflicts=allow_overwrite,
                run_checks=False,
            )
            console.print(f"[green]✓ 已更新 {keys_path}[/green]")
        else:
            console.print("[dim]已跳过快捷键合并。[/dim]")
    else:
        console.print(f"[dim]快捷键均已在 {keys_path} 中配置，无需修改。[/dim]")

    if report.checks:
        failed = False
        for mod_name, (ok, msg) in report.checks.items():
            if ok:
                console.print(f"[green]✓ herdr-app check {mod_name}[/green] ({msg})")
            else:
                failed = True
                err_console.print(f"[red]✗ herdr-app check {mod_name}[/red]: {msg}")
        if failed:
            raise typer.Exit(1)


# ======================================================================
# Internal Coach Interface (`augment _coach ...`)
# ======================================================================
@coach_app.command("inspect")
def coach_inspect(
    quest_ref: Annotated[str, typer.Argument(help="课题 ID")],
) -> None:
    """只读查看课题详情、父题路径、子题结论与卡片（JSON）。"""
    with _open_db() as db:
        try:
            quest = db.resolve_quest(quest_ref)
        except (KeyError, ValueError) as exc:
            typer.echo(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
            raise typer.Exit(1) from exc
        payload = {
            "ok": True,
            "quest": quest.model_dump(),
            "ancestors": [a.model_dump() for a in db.get_ancestors(quest.id)],
            "children": [c.model_dump() for c in db.get_children(quest.id)],
            "cards": [c.model_dump() for c in db.list_cards(quest_id=quest.id)],
            "quest_dir": str(quest_dir(quest.id, db.home)),
        }
        typer.echo(json.dumps(payload, indent=2, ensure_ascii=False))


@coach_app.command("split")
def coach_split(
    quest_ref: Annotated[str, typer.Argument(help="要拆解的父课题 ID")],
    sub: Annotated[list[str], typer.Option("--sub", "-s", help="子题定义，格式: '标题::问题' 或仅 '问题'")],
) -> None:
    """将课题拆成多个子题，并将父课题标记为 decomposed。"""
    with _open_db() as db:
        try:
            parent = db.resolve_quest(quest_ref)
            parsed: list[tuple[str, str | None]] = []
            for raw in sub:
                if "::" in raw:
                    t, q = raw.split("::", 1)
                    parsed.append((t.strip(), q.strip()))
                else:
                    clean = raw.strip()
                    parsed.append((clean[:48], clean))
            updated_parent, created = db.split_quest(parent.id, parsed, sync_ui=False)
            for child in created:
                ensure_quest_workspace(db, child.id)
                sync_coach_instructions(db, child)
            sync_quest_and_parent_files(db, updated_parent.id)
            sync_coach_instructions(db, updated_parent)
            db.export_ui_state()
        except (KeyError, ValueError) as exc:
            typer.echo(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
            raise typer.Exit(1) from exc

        typer.echo(
            json.dumps(
                {
                    "ok": True,
                    "parent": updated_parent.model_dump(),
                    "children": [c.model_dump() for c in created],
                },
                indent=2,
                ensure_ascii=False,
            )
        )


@coach_app.command("pass")
def coach_pass(
    quest_ref: Annotated[str, typer.Argument(help="通关的课题 ID")],
    conclusion: Annotated[str, typer.Option("--conclusion", "-c", help="讲回去检验通过后的核心结论")] = "",
) -> None:
    """标记课题讲回去通关；若其所有兄弟子题均已通关，自动把父题标为 ready_to_merge。"""
    with _open_db() as db:
        try:
            quest = db.resolve_quest(quest_ref)
            updated = db.pass_quest(quest.id, conclusion=conclusion, sync_ui=False)
            sync_quest_and_parent_files(db, updated.id)
            sync_coach_instructions(db, updated)
            parent = db.get_quest(updated.parent_id) if updated.parent_id else None
            if parent is not None:
                sync_coach_instructions(db, parent)
            db.export_ui_state()
        except (KeyError, ValueError) as exc:
            typer.echo(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
            raise typer.Exit(1) from exc

        typer.echo(
            json.dumps(
                {
                    "ok": True,
                    "quest": updated.model_dump(),
                    "parent": parent.model_dump() if parent else None,
                },
                indent=2,
                ensure_ascii=False,
            )
        )


@coach_app.command("merge")
def coach_merge(
    quest_ref: Annotated[str, typer.Argument(help="待合并的父课题 ID")],
    synthesis: Annotated[str, typer.Option("--synthesis", "-s", help="由子题结论推出的父题结论")],
) -> None:
    """子题全部通关并完成二次讲回去后，将子结论合并回父题。"""
    with _open_db() as db:
        try:
            quest = db.resolve_quest(quest_ref)
            updated = db.merge_quest(quest.id, synthesis=synthesis, sync_ui=False)
            sync_quest_and_parent_files(db, updated.id)
            sync_coach_instructions(db, updated)
            parent = db.get_quest(updated.parent_id) if updated.parent_id else None
            if parent is not None:
                sync_coach_instructions(db, parent)
            db.export_ui_state()
        except (KeyError, ValueError) as exc:
            typer.echo(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
            raise typer.Exit(1) from exc

        typer.echo(
            json.dumps(
                {
                    "ok": True,
                    "quest": updated.model_dump(),
                    "parent": parent.model_dump() if parent else None,
                },
                indent=2,
                ensure_ascii=False,
            )
        )


@coach_app.command("add-card")
def coach_add_card(
    quest_ref: Annotated[str, typer.Argument(help="所属课题 ID")],
    card_type: Annotated[CardType, typer.Option("--type", "-t", help="idea (思想卡) 或 structure (结构卡)")],
    question: Annotated[str, typer.Option("--question", "-q", help="正面问题（一卡一事）")],
    answer: Annotated[str, typer.Option("--answer", "-a", help="背面答案")],
) -> None:
    """为课题提炼一张思想卡或结构卡，自动纳入 FSRS 调度。"""
    with _open_db() as db:
        try:
            quest = db.resolve_quest(quest_ref)
            card = db.create_card(
                quest_id=quest.id,
                card_type=card_type,
                question=question,
                answer=answer,
                sync_ui=False,
            )
            refreshed_quest = db.get_quest(quest.id)
            assert refreshed_quest is not None
            sync_quest_and_parent_files(db, refreshed_quest.id)
            sync_coach_instructions(db, refreshed_quest)
            db.export_ui_state()
        except (KeyError, ValueError) as exc:
            typer.echo(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
            raise typer.Exit(1) from exc

        typer.echo(
            json.dumps(
                {
                    "ok": True,
                    "card": card.model_dump(),
                    "quest": refreshed_quest.model_dump(),
                },
                indent=2,
                ensure_ascii=False,
            )
        )


@coach_app.command("status")
def coach_status(
    quest_ref: Annotated[str, typer.Argument(help="课题 ID")],
    status: Annotated[QuestStatus, typer.Option("--status", "-s", help="目标状态")],
    conclusion: Annotated[Optional[str], typer.Option("--conclusion", "-c", help="可选更新结论")] = None,
) -> None:
    """显式更新课题状态。"""
    with _open_db() as db:
        try:
            quest = db.resolve_quest(quest_ref)
            updated = db.update_quest(
                quest.id,
                status=status,
                conclusion=conclusion,
                sync_ui=False,
            )
            sync_quest_and_parent_files(db, updated.id)
            sync_coach_instructions(db, updated)
            db.export_ui_state()
        except (KeyError, ValueError) as exc:
            typer.echo(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
            raise typer.Exit(1) from exc
        typer.echo(json.dumps({"ok": True, "quest": updated.model_dump()}, indent=2, ensure_ascii=False))


# ======================================================================
# Internal Mod JSON API (`augment _api ...`)
# ======================================================================
@api_app.command("state")
def api_state() -> None:
    """返回完整 UI 状态快照（供 augment-map / augment-add Mod 使用）。"""
    with _open_db() as db:
        state = db.build_ui_state()
        typer.echo(state.model_dump_json())


@api_app.command("due")
def api_due(
    limit: Annotated[int, typer.Option("--limit", help="返回数量上限")] = 50,
) -> None:
    """返回到期卡片列表及各评分下次复习时间预览（供 augment-review Mod 使用）。"""
    with _open_db() as db:
        due = db.list_due_cards(limit=limit)
        items = []
        for card in due:
            quest = db.get_quest(card.quest_id)
            previews = preview_ratings(card)
            items.append(
                {
                    "id": card.id,
                    "quest_id": card.quest_id,
                    "quest_title": quest.title if quest else card.quest_id,
                    "card_type": card.card_type.value,
                    "question": card.question,
                    "answer": card.answer,
                    "reps": card.reps,
                    "lapses": card.lapses,
                    "due_at": card.due_at,
                    "previews": [
                        {
                            "rating": p.rating,
                            "label": p.label,
                            "interval": p.interval_text,
                            "next_due": p.next_due,
                        }
                        for p in previews
                    ],
                }
            )
        typer.echo(
            json.dumps(
                {
                    "due_count": len(items),
                    "reviews_today": db.count_reviews_today(),
                    "cards": items,
                },
                ensure_ascii=False,
            )
        )


@api_app.command("rate")
def api_rate(
    card_id: Annotated[str, typer.Argument(help="卡片 ID")],
    rating: Annotated[int, typer.Argument(help="评分 1..4")],
    duration_ms: Annotated[Optional[int], typer.Option("--duration-ms", help="耗时毫秒")] = None,
) -> None:
    """提交单张卡片 FSRS 评分并返回剩余到期数量（供 augment-review Mod 使用）。"""
    with _open_db() as db:
        try:
            updated, log = db.review_card(card_id, rating, duration_ms=duration_ms)
        except (KeyError, ValueError) as exc:
            typer.echo(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
            raise typer.Exit(1) from exc
        delta = (parse_iso_utc(updated.due_at) - utc_now()).total_seconds()
        typer.echo(
            json.dumps(
                {
                    "ok": True,
                    "card_id": updated.id,
                    "rating": log.rating,
                    "next_due": updated.due_at,
                    "next_interval": format_interval(delta),
                    "remaining_due": len(db.list_due_cards()),
                    "reviews_today": db.count_reviews_today(),
                },
                ensure_ascii=False,
            )
        )


if __name__ == "__main__":
    app()

"""Thin Typer CLI for Augment with lazy heavy imports (< 200ms cold start).

User-visible commands strictly remain: augment, add, study, review.
All internal commands live under one hidden namespace: `augment _api`.
"""

from __future__ import annotations

import functools
import json
import os
import sys
import time
from pathlib import Path
from typing import Annotated, Any, Callable, Optional

import typer
from pydantic import BaseModel

from augment.db import AugmentDB, _live_study_seconds
from augment.models import CardType, Quest, QuestKind, QuestRef, QuestStatus, parse_iso_utc, utc_now
from augment.paths import quest_dir
from augment.projections import build_ui_state, export_ui_state, open_db
from augment.workspace import STATUS_ZH, ensure_seeded

app = typer.Typer(
    name="augment",
    help="运行在 Herdr 上的个人研究与学习工作台。",
    invoke_without_command=True,
    no_args_is_help=False,
)

api_app = typer.Typer(help="内部接口：供 Coach、Personal Agent 与 Herdr Mod 调用。")
app.add_typer(api_app, name="_api", hidden=True)

STATUS_STYLE: dict[QuestStatus, tuple[str, str]] = {
    QuestStatus.TODO: ("○", "dim"),
    QuestStatus.ACTIVE: ("●", "cyan"),
    QuestStatus.SPLIT: ("◇", "yellow"),
    QuestStatus.READY: ("★", "magenta bold"),
    QuestStatus.DONE: ("✓", "green"),
}


def _open_db() -> AugmentDB:
    db = open_db()
    ensure_seeded(db)
    return db


def _echo_err(msg: str) -> None:
    typer.echo(f"错误: {msg}", err=True)


def _api_json(func: Callable[..., Any]) -> Callable[..., None]:
    """Unified JSON serializer & error handler for all `augment _api` commands."""

    @functools.wraps(func)
    def wrapper(*args: Any, **kwargs: Any) -> None:
        try:
            result = func(*args, **kwargs)
        except (KeyError, ValueError, RuntimeError) as exc:
            typer.echo(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
            raise typer.Exit(1) from exc
        if result is None:
            return
        if isinstance(result, BaseModel):
            typer.echo(result.model_dump_json(indent=2))
        else:
            typer.echo(json.dumps(result, indent=2, ensure_ascii=False))

    return wrapper


def _render_dashboard(db: AugmentDB) -> None:
    from rich.console import Console
    from rich.panel import Panel
    from rich.tree import Tree

    console = Console()
    state = build_ui_state(db)
    current = db.get_quest(state.current_quest_id) if state.current_quest_id else None
    rec = db.get_quest(state.today_recommended_quest_id) if state.today_recommended_quest_id else None

    header_lines: list[str] = []
    if current:
        icon, style = STATUS_STYLE[current.status]
        header_lines.append(
            f"当前课题: [{style}]{icon} \\[{current.id}] {current.title}[/{style}]  {STATUS_ZH[current.status]}"
        )
        header_lines.append(f"核心问题: {current.question}")
    elif rec:
        header_lines.append(f"今日建议: [cyan]\\[{rec.id}] {rec.title}[/cyan]")
    else:
        header_lines.append("当前课题: 尚未开始")

    due = state.stats.due_cards
    due_color = "yellow bold" if due > 0 else "green"
    header_lines.append(
        f"到期卡片: [{due_color}]{due}[/{due_color}] / {state.stats.total_cards}"
        f"  |  今日复习: {state.stats.reviews_today}"
        f"  |  Coach: [cyan]{state.coach_agent}[/cyan]"
    )

    ready_nodes = [q for q in state.quests if q.status == QuestStatus.READY.value]
    if ready_nodes:
        ready_text = "、".join(f"\\[{q.id}] {q.title}" for q in ready_nodes)
        header_lines.append(f"[magenta bold]★ 待合并[/magenta bold]: {ready_text}")

    rework_nodes = [q for q in state.quests if q.needs_rework]
    if rework_nodes:
        rw_text = "、".join(f"\\[{q.id}] {q.title}" for q in rework_nodes)
        header_lines.append(f"[red bold]! 需回炉[/red bold]: {rw_text}")

    console.print(Panel("\n".join(header_lines), title="Augment", border_style="blue"))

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
        if meta.needs_rework:
            parts.append("[white on red] 需回炉 [/white on red]")
        if meta.children_total > 0:
            parts.append(f"[dim]{meta.children_done}/{meta.children_total}[/dim]")
        if meta.cards_count > 0:
            tag = f"卡{meta.cards_count}"
            if meta.due_cards_count > 0:
                tag += f" [yellow]到期{meta.due_cards_count}[/yellow]"
            parts.append(tag)
        return " ".join(parts)

    def add_children(branch: Tree, parent_id: str) -> None:
        for child in nodes_by_parent.get(parent_id, []):
            sub = branch.add(format_node(child))
            add_children(sub, child.id)

    for root in nodes_by_parent.get(None, []):
        tree = Tree(format_node(root))
        add_children(tree, root.id)
        console.print(tree)

    tips: list[str] = []
    if due > 0:
        tips.append("augment review")
    tips.append("augment study [id]")
    tips.append('augment add "问题..."')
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
            typer.echo(build_ui_state(db).model_dump_json(indent=2))
        else:
            _render_dashboard(db)


@app.command("add")
def cmd_add(
    question: Annotated[str, typer.Argument(help="具体问题或长期目标")],
    parent: Annotated[Optional[str], typer.Option("--parent", "-p", help="父课题 ID")] = None,
    title: Annotated[Optional[str], typer.Option("--title", "-t", help="简短标题")] = None,
    goal: Annotated[bool, typer.Option("--goal", "-g", help="作为顶层长期目标添加")] = False,
    auto_parent: Annotated[bool, typer.Option("--auto", "-a", help="用 AI 自动选择最合适的父节点")] = False,
    no_ai: Annotated[bool, typer.Option("--no-ai", help="禁用交互式 AI 父节点推荐")] = False,
    model: Annotated[Optional[str], typer.Option("--model", help="AI 推荐模型")] = None,
    quest_id: Annotated[Optional[str], typer.Option("--id", help="自定义课题 ID")] = None,
    as_json: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """添加课题或长期目标。"""
    from augment import workflow

    with _open_db() as db:
        chosen_parent = parent
        chosen_title = title
        picked_reason: str | None = None

        if not goal and chosen_parent is None and not no_ai:
            should_suggest = auto_parent or (not as_json and sys.stdin.isatty() and os.environ.get("AUGMENT_AI_OFFLINE") != "1")
            if should_suggest:
                from augment.ai import suggest_parent

                suggestion = suggest_parent(db, question, model=model)
                if suggestion.recommendations:
                    if auto_parent or as_json or not sys.stdin.isatty():
                        top = suggestion.recommendations[0]
                        chosen_parent = top.parent_id
                        picked_reason = top.reason
                    else:
                        tag = f"AI · {suggestion.model}" if suggestion.source == "ai" else "本地匹配"
                        typer.echo(f"✦ 推荐父节点（{tag}）：")
                        for idx, rec in enumerate(suggestion.recommendations, start=1):
                            typer.echo(f"  {idx}. [{rec.parent_id}] {rec.title} — {rec.reason}")
                        raw_choice = typer.prompt("选择父节点编号或 ID（回车选 1）", default="1").strip()
                        if raw_choice.isdigit() and 1 <= int(raw_choice) <= len(suggestion.recommendations):
                            picked = suggestion.recommendations[int(raw_choice) - 1]
                            chosen_parent = picked.parent_id
                            picked_reason = picked.reason
                        elif raw_choice:
                            chosen_parent = raw_choice

        try:
            quest = workflow.create_node(
                db,
                title=chosen_title or question.strip()[:48],
                question=question,
                kind=QuestKind.GOAL if goal else QuestKind.QUEST,
                parent_ref=None if goal else chosen_parent,
                quest_id=quest_id,
            )
        except (KeyError, ValueError) as exc:
            if as_json:
                typer.echo(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
            else:
                _echo_err(str(exc))
            raise typer.Exit(1) from exc

        if as_json:
            typer.echo(quest.model_dump_json(indent=2))
            return

        parent_label = quest.parent_id or "顶层长期目标"
        typer.echo(f"✓ 已添加课题 [{quest.id}] {quest.title}")
        typer.echo(f"  父节点: {parent_label}" + (f"（{picked_reason}）" if picked_reason else ""))
        typer.echo(f"  目录: {quest_dir(quest.id, db.home)}")


@app.command("study")
def cmd_study(
    quest_ref: Annotated[Optional[str], typer.Argument(help="课题 ID 或关键词；留空继续上次")] = None,
    no_herdr: Annotated[bool, typer.Option("--no-herdr", help="仅准备本地文件，不操作 Herdr 窗口")] = False,
    lab: Annotated[bool, typer.Option("--lab", help="同时在中栏下方打开 lab 终端")] = False,
    agent: Annotated[Optional[str], typer.Option("--agent", help="指定 Coach Agent")] = None,
    editor: Annotated[Optional[str], typer.Option("--editor", help="指定并记住中栏笔记编辑器（如 emacs / micro / nvim / vim，传 auto 恢复默认）")] = None,
    force: Annotated[bool, typer.Option("--force", "-f", help="Coach 正在回答时强制切换")] = False,
    new_session: Annotated[bool, typer.Option("--new-session", help="忽略已绑定的历史会话，新开 Coach 对话")] = False,
    as_json: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """进入学习工作区；不带 id 继续上次。"""
    from augment import workflow
    from augment.herdr import CoachBusyError, HerdrError, NotesSaveError, NotesUnsavedError, open_study_in_herdr

    with _open_db() as db:
        if editor is not None:
            db.set_notes_editor(editor)
        chosen_editor = db.get_notes_editor()
        try:
            quest = workflow.prepare_study(db, quest_ref, agent=agent)
        except (KeyError, ValueError) as exc:
            if as_json:
                typer.echo(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
            else:
                _echo_err(str(exc))
            raise typer.Exit(1) from exc

        qdir = quest_dir(quest.id, db.home)
        launch_info = None
        if not no_herdr:
            try:
                launch_info = open_study_in_herdr(
                    db, quest, agent=agent, editor=chosen_editor, open_lab=lab, force=force, new_session=new_session
                )
            except CoachBusyError as exc:
                if not as_json and sys.stdin.isatty():
                    if typer.confirm("Coach 正在回答，确认中断并切换课题？", default=False):
                        launch_info = open_study_in_herdr(
                            db, quest, agent=agent, editor=chosen_editor, open_lab=lab, force=True, new_session=new_session
                        )
                    else:
                        typer.echo("已取消切换。")
                        raise typer.Exit(0) from exc
                else:
                    if as_json:
                        typer.echo(
                            json.dumps(
                                {
                                    "ok": False,
                                    "busy": True,
                                    "coach_terminal": exc.coach_terminal,
                                    "quest_id": quest.id,
                                    "error": str(exc),
                                },
                                ensure_ascii=False,
                            )
                        )
                    else:
                        _echo_err(str(exc))
                    raise typer.Exit(2) from exc
            except NotesUnsavedError as exc:
                if not as_json and sys.stdin.isatty():
                    if typer.confirm(f"检测到 {exc.editor} 正在编辑 notes.md，请确认已保存后再继续切换？", default=False):
                        launch_info = open_study_in_herdr(
                            db, quest, agent=agent, editor=chosen_editor, open_lab=lab, force=True, new_session=new_session
                        )
                    else:
                        typer.echo("已取消切换。")
                        raise typer.Exit(0) from exc
                else:
                    if as_json:
                        typer.echo(
                            json.dumps(
                                {
                                    "ok": False,
                                    "unsaved_editor": exc.editor,
                                    "notes_terminal": exc.notes_terminal,
                                    "quest_id": quest.id,
                                    "error": str(exc),
                                },
                                ensure_ascii=False,
                            )
                        )
                    else:
                        _echo_err(str(exc))
                    raise typer.Exit(3) from exc
            except NotesSaveError as exc:
                if as_json:
                    typer.echo(
                        json.dumps(
                            {
                                "ok": False,
                                "save_failed": True,
                                "editor": exc.editor,
                                "notes_terminal": exc.notes_terminal,
                                "quest_id": quest.id,
                                "error": str(exc),
                            },
                            ensure_ascii=False,
                        )
                    )
                else:
                    _echo_err(str(exc))
                raise typer.Exit(1) from exc
            except HerdrError as exc:
                if as_json:
                    typer.echo(json.dumps({"ok": False, "quest_id": quest.id, "error": str(exc)}, ensure_ascii=False))
                else:
                    _echo_err(f"Herdr 切换失败: {exc}")
                raise typer.Exit(1) from exc

        payload = {
            "ok": True,
            "quest_id": quest.id,
            "title": quest.title,
            "status": quest.status.value,
            "quest_dir": str(qdir),
            "coach_agent": db.get_coach_agent(),
            "notes_editor": chosen_editor or "auto",
            "herdr": (
                {
                    "space_id": launch_info.space_id,
                    "tab_id": launch_info.tab_id,
                    "notes_terminal": launch_info.notes_terminal,
                    "coach_terminal": launch_info.coach_terminal,
                    "killed_coaches": launch_info.killed_coaches,
                    "resumed_session_id": launch_info.resumed_session_id,
                }
                if launch_info
                else None
            ),
        }
        if as_json:
            typer.echo(json.dumps(payload, indent=2, ensure_ascii=False))
            return

        typer.echo(f"● [{quest.id}] {quest.title}")
        typer.echo(f"  问题: {quest.question}")
        typer.echo(f"  目录: {qdir}")
        typer.echo(f"  Coach: {db.get_coach_agent()}")


@app.command("review")
def cmd_review(
    minutes: Annotated[float, typer.Option("--minutes", "-m", help="目标复习时长，默认 2 分钟")] = 2.0,
    limit: Annotated[Optional[int], typer.Option("--limit", "-n", help="最多复习卡片数")] = None,
    card_id: Annotated[Optional[str], typer.Option("--card-id", help="指定卡片 ID")] = None,
    rating: Annotated[Optional[int], typer.Option("--rating", help="评分 1 到 4")] = None,
    as_json: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """复习到期卡片。"""
    from augment import workflow
    from augment.fsrs import format_interval, preview_ratings

    with _open_db() as db:
        if card_id is not None:
            if rating is None:
                _echo_err("指定 --card-id 时必须提供 --rating。")
                raise typer.Exit(1)
            try:
                updated, log = workflow.review_card(db, card_id, rating)
            except (KeyError, ValueError) as exc:
                _echo_err(str(exc))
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
            typer.echo(f"✓ 已复习 {updated.id}，下次复习约 {format_interval(delta)} 后。")
            return

        due_cards = db.list_due_cards(limit=limit)
        if as_json:
            typer.echo(
                json.dumps(
                    {"due_count": len(due_cards), "cards": [c.model_dump() for c in due_cards]},
                    indent=2,
                    ensure_ascii=False,
                )
            )
            return

        if not due_cards:
            typer.echo("✓ 当前没有到期卡片。")
            return

        from rich.console import Console
        from rich.panel import Panel

        console = Console()
        console.print(f"[bold cyan]开始复习[/bold cyan]：共 {len(due_cards)} 张到期卡片，输入 q 退出。\n")
        session_start = time.monotonic()
        budget_sec = max(10.0, minutes * 60.0)
        reviewed = 0

        for idx, card in enumerate(due_cards, start=1):
            elapsed = time.monotonic() - session_start
            if reviewed > 0 and elapsed >= budget_sec:
                if not typer.confirm(f"已复习 {reviewed} 张，是否继续？", default=False):
                    break

            quest = db.get_quest(card.quest_id)
            quest_label = f"{quest.title} \\[{quest.id}]" if quest else card.quest_id
            ctype = "思想卡" if card.card_type == CardType.IDEA else "结构卡"
            badge_color = "cyan" if card.card_type == CardType.IDEA else "magenta"

            console.print(
                Panel(
                    f"[{badge_color}]{ctype}[/{badge_color}] [dim]{quest_label}[/dim]\n\n"
                    f"[bold]问：[/bold]{card.question}",
                    title=f"{idx}/{len(due_cards)} · {card.id}",
                    border_style=badge_color,
                )
            )
            card_start = time.monotonic()
            reveal = typer.prompt("回车显示答案，q 退出", default="", show_default=False).strip().lower()
            if reveal == "q":
                break

            console.print(Panel(f"[bold green]答：[/bold green]{card.answer}", border_style="green"))
            previews = preview_ratings(card)
            console.print("   ".join(f"[bold]{p.rating}[/bold] {p.label} {p.interval_text}" for p in previews))

            choice_rating: int | None = None
            while choice_rating is None:
                raw = typer.prompt("评分 1/2/3/4，q 退出", default="3").strip().lower()
                if raw == "q":
                    break
                if raw in {"1", "2", "3", "4"}:
                    choice_rating = int(raw)
                else:
                    console.print("[yellow]请输入 1、2、3、4 或 q[/yellow]")
            if choice_rating is None:
                break

            duration_ms = int((time.monotonic() - card_start) * 1000)
            updated, _ = workflow.review_card(db, card.id, choice_rating, duration_ms=duration_ms)
            reviewed += 1
            delta = (parse_iso_utc(updated.due_at) - utc_now()).total_seconds()
            console.print(f"[dim]下次复习约 {format_interval(delta)} 后。[/dim]\n")

        total_sec = time.monotonic() - session_start
        remaining = len(db.list_due_cards())
        console.print(f"[bold green]复习完成[/bold green]：本次 {reviewed} 张，用时 {total_sec:.0f} 秒，剩余 {remaining} 张。")


@app.command("install-herdr", hidden=True)
def cmd_install_herdr(
    yes: Annotated[bool, typer.Option("--yes", "-y", help="不交互确认，直接合并快捷键")] = False,
    overwrite_keys: Annotated[bool, typer.Option("--overwrite-keys", help="覆盖冲突快捷键")] = False,
    skip_check: Annotated[bool, typer.Option("--skip-check", help="跳过 herdr-app check")] = False,
    target: Annotated[Optional[str], typer.Option("--target", help="自定义 Herdr 配置目录")] = None,
) -> None:
    """将 Layout 与三个 Mod 安装到 Herdr 配置目录。"""
    from rich.console import Console
    from rich.table import Table

    from augment.herdr import HerdrError, install_herdr_assets

    console = Console()
    target_home = Path(target).expanduser().resolve() if target else None
    try:
        report = install_herdr_assets(target_home=target_home, merge_keys=False, run_checks=not skip_check)
    except HerdrError as exc:
        _echo_err(f"安装失败: {exc}")
        raise typer.Exit(1) from exc

    keys_path = report.layout_path.parent.parent / "keys.json"
    console.print(f"[green]✓ Layout 已复制:[/green] {report.layout_path}")
    for name, path in report.mod_paths.items():
        console.print(f"[green]✓ Mod 已复制:[/green] {name} -> {path}")

    plan = report.key_plan
    if plan.additions or plan.conflicts:
        table = Table(title=f"待合并快捷键 ({keys_path})")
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
                _echo_err(f"herdr-app check {mod_name} 失败: {msg}")
        if failed:
            raise typer.Exit(1)


# ======================================================================
# Unified Internal API (`augment _api ...`)
# ======================================================================
def _parse_ref_options(raw_refs: list[str] | None) -> list[QuestRef] | None:
    if raw_refs is None:
        return None
    parsed: list[QuestRef] = []
    for item in raw_refs:
        clean = item.strip()
        if not clean:
            continue
        if "::" in clean:
            t, u = clean.split("::", 1)
            parsed.append(QuestRef(title=t.strip() or u.strip(), url=u.strip()))
        else:
            parsed.append(QuestRef(title=clean, url=clean))
    return parsed


@api_app.command("get")
@_api_json
def api_get(
    quest_ref: Annotated[Optional[str], typer.Argument(help="节点 ID；留空返回整棵课题树与统计")] = None,
) -> Any:
    """查看整棵课题树，或传 ID 查看单节点完整上下文、子题与卡片。"""
    with _open_db() as db:
        if quest_ref is None:
            return build_ui_state(db)
        quest = db.resolve_quest(quest_ref)
        qdir = quest_dir(quest.id, db.home)
        cards = db.list_cards(quest_id=quest.id)
        return {
            "ok": True,
            "quest": quest.model_dump(),
            "study_minutes": _live_study_seconds(quest, utc_now()) // 60,
            "ancestors": [a.model_dump() for a in db.get_ancestors(quest.id)],
            "children": [c.model_dump() for c in db.get_children(quest.id)],
            "cards": [c.model_dump() for c in cards],
            "rework_cards": [c.model_dump() for c in cards if c.consecutive_again >= 2],
            "quest_dir": str(qdir),
            "notes_path": str(qdir / "notes.md"),
        }


@api_app.command("create")
@_api_json
def api_create(
    title: Annotated[str, typer.Argument(help="节点标题（未传 --question 时同时作核心问题）")],
    kind: Annotated[QuestKind, typer.Option("--kind", "-k", help="节点类型：quest / domain / goal")] = QuestKind.QUEST,
    question: Annotated[Optional[str], typer.Option("--question", "-q", help="核心问题或主线描述")] = None,
    parent: Annotated[Optional[str], typer.Option("--parent", "-p", help="父节点 ID、auto（AI 推荐）或 none")] = None,
    quest_id: Annotated[Optional[str], typer.Option("--id", help="自定义节点 slug ID")] = None,
    ref: Annotated[Optional[list[str]], typer.Option("--ref", help="参考资料 '标题::URL'（可重复）")] = None,
    order: Annotated[Optional[int], typer.Option("--order", help="同级排序位置")] = None,
) -> dict[str, Any]:
    """新建 quest / domain / goal 节点并实时同步 Herdr。"""
    from augment import workflow

    with _open_db() as db:
        resolved_parent = parent
        if kind == QuestKind.QUEST and parent and parent.strip().lower() == "auto":
            from augment.ai import suggest_parent

            sug = suggest_parent(db, (question or title).strip())
            resolved_parent = sug.recommendations[0].parent_id if sug.recommendations else None

        node = workflow.create_node(
            db,
            title=title,
            question=question,
            kind=kind,
            parent_ref=resolved_parent,
            quest_id=quest_id,
            refs=_parse_ref_options(ref),
            order_index=order,
        )
        return {"ok": True, "quest": node.model_dump()}


@api_app.command("update")
@_api_json
def api_update(
    quest_ref: Annotated[str, typer.Argument(help="要更新的节点 ID")],
    title: Annotated[Optional[str], typer.Option("--title", "-t", help="新标题")] = None,
    question: Annotated[Optional[str], typer.Option("--question", "-q", help="新核心问题")] = None,
    parent: Annotated[Optional[str], typer.Option("--parent", "-p", help="移动到新父节点 ID（传 none 升为顶层）")] = None,
    kind: Annotated[Optional[QuestKind], typer.Option("--kind", "-k", help="变更节点类型：quest / domain / goal")] = None,
    ref: Annotated[Optional[list[str]], typer.Option("--ref", help="新增或替换参考资料 '标题::URL'")] = None,
    replace_refs: Annotated[bool, typer.Option("--replace-refs", help="用 --ref 替换原有参考资料")] = False,
    order: Annotated[Optional[int], typer.Option("--order", help="同级排序位置")] = None,
) -> dict[str, Any]:
    """更新节点标题、问题、父节点、类型、参考资料或排序。"""
    from augment import workflow

    with _open_db() as db:
        updated, old_parent_id = workflow.update_node(
            db,
            quest_ref,
            title=title,
            question=question,
            parent_ref=parent,
            kind=kind,
            refs=_parse_ref_options(ref),
            replace_refs=replace_refs,
            order_index=order,
        )
        return {
            "ok": True,
            "quest": updated.model_dump(),
            "old_parent_id": old_parent_id,
            "new_parent_id": updated.parent_id,
        }


@api_app.command("delete")
@_api_json
def api_delete(
    quest_ref: Annotated[str, typer.Argument(help="要删除的节点 ID")],
    recursive: Annotated[bool, typer.Option("--recursive", "-r", help="若含子节点，递归删除整棵子树")] = False,
) -> dict[str, Any]:
    """从课题树删除节点（保留磁盘上的 notes.md）。"""
    from augment import workflow

    with _open_db() as db:
        deleted, removed_ids = workflow.delete_node(db, quest_ref, recursive=recursive)
        return {"ok": True, "deleted_id": deleted.id, "removed_ids": removed_ids, "notes_preserved": True}


@api_app.command("split")
@_api_json
def api_split(
    quest_ref: Annotated[str, typer.Argument(help="父课题 ID")],
    sub: Annotated[list[str], typer.Option("--sub", "-s", help="2–4 个子题，格式 '标题::问题' 或 '问题'")],
) -> dict[str, Any]:
    """将课题拆成 2–4 个子题。"""
    from augment import workflow

    parsed: list[tuple[str, str | None]] = []
    for raw in sub:
        if "::" in raw:
            t, q = raw.split("::", 1)
            parsed.append((t.strip(), q.strip()))
        else:
            clean = raw.strip()
            parsed.append((clean[:48], clean))
    with _open_db() as db:
        parent, created = workflow.split_quest(db, quest_ref, parsed)
        return {"ok": True, "parent": parent.model_dump(), "children": [c.model_dump() for c in created]}


@api_app.command("merge")
@_api_json
def api_merge(
    quest_ref: Annotated[str, typer.Argument(help="待合并父课题 ID")],
    synthesis: Annotated[str, typer.Option("--synthesis", "-s", help="由子题推出的父题完整结论（必填）")],
) -> dict[str, Any]:
    """子题全部通关后合并回父题。"""
    from augment import workflow

    with _open_db() as db:
        updated, parent = workflow.merge_quest(db, quest_ref, synthesis=synthesis)
        return {
            "ok": True,
            "quest": updated.model_dump(),
            "parent": parent.model_dump() if parent else None,
        }


@api_app.command("finish")
@_api_json
def api_finish(
    quest_ref: Annotated[str, typer.Argument(help="课题 ID")],
    motivation: Annotated[str, typer.Option("--motivation", help="核心：设计动机")] = "",
    mechanism: Annotated[str, typer.Option("--mechanism", help="核心：实现机制")] = "",
    assumptions: Annotated[str, typer.Option("--assumptions", help="可选：前提假设")] = "",
    boundaries: Annotated[str, typer.Option("--boundaries", help="可选：失效边界")] = "",
    conclusion: Annotated[str, typer.Option("--conclusion", "-c", help="可选：补充结论")] = "",
    notes_summary: Annotated[str, typer.Option("--notes-summary", help="写入 notes.md 提炼总结区的 Markdown")] = "",
    card: Annotated[Optional[list[str]], typer.Option("--card", help="复习卡 'idea::问题？::答案' 或 'structure::问题？::答案'")] = None,
    heptabase_card_id: Annotated[Optional[str], typer.Option("--heptabase-card-id", help="已绑定的 Heptabase 卡片 UUID")] = None,
    heptabase_whiteboard_id: Annotated[Optional[str], typer.Option("--heptabase-whiteboard-id", help="Heptabase 白板 UUID")] = None,
) -> dict[str, Any]:
    """一键收尾：写入 notes.md 总结 + 建 FSRS 卡片 + 标记通关 + 返回 Heptabase 载荷。"""
    from augment import workflow

    parsed_cards: list[tuple[CardType, str, str]] = []
    for raw in card or []:
        parts = raw.split("::")
        if len(parts) != 3:
            raise ValueError(f"--card 格式错误，应为 'idea::问题？::答案' 或 'structure::问题？::答案'：{raw}")
        ctype_raw, q_text, a_text = (p.strip() for p in parts)
        try:
            ctype = CardType(ctype_raw.lower())
        except ValueError as exc:
            raise ValueError(f"不支持的卡片类型 '{ctype_raw}'（仅支持 idea / structure）") from exc
        parsed_cards.append((ctype, q_text, a_text))

    with _open_db() as db:
        if not os.environ.get("PYTEST_CURRENT_TEST"):
            from augment.herdr import flush_notes_in_herdr

            target_quest = db.resolve_quest(quest_ref)
            flush_notes_in_herdr(target_quest.id)
        return workflow.finish_quest(
            db,
            quest_ref,
            motivation=motivation,
            mechanism=mechanism,
            assumptions=assumptions,
            boundaries=boundaries,
            conclusion=conclusion,
            notes_summary=notes_summary,
            cards=parsed_cards,
            heptabase_card_id=heptabase_card_id,
            heptabase_whiteboard_id=heptabase_whiteboard_id,
        )


@api_app.command("link-heptabase")
@_api_json
def api_link_heptabase(
    quest_ref: Annotated[str, typer.Argument(help="课题 ID")],
    card_id: Annotated[str, typer.Option("--card-id", help="Heptabase 笔记卡 UUID")],
    whiteboard_id: Annotated[Optional[str], typer.Option("--whiteboard-id", help="Heptabase 白板 UUID")] = None,
) -> dict[str, Any]:
    """绑定课题与已同步的 Heptabase 笔记卡 ID。"""
    from augment import workflow

    with _open_db() as db:
        updated = workflow.link_heptabase(db, quest_ref, card_id, whiteboard_id=whiteboard_id)
        return {"ok": True, "quest": updated.model_dump()}


@api_app.command("due")
@_api_json
def api_due(limit: Annotated[int, typer.Option("--limit", help="返回数量上限")] = 50) -> dict[str, Any]:
    """返回到期卡片列表与 FSRS 间隔预览。"""
    from augment.fsrs import preview_ratings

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
                    "consecutive_again": card.consecutive_again,
                    "due_at": card.due_at,
                    "previews": [
                        {"rating": p.rating, "label": p.label, "interval": p.interval_text, "next_due": p.next_due}
                        for p in previews
                    ],
                }
            )
        return {"due_count": len(items), "reviews_today": db.count_reviews_today(), "cards": items}


@api_app.command("rate")
@_api_json
def api_rate(
    card_id: Annotated[str, typer.Argument(help="卡片 ID")],
    rating: Annotated[int, typer.Argument(help="评分 1 到 4")],
    duration_ms: Annotated[Optional[int], typer.Option("--duration-ms", help="耗时毫秒")] = None,
) -> dict[str, Any]:
    """提交卡片 FSRS 评分。"""
    from augment import workflow
    from augment.fsrs import format_interval

    with _open_db() as db:
        updated, log = workflow.review_card(db, card_id, rating, duration_ms=duration_ms)
        delta = (parse_iso_utc(updated.due_at) - utc_now()).total_seconds()
        return {
            "ok": True,
            "card_id": updated.id,
            "quest_id": updated.quest_id,
            "rating": log.rating,
            "consecutive_again": updated.consecutive_again,
            "needs_rework": updated.consecutive_again >= 2,
            "next_due": updated.due_at,
            "next_interval": format_interval(delta),
            "remaining_due": len(db.list_due_cards()),
            "reviews_today": db.count_reviews_today(),
        }


@api_app.command("suggest-parent")
@_api_json
def api_suggest_parent(
    question: Annotated[str, typer.Argument(help="新课题核心问题")],
    model: Annotated[Optional[str], typer.Option("--model", help="模型名称（可选）")] = None,
) -> Any:
    """推荐最适合挂载的 1–3 个父节点（离线自动回退本地匹配）。"""
    from augment.ai import suggest_parent

    with _open_db() as db:
        return suggest_parent(db, question, model=model)


@api_app.command("state")
@_api_json
def api_state() -> Any:
    """输出 ui_state.json 快照并同步落盘（Mod 首次定位数据目录与调试用）。"""
    with _open_db() as db:
        return export_ui_state(db)


@api_app.command("theme")
@_api_json
def api_theme(
    mode: Annotated[Optional[str], typer.Argument(help="主题模式：light / dark / toggle；留空查询当前外观")] = None,
) -> dict[str, Any]:
    """查看或一键切换 Augment 黑白双主题（同步更新 Herdr 与运行中的 Emacs）。"""
    from augment.coach import detect_herdr_appearance
    from augment.herdr import switch_herdr_theme

    if mode is None:
        current = detect_herdr_appearance()
        return {
            "ok": True,
            "appearance": current,
            "theme": "augment-light" if current == "light" else "augment-dark",
        }
    return switch_herdr_theme(mode)


@api_app.command("bind-session")
@_api_json
def api_bind_session(
    quest_ref: Annotated[Optional[str], typer.Argument(help="课题 ID；留空取当前待绑定课题")] = None,
    agent: Annotated[Optional[str], typer.Option("--agent", help="Coach Agent 名称")] = None,
    session_id: Annotated[Optional[str], typer.Option("--session-id", help="显式指定会话 ID")] = None,
) -> dict[str, Any]:
    """捕获或绑定课题与 Coach CLI 会话 ID。"""
    from augment.coach import normalize_agent_name
    from augment.herdr import capture_pending_coach_session

    with _open_db() as db:
        chosen_agent = normalize_agent_name(agent or db.get_coach_agent())
        if session_id:
            if not quest_ref:
                raise ValueError("指定 --session-id 时必须提供课题 ID。")
            quest = db.resolve_quest(quest_ref)
            with db.unit_of_work():
                db.set_quest_session(quest.id, chosen_agent, session_id)
            return {"ok": True, "quest_id": quest.id, "agent": chosen_agent, "session_id": session_id}
        qid = db.resolve_quest(quest_ref).id if quest_ref else None
        captured = capture_pending_coach_session(db, quest_id=qid)
        if captured:
            export_ui_state(db)
        return {"ok": True, "quest_id": qid, "agent": chosen_agent, "session_id": captured}


if __name__ == "__main__":
    app()

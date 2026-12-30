"""Auto-generate Agent-facing `_api` command reference directly from Typer's command registry."""

from __future__ import annotations

import inspect
import typing
from typing import Any

from typer.models import ArgumentInfo, OptionInfo

COMMAND_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("查", ("get", "due", "suggest-parent")),
    ("增 / 改 / 删", ("create", "update", "delete")),
    ("拆题 / 合并 / 收尾", ("split", "merge", "finish", "link-heptabase")),
    ("复习", ("rate",)),
)


def _format_param(name: str, param: inspect.Parameter, hint: Any) -> str:
    required = param.default is inspect.Parameter.empty
    base_type = hint
    meta: list[Any] = []
    if typing.get_origin(hint) is typing.Annotated:
        args = typing.get_args(hint)
        base_type = args[0]
        meta = list(args[1:])

    opt_info = next((m for m in meta if isinstance(m, OptionInfo)), None)
    arg_info = next((m for m in meta if isinstance(m, ArgumentInfo)), None)

    if opt_info is not None:
        decls = [d for d in (opt_info.param_decls or ()) if d.startswith("--")]
        flag = decls[0] if decls else f"--{name.replace('_', '-')}"
        if base_type is bool:
            return f"[{flag}]"
        spec = f"{flag} <{name.upper()}>"
        return spec if required else f"[{spec}]"

    if arg_info is not None or opt_info is None:
        return f"<{name}>" if required else f"[{name}]"
    return ""


def _format_command_line(name: str, fn: Any) -> str:
    sig = inspect.signature(fn)
    hints = typing.get_type_hints(fn, include_extras=True)
    parts = [f"augment _api {name}"]
    for pname, param in sig.parameters.items():
        token = _format_param(pname, param, hints.get(pname, Any))
        if token:
            parts.append(token)
    usage = " ".join(parts)
    doc = inspect.getdoc(fn) or ""
    summary = doc.splitlines()[0].strip() if doc else ""
    return f"- `{usage}`" + (f" — {summary}" if summary else "")


def render_api_command_docs(groups: tuple[str, ...] | None = None) -> str:
    """Render Markdown reference for `_api` commands directly from Typer's registered commands."""
    from augment.cli import api_app

    registered = {cmd.name: cmd.callback for cmd in api_app.registered_commands if cmd.name and cmd.callback}
    selected = set(groups) if groups is not None else None

    lines: list[str] = []
    for group_name, cmd_names in COMMAND_GROUPS:
        if selected is not None and group_name not in selected:
            continue
        group_lines = [
            _format_command_line(name, registered[name])
            for name in cmd_names
            if name in registered
        ]
        if group_lines:
            lines.append(f"### {group_name}")
            lines.extend(group_lines)
            lines.append("")
    return "\n".join(lines).rstrip()

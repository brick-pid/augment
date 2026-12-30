"""Typed thin wrapper around `herdr-app` and `hc` with injectable runner for testing."""

from __future__ import annotations

import json
import re
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from augment.platform import agy_binary, launch_herdr_app


class HerdrError(RuntimeError):
    """Raised when a herdr-app or hc operation fails."""


@dataclass
class CommandOutput:
    returncode: int
    stdout: str
    stderr: str


RunnerFn = Callable[[list[str]], CommandOutput]


def default_runner(argv: list[str]) -> CommandOutput:
    proc = subprocess.run(argv, capture_output=True, text=True, check=False)
    return CommandOutput(returncode=proc.returncode, stdout=proc.stdout, stderr=proc.stderr)


@dataclass
class AgyConversation:
    id: str
    status: str
    title: str
    modified_at: str = ""


_AGY_CONV_LINE_RE = re.compile(
    r"^([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\s+"
    r".*?(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2})\s+(active|idle)\s+(.*)$",
    re.IGNORECASE,
)


def parse_agy_conversations(stdout: str) -> list[AgyConversation]:
    """Parse `agy conversations list --sort age --limit 0` into ordered conversations (oldest -> newest)."""
    items: list[AgyConversation] = []
    for line in stdout.splitlines():
        m = _AGY_CONV_LINE_RE.match(line.strip())
        if m:
            items.append(
                AgyConversation(
                    id=m.group(1),
                    modified_at=m.group(2).strip(),
                    status=m.group(3).lower(),
                    title=m.group(4).strip(),
                )
            )
    return items


class HerdrClient:
    """Thin typed facade over `herdr-app` and `hc` CLI calls."""

    def __init__(
        self,
        runner: RunnerFn = default_runner,
        *,
        platform: str | None = None,
    ) -> None:
        self.runner = runner
        self.platform = platform

    def run(self, argv: list[str]) -> CommandOutput:
        return self.runner(argv)

    def run_json(self, argv: list[str]) -> dict[str, Any]:
        out = self.runner(argv)
        raw = (out.stdout or "").strip()
        if out.returncode != 0:
            err_detail = (out.stderr or raw or f"exit {out.returncode}").strip()
            raise HerdrError(f"命令执行失败 {' '.join(argv)}: {err_detail}")
        if not raw:
            return {}
        try:
            return json.loads(raw)
        except json.JSONDecodeError as exc:
            raise HerdrError(f"无法解析 JSON 输出 ({' '.join(argv)}): {raw}") from exc

    def status(self) -> dict[str, Any] | None:
        out = self.runner(["herdr-app", "status"])
        if out.returncode != 0:
            return None
        try:
            return json.loads(out.stdout)
        except json.JSONDecodeError:
            return None

    def ls(self) -> dict[str, Any]:
        return self.run_json(["herdr-app", "ls"])

    def do(self, command: str, payload: dict[str, Any]) -> dict[str, Any]:
        return self.run_json(["herdr-app", "do", command, json.dumps(payload)])

    def do_flags(self, command: str, *flags: str, required: bool = False) -> CommandOutput:
        argv = ["herdr-app", "do", command, *flags]
        if required:
            self.run_json(argv)
            return CommandOutput(0, "", "")
        return self.runner(argv)

    def check_mod(self, mod_dir: Path) -> tuple[bool, str]:
        out = self.runner(["herdr-app", "check", str(mod_dir)])
        msg = (out.stdout or out.stderr or "ok").strip()
        return out.returncode == 0, msg

    def ensure_running(self, *, timeout: float = 10.0) -> dict[str, Any]:
        st = self.status()
        if st is None:
            try:
                launch_herdr_app(platform=self.platform)
            except RuntimeError as exc:
                raise HerdrError(str(exc)) from exc
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                time.sleep(0.4)
                st = self.status()
                if st is not None:
                    break
            if st is None:
                raise HerdrError("启动 Herdr 桌面版超时，请先手动打开 Herdr 后重试。")

        overlays = st.get("overlays") or []
        if "frame-welcome" in overlays:
            self.do_flags("overlay.close", "--id", "frame-welcome")
            st = self.status() or st
        return st

    # ------------------------------------------------------------------
    # `hc` terminal primitives
    # ------------------------------------------------------------------
    def hc_get(self, address: str) -> dict[str, Any] | None:
        out = self.runner(["hc", "get", address, "--json"])
        if out.returncode != 0 or not out.stdout.strip():
            return None
        try:
            return json.loads(out.stdout)
        except json.JSONDecodeError:
            return None

    def hc_ls_by_role(self, role: str, *, include_all: bool = False) -> list[dict[str, Any]]:
        argv = ["hc", "ls"]
        if include_all:
            argv.append("--all")
        argv.extend(["--label", f"augment.role={role}", "--json"])
        out = self.runner(argv)
        if out.returncode != 0 or not out.stdout.strip():
            return []
        try:
            data = json.loads(out.stdout)
        except json.JSONDecodeError:
            return []
        result: list[dict[str, Any]] = []
        for item in data.get("terminals") or []:
            addr = str(item.get("address") or "")
            if not addr:
                continue
            detail = self.hc_get(addr)
            if detail is not None:
                result.append(detail)
            else:
                merged = dict(item)
                merged.setdefault("labels", {"augment.role": role})
                result.append(merged)
        return result

    def hc_list_augment_terminals(self) -> list[dict[str, Any]]:
        seen: set[str] = set()
        result: list[dict[str, Any]] = []
        for role, include_all in (("coach", True), ("notes", False), ("lab", False)):
            for term in self.hc_ls_by_role(role, include_all=include_all):
                addr = str(term.get("address") or "")
                if addr and addr not in seen:
                    seen.add(addr)
                    result.append(term)
        return result

    def hc_label(self, address: str, *labels: str) -> CommandOutput:
        return self.runner(["hc", "label", address, *labels])

    def hc_keys(self, address: str, *keys: str) -> CommandOutput:
        return self.runner(["hc", "keys", address, *keys])

    def hc_wait(self, address: str, *, timeout: int = 15) -> CommandOutput:
        return self.runner(["hc", "wait", address, "--timeout", str(timeout)])

    def hc_send(self, address: str, text: str) -> CommandOutput:
        return self.runner(["hc", "send", address, text])

    def hc_read(self, address: str, *, lines: int = 6) -> CommandOutput:
        return self.runner(["hc", "read", address, "--lines", str(lines)])

    def hc_kill(self, address: str) -> CommandOutput:
        return self.runner(["hc", "kill", address])

    def hc_rm(self, address: str) -> CommandOutput:
        return self.runner(["hc", "rm", address])

    def list_agy_conversations(self) -> list[AgyConversation]:
        out = self.runner([agy_binary(platform=self.platform), "conversations", "list", "--sort", "age", "--limit", "0"])
        if out.returncode != 0 or not out.stdout:
            return []
        return parse_agy_conversations(out.stdout)

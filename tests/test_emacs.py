"""Tests for Emacs as the middle-pane notes editor: launch, live-reload eval, persistence, and safe save/exit."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from augment.cli import app
from augment.coach import (
    _EMACS_STARTUP_ELISP,
    build_emacs_startup_elisp,
    build_notes_argv,
    detect_herdr_appearance,
)
from augment.db import AugmentDB
from augment.herdr import (
    CommandOutput,
    NotesSaveError,
    _is_emacs_editor,
    _save_notes_before_switch,
)

runner = CliRunner()


def test_is_emacs_editor_variants() -> None:
    for name in ("emacs", "emacs-31.1", "emacs-arm64-11", "emacs-nw", "emacsclient"):
        assert _is_emacs_editor(name) is True
    for name in ("vim", "nvim", "micro", "nano", "zsh", ""):
        assert _is_emacs_editor(name) is False


@pytest.mark.skipif(os.name == "nt", reason="executes the POSIX notes command")
@pytest.mark.parametrize(
    ("editor_arg", "editor_env", "bin_name", "expected_args"),
    [
        ("emacs", None, "emacs", ["-nw", "--eval", _EMACS_STARTUP_ELISP, "notes.md"]),
        ("emacs -nw", None, "emacs", ["-nw", "--eval", _EMACS_STARTUP_ELISP, "notes.md"]),
        (None, "emacs", "emacs", ["-nw", "--eval", _EMACS_STARTUP_ELISP, "notes.md"]),
        ("Emacs", None, "Emacs", ["-nw", "--eval", _EMACS_STARTUP_ELISP, "notes.md"]),
        ("emacs-nw", None, "emacs-nw", ["--eval", _EMACS_STARTUP_ELISP, "notes.md"]),
        ("emacsclient", None, "emacsclient", ["-t", "notes.md"]),
        ("emacsclient -t", None, "emacsclient", ["-t", "notes.md"]),
    ],
)
def test_posix_emacs_launch_args(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    editor_arg: str | None,
    editor_env: str | None,
    bin_name: str,
    expected_args: list[str],
) -> None:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "launch.json"
    exe = bindir / bin_name
    exe.write_text(
        "#!/bin/sh\n"
        f'exec "{sys.executable}" -c '
        '"import json, os, sys; '
        "open(os.environ['LAUNCH_LOG'], 'w', encoding='utf-8').write("
        "json.dumps({'editor': os.path.basename(sys.argv[1]), 'args': sys.argv[2:]}))\" "
        '"$0" "$@"\n',
        encoding="utf-8",
    )
    exe.chmod(0o755)

    monkeypatch.setenv("SHELL", "/bin/sh")
    monkeypatch.delenv("AUGMENT_EMACS_THEME", raising=False)
    with AugmentDB(home=tmp_path / "data") as db:
        q = db.create_quest(title="Emacs Test", question="How does Emacs auto-revert?")
        argv = build_notes_argv(q, tmp_path / "data", editor=editor_arg, appearance="dark", platform="darwin")

    command = argv[2].split("; printf '", 1)[0]
    env = {"PATH": f"{bindir}:/usr/bin:/bin", "HOME": str(tmp_path), "LAUNCH_LOG": str(log)}
    if editor_env:
        env["AUGMENT_EDITOR"] = editor_env
    subprocess.run(["/bin/sh", "-c", command], cwd=tmp_path, env=env, check=True, capture_output=True, text=True)
    result = json.loads(log.read_text(encoding="utf-8"))
    assert result["editor"].lower() == bin_name.lower()
    assert result["args"] == expected_args


def test_emacs_theme_follows_herdr_appearance(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AUGMENT_EMACS_THEME", raising=False)
    # Default dark when settings.json is missing
    assert detect_herdr_appearance(tmp_path) == "dark"
    dark_elisp = build_emacs_startup_elisp(appearance="dark")
    assert "modus-vivendi" in dark_elisp and "unspecified-bg" in dark_elisp

    # Light mode switches to modus-operandi
    (tmp_path / "settings.json").write_text(json.dumps({"appearance": "light"}), encoding="utf-8")
    assert detect_herdr_appearance(tmp_path) == "light"
    light_elisp = build_emacs_startup_elisp(appearance="light")
    assert "modus-operandi" in light_elisp and "unspecified-bg" in light_elisp

    # Opt-out via AUGMENT_EMACS_THEME=keep preserves user init.el theme
    keep_elisp = build_emacs_startup_elisp(appearance="dark", theme_override="keep")
    assert "load-theme" not in keep_elisp


def test_windows_emacs_notes_argv(tmp_path: Path) -> None:
    with AugmentDB(home=tmp_path) as db:
        q = db.create_quest(title="Win Emacs", question="Does Emacs -nw work on Windows?")
        win_argv = build_notes_argv(q, tmp_path, editor="emacs", platform="win32")
    assert win_argv[0] in {"pwsh", "powershell"}
    assert "$ed = 'emacs'" in win_argv[3]
    assert "confirm-kill-emacs nil" in win_argv[3]
    assert "global-auto-revert-mode 1" in win_argv[3]
    assert "-nw" in win_argv[3]


class FakeEmacsTerminal:
    def __init__(self, editor: str = "emacs-arm64-11", fail_key: list[str] | None = None, stay_open: bool = False):
        self.editor: str | None = editor
        self.fail_key = fail_key
        self.stay_open = stay_open
        self.keys: list[list[str]] = []

    def __call__(self, argv: list[str]) -> CommandOutput:
        if argv[:2] == ["hc", "get"]:
            return CommandOutput(
                0,
                json.dumps(
                    {
                        "state": "live",
                        "foreground": {"name": self.editor or "zsh"},
                        "labels": {"augment.editor": "emacs" if self.editor else "shell"},
                    }
                ),
                "",
            )
        if argv[:2] == ["hc", "keys"]:
            sent = argv[3:]
            self.keys.append(sent)
            if sent == self.fail_key:
                return CommandOutput(1, "", "key send failed")
            if sent == ["ctrl+x", "ctrl+c"] and not self.stay_open:
                self.editor = None
            return CommandOutput(0, "", "")
        if argv[:2] == ["hc", "read"]:
            return CommandOutput(0, "Save file /tmp/notes.md? (y, n, !, ., q, C-r, C-f, d or C-h)", "")
        raise AssertionError(argv)


def test_emacs_saves_and_quits_cleanly() -> None:
    term = FakeEmacsTerminal(editor="emacs-arm64-11")
    assert _save_notes_before_switch(["t1"], runner=term, sleep_fn=lambda _: None) == ["t1"]
    assert term.keys == [["ctrl+g", "ctrl+g"], ["ctrl+x", "ctrl+s"], ["ctrl+x", "ctrl+c"]]


def test_emacs_failed_save_aborts_before_quit() -> None:
    term = FakeEmacsTerminal(fail_key=["ctrl+x", "ctrl+s"])
    with pytest.raises(NotesSaveError, match="key send failed"):
        _save_notes_before_switch(["t1"], force=True, runner=term, sleep_fn=lambda _: None)
    assert term.keys == [["ctrl+g", "ctrl+g"], ["ctrl+x", "ctrl+s"]]


def test_emacs_still_open_aborts_switch() -> None:
    term = FakeEmacsTerminal(stay_open=True)
    with pytest.raises(NotesSaveError, match="Save file"):
        _save_notes_before_switch(["t1"], force=True, runner=term, sleep_fn=lambda _: None)


def test_cli_study_and_api_persist_notes_editor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AUGMENT_HOME", str(tmp_path))

    # Default is auto
    r0 = runner.invoke(app, ["_api", "editor"])
    assert r0.exit_code == 0, r0.output
    assert json.loads(r0.output)["notes_editor"] == "auto"

    # Setting via `augment study --editor emacs` persists in DB
    r1 = runner.invoke(app, ["study", "react-vs-cot", "--editor", "emacs", "--no-herdr", "--json"])
    assert r1.exit_code == 0, r1.output
    assert json.loads(r1.output)["notes_editor"] == "emacs"

    r2 = runner.invoke(app, ["_api", "editor"])
    assert json.loads(r2.output)["notes_editor"] == "emacs"

    # Resetting to auto clears stored preference
    r3 = runner.invoke(app, ["_api", "editor", "auto"])
    assert r3.exit_code == 0, r3.output
    assert json.loads(r3.output)["notes_editor"] == "auto"

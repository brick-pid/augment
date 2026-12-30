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
    build_notes_argv,
    detect_herdr_appearance,
    ensure_emacs_helper_file,
    render_emacs_helper_elisp,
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
    ("editor_arg", "editor_env", "bin_name", "expected_prefix"),
    [
        ("emacs", None, "emacs", ["-nw", "-l"]),
        ("emacs -nw", None, "emacs", ["-nw", "-l"]),
        (None, "emacs", "emacs", ["-nw", "-l"]),
        ("Emacs", None, "Emacs", ["-nw", "-l"]),
        ("emacs-nw", None, "emacs-nw", ["-l"]),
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
    expected_prefix: list[str],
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

    data_home = tmp_path / "data with space"
    monkeypatch.setenv("SHELL", "/bin/sh")
    monkeypatch.delenv("AUGMENT_EMACS_THEME", raising=False)
    with AugmentDB(home=data_home) as db:
        q = db.create_quest(title="Emacs Test", question="How does Emacs auto-revert?")
        argv = build_notes_argv(q, data_home, editor=editor_arg, platform="darwin")

    command = argv[2].split("; printf '", 1)[0]
    env = {"PATH": f"{bindir}:/usr/bin:/bin", "HOME": str(tmp_path), "LAUNCH_LOG": str(log)}
    if editor_env:
        env["AUGMENT_EDITOR"] = editor_env
    subprocess.run(["/bin/sh", "-c", command], cwd=tmp_path, env=env, check=True, capture_output=True, text=True)
    result = json.loads(log.read_text(encoding="utf-8"))
    assert result["editor"].lower() == bin_name.lower()
    if bin_name == "emacsclient":
        assert result["args"] == expected_prefix
    else:
        helper_path = str(data_home / "emacs-augment.el")
        assert (data_home / "emacs-augment.el").is_file()
        assert result["args"] == [*expected_prefix, helper_path, "notes.md"]


def test_emacs_theme_follows_herdr_appearance(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AUGMENT_EMACS_THEME", raising=False)
    # Default dark when settings.json is missing
    assert detect_herdr_appearance(tmp_path) == "dark"
    (tmp_path / "settings.json").write_text(json.dumps({"appearance": "light"}), encoding="utf-8")
    assert detect_herdr_appearance(tmp_path) == "light"

    elisp = render_emacs_helper_elisp(herdr_home=tmp_path)
    assert "lexical-binding: t" in elisp
    assert "modus-vivendi" in elisp and "modus-operandi" in elisp
    assert "unspecified-bg" in elisp
    assert "file-notify-add-watch" in elisp
    assert "[sigusr1]" in elisp and "sigusr2" not in elisp
    assert "augment--enable-markdown" in elisp and "gfm-mode" in elisp
    assert "augment--on-after-revert" in elisp and "after-revert-hook" in elisp
    assert "auto-save-visited-mode" in elisp and "auto-save-visited-interval 1" in elisp
    assert "augment--on-focus-change" in elisp
    assert "server-start" in elisp and "augment--save-notes-now" in elisp and "augment--save-and-quit" in elisp
    assert str((tmp_path / "settings.json").resolve().as_posix()) in elisp

    helper_file = ensure_emacs_helper_file(tmp_path / "data", herdr_home=tmp_path)
    assert helper_file.is_file()


def test_switch_herdr_theme_installs_themes_and_toggles_appearance(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from augment.herdr import switch_herdr_theme

    herdr_home = tmp_path / "herdr-app"
    monkeypatch.setenv("HERDR_APP_HOME", str(herdr_home))
    calls: list[list[str]] = []

    def fake_runner(argv: list[str]) -> CommandOutput:
        calls.append(argv)
        return CommandOutput(0, json.dumps({"ok": True}), "")

    # Toggle from default dark -> light
    res_light = switch_herdr_theme("toggle", target_home=herdr_home, runner=fake_runner, signal_emacs=False)
    assert res_light["appearance"] == "light"
    assert res_light["theme"] == "augment-light"
    assert res_light["herdr_applied"] is True
    assert (herdr_home / "themes" / "augment-light.json").is_file()
    assert (herdr_home / "themes" / "augment-dark.json").is_file()
    assert json.loads((herdr_home / "settings.json").read_text(encoding="utf-8"))["appearance"] == "light"
    assert ["herdr-app", "do", "app.theme", "--name", "augment-light"] in calls

    # Validate both theme JSON files have valid 16-color ANSI arrays and required keys
    for fname in ("augment-light.json", "augment-dark.json"):
        data = json.loads((herdr_home / "themes" / fname).read_text(encoding="utf-8"))
        assert len(data["ansi"]) == 16
        assert data["background"].startswith("#")
        assert "chrome" in data["colors"] and "accent" in data["colors"]

    # Toggle again -> dark
    res_dark = switch_herdr_theme("toggle", target_home=herdr_home, runner=fake_runner, signal_emacs=False)
    assert res_dark["appearance"] == "dark"
    assert res_dark["theme"] == "augment-dark"
    assert json.loads((herdr_home / "settings.json").read_text(encoding="utf-8"))["appearance"] == "dark"
    assert ["herdr-app", "do", "app.theme", "--name", "augment-dark"] in calls


def test_windows_emacs_notes_argv(tmp_path: Path) -> None:
    with AugmentDB(home=tmp_path) as db:
        q = db.create_quest(title="Win Emacs", question="Does Emacs -nw work on Windows?")
        win_argv = build_notes_argv(q, tmp_path, editor="emacs", platform="win32")
    assert win_argv[0] in {"pwsh", "powershell"}
    assert "$ed = 'emacs'" in win_argv[3]
    assert "-nw" in win_argv[3]
    assert "emacs-augment.el" in win_argv[3]


class FakeEmacsTerminal:
    def __init__(
        self,
        editor: str = "emacs-arm64-11",
        *,
        pid: int | None = 4242,
        eval_error: str | None = None,
        fail_key: list[str] | None = None,
        stay_open: bool = False,
    ):
        self.editor: str | None = editor
        self.pid = pid
        self.eval_error = eval_error
        self.fail_key = fail_key
        self.stay_open = stay_open
        self.evals: list[tuple[str, str]] = []
        self.keys: list[list[str]] = []

    def __call__(self, argv: list[str]) -> CommandOutput:
        if argv[:2] == ["hc", "get"]:
            fg: dict[str, object] = {"name": self.editor or "zsh"}
            if self.editor and self.pid is not None:
                fg["pid"] = self.pid
            return CommandOutput(
                0,
                json.dumps(
                    {
                        "state": "live",
                        "foreground": fg,
                        "labels": {"augment.editor": "emacs" if self.editor else "shell"},
                    }
                ),
                "",
            )
        if argv and os.path.basename(argv[0]) == "emacsclient":
            server = argv[argv.index("-s") + 1]
            expr = argv[argv.index("--eval") + 1]
            self.evals.append((server, expr))
            if self.eval_error:
                return CommandOutput(1, "", self.eval_error)
            if "save-and-quit" in expr and not self.stay_open:
                self.editor = None
            return CommandOutput(0, '"ok"\n', "")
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


def test_emacs_saves_and_quits_via_emacsclient_eval() -> None:
    term = FakeEmacsTerminal(editor="emacs-arm64-11", pid=4242)
    assert _save_notes_before_switch(["t1"], runner=term, sleep_fn=lambda _: None) == ["t1"]
    assert term.evals == [("augment-4242", "(augment--save-and-quit)")]
    assert term.keys == []


def test_emacs_falls_back_to_keys_only_when_server_socket_missing() -> None:
    term = FakeEmacsTerminal(editor="emacs-arm64-11", pid=4242, eval_error="emacsclient: can't find socket")
    assert _save_notes_before_switch(["t1"], runner=term, sleep_fn=lambda _: None) == ["t1"]
    assert term.keys == [["ctrl+g", "ctrl+g"], ["ctrl+x", "ctrl+s"], ["ctrl+x", "ctrl+c"]]


def test_flush_notes_in_herdr_saves_emacs_in_place_via_emacsclient() -> None:
    from augment.herdr import flush_notes_in_herdr

    evals: list[tuple[str, str]] = []
    sent_keys: list[list[str]] = []

    def fake_runner(argv: list[str]) -> CommandOutput:
        if argv[:2] == ["hc", "ls"]:
            return CommandOutput(0, json.dumps({"terminals": [{"address": "t1", "state": "live"}]}), "")
        if argv[:2] == ["hc", "get"]:
            return CommandOutput(
                0,
                json.dumps(
                    {
                        "address": "t1",
                        "state": "live",
                        "foreground": {"name": "Emacs-arm64-11", "pid": 7777},
                        "labels": {"augment.role": "notes", "augment.quest": "q1", "augment.editor": "emacs"},
                    }
                ),
                "",
            )
        if argv and os.path.basename(argv[0]) == "emacsclient":
            evals.append((argv[argv.index("-s") + 1], argv[argv.index("--eval") + 1]))
            return CommandOutput(0, '"ok"\n', "")
        if argv[:2] == ["hc", "keys"]:
            sent_keys.append(argv[3:])
            return CommandOutput(0, "", "")
        raise AssertionError(argv)

    # Matching quest flushes via emacsclient --eval without injecting any keystrokes
    assert flush_notes_in_herdr("q1", runner=fake_runner, sleep_fn=lambda _: None) == ["t1"]
    assert evals == [("augment-7777", "(augment--save-notes-now)")]
    assert sent_keys == []

    # Non-matching quest is untouched
    evals.clear()
    assert flush_notes_in_herdr("other-quest", runner=fake_runner, sleep_fn=lambda _: None) == []
    assert evals == []


def test_emacs_failed_save_aborts_before_quit() -> None:
    term = FakeEmacsTerminal(pid=4242, eval_error="*ERROR*: Buffer notes.md is read-only")
    with pytest.raises(NotesSaveError, match="read-only"):
        _save_notes_before_switch(["t1"], force=True, runner=term, sleep_fn=lambda _: None)
    assert term.keys == []


def test_emacs_still_open_aborts_switch() -> None:
    term = FakeEmacsTerminal(stay_open=True)
    with pytest.raises(NotesSaveError, match="Save file"):
        _save_notes_before_switch(["t1"], force=True, runner=term, sleep_fn=lambda _: None)


def test_cli_study_persists_notes_editor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AUGMENT_HOME", str(tmp_path))

    # Setting via `augment study --editor emacs` persists in DB
    r1 = runner.invoke(app, ["study", "self-alias-resolution", "--editor", "emacs", "--no-herdr", "--json"])
    assert r1.exit_code == 0, r1.output
    assert json.loads(r1.output)["notes_editor"] == "emacs"
    with AugmentDB(home=tmp_path) as db:
        assert db.get_notes_editor() == "emacs"

    # Resetting to auto clears stored preference
    r2 = runner.invoke(app, ["study", "self-alias-resolution", "--editor", "auto", "--no-herdr", "--json"])
    assert r2.exit_code == 0, r2.output
    assert json.loads(r2.output)["notes_editor"] == "auto"
    with AugmentDB(home=tmp_path) as db:
        assert db.get_notes_editor() is None

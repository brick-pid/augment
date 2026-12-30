"""Tests for micro as the notes editor: launch, save, and failed-save protection."""

from __future__ import annotations

import json
import os
import subprocess

import pytest

from augment.coach import build_notes_argv
from augment.db import AugmentDB
from augment.herdr import (
    CommandOutput,
    NotesSaveError,
    NotesUnsavedError,
    _save_notes_before_switch,
)


@pytest.mark.skipif(os.name == "nt", reason="executes the POSIX notes command")
@pytest.mark.parametrize(
    ("available", "editor_env", "visual_env", "expected", "expected_args"),
    [
        (["micro", "vim", "nano"], None, None, "micro", ["-softwrap", "true", "-reload", "auto", "notes.md"]),
        (["nvim", "vim"], None, None, "nvim", ["-c", "set autoread updatetime=800", "-c", "autocmd FocusGained,BufEnter,CursorHold,CursorHoldI * silent! checktime", "notes.md"]),
        (["micro", "vim"], "nano", None, "nano", ["notes.md"]),
        (["micro", "vim"], None, "nano", "nano", ["notes.md"]),
    ],
)
def test_posix_notes_editor_selection(tmp_path, monkeypatch, available, editor_env, visual_env, expected, expected_args):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "launch.txt"
    names = set(available)
    names.update(n for n in (editor_env, visual_env) if n)
    for name in names:
        exe = bindir / name
        exe.write_text(
            "#!/bin/sh" + chr(10)
            + 'printf "%s" "' + name + '" > "$LAUNCH_LOG"' + chr(10)
            + 'for arg do printf "|%s" "$arg" >> "$LAUNCH_LOG"; done' + chr(10),
            encoding="utf-8",
        )
        exe.chmod(0o755)

    monkeypatch.setenv("SHELL", "/bin/sh")
    with AugmentDB(home=tmp_path / "data") as db:
        q = db.create_quest(title="Notes Test", question="Which editor?")
        argv = build_notes_argv(q, tmp_path / "data", platform="darwin")

    # Run only the editor-selection part, before the banner and the persistent shell.
    command, sep, _ = argv[2].partition("; printf '")
    assert sep
    env = {"PATH": f"{bindir}:/usr/bin:/bin", "HOME": str(tmp_path), "LAUNCH_LOG": str(log)}
    if editor_env:
        env["EDITOR"] = editor_env
    if visual_env:
        env["VISUAL"] = visual_env
    result = subprocess.run(["/bin/sh", "-c", command], cwd=tmp_path, env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert log.exists(), (result.stdout, result.stderr, command)
    assert log.read_text(encoding="utf-8").split("|") == [expected, *expected_args]
class FakeTerminal:
    def __init__(self, editor="micro", fail_key=None, stay_open=False):
        self.editor = editor
        self.fail_key = fail_key
        self.stay_open = stay_open
        self.keys = []

    def __call__(self, argv):
        if argv[:2] == ["hc", "get"]:
            return CommandOutput(0, json.dumps({
                "state": "live",
                "foreground": {"name": self.editor or "zsh"},
                "labels": {"augment.editor": self.editor or "shell"},
            }), "")
        if argv[:2] == ["hc", "keys"]:
            self.keys.append(argv[3:])
            if argv[3:] == self.fail_key:
                return CommandOutput(1, "", "send failed")
            if argv[3:] in (["ctrl+q"], ["shift+z", "shift+z"]) and not self.stay_open:
                self.editor = None
            return CommandOutput(0, "", "")
        if argv[:2] == ["hc", "read"]:
            return CommandOutput(0, "Save changes to notes.md before closing? (y,n,esc)", "")
        raise AssertionError(argv)


def test_micro_saves_then_quits():
    term = FakeTerminal()
    assert _save_notes_before_switch(["t1"], runner=term, sleep_fn=lambda _: None) == ["t1"]
    assert term.keys == [["ctrl+s"], ["ctrl+q"]]


def test_micro_failed_save_does_not_quit():
    term = FakeTerminal(fail_key=["ctrl+s"])
    with pytest.raises(NotesSaveError, match="send failed"):
        _save_notes_before_switch(["t1"], force=True, runner=term, sleep_fn=lambda _: None)
    assert term.keys == [["ctrl+s"]]


def test_micro_still_open_aborts_switch():
    term = FakeTerminal(stay_open=True)
    with pytest.raises(NotesSaveError, match="Save changes"):
        _save_notes_before_switch(["t1"], force=True, runner=term, sleep_fn=lambda _: None)


def test_vim_still_exits_with_zz_and_nano_prompts():
    vim = FakeTerminal(editor="vim")
    assert _save_notes_before_switch(["t1"], runner=vim, sleep_fn=lambda _: None) == ["t1"]
    assert vim.keys == [["esc", "esc"], ["shift+z", "shift+z"]]
    nano = FakeTerminal(editor="nano")
    with pytest.raises(NotesUnsavedError):
        _save_notes_before_switch(["t1"], runner=nano, sleep_fn=lambda _: None)
    assert nano.keys == []

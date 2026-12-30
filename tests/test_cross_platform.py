"""Cross-platform tests covering macOS and Windows paths, shells, editor tracking, and keybindings."""

from __future__ import annotations

from pathlib import Path

import pytest

from augment.coach import SUPPORTED_AGENTS, build_coach_argv, build_notes_argv
from augment.db import AugmentDB
from augment.herdr import install_herdr_assets, platform_keybindings
from augment.paths import augment_home, herdr_app_home


def test_cross_platform_paths(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("AUGMENT_HOME", raising=False)
    monkeypatch.delenv("HERDR_APP_HOME", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))

    # macOS paths
    assert augment_home(platform="darwin") == (tmp_path / "home" / ".local" / "share" / "augment").resolve()
    assert herdr_app_home(platform="darwin") == (tmp_path / "home" / ".config" / "herdr-app").resolve()

    # Windows paths
    win_local = tmp_path / "Local"
    win_roaming = tmp_path / "Roaming"
    monkeypatch.setenv("LOCALAPPDATA", str(win_local))
    monkeypatch.setenv("APPDATA", str(win_roaming))
    assert augment_home(platform="win32") == (win_local / "augment").resolve()
    assert herdr_app_home(platform="win32") == (win_roaming / "herdr-app").resolve()

    # Explicit overrides win on both platforms
    custom = tmp_path / "custom"
    monkeypatch.setenv("AUGMENT_HOME", str(custom))
    assert augment_home(platform="win32") == custom.resolve()
    assert augment_home(platform="darwin") == custom.resolve()


@pytest.mark.parametrize(
    ("agent", "expected_flag"),
    [
        ("agy", "-i"),
        ("gemini", "-i"),
        ("claude", ""),
        ("codex", "--no-daemon"),
        ("pi", ""),
    ],
)
def test_coach_command_table_macos_and_windows(tmp_path: Path, agent: str, expected_flag: str) -> None:
    assert agent in SUPPORTED_AGENTS
    with AugmentDB(home=tmp_path) as db:
        q = db.create_quest(
            title="It's a test",
            question="Why does Alice's model converge?",
        )

        # Windows PowerShell Coach command
        win_coach = build_coach_argv(db, q, agent=agent, platform="win32")
        assert win_coach[0] in {"pwsh", "powershell"}
        assert win_coach[1:3] == ["-NoExit", "-Command"]
        assert f"& {agent} " in win_coach[3]
        if expected_flag:
            assert f" {expected_flag} " in win_coach[3]
        # Single quote in question is doubled for PowerShell safety
        assert "Alice''s" in win_coach[3]

        # macOS POSIX Coach command
        mac_coach = build_coach_argv(db, q, agent=agent, platform="darwin")
        assert mac_coach[1] == "-lc"
        assert agent in mac_coach[2]
        if expected_flag:
            assert f" {expected_flag} " in mac_coach[2]

        # Resumed Coach command on both platforms
        sid = "ea6e902c-8f9c-4c63-8897-b41879a00c6d"
        win_resume = build_coach_argv(db, q, agent=agent, platform="win32", resume_session_id=sid)
        mac_resume = build_coach_argv(db, q, agent=agent, platform="darwin", resume_session_id=sid)
        assert sid in win_resume[3] and sid in mac_resume[2]
        if agent == "pi":
            assert "--session" in win_resume[3] and "--session" in mac_resume[2]
        elif agent == "codex":
            assert "resume " in win_resume[3] and "resume " in mac_resume[2]
        else:
            assert "--resume" in win_resume[3] and "--resume" in mac_resume[2]


def test_notes_command_editor_tracking_macos_and_windows(tmp_path: Path) -> None:
    with AugmentDB(home=tmp_path) as db:
        q = db.create_quest(title="Notes Test", question="Why protect unsaved notes?")

        # Windows PowerShell notes command
        win_notes = build_notes_argv(q, tmp_path, platform="win32")
        assert win_notes[0] in {"pwsh", "powershell"}
        assert "$env:EDITOR" in win_notes[3]
        assert "notes.md" in win_notes[3]
        assert "augment.editor=" in win_notes[3]

        # macOS notes command
        mac_notes = build_notes_argv(q, tmp_path, platform="darwin")
        assert mac_notes[1] == "-lc"
        assert "micro nvim vim nano vi" in mac_notes[2]
        assert "'micro','nvim','vim','nano','vi'" in win_notes[3]
        assert "eval \"$ed -softwrap true -reload auto notes.md\"" in mac_notes[2]
        assert "@('-softwrap', 'true', '-reload', 'auto')" in win_notes[3]
        assert "augment.editor=" in mac_notes[2]


def test_platform_keybindings_adaptation(tmp_path: Path) -> None:
    raw = {
        "global": {
            "ctrl-shift-a": "mod.open:augment-add",
            "ctrl-shift-r": "mod.open:augment-review",
        },
        "layout:augment": {
            "ctrl-shift-b": "layout.toggle:augment-map",
        },
    }
    win_keys = platform_keybindings(raw, platform="win32")
    assert win_keys["global"]["ctrl-shift-a"] == "mod.open:augment-add"
    assert win_keys["layout:augment"]["ctrl-shift-b"] == "layout.toggle:augment-map"

    mac_keys = platform_keybindings(raw, platform="darwin")
    assert mac_keys["global"]["cmd-shift-a"] == "mod.open:augment-add"
    assert mac_keys["global"]["cmd-shift-r"] == "mod.open:augment-review"
    assert mac_keys["layout:augment"]["cmd-b"] == "layout.toggle:augment-map"

    # Installing for Windows writes ctrl-shift-* keys without macOS cmd-* bindings
    report = install_herdr_assets(
        target_home=tmp_path,
        merge_keys=True,
        run_checks=False,
        platform="win32",
    )
    assert report.keys_merged is True
    keys_text = (tmp_path / "keys.json").read_text(encoding="utf-8")
    assert "ctrl-shift-a" in keys_text
    assert "cmd-shift-a" not in keys_text

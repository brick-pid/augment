"""Cross-platform tests covering macOS, Linux, and Windows paths, shells, and keybindings."""

from __future__ import annotations

from pathlib import Path

from augment.coach import build_coach_argv, build_notes_argv
from augment.db import AugmentDB
from augment.herdr import install_herdr_assets, platform_keybindings
from augment.paths import augment_home, herdr_app_home


def test_cross_platform_paths(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("AUGMENT_HOME", raising=False)
    monkeypatch.delenv("HERDR_APP_HOME", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))

    # Windows paths
    win_local = tmp_path / "Local"
    win_roaming = tmp_path / "Roaming"
    monkeypatch.setenv("LOCALAPPDATA", str(win_local))
    monkeypatch.setenv("APPDATA", str(win_roaming))
    assert augment_home(platform="win32") == (win_local / "augment").resolve()
    assert herdr_app_home(platform="win32") == (win_roaming / "herdr-app").resolve()

    # Linux XDG_DATA_HOME
    xdg_data = tmp_path / "xdg_data"
    monkeypatch.setenv("XDG_DATA_HOME", str(xdg_data))
    assert augment_home(platform="linux") == (xdg_data / "augment").resolve()

    # Explicit overrides win on all platforms
    custom = tmp_path / "custom"
    monkeypatch.setenv("AUGMENT_HOME", str(custom))
    assert augment_home(platform="win32") == custom.resolve()
    assert augment_home(platform="darwin") == custom.resolve()


def test_windows_and_unix_launch_argv(tmp_path: Path) -> None:
    with AugmentDB(home=tmp_path) as db:
        q = db.create_quest(
            title="It's a test",
            question="Why does Alice's model converge?",
        )

        # Windows PowerShell Coach command
        win_coach = build_coach_argv(db, q, agent="agy", platform="win32")
        assert win_coach[0] in {"pwsh", "powershell"}
        assert win_coach[1:3] == ["-NoExit", "-Command"]
        assert "& agy -i '" in win_coach[3]
        # Single quote in question is doubled for PowerShell safety
        assert "Alice''s" in win_coach[3]

        # Windows PowerShell Notes command
        win_notes = build_notes_argv(q, tmp_path, platform="win32")
        assert win_notes[0] in {"pwsh", "powershell"}
        assert "$env:EDITOR" in win_notes[3]
        assert "notes.md" in win_notes[3]

        # Linux POSIX Coach command
        linux_coach = build_coach_argv(db, q, agent="claude", platform="linux")
        assert linux_coach[1] == "-lc"
        assert "claude " in linux_coach[2]

        # Linux POSIX Notes command falls back across nvim/vim/nano/vi
        linux_notes = build_notes_argv(q, tmp_path, platform="linux")
        assert "nvim vim nano vi" in linux_notes[2]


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

    linux_keys = platform_keybindings(raw, platform="linux")
    assert linux_keys["global"]["ctrl-shift-r"] == "mod.open:augment-review"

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

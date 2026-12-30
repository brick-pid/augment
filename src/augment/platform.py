"""Centralized macOS & Windows platform differences for Augment."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any


def normalize_platform(platform: str | None = None) -> str:
    return (platform or sys.platform).lower()


def is_windows(platform: str | None = None) -> bool:
    return normalize_platform(platform).startswith("win")


def is_macos(platform: str | None = None) -> bool:
    return normalize_platform(platform) == "darwin"


def augment_home(*, platform: str | None = None) -> Path:
    """Return Augment runtime data directory for macOS and Windows."""
    env = os.environ.get("AUGMENT_HOME")
    if env:
        return Path(env).expanduser().resolve()
    if is_windows(platform):
        local_appdata = os.environ.get("LOCALAPPDATA")
        base = Path(local_appdata) if local_appdata else (Path.home() / "AppData" / "Local")
        return (base / "augment").resolve()
    return (Path.home() / ".local" / "share" / "augment").resolve()


def herdr_app_home(*, platform: str | None = None) -> Path:
    """Return Herdr desktop app configuration directory for macOS and Windows."""
    env = os.environ.get("HERDR_APP_HOME")
    if env:
        return Path(env).expanduser().resolve()
    if is_windows(platform):
        appdata = os.environ.get("APPDATA")
        roaming = (Path(appdata) if appdata else (Path.home() / "AppData" / "Roaming")) / "herdr-app"
        dot_config = Path.home() / ".config" / "herdr-app"
        if dot_config.exists() and not roaming.exists():
            return dot_config.resolve()
        return roaming.resolve()
    return (Path.home() / ".config" / "herdr-app").resolve()


def platform_keybindings(
    source_keys: dict[str, Any],
    *,
    platform: str | None = None,
) -> dict[str, Any]:
    """Adapt portable ctrl-shift-* bindings to macOS cmd-* conventions on darwin."""
    if not is_macos(platform):
        return source_keys
    mac_map = {
        "ctrl-shift-a": "cmd-shift-a",
        "ctrl-shift-r": "cmd-shift-r",
        "ctrl-shift-b": "cmd-b",
    }
    adapted: dict[str, Any] = {}
    for section, bindings in source_keys.items():
        if not isinstance(bindings, dict):
            adapted[section] = bindings
            continue
        adapted[section] = {mac_map.get(k, k): v for k, v in bindings.items()}
    return adapted


def agy_binary(*, platform: str | None = None) -> str:
    if not is_windows(platform):
        local_agy = Path.home() / ".local" / "bin" / "agy"
        if local_agy.exists():
            return str(local_agy)
    return shutil.which("agy") or "agy"


def emacsclient_binary() -> str:
    return shutil.which("emacsclient") or "emacsclient"


def posix_shell() -> str:
    user_shell = os.environ.get("SHELL", "")
    if user_shell and Path(user_shell).name in {"zsh", "bash"} and Path(user_shell).is_file():
        return user_shell
    for candidate in ("/bin/zsh", "/bin/bash", "/bin/sh"):
        if Path(candidate).is_file():
            return candidate
    return "sh"


def windows_shell() -> str:
    return "pwsh" if shutil.which("pwsh") else "powershell"


def launch_herdr_app(*, platform: str | None = None) -> None:
    """Launch the Herdr desktop application on macOS or Windows."""
    plat = normalize_platform(platform)
    herdr_bin = shutil.which("herdr-app")

    if plat == "darwin":
        for app_bundle in (Path.home() / "Applications" / "Herdr.app", Path("/Applications/Herdr.app")):
            if app_bundle.exists():
                subprocess.Popen(
                    ["open", "-a", str(app_bundle)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                return
        if herdr_bin:
            subprocess.Popen(
                [herdr_bin],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return
        raise RuntimeError("未找到 herdr-app 或 Herdr.app，请先从 https://herdr.dev 安装 Herdr 桌面版。")

    if plat.startswith("win"):
        exe = herdr_bin
        if not exe:
            local_appdata = os.environ.get("LOCALAPPDATA")
            if local_appdata:
                candidate = Path(local_appdata) / "Programs" / "herdr-app" / "herdr-app.exe"
                if candidate.exists():
                    exe = str(candidate)
        if not exe:
            raise RuntimeError("未找到 herdr-app，请先从 https://herdr.dev 安装 Herdr 桌面版。")
        creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(
            subprocess, "DETACHED_PROCESS", 0
        )
        subprocess.Popen(
            [exe],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creationflags,
        )
        return

    raise RuntimeError(f"当前平台 {plat} 不在支持列表中，Augment 目前仅支持 macOS 和 Windows。")

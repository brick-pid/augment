"""Global pytest isolation guard: every test uses a temp AUGMENT_HOME and never touches real data."""

from __future__ import annotations

import os
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _isolate_test_homes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Force every test to run against temporary AUGMENT_HOME and HERDR_APP_HOME directories."""
    aug_dir = tmp_path / "augment-home"
    herdr_dir = tmp_path / "herdr-home"
    monkeypatch.setenv("AUGMENT_HOME", str(aug_dir))
    monkeypatch.setenv("HERDR_APP_HOME", str(herdr_dir))
    monkeypatch.setenv("AUGMENT_AI_OFFLINE", "1")
    # Verify real user directory is never targeted.
    real_default = (Path.home() / ".local" / "share" / "augment").resolve()
    assert Path(os.environ["AUGMENT_HOME"]).resolve() != real_default

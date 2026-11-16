"""Shared fixtures of the test suites."""

import os
import shutil
import subprocess
import tempfile
import time
from collections.abc import Iterator
from datetime import UTC, datetime, tzinfo
from pathlib import Path

import pytest

from tests.helpers import FROZEN_NOW, TMUX_EXECUTABLE
from workgraph import graph, run, show


@pytest.fixture
def home(tmp_path: Path) -> Path:
    """Create a fake home dir."""
    home = tmp_path / "home"
    home.mkdir()
    return home


@pytest.fixture(autouse=True)
def fixed_environment(home: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Fix the color, terminal size, time zone, and home of every test."""
    for name in ("NO_COLOR", "FORCE_COLOR", "COLORTERM"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.setenv("COLUMNS", "80")
    monkeypatch.setenv("LINES", "24")
    monkeypatch.setenv("TZ", "TEST-2")
    monkeypatch.setenv("HOME", str(home))
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.fixture(autouse=True)
def private_tmux_server(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Point tmux at a private socket directory of the test, and end its server afterwards."""
    # A short path keeps the socket path under the 108-byte limit of a Unix socket path.
    tmux_directory = Path(tempfile.mkdtemp(prefix="wg-tmux-", dir="/tmp"))
    monkeypatch.setenv("TMUX_TMPDIR", str(tmux_directory))
    # The directory holds no tmux.conf, so no tmux server reads the configuration of the ambient environment.
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmux_directory / "config"))
    monkeypatch.delenv("TMUX", raising=False)
    yield
    if (tmux_directory / f"tmux-{os.getuid()}" / "default").exists():
        subprocess.run(
            [TMUX_EXECUTABLE, "kill-server"],
            check=False,
            capture_output=True,
            env={"TMUX_TMPDIR": str(tmux_directory)},
        )
    shutil.rmtree(tmux_directory)


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Create a project dir and make it the cwd."""
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    return project


class FrozenDatetime(datetime):
    """A datetime whose now() is FROZEN_NOW, so running durations do not drift with the clock."""

    @classmethod
    def now(cls, tz: tzinfo | None = None) -> "FrozenDatetime":
        return cls.fromtimestamp(FROZEN_NOW.timestamp(), tz=tz or UTC)


@pytest.fixture
def frozen_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """Freeze the wall clock of every module that reads it."""
    for module in (graph, run, show):
        monkeypatch.setattr(module, "datetime", FrozenDatetime)

"""Shared fixtures of the test suites."""

import os
import socket
import tempfile
import time
from collections.abc import Iterator
from datetime import UTC, datetime, tzinfo
from pathlib import Path

import pytest

from tests.helpers import FROZEN_NOW
from workgraph import run, run_records
from workgraph.view import graph, show


@pytest.fixture
def home(tmp_path: Path) -> Path:
    """Create a fake home dir."""
    home = tmp_path / "home"
    home.mkdir()
    return home


@pytest.fixture(autouse=True)
def fixed_environment(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[None]:
    """Fix the color, terminal size, time zone, home, and git ceiling directory of every test."""
    for name in ("NO_COLOR", "FORCE_COLOR", "COLORTERM"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.setenv("COLUMNS", "80")
    monkeypatch.setenv("LINES", "24")
    monkeypatch.setenv("TZ", "TEST-2")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", os.path.realpath(tmp_path.parent))
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Create a project dir and make it the cwd."""
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    return project


@pytest.fixture
def descriptor_listener() -> Iterator[socket.socket]:
    """Bind the Unix socket listener that receives the listeners of the network hook."""
    # The path of `tmp_path` can exceed the length limit of a Unix socket path.
    with tempfile.TemporaryDirectory() as hook_directory, socket.socket(socket.AF_UNIX) as listener:
        listener.bind(str(Path(hook_directory) / "listeners.sock"))
        listener.listen()
        yield listener


class FrozenDatetime(datetime):
    """A datetime whose now() is FROZEN_NOW, so running durations do not drift with the clock."""

    @classmethod
    def now(cls, tz: tzinfo | None = None) -> "FrozenDatetime":
        return cls.fromtimestamp(FROZEN_NOW.timestamp(), tz=tz or UTC)


@pytest.fixture
def frozen_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """Freeze the wall clock of every module that reads it."""
    for module in (graph, run, run_records, show):
        monkeypatch.setattr(module, "datetime", FrozenDatetime)

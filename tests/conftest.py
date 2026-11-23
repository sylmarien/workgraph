"""Shared fixtures of the test suites."""

import time
from collections.abc import Iterator
from datetime import UTC, datetime, tzinfo
from pathlib import Path

import pytest

from tests.helpers import FROZEN_NOW
from workgraph import run
from workgraph.view import graph, show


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


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Create a project dir and make it the cwd."""
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    return project


@pytest.fixture
def bundled_definitions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point the bundled definitions at a directory of the test."""
    monkeypatch.setattr("workgraph.workflow.__file__", str(tmp_path / "package" / "workflow.py"))
    return tmp_path / "package" / "definitions"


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

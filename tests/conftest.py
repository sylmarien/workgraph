"""Fixtures of both test suites: environment, projects, clock, run locks, queued actions, and podman."""

import contextlib
import fcntl
import os
import pwd
import socket
import tempfile
import time
from collections import deque
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, tzinfo
from pathlib import Path

import pytest

from tests.helpers import FROZEN_NOW, LOCK_FILE, RunLockHolder, write_workflow
from workgraph import run, run_records
from workgraph.view import graph, show

QueuedAction = Callable[[], None]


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
def podman_image_store(monkeypatch: pytest.MonkeyPatch) -> None:
    """Point rootless podman at the image store of the real user, which the fake HOME lacks."""
    real_home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    for variable_name, store_directory in (
        ("XDG_DATA_HOME", ".local/share"),
        ("XDG_CONFIG_HOME", ".config"),
    ):
        if variable_name not in os.environ:
            monkeypatch.setenv(variable_name, str(real_home / store_directory))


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


@pytest.fixture
def hold_run_lock() -> Iterator[RunLockHolder]:
    """Return a function that holds the run lock of a directory and returns its release."""
    with contextlib.ExitStack() as open_lock_files:

        def hold(directory: Path) -> Callable[[], None]:
            (directory / LOCK_FILE).parent.mkdir(exist_ok=True)
            lock_file = open_lock_files.enter_context((directory / LOCK_FILE).open("a"))
            fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return lock_file.close

        yield hold


@pytest.fixture
def queue_actions(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[..., None]]:
    """Return a function queuing the actions a thread runs, one per follower sleep.

    The patched sleep runs the next action on the thread and waits for it to end.
    A sleep past the last action fails the test instead of hanging.
    """
    actions: deque[QueuedAction] = deque()

    def poll(_seconds: float) -> None:
        if not actions:
            raise TimeoutError("the follow polled past the last action")
        writer_thread.submit(actions.popleft()).result()

    def queue(*new_actions: QueuedAction) -> None:
        actions.extend(new_actions)

    with ThreadPoolExecutor(max_workers=1) as writer_thread:
        monkeypatch.setattr(time, "sleep", poll)
        yield queue
    assert not actions, "the follow ended before the last action"


@pytest.fixture
def instant_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make a sleep return at once and advance the monotonic clock by its seconds."""
    slept_seconds = 0.0

    def sleep(seconds: float) -> None:
        nonlocal slept_seconds
        slept_seconds += seconds

    monkeypatch.setattr(time, "sleep", sleep)
    monkeypatch.setattr(time, "monotonic", lambda: slept_seconds)


@pytest.fixture
def dev_project(project: Path) -> Path:
    """Write the observed workflow, whose run record the observe commands read."""
    write_workflow(project, "observed")
    return project

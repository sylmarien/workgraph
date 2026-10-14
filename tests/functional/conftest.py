"""Fixtures of the functional suite: fake harnesses, run locks, and the observed project."""

import contextlib
import fcntl
import os
import time
from collections import deque
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from tests.helpers import FIXTURES_DIR, RunLockHolder, install_script, write_workflow
from workgraph.run import LOCK_FILE

QueuedAction = Callable[[], None]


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
def hold_run_lock() -> Iterator[RunLockHolder]:
    """Return a function that holds the run lock of a directory and returns its release."""
    with contextlib.ExitStack() as open_lock_files:

        def hold(directory: Path) -> Callable[[], None]:
            (directory / LOCK_FILE).parent.mkdir(exist_ok=True)
            lock_file = open_lock_files.enter_context((directory / LOCK_FILE).open("a"))
            fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return lock_file.close

        yield hold


def install_fake_harness(project: Path, monkeypatch: pytest.MonkeyPatch, harness_name: str) -> None:
    """Put a fake harness CLI on PATH that logs its argv and replays queued responses."""
    install_script(FIXTURES_DIR / "harness" / "fake_harness.sh", project / "bin" / harness_name)
    monkeypatch.setenv("PATH", f"{project / 'bin'}{os.pathsep}{os.environ['PATH']}")


@pytest.fixture
def fake_claude(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Put a fake claude on PATH."""
    install_fake_harness(project, monkeypatch, "claude")


@pytest.fixture
def fake_codex(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Put a fake codex on PATH."""
    install_fake_harness(project, monkeypatch, "codex")


@pytest.fixture
def dev_project(project: Path, utc_plus_2: None) -> Path:
    """Write the observed workflow, whose run record the observe commands read."""
    write_workflow(project, "observed")
    return project

"""Fixtures of the functional suite: fake executables, run locks, and the test projects."""

import contextlib
import fcntl
import os
import pwd
import time
from collections import deque
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from tests.helpers import (
    FIXTURES_DIR,
    GIT_PROJECT_GITIGNORE,
    RunLockHolder,
    commit_index,
    init_repository,
    install_script,
    stage_paths,
    write_workflow,
)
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


@pytest.fixture
def stdin_holding_a_line(tmp_path: Path) -> Iterator[None]:
    """Put a file holding one line on fd 0 of the test process and restore fd 0 at teardown.

    A child process that inherits fd 0 reads the line.
    """
    line_path = tmp_path / "stdin-line.txt"
    line_path.write_text("a line on stdin\n")
    original_stdin = os.dup(0)
    try:
        with line_path.open("rb") as line_file:
            os.dup2(line_file.fileno(), 0)
        yield
    finally:
        os.dup2(original_stdin, 0)
        os.close(original_stdin)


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


def install_fake_executable(
    project: Path, monkeypatch: pytest.MonkeyPatch, script_path: Path, executable_name: str
) -> None:
    """Put the script on PATH as the executable."""
    install_script(script_path, project / "bin" / executable_name)
    monkeypatch.setenv("PATH", f"{project / 'bin'}{os.pathsep}{os.environ['PATH']}")


@pytest.fixture
def fake_claude(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Put a fake claude on PATH that logs its argv and its stdin and replays queued responses."""
    install_fake_executable(
        project, monkeypatch, FIXTURES_DIR / "harness" / "fake_harness.sh", "claude"
    )


@pytest.fixture
def fake_codex(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Put a fake codex on PATH that logs its argv and its stdin and replays queued responses."""
    install_fake_executable(
        project, monkeypatch, FIXTURES_DIR / "harness" / "fake_harness.sh", "codex"
    )


@pytest.fixture
def fake_pi(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Put a fake pi on PATH that logs its argv and its stdin and replays queued responses."""
    install_fake_executable(
        project, monkeypatch, FIXTURES_DIR / "harness" / "fake_harness.sh", "pi"
    )


@pytest.fixture
def fake_copilot(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Put a fake copilot on PATH that logs its argv and its stdin and replays queued responses."""
    install_fake_executable(
        project, monkeypatch, FIXTURES_DIR / "harness" / "fake_harness.sh", "copilot"
    )


@pytest.fixture
def fake_amp(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Put a fake amp on PATH that logs its argv and its stdin and replays queued responses.

    The usage reads settle without waiting, so a test does not sleep.
    """
    monkeypatch.setattr("workgraph.harness.amp.USAGE_SETTLE_SECONDS", 0)
    install_fake_executable(
        project, monkeypatch, FIXTURES_DIR / "harness" / "fake_harness.sh", "amp"
    )


@pytest.fixture
def fake_uv(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Put a fake uv on PATH that exits with the queued exit codes."""
    install_fake_executable(project, monkeypatch, FIXTURES_DIR / "scripts" / "fake_uv.sh", "uv")


@pytest.fixture
def fake_gh(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Put a fake gh on PATH that answers `gh api <endpoint>` with the file gh-api/<endpoint>.json."""
    install_fake_executable(project, monkeypatch, FIXTURES_DIR / "scripts" / "fake_gh.sh", "gh")


@pytest.fixture
def report_delivery(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Put a report-delivery command on PATH that records what a command node run received."""
    install_fake_executable(
        project, monkeypatch, FIXTURES_DIR / "scripts" / "report_delivery.sh", "report-delivery"
    )


@pytest.fixture
def git_project(project: Path, fake_claude: None, fake_codex: None, fake_uv: None) -> Path:
    """Make the project a git repository, run by fake claude, codex, and uv.

    The one commit holds the `.gitignore` that keeps the fake executables and their records.
    """
    init_repository(project)
    (project / ".gitignore").write_text(GIT_PROJECT_GITIGNORE)
    stage_paths(project, ".gitignore")
    commit_index(project, "init")
    return project


@pytest.fixture
def dev_project(project: Path) -> Path:
    """Write the observed workflow, whose run record the observe commands read."""
    write_workflow(project, "observed")
    return project

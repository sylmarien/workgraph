"""Fixtures of both test suites.

They set the environment, the signal handlers, the projects, the clock, the run locks, the queued
actions, podman, stdin, the standard streams, the fake executables, git, and the process groups that
a teardown kills.
"""

import contextlib
import fcntl
import os
import pwd
import shutil
import signal
import socket
import subprocess
import tempfile
import time
from collections import deque
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, tzinfo
from pathlib import Path

import pytest

from tests.util.git_repositories import (
    GIT_PROJECT_GITIGNORE,
    commit_index,
    init_repository,
    stage_paths,
)
from tests.util.journal_events import FROZEN_NOW
from tests.util.paths import FIXTURES_DIR, LOCK_FILE
from tests.util.processes import install_script
from tests.util.run_records import RunLockHolder
from tests.util.terminal import PseudoTerminal
from tests.util.workflow_files import write_workflow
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


@pytest.fixture(autouse=True)
def default_sigint_handler() -> Iterator[None]:
    """Make a real SIGINT raise KeyboardInterrupt during the test.

    The teardown restores the handlers of SIGINT, SIGTERM, and SIGHUP.
    """
    previous_handlers = {
        signal_number: signal.getsignal(signal_number)
        for signal_number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
    }
    signal.signal(signal.SIGINT, signal.default_int_handler)
    yield
    for signal_number, previous_handler in previous_handlers.items():
        signal.signal(signal_number, previous_handler)


@pytest.fixture
def pid_files_to_kill() -> Iterator[list[Path]]:
    """Return a list of PID files; at teardown, kill the process group that each one names."""
    pid_files: list[Path] = []
    yield pid_files
    for pid_file in pid_files:
        if pid_file.exists():
            with contextlib.suppress(ProcessLookupError):
                os.killpg(int(pid_file.read_text()), signal.SIGKILL)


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
def remove_project_containers(project: Path, podman_image_store: None) -> Iterator[None]:
    """Remove the containers of the project and of its `-other` directory at teardown."""
    # A test may put a fake podman first on PATH, so the fixture keeps the real path.
    podman_path = shutil.which("podman")
    assert podman_path is not None
    yield
    for directory_label in (os.path.realpath(project), f"{os.path.realpath(project)}-other"):
        subprocess.run(
            [
                podman_path,
                "rm",
                "-f",
                "-t0",
                "--filter",
                f"label=workgraph.directory={directory_label}",
            ],
            check=True,
            capture_output=True,
        )


@pytest.fixture
def target_directory(project: Path) -> Path:
    """Create the directory target next to the project directory."""
    target = project.parent / "target"
    target.mkdir()
    return target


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
def standard_streams_on_pty() -> Iterator[Callable[[], PseudoTerminal]]:
    """Return a function that puts a pseudo-terminal on fd 0, 1, and 2 of the test process.

    A child process that reads the terminal to its end gets the end of the input. The teardown
    restores the standard streams.
    """
    pseudo_terminal = PseudoTerminal()
    original_streams: list[int] = []

    def put_standard_streams_on_pty() -> PseudoTerminal:
        original_streams.extend(os.dup(descriptor) for descriptor in (0, 1, 2))
        os.write(pseudo_terminal.parent_fd, b"\x04")
        for descriptor in (0, 1, 2):
            os.dup2(pseudo_terminal.child_fd, descriptor)
        return pseudo_terminal

    yield put_standard_streams_on_pty
    for descriptor, original_stream in enumerate(original_streams):
        os.dup2(original_stream, descriptor)
        os.close(original_stream)
    os.close(pseudo_terminal.child_fd)
    os.close(pseudo_terminal.parent_fd)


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
    monkeypatch.setattr("workgraph.harness.amp._USAGE_SETTLE_SECONDS", 0)
    install_fake_executable(
        project, monkeypatch, FIXTURES_DIR / "harness" / "fake_harness.sh", "amp"
    )


@pytest.fixture
def fake_agy(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Put a fake agy on PATH that logs its argv and its stdin and replays queued responses."""
    install_fake_executable(
        project, monkeypatch, FIXTURES_DIR / "harness" / "fake_harness.sh", "agy"
    )


@pytest.fixture
def report_delivery(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Put a report-delivery command on PATH that records what a command node run received."""
    install_fake_executable(
        project, monkeypatch, FIXTURES_DIR / "scripts" / "report_delivery.sh", "report-delivery"
    )


@pytest.fixture
def git_project(project: Path, fake_claude: None, fake_codex: None) -> Path:
    """Make the project a git repository, run by fake claude and codex.

    The one commit holds the `.gitignore` that keeps the fake executables and their records.
    """
    init_repository(project)
    (project / ".gitignore").write_text(GIT_PROJECT_GITIGNORE)
    stage_paths(project, ".gitignore")
    commit_index(project, "init")
    return project

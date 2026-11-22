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
    BUNDLED_PROJECT_GITIGNORE,
    FIXTURES_DIR,
    TMUX_EXECUTABLE,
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
def podman_image_store(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Point rootless podman at the image store and the configuration of the real user.

    The configuration directory links only the `containers` directory, so tmux finds no tmux.conf.
    """
    real_home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    if "XDG_DATA_HOME" not in os.environ:
        monkeypatch.setenv("XDG_DATA_HOME", str(real_home / ".local" / "share"))
    configuration_directory = tmp_path / "xdg-config"
    configuration_directory.mkdir()
    (configuration_directory / "containers").symlink_to(real_home / ".config" / "containers")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(configuration_directory))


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
def fake_uv(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Put a fake uv on PATH that exits with the queued exit codes."""
    install_fake_executable(project, monkeypatch, FIXTURES_DIR / "scripts" / "fake_uv.sh", "uv")


@pytest.fixture
def tmux_wrapper(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Put a tmux on PATH that records its calls in the project and answers queued calls itself."""
    monkeypatch.setenv("REAL_TMUX", TMUX_EXECUTABLE)
    monkeypatch.setenv("TMUX_WRAPPER_DIRECTORY", str(project))
    install_fake_executable(
        project, monkeypatch, FIXTURES_DIR / "scripts" / "tmux_wrapper.sh", "tmux"
    )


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
def bundled_project(project: Path, fake_claude: None, fake_codex: None, fake_uv: None) -> Path:
    """Make the project a git repository, run by fake claude, codex, and uv.

    The one commit holds the `.gitignore` that keeps the fake executables and their records.
    """
    init_repository(project)
    (project / ".gitignore").write_text(BUNDLED_PROJECT_GITIGNORE)
    stage_paths(project, ".gitignore")
    commit_index(project, "init")
    return project


@pytest.fixture
def dev_project(project: Path) -> Path:
    """Write the observed workflow, whose run record the observe commands read."""
    write_workflow(project, "observed")
    return project

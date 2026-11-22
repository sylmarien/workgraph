"""Tests for the tmux panes of the agent node spawns, called through `PaneWindows.open_pane` and `PaneProcess.wait`."""

import os
import subprocess
from pathlib import Path

import pytest

from tests.helpers import (
    FIXTURES_DIR,
    TMUX_EXECUTABLE,
    install_script,
    queue_tmux_answers,
    run_private_tmux,
    wait_until,
)
from workgraph.tmux import PaneProcess, PaneWindows, TmuxError


def open_review_pane(
    tmp_path: Path,
    command: list[str],
    launch_path: Path,
    pane_windows: PaneWindows | None = None,
) -> PaneProcess:
    """Open a pane in tmp_path that runs the command with an empty prompt on stdin.

    The pane joins the pane windows, or a new PaneWindows when none is given.
    """
    prompt_path = tmp_path / "review#1.prompt"
    prompt_path.write_text("")
    return (pane_windows or PaneWindows()).open_pane(
        tmp_path,
        "review#1",
        command,
        prompt_path,
        tmp_path / "review#1.stdout",
        tmp_path / "review#1.stderr",
        launch_path,
    )


def put_tmux_wrapper_on_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Put the fake tmux that runs the queued answers or the real tmux first on PATH and return its directory."""
    wrapper_directory = tmp_path / "tmux-wrapper"
    wrapper_directory.mkdir()
    install_script(FIXTURES_DIR / "scripts" / "tmux_wrapper.sh", wrapper_directory / "bin" / "tmux")
    monkeypatch.setenv("PATH", f"{wrapper_directory / 'bin'}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("REAL_TMUX", TMUX_EXECUTABLE)
    monkeypatch.setenv("TMUX_WRAPPER_DIRECTORY", str(wrapper_directory))
    return wrapper_directory


def test_wait_reads_the_exit_status_of_a_pane_process_that_tmux_already_reaped(
    tmp_path: Path,
) -> None:
    launch_path = tmp_path / "review#1.launch"
    pane_process = open_review_pane(tmp_path, ["sh", "-c", "exit 4"], launch_path)
    wait_until(
        lambda: (
            run_private_tmux(
                "display-message", "-p", "-t", pane_process.pane_id, "#{pane_dead}"
            ).stdout.strip()
            == "1"
        )
    )

    exit_code = pane_process.wait()

    assert exit_code == 4
    assert pane_process.returncode == 4
    assert not launch_path.exists()
    assert run_private_tmux("list-panes", "-a", check=False).stdout == ""


def test_wait_raises_timeout_expired_while_the_pane_process_runs(tmp_path: Path) -> None:
    launch_path = tmp_path / "review#1.launch"
    pane_process = open_review_pane(tmp_path, ["sleep", "10"], launch_path)

    with pytest.raises(subprocess.TimeoutExpired) as timeout_expired:
        pane_process.wait(timeout=0.1)

    assert timeout_expired.value.cmd == str(launch_path)
    assert timeout_expired.value.timeout == 0.1
    assert pane_process.returncode is None
    assert launch_path.exists()
    assert (
        run_private_tmux(
            "list-panes", "-t", pane_process.pane_id, "-F", "#{pane_id} #{pane_dead}"
        ).stdout
        == f"{pane_process.pane_id} 0\n"
    )


def test_open_pane_creates_a_window_when_the_window_of_the_split_closed(tmp_path: Path) -> None:
    run_private_tmux("new-session", "-d", "-s", "workgraph", "-n", "keep")
    window_name = f"{tmp_path.resolve().name}-{os.getpid()}"
    pane_windows = PaneWindows()
    closed_launch_path = tmp_path / "closed.launch"
    closed_pane = open_review_pane(tmp_path, ["sleep", "10"], closed_launch_path, pane_windows)
    run_private_tmux("kill-window", "-t", closed_pane.window_id)

    new_pane = open_review_pane(tmp_path, ["sleep", "10"], tmp_path / "new.launch", pane_windows)

    assert new_pane.window_id != closed_pane.window_id
    assert (
        run_private_tmux(
            "list-panes", "-t", new_pane.window_id, "-F", "#{pane_id} #{window_name}"
        ).stdout
        == f"{new_pane.pane_id} {window_name}\n"
    )
    assert run_private_tmux(
        "list-windows", "-t", "=workgraph", "-F", "#{window_name}"
    ).stdout.splitlines() == ["keep", window_name]
    with pytest.raises(TmuxError) as closed_pane_error:
        closed_pane.wait()
    assert str(closed_pane_error.value) == "tmux pane closed"
    assert closed_pane.returncode is None
    assert not closed_launch_path.exists()
    run_private_tmux("kill-pane", "-t", new_pane.pane_id)


def test_open_pane_creates_a_new_window_when_the_window_of_the_split_closed_while_an_older_window_is_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_private_tmux("new-session", "-d", "-s", "workgraph", "-n", "keep")
    window_name = f"{tmp_path.resolve().name}-{os.getpid()}"
    pane_windows = PaneWindows()
    first_pane = open_review_pane(
        tmp_path, ["sleep", "10"], tmp_path / "first.launch", pane_windows
    )
    wrapper_directory = put_tmux_wrapper_on_path(tmp_path, monkeypatch)
    queue_tmux_answers(
        wrapper_directory, "split-window", "echo 'no space for new pane' >&2; exit 1"
    )
    overflow_pane = open_review_pane(
        tmp_path, ["sleep", "10"], tmp_path / "overflow.launch", pane_windows
    )
    assert (
        run_private_tmux(
            "list-panes", "-t", overflow_pane.window_id, "-F", "#{pane_id} #{window_name}"
        ).stdout
        == f"{overflow_pane.pane_id} {window_name}-2\n"
    )
    run_private_tmux("kill-window", "-t", overflow_pane.window_id)

    new_pane = open_review_pane(tmp_path, ["sleep", "10"], tmp_path / "new.launch", pane_windows)

    assert new_pane.window_id not in {first_pane.window_id, overflow_pane.window_id}
    assert (
        run_private_tmux(
            "list-panes", "-t", new_pane.window_id, "-F", "#{pane_id} #{window_name}"
        ).stdout
        == f"{new_pane.pane_id} {window_name}\n"
    )
    assert (
        run_private_tmux(
            "list-panes", "-t", first_pane.window_id, "-F", "#{pane_id} #{window_name}"
        ).stdout
        == f"{first_pane.pane_id} {window_name}\n"
    )
    run_private_tmux("kill-pane", "-t", first_pane.pane_id)
    run_private_tmux("kill-pane", "-t", new_pane.pane_id)


def test_open_pane_raises_the_error_of_a_failed_split(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pane_windows = PaneWindows()
    first_pane = open_review_pane(
        tmp_path, ["sleep", "10"], tmp_path / "first.launch", pane_windows
    )
    wrapper_directory = put_tmux_wrapper_on_path(tmp_path, monkeypatch)
    queue_tmux_answers(wrapper_directory, "split-window", "echo boom >&2; exit 1")
    second_launch_path = tmp_path / "second.launch"

    with pytest.raises(TmuxError) as split_error:
        open_review_pane(tmp_path, ["sleep", "10"], second_launch_path, pane_windows)

    assert str(split_error.value) == "boom"
    assert not second_launch_path.exists()
    assert (
        run_private_tmux(
            "list-panes", "-s", "-t", "=workgraph", "-F", "#{pane_id} #{pane_dead}"
        ).stdout
        == f"{first_pane.pane_id} 0\n"
    )
    run_private_tmux("kill-pane", "-t", first_pane.pane_id)

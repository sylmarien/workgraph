"""Tests for the tmux panes that `PaneWindows.open_pane` opens and `PaneProcess.wait` ends."""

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
from workgraph.tmux import PaneWindows, TmuxError


def test_wait_reads_the_exit_status_of_a_pane_process_that_tmux_already_reaped(
    tmp_path: Path,
) -> None:
    stdin_path = tmp_path / "input.txt"
    stdin_path.write_text("")
    launch_path = tmp_path / "pane.launch"

    process = PaneWindows().open_pane(
        tmp_path,
        "pane title",
        ["sh", "-c", "exit 4"],
        stdin_path,
        tmp_path / "output.txt",
        tmp_path / "errors.txt",
        launch_path,
    )
    wait_until(
        lambda: (
            run_private_tmux(
                "display-message", "-p", "-t", process.pane_id, "#{pane_dead}", check=False
            ).stdout.strip()
            == "1"
        )
    )

    with pytest.raises(ProcessLookupError):
        os.pidfd_open(process.pid)
    assert launch_path.exists()
    assert process.wait() == 4
    assert process.returncode == 4
    assert not launch_path.exists()
    assert run_private_tmux("has-session", "-t", "=workgraph", check=False).returncode == 1


def test_wait_raises_timeout_expired_while_the_pane_process_runs(tmp_path: Path) -> None:
    stdin_path = tmp_path / "input.txt"
    stdin_path.write_text("")
    launch_path = tmp_path / "pane.launch"

    process = PaneWindows().open_pane(
        tmp_path,
        "pane title",
        ["sleep", "10"],
        stdin_path,
        tmp_path / "output.txt",
        tmp_path / "errors.txt",
        launch_path,
    )

    with pytest.raises(subprocess.TimeoutExpired) as timeout_expired:
        process.wait(timeout=0.1)

    assert timeout_expired.value.cmd == str(launch_path)
    assert timeout_expired.value.timeout == 0.1
    assert process.returncode is None
    assert run_private_tmux(
        "display-message", "-p", "-t", process.pane_id, "#{pane_dead}", check=False
    ).stdout.splitlines() == ["0"]
    assert run_private_tmux(
        "list-panes", "-a", "-F", "#{pane_id}", check=False
    ).stdout.splitlines() == [process.pane_id]
    assert launch_path.exists()


def test_open_pane_creates_a_window_when_the_window_of_the_split_closed(tmp_path: Path) -> None:
    stdin_path = tmp_path / "input.txt"
    stdin_path.write_text("")
    run_private_tmux("new-session", "-d", "-s", "workgraph", "-n", "keep")
    pane_windows = PaneWindows()
    first_pane = pane_windows.open_pane(
        tmp_path,
        "first pane",
        ["sleep", "10"],
        stdin_path,
        tmp_path / "first-output.txt",
        tmp_path / "first-errors.txt",
        tmp_path / "first.launch",
    )
    run_private_tmux("kill-window", "-t", first_pane.window_id)

    second_pane = pane_windows.open_pane(
        tmp_path,
        "second pane",
        ["sleep", "10"],
        stdin_path,
        tmp_path / "second-output.txt",
        tmp_path / "second-errors.txt",
        tmp_path / "second.launch",
    )

    assert second_pane.window_id != first_pane.window_id
    assert run_private_tmux(
        "list-panes", "-t", second_pane.window_id, "-F", "#{pane_id}"
    ).stdout.splitlines() == [second_pane.pane_id]
    assert (
        run_private_tmux(
            "display-message", "-p", "-t", second_pane.window_id, "#{window_name}"
        ).stdout.strip()
        == f"{Path(os.path.realpath(tmp_path)).name}-{os.getpid()}"
    )
    with pytest.raises(TmuxError, match="^tmux pane closed$"):
        first_pane.wait()


def test_open_pane_raises_the_error_of_a_failed_split(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stdin_path = tmp_path / "input.txt"
    stdin_path.write_text("")
    pane_windows = PaneWindows()
    pane_windows.open_pane(
        tmp_path,
        "first pane",
        ["sleep", "10"],
        stdin_path,
        tmp_path / "first-output.txt",
        tmp_path / "first-errors.txt",
        tmp_path / "first.launch",
    )
    install_script(FIXTURES_DIR / "scripts" / "tmux_wrapper.sh", tmp_path / "bin" / "tmux")
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("REAL_TMUX", TMUX_EXECUTABLE)
    monkeypatch.setenv("TMUX_WRAPPER_DIRECTORY", str(tmp_path))
    queue_tmux_answers(tmp_path, "split-window", "echo boom >&2; exit 1")
    second_launch_path = tmp_path / "second.launch"

    with pytest.raises(TmuxError, match="^boom$"):
        pane_windows.open_pane(
            tmp_path,
            "second pane",
            ["sleep", "10"],
            stdin_path,
            tmp_path / "second-output.txt",
            tmp_path / "second-errors.txt",
            second_launch_path,
        )

    assert not second_launch_path.exists()


def test_open_pane_numbers_each_overflow_window_in_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stdin_path = tmp_path / "input.txt"
    stdin_path.write_text("")
    install_script(FIXTURES_DIR / "scripts" / "tmux_wrapper.sh", tmp_path / "bin" / "tmux")
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("REAL_TMUX", TMUX_EXECUTABLE)
    monkeypatch.setenv("TMUX_WRAPPER_DIRECTORY", str(tmp_path))
    pane_windows = PaneWindows()
    first_pane = pane_windows.open_pane(
        tmp_path,
        "first pane",
        ["sleep", "10"],
        stdin_path,
        tmp_path / "first-output.txt",
        tmp_path / "first-errors.txt",
        tmp_path / "first.launch",
    )
    full_window_answer = "echo 'no space for new pane' >&2; exit 1"
    queue_tmux_answers(tmp_path, "split-window", full_window_answer, full_window_answer)

    second_pane = pane_windows.open_pane(
        tmp_path,
        "second pane",
        ["sleep", "10"],
        stdin_path,
        tmp_path / "second-output.txt",
        tmp_path / "second-errors.txt",
        tmp_path / "second.launch",
    )
    third_pane = pane_windows.open_pane(
        tmp_path,
        "third pane",
        ["sleep", "10"],
        stdin_path,
        tmp_path / "third-output.txt",
        tmp_path / "third-errors.txt",
        tmp_path / "third.launch",
    )

    window_name = f"{Path(os.path.realpath(tmp_path)).name}-{os.getpid()}"
    assert [
        run_private_tmux(
            "display-message", "-p", "-t", pane.window_id, "#{window_name}"
        ).stdout.strip()
        for pane in (first_pane, second_pane, third_pane)
    ] == [window_name, f"{window_name}-2", f"{window_name}-3"]

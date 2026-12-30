"""Helpers that run workgraph, mask its output, wait for processes, and log the calls of an executable."""

import itertools
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

import pytest

# A measured duration is a whole number; a number with a point, such as a declared limit, stays.
DURATION_PATTERN = re.compile(r"(?<![\w.])\d+( ?s)\b")


def mask_durations(output: str) -> str:
    """Replace the count of every duration with N, since a real run takes a variable time."""
    return DURATION_PATTERN.sub(r"N\1", output)


def list_progress_lines(output: str) -> list[str]:
    """Return the lines of the masked output with each group of fanned-out progress lines sorted."""
    return [
        line
        for is_fanned_out, lines in itertools.groupby(
            mask_durations(output).splitlines(), key=lambda line: "/" in line.partition(":")[0]
        )
        for line in (sorted(lines) if is_fanned_out else lines)
    ]


def build_journal_wait(pattern: str) -> str:
    """Return the shell script that waits for a journal line that matches the grep pattern."""
    return (
        f"until grep -qs {shlex.quote(pattern)}"
        ' "$HOME"/.workgraph/run-records/*/*/journal.jsonl; do sleep 0.01; done'
    )


def build_interrupt_once_command(*node_run_names: str) -> str:
    """Return the command that waits for the end of the node runs, then sends one SIGINT."""
    waits = "".join(
        build_journal_wait(f'"end".*"{node_run_name}"') + "; " for node_run_name in node_run_names
    )
    script = f"test -f interrupted || {{ {waits}touch interrupted; kill -INT $PPID; sleep 10; }}"
    return shlex.join(["sh", "-c", script])


def write_executable(path: Path, text: str) -> None:
    """Write the text to the path as an executable file."""
    path.write_text(text)
    path.chmod(0o755)


def write_logging_wrapper(directory: Path, executable_name: str, log_file: Path) -> None:
    """Write a wrapper of the executable in the directory that logs its arguments, then runs it."""
    executable_path = shutil.which(executable_name)
    assert executable_path is not None
    directory.mkdir()
    write_executable(
        directory / executable_name,
        f"#!/bin/sh\nprintf '%s\\n' \"$*\" >> {shlex.quote(str(log_file))}\n"
        f'exec {shlex.quote(executable_path)} "$@"\n',
    )


def install_logging_wrapper(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, executable_name: str
) -> Path:
    """Put a logging wrapper of the executable first on PATH and return the log file of its calls.

    The directory of the wrapper is `tmp_path / "<executable_name>-wrapper"`.
    """
    log_file = tmp_path / f"{executable_name}.log"
    wrapper_directory = tmp_path / f"{executable_name}-wrapper"
    write_logging_wrapper(wrapper_directory, executable_name, log_file)
    monkeypatch.setenv("PATH", f"{wrapper_directory}{os.pathsep}{os.environ['PATH']}")
    return log_file


def sort_fan_out_lines(output: str, first: int, end: int) -> list[str]:
    """Return the masked lines of the output, with the lines of one fan-out sorted."""
    lines = mask_durations(output).splitlines()
    return lines[:first] + sorted(lines[first:end]) + lines[end:]


def read_masked_output(capture: pytest.CaptureFixture[str]) -> tuple[str, str]:
    """Read the captured stdout with its durations masked, and the captured stderr."""
    captured = capture.readouterr()
    return mask_durations(captured.out), captured.err


def run_workgraph(directory: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    """Run the `workgraph` executable of the project environment in the directory."""
    return subprocess.run(
        [Path(sys.executable).with_name("workgraph"), *arguments],
        cwd=directory,
        capture_output=True,
        text=True,
        check=False,
    )


def start_workgraph(
    directory: Path, *arguments: str, start_new_session: bool = False
) -> subprocess.Popen[str]:
    """Start the `workgraph` executable of the project environment in the directory, in the background.

    With start_new_session, workgraph leads its own session and process group.
    """
    return subprocess.Popen(
        [Path(sys.executable).with_name("workgraph"), *arguments],
        cwd=directory,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=start_new_session,
    )


def install_script(script_path: Path, target_path: Path) -> None:
    """Copy the script to the target path as an executable."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    target_path.write_text(script_path.read_text())
    target_path.chmod(0o755)


def poll_until(condition: Callable[[], bool]) -> None:
    """Call the condition every 0.01 s until it returns `True`; `pytest-timeout` ends a stuck poll."""
    while not condition():
        time.sleep(0.01)


def wait_until_process_group_ends(group_id: int) -> None:
    """Poll until no process is left in the group."""

    def is_process_group_gone() -> bool:
        try:
            os.killpg(group_id, 0)
        except ProcessLookupError:
            return True
        return False

    poll_until(is_process_group_gone)


def send_signal_when_every_file_exists(ready_files: list[Path], signal_number: int) -> None:
    """Start a thread that sends the signal to this process once every file exists."""

    def send_signal() -> None:
        poll_until(lambda: all(ready_file.exists() for ready_file in ready_files))
        os.kill(os.getpid(), signal_number)

    threading.Thread(target=send_signal, daemon=True).start()

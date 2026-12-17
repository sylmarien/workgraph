"""Helpers that inspect tmux and install a logging tmux wrapper for tests."""

import os
import shlex
import subprocess
from pathlib import Path

import pytest

from tests.util.processes import write_executable


def run_tmux(*arguments: str) -> subprocess.CompletedProcess[str]:
    """Run tmux with the arguments and return the completed process."""
    return subprocess.run(["tmux", *arguments], capture_output=True, text=True, check=False)


def list_tmux_sessions() -> list[str]:
    """Return the names of the sessions of the tmux server, or none when no server runs."""
    completed_process = run_tmux("list-sessions", "-F", "#{session_name}")
    if completed_process.returncode != 0:
        return []
    return completed_process.stdout.splitlines()


def _list_tmux_records(field_names: tuple[str, ...], *arguments: str) -> list[dict[str, str]]:
    """Return one dict of the fields per tmux list line, or none when the target is missing."""
    format_text = "\t".join(f"#{{{field_name}}}" for field_name in field_names)
    completed_process = run_tmux(*arguments, "-F", format_text)
    if completed_process.returncode != 0:
        return []
    return [
        dict(zip(field_names, line.split("\t"), strict=True))
        for line in completed_process.stdout.splitlines()
    ]


def list_tmux_windows(session_name: str) -> list[dict[str, str]]:
    """Return the window id, name, and layout of each window of the session."""
    return _list_tmux_records(
        ("window_id", "window_name", "window_layout"),
        "list-windows",
        "-t",
        f"={session_name}",
    )


def list_tmux_panes(session_name: str) -> list[dict[str, str]]:
    """Return the pane id, window, title, pid, dead state, and path of each pane of the session."""
    return _list_tmux_records(
        (
            "pane_id",
            "window_id",
            "window_name",
            "pane_title",
            "pane_pid",
            "pane_dead",
            "pane_current_path",
        ),
        "list-panes",
        "-s",
        "-t",
        f"={session_name}:",
    )


def read_logged_tmux_calls(log_path: Path) -> list[list[str]]:
    """Return the arguments of each tmux call that the logging wrapper recorded."""
    if not log_path.exists():
        return []
    calls: list[list[str]] = []
    for line in log_path.read_bytes().splitlines():
        arguments = [argument.decode() for argument in line.split(b"\0")]
        if arguments and arguments[-1] == "":
            arguments.pop()
        calls.append(arguments)
    return calls


def install_logging_tmux_wrapper(bin_directory: Path, log_path: Path, real_tmux_path: str) -> Path:
    """Put a tmux wrapper in the directory that logs each call's arguments, then runs real tmux."""
    bin_directory.mkdir(parents=True, exist_ok=True)
    wrapper_path = bin_directory / "tmux"
    wrapper_path.write_text(
        "#!/bin/sh\n"
        f'for argument in "$@"; do printf \'%s\\0\' "$argument"; done >> {shlex.quote(str(log_path))}\n'
        f"printf '\\n' >> {shlex.quote(str(log_path))}\n"
        f'exec {shlex.quote(real_tmux_path)} "$@"\n'
    )
    wrapper_path.chmod(0o755)
    return wrapper_path


def install_tmux_script(
    monkeypatch: pytest.MonkeyPatch, bin_directory: Path, script_text: str
) -> None:
    """Install a tmux script first on PATH."""
    bin_directory.mkdir(parents=True, exist_ok=True)
    write_executable(bin_directory / "tmux", script_text)
    monkeypatch.setenv("PATH", f"{bin_directory}{os.pathsep}{os.environ['PATH']}")

"""The tmux spawn holder that runs agent node spawns in tmux panes."""

import fcntl
import os
import re
import signal
import subprocess
import tempfile
import threading
import time
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import IO, NamedTuple, cast

from workgraph.process_tree import collect_descendant_pidfds, kill_descendant_pidfds

_WINDOW_CREATION_ATTEMPTS = 5
_WINDOW_CREATION_RETRY_DELAY_SECONDS = 0.05
_SESSION_NAME = "workgraph"
_TMUX_SESSION_TARGET = f"={_SESSION_NAME}:"
_REQUIRED_TMUX_VERSION = (3, 3)
_PANE_POLL_INTERVAL_SECONDS = 0.01
_HARD_LIMIT_SIGINT_WAIT_SECONDS: float = 5.0
_CREATION_LOCK = threading.Lock()
_CREATION_LOCK_PATH = Path(tempfile.gettempdir()) / f"workgraph-tmux-{os.getuid()}.lock"


class TmuxError(Exception):
    """A tmux command failed or tmux is not usable."""


class TmuxPaneClosedError(Exception):
    """The pane closed before workgraph read its status."""


class TmuxPane:
    """A pane of the tmux session and its process return code."""

    def __init__(self, pane_id: str, tty_fd: int, pane_pid: int) -> None:
        self._pane_id = pane_id
        self._tty_fd = tty_fd
        self._pane_pid = pane_pid
        self.returncode: int | None = None

    def wait(self, timeout: float | None = None) -> int:
        """Wait for the pane process to exit, close the pane, and return its exit code."""
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            completed_process = _run_tmux_command(
                "display-message",
                "-p",
                "-t",
                self._pane_id,
                "#{pane_dead}:#{pane_dead_status}:#{pane_dead_signal}",
                check=False,
            )
            if completed_process.returncode != 0:
                reason = _read_failure_reason(completed_process)
                if _is_closed_pane_reason(reason):
                    self._release_tty()
                    raise TmuxPaneClosedError("tmux pane closed") from None
                self._close()
                raise TmuxError(reason)
            pane_state = completed_process.stdout.strip() or "::"
            pane_dead, pane_dead_status, pane_dead_signal = pane_state.split(":")
            if not pane_dead:
                self._release_tty()
                raise TmuxPaneClosedError("tmux pane closed")
            if pane_dead == "1":
                break
            if deadline is not None and time.monotonic() >= deadline:
                raise subprocess.TimeoutExpired("tmux", cast(float, timeout))
            time.sleep(_PANE_POLL_INTERVAL_SECONDS)
        returncode = int(pane_dead_status) if pane_dead_status else -int(pane_dead_signal)
        self._close()
        self.returncode = returncode
        return returncode

    def cancel(self) -> None:
        """Kill the process group and every descendant of the pane process and close the pane."""
        with suppress(ProcessLookupError):
            os.killpg(self._pane_pid, signal.SIGSTOP)
        descendant_pidfds: list[int] = []
        try:
            collect_descendant_pidfds(self._pane_pid, descendant_pidfds)
        finally:
            with suppress(ProcessLookupError):
                os.killpg(self._pane_pid, signal.SIGKILL)
            kill_descendant_pidfds(descendant_pidfds)
        with suppress(TmuxPaneClosedError):
            self.wait()

    def cancel_at_hard_limit(self) -> None:
        """Send SIGINT, wait, then kill the process group and every descendant and close the pane."""
        descendant_pidfds: list[int] = []
        try:
            collect_descendant_pidfds(self._pane_pid, descendant_pidfds)
            with suppress(ProcessLookupError):
                os.killpg(self._pane_pid, signal.SIGINT)
            with suppress(subprocess.TimeoutExpired, TmuxPaneClosedError):
                self.wait(timeout=_HARD_LIMIT_SIGINT_WAIT_SECONDS)
        finally:
            with suppress(ProcessLookupError):
                os.killpg(self._pane_pid, signal.SIGKILL)
            kill_descendant_pidfds(descendant_pidfds)
        if self.returncode is None:
            with suppress(TmuxPaneClosedError):
                self.wait()

    def _close(self) -> None:
        """Close the pane and release its tty descriptor."""
        _kill_pane(self._pane_id)
        self._release_tty()

    def _release_tty(self) -> None:
        """Close the held tty descriptor."""
        with suppress(OSError):
            os.close(self._tty_fd)
        self._tty_fd = -1


def _read_failure_reason(completed_process: subprocess.CompletedProcess[str]) -> str:
    """Return the tmux error reason of a failed command."""
    return (
        completed_process.stderr.strip()
        or completed_process.stdout.strip()
        or f"tmux exited with code {completed_process.returncode}"
    )


def _run_tmux_command(*arguments: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    """Run tmux with the arguments and return the completed process."""
    try:
        completed_process = subprocess.run(
            ["tmux", *arguments], capture_output=True, text=True, check=False
        )
    except OSError as error:
        raise TmuxError(str(error)) from error
    if check and completed_process.returncode != 0:
        raise TmuxError(_read_failure_reason(completed_process))
    return completed_process


def _check_tmux_version() -> None:
    """Raise TmuxError unless tmux is at least version 3.3."""
    completed_process = _run_tmux_command("-V")
    version_match = re.search(r"tmux (\d+)\.(\d+)", completed_process.stdout)
    if (
        version_match is None
        or (
            int(version_match[1]),
            int(version_match[2]),
        )
        < _REQUIRED_TMUX_VERSION
    ):
        raise TmuxError("tmux 3.3 or newer is required")


class _CreatedPane(NamedTuple):
    """The window id, pane id, held tty descriptor, and process pid of a new pane."""

    window_id: str
    pane_id: str
    tty_fd: int
    pane_pid: int


def _open_creation_tty(line: str) -> int:
    """Return a descriptor that holds the pane tty open, or -1 before a pane exists."""
    fields = line.split()
    if len(fields) != 4:
        return -1
    return os.open(fields[2], os.O_RDWR | os.O_NOCTTY)


def _parse_creation_ids(output: str, tty_fd: int) -> _CreatedPane:
    """Return the window id, pane id, held tty descriptor, and process pid that tmux reported."""
    window_id, pane_id, _tty_path, pane_pid_text = output.splitlines()[0].split()
    return _CreatedPane(window_id, pane_id, tty_fd, int(pane_pid_text))


@contextmanager
def _hold_creation_lock() -> Iterator[None]:
    """Serialize tmux pane creation across the threads and processes of the user."""
    with _CREATION_LOCK, _CREATION_LOCK_PATH.open("a") as lock_file:
        fcntl.flock(lock_file, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock_file, fcntl.LOCK_UN)


def _run_tmux_creation_command(
    *arguments: str,
) -> tuple[subprocess.CompletedProcess[str], int]:
    """Run a tmux command that creates a pane and hold its tty open as soon as tmux reports it."""
    with _hold_creation_lock():
        process = subprocess.Popen(
            ["tmux", *arguments],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        first_line = cast(IO[str], process.stdout).readline()
        open_error: OSError | None = None
        try:
            tty_fd = _open_creation_tty(first_line)
        except OSError as error:
            tty_fd = -1
            open_error = error
        remaining_stdout, stderr = process.communicate()
    completed_process = subprocess.CompletedProcess(
        process.args, process.returncode, first_line + remaining_stdout, stderr
    )
    if open_error is not None:
        _close_pane_from_output(completed_process.stdout)
        raise TmuxError(str(open_error)) from open_error
    return completed_process, tty_fd


def _close_tty_fd(tty_fd: int) -> None:
    """Close a held tty descriptor, ignoring a descriptor that is not open."""
    with suppress(OSError):
        os.close(tty_fd)


def _is_closed_pane_reason(reason: str) -> bool:
    """Return whether the tmux error reason means that the pane is gone."""
    return "no server running" in reason or "can't find pane" in reason or "no such pane" in reason


def _kill_pane(pane_id: str) -> None:
    """Close the pane, ignoring a pane or server that is already gone."""
    _run_tmux_command("kill-pane", "-t", pane_id, check=False)


def _close_pane_from_output(output: str) -> None:
    """Close the pane that the creation command reported, when it reported one."""
    lines = output.splitlines()
    if lines:
        parts = lines[0].split()
        if len(parts) == 4:
            _kill_pane(parts[1])


class TmuxSpawnHolder:
    """The tmux session, window, and overflow state of one workgraph process."""

    def __init__(self, directory: Path, process_id: int) -> None:
        self._target_directory = os.path.realpath(directory)
        self._window_name = f"{os.path.basename(self._target_directory)}-{process_id}"
        self._lock = threading.Lock()
        self._version_checked = False
        self._current_window_id: str | None = None
        self._overflow_window_count = 0

    def start(
        self,
        node_run_name: str,
        pane_title: str,
        argv: Sequence[str],
        spawn_variables: Mapping[str, str],
        stdin_path: Path | None,
        stdout_path: Path,
        stderr_path: Path,
    ) -> TmuxPane:
        """Start the argv in a new pane of the tmux session and return the pane."""
        del node_run_name
        with self._lock:
            if not self._version_checked:
                _check_tmux_version()
                self._version_checked = True
            pane_command = self._build_pane_command(argv, stdin_path, stdout_path, stderr_path)
            created = self._create_pane(pane_title, spawn_variables, pane_command)
            return TmuxPane(created.pane_id, created.tty_fd, created.pane_pid)

    def _build_pane_command(
        self,
        argv: Sequence[str],
        stdin_path: Path | None,
        stdout_path: Path,
        stderr_path: Path,
    ) -> list[str]:
        """Return the shell command that redirects the streams and replaces itself with the argv."""
        stdin_text = "/dev/null" if stdin_path is None else str(stdin_path)
        shell_command = f'exec "$@" < {stdin_text} > {stdout_path} 2> {stderr_path}'
        return ["sh", "-c", shell_command, "sh", *argv]

    def _build_pane_options(
        self,
        spawn_variables: Mapping[str, str],
        pane_command: Sequence[str],
    ) -> list[str]:
        """Return the tmux options and pane command that create the pane."""
        environment_options = [
            item
            for variable_name, value in spawn_variables.items()
            for item in ("-e", f"{variable_name}={value}")
        ]
        return [
            "-c",
            self._target_directory,
            *environment_options,
            "-P",
            "-F",
            "#{window_id} #{pane_id} #{pane_tty} #{pane_pid}",
            *pane_command,
        ]

    def _build_pane_option_commands(self, target: str, pane_title: str) -> list[str]:
        """Return the tmux command list suffix that sets remain-on-exit and the pane title."""
        return [
            ";",
            "set-option",
            "-p",
            "-t",
            target,
            "remain-on-exit",
            "on",
            ";",
            "select-pane",
            "-t",
            target,
            "-T",
            pane_title,
        ]

    def _create_pane(
        self,
        pane_title: str,
        spawn_variables: Mapping[str, str],
        pane_command: Sequence[str],
    ) -> _CreatedPane:
        """Create a pane in the current window or in a new window, and return its ids."""
        if self._current_window_id is not None:
            window_id = self._current_window_id
            completed_process, tty_fd = _run_tmux_creation_command(
                "split-window",
                "-t",
                window_id,
                *self._build_pane_options(spawn_variables, pane_command),
                *self._build_pane_option_commands(window_id, pane_title),
                ";",
                "select-layout",
                "-t",
                window_id,
                "tiled",
            )
            if completed_process.returncode == 0:
                return _parse_creation_ids(completed_process.stdout, tty_fd)
            reason = _read_failure_reason(completed_process)
            _close_pane_from_output(completed_process.stdout)
            _close_tty_fd(tty_fd)
            if "no space for new pane" in reason:
                return self._create_overflow_window(pane_title, spawn_variables, pane_command)
            if "can't find window" in reason or "no server running" in reason:
                self._current_window_id = None
                return self._create_base_window(pane_title, spawn_variables, pane_command)
            raise TmuxError(reason)
        return self._create_base_window(pane_title, spawn_variables, pane_command)

    def _create_base_window(
        self,
        pane_title: str,
        spawn_variables: Mapping[str, str],
        pane_command: Sequence[str],
    ) -> _CreatedPane:
        """Create the base window of the process and make it the current window."""
        created = self._create_window(self._window_name, pane_title, spawn_variables, pane_command)
        self._current_window_id = created.window_id
        return created

    def _create_overflow_window(
        self,
        pane_title: str,
        spawn_variables: Mapping[str, str],
        pane_command: Sequence[str],
    ) -> _CreatedPane:
        """Create the next overflow window of the process for a pane that did not fit."""
        self._overflow_window_count += 1
        return self._create_window(
            f"{self._window_name}-{self._overflow_window_count}",
            pane_title,
            spawn_variables,
            pane_command,
        )

    def _create_window(
        self,
        window_name: str,
        pane_title: str,
        spawn_variables: Mapping[str, str],
        pane_command: Sequence[str],
    ) -> _CreatedPane:
        """Create the window in the session, retrying when the session changes."""
        last_reason = ""
        for attempt_index in range(_WINDOW_CREATION_ATTEMPTS):
            if attempt_index:
                time.sleep(_WINDOW_CREATION_RETRY_DELAY_SECONDS)
            created = self._try_create_window(
                window_name, pane_title, spawn_variables, pane_command
            )
            if isinstance(created, _CreatedPane):
                return created
            last_reason = created
        raise TmuxError(last_reason)

    def _try_create_window(
        self,
        window_name: str,
        pane_title: str,
        spawn_variables: Mapping[str, str],
        pane_command: Sequence[str],
    ) -> _CreatedPane | str:
        """Create the window or return the tmux error reason of the attempt."""
        if self._session_exists():
            return self._create_window_in_session(
                window_name, pane_title, spawn_variables, pane_command
            )
        completed_process, tty_fd = _run_tmux_creation_command(
            "new-session",
            "-d",
            "-s",
            _SESSION_NAME,
            "-n",
            window_name,
            *self._build_pane_options(spawn_variables, pane_command),
            *self._build_pane_option_commands(_TMUX_SESSION_TARGET, pane_title),
        )
        if completed_process.returncode == 0:
            created = _parse_creation_ids(completed_process.stdout, tty_fd)
            if spawn_variables:
                for variable_name in spawn_variables:
                    _run_tmux_command(
                        "set-environment",
                        "-t",
                        _TMUX_SESSION_TARGET,
                        "-u",
                        variable_name,
                        check=False,
                    )
            return created
        reason = _read_failure_reason(completed_process)
        if "duplicate session" in reason:
            return self._create_window_in_session(
                window_name, pane_title, spawn_variables, pane_command
            )
        _close_pane_from_output(completed_process.stdout)
        _close_tty_fd(tty_fd)
        return reason

    def _create_window_in_session(
        self,
        window_name: str,
        pane_title: str,
        spawn_variables: Mapping[str, str],
        pane_command: Sequence[str],
    ) -> _CreatedPane | str:
        """Create a window in the existing session or return the tmux error reason."""
        completed_process, tty_fd = _run_tmux_creation_command(
            "new-window",
            "-t",
            _TMUX_SESSION_TARGET,
            "-n",
            window_name,
            *self._build_pane_options(spawn_variables, pane_command),
            *self._build_pane_option_commands(_TMUX_SESSION_TARGET, pane_title),
        )
        if completed_process.returncode == 0:
            return _parse_creation_ids(completed_process.stdout, tty_fd)
        _close_pane_from_output(completed_process.stdout)
        _close_tty_fd(tty_fd)
        return _read_failure_reason(completed_process)

    def _session_exists(self) -> bool:
        """Return whether the workgraph tmux session exists."""
        completed_process = _run_tmux_command("has-session", "-t", f"={_SESSION_NAME}", check=False)
        return completed_process.returncode == 0

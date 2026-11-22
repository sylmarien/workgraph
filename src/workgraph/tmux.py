"""The tmux windows and panes that hold the agent node spawns of a run."""

import errno
import os
import select
import shlex
import shutil
import signal
import subprocess
import threading
import time
from contextlib import ExitStack, suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple

TMUX_SESSION_NAME = "workgraph"
SESSION_ATTEMPTS: int = 5
SESSION_ATTEMPT_INTERVAL_SECONDS: float = 0.1


class TmuxError(Exception):
    """A tmux command failed, or the pane closed before workgraph read the exit status."""


class CreatedPane(NamedTuple):
    """The window ID, pane ID, and pid that tmux prints when it creates a pane."""

    window_id: str
    pane_id: str
    pid: int


def _run_tmux(tmux_path: str, *tmux_arguments: str) -> str:
    """Run a tmux command without TMUX set and return its stdout, or raise TmuxError with the last line of stderr."""
    environment = {name: value for name, value in os.environ.items() if name != "TMUX"}
    completed = subprocess.run(
        [tmux_path, *tmux_arguments], capture_output=True, text=True, env=environment
    )
    if completed.returncode != 0:
        raise TmuxError(completed.stderr.rstrip().rpartition("\n")[2])
    return completed.stdout.removesuffix("\n")


class PaneRequest(NamedTuple):
    """The tmux executable, the starting directory, and the launch file of a pane to create."""

    tmux_path: str
    real_directory: str
    launch_path: Path


def _run_pane_creation_command(
    pane_request: PaneRequest, creation_command: tuple[str, ...]
) -> CreatedPane:
    """Run a tmux command that creates a pane running the launch file and return the new pane."""
    window_id, pane_id, pane_pid = _run_tmux(
        pane_request.tmux_path,
        *creation_command,
        "-c",
        pane_request.real_directory,
        "-P",
        "-F",
        "#{window_id} #{pane_id} #{pane_pid}",
        "/bin/sh",
        str(pane_request.launch_path),
    ).split()
    return CreatedPane(window_id, pane_id, int(pane_pid))


def _attempt_window_creation(pane_request: PaneRequest, window_name: str) -> CreatedPane:
    """Create the window in the tmux session, or the tmux session with the window, and return its pane."""
    try:
        _run_tmux(pane_request.tmux_path, "has-session", "-t", f"={TMUX_SESSION_NAME}")
    except TmuxError:
        new_session_command = ("new-session", "-d", "-s", TMUX_SESSION_NAME, "-n", window_name)
        try:
            return _run_pane_creation_command(pane_request, new_session_command)
        except TmuxError as error:
            if str(error) != f"duplicate session: {TMUX_SESSION_NAME}":
                raise
    new_window_command = ("new-window", "-d", "-t", f"={TMUX_SESSION_NAME}:", "-n", window_name)
    return _run_pane_creation_command(pane_request, new_window_command)


def _create_window_with_pane(pane_request: PaneRequest, window_name: str) -> CreatedPane:
    """Create a window with a pane, repeating the attempt up to SESSION_ATTEMPTS times while the tmux session closes."""
    attempts_left = SESSION_ATTEMPTS
    while True:
        attempts_left -= 1
        try:
            return _attempt_window_creation(pane_request, window_name)
        except TmuxError as error:
            session_closed = str(error) == f"can't find session: {TMUX_SESSION_NAME}"
            if not session_closed or attempts_left == 0:
                raise
        time.sleep(SESSION_ATTEMPT_INTERVAL_SECONDS)


def _split_window(pane_request: PaneRequest, window_id: str) -> CreatedPane | None:
    """Split the window and return the new pane, or None when tmux has no space for it."""
    try:
        pane = _run_pane_creation_command(pane_request, ("split-window", "-d", "-t", window_id))
    except TmuxError as error:
        if str(error) == "no space for new pane":
            return None
        raise
    _run_tmux(pane_request.tmux_path, "select-layout", "-t", window_id, "tiled")
    return pane


def _write_launch_file(
    launch_path: Path,
    tmux_path: str,
    argv: list[str],
    stdin_path: Path,
    stdout_path: Path,
    stderr_path: Path,
) -> None:
    """Write the launch file that sets remain-on-exit on its pane and execs the argv on the prompt and output files."""
    quoted_stdin_path, quoted_stdout_path, quoted_stderr_path = (
        shlex.quote(str(path.absolute())) for path in (stdin_path, stdout_path, stderr_path)
    )
    launch_path.write_text(
        f'{shlex.quote(tmux_path)} set-option -p -t "$TMUX_PANE" remain-on-exit on\n'
        f"exec {shlex.join(argv)} 9>&1 < {quoted_stdin_path} > {quoted_stdout_path} "
        f"2> {quoted_stderr_path}\n",
        encoding="utf-8",
    )


@dataclass(eq=False)
class PaneProcess:
    """The process of a tmux pane, with the pid, returncode, and wait of subprocess.Popen."""

    tmux_path: str
    window_id: str
    pane_id: str
    pid: int
    launch_path: Path
    pane_windows: "PaneWindows"
    returncode: int | None = None
    _wait_lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    def _read_pane_state(self) -> list[str]:
        """Return the dead flag, exit status, and exit signal of the pane, with an empty dead flag for a closed pane."""
        try:
            return _run_tmux(
                self.tmux_path,
                "display-message",
                "-p",
                "-t",
                self.pane_id,
                "#{pane_dead}:#{pane_dead_status}:#{pane_dead_signal}",
            ).split(":")
        except TmuxError:
            return ["", "", ""]

    def _wait_until_pane_dead(self, timeout: float | None) -> list[str]:
        """Return the pane state once the pane's process exited, or raise TimeoutExpired after the timeout."""
        start_time = time.monotonic()
        exit_poller = select.poll()
        with ExitStack() as pidfd_stack:
            try:
                pidfd = os.pidfd_open(self.pid)
            except ProcessLookupError:
                pass
            else:
                pidfd_stack.callback(os.close, pidfd)
                exit_poller.register(pidfd, select.POLLIN)
            while True:
                pane_state = self._read_pane_state()
                if pane_state[0] != "0":
                    return pane_state
                if timeout is None:
                    exit_poller.poll()
                else:
                    time_left = start_time + timeout - time.monotonic()
                    if time_left <= 0:
                        raise subprocess.TimeoutExpired(str(self.launch_path), timeout)
                    exit_poller.poll(time_left * 1000)

    def wait(self, timeout: float | None = None) -> int:
        """Wait for the pane's process to exit, close the pane, and return the exit code.

        A lock serializes concurrent calls, and a call after the exit returns the stored exit code.
        """
        with self._wait_lock:
            if self.returncode is not None:
                return self.returncode
            pane_dead, pane_dead_status, pane_dead_signal = self._wait_until_pane_dead(timeout)
            self.pane_windows.close_pane(self.tmux_path, self.window_id, self.pane_id)
            self.launch_path.unlink(missing_ok=True)
            if not pane_dead:
                raise TmuxError("tmux pane closed")
            self.returncode = int(pane_dead_status) if pane_dead_status else -int(pane_dead_signal)
            return self.returncode


class PaneWindows:
    """The tmux windows of one run or resume process, with the pane count of each open window."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pane_count_by_window_id: dict[str, int] = {}
        self._overflow_window_count = 0

    def count_closed_pane(self, window_id: str) -> None:
        """Count a closed pane of the window, and forget the window when it has no pane left."""
        with self._lock:
            if window_id in self._pane_count_by_window_id:
                self._pane_count_by_window_id[window_id] -= 1
                if self._pane_count_by_window_id[window_id] == 0:
                    del self._pane_count_by_window_id[window_id]

    def close_pane(self, tmux_path: str, window_id: str, pane_id: str) -> None:
        """Close the pane, ignoring a pane that is already closed, and count it in its window."""
        with suppress(TmuxError):
            _run_tmux(tmux_path, "kill-pane", "-t", pane_id)
        self.count_closed_pane(window_id)

    def _create_pane_in_open_window(
        self, pane_request: PaneRequest, window_name: str
    ) -> CreatedPane | None:
        """Put the pane in the latest open window or an overflow window, or return None when no open window takes it."""
        if not self._pane_count_by_window_id:
            return None
        window_id = next(reversed(self._pane_count_by_window_id))
        try:
            pane = _split_window(pane_request, window_id)
        except TmuxError as error:
            if not str(error).startswith("can't find window"):
                raise
            del self._pane_count_by_window_id[window_id]
            return None
        if pane is None:
            overflow_window_name = f"{window_name}-{2 + self._overflow_window_count}"
            pane = _create_window_with_pane(pane_request, overflow_window_name)
            self._overflow_window_count += 1
        return pane

    def _create_pane(self, pane_request: PaneRequest, window_name: str) -> CreatedPane:
        """Create the pane in an open window or in a new window, and count it in its window."""
        with self._lock:
            pane = self._create_pane_in_open_window(pane_request, window_name)
            if pane is None:
                pane = _create_window_with_pane(pane_request, window_name)
            pane_count = self._pane_count_by_window_id.get(pane.window_id, 0)
            self._pane_count_by_window_id[pane.window_id] = pane_count + 1
        return pane

    def open_pane(
        self,
        directory: Path,
        pane_title: str,
        argv: list[str],
        stdin_path: Path,
        stdout_path: Path,
        stderr_path: Path,
        launch_path: Path,
    ) -> PaneProcess:
        """Run the argv in a new tmux pane that starts in the directory.

        A failure after the pane exists kills the process group of the pane's process and closes the pane.
        """
        tmux_path = shutil.which("tmux")
        if tmux_path is None:
            raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), "tmux")
        launch_path = launch_path.absolute()
        pane_request = PaneRequest(tmux_path, os.path.realpath(directory), launch_path)
        window_name = f"{Path(pane_request.real_directory).name}-{os.getpid()}"
        pane: CreatedPane | None = None
        try:
            _write_launch_file(launch_path, tmux_path, argv, stdin_path, stdout_path, stderr_path)
            pane = self._create_pane(pane_request, window_name)
            _run_tmux(tmux_path, "select-pane", "-t", pane.pane_id, "-T", pane_title)
            return PaneProcess(tmux_path, pane.window_id, pane.pane_id, pane.pid, launch_path, self)
        except BaseException:
            if pane is not None:
                with suppress(ProcessLookupError):
                    os.killpg(pane.pid, signal.SIGKILL)
                self.close_pane(tmux_path, pane.window_id, pane.pane_id)
            launch_path.unlink(missing_ok=True)
            raise

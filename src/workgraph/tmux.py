"""Run the spawn of an agent node in a pane of a tmux session."""

import errno
import os
import select
import shlex
import shutil
import subprocess
import threading
import time
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path

TMUX_SESSION_NAME = "workgraph"
SESSION_ATTEMPTS: int = 5
SESSION_ATTEMPT_INTERVAL_SECONDS: float = 0.1


class TmuxError(Exception):
    """A tmux command failed."""


def _run_tmux(tmux_path: str, *tmux_arguments: str) -> str:
    """Run a tmux command on the default server and return its stdout without the trailing newline.

    The command runs without TMUX in its environment. A non-zero exit raises TmuxError with the
    last line of stderr.
    """
    environment = {name: value for name, value in os.environ.items() if name != "TMUX"}
    completed_process = subprocess.run(
        [tmux_path, *tmux_arguments],
        capture_output=True,
        text=True,
        check=False,
        env=environment,
    )
    if completed_process.returncode != 0:
        raise TmuxError(completed_process.stderr.strip().rsplit("\n", 1)[-1])
    return completed_process.stdout.removesuffix("\n")


@dataclass(eq=False)
class PaneProcess:
    """The process of a spawn that runs in a tmux pane."""

    tmux_path: str
    window_id: str
    pane_id: str
    pid: int
    launch_path: Path
    pane_windows: "PaneWindows"
    returncode: int | None = None
    _wait_lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    def _read_pane_state(self) -> tuple[str, str, str]:
        """Return the pane_dead, pane_dead_status, and pane_dead_signal fields, or empty fields for a closed pane."""
        try:
            pane_dead, pane_dead_status, pane_dead_signal = _run_tmux(
                self.tmux_path,
                "display-message",
                "-p",
                "-t",
                self.pane_id,
                "#{pane_dead}:#{pane_dead_status}:#{pane_dead_signal}",
            ).split(":")
        except TmuxError:
            return "", "", ""
        return pane_dead, pane_dead_status, pane_dead_signal

    def wait(self, timeout: float | None = None) -> int:
        """Wait for the exit of the pane's process, close the pane, and return the exit code.

        Concurrent and later calls return the exit code that the first completed call read.
        Raise TmuxError when the pane closes before tmux reports the exit status.
        """
        with self._wait_lock:
            if self.returncode is None:
                self.returncode = self._wait_and_close_pane(timeout)
            return self.returncode

    def _wait_and_close_pane(self, timeout: float | None) -> int:
        """Wait for the exit of the pane's process, close the pane, and return the exit code."""
        start_time = time.monotonic()
        try:
            pidfd = os.pidfd_open(self.pid)
        except ProcessLookupError:
            pane_dead, pane_dead_status, pane_dead_signal = self._read_pane_state()
        else:
            try:
                poller = select.poll()
                poller.register(pidfd, select.POLLIN)
                pane_dead, pane_dead_status, pane_dead_signal = self._read_pane_state()
                while pane_dead == "0":
                    poll_milliseconds = None
                    if timeout is not None:
                        seconds_left = start_time + timeout - time.monotonic()
                        if seconds_left <= 0:
                            raise subprocess.TimeoutExpired(str(self.launch_path), timeout)
                        poll_milliseconds = seconds_left * 1000
                    poller.poll(poll_milliseconds)
                    pane_dead, pane_dead_status, pane_dead_signal = self._read_pane_state()
            finally:
                os.close(pidfd)
        with suppress(TmuxError):
            _run_tmux(self.tmux_path, "kill-pane", "-t", self.pane_id)
        self.pane_windows.count_closed_pane(self.window_id)
        self.launch_path.unlink(missing_ok=True)
        if not pane_dead:
            raise TmuxError("tmux pane closed")
        return int(pane_dead_status) if pane_dead_status else -int(pane_dead_signal)


def _build_launch_text(
    tmux_path: str, argv: list[str], stdin_path: Path, stdout_path: Path, stderr_path: Path
) -> str:
    """Return the shell commands of a pane that run the argv with its input and output files."""
    # Descriptor 9 holds the terminal of the pane open for the process.
    return (
        f'{shlex.quote(tmux_path)} set-option -p -t "$TMUX_PANE" remain-on-exit on\n'
        f"exec {shlex.join(argv)} 9>&1"
        f" < {shlex.quote(str(stdin_path.absolute()))}"
        f" > {shlex.quote(str(stdout_path.absolute()))}"
        f" 2> {shlex.quote(str(stderr_path.absolute()))}\n"
    )


class PaneWindows:
    """The tmux windows of one run or resume process."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pane_counts: dict[str, int] = {}
        self._overflow_window_count = 0

    def count_closed_pane(self, window_id: str) -> None:
        """Count a closed pane of the window, and forget the window when it holds no pane."""
        with self._lock:
            if window_id in self._pane_counts:
                self._pane_counts[window_id] -= 1
                if self._pane_counts[window_id] == 0:
                    del self._pane_counts[window_id]

    def _attempt_window_creation(
        self, tmux_path: str, window_name: str, pane_arguments: list[str]
    ) -> list[str]:
        """Create a window, and the session when it does not exist, and return its window ID, pane ID, and pane PID."""
        window_arguments = ["-d", "-n", window_name, *pane_arguments]
        new_window_arguments = ["new-window", "-t", f"={TMUX_SESSION_NAME}:", *window_arguments]
        try:
            _run_tmux(tmux_path, "has-session", "-t", f"={TMUX_SESSION_NAME}")
        except TmuxError:
            try:
                pane_output = _run_tmux(
                    tmux_path, "new-session", "-s", TMUX_SESSION_NAME, *window_arguments
                )
            except TmuxError as error:
                if str(error) != f"duplicate session: {TMUX_SESSION_NAME}":
                    raise
                pane_output = _run_tmux(tmux_path, *new_window_arguments)
        else:
            pane_output = _run_tmux(tmux_path, *new_window_arguments)
        pane_fields = pane_output.split()
        self._pane_counts[pane_fields[0]] = 1
        return pane_fields

    def _create_window(
        self, tmux_path: str, window_name: str, pane_arguments: list[str]
    ) -> list[str]:
        """Create a window, and make at most SESSION_ATTEMPTS attempts while the session closes before the creation."""
        for _ in range(SESSION_ATTEMPTS - 1):
            try:
                return self._attempt_window_creation(tmux_path, window_name, pane_arguments)
            except TmuxError as error:
                if str(error) != f"can't find session: {TMUX_SESSION_NAME}":
                    raise
            time.sleep(SESSION_ATTEMPT_INTERVAL_SECONDS)
        return self._attempt_window_creation(tmux_path, window_name, pane_arguments)

    def _split_newest_window(self, tmux_path: str, pane_arguments: list[str]) -> list[str]:
        """Split the most recently created window, tile it, and return the window ID, pane ID, and pane PID."""
        window_id = next(reversed(self._pane_counts))
        pane_fields = _run_tmux(tmux_path, "split-window", "-d", "-t", window_id, *pane_arguments)
        self._pane_counts[window_id] += 1
        _run_tmux(tmux_path, "select-layout", "-t", window_id, "tiled")
        return pane_fields.split()

    def _place_pane(self, tmux_path: str, window_name: str, pane_arguments: list[str]) -> list[str]:
        """Return the window ID, pane ID, and pane PID of a pane in the newest open window or in a new window."""
        while self._pane_counts:
            try:
                return self._split_newest_window(tmux_path, pane_arguments)
            except TmuxError as error:
                if str(error) == "no space for new pane":
                    pane_fields = self._create_window(
                        tmux_path,
                        f"{window_name}-{self._overflow_window_count + 2}",
                        pane_arguments,
                    )
                    self._overflow_window_count += 1
                    return pane_fields
                if not str(error).startswith("can't find window"):
                    raise
                self._pane_counts.popitem()
        return self._create_window(tmux_path, window_name, pane_arguments)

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
        """Run the argv in a pane of the window of the process, or in a new window, and return the pane's process."""
        tmux_path = shutil.which("tmux")
        if tmux_path is None:
            raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), "tmux")
        real_directory = os.path.realpath(directory)
        window_name = f"{Path(real_directory).name}-{os.getpid()}"
        launch_path.write_text(
            _build_launch_text(tmux_path, argv, stdin_path, stdout_path, stderr_path),
            encoding="utf-8",
        )
        pane_arguments = [
            "-c",
            real_directory,
            "-P",
            "-F",
            "#{window_id} #{pane_id} #{pane_pid}",
            "/bin/sh",
            str(launch_path.absolute()),
        ]
        try:
            with self._lock:
                window_id, pane_id, pane_pid = self._place_pane(
                    tmux_path, window_name, pane_arguments
                )
            _run_tmux(tmux_path, "select-pane", "-t", pane_id, "-T", pane_title)
        except Exception:
            launch_path.unlink()
            raise
        return PaneProcess(tmux_path, window_id, pane_id, int(pane_pid), launch_path, self)

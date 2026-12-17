"""The process-tree helpers that find and kill every descendant of a spawn."""

import os
import signal
from contextlib import suppress
from pathlib import Path


def collect_descendant_pidfds(spawn_pid: int, descendant_pidfds: list[int]) -> None:
    """Append a pidfd for each descendant of the spawn, found through the parent links in /proc."""
    child_pids_by_parent_pid: dict[int, list[int]] = {}
    for entry in os.listdir("/proc"):
        if entry.isdigit():
            with suppress(FileNotFoundError, ProcessLookupError):
                stat_after_name = Path(f"/proc/{entry}/stat").read_bytes().rpartition(b")")[2]
                parent_pid = int(stat_after_name.split()[1])
                child_pids_by_parent_pid.setdefault(parent_pid, []).append(int(entry))
    parent_pids_to_follow = [spawn_pid]
    while parent_pids_to_follow:
        for child_pid in child_pids_by_parent_pid.get(parent_pids_to_follow.pop(), []):
            with suppress(ProcessLookupError):
                descendant_pidfds.append(os.pidfd_open(child_pid))
            parent_pids_to_follow.append(child_pid)


def kill_descendant_pidfds(descendant_pidfds: list[int]) -> None:
    """Send SIGKILL through each pidfd, then close it."""
    for descendant_pidfd in descendant_pidfds:
        with suppress(ProcessLookupError):
            signal.pidfd_send_signal(descendant_pidfd, signal.SIGKILL)
        os.close(descendant_pidfd)

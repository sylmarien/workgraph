"""Unit tests of the descendant pidfd helpers."""

import contextlib
import os
import shlex
import signal
import subprocess
from pathlib import Path

import pytest

from tests.util.processes import poll_until
from workgraph.process_tree import collect_descendant_pidfds, kill_descendant_pidfds


def start_parent_with_child(
    tmp_path: Path, child_pids_to_kill: list[int]
) -> tuple[subprocess.Popen[bytes], Path]:
    """Start a shell with one sleep child and return the shell and the child's pid file."""
    child_pid_path = tmp_path / "child.pid"
    script = f"sleep 60 & echo $! > {shlex.quote(str(child_pid_path))}; wait"
    parent_process = subprocess.Popen(["sh", "-c", script], start_new_session=True)
    child_pids_to_kill.append(parent_process.pid)
    poll_until(child_pid_path.exists)
    return parent_process, child_pid_path


def read_pidfd_pid(pidfd: int) -> int:
    """Return the process ID that the pidfd refers to from its fdinfo file."""
    for line in Path(f"/proc/self/fdinfo/{pidfd}").read_text().splitlines():
        if line.startswith("Pid:"):
            return int(line.split()[1])
    raise AssertionError("the pidfd fdinfo holds no Pid line")


def test_collect_descendant_pidfds_collects_a_pidfd_for_each_descendant_of_the_spawn(
    tmp_path: Path, child_pids_to_kill: list[int]
) -> None:
    child_pid_path = tmp_path / "child.pid"
    grandchild_pid_path = tmp_path / "grandchild.pid"
    script = (
        "sh -c 'sleep 60 & echo $! > "
        f"{shlex.quote(str(grandchild_pid_path))}; wait' & echo $! > "
        f"{shlex.quote(str(child_pid_path))}; wait"
    )
    parent_process = subprocess.Popen(["sh", "-c", script], start_new_session=True)
    child_pids_to_kill.append(parent_process.pid)
    try:
        poll_until(lambda: child_pid_path.exists() and grandchild_pid_path.exists())
        child_pid = int(child_pid_path.read_text().strip())
        grandchild_pid = int(grandchild_pid_path.read_text().strip())
        descendant_pidfds: list[int] = []

        collect_descendant_pidfds(parent_process.pid, descendant_pidfds)

        try:
            assert {read_pidfd_pid(pidfd) for pidfd in descendant_pidfds} == {
                child_pid,
                grandchild_pid,
            }
        finally:
            for pidfd in descendant_pidfds:
                os.close(pidfd)
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(parent_process.pid, signal.SIGKILL)
        parent_process.wait()


def test_collect_descendant_pidfds_leaves_the_list_unchanged_without_descendants(
    child_pids_to_kill: list[int],
) -> None:
    parent_process = subprocess.Popen(["sleep", "60"], start_new_session=True)
    child_pids_to_kill.append(parent_process.pid)
    try:
        descendant_pidfds: list[int] = []

        collect_descendant_pidfds(parent_process.pid, descendant_pidfds)

        assert descendant_pidfds == []
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(parent_process.pid, signal.SIGKILL)
        parent_process.wait()


def test_kill_descendant_pidfds_sends_sigkill_to_the_descendant_and_closes_its_pidfd(
    tmp_path: Path, child_pids_to_kill: list[int]
) -> None:
    parent_process, child_pid_path = start_parent_with_child(tmp_path, child_pids_to_kill)
    try:
        child_pid = int(child_pid_path.read_text().strip())
        descendant_pidfds: list[int] = []
        collect_descendant_pidfds(parent_process.pid, descendant_pidfds)
        assert len(descendant_pidfds) == 1
        pidfd = descendant_pidfds[0]

        kill_descendant_pidfds(descendant_pidfds)

        poll_until(lambda: not Path(f"/proc/{child_pid}").exists())
        with pytest.raises(OSError):
            os.fstat(pidfd)
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(parent_process.pid, signal.SIGKILL)
        parent_process.wait()


def test_kill_descendant_pidfds_ignores_a_pidfd_whose_descendant_has_exited(
    tmp_path: Path, child_pids_to_kill: list[int]
) -> None:
    parent_process, child_pid_path = start_parent_with_child(tmp_path, child_pids_to_kill)
    try:
        child_pid = int(child_pid_path.read_text().strip())
        descendant_pidfds: list[int] = []
        collect_descendant_pidfds(parent_process.pid, descendant_pidfds)
        pidfd = descendant_pidfds[0]
        os.kill(child_pid, signal.SIGKILL)
        poll_until(lambda: not Path(f"/proc/{child_pid}").exists())

        kill_descendant_pidfds(descendant_pidfds)

        with pytest.raises(OSError):
            os.fstat(pidfd)
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(parent_process.pid, signal.SIGKILL)
        parent_process.wait()

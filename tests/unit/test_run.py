"""Tests for the limit computations of a run and its run state."""

import errno
import json
import os
import select
import signal
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any

import pytest

from tests.helpers import RUN_STATE_DIR, STATE_FILE, find_run_record, write_workflow
from workgraph.harness.harness import iter_jsonl_events
from workgraph.run import (
    RecordError,
    _cancel_spawn,
    _cancel_spawns_in_progress,
    _read_stdout_lines,
    _save_state,
    compute_cost_limit,
    compute_time_limits,
    read_journal,
    read_state,
    run_workflow,
)
from workgraph.workflow import WorkflowDefinition, _Budget, load_workflow


def build_budgeted_workflow(budget: _Budget) -> WorkflowDefinition:
    """Build a workflow that holds a start node name, no nodes, and the budget."""
    return {"start": "check", "defaults": {}, "nodes": {}, "budget": budget, "path": "/check.toml"}


@pytest.mark.parametrize(
    ("workflow", "state", "time_limits"),
    [
        (build_budgeted_workflow({}), {}, {}),
        (
            build_budgeted_workflow({"time_soft": 10, "time_hard": 60}),
            {},
            {"soft": 10, "hard": 60},
        ),
        (
            build_budgeted_workflow({"time_soft": 10, "time_hard": 60}),
            {"added_time": 5},
            {"soft": 15, "hard": 65},
        ),
    ],
    ids=["undeclared", "declared", "granted"],
)
def test_time_limits_add_the_granted_time_to_each_declared_limit(
    workflow: WorkflowDefinition, state: dict[str, Any], time_limits: dict[str, float]
) -> None:
    assert compute_time_limits(workflow, state) == time_limits


@pytest.mark.parametrize(
    ("workflow", "state", "cost_limit"),
    [
        (build_budgeted_workflow({}), {}, None),
        (build_budgeted_workflow({"cost": 2}), {}, 2),
        (build_budgeted_workflow({"cost": 2}), {"added_cost": 0.5}, 2.5),
    ],
    ids=["undeclared", "declared", "granted"],
)
def test_the_cost_limit_adds_the_granted_cost_to_the_declared_limit(
    workflow: WorkflowDefinition, state: dict[str, Any], cost_limit: float | None
) -> None:
    assert compute_cost_limit(workflow, state) == cost_limit


FIRST_STATE = {"workflow": "loop", "node": "check", "run_record": "/records/default/first"}
SECOND_STATE = {"workflow": "loop", "node": "fix", "run_record": "/records/default/first"}


def save_first_state(directory: Path) -> None:
    (directory / RUN_STATE_DIR).mkdir(parents=True)
    _save_state(FIRST_STATE, directory)


def list_run_directory(directory: Path) -> list[str]:
    return sorted(path.name for path in (directory / RUN_STATE_DIR).iterdir())


def test_save_state_shows_a_reader_the_previous_state_until_it_replaces_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    save_first_state(tmp_path)
    original_replace = os.replace
    states_read_during_replace = []

    def read_then_replace(source: str, destination: Path) -> None:
        states_read_during_replace.append(read_state(tmp_path))
        original_replace(source, destination)

    monkeypatch.setattr(os, "replace", read_then_replace)

    _save_state(SECOND_STATE, tmp_path)

    assert states_read_during_replace == [FIRST_STATE]
    assert read_state(tmp_path) == SECOND_STATE


def test_save_state_keeps_the_previous_state_and_leaves_no_temporary_file_when_the_replace_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    save_first_state(tmp_path)

    def fail_to_replace(source: str, destination: Path) -> None:
        raise OSError("disk failure")

    monkeypatch.setattr(os, "replace", fail_to_replace)

    with pytest.raises(OSError, match="disk failure"):
        _save_state(SECOND_STATE, tmp_path)

    assert read_state(tmp_path) == FIRST_STATE
    assert list_run_directory(tmp_path) == ["state.json"]


def test_nested_saves_keep_the_outer_state_and_leave_no_temporary_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    save_first_state(tmp_path)
    original_replace = os.replace
    third_state = {"workflow": "loop", "node": "done", "run_record": "/records/default/first"}
    replaced_sources = []

    def save_then_replace(source: str, destination: Path) -> None:
        replaced_sources.append(source)
        if len(replaced_sources) == 1:
            _save_state(third_state, tmp_path)
        original_replace(source, destination)

    monkeypatch.setattr(os, "replace", save_then_replace)

    _save_state(SECOND_STATE, tmp_path)

    assert read_state(tmp_path) == SECOND_STATE
    assert list_run_directory(tmp_path) == ["state.json"]


SHAPE_REASON = 'expected a JSON object with string "workflow", "node", and "run_record"'


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        (b"", "Expecting value: line 1 column 1 (char 0)"),
        (
            b'{"workflow": "loop", "no',
            "Unterminated string starting at: line 1 column 22 (char 21)",
        ),
        (b"\xff", "'utf-8' codec can't decode byte 0xff in position 0: invalid start byte"),
        (b'["loop", "check"]', SHAPE_REASON),
        (b'{"workflow": "loop", "run_record": "/records/default/first"}', SHAPE_REASON),
        (
            b'{"workflow": 7, "node": "check", "run_record": "/records/default/first"}',
            SHAPE_REASON,
        ),
        (b'{"workflow": "loop", "node": "check"}', SHAPE_REASON),
        (b'{"workflow": "loop", "node": "check", "run_record": 3}', SHAPE_REASON),
    ],
    ids=[
        "empty",
        "truncated",
        "not-utf-8",
        "array",
        "no-node",
        "numeric-workflow",
        "no-run-record",
        "run-record-not-a-string",
    ],
)
def test_read_state_rejects_a_malformed_state_file(
    tmp_path: Path, content: bytes, reason: str
) -> None:
    (tmp_path / RUN_STATE_DIR).mkdir(parents=True)
    (tmp_path / STATE_FILE).write_bytes(content)

    with pytest.raises(RecordError) as error_info:
        read_state(tmp_path)

    assert str(error_info.value) == (f"malformed run state at {tmp_path / STATE_FILE}: {reason}")


def test_read_state_returns_none_without_a_state_file(tmp_path: Path) -> None:
    assert read_state(tmp_path) is None


def test_read_stdout_lines_keeps_an_event_with_unicode_line_separators_in_one_line(
    tmp_path: Path,
) -> None:
    event = {
        "type": "result",
        "is_error": False,
        "structured_output": {
            "outcome": "done",
            "handoff": "a" + chr(0x85) + "b" + chr(0x2028) + "c" + chr(0x2029) + "d",
        },
    }
    event_line = json.dumps(event, ensure_ascii=False)
    (tmp_path / "plan#1.stdout").write_text(event_line + "\n", encoding="utf-8")

    stdout_lines = _read_stdout_lines(tmp_path, "plan#1")

    assert stdout_lines == [event_line]
    assert list(iter_jsonl_events(stdout_lines)) == [event]


@pytest.mark.parametrize(
    ("stdout_text", "stdout_lines"),
    [("", []), ("first\nsecond", ["first", "second"])],
    ids=["empty-file", "last-line-without-newline"],
)
def test_read_stdout_lines_returns_no_empty_last_line(
    tmp_path: Path, stdout_text: str, stdout_lines: list[str]
) -> None:
    (tmp_path / "plan#1.stdout").write_text(stdout_text, encoding="utf-8")

    assert _read_stdout_lines(tmp_path, "plan#1") == stdout_lines


def test_cancel_spawn_accepts_a_spawn_whose_group_is_gone() -> None:
    process = subprocess.Popen(["true"], start_new_session=True)
    process.wait()

    _cancel_spawn(process)

    assert process.returncode == 0


SPAWN_WITH_A_CHILD_IN_A_NEW_SESSION = """
import subprocess
child = subprocess.Popen(["sleep", "60"], start_new_session=True)
print(child.pid, flush=True)
child.wait()
"""


@contextmanager
def run_spawn_in_a_new_session(argv: list[str]) -> Iterator[subprocess.Popen[bytes]]:
    process = subprocess.Popen(argv, start_new_session=True, stdout=subprocess.PIPE)
    assert process.stdout is not None
    try:
        yield process
    finally:
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
        with suppress(ChildProcessError):
            os.waitpid(process.pid, 0)
        process.stdout.close()


@contextmanager
def start_shell_with_a_sleeping_child() -> Iterator[subprocess.Popen[bytes]]:
    with run_spawn_in_a_new_session(["sh", "-c", "sleep 60 & echo started; wait"]) as process:
        assert process.stdout is not None
        assert process.stdout.readline() == b"started\n"
        yield process


def test_cancel_spawn_ends_a_descendant_that_runs_in_a_new_session() -> None:
    with run_spawn_in_a_new_session(
        [sys.executable, "-c", SPAWN_WITH_A_CHILD_IN_A_NEW_SESSION]
    ) as process:
        assert process.stdout is not None
        child_pidfd = os.pidfd_open(int(process.stdout.readline()))
        try:
            _cancel_spawn(process)

            select.select([child_pidfd], [], [])

            assert process.returncode == -signal.SIGKILL
        finally:
            with suppress(ProcessLookupError):
                signal.pidfd_send_signal(child_pidfd, signal.SIGKILL)
            os.close(child_pidfd)


def test_cancel_spawn_of_a_reaped_spawn_opens_no_pidfd_and_keeps_its_return_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with start_shell_with_a_sleeping_child() as process:
        # The PID of the reaped spawn now names a live process that has a child.
        process.returncode = 0
        opened_pids: list[int] = []
        open_pidfd = os.pidfd_open

        def record_then_open_pidfd(pid: int) -> int:
            opened_pids.append(pid)
            return open_pidfd(pid)

        monkeypatch.setattr(os, "pidfd_open", record_then_open_pidfd)

        _cancel_spawn(process)

        assert opened_pids == []
        assert process.returncode == 0


def test_cancel_spawn_skips_a_descendant_that_exits_before_its_pidfd_opens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def open_pidfd_of_an_exited_process(pid: int) -> int:
        raise ProcessLookupError

    with start_shell_with_a_sleeping_child() as process:
        monkeypatch.setattr(os, "pidfd_open", open_pidfd_of_an_exited_process)

        _cancel_spawn(process)

        assert process.returncode == -signal.SIGKILL


def test_cancel_spawn_accepts_a_descendant_that_exits_before_its_kill(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    opened_pidfds: list[int] = []
    open_pidfd = os.pidfd_open

    def open_then_record_pidfd(pid: int) -> int:
        pidfd = open_pidfd(pid)
        opened_pidfds.append(pidfd)
        return pidfd

    def send_signal_to_an_exited_process(pidfd: int, signal_number: int) -> None:
        raise ProcessLookupError

    with start_shell_with_a_sleeping_child() as process:
        monkeypatch.setattr(os, "pidfd_open", open_then_record_pidfd)
        monkeypatch.setattr(signal, "pidfd_send_signal", send_signal_to_an_exited_process)
        try:
            _cancel_spawn(process)

            assert opened_pidfds
            for pidfd in opened_pidfds:
                with pytest.raises(OSError) as closed_pidfd_error:
                    os.fstat(pidfd)
                assert closed_pidfd_error.value.errno == errno.EBADF
            assert process.returncode == -signal.SIGKILL
        finally:
            for pidfd in opened_pidfds:
                with suppress(OSError):
                    os.close(pidfd)


def test_cancel_spawn_skips_a_process_that_exits_during_the_collection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    exited_process = subprocess.Popen(["true"])
    exited_process.wait()
    list_directory = os.listdir

    def list_proc_with_an_exited_process(path: str = ".") -> list[str]:
        entries = list_directory(path)
        if path == "/proc":
            entries.append(str(exited_process.pid))
        return entries

    with start_shell_with_a_sleeping_child() as process:
        monkeypatch.setattr(os, "listdir", list_proc_with_an_exited_process)

        _cancel_spawn(process)

        assert process.returncode == -signal.SIGKILL


def test_cancel_spawn_kills_and_reaps_the_spawn_when_the_collection_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse_to_open_pidfd(pid: int) -> int:
        raise PermissionError("pidfd refused")

    with start_shell_with_a_sleeping_child() as process:
        monkeypatch.setattr(os, "pidfd_open", refuse_to_open_pidfd)

        with pytest.raises(PermissionError, match="pidfd refused"):
            _cancel_spawn(process)

        assert process.returncode == -signal.SIGKILL


def write_fan_out_workflow(directory: Path) -> WorkflowDefinition:
    """Write the fan-out workflow `fan` whose one mapped node touches `ran`, and return it loaded."""
    write_workflow(directory, "fan_of_one", {"nodes.lint.command": "touch ran"}, "fan")
    return load_workflow("fan", directory)


def test_a_fan_out_refuses_its_spawns_after_the_spawns_in_progress_are_cancelled(
    tmp_path: Path,
) -> None:
    fan_out_workflow = write_fan_out_workflow(tmp_path)
    _cancel_spawns_in_progress()

    with pytest.raises(KeyboardInterrupt):
        run_workflow("fan", fan_out_workflow, "input", tmp_path)

    assert not (tmp_path / "ran").exists()
    assert [
        event for event in read_journal(find_run_record(tmp_path)) if event["event"] == "end"
    ] == []


def test_the_refusal_of_spawns_ends_with_the_fan_out(tmp_path: Path) -> None:
    fan_out_workflow = write_fan_out_workflow(tmp_path)
    _cancel_spawns_in_progress()
    with pytest.raises(KeyboardInterrupt):
        run_workflow("fan", fan_out_workflow, "input", tmp_path)

    run_workflow("fan", fan_out_workflow, "input", tmp_path, discard_stopped_run=True)

    assert (tmp_path / "ran").exists()

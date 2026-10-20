"""Tests for the limit computations of a run, its run state, and the commit of its directory."""

import os
import re
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tests.helpers import commit_index, init_repository, read_repository_head
from workgraph.run import (
    RUN_DIR,
    STATE_FILE,
    RecordError,
    cancel_spawn,
    cancel_spawns_in_progress,
    compute_cost_limit,
    compute_time_limits,
    read_head,
    read_journal,
    read_state,
    run_workflow,
    save_state,
)
from workgraph.workflow import END, Budget, WorkflowDefinition


def build_budgeted_workflow(budget: Budget) -> WorkflowDefinition:
    """Build a workflow that holds a start node name, no nodes, and the budget."""
    return {"start": "check", "defaults": {}, "nodes": {}, "budget": budget}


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


def test_read_head_returns_the_commit_of_the_work_tree(tmp_path: Path) -> None:
    init_repository(tmp_path)
    commit_index(tmp_path, "init")

    head = read_head(tmp_path)

    assert head is not None
    assert re.fullmatch("[0-9a-f]{40}", head)
    assert head == read_repository_head(tmp_path)


def set_up_no_repository(directory: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pass


def set_up_no_commit(directory: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    init_repository(directory)


def set_up_no_git(directory: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    init_repository(directory)
    commit_index(directory, "init")
    empty_directory = directory / "empty"
    empty_directory.mkdir()
    monkeypatch.setenv("PATH", str(empty_directory))


@pytest.mark.parametrize(
    "set_up",
    [set_up_no_repository, set_up_no_commit, set_up_no_git],
    ids=lambda set_up_function: set_up_function.__name__,
)
def test_read_head_returns_none_without_a_commit_or_git(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
    set_up: Callable[[Path, pytest.MonkeyPatch], None],
) -> None:
    set_up(tmp_path, monkeypatch)

    assert read_head(tmp_path) is None
    assert capfd.readouterr() == ("", "")


FIRST_STATE = {"workflow": "loop", "node": "check"}
SECOND_STATE = {"workflow": "loop", "node": "fix"}


def save_first_state(directory: Path) -> None:
    (directory / RUN_DIR).mkdir(parents=True)
    save_state(FIRST_STATE, directory)


def list_run_directory(directory: Path) -> list[str]:
    return sorted(path.name for path in (directory / RUN_DIR).iterdir())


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

    save_state(SECOND_STATE, tmp_path)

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
        save_state(SECOND_STATE, tmp_path)

    assert read_state(tmp_path) == FIRST_STATE
    assert list_run_directory(tmp_path) == ["state.json"]


def test_nested_saves_keep_the_outer_state_and_leave_no_temporary_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    save_first_state(tmp_path)
    original_replace = os.replace
    third_state = {"workflow": "loop", "node": "done"}
    replaced_sources = []

    def save_then_replace(source: str, destination: Path) -> None:
        replaced_sources.append(source)
        if len(replaced_sources) == 1:
            save_state(third_state, tmp_path)
        original_replace(source, destination)

    monkeypatch.setattr(os, "replace", save_then_replace)

    save_state(SECOND_STATE, tmp_path)

    assert read_state(tmp_path) == SECOND_STATE
    assert list_run_directory(tmp_path) == ["state.json"]


SHAPE_REASON = 'expected a JSON object with string "workflow" and "node"'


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
        (b'{"workflow": "loop"}', SHAPE_REASON),
        (b'{"workflow": 7, "node": "check"}', SHAPE_REASON),
    ],
    ids=["empty", "truncated", "not-utf-8", "array", "no-node", "numeric-workflow"],
)
def test_read_state_rejects_a_malformed_state_file(
    tmp_path: Path, content: bytes, reason: str
) -> None:
    (tmp_path / RUN_DIR).mkdir(parents=True)
    (tmp_path / STATE_FILE).write_bytes(content)

    with pytest.raises(RecordError) as error_info:
        read_state(tmp_path)

    assert str(error_info.value) == (f"malformed run state at {tmp_path / STATE_FILE}: {reason}")


def test_read_state_returns_none_without_a_state_file(tmp_path: Path) -> None:
    assert read_state(tmp_path) is None


def test_cancel_spawn_accepts_a_spawn_whose_group_is_gone() -> None:
    process = subprocess.Popen(["true"], start_new_session=True)
    process.wait()

    cancel_spawn(process)

    assert process.returncode == 0


FAN_OUT_WORKFLOW: WorkflowDefinition = {
    "start": "checks",
    "defaults": {},
    "budget": {},
    "nodes": {
        "checks": {
            "map": ["touch_ran"],
            "resolve": "all",
            "limits": {},
            "transitions": {"pass": END, "fail": END},
        },
        "touch_ran": {"command": "touch ran", "limits": {}, "transitions": {}},
    },
}


def test_a_fan_out_refuses_its_spawns_after_the_spawns_in_progress_are_cancelled(
    tmp_path: Path,
) -> None:
    cancel_spawns_in_progress()

    with pytest.raises(KeyboardInterrupt):
        run_workflow("fan", FAN_OUT_WORKFLOW, "input", tmp_path)

    assert not (tmp_path / "ran").exists()
    assert [event for event in read_journal(tmp_path) if event["event"] == "end"] == []


def test_the_refusal_of_spawns_ends_with_the_fan_out(tmp_path: Path) -> None:
    cancel_spawns_in_progress()
    with pytest.raises(KeyboardInterrupt):
        run_workflow("fan", FAN_OUT_WORKFLOW, "input", tmp_path)

    run_workflow("fan", FAN_OUT_WORKFLOW, "input", tmp_path, discard_stopped_run=True)

    assert (tmp_path / "ran").exists()

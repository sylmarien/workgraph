"""Tests for the run state."""

from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest

from tests.util.journal_events import build_event
from tests.util.paths import RUN_STATE_DIR, STATE_FILE
from tests.util.workflow_files import write_and_load_workflow
from workgraph.run import (
    RecordError,
    check_nodes_of_run_state,
    find_stop_reason,
    format_stopped_run_line,
    read_state,
)
from workgraph.workflow import WorkflowError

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


@pytest.mark.parametrize(
    ("journal", "expected_reason"),
    [
        pytest.param(
            [build_event("start", 1, node="check#1"), build_event("stop", 2, reason="failure")],
            "failure",
            id="ends-on-a-stop-event",
        ),
        pytest.param(
            [build_event("run", 0), build_event("start", 1, node="check#1")],
            None,
            id="ends-on-a-start-event",
        ),
        pytest.param(
            [build_event("stop", 1, reason="failure"), build_event("resume", 2)],
            None,
            id="resume-after-a-stop",
        ),
        pytest.param([], None, id="empty-journal"),
    ],
)
def test_find_stop_reason_returns_the_reason_of_a_stop_event_that_ends_the_journal(
    journal: list[dict[str, Any]], expected_reason: str | None
) -> None:
    assert find_stop_reason(journal) == expected_reason


@pytest.mark.parametrize(
    ("workflow_name", "state", "journal", "expected_line"),
    [
        pytest.param(
            "gated",
            {"node": "check"},
            [build_event("stop", 1, reason="failure", node="check")],
            "failure at check · spent 0s",
            id="failure",
        ),
        pytest.param(
            "gated",
            {"node": "check", "spent_time": 720, "spent_cost": 1.5},
            [build_event("stop", 1, reason="budget", node="check")],
            "budget at check · spent 12m00s · $1.50",
            id="budget",
        ),
        pytest.param(
            "gated",
            {"node": "approve"},
            [build_event("stop", 1, reason="gate", node="approve")],
            "parked at approve: Ship it? · spent 0s",
            id="gate",
        ),
        pytest.param(
            "steer_agent",
            {"node": "ask-human", "steer": {"sender": "implement", "handoff": None}},
            [build_event("stop", 1, reason="steer", node="ask-human")],
            "parked at ask-human from implement: Fix it, then resume. · spent 0s",
            id="steer",
        ),
        pytest.param(
            "gated",
            {"node": "check"},
            [],
            "interrupted at check · spent 0s",
            id="no-stop-reason",
        ),
    ],
)
def test_format_stopped_run_line_names_the_stop_reason_of_the_last_journal_event(
    project: Path,
    workflow_name: str,
    state: dict[str, Any],
    journal: list[dict[str, Any]],
    expected_line: str,
) -> None:
    workflow = write_and_load_workflow(project, workflow_name)

    assert format_stopped_run_line(state, journal, workflow).plain == expected_line


@pytest.mark.parametrize(
    ("state_fields", "undeclared_node"),
    [
        pytest.param({"node": "ghost"}, "ghost", id="stopped-node"),
        pytest.param(
            {"node": "ghost", "steer": {"sender": "note", "handoff": None}},
            "ghost",
            id="steer-node-with-a-declared-sender",
        ),
        pytest.param(
            {"node": "ask-human", "steer": {"sender": "ghost", "handoff": None}},
            "ghost",
            id="sender",
        ),
        pytest.param(
            {"node": "note", "continue": {"node": "ghost", "handoff": None}},
            "ghost",
            id="continue-node",
        ),
        pytest.param(
            {"node": "ghost", "steer": {"sender": "phantom", "handoff": None}},
            "ghost",
            id="steer-node-before-its-sender",
        ),
        pytest.param(
            {
                "node": "ask-human",
                "steer": {"sender": "ghost", "handoff": None},
                "continue": {"node": "phantom", "handoff": None},
            },
            "ghost",
            id="sender-before-the-continue-node",
        ),
    ],
)
def test_check_nodes_of_run_state_refuses_the_first_node_that_the_workflow_does_not_declare(
    project: Path, state_fields: dict[str, Any], undeclared_node: str
) -> None:
    workflow = write_and_load_workflow(project, "steer_continue")

    with pytest.raises(WorkflowError) as error_info:
        check_nodes_of_run_state({"workflow": "steer_continue", **state_fields}, workflow)

    assert str(error_info.value) == (
        f"steer_continue: the workflow declares no node '{undeclared_node}',"
        " which the stopped run needs; restore the node in the workflow file"
    )


def test_check_nodes_of_run_state_accepts_declared_nodes_and_changes_neither_argument(
    project: Path,
) -> None:
    workflow = write_and_load_workflow(project, "steer_continue")
    state = {
        "workflow": "steer_continue",
        "node": "ask-human",
        "steer": {"sender": "note", "handoff": None},
        "continue": {"node": "next", "handoff": None},
        "fan_out": {
            "ghost": {
                "store": {},
                "branches": {
                    "ghost": {"node": "ghost", "handoff": None, "dropped_instruction": False}
                },
            }
        },
        "visits": {"ghost": 1},
        "visit_budgets": {"ghost": 2},
        "sessions": {"ghost": "ghost-1"},
        "node_runs": {"ghost": 1},
        "reached_budget": "ghost.budget.visits",
    }
    state_before = deepcopy(state)
    workflow_before = deepcopy(workflow)

    check_nodes_of_run_state(state, workflow)

    assert state == state_before
    assert workflow == workflow_before

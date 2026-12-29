"""Unit tests of the lines of the branches of a stopped run."""

import copy
from pathlib import Path
from typing import Any

import pytest

from tests.util.journal_events import (
    build_branch_budget_event,
    build_branch_end_event,
    build_branch_entry,
    build_branch_start_event,
    build_end_event,
    build_event,
    build_start_event,
)
from tests.util.recorded_journals import FOUR_REVIEWS_CUT_EVENTS
from tests.util.run_records import create_run_record
from tests.util.workflow_files import write_and_load_workflow
from workgraph.run import format_stopped_branch_lines

_REVIEW_NODES = ("spec-review", "standards-review", "overengineering-review", "test-review")


def build_passed_node_run_events(first_node: str) -> list[dict[str, Any]]:
    """Build the start and the end of a node run that ends its branch with pass."""
    node_run_name = f"{first_node}#1"
    return [
        build_branch_start_event(node_run_name, 0),
        build_branch_end_event(node_run_name, 1, outcome="pass", target="END"),
    ]


# The node run of spec-review that goes on to validate-spec-review.
_SPEC_REVIEW_EVENTS_INTO_THE_CHECK = [
    build_branch_start_event("spec-review#1", 0),
    build_branch_end_event("spec-review#1", 1, outcome="pass", target="validate-spec-review"),
]


def build_ended_entry(first_node: str) -> dict[str, object]:
    """Build the fan-out entry of a branch that gave the outcome pass."""
    return {"outcome": "pass", "block": f"{first_node}: pass"}


def build_state(**fields: object) -> dict[str, Any]:
    """Build the state of a run of agent_reviews that an interrupt stopped at review."""
    return {
        "workflow": "agent_reviews",
        "node": "review",
        "stopped": "interrupted",
        "run_record": str(create_run_record()),
        **fields,
    }


def build_fan_out(**entries: dict[str, object]) -> dict[str, Any]:
    """Build the fan-out of review: the given entries, and pass for every other branch.

    A keyword names a first node with `_` for `-`.
    """
    given_entries = {name.replace("_", "-"): entry for name, entry in entries.items()}
    branch_entries = {
        first_node: given_entries.get(first_node, build_ended_entry(first_node))
        for first_node in _REVIEW_NODES
    }
    return {"review": {"store": {}, "branches": branch_entries}}


def build_park_state(**fields: object) -> dict[str, Any]:
    """Build the state of a run that parks at ask-human after review."""
    return build_state(
        node="ask-human",
        stopped="steer",
        steer={"sender": "review", "handoff": None},
        **fields,
    )


@pytest.mark.parametrize(
    ("spec_review_events", "resumed_node", "expected_why"),
    [
        pytest.param([], "spec-review", "not started", id="no-node-run"),
        pytest.param(
            [build_branch_start_event("spec-review#1", 0)],
            "spec-review",
            "interrupted",
            id="cut-node-run",
        ),
        pytest.param(
            [
                build_branch_start_event("spec-review#1", 0),
                build_branch_end_event("spec-review#1", 1, failure="boom"),
            ],
            "spec-review",
            "FAILURE",
            id="failed-node-run",
        ),
        pytest.param(
            [
                *_SPEC_REVIEW_EVENTS_INTO_THE_CHECK,
                build_branch_budget_event("spec-review", 1),
            ],
            "validate-spec-review",
            "stopped by budget.cost",
            id="reached-budget",
        ),
        pytest.param(
            [
                *_SPEC_REVIEW_EVENTS_INTO_THE_CHECK,
                build_event("stop", 2, reason="interrupted", node="review"),
            ],
            "validate-spec-review",
            "interrupted",
            id="next-node-in-a-cut-map-node-run",
        ),
        pytest.param(
            [
                *_SPEC_REVIEW_EVENTS_INTO_THE_CHECK,
                build_end_event("review#1", 2, failure="node 'review': budget.time_hard reached"),
            ],
            "validate-spec-review",
            "FAILURE",
            id="next-node-in-a-map-node-run-that-the-hard-limit-ended",
        ),
        pytest.param(
            [
                *_SPEC_REVIEW_EVENTS_INTO_THE_CHECK,
                build_event("resume", 2),
                build_start_event(
                    "review#2", 2, kind="map", kept_branches={"standards-review": "pass"}
                ),
                build_end_event("review#2", 3, failure="node 'review': budget.time_hard reached"),
            ],
            "validate-spec-review",
            "interrupted",
            id="next-node-in-a-cut-map-node-run-before-a-failed-one",
        ),
    ],
)
def test_format_stopped_branch_lines_names_why_each_branch_stopped_and_where_resume_starts_it(
    project: Path,
    spec_review_events: list[dict[str, Any]],
    resumed_node: str,
    expected_why: str,
) -> None:
    workflow = write_and_load_workflow(project, "agent_reviews")
    journal = [
        build_start_event("review#1", 0, kind="map"),
        *build_passed_node_run_events("standards-review"),
        *spec_review_events,
    ]
    state = build_state(fan_out=build_fan_out(spec_review=build_branch_entry(resumed_node)))
    assert format_stopped_branch_lines(state, journal, workflow) == [
        f"branch spec-review: {expected_why}, resume starts {resumed_node}",
        "branch standards-review: pass",
        "branch overengineering-review: pass",
        "branch test-review: pass",
    ]


def test_format_stopped_branch_lines_after_an_interrupt_names_each_branch_and_the_take_over_nodes(
    project: Path,
) -> None:
    workflow = write_and_load_workflow(project, "agent_reviews")
    state = build_state(
        fan_out=build_fan_out(
            spec_review=build_branch_entry("spec-review"),
            overengineering_review=build_branch_entry("overengineering-review"),
        ),
        sessions={"spec-review": "spec-1", "overengineering-review": "over-1"},
    )
    assert format_stopped_branch_lines(state, FOUR_REVIEWS_CUT_EVENTS, workflow) == [
        "branch spec-review: interrupted, resume starts spec-review",
        "branch standards-review: pass",
        "branch overengineering-review: FAILURE, resume starts overengineering-review",
        "branch test-review: pass",
        "take-over: spec-review, overengineering-review",
    ]


@pytest.mark.parametrize(
    ("journal", "state_fields", "expected_lines"),
    [
        pytest.param(
            [
                build_start_event("review#1", 0, kind="map"),
                *build_passed_node_run_events("spec-review"),
                build_branch_start_event("test-review#1", 0),
                build_event("resume", 1),
                build_start_event("review#2", 1, kind="map", kept_branches={"spec-review": "pass"}),
                *build_passed_node_run_events("standards-review"),
                *build_passed_node_run_events("overengineering-review"),
                build_branch_start_event("test-review#2", 0),
                build_branch_end_event("test-review#2", 1, outcome="stale", target="END"),
                build_end_event("review#2", 2, outcome="stale", target="ask-human"),
            ],
            {},
            [
                "branch spec-review: pass, resume starts spec-review",
                "branch standards-review: pass, resume starts standards-review",
                "branch overengineering-review: pass, resume starts overengineering-review",
                "branch test-review: stale, resume starts test-review",
            ],
            id="stale",
        ),
        pytest.param(
            [
                build_start_event("review#1", 0, kind="map"),
                *_SPEC_REVIEW_EVENTS_INTO_THE_CHECK,
                build_branch_start_event("validate-spec-review#1", 0, "spec-review"),
                build_branch_end_event("validate-spec-review#1", 1, "spec-review", failure="boom"),
                *build_passed_node_run_events("standards-review"),
                build_end_event("review#1", 2, outcome="broken", target="ask-human"),
            ],
            {"fan_out": build_fan_out(spec_review=build_branch_entry("validate-spec-review"))},
            [
                "branch spec-review: FAILURE, resume starts validate-spec-review",
                "branch standards-review: pass",
                "branch overengineering-review: pass",
                "branch test-review: pass",
            ],
            id="failure-alone",
        ),
    ],
)
def test_format_stopped_branch_lines_after_a_park_names_the_outcome_of_each_branch(
    project: Path,
    journal: list[dict[str, Any]],
    state_fields: dict[str, object],
    expected_lines: list[str],
) -> None:
    workflow = write_and_load_workflow(project, "agent_reviews")
    state = build_park_state(**state_fields)
    assert format_stopped_branch_lines(state, journal, workflow) == expected_lines


@pytest.mark.parametrize(
    "journal",
    [
        pytest.param([], id="first-fan-out"),
        pytest.param(
            [
                build_start_event("review#1", 0, kind="map"),
                *build_passed_node_run_events("spec-review"),
                build_end_event("review#1", 2, outcome="fail", target="review"),
            ],
            id="after-an-ended-fan-out",
        ),
    ],
)
def test_format_stopped_branch_lines_names_no_node_run_of_an_ended_fan_out_before_the_next_map_node_run(
    project: Path, journal: list[dict[str, Any]]
) -> None:
    workflow = write_and_load_workflow(project, "agent_reviews")
    state = build_state(stopped="budget", reached_budget="budget.cost")
    assert format_stopped_branch_lines(state, journal, workflow) == [
        "branch spec-review: not started, resume starts spec-review",
        "branch standards-review: not started, resume starts standards-review",
        "branch overengineering-review: not started, resume starts overengineering-review",
        "branch test-review: not started, resume starts test-review",
    ]


@pytest.mark.parametrize(
    ("overrides", "first_nodes_without_an_entry", "expected_lines"),
    [
        pytest.param(
            {},
            ("test-review",),
            [
                "branch spec-review: stopped by budget.cost, resume starts validate-spec-review",
                "branch standards-review: pass",
                "branch overengineering-review: pass",
                "branch test-review: not started, resume starts test-review",
            ],
            id="first-node-new-in-map",
        ),
        pytest.param(
            {
                "nodes.review.map": ["spec-review", "standards-review", "test-review"],
                "nodes.overengineering-review": None,
            },
            (),
            [
                "branch spec-review: stopped by budget.cost, resume starts validate-spec-review",
                "branch standards-review: pass",
                "branch test-review: pass",
            ],
            id="first-node-that-left-map",
        ),
        pytest.param(
            {
                "nodes.spec-review.transitions": {"pass": "END", "fail": "END", "stale": "END"},
                "nodes.validate-spec-review": None,
            },
            (),
            [
                "branch spec-review: stopped by budget.cost, resume starts spec-review",
                "branch standards-review: pass",
                "branch overengineering-review: pass",
                "branch test-review: pass",
            ],
            id="branch-that-lost-its-node",
        ),
    ],
)
def test_format_stopped_branch_lines_follows_a_changed_workflow_file(
    project: Path,
    overrides: dict[str, object],
    first_nodes_without_an_entry: tuple[str, ...],
    expected_lines: list[str],
) -> None:
    workflow = write_and_load_workflow(project, "agent_reviews", overrides)
    journal = [
        build_start_event("review#1", 0, kind="map"),
        *_SPEC_REVIEW_EVENTS_INTO_THE_CHECK,
        build_branch_budget_event("spec-review", 1),
    ]
    fan_out = build_fan_out(spec_review=build_branch_entry("validate-spec-review"))
    for first_node in first_nodes_without_an_entry:
        del fan_out["review"]["branches"][first_node]
    state = build_state(fan_out=fan_out)
    assert format_stopped_branch_lines(state, journal, workflow) == expected_lines


@pytest.mark.parametrize(
    ("workflow_name", "state_fields"),
    [
        pytest.param("budgeted_review", {"node": "implement"}, id="agent-node"),
        pytest.param("gated", {"node": "approve", "stopped": "gate"}, id="gate-node"),
        pytest.param(
            "budgeted_review",
            {"node": "summary", "continue": {"node": "review", "handoff": None}},
            id="target-of-a-budget-transition-before-a-map-node",
        ),
        pytest.param(
            "steer",
            {
                "node": "ask-human",
                "stopped": "steer",
                "steer": {"sender": "check", "handoff": None},
            },
            id="sender-that-is-no-map-node",
        ),
    ],
)
def test_format_stopped_branch_lines_returns_no_line_when_resume_enters_no_map_node(
    project: Path, workflow_name: str, state_fields: dict[str, object]
) -> None:
    workflow = write_and_load_workflow(project, workflow_name)
    state = build_state(**{"workflow": workflow_name, **state_fields})
    assert format_stopped_branch_lines(state, [], workflow) == []


def test_format_stopped_branch_lines_changes_no_argument(project: Path) -> None:
    workflow = write_and_load_workflow(project, "agent_reviews")
    journal = [
        build_start_event("review#1", 0, kind="map"),
        *build_passed_node_run_events("spec-review"),
        build_end_event("review#1", 2, outcome="stale", target="ask-human"),
    ]
    state = build_park_state(
        sessions={node_name: f"{node_name}-1" for node_name in _REVIEW_NODES},
        node_runs={"review": 1, **dict.fromkeys(_REVIEW_NODES, 1)},
    )
    arguments_before = copy.deepcopy((state, journal, workflow))
    assert format_stopped_branch_lines(state, journal, workflow) == [
        "branch spec-review: pass, resume starts spec-review",
        "branch standards-review: not started, resume starts standards-review",
        "branch overengineering-review: not started, resume starts overengineering-review",
        "branch test-review: not started, resume starts test-review",
        "take-over: spec-review, standards-review, overengineering-review, test-review",
    ]
    assert (state, journal, workflow) == arguments_before

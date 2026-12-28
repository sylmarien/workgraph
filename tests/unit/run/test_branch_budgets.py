"""Unit tests of the budgets in the branches of a map node."""

import json
import shlex
from pathlib import Path
from typing import Any, cast

import pytest

from tests.util.harness_output import (
    build_outcome_response,
    build_response_after_the_budget_event,
    queue_agent_responses,
    queue_budgeted_review_responses,
)
from tests.util.journal_events import build_branch_entry, write_previous_run
from tests.util.paths import STATE_FILE
from tests.util.processes import list_progress_lines
from tests.util.run_records import (
    ANY_SPENT_SECONDS,
    build_command_handoff,
    build_stop_event,
    find_event,
    find_run_record,
    list_start_handoffs_after_the_resume,
    read_journal_events,
    read_project_state,
)
from tests.util.workflow_files import write_and_load_workflow
from workgraph.run import BudgetStop, DecisionError, resume_run, run_workflow

CHECK_ONCE_COMMAND = shlex.join(["sh", "-c", "test -f checked || { touch checked; exit 1; }"])
SPEC_REVIEW_BRANCH = {"map": "review", "branch": "spec-review"}
COST_STOP_MESSAGE = "node 'review': budget.cost of 30 USD reached"
CHECK_BUDGET = "validate-spec-review.budget.visits"
CHECK_STOP_MESSAGE = "node 'validate-spec-review': validate-spec-review.budget.visits of 3 reached"
TEST_REVIEW_STOP_MESSAGE = "node 'test-review': test-review.budget.visits of 2 reached"
CHECK_REFUSAL = (
    "the visit count of node 'validate-spec-review' is at or past its visit budget of 3;"
    " pass --add validate-spec-review.budget.visits=<count>"
    " or --set validate-spec-review.visits=<count> to resume"
)
TEST_REVIEW_REFUSAL = (
    "the visit count of node 'test-review' is at or past its visit budget of 2;"
    " pass --add test-review.budget.visits=<count>"
    " or --set test-review.visits=<count> to resume"
)
WITHOUT_CHECK_BUDGET_TRANSITION: dict[str, object] = {
    "nodes.validate-spec-review.budget.transitions": None
}
TEST_REVIEW_UNTIL_PASS: dict[str, object] = {
    "agent": "test-review",
    "outcomes": ["pass", "fail"],
    "transitions": {"pass": "END", "fail": "test-review"},
}
# Both branches have a visit budget without a budget transition.
TWO_VISIT_BUDGETS: dict[str, object] = {
    **WITHOUT_CHECK_BUDGET_TRANSITION,
    "nodes.test-review": {**TEST_REVIEW_UNTIL_PASS, "budget": {"visits": 2}},
}
# The cost budget transition targets the command node summary.
SUMMARY_TAKES_THE_COST_LIMIT: dict[str, object] = {
    **WITHOUT_CHECK_BUDGET_TRANSITION,
    "budget": {"cost": 30, "transitions": {"cost": "summary"}},
    "nodes.review.transitions.pass": "END",
}
ADD_TEN_USD_AND_CONTINUE = [{"to": "CONTINUE", "add": {"budget": {"cost": 10}}}]
IMPLEMENT_HANDOFF = ["implement", "Implemented."]
TEST_REVIEW_ENDED = {"outcome": "pass", "block": "test-review: pass"}


def list_budget_events() -> list[dict[str, object]]:
    """Return the budget events of the journal of the working directory, in order."""
    return [event for event in read_journal_events() if event["event"] == "budget"]


def build_branch_budget_event(node_name: str, budget_name: str, map_name: str, branch: str) -> Any:
    """Build the budget event of a branch that stops."""
    return {
        "event": "budget",
        "node": node_name,
        "budget": budget_name,
        "target": None,
        "map": map_name,
        "branch": branch,
    }


def build_visit_budget_event(target: str, **fields: object) -> dict[str, object]:
    """Build the budget event of the visit budget of validate-spec-review in its branch."""
    return {
        "event": "budget",
        "node": "validate-spec-review",
        "budget": "validate-spec-review.budget.visits",
        "target": target,
        **SPEC_REVIEW_BRANCH,
        **fields,
    }


def build_check_handoff(node_run_name: str) -> str:
    """Return the handoff that a failed node run of validate-spec-review passes on."""
    return build_command_handoff("false", 1, "fail", node_run_name)


def test_a_reached_cost_limit_stops_a_branch_and_a_resume_with_an_add_starts_only_its_next_node(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(
        project, "budgeted_review", {"nodes.validate-spec-review.command": "true"}
    )
    queue_budgeted_review_responses(
        project,
        [build_outcome_response("pass", "Reviewed.", cost=3)],
        [build_outcome_response("pass")],
    )
    with pytest.raises(BudgetStop) as raised_error:
        run_workflow("budgeted_review", workflow, "input", project)
    captured = capsys.readouterr()
    assert str(raised_error.value) == COST_STOP_MESSAGE
    assert list_progress_lines(captured.out) == [
        "implement: done",
        "review/spec-review: pass",
        "review/test-review: pass",
        "review: failure",
        "review: budget",
        "budget at review · spent Ns · $31.00",
    ]
    assert captured.err == ""
    events = read_journal_events()
    assert [
        event
        for event in events
        if event.get("branch") == "spec-review" and event["event"] != "start"
    ] == [
        {
            "event": "end",
            "node": "spec-review#1",
            "outcome": "pass",
            "tone": "neutral",
            "handoff": "Reviewed.",
            "target": "validate-spec-review",
            "cost": 3,
            **SPEC_REVIEW_BRANCH,
        },
        build_branch_budget_event("spec-review", "budget.cost", "review", "spec-review"),
    ]
    assert [event for event in events if event.get("node") == "review#1"][-1] == {
        "event": "end",
        "node": "review#1",
        "failure": COST_STOP_MESSAGE,
        "handoff": None,
        "target": None,
        "map": None,
        "cost": 3,
        "spent_time": ANY_SPENT_SECONDS,
        "spent_cost": 31,
    }
    assert events[-1] == build_stop_event(
        "budget", "review", spent_cost=31, message=COST_STOP_MESSAGE
    )
    state = read_project_state()
    assert (state["reason"], state["reached_budget"]) == (COST_STOP_MESSAGE, "budget.cost")
    assert state["fan_out"] == {
        "review": {
            "store": {},
            "branches": {
                "spec-review": {
                    "node": "validate-spec-review",
                    "handoff": ["spec-review", "Reviewed."],
                    "dropped_instruction": True,
                },
                "test-review": {"outcome": "pass", "block": "test-review: pass"},
            },
        }
    }
    resume_run(project, value_changes=[("add", "budget.cost", "10")])
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "review/spec-review/validate-spec-review: pass",
        "review: pass",
        "summary: pass",
        "END · spent Ns · $31.00",
    ]
    assert captured.err == ""
    assert list_start_handoffs_after_the_resume(project) == {
        "review#2": None,
        "validate-spec-review#1": {"source": "spec-review", "text": "Reviewed."},
        "summary#1": {
            "source": "review",
            "text": "spec-review: pass\nReviewed.\n\ntest-review: pass",
        },
    }


def test_a_reached_cost_limit_stops_each_branch_that_does_not_target_end(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(
        project,
        "budgeted_review",
        {
            "nodes.review.map": ["spec-review", "test-review", "summary"],
            "nodes.review.transitions.pass": "END",
            "nodes.validate-spec-review.command": "true",
            "nodes.test-review": TEST_REVIEW_UNTIL_PASS,
        },
    )
    queue_budgeted_review_responses(
        project,
        [build_outcome_response("pass", cost=3)],
        [
            build_response_after_the_budget_event("spec-review", build_outcome_response("fail")),
            build_outcome_response("pass"),
        ],
    )
    with pytest.raises(BudgetStop) as raised_error:
        run_workflow("budgeted_review", workflow, "input", project)
    captured = capsys.readouterr()
    assert str(raised_error.value) == COST_STOP_MESSAGE
    assert list_progress_lines(captured.out) == [
        "implement: done",
        "review/spec-review: pass",
        "review/summary: pass",
        "review/test-review: fail",
        "review: failure",
        "review: budget",
        "budget at review · spent Ns · $31.00",
    ]
    assert captured.err == ""
    assert list_budget_events() == [
        build_branch_budget_event("spec-review", "budget.cost", "review", "spec-review"),
        build_branch_budget_event("test-review", "budget.cost", "review", "test-review"),
    ]
    resume_run(project, value_changes=[("add", "budget.cost", "10")])
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "review/spec-review/validate-spec-review: pass",
        "review/test-review: pass",
        "review: pass",
        "END · spent Ns · $31.00",
    ]
    assert captured.err == ""
    assert list_start_handoffs_after_the_resume(project) == {
        "review#2": None,
        "validate-spec-review#1": None,
        "test-review#2": None,
    }


def test_a_reached_soft_limit_stops_a_branch_before_its_next_node(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(
        project,
        "branched_checks",
        {
            "start": "checks",
            "budget": {"time_soft": 0.1, "time_hard": 3600},
            "nodes.lint.command": "sleep 0.2",
            "nodes.smoke.transitions.pass": "END",
        },
    )
    with pytest.raises(BudgetStop) as raised_error:
        run_workflow("branched_checks", workflow, "input", project)
    captured = capsys.readouterr()
    assert str(raised_error.value) == "node 'checks': budget.time_soft of 0.1 s reached"
    assert list_progress_lines(captured.out) == [
        "checks/lint: pass",
        "checks/smoke: pass",
        "checks: failure",
        "checks: budget",
        "budget at checks · spent Ns",
    ]
    assert captured.err == ""
    assert list_budget_events() == [
        build_branch_budget_event("lint", "budget.time_soft", "checks", "lint")
    ]
    state = read_project_state()
    assert state["reached_budget"] == "budget.time_soft"
    assert state["node_runs"] == {"checks": 1, "lint": 1, "smoke": 1}


def test_a_limit_that_stops_a_branch_takes_its_budget_transition_and_continue_goes_on_with_the_fan_out(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(
        project,
        "budgeted_review",
        {
            "budget": {"cost": 30, "transitions": {"cost": "summary"}},
            "nodes.review.transitions.pass": "END",
            "nodes.summary.transitions.pass": ADD_TEN_USD_AND_CONTINUE,
            "nodes.validate-spec-review.command": "true",
        },
    )
    queue_budgeted_review_responses(
        project,
        [build_outcome_response("pass", cost=3)],
        [build_outcome_response("pass")],
    )
    run_workflow("budgeted_review", workflow, "input", project)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "implement: done",
        "review/spec-review: pass",
        "review/test-review: pass",
        "review: failure",
        "summary: pass",
        "review/spec-review/validate-spec-review: pass",
        "review: pass",
        "END · spent Ns · $31.00",
    ]
    assert captured.err == ""
    assert list_budget_events() == [
        build_branch_budget_event("spec-review", "budget.cost", "review", "spec-review"),
        {"event": "budget", "node": "review", "budget": "budget.cost", "target": "summary"},
    ]
    [continued_start] = [
        event
        for event in read_journal_events()
        if event["event"] == "start" and event["node"] == "review#2"
    ]
    assert continued_start["kept_branches"] == {"test-review": "pass"}
    assert read_project_state()["visits"] == {
        "implement": 1,
        "spec-review": 1,
        "test-review": 1,
        "summary": 1,
        "validate-spec-review": 1,
        "review": 1,
    }


def test_a_map_node_that_its_own_cost_budget_transition_targets_runs_its_branches_past_the_limit(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(
        project,
        "budgeted_review",
        {
            "budget": {"cost": 30, "transitions": {"cost": "review"}},
            "nodes.review.transitions.pass": "END",
            "nodes.validate-spec-review.command": CHECK_ONCE_COMMAND,
        },
    )
    queue_budgeted_review_responses(
        project,
        [build_outcome_response("pass", cost=3), build_outcome_response("pass", cost=1)],
        [build_outcome_response("pass")],
    )
    run_workflow("budgeted_review", workflow, "input", project)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "implement: done",
        "review/spec-review: pass",
        "review/test-review: pass",
        "review: failure",
        "review/spec-review/validate-spec-review: fail",
        "review/spec-review/validate-spec-review: pass",
        "review/spec-review: pass",
        "review: pass",
        "END · spent Ns · $32.00",
    ]
    assert captured.err == ""
    assert list_budget_events() == [
        build_branch_budget_event("spec-review", "budget.cost", "review", "spec-review"),
        {"event": "budget", "node": "review", "budget": "budget.cost", "target": "review"},
    ]


@pytest.mark.parametrize(
    ("budget", "stops_the_run", "budget_transition_lines", "review_budget_events"),
    [
        pytest.param(
            {"cost": 30, "time_hard": 2, "transitions": {"time_hard": "summary"}},
            False,
            ["summary: pass", "END · spent Ns · $31.00"],
            [
                {
                    "event": "budget",
                    "node": "review",
                    "budget": "budget.time_hard",
                    "target": "summary",
                }
            ],
            id="with-a-time-hard-budget-transition",
        ),
        pytest.param(
            {"cost": 30, "time_hard": 2},
            True,
            ["review: budget", "budget at review · spent Ns · $31.00"],
            [],
            id="without-a-budget-transition",
        ),
    ],
)
def test_a_hard_limit_kill_decides_over_a_branch_that_the_cost_limit_stopped(
    project: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    budget: dict[str, object],
    stops_the_run: bool,
    budget_transition_lines: list[str],
    review_budget_events: list[dict[str, object]],
) -> None:
    workflow = write_and_load_workflow(
        project,
        "budgeted_review",
        {"budget": budget, "nodes.review.transitions.pass": "END"},
    )
    queue_budgeted_review_responses(project, [build_outcome_response("pass", cost=3)], ["SLEEP60"])
    message = "node 'review': budget.time_hard of 2 s reached"
    if stops_the_run:
        with pytest.raises(BudgetStop) as raised_error:
            run_workflow("budgeted_review", workflow, "input", project)
        assert str(raised_error.value) == message
    else:
        run_workflow("budgeted_review", workflow, "input", project)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "implement: done",
        "review/spec-review: pass",
        "review/test-review: failure",
        "review: failure",
        *budget_transition_lines,
    ]
    assert captured.err == ""
    events = read_journal_events()
    assert [event for event in events if event.get("node") == "review#1"][-1]["failure"] == message
    assert list_budget_events() == [
        build_branch_budget_event("spec-review", "budget.cost", "review", "spec-review"),
        *review_budget_events,
    ]
    assert "validate-spec-review" not in cast(dict[str, int], read_project_state()["node_runs"])


def test_a_reached_limit_acts_after_a_map_node_run_whose_branches_all_gave_an_outcome_or_failed(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(project, "budgeted_review")
    queue_budgeted_review_responses(
        project,
        [build_outcome_response("fail", cost=3)],
        [json.dumps({"type": "result", "is_error": True})],
    )
    with pytest.raises(BudgetStop) as raised_error:
        run_workflow("budgeted_review", workflow, "input", project)
    captured = capsys.readouterr()
    assert str(raised_error.value) == COST_STOP_MESSAGE
    assert list_progress_lines(captured.out) == [
        "implement: done",
        "review/spec-review: fail",
        "review/test-review: failure",
        "review: fail",
        "implement: budget",
        "budget at implement · spent Ns · $31.00",
    ]
    assert captured.err == ""
    assert list_budget_events() == []
    assert read_project_state()["visits"] == {
        "implement": 1,
        "spec-review": 1,
        "review": 1,
        "validate-spec-review": 0,
    }


def test_a_visit_budget_transition_to_end_gives_the_outcome_of_the_last_node_run_of_the_branch(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(
        project, "budgeted_review", {"nodes.review.transitions.fail": "END"}
    )
    queue_budgeted_review_responses(
        project, [build_outcome_response("pass")] * 3, [build_outcome_response("pass")]
    )
    run_workflow("budgeted_review", workflow, "input", project)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "implement: done",
        "review/spec-review/validate-spec-review: fail",
        "review/spec-review/validate-spec-review: fail",
        "review/spec-review/validate-spec-review: fail",
        "review/spec-review: pass",
        "review/spec-review: pass",
        "review/spec-review: pass",
        "review/test-review: pass",
        "review: fail",
        "END · spent Ns · $28.00",
    ]
    assert captured.err == ""
    check_handoff = build_check_handoff("validate-spec-review#3")
    assert [event for event in read_journal_events() if event.get("branch") == "spec-review"][
        -2:
    ] == [
        {
            "event": "end",
            "node": "validate-spec-review#3",
            "outcome": "fail",
            "tone": "failure",
            "handoff": check_handoff,
            "target": "spec-review",
            "cost": 0,
            **SPEC_REVIEW_BRANCH,
        },
        build_visit_budget_event("END"),
    ]
    assert find_event(project, "review#1", "end")["handoff"] == (
        f"spec-review: fail\n{check_handoff}\n\ntest-review: pass"
    )


def test_a_branch_that_the_hard_limit_cut_reaches_its_visit_budget_at_the_third_failure_after_the_resume(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(
        project,
        "budgeted_review",
        {"budget": {"cost": 30, "time_hard": 2}, "nodes.review.transitions.fail": "END"},
    )
    queue_budgeted_review_responses(
        project,
        [
            build_outcome_response("pass"),
            build_outcome_response("pass"),
            "SLEEP60",
            build_outcome_response("pass"),
        ],
        [build_outcome_response("pass")],
    )
    with pytest.raises(BudgetStop) as raised_error:
        run_workflow("budgeted_review", workflow, "input", project)
    assert str(raised_error.value) == "node 'review': budget.time_hard of 2 s reached"
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "implement: done",
        "review/spec-review/validate-spec-review: fail",
        "review/spec-review/validate-spec-review: fail",
        "review/spec-review: failure",
        "review/spec-review: pass",
        "review/spec-review: pass",
        "review/test-review: pass",
        "review: failure",
        "review: budget",
        "budget at review · spent Ns · $28.00",
    ]
    assert captured.err == ""
    assert list_budget_events() == []
    assert read_project_state()["visits"] == {
        "implement": 1,
        "spec-review": 2,
        "test-review": 1,
        "validate-spec-review": 2,
    }
    resume_run(project, value_changes=[("add", "budget.time_hard", "1h")])
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "review/spec-review/validate-spec-review: fail",
        "review/spec-review: pass",
        "review: fail",
        "END · spent Ns · $28.00",
    ]
    assert captured.err == ""
    assert list_budget_events() == [build_visit_budget_event("END")]


def test_a_visit_count_that_the_map_node_set_to_zero_reaches_the_visit_budget_at_the_third_node_run_of_the_next_fan_out(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(
        project,
        "budgeted_review",
        {
            "nodes.review.transitions.fail": [
                {
                    "when": "review.visits < 2",
                    "to": "implement",
                    "set": {"validate-spec-review": {"visits": 0}},
                },
                {"to": "END"},
            ]
        },
    )
    queue_agent_responses(project, "implementer", *[build_outcome_response("done")] * 2)
    queue_agent_responses(project, "spec-review", *[build_outcome_response("pass")] * 6)
    queue_agent_responses(project, "test-review", *[build_outcome_response("pass")] * 2)
    run_workflow("budgeted_review", workflow, "input", project)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "implement: done",
        "review/spec-review/validate-spec-review: fail",
        "review/spec-review/validate-spec-review: fail",
        "review/spec-review/validate-spec-review: fail",
        "review/spec-review: pass",
        "review/spec-review: pass",
        "review/spec-review: pass",
        "review/test-review: pass",
        "review: fail",
        "implement: done",
        "review/spec-review/validate-spec-review: fail",
        "review/spec-review/validate-spec-review: fail",
        "review/spec-review/validate-spec-review: fail",
        "review/spec-review: pass",
        "review/spec-review: pass",
        "review/spec-review: pass",
        "review/test-review: pass",
        "review: fail",
        "END · spent Ns",
    ]
    assert captured.err == ""
    events = read_journal_events()
    assert [
        events[index - 1]["node"]
        for index, event in enumerate(events)
        if event["event"] == "budget"
    ] == ["validate-spec-review#3", "validate-spec-review#6"]
    assert list_budget_events() == [build_visit_budget_event("END")] * 2
    assert read_project_state()["node_runs"] == {
        "implement": 2,
        "review": 2,
        "spec-review": 6,
        "test-review": 2,
        "validate-spec-review": 6,
    }


def test_a_visit_budget_transition_in_a_branch_enters_its_target_with_the_handoff_of_the_next_node(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(
        project,
        "budgeted_review",
        {
            "nodes.review.transitions.pass": "END",
            "nodes.validate-spec-review.budget.transitions.visits": "summary",
            "nodes.summary.command": "cp .workgraph/run-state/state.json state-copy.json",
        },
    )
    queue_budgeted_review_responses(
        project, [build_outcome_response("pass")] * 3, [build_outcome_response("pass")]
    )
    run_workflow("budgeted_review", workflow, "input", project)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "implement: done",
        "review/spec-review/summary: pass",
        "review/spec-review/validate-spec-review: fail",
        "review/spec-review/validate-spec-review: fail",
        "review/spec-review/validate-spec-review: fail",
        "review/spec-review: pass",
        "review/spec-review: pass",
        "review/spec-review: pass",
        "review/test-review: pass",
        "review: pass",
        "END · spent Ns · $28.00",
    ]
    assert captured.err == ""
    check_handoff = build_check_handoff("validate-spec-review#3")
    assert list_budget_events() == [build_visit_budget_event("summary")]
    assert find_event(project, "summary#1", "start")["handoff"] == {
        "source": "validate-spec-review",
        "text": check_handoff,
    }
    assert "continue" not in json.loads((project / "state-copy.json").read_text())
    assert find_event(project, "review#1", "end")["handoff"] == (
        f"spec-review: pass\n{check_handoff}\n\ntest-review: pass"
    )


def test_a_limit_stops_the_branch_after_the_node_run_of_the_target_of_its_budget_transition(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(
        project,
        "budgeted_review",
        {
            "nodes.review.transitions.pass": "END",
            "nodes.validate-spec-review.budget.transitions.visits": "summary",
            "nodes.summary": {
                "agent": "summary",
                "outcomes": ["pass", "fail"],
                "transitions": {"pass": "spec-review", "fail": "END"},
            },
        },
    )
    queue_budgeted_review_responses(
        project, [build_outcome_response("pass")] * 3, [build_outcome_response("pass")]
    )
    queue_agent_responses(project, "summary", build_outcome_response("pass", cost=3))
    with pytest.raises(BudgetStop) as raised_error:
        run_workflow("budgeted_review", workflow, "input", project)
    assert str(raised_error.value) == COST_STOP_MESSAGE
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "implement: done",
        "review/spec-review/summary: pass",
        "review/spec-review/validate-spec-review: fail",
        "review/spec-review/validate-spec-review: fail",
        "review/spec-review/validate-spec-review: fail",
        "review/spec-review: pass",
        "review/spec-review: pass",
        "review/spec-review: pass",
        "review/test-review: pass",
        "review: failure",
        "review: budget",
        "budget at review · spent Ns · $31.00",
    ]
    assert captured.err == ""
    assert list_budget_events() == [
        build_visit_budget_event("summary"),
        build_branch_budget_event("summary", "budget.cost", "review", "spec-review"),
    ]
    assert read_project_state()["node_runs"]["spec-review"] == 3  # type: ignore[index]


def test_a_visit_budget_transition_in_a_branch_journals_the_values_that_it_changes(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(
        project,
        "budgeted_review",
        {
            "nodes.review.transitions.fail": "END",
            "nodes.validate-spec-review.budget.transitions.visits": [
                {"to": "END", "set": {"validate-spec-review": {"visits": 0}}}
            ],
        },
    )
    queue_budgeted_review_responses(
        project, [build_outcome_response("pass")] * 3, [build_outcome_response("pass")]
    )
    run_workflow("budgeted_review", workflow, "input", project)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "implement: done",
        "review/spec-review/validate-spec-review: fail",
        "review/spec-review/validate-spec-review: fail",
        "review/spec-review/validate-spec-review: fail",
        "review/spec-review: pass",
        "review/spec-review: pass",
        "review/spec-review: pass",
        "review/test-review: pass",
        "review: fail",
        "END · spent Ns · $28.00",
    ]
    assert captured.err == ""
    assert list_budget_events() == [
        build_visit_budget_event("END", changed_values={"validate-spec-review.visits": 0})
    ]
    assert read_project_state()["visits"] == {
        "implement": 1,
        "spec-review": 3,
        "test-review": 1,
        "validate-spec-review": 0,
        "review": 1,
    }


def test_a_visit_budget_transition_acts_in_a_branch_past_the_cost_limit_while_the_run_state_holds_continue(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(
        project,
        "budgeted_review",
        {
            "budget": {"cost": 30, "transitions": {"cost": "review"}},
            "nodes.review.transitions.pass": "END",
            "nodes.review.transitions.fail": "END",
        },
    )
    queue_budgeted_review_responses(
        project,
        [
            build_outcome_response("pass", cost=3),
            build_outcome_response("pass"),
            build_outcome_response("pass"),
        ],
        [build_outcome_response("pass")],
    )
    run_workflow("budgeted_review", workflow, "input", project)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "implement: done",
        "review/spec-review: pass",
        "review/test-review: pass",
        "review: failure",
        "review/spec-review/validate-spec-review: fail",
        "review/spec-review/validate-spec-review: fail",
        "review/spec-review/validate-spec-review: fail",
        "review/spec-review: pass",
        "review/spec-review: pass",
        "review: fail",
        "END · spent Ns · $31.00",
    ]
    assert captured.err == ""
    assert list_budget_events() == [
        build_branch_budget_event("spec-review", "budget.cost", "review", "spec-review"),
        {"event": "budget", "node": "review", "budget": "budget.cost", "target": "review"},
        build_visit_budget_event("END"),
    ]


def list_started_node_runs_after_the_budget_event_of_review() -> list[object]:
    """Return the node runs that start after the budget event of the map node."""
    events = read_journal_events()
    budget_index = next(
        index
        for index, event in enumerate(events)
        if event["event"] == "budget" and event["node"] == "review"
    )
    return [event["node"] for event in events[budget_index:] if event["event"] == "start"]


def read_branch_entries() -> dict[str, Any]:
    """Return the branch entries of the fan-out of review in the run state."""
    fan_outs = cast(dict[str, Any], read_project_state()["fan_out"])
    return cast(dict[str, Any], fan_outs["review"]["branches"])


def build_waiting_entry(node_name: str, awaited_visit_budget: str) -> dict[str, object]:
    """Return the entry of a branch that waits for the visit budget before it runs the node."""
    return build_branch_entry(
        node_name,
        handoff=IMPLEMENT_HANDOFF,
        dropped_instruction=True,
        awaited_visit_budget=awaited_visit_budget,
    )


def write_waiting_run(
    project: Path,
    branch_entries: dict[str, object],
    stop_reason: str | None = "budget",
    node_name: str = "review",
    **state_fields: object,
) -> None:
    """Write an earlier run of budgeted_review whose fan-out of review holds the branch entries."""
    write_previous_run(
        project,
        "budgeted_review",
        node_name,
        stop_reason,
        **{
            "handoff": IMPLEMENT_HANDOFF,
            "visits": {
                "implement": 1,
                "spec-review": 3,
                "validate-spec-review": 3,
                "test-review": 2,
            },
            "budget": {"cost": 30},
            "visit_budgets": {"validate-spec-review": 3, "test-review": 2},
            "fan_out": {"review": {"store": {}, "branches": branch_entries}},
            **state_fields,
        },
    )


def read_state_and_journal(project: Path) -> tuple[bytes, bytes]:
    """Read the bytes of the state file and of the journal of the project."""
    journal_path = find_run_record(project) / "journal.jsonl"
    return (project / STATE_FILE).read_bytes(), journal_path.read_bytes()


def test_a_reached_visit_budget_stops_a_branch_and_a_resume_with_an_add_starts_only_that_branch(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(
        project,
        "budgeted_review",
        {**WITHOUT_CHECK_BUDGET_TRANSITION, "nodes.validate-spec-review.command": "test -f fixed"},
    )
    queue_budgeted_review_responses(
        project, [build_outcome_response("pass")] * 4, [build_outcome_response("pass")]
    )
    with pytest.raises(BudgetStop) as raised_error:
        run_workflow("budgeted_review", workflow, "input", project)
    captured = capsys.readouterr()
    assert str(raised_error.value) == CHECK_STOP_MESSAGE
    assert list_progress_lines(captured.out) == [
        "implement: done",
        "review/spec-review/validate-spec-review: fail",
        "review/spec-review/validate-spec-review: fail",
        "review/spec-review/validate-spec-review: fail",
        "review/spec-review: pass",
        "review/spec-review: pass",
        "review/spec-review: pass",
        "review/test-review: pass",
        "review: failure",
        "review: budget",
        "budget at review · spent Ns · $28.00",
    ]
    assert captured.err == ""
    assert list_budget_events() == [
        build_branch_budget_event("validate-spec-review", CHECK_BUDGET, "review", "spec-review")
    ]
    check_handoff = build_command_handoff("test -f fixed", 1, "fail", "validate-spec-review#3")
    assert read_branch_entries() == {
        "spec-review": {
            "node": "spec-review",
            "handoff": ["validate-spec-review", check_handoff],
            "dropped_instruction": True,
            "awaited_visit_budget": CHECK_BUDGET,
        },
        "test-review": TEST_REVIEW_ENDED,
    }
    assert read_project_state()["reached_budget"] == CHECK_BUDGET
    (project / "fixed").touch()
    resume_run(project, value_changes=[("add", CHECK_BUDGET, "2")])
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "review/spec-review/validate-spec-review: pass",
        "review/spec-review: pass",
        "review: pass",
        "summary: pass",
        "END · spent Ns · $28.00",
    ]
    assert captured.err == ""
    started_handoffs = list_start_handoffs_after_the_resume(project)
    assert list(started_handoffs) == [
        "review#2",
        "spec-review#4",
        "validate-spec-review#4",
        "summary#1",
    ]
    assert started_handoffs["spec-review#4"] == {
        "source": "validate-spec-review",
        "text": check_handoff,
    }


def test_two_branches_at_their_visit_budgets_give_one_budget_stop_with_one_line_per_branch(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(project, "budgeted_review", TWO_VISIT_BUDGETS)
    queue_budgeted_review_responses(
        project, [build_outcome_response("pass")] * 3, [build_outcome_response("fail")] * 2
    )
    with pytest.raises(BudgetStop) as raised_error:
        run_workflow("budgeted_review", workflow, "input", project)
    captured = capsys.readouterr()
    message = f"{CHECK_STOP_MESSAGE}\n{TEST_REVIEW_STOP_MESSAGE}"
    assert str(raised_error.value) == message
    assert list_progress_lines(captured.out) == [
        "implement: done",
        "review/spec-review/validate-spec-review: fail",
        "review/spec-review/validate-spec-review: fail",
        "review/spec-review/validate-spec-review: fail",
        "review/spec-review: pass",
        "review/spec-review: pass",
        "review/spec-review: pass",
        "review/test-review: fail",
        "review/test-review: fail",
        "review: failure",
        "review: budget",
        "budget at review · spent Ns · $28.00",
    ]
    assert captured.err == ""
    assert sorted(list_budget_events(), key=lambda event: str(event["branch"])) == [
        build_branch_budget_event("validate-spec-review", CHECK_BUDGET, "review", "spec-review"),
        build_branch_budget_event(
            "test-review", "test-review.budget.visits", "review", "test-review"
        ),
    ]
    assert find_event(project, "review#1", "end")["failure"] == message
    assert read_journal_events()[-1] == build_stop_event(
        "budget", "review", spent_cost=28, message=message
    )
    state = read_project_state()
    assert (state["reason"], state["reached_budget"]) == (message, CHECK_BUDGET)


def test_a_branch_that_waits_starts_no_node_run_after_continue(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(
        project,
        "budgeted_review",
        {
            **SUMMARY_TAKES_THE_COST_LIMIT,
            "nodes.summary.transitions.pass": ADD_TEN_USD_AND_CONTINUE,
            "nodes.test-review": TEST_REVIEW_UNTIL_PASS,
        },
    )
    queue_budgeted_review_responses(
        project,
        [build_outcome_response("pass")] * 3,
        [
            build_response_after_the_budget_event(
                "validate-spec-review", build_outcome_response("fail", cost=3)
            ),
            build_outcome_response("pass"),
        ],
    )
    with pytest.raises(BudgetStop) as raised_error:
        run_workflow("budgeted_review", workflow, "input", project)
    captured = capsys.readouterr()
    assert str(raised_error.value) == CHECK_STOP_MESSAGE
    assert list_progress_lines(captured.out) == [
        "implement: done",
        "review/spec-review/validate-spec-review: fail",
        "review/spec-review/validate-spec-review: fail",
        "review/spec-review/validate-spec-review: fail",
        "review/spec-review: pass",
        "review/spec-review: pass",
        "review/spec-review: pass",
        "review/test-review: fail",
        "review: failure",
        "summary: pass",
        "review/test-review: pass",
        "review: failure",
        "review: budget",
        "budget at review · spent Ns · $31.00",
    ]
    assert captured.err == ""
    assert list_budget_events() == [
        build_branch_budget_event("validate-spec-review", CHECK_BUDGET, "review", "spec-review"),
        build_branch_budget_event("test-review", "budget.cost", "review", "test-review"),
        {"event": "budget", "node": "review", "budget": "budget.cost", "target": "summary"},
    ]
    assert list_started_node_runs_after_the_budget_event_of_review() == [
        "summary#1",
        "review#2",
        "test-review#2",
    ]


def test_a_node_run_at_the_cost_limit_and_at_its_visit_budget_journals_the_cost_limit_and_a_resume_needs_both_raises(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    spec_review_with_one_visit = {
        "agent": "spec-review",
        "outcomes": ["pass", "fail"],
        "transitions": {"pass": "validate-spec-review", "fail": "END"},
        "budget": {"visits": 1},
    }
    workflow = write_and_load_workflow(
        project,
        "budgeted_review",
        {
            "nodes.spec-review": spec_review_with_one_visit,
            "nodes.validate-spec-review.command": "true",
        },
    )
    queue_budgeted_review_responses(
        project, [build_outcome_response("pass", cost=3)], [build_outcome_response("pass")]
    )
    with pytest.raises(BudgetStop) as raised_error:
        run_workflow("budgeted_review", workflow, "input", project)
    assert str(raised_error.value) == COST_STOP_MESSAGE
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "implement: done",
        "review/spec-review: pass",
        "review/test-review: pass",
        "review: failure",
        "review: budget",
        "budget at review · spent Ns · $31.00",
    ]
    assert captured.err == ""
    assert list_budget_events() == [
        build_branch_budget_event("spec-review", "budget.cost", "review", "spec-review")
    ]
    assert read_branch_entries()["spec-review"]["awaited_visit_budget"] == (
        "spec-review.budget.visits"
    )
    with pytest.raises(DecisionError) as refusal:
        resume_run(project, value_changes=[("add", "budget.cost", "10")])
    assert str(refusal.value) == (
        "the visit count of node 'spec-review' is at or past its visit budget of 1;"
        " pass --add spec-review.budget.visits=<count>"
        " or --set spec-review.visits=<count> to resume"
    )
    assert capsys.readouterr() == ("", "")
    resume_run(
        project,
        value_changes=[("add", "budget.cost", "10"), ("add", "spec-review.budget.visits", "1")],
    )
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "review/spec-review/validate-spec-review: pass",
        "review: pass",
        "summary: pass",
        "END · spent Ns · $31.00",
    ]
    assert captured.err == ""


def test_a_node_run_at_the_cost_limit_and_at_a_visit_budget_with_a_budget_transition_stops_its_branch_at_the_cost_limit(  # noqa: E501
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    spec_review_with_a_visit_budget_transition = {
        "agent": "spec-review",
        "outcomes": ["pass", "fail"],
        "transitions": {"pass": "validate-spec-review", "fail": "END"},
        "budget": {"visits": 1, "transitions": {"visits": "END"}},
    }
    workflow = write_and_load_workflow(
        project,
        "budgeted_review",
        {"nodes.spec-review": spec_review_with_a_visit_budget_transition},
    )
    queue_budgeted_review_responses(
        project, [build_outcome_response("pass", cost=3)], [build_outcome_response("pass")]
    )
    with pytest.raises(BudgetStop) as raised_error:
        run_workflow("budgeted_review", workflow, "input", project)
    assert str(raised_error.value) == COST_STOP_MESSAGE
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "implement: done",
        "review/spec-review: pass",
        "review/test-review: pass",
        "review: failure",
        "review: budget",
        "budget at review · spent Ns · $31.00",
    ]
    assert captured.err == ""
    assert list_budget_events() == [
        build_branch_budget_event("spec-review", "budget.cost", "review", "spec-review")
    ]
    spec_review_entry = read_branch_entries()["spec-review"]
    assert spec_review_entry["node"] == "validate-spec-review"
    assert "awaited_visit_budget" not in spec_review_entry


def test_a_target_that_chooses_continue_at_a_reached_limit_enters_the_map_node_when_every_branch_left_waits(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(
        project,
        "budgeted_review",
        {**SUMMARY_TAKES_THE_COST_LIMIT, "nodes.summary.transitions.pass": "CONTINUE"},
    )
    queue_budgeted_review_responses(
        project,
        [build_outcome_response("pass")] * 3,
        [
            build_response_after_the_budget_event(
                "validate-spec-review", build_outcome_response("pass", cost=3)
            )
        ],
    )
    with pytest.raises(BudgetStop) as raised_error:
        run_workflow("budgeted_review", workflow, "input", project)
    assert str(raised_error.value) == CHECK_STOP_MESSAGE
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "implement: done",
        "review/spec-review/validate-spec-review: fail",
        "review/spec-review/validate-spec-review: fail",
        "review/spec-review/validate-spec-review: fail",
        "review/spec-review: pass",
        "review/spec-review: pass",
        "review/spec-review: pass",
        "review/test-review: pass",
        "review: failure",
        "summary: pass",
        "review: failure",
        "review: budget",
        "budget at review · spent Ns · $31.00",
    ]
    assert captured.err == ""
    assert list_budget_events() == [
        build_branch_budget_event("validate-spec-review", CHECK_BUDGET, "review", "spec-review"),
        {"event": "budget", "node": "review", "budget": "budget.cost", "target": "summary"},
    ]
    assert list_started_node_runs_after_the_budget_event_of_review() == ["summary#1", "review#2"]
    assert find_event(project, "review#2", "end")["cost"] == 0
    assert read_project_state()["reached_budget"] == CHECK_BUDGET


def test_the_visit_budget_of_a_target_that_chooses_continue_acts_when_every_branch_left_waits(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    summary_with_one_visit = {
        "command": "true",
        "outcomes": [{"name": "pass", "exit": 0}, {"name": "fail", "exit": "catchall"}],
        "transitions": {"pass": "CONTINUE", "fail": "END"},
        "budget": {"visits": 1},
    }
    workflow = write_and_load_workflow(
        project,
        "budgeted_review",
        {**SUMMARY_TAKES_THE_COST_LIMIT, "nodes.summary": summary_with_one_visit},
    )
    queue_budgeted_review_responses(
        project,
        [build_outcome_response("pass")] * 3,
        [
            build_response_after_the_budget_event(
                "validate-spec-review", build_outcome_response("pass", cost=3)
            )
        ],
    )
    with pytest.raises(BudgetStop) as raised_error:
        run_workflow("budgeted_review", workflow, "input", project)
    assert str(raised_error.value) == "node 'summary': summary.budget.visits of 1 reached"
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "implement: done",
        "review/spec-review/validate-spec-review: fail",
        "review/spec-review/validate-spec-review: fail",
        "review/spec-review/validate-spec-review: fail",
        "review/spec-review: pass",
        "review/spec-review: pass",
        "review/spec-review: pass",
        "review/test-review: pass",
        "review: failure",
        "summary: pass",
        "review: budget",
        "budget at review · spent Ns · $31.00",
    ]
    assert captured.err == ""
    assert list_started_node_runs_after_the_budget_event_of_review() == ["summary#1"]
    state = read_project_state()
    assert (state["node"], state["reached_budget"]) == ("review", "summary.budget.visits")
    assert read_branch_entries()["spec-review"]["awaited_visit_budget"] == CHECK_BUDGET


def test_a_visit_budget_that_stops_a_branch_past_the_cost_limit_gives_the_budget_stop_of_the_cost_limit_while_the_run_state_holds_continue(  # noqa: E501
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(
        project,
        "budgeted_review",
        {
            **WITHOUT_CHECK_BUDGET_TRANSITION,
            "budget": {"cost": 30, "transitions": {"cost": "review"}},
            "nodes.review.transitions.pass": "END",
            "nodes.review.transitions.fail": "END",
        },
    )
    queue_budgeted_review_responses(
        project,
        [
            build_outcome_response("pass", cost=3),
            build_outcome_response("pass"),
            build_outcome_response("pass"),
        ],
        [build_outcome_response("pass")],
    )
    with pytest.raises(BudgetStop) as raised_error:
        run_workflow("budgeted_review", workflow, "input", project)
    assert str(raised_error.value) == COST_STOP_MESSAGE
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "implement: done",
        "review/spec-review: pass",
        "review/test-review: pass",
        "review: failure",
        "review/spec-review/validate-spec-review: fail",
        "review/spec-review/validate-spec-review: fail",
        "review/spec-review/validate-spec-review: fail",
        "review/spec-review: pass",
        "review/spec-review: pass",
        "review: failure",
        "review: budget",
        "budget at review · spent Ns · $31.00",
    ]
    assert captured.err == ""
    assert list_budget_events() == [
        build_branch_budget_event("spec-review", "budget.cost", "review", "spec-review"),
        {"event": "budget", "node": "review", "budget": "budget.cost", "target": "review"},
        build_branch_budget_event("validate-spec-review", CHECK_BUDGET, "review", "spec-review"),
    ]
    state = read_project_state()
    assert state["reached_budget"] == "budget.cost"
    assert cast(dict[str, object], state["continue"])["node"] == "review"
    assert read_branch_entries()["spec-review"]["awaited_visit_budget"] == CHECK_BUDGET


def test_a_target_that_sets_the_visit_count_to_zero_lets_the_branch_that_waited_go_on(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(
        project,
        "budgeted_review",
        {
            **SUMMARY_TAKES_THE_COST_LIMIT,
            "nodes.validate-spec-review.command": "test -f fixed",
            "nodes.summary.command": "touch fixed",
            "nodes.summary.transitions.pass": [
                {
                    "to": "CONTINUE",
                    "add": {"budget": {"cost": 10}},
                    "set": {"validate-spec-review": {"visits": 0}},
                }
            ],
        },
    )
    queue_budgeted_review_responses(
        project,
        [build_outcome_response("pass")] * 4,
        [
            build_response_after_the_budget_event(
                "validate-spec-review", build_outcome_response("pass", cost=3)
            )
        ],
    )
    run_workflow("budgeted_review", workflow, "input", project)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "implement: done",
        "review/spec-review/validate-spec-review: fail",
        "review/spec-review/validate-spec-review: fail",
        "review/spec-review/validate-spec-review: fail",
        "review/spec-review: pass",
        "review/spec-review: pass",
        "review/spec-review: pass",
        "review/test-review: pass",
        "review: failure",
        "summary: pass",
        "review/spec-review/validate-spec-review: pass",
        "review/spec-review: pass",
        "review: pass",
        "END · spent Ns · $31.00",
    ]
    assert captured.err == ""


def test_the_run_state_holds_the_awaited_visit_budget_while_another_branch_runs(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(project, "budgeted_review", WITHOUT_CHECK_BUDGET_TRANSITION)
    queue_budgeted_review_responses(
        project,
        [build_outcome_response("pass")] * 3,
        [
            build_response_after_the_budget_event(
                "validate-spec-review",
                build_outcome_response("pass"),
                f"cp {STATE_FILE} state-copy.json",
            )
        ],
    )
    with pytest.raises(BudgetStop) as raised_error:
        run_workflow("budgeted_review", workflow, "input", project)
    assert str(raised_error.value) == CHECK_STOP_MESSAGE
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "implement: done",
        "review/spec-review/validate-spec-review: fail",
        "review/spec-review/validate-spec-review: fail",
        "review/spec-review/validate-spec-review: fail",
        "review/spec-review: pass",
        "review/spec-review: pass",
        "review/spec-review: pass",
        "review/test-review: pass",
        "review: failure",
        "review: budget",
        "budget at review · spent Ns · $28.00",
    ]
    assert captured.err == ""
    copied_state = json.loads((project / "state-copy.json").read_text())
    branch_entries = copied_state["fan_out"]["review"]["branches"]
    assert branch_entries["spec-review"]["awaited_visit_budget"] == CHECK_BUDGET
    assert branch_entries["test-review"]["node"] == "test-review"


@pytest.mark.parametrize(
    ("value_changes", "refusals"),
    [
        pytest.param([], [CHECK_REFUSAL, TEST_REVIEW_REFUSAL], id="no-raise"),
        pytest.param(
            [("add", CHECK_BUDGET, "2")], [TEST_REVIEW_REFUSAL], id="raise-of-one-visit-budget"
        ),
    ],
)
def test_resume_refuses_with_one_line_per_branch_that_waits_in_map_order_and_changes_nothing(
    project: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    value_changes: list[tuple[str, str, str]],
    refusals: list[str],
) -> None:
    write_and_load_workflow(project, "budgeted_review", TWO_VISIT_BUDGETS)
    write_waiting_run(
        project,
        {
            "test-review": build_waiting_entry("test-review", "test-review.budget.visits"),
            "spec-review": build_waiting_entry("spec-review", CHECK_BUDGET),
        },
        reached_budget=CHECK_BUDGET,
    )
    state_and_journal = read_state_and_journal(project)
    with pytest.raises(DecisionError) as refusal:
        resume_run(project, value_changes=value_changes)
    assert str(refusal.value) == "\n".join(refusals)
    assert capsys.readouterr() == ("", "")
    assert read_state_and_journal(project) == state_and_journal


def test_a_resume_with_a_raise_of_each_awaited_visit_budget_starts_both_branches(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_and_load_workflow(
        project,
        "budgeted_review",
        {**TWO_VISIT_BUDGETS, "nodes.validate-spec-review.command": "true"},
    )
    write_waiting_run(
        project,
        {
            "spec-review": build_waiting_entry("spec-review", CHECK_BUDGET),
            "test-review": build_waiting_entry("test-review", "test-review.budget.visits"),
        },
        reached_budget=CHECK_BUDGET,
    )
    queue_agent_responses(project, "spec-review", build_outcome_response("pass"))
    queue_agent_responses(project, "test-review", build_outcome_response("pass"))
    resume_run(
        project,
        value_changes=[("add", CHECK_BUDGET, "2"), ("add", "test-review.budget.visits", "2")],
    )
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "review/spec-review/validate-spec-review: pass",
        "review/spec-review: pass",
        "review/test-review: pass",
        "review: pass",
        "summary: pass",
        "END · spent Ns",
    ]
    assert captured.err == ""


@pytest.mark.parametrize(
    "stop_reason",
    [pytest.param("interrupted", id="interrupt"), pytest.param(None, id="sigkill")],
)
def test_resume_refuses_while_a_branch_waits_after_a_cut_of_another_branch(
    project: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    stop_reason: str | None,
) -> None:
    write_and_load_workflow(
        project,
        "budgeted_review",
        {**WITHOUT_CHECK_BUDGET_TRANSITION, "nodes.validate-spec-review.command": "true"},
    )
    write_waiting_run(
        project,
        {
            "spec-review": build_waiting_entry("spec-review", CHECK_BUDGET),
            "test-review": {
                "node": "test-review",
                "handoff": IMPLEMENT_HANDOFF,
                "dropped_instruction": False,
            },
        },
        stop_reason,
    )
    state_and_journal = read_state_and_journal(project)
    with pytest.raises(DecisionError) as refusal:
        resume_run(project)
    assert str(refusal.value) == CHECK_REFUSAL
    assert read_state_and_journal(project) == state_and_journal
    queue_agent_responses(project, "spec-review", build_outcome_response("pass"))
    queue_agent_responses(project, "test-review", build_outcome_response("pass"))
    resume_run(project, value_changes=[("add", CHECK_BUDGET, "2")])
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "review/spec-review/validate-spec-review: pass",
        "review/spec-review: pass",
        "review/test-review: pass",
        "review: pass",
        "summary: pass",
        "END · spent Ns",
    ]
    assert captured.err == ""


@pytest.mark.parametrize(
    ("budget_target", "stop_reason", "resume_options"),
    [
        pytest.param(
            {
                "gate": "Add 10 USD?",
                "transitions": {"accept": ADD_TEN_USD_AND_CONTINUE, "reject": "END"},
            },
            "gate",
            {"decision": "accept"},
            id="decision",
        ),
        pytest.param(
            {
                "agent": "summary",
                "outcomes": ["accept"],
                "transitions": {"accept": ADD_TEN_USD_AND_CONTINUE},
            },
            "failure",
            {"outcome": "accept"},
            id="outcome",
        ),
    ],
)
def test_a_resume_to_continue_is_refused_while_a_branch_waits_and_accepted_with_a_raise(
    project: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    budget_target: dict[str, object],
    stop_reason: str,
    resume_options: dict[str, Any],
) -> None:
    write_and_load_workflow(
        project,
        "budgeted_review",
        {
            **WITHOUT_CHECK_BUDGET_TRANSITION,
            "budget": {"cost": 30, "transitions": {"cost": "summary"}},
            "nodes.review.transitions.pass": "END",
            "nodes.validate-spec-review.command": "true",
            "nodes.summary": budget_target,
        },
    )
    write_waiting_run(
        project,
        {
            "spec-review": build_waiting_entry("spec-review", CHECK_BUDGET),
            "test-review": TEST_REVIEW_ENDED,
        },
        stop_reason,
        "summary",
        spent_cost=31,
        **{"continue": {"node": "review", "handoff": IMPLEMENT_HANDOFF}},
    )
    state_and_journal = read_state_and_journal(project)
    with pytest.raises(DecisionError) as refusal:
        resume_run(project, **resume_options)
    assert str(refusal.value) == CHECK_REFUSAL
    assert read_state_and_journal(project) == state_and_journal
    queue_agent_responses(project, "spec-review", build_outcome_response("pass"))
    resume_run(project, value_changes=[("add", CHECK_BUDGET, "2")], **resume_options)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "summary: accept",
        "review/spec-review/validate-spec-review: pass",
        "review/spec-review: pass",
        "review: pass",
        "END · spent Ns · $31.00",
    ]
    assert captured.err == ""


def test_a_resume_gives_no_line_for_a_waiting_branch_that_left_map(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_and_load_workflow(
        project,
        "budgeted_review",
        {**WITHOUT_CHECK_BUDGET_TRANSITION, "nodes.review.map": ["test-review"]},
    )
    write_waiting_run(
        project,
        {
            "spec-review": build_waiting_entry("spec-review", CHECK_BUDGET),
            "test-review": TEST_REVIEW_ENDED,
        },
        reached_budget=CHECK_BUDGET,
    )
    resume_run(project)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "review: pass",
        "summary: pass",
        "END · spent Ns",
    ]
    assert captured.err == ""


def test_a_branch_that_lost_its_next_node_waits_for_its_visit_budget_after_continue(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_and_load_workflow(
        project,
        "budgeted_review",
        {**SUMMARY_TAKES_THE_COST_LIMIT, "nodes.summary.transitions.pass": "CONTINUE"},
    )
    write_waiting_run(
        project,
        {
            "spec-review": build_waiting_entry("ghost", CHECK_BUDGET),
            "test-review": {
                "node": "test-review",
                "handoff": IMPLEMENT_HANDOFF,
                "dropped_instruction": False,
            },
        },
        "interrupted",
        "summary",
        **{"continue": {"node": "review", "handoff": IMPLEMENT_HANDOFF}},
    )
    queue_agent_responses(project, "test-review", build_outcome_response("pass"))
    with pytest.raises(BudgetStop) as raised_error:
        resume_run(project)
    assert str(raised_error.value) == CHECK_STOP_MESSAGE
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "summary: pass",
        "review/test-review: pass",
        "review: failure",
        "review: budget",
        "budget at review · spent Ns",
    ]
    assert captured.err == ""
    assert list(list_start_handoffs_after_the_resume(project)) == [
        "summary#1",
        "review#1",
        "test-review#1",
    ]
    assert read_branch_entries()["spec-review"] == build_waiting_entry("spec-review", CHECK_BUDGET)


def test_a_branch_does_not_wait_for_a_visit_budget_that_the_workflow_file_no_longer_declares(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_and_load_workflow(
        project,
        "budgeted_review",
        {"nodes.validate-spec-review.budget": None, "nodes.validate-spec-review.command": "true"},
    )
    write_waiting_run(
        project,
        {
            "spec-review": build_waiting_entry("spec-review", CHECK_BUDGET),
            "test-review": TEST_REVIEW_ENDED,
        },
        reached_budget=CHECK_BUDGET,
    )
    queue_agent_responses(project, "spec-review", build_outcome_response("pass"))
    resume_run(project)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "review/spec-review/validate-spec-review: pass",
        "review/spec-review: pass",
        "review: pass",
        "summary: pass",
        "END · spent Ns",
    ]
    assert captured.err == ""


@pytest.mark.parametrize(
    ("overrides", "test_review_entry", "state_fields", "refusals"),
    [
        pytest.param(
            {**WITHOUT_CHECK_BUDGET_TRANSITION, "budget": {"cost": 30, "time_hard": 2}},
            {"node": "test-review", "handoff": IMPLEMENT_HANDOFF, "dropped_instruction": False},
            {
                "reached_budget": "budget.time_hard",
                "budget": {"cost": 30, "time_hard": 2},
                "spent_time": 2,
            },
            [
                "the run is at or past its hard time limit of 2 s;"
                " pass --add budget.time_hard=<duration> to resume",
                CHECK_REFUSAL,
            ],
            id="hard-limit-kill",
        ),
        pytest.param(
            TWO_VISIT_BUDGETS,
            build_waiting_entry("test-review", "test-review.budget.visits"),
            {"reached_budget": "budget.cost", "spent_cost": 31},
            [
                "the run is at or past its cost limit of 30 USD; pass --add budget.cost=<usd>"
                " to resume",
                CHECK_REFUSAL,
                TEST_REVIEW_REFUSAL,
            ],
            id="cost-limit-with-two-branches",
        ),
    ],
)
def test_resume_refuses_at_a_reached_limit_with_its_line_before_the_lines_of_the_branches_that_wait(
    project: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    overrides: dict[str, object],
    test_review_entry: dict[str, object],
    state_fields: dict[str, Any],
    refusals: list[str],
) -> None:
    write_and_load_workflow(project, "budgeted_review", overrides)
    write_waiting_run(
        project,
        {
            "spec-review": build_waiting_entry("spec-review", CHECK_BUDGET),
            "test-review": test_review_entry,
        },
        **state_fields,
    )
    state_and_journal = read_state_and_journal(project)
    with pytest.raises(DecisionError) as refusal:
        resume_run(project)
    assert str(refusal.value) == "\n".join(refusals)
    assert capsys.readouterr() == ("", "")
    assert read_state_and_journal(project) == state_and_journal


def test_a_target_that_chooses_continue_gives_the_budget_stop_of_the_limit_while_a_branch_has_a_next_node(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(
        project,
        "budgeted_review",
        {
            **SUMMARY_TAKES_THE_COST_LIMIT,
            "nodes.summary.transitions.pass": "CONTINUE",
            "nodes.test-review": TEST_REVIEW_UNTIL_PASS,
        },
    )
    queue_budgeted_review_responses(
        project,
        [build_outcome_response("pass")] * 3,
        [
            build_response_after_the_budget_event(
                "validate-spec-review", build_outcome_response("fail", cost=3)
            ),
            build_outcome_response("pass"),
        ],
    )
    with pytest.raises(BudgetStop) as raised_error:
        run_workflow("budgeted_review", workflow, "input", project)
    captured = capsys.readouterr()
    assert str(raised_error.value) == "node 'summary': budget.cost of 30 USD reached"
    assert list_progress_lines(captured.out) == [
        "implement: done",
        "review/spec-review/validate-spec-review: fail",
        "review/spec-review/validate-spec-review: fail",
        "review/spec-review/validate-spec-review: fail",
        "review/spec-review: pass",
        "review/spec-review: pass",
        "review/spec-review: pass",
        "review/test-review: fail",
        "review: failure",
        "summary: pass",
        "review: budget",
        "budget at review · spent Ns · $31.00",
    ]
    assert captured.err == ""
    assert list_budget_events() == [
        build_branch_budget_event("validate-spec-review", CHECK_BUDGET, "review", "spec-review"),
        build_branch_budget_event("test-review", "budget.cost", "review", "test-review"),
        {"event": "budget", "node": "review", "budget": "budget.cost", "target": "summary"},
    ]
    assert list_started_node_runs_after_the_budget_event_of_review() == ["summary#1"]
    state = read_project_state()
    assert (state["node"], state["reached_budget"]) == ("review", "budget.cost")


def test_a_limit_that_stops_a_branch_beside_a_failed_branch_stops_the_run_and_a_resume_starts_both(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(
        project, "budgeted_review", {"nodes.validate-spec-review.command": "true"}
    )
    queue_budgeted_review_responses(
        project,
        [build_outcome_response("pass", cost=3)],
        [json.dumps({"type": "result", "is_error": True}), build_outcome_response("pass")],
    )
    with pytest.raises(BudgetStop) as raised_error:
        run_workflow("budgeted_review", workflow, "input", project)
    captured = capsys.readouterr()
    assert str(raised_error.value) == COST_STOP_MESSAGE
    assert list_progress_lines(captured.out) == [
        "implement: done",
        "review/spec-review: pass",
        "review/test-review: failure",
        "review: failure",
        "review: budget",
        "budget at review · spent Ns · $31.00",
    ]
    assert captured.err == ""
    resume_run(project, value_changes=[("add", "budget.cost", "10")])
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "review/spec-review/validate-spec-review: pass",
        "review/test-review: pass",
        "review: pass",
        "summary: pass",
        "END · spent Ns · $31.00",
    ]
    assert captured.err == ""
    assert list_start_handoffs_after_the_resume(project) == {
        "review#2": None,
        "validate-spec-review#1": None,
        "test-review#2": None,
        "summary#1": {"source": "review", "text": "spec-review: pass\n\ntest-review: pass"},
    }


def test_a_when_of_a_budget_transition_in_a_branch_reads_the_spent_time_at_the_end_of_the_node_run(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(
        project,
        "budgeted_review",
        {
            "nodes.review.transitions.pass": "END",
            "nodes.validate-spec-review.command": shlex.join(["sh", "-c", "sleep 0.4; exit 1"]),
            "nodes.validate-spec-review.budget.transitions.visits": [
                {"when": "spent_time > 1", "to": "summary"},
                {"to": "END"},
            ],
        },
    )
    queue_budgeted_review_responses(
        project, [build_outcome_response("pass")] * 3, [build_outcome_response("pass")]
    )
    run_workflow("budgeted_review", workflow, "input", project)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "implement: done",
        "review/spec-review/summary: pass",
        "review/spec-review/validate-spec-review: fail",
        "review/spec-review/validate-spec-review: fail",
        "review/spec-review/validate-spec-review: fail",
        "review/spec-review: pass",
        "review/spec-review: pass",
        "review/spec-review: pass",
        "review/test-review: pass",
        "review: pass",
        "END · spent Ns · $28.00",
    ]
    assert captured.err == ""
    assert list_budget_events() == [build_visit_budget_event("summary")]


def test_a_decision_at_the_target_of_a_budget_transition_that_chooses_no_continue_is_accepted_while_a_branch_waits(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_and_load_workflow(
        project,
        "budgeted_review",
        {
            **WITHOUT_CHECK_BUDGET_TRANSITION,
            "budget": {"cost": 30, "transitions": {"cost": "summary"}},
            "nodes.review.transitions.pass": "END",
            "nodes.validate-spec-review.command": "true",
            "nodes.summary": {
                "gate": "Add 10 USD?",
                "transitions": {
                    "accept": ADD_TEN_USD_AND_CONTINUE,
                    "reject": [{"to": "implement", "add": {"budget": {"cost": 10}}}],
                },
            },
        },
    )
    write_waiting_run(
        project,
        {
            "spec-review": build_waiting_entry("spec-review", CHECK_BUDGET),
            "test-review": TEST_REVIEW_ENDED,
        },
        "gate",
        "summary",
        spent_cost=31,
        **{"continue": {"node": "review", "handoff": IMPLEMENT_HANDOFF}},
    )
    queue_agent_responses(project, "implementer", build_outcome_response("done"))
    queue_agent_responses(project, "spec-review", build_outcome_response("pass"))
    queue_agent_responses(project, "test-review", build_outcome_response("pass"))
    resume_run(project, decision="reject", feedback="Implement it again.")
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "summary: reject",
        "implement: done",
        "review/spec-review/validate-spec-review: pass",
        "review/spec-review: pass",
        "review/test-review: pass",
        "review: pass",
        "END · spent Ns · $31.00",
    ]
    assert captured.err == ""


def test_a_resume_runs_the_node_that_replaced_a_map_node_whose_fan_out_holds_a_branch_that_waits(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_and_load_workflow(
        project,
        "budgeted_review",
        {
            "nodes.review": {
                "command": "true",
                "outcomes": [{"name": "pass", "exit": 0}, {"name": "fail", "exit": "catchall"}],
                "transitions": {"pass": "END", "fail": "END"},
            },
            "nodes.spec-review": None,
            "nodes.validate-spec-review": None,
            "nodes.test-review": None,
            "nodes.summary": None,
        },
    )
    write_waiting_run(
        project,
        {
            "spec-review": build_waiting_entry("spec-review", CHECK_BUDGET),
            "test-review": TEST_REVIEW_ENDED,
        },
        "interrupted",
    )
    resume_run(project)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == ["review: pass", "END · spent Ns"]
    assert captured.err == ""


@pytest.mark.parametrize(
    ("value_change", "visit_count", "visit_budget"),
    [
        pytest.param(("set", "validate-spec-review.visits", "0"), 1, 3, id="set-visit-count"),
        pytest.param(("set", CHECK_BUDGET, "5"), 4, 5, id="set-visit-budget"),
    ],
)
def test_a_resume_with_a_set_starts_the_branch_that_waited(
    project: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    value_change: tuple[str, str, str],
    visit_count: int,
    visit_budget: int,
) -> None:
    write_and_load_workflow(
        project,
        "budgeted_review",
        {**WITHOUT_CHECK_BUDGET_TRANSITION, "nodes.validate-spec-review.command": "true"},
    )
    write_waiting_run(
        project,
        {
            "spec-review": build_waiting_entry("spec-review", CHECK_BUDGET),
            "test-review": TEST_REVIEW_ENDED,
        },
        reached_budget=CHECK_BUDGET,
    )
    queue_agent_responses(project, "spec-review", build_outcome_response("pass"))
    resume_run(project, value_changes=[value_change])
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "review/spec-review/validate-spec-review: pass",
        "review/spec-review: pass",
        "review: pass",
        "summary: pass",
        "END · spent Ns",
    ]
    assert captured.err == ""
    state = read_project_state()
    assert cast(dict[str, int], state["visits"])["validate-spec-review"] == visit_count
    assert cast(dict[str, int], state["visit_budgets"])["validate-spec-review"] == visit_budget


def test_a_resume_with_a_sub_stops_a_branch_at_the_lowered_visit_budget(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_and_load_workflow(project, "budgeted_review", WITHOUT_CHECK_BUDGET_TRANSITION)
    write_waiting_run(
        project,
        {
            "spec-review": {
                "node": "validate-spec-review",
                "handoff": IMPLEMENT_HANDOFF,
                "dropped_instruction": True,
            },
            "test-review": TEST_REVIEW_ENDED,
        },
        "interrupted",
        visits={"implement": 1, "spec-review": 1, "validate-spec-review": 1, "test-review": 1},
    )
    with pytest.raises(BudgetStop) as raised_error:
        resume_run(project, value_changes=[("sub", CHECK_BUDGET, "1")])
    captured = capsys.readouterr()
    assert str(raised_error.value) == (
        "node 'validate-spec-review': validate-spec-review.budget.visits of 2 reached"
    )
    assert list_progress_lines(captured.out) == [
        "review/spec-review/validate-spec-review: fail",
        "review: failure",
        "review: budget",
        "budget at review · spent Ns",
    ]
    assert captured.err == ""
    assert read_branch_entries()["spec-review"]["awaited_visit_budget"] == CHECK_BUDGET
    assert cast(dict[str, int], read_project_state()["visit_budgets"])["validate-spec-review"] == 2

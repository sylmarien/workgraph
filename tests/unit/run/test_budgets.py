"""Unit tests of visit budgets, time budgets, and cost budgets."""

import json
import os
import select
import signal
import threading
from contextlib import suppress
from pathlib import Path
from typing import Any

import pytest

from tests.util.harness_output import (
    build_outcome_response,
    queue_agent_responses,
    queue_responses,
    read_spawn_prompts,
    set_up_cost_run,
)
from tests.util.journal_events import write_previous_run
from tests.util.processes import (
    mask_durations,
    send_signal_when_every_file_exists,
    wait_until_process_group_ends,
)
from tests.util.run_records import (
    ANY_SPENT_SECONDS,
    AtLeastSeconds,
    build_command_handoff,
    find_event,
    find_event_index,
    list_run_records,
    read_node_run_file,
    read_project_journal,
    read_project_state,
    read_run_state_and_run_records_bytes,
)
from tests.util.workflow_files import (
    MAP_PASS_AND_FAIL_OUTCOME_ENTRIES,
    PLANNER_DEFINITION,
    write_agent,
    write_and_load_workflow,
    write_workflow,
)
from workgraph.harness.harness import NodeFailure
from workgraph.run import (
    BudgetStop,
    DecisionError,
    compute_cost_limit,
    compute_time_limits,
    is_run_lock_held,
    resume_run,
    run_workflow,
)
from workgraph.workflow import load_workflow

HARD_LIMIT_KILL_OUTPUT = "wait: failure\nwait: budget\nbudget at wait · spent Ns\n"


def find_journal_events(event_name: str) -> list[dict[str, Any]]:
    """Return the events of the journal of the working directory with the name, in order."""
    return [event for event in read_project_journal() if event["event"] == event_name]


def wait_until_process_ends(process_id: int) -> None:
    """Wait until the process ends."""
    try:
        process_fd = os.pidfd_open(process_id)
    except ProcessLookupError:
        return
    select.select([process_fd], [], [])
    os.close(process_fd)


@pytest.mark.parametrize(
    ("state", "time_limits"),
    [
        ({}, {}),
        ({"budget": {}}, {}),
        (
            {"budget": {"time_soft": 10, "time_hard": 60, "cost": 2}},
            {"soft": 10, "hard": 60},
        ),
        ({"budget": {"time_soft": 10}}, {"soft": 10}),
        ({"budget": {"time_hard": 60}}, {"hard": 60}),
    ],
    ids=["no-budget", "empty-budget", "both", "soft", "hard"],
)
def test_compute_time_limits_returns_each_time_limit_of_the_run_state(
    state: dict[str, Any], time_limits: dict[str, float]
) -> None:
    assert compute_time_limits(state) == time_limits


@pytest.mark.parametrize(
    ("state", "cost_limit"),
    [({}, None), ({"budget": {"time_soft": 10}}, None), ({"budget": {"cost": 2}}, 2)],
    ids=["no-budget", "no-cost", "cost"],
)
def test_compute_cost_limit_returns_the_cost_limit_of_the_run_state(
    state: dict[str, Any], cost_limit: float | None
) -> None:
    assert compute_cost_limit(state) == cost_limit


def test_a_node_run_that_reaches_the_visit_budget_of_its_node_gives_the_budget_stop_at_the_node_that_its_outcome_chose(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(project, "visit_budget_loop")
    with pytest.raises(BudgetStop) as error_info:
        run_workflow("visit_budget_loop", workflow, "input", project)
    assert str(error_info.value) == "node 'test': test.budget.visits of 3 reached"
    assert mask_durations(capsys.readouterr().out) == (
        "test: fail\nfix: pass\ntest: fail\nfix: pass\ntest: fail\nfix: budget\n"
        "budget at fix · spent Ns\n"
    )
    [run_record] = list_run_records()
    assert read_project_state() == {
        "workflow": "visit_budget_loop",
        "run_record": str(run_record),
        "input": "input",
        "node": "fix",
        "handoff": [
            "test",
            f"false\nexit 1 -> fail\n{run_record}/test#3.stdout\n{run_record}/test#3.stderr",
        ],
        "visits": {"test": 3, "fix": 2},
        "budget": {},
        "variables": {},
        "visit_budgets": {"test": 3},
        "node_runs": {"test": 3, "fix": 2},
        "spent_time": ANY_SPENT_SECONDS,
        "spent_cost": 0,
        "stopped": "budget",
        "reason": "node 'test': test.budget.visits of 3 reached",
        "reached_budget": "test.budget.visits",
    }
    assert not is_run_lock_held(project)


def test_a_transition_entry_that_sets_the_visit_count_to_zero_keeps_the_visit_budget_unreached(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(
        project,
        "visit_budget_loop",
        {
            "nodes.test.command": "sh -c 'n=$(( $(cat count 2>/dev/null || echo 0) + 1 ));"
            " echo $n > count; test $n -ge 3'"
        },
    )
    run_workflow("visit_budget_loop", workflow, "input", project)
    assert mask_durations(capsys.readouterr().out) == (
        "test: fail\nfix: pass\ntest: fail\nfix: pass\ntest: pass\nafter: pass\nEND · spent Ns\n"
    )
    assert find_event(project, "test#3", "end")["changed_values"] == {"test.visits": 0}
    assert find_event(project, "after#1", "end")["target"] == "END"
    state = read_project_state()
    assert state["node"] == "END"
    assert state["visits"] == {"test": 0, "fix": 2, "after": 1}
    assert "reached_budget" not in state


def test_a_visit_budget_that_another_node_run_lowers_is_checked_at_the_end_of_the_next_node_run_of_its_node(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(
        project,
        "visit_budget_loop",
        {"nodes.fix.transitions.pass": [{"to": "test", "set": {"test.budget.visits": 1}}]},
    )
    with pytest.raises(BudgetStop) as error_info:
        run_workflow("visit_budget_loop", workflow, "input", project)
    assert str(error_info.value) == "node 'test': test.budget.visits of 1 reached"
    assert mask_durations(capsys.readouterr().out) == (
        "test: fail\nfix: pass\ntest: fail\nfix: budget\nbudget at fix · spent Ns\n"
    )
    state = read_project_state()
    assert state["node_runs"] == {"test": 2, "fix": 1}
    assert state["visit_budgets"] == {"test": 1}


def write_visit_budget_stop(project: Path) -> None:
    """Write the run of visit_budget_loop stopped at fix on the visit budget of test."""
    write_workflow(project, "visit_budget_loop")
    write_previous_run(
        project,
        "visit_budget_loop",
        "fix",
        "budget",
        visits={"test": 3, "fix": 2},
        visit_budgets={"test": 3},
        reached_budget="test.budget.visits",
    )


def test_resume_refuses_a_run_at_or_past_the_visit_budget_of_its_budget_stop(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_visit_budget_stop(project)
    entries_before = read_run_state_and_run_records_bytes()
    with pytest.raises(DecisionError) as error_info:
        resume_run(project)
    assert str(error_info.value) == (
        "the visit count of node 'test' is at or past its visit budget of 3;"
        " pass --add test.budget.visits=<count> or --set test.visits=<count> to resume"
    )
    assert read_run_state_and_run_records_bytes() == entries_before
    assert capsys.readouterr().out == ""
    assert not is_run_lock_held(project)


@pytest.mark.parametrize(
    ("value_change", "output", "visit_budget", "visits", "changed_values"),
    [
        pytest.param(
            ("add", "test.budget.visits", "1"),
            "fix: pass\ntest: fail\nfix: budget\nbudget at fix · spent Ns\n",
            4,
            {"test": 4, "fix": 3},
            {"test.budget.visits": 4},
            id="add-on-the-visit-budget",
        ),
        pytest.param(
            ("set", "test.visits", "0"),
            "fix: pass\ntest: fail\nfix: pass\ntest: fail\nfix: pass\ntest: fail\nfix: budget\n"
            "budget at fix · spent Ns\n",
            3,
            {"test": 3, "fix": 5},
            {"test.visits": 0},
            id="set-on-the-visit-count",
        ),
    ],
)
def test_an_add_on_the_visit_budget_or_a_set_on_the_visit_count_resumes_a_visit_budget_stop(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    value_change: tuple[str, str, str],
    output: str,
    visit_budget: int,
    visits: dict[str, int],
    changed_values: dict[str, int],
) -> None:
    write_visit_budget_stop(project)
    with pytest.raises(BudgetStop) as error_info:
        resume_run(project, value_changes=[value_change])
    assert str(error_info.value) == f"node 'test': test.budget.visits of {visit_budget} reached"
    assert mask_durations(capsys.readouterr().out) == output
    state = read_project_state()
    assert (state["node"], state["reached_budget"]) == ("fix", "test.budget.visits")
    assert state["visit_budgets"] == {"test": visit_budget}
    assert state["visits"] == visits
    [resume_event] = find_journal_events("resume")
    assert resume_event["changed_values"] == changed_values


def test_resume_checks_no_visit_budget_after_a_stop_of_another_kind(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "visit_budget_loop")
    write_previous_run(
        project,
        "visit_budget_loop",
        "fix",
        "failure",
        visits={"test": 3},
        visit_budgets={"test": 3},
    )
    with pytest.raises(BudgetStop) as error_info:
        resume_run(project)
    assert str(error_info.value) == "node 'test': test.budget.visits of 3 reached"
    assert mask_durations(capsys.readouterr().out) == (
        "fix: pass\ntest: fail\nfix: budget\nbudget at fix · spent Ns\n"
    )
    assert find_event(project, "fix#1", "end")["target"] == "test"


def test_the_node_run_that_a_resume_enters_counts_one_visit(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "loop")
    write_previous_run(project, "loop", "check", "failure")
    resume_run(project)
    assert mask_durations(capsys.readouterr().out) == ("check: fail\ncheck: pass\nEND · spent Ns\n")
    assert read_project_state()["visits"] == {"check": 3}


def test_resume_after_a_failure_counts_one_visit_when_the_node_run_that_it_enters_ends(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "broken_after_test", {"nodes.broken.command": "true"})
    write_previous_run(project, "broken_after_test", "broken", "failure", visits={"test": 1})
    resume_run(project)
    assert mask_durations(capsys.readouterr().out) == "broken: pass\nEND · spent Ns\n"
    assert read_project_state()["visits"] == {"test": 1, "broken": 1}


def test_resume_applies_add_sub_and_set_in_command_line_order_and_records_the_values_after_them(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "broken_after_test")
    write_previous_run(
        project,
        "broken_after_test",
        "broken",
        "failure",
        visits={"test": 1},
        budget={"cost": 5},
    )
    with pytest.raises(NodeFailure):
        resume_run(
            project, value_changes=[("add", "budget.cost", "10"), ("set", "test.visits", "0")]
        )
    assert mask_durations(capsys.readouterr().out) == (
        "broken: failure\nfailure at broken · spent Ns\n"
    )
    state = read_project_state()
    assert state["budget"] == {"cost": 15}
    assert state["visits"] == {"test": 0}
    [resume_event] = find_journal_events("resume")
    assert resume_event["changed_values"] == {"budget.cost": 15, "test.visits": 0}
    assert list(resume_event["changed_values"]) == ["budget.cost", "test.visits"]


def test_sub_stops_a_visit_count_at_zero_and_takes_a_variable_and_a_visit_budget_below_zero(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "value_names")
    write_previous_run(
        project,
        "value_names",
        "check",
        "failure",
        visits={"check": 1},
        variables={"max_rounds": 3},
        visit_budgets={"check": 3},
    )
    with pytest.raises(BudgetStop) as error_info:
        resume_run(
            project,
            value_changes=[
                ("sub", "check.visits", "5"),
                ("sub", "max_rounds", "5"),
                ("sub", "check.budget.visits", "5"),
            ],
        )
    assert str(error_info.value) == "node 'check': check.budget.visits of -2 reached"
    assert mask_durations(capsys.readouterr().out) == (
        "check: pass\nchecks: budget\nbudget at checks · spent Ns\n"
    )
    state = read_project_state()
    assert state["visits"] == {"check": 1}
    assert state["variables"] == {"max_rounds": -2}
    assert state["visit_budgets"] == {"check": -2}
    [resume_event] = find_journal_events("resume")
    assert resume_event["changed_values"] == {
        "check.visits": 0,
        "max_rounds": -2,
        "check.budget.visits": -2,
    }


def test_a_resume_keeps_the_current_values_adds_a_newly_declared_value_and_drops_an_undeclared_one(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project,
        "value_names",
        {
            "nodes.checks": {
                "map": ["lint"],
                "outcomes": MAP_PASS_AND_FAIL_OUTCOME_ENTRIES,
                "budget": {"visits": 7},
                "transitions": {"pass": "END", "fail": "END"},
            }
        },
    )
    write_previous_run(
        project,
        "value_names",
        "check",
        "failure",
        budget={"cost": 9, "time_hard": 60},
        variables={"gone": 1},
        visit_budgets={"check": 5, "gone": 2},
    )
    resume_run(project)
    assert mask_durations(capsys.readouterr().out) == (
        "check: pass\nchecks/lint: pass\nchecks: pass\nEND · spent Ns\n"
    )
    state = read_project_state()
    assert state["budget"] == {"cost": 9, "time_soft": 60}
    assert state["variables"] == {"max_rounds": 3}
    assert state["visit_budgets"] == {"check": 5, "checks": 7}
    [resume_event] = find_journal_events("resume")
    assert "changed_values" not in resume_event


SOFT_LIMIT_REFUSAL = (
    "the run is at or past its soft time limit of 10 s;"
    " pass --add budget.time_soft=<duration> to resume"
)
HARD_LIMIT_REFUSAL = (
    "the run is at or past its hard time limit of 10 s;"
    " pass --add budget.time_hard=<duration> to resume"
)
COST_LIMIT_REFUSAL = (
    "the run is at or past its cost limit of 2 USD; pass --add budget.cost=<usd> to resume"
)


@pytest.mark.parametrize(
    ("budget", "spent_time", "spent_cost", "message"),
    [
        pytest.param(
            {"time_soft": 10, "time_hard": 100, "cost": 2}, 10, 0, SOFT_LIMIT_REFUSAL, id="soft"
        ),
        pytest.param(
            {"time_soft": 100, "time_hard": 10, "cost": 2}, 10, 0, HARD_LIMIT_REFUSAL, id="hard"
        ),
        pytest.param(
            {"time_soft": 100, "time_hard": 100, "cost": 2}, 10, 2, COST_LIMIT_REFUSAL, id="cost"
        ),
        pytest.param(
            {"time_soft": 10, "time_hard": 10, "cost": 2},
            10,
            2,
            f"{SOFT_LIMIT_REFUSAL}\n{HARD_LIMIT_REFUSAL}\n{COST_LIMIT_REFUSAL}",
            id="every-limit",
        ),
    ],
)
def test_resume_refuses_a_run_at_or_past_a_limit_with_one_line_per_limit(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    budget: dict[str, float],
    spent_time: float,
    spent_cost: float,
    message: str,
) -> None:
    write_workflow(project, "budgeted")
    write_previous_run(
        project,
        "budgeted",
        "check",
        "budget",
        budget=budget,
        spent_time=spent_time,
        spent_cost=spent_cost,
    )
    entries_before = read_run_state_and_run_records_bytes()
    with pytest.raises(DecisionError) as error_info:
        resume_run(project)
    assert str(error_info.value) == message
    assert read_run_state_and_run_records_bytes() == entries_before
    assert capsys.readouterr().out == ""


def test_a_node_run_that_ends_at_the_soft_limit_gives_the_budget_stop_at_the_node_that_its_outcome_chose(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(
        project, "sleep_chain", {"nodes.a.command": "sleep 0.2", "budget.time_soft": 0.1}
    )
    with pytest.raises(BudgetStop) as error_info:
        run_workflow("sleep_chain", workflow, "input", project)
    assert str(error_info.value) == "node 'a': budget.time_soft of 0.1 s reached"
    assert mask_durations(capsys.readouterr().out) == (
        "a: pass\nb: budget\nbudget at b · spent Ns\n"
    )
    [run_record] = list_run_records()
    assert read_project_state() == {
        "workflow": "sleep_chain",
        "run_record": str(run_record),
        "input": "input",
        "node": "b",
        "visits": {"a": 1},
        "budget": {"time_soft": 0.1},
        "variables": {"rounds": 1},
        "visit_budgets": {},
        "node_runs": {"a": 1},
        "spent_time": AtLeastSeconds(0.2),
        "spent_cost": 0,
        "stopped": "budget",
        "reason": "node 'a': budget.time_soft of 0.1 s reached",
        "reached_budget": "budget.time_soft",
    }
    assert not is_run_lock_held(project)


@pytest.mark.parametrize(
    ("limit_names", "reached_budget", "message"),
    [
        pytest.param(
            ("time_hard", "time_soft", "cost"),
            "budget.time_hard",
            "node 'check': budget.time_hard of 0 s reached",
            id="hard-soft-cost",
        ),
        pytest.param(
            ("time_soft", "cost"),
            "budget.time_soft",
            "node 'check': budget.time_soft of 0 s reached",
            id="soft-cost",
        ),
        pytest.param(
            ("cost",),
            "budget.cost",
            "node 'check': budget.cost of 0 USD reached",
            id="cost",
        ),
    ],
)
def test_a_node_run_that_ends_past_several_limits_gives_the_budget_stop_of_the_first_in_the_order_hard_soft_cost(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    limit_names: tuple[str, ...],
    reached_budget: str,
    message: str,
) -> None:
    workflow = write_and_load_workflow(
        project,
        "budgeted",
        {
            "nodes.check.transitions.pass": [
                {"to": "check", "set": {"budget": dict.fromkeys(limit_names, 0)}}
            ]
        },
    )
    with pytest.raises(BudgetStop) as error_info:
        run_workflow("budgeted", workflow, "input", project)
    assert str(error_info.value) == message
    assert mask_durations(capsys.readouterr().out) == (
        "check: pass\ncheck: budget\nbudget at check · spent Ns\n"
    )
    state = read_project_state()
    assert (state["node"], state["stopped"], state["reason"], state["reached_budget"]) == (
        "check",
        "budget",
        message,
        reached_budget,
    )


def test_a_node_run_whose_outcome_chooses_end_past_a_limit_gives_no_budget_stop(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(
        project,
        "sleep_chain",
        {
            "nodes.a.command": "sleep 0.2",
            "budget.time_soft": 0.1,
            "nodes.a.transitions.pass": "END",
        },
    )
    run_workflow("sleep_chain", workflow, "input", project)
    assert mask_durations(capsys.readouterr().out) == "a: pass\nEND · spent Ns\n"
    state = read_project_state()
    assert state.get("stopped") is None
    assert "reached_budget" not in state


def test_budget_stop_keeps_the_pending_handoff(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(project, "soft_handoff")
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(
        project, "SLEEP0.2\t" + build_outcome_response("done", handoff="Split the work in two.")
    )
    with pytest.raises(BudgetStop) as error_info:
        run_workflow("soft_handoff", workflow, "input", project)
    assert str(error_info.value) == "node 'plan': budget.time_soft of 0.1 s reached"
    assert mask_durations(capsys.readouterr().out) == (
        "plan: done\nwait: budget\nbudget at wait · spent Ns\n"
    )
    [run_record] = list_run_records()
    assert read_project_state() == {
        "workflow": "soft_handoff",
        "run_record": str(run_record),
        "input": "input",
        "node": "wait",
        "handoff": ["plan", "Split the work in two."],
        "visits": {"plan": 1},
        "budget": {"time_soft": 0.1},
        "variables": {},
        "visit_budgets": {},
        "node_runs": {"plan": 1},
        "spent_time": AtLeastSeconds(0.2),
        "spent_cost": 0,
        "stopped": "budget",
        "reason": "node 'plan': budget.time_soft of 0.1 s reached",
        "reached_budget": "budget.time_soft",
    }


def test_an_add_on_the_soft_limit_resumes_a_budget_stopped_run_with_the_pending_handoff(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "soft_handoff")
    write_previous_run(
        project,
        "soft_handoff",
        "build",
        "budget",
        handoff=["plan", "Split the work in two."],
        spent_time=0.2,
        reached_budget="budget.time_soft",
    )
    queue_responses(project, build_outcome_response("done"))
    resume_run(project, value_changes=[("add", "budget.time_soft", "1")])
    assert mask_durations(capsys.readouterr().out) == "build: done\nEND · spent Ns\n"
    assert read_spawn_prompts(project) == ["input\n\nHandoff from plan:\nSplit the work in two."]
    state = read_project_state()
    assert state["node"] == "END"
    assert "reached_budget" not in state


@pytest.mark.parametrize(
    ("workflow_name", "stop_reason", "spent_time", "message"),
    [
        (
            "soft",
            "budget",
            0.2,
            "the run is at or past its soft time limit of 0.1 s;"
            " pass --add budget.time_soft=<duration> to resume",
        ),
        (
            "hard",
            "budget",
            0.3,
            "the run is at or past its hard time limit of 0.3 s;"
            " pass --add budget.time_hard=<duration> to resume",
        ),
        (
            "soft",
            "interrupted",
            0.2,
            "the run is at or past its soft time limit of 0.1 s;"
            " pass --add budget.time_soft=<duration> to resume",
        ),
        (
            "hard",
            "interrupted",
            0.3,
            "the run is at or past its hard time limit of 0.3 s;"
            " pass --add budget.time_hard=<duration> to resume",
        ),
    ],
    ids=["soft-budget", "hard-budget", "soft-interrupted", "hard-interrupted"],
)
def test_resume_at_or_past_a_time_limit_is_refused_without_an_add(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    workflow_name: str,
    stop_reason: str,
    spent_time: float,
    message: str,
) -> None:
    write_workflow(project, workflow_name)
    write_previous_run(project, workflow_name, "wait", stop_reason, spent_time=spent_time)
    entries_before = read_run_state_and_run_records_bytes()
    with pytest.raises(DecisionError) as error_info:
        resume_run(project)
    assert str(error_info.value) == message
    assert read_run_state_and_run_records_bytes() == entries_before
    assert capsys.readouterr().out == ""
    assert not is_run_lock_held(project)


def test_resume_with_an_add_that_leaves_the_spent_time_at_or_past_the_limit_is_refused(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "soft")
    write_previous_run(project, "soft", "wait", "budget", spent_time=0.2)
    entries_before = read_run_state_and_run_records_bytes()
    with pytest.raises(DecisionError) as error_info:
        resume_run(project, value_changes=[("add", "budget.time_soft", "0.05")])
    assert str(error_info.value) == (
        "the run is at or past its soft time limit of 0.15 s;"
        " pass --add budget.time_soft=<duration> to resume"
    )
    assert read_run_state_and_run_records_bytes() == entries_before
    assert capsys.readouterr().out == ""


SOFT_TO_END_OVERRIDES: dict[str, object] = {
    "nodes.wait.command": "true",
    "nodes.wait.transitions.pass": "END",
}
HARD_WITH_TRUE_OVERRIDES: dict[str, object] = {"nodes.wait.command": "true"}


@pytest.mark.parametrize(
    ("workflow_name", "overrides", "stop_reason", "limit_name", "limit"),
    [
        ("soft", SOFT_TO_END_OVERRIDES, "budget", "time_soft", 1.1),
        ("hard", HARD_WITH_TRUE_OVERRIDES, "budget", "time_hard", 1.3),
        ("soft", SOFT_TO_END_OVERRIDES, "interrupted", "time_soft", 1.1),
        ("hard", HARD_WITH_TRUE_OVERRIDES, "interrupted", "time_hard", 1.3),
    ],
    ids=["soft-budget", "hard-budget", "soft-interrupted", "hard-interrupted"],
)
def test_resume_at_or_past_a_time_limit_runs_with_an_add(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    workflow_name: str,
    overrides: dict[str, object],
    stop_reason: str,
    limit_name: str,
    limit: float,
) -> None:
    write_workflow(project, workflow_name, overrides)
    write_previous_run(project, workflow_name, "wait", stop_reason, spent_time=0.5)
    resume_run(project, value_changes=[("add", f"budget.{limit_name}", "1")])
    assert mask_durations(capsys.readouterr().out) == "wait: pass\nEND · spent Ns\n"
    state = read_project_state()
    assert state["node"] == "END"
    assert state["visits"] == {"wait": 2}
    assert state["budget"] == {limit_name: limit}
    [resume_event] = find_journal_events("resume")
    assert resume_event["changed_values"] == {f"budget.{limit_name}": limit}


def test_adds_change_the_current_limit_across_resumes(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "soft", SOFT_TO_END_OVERRIDES)
    write_previous_run(project, "soft", "wait", "budget", spent_time=0.5, budget={"time_soft": 0.4})
    resume_run(project, value_changes=[("add", "budget.time_soft", "0.3")])
    assert mask_durations(capsys.readouterr().out) == "wait: pass\nEND · spent Ns\n"
    assert read_project_state()["budget"] == {"time_soft": pytest.approx(0.7)}
    [resume_event] = find_journal_events("resume")
    assert resume_event["changed_values"] == {"budget.time_soft": pytest.approx(0.7)}


def test_a_budget_stop_resume_with_an_add_enters_the_node_of_the_run_state(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "soft")
    write_previous_run(project, "soft", "wait", "budget", spent_time=0.2)
    with pytest.raises(BudgetStop) as error_info:
        resume_run(project, value_changes=[("add", "budget.time_soft", "0.25")])
    assert str(error_info.value) == "node 'wait': budget.time_soft of 0.35 s reached"
    assert mask_durations(capsys.readouterr().out) == (
        "wait: pass\nwait: budget\nbudget at wait · spent Ns\n"
    )
    state = read_project_state()
    assert state["visits"] == {"wait": 2}
    assert state["reached_budget"] == "budget.time_soft"
    assert state["budget"] == {"time_soft": pytest.approx(0.35)}
    assert state["spent_time"] == AtLeastSeconds(0.4)


def test_resume_adds_to_the_stored_spent_time(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "minimal")
    write_previous_run(project, "minimal", "check", "failure", spent_time=3600)
    resume_run(project)
    assert mask_durations(capsys.readouterr().out) == "check: pass\nEND · spent 1h00m\n"
    spent_time = read_project_state()["spent_time"]
    assert isinstance(spent_time, float)
    assert spent_time > 3600


def test_an_interrupt_adds_the_time_of_the_cut_node_run_to_the_spent_time(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(
        project, "soft", {"nodes.wait.command": "sh -c 'sleep 0.2; kill -INT $PPID; sleep 60'"}
    )
    with pytest.raises(KeyboardInterrupt):
        run_workflow("soft", workflow, "input", project)
    assert mask_durations(capsys.readouterr().out) == "interrupted at wait · spent Ns\n"
    state = read_project_state()
    assert state["stopped"] == "interrupted"
    assert state["spent_time"] == AtLeastSeconds(0.2)
    [stop_event] = find_journal_events("stop")
    assert stop_event["reason"] == "interrupted"
    assert stop_event["spent_time"] == AtLeastSeconds(0.2)
    assert find_journal_events("end") == []


def test_the_hard_limit_kills_the_node_run_and_gives_the_budget_stop_at_the_killed_node(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(project, "hard")
    with pytest.raises(BudgetStop) as error_info:
        run_workflow("hard", workflow, "input", project)
    assert str(error_info.value) == "node 'wait': budget.time_hard of 0.3 s reached"
    assert mask_durations(capsys.readouterr().out) == HARD_LIMIT_KILL_OUTPUT
    assert find_event(project, "wait#1", "end")["failure"] == (
        "node 'wait': budget.time_hard of 0.3 s reached"
    )
    [run_record] = list_run_records()
    assert read_project_state() == {
        "workflow": "hard",
        "run_record": str(run_record),
        "input": "input",
        "node": "wait",
        "visits": {},
        "budget": {"time_hard": 0.3},
        "variables": {},
        "visit_budgets": {},
        "node_runs": {"wait": 1},
        "spent_time": AtLeastSeconds(0.3),
        "spent_cost": 0,
        "stopped": "budget",
        "reason": "node 'wait': budget.time_hard of 0.3 s reached",
        "reached_budget": "budget.time_hard",
    }
    assert not is_run_lock_held(project)


def test_the_hard_limit_kills_the_descendants_of_the_node_run(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(
        project,
        "hard",
        {"nodes.wait.command": "sh -c '(sleep 30; touch marker) & echo $! > child.pid; wait'"},
    )
    child_pid_file = project / "child.pid"
    try:
        with pytest.raises(BudgetStop) as error_info:
            run_workflow("hard", workflow, "input", project)
        assert str(error_info.value) == "node 'wait': budget.time_hard of 0.3 s reached"
        assert mask_durations(capsys.readouterr().out) == HARD_LIMIT_KILL_OUTPUT
        wait_until_process_ends(int(child_pid_file.read_text()))
        assert not (project / "marker").exists()
    finally:
        # Kill the background process of the spawn.
        if child_pid_file.exists():
            with suppress(ProcessLookupError):
                os.kill(int(child_pid_file.read_text()), signal.SIGKILL)


def test_the_hard_limit_kills_a_spawn_that_ignores_sigint_after_the_wait(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(
        project, "hard", {"nodes.wait.command": "sh -c 'trap \"\" INT; sleep 30'"}
    )
    with pytest.raises(BudgetStop) as error_info:
        run_workflow("hard", workflow, "input", project)
    assert str(error_info.value) == "node 'wait': budget.time_hard of 0.3 s reached"
    assert mask_durations(capsys.readouterr().out) == HARD_LIMIT_KILL_OUTPUT
    [stop_event] = find_journal_events("stop")
    assert (stop_event["reason"], stop_event["node"]) == ("budget", "wait")
    # The hard limit of 0.3 s plus the wait of 5 s after the SIGINT.
    assert stop_event["spent_time"] == AtLeastSeconds(5.3)


def test_a_spawn_that_exits_on_sigint_at_the_hard_limit_writes_its_output(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(
        project,
        "hard",
        {"nodes.wait.command": "sh -c 'trap \"echo interrupted; exit 0\" INT; sleep 30 & wait'"},
    )
    with pytest.raises(BudgetStop) as error_info:
        run_workflow("hard", workflow, "input", project)
    assert str(error_info.value) == "node 'wait': budget.time_hard of 0.3 s reached"
    assert mask_durations(capsys.readouterr().out) == HARD_LIMIT_KILL_OUTPUT
    assert read_node_run_file("wait#1", "stdout") == "interrupted\n"
    [stop_event] = find_journal_events("stop")
    assert (stop_event["reason"], stop_event["node"]) == ("budget", "wait")
    assert stop_event["spent_time"] == AtLeastSeconds(0.3)


def test_the_hard_limit_kills_a_descendant_outside_the_process_group_of_a_spawn_that_exits_on_sigint(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(
        project,
        "hard",
        {
            "nodes.wait.command": "sh -c 'setsid sleep 30 & echo $! > child.pid;"
            ' trap "exit 0" INT; wait\''
        },
    )
    # setsid makes the sleep the leader of its own process group.
    child_pid_file = project / "child.pid"
    try:
        with pytest.raises(BudgetStop) as error_info:
            run_workflow("hard", workflow, "input", project)
        assert str(error_info.value) == "node 'wait': budget.time_hard of 0.3 s reached"
        assert mask_durations(capsys.readouterr().out) == HARD_LIMIT_KILL_OUTPUT
        [stop_event] = find_journal_events("stop")
        assert (stop_event["reason"], stop_event["node"]) == ("budget", "wait")
        assert stop_event["spent_time"] == AtLeastSeconds(0.3)
        wait_until_process_group_ends(int(child_pid_file.read_text()))
    finally:
        # Kill the sleep, which is outside the spawn's process group.
        if child_pid_file.exists():
            with suppress(ProcessLookupError):
                os.killpg(int(child_pid_file.read_text()), signal.SIGKILL)


def test_an_interrupt_during_the_sigint_wait_at_the_hard_limit_cuts_the_node_run(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(
        project,
        "hard",
        {
            "nodes.wait.command": 'sh -c \'echo $$ > spawn.pid; trap "touch got-int" INT;'
            " while :; do sleep 0.1; done'"
        },
    )
    spawn_pid_file = project / "spawn.pid"
    # The spawn creates got-int on the SIGINT of the hard limit.
    send_signal_when_every_file_exists([project / "got-int"], signal.SIGINT)
    try:
        with pytest.raises(KeyboardInterrupt):
            run_workflow("hard", workflow, "input", project)
        assert mask_durations(capsys.readouterr().out) == "interrupted at wait · spent Ns\n"
        journal = read_project_journal()
        stop_event = journal[-1]
        del stop_event["time"]
        assert stop_event == {
            "event": "stop",
            "reason": "interrupted",
            "node": "wait",
            "spent_time": AtLeastSeconds(0.3),
            "spent_cost": 0,
            "message": "node 'wait': interrupted",
        }
        assert find_journal_events("end") == []
        [run_record] = list_run_records()
        assert read_project_state() == {
            "workflow": "hard",
            "run_record": str(run_record),
            "input": "input",
            "node": "wait",
            "visits": {},
            "budget": {"time_hard": 0.3},
            "variables": {},
            "visit_budgets": {},
            "node_runs": {"wait": 1},
            "spent_time": AtLeastSeconds(0.3),
            "spent_cost": 0,
            "stopped": "interrupted",
        }
        assert not is_run_lock_held(project)
        wait_until_process_group_ends(int(spawn_pid_file.read_text()))
    finally:
        # Kill the spawn, which loops forever.
        if spawn_pid_file.exists():
            with suppress(ProcessLookupError):
                os.killpg(int(spawn_pid_file.read_text()), signal.SIGKILL)


@pytest.mark.parametrize(
    ("overrides", "slower_line", "visits"),
    [
        pytest.param({}, "checks/slower: pass", {"slower": 1}, id="the-other-branch-passes"),
        pytest.param(
            {
                "nodes.slower.command": "workgraph-no-such-cmd",
                "nodes.checks.outcomes": [
                    {"name": "broken", "any": "FAILURE"},
                    {"name": "pass", "all": "pass"},
                    {"name": "fail"},
                ],
                "nodes.checks.transitions": {"broken": "END", "pass": "END", "fail": "END"},
            },
            "checks/slower: failure",
            {},
            id="the-other-branch-fails",
        ),
    ],
)
def test_a_hard_limit_kill_in_a_fan_out_gives_the_budget_stop_at_the_map_node_once_every_branch_has_ended(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    overrides: dict[str, object],
    slower_line: str,
    visits: dict[str, int],
) -> None:
    workflow = write_and_load_workflow(project, "sleeps_hard_limit", overrides)
    with pytest.raises(BudgetStop) as error_info:
        run_workflow("sleeps_hard_limit", workflow, "input", project)
    message = "node 'checks': budget.time_hard of 0.5 s reached"
    assert str(error_info.value) == message
    output_lines = mask_durations(capsys.readouterr().out).splitlines()
    assert sorted(output_lines[:2]) == ["checks/slow: failure", slower_line]
    assert output_lines[2:] == ["checks: failure", "checks: budget", "budget at checks · spent Ns"]
    journal = read_project_journal()
    checks_end_index = find_event_index(journal, "checks#1", "end")
    for fanned_out_run_name in ("slow#1", "slower#1"):
        assert find_event_index(journal, fanned_out_run_name, "end") < checks_end_index
    assert journal[checks_end_index]["failure"] == message
    assert "outcome" not in journal[checks_end_index]
    state = read_project_state()
    assert (state["node"], state["stopped"], state["reached_budget"]) == (
        "checks",
        "budget",
        "budget.time_hard",
    )
    assert state["visits"] == visits
    assert state["spent_time"] == AtLeastSeconds(0.5)


def test_a_hard_limit_kill_in_a_fan_out_counts_the_cost_of_every_fanned_out_node_run(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(
        project, "hard_budget_fan", {"budget.transitions": None, "nodes.wait": None}
    )
    queue_agent_responses(
        project, "reviewer", json.dumps({"type": "result", "total_cost_usd": 0.5}) + "\tSLEEP10"
    )
    queue_agent_responses(project, "tester", build_outcome_response("pass", cost=0.25))
    with pytest.raises(BudgetStop) as error_info:
        run_workflow("hard_budget_fan", workflow, "input", project)
    assert str(error_info.value) == "node 'checks': budget.time_hard of 2.5 s reached"
    output_lines = mask_durations(capsys.readouterr().out).splitlines()
    assert output_lines[0] == "first: fail"
    assert sorted(output_lines[1:3]) == ["checks/review: failure", "checks/test: pass"]
    assert output_lines[3:] == [
        "checks: failure",
        "checks: budget",
        "budget at checks · spent Ns · $0.75",
    ]
    assert find_event(project, "checks#1", "end")["cost"] == 0.75
    state = read_project_state()
    assert state["spent_cost"] == 0.75
    assert state["handoff"] == ["first", build_command_handoff("false", 1, "fail", "first#1")]
    assert state["visits"] == {"first": 1, "test": 1}


def test_an_interrupt_during_the_sigint_wait_at_the_hard_limit_cuts_every_fanned_out_node_run(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(
        project,
        "sleeps_hard_limit",
        {
            "nodes.slow.command": 'sh -c \'echo $$ > slow.pid; trap "touch slow.got-int" INT;'
            " while :; do sleep 0.1; done'",
            "nodes.slower.command": 'sh -c \'echo $$ > slower.pid; trap "touch slower.got-int" INT;'
            " while :; do sleep 0.1; done'",
        },
    )
    pid_files = [project / "slow.pid", project / "slower.pid"]

    def kill_spawn_process_groups() -> None:
        for pid_file in pid_files:
            if pid_file.exists():
                with suppress(ProcessLookupError):
                    os.killpg(int(pid_file.read_text()), signal.SIGKILL)

    hang_cleanup_timer = threading.Timer(40, kill_spawn_process_groups)
    hang_cleanup_timer.daemon = True
    # A spawn creates its got-int file on the SIGINT of the hard limit.
    send_signal_when_every_file_exists(
        [project / "slow.got-int", project / "slower.got-int"], signal.SIGINT
    )
    try:
        hang_cleanup_timer.start()
        with pytest.raises(KeyboardInterrupt):
            run_workflow("sleeps_hard_limit", workflow, "input", project)
        assert mask_durations(capsys.readouterr().out) == "interrupted at checks · spent Ns\n"
        journal = read_project_journal()
        assert find_journal_events("end") == []
        stop_event = journal[-1]
        del stop_event["time"]
        assert stop_event == {
            "event": "stop",
            "reason": "interrupted",
            "node": "checks",
            "spent_time": AtLeastSeconds(0.5),
            "spent_cost": 0,
            "message": "node 'checks': interrupted",
        }
        [run_record] = list_run_records()
        assert read_project_state() == {
            "workflow": "sleeps_hard_limit",
            "run_record": str(run_record),
            "input": "input",
            "node": "checks",
            "visits": {},
            "budget": {"time_hard": 0.5},
            "variables": {},
            "visit_budgets": {},
            "node_runs": {"checks": 1, "slow": 1, "slower": 1},
            "spent_time": AtLeastSeconds(0.5),
            "spent_cost": 0,
            "stopped": "interrupted",
            "fan_out": {
                "checks": {
                    "store": {},
                    "branches": {
                        node_name: {
                            "node": node_name,
                            "handoff": None,
                            "dropped_instruction": False,
                        }
                        for node_name in ("slow", "slower")
                    },
                }
            },
        }
        assert not is_run_lock_held(project)
        for pid_file in pid_files:
            wait_until_process_group_ends(int(pid_file.read_text()))
    finally:
        hang_cleanup_timer.cancel()
        # Kill the spawns, which loop forever.
        kill_spawn_process_groups()


def test_a_codex_node_run_stops_at_the_hard_time_limit(
    project: Path, fake_codex: None, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(project, "rework_hard_limit", {"defaults.harness": "codex"})
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, "SLEEP10")
    with pytest.raises(BudgetStop) as error_info:
        run_workflow("rework_hard_limit", workflow, "input", project)
    assert str(error_info.value) == "node 'plan': budget.time_hard of 0.3 s reached"
    assert mask_durations(capsys.readouterr().out) == (
        "plan: failure\nplan: budget\nbudget at plan · spent Ns\n"
    )


def test_cost_limit_stops_the_run_before_the_next_node(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    set_up_cost_run(project, 1.0)
    with pytest.raises(BudgetStop) as error_info:
        run_workflow("cost", load_workflow("cost", project), "input", project)
    assert str(error_info.value) == "node 'plan': budget.cost of 1 USD reached"
    assert mask_durations(capsys.readouterr().out) == (
        "plan: done\nbuild: budget\nbudget at build · spent Ns · $1.00\n"
    )
    [run_record] = list_run_records()
    assert read_project_state() == {
        "workflow": "cost",
        "run_record": str(run_record),
        "input": "input",
        "node": "build",
        "visits": {"plan": 1},
        "budget": {"cost": 1},
        "variables": {},
        "visit_budgets": {},
        "node_runs": {"plan": 1},
        "handoff": ["plan", "plan 0"],
        "spent_time": ANY_SPENT_SECONDS,
        "spent_cost": 1.0,
        "stopped": "budget",
        "reason": "node 'plan': budget.cost of 1 USD reached",
        "reached_budget": "budget.cost",
    }


@pytest.mark.parametrize(
    ("value_changes", "message"),
    [
        (
            [],
            "the run is at or past its cost limit of 1 USD; pass --add budget.cost=<usd> to resume",
        ),
        (
            [("add", "budget.cost", "0.25")],
            "the run is at or past its cost limit of 1.25 USD;"
            " pass --add budget.cost=<usd> to resume",
        ),
    ],
    ids=["no-add", "insufficient-add"],
)
def test_a_cost_stop_resume_needs_a_sufficient_add(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    value_changes: list[tuple[str, str, str]],
    message: str,
) -> None:
    write_workflow(project, "cost")
    write_previous_run(project, "cost", "build", "budget", spent_cost=1.5)
    entries_before = read_run_state_and_run_records_bytes()
    with pytest.raises(DecisionError) as error_info:
        resume_run(project, value_changes=value_changes)
    assert str(error_info.value) == message
    assert read_run_state_and_run_records_bytes() == entries_before
    assert capsys.readouterr().out == ""
    assert not is_run_lock_held(project)


def test_an_add_on_the_cost_limit_enters_the_node_and_accumulates(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "cost")
    write_previous_run(
        project,
        "cost",
        "build",
        "budget",
        visits={"plan": 1},
        handoff=["plan", "plan 0"],
        spent_cost=1.5,
        budget={"cost": 1.3},
    )
    queue_responses(project, build_outcome_response("done", cost=0.5))
    resume_run(project, value_changes=[("add", "budget.cost", "0.5")])
    assert mask_durations(capsys.readouterr().out) == "build: done\nEND · spent Ns · $2.00\n"
    assert read_spawn_prompts(project) == ["input\n\nHandoff from plan:\nplan 0"]
    state = read_project_state()
    assert state["visits"] == {"plan": 1, "build": 1}
    assert state["budget"] == {"cost": pytest.approx(1.8)}
    assert state["spent_cost"] == 2.0
    [resume_event] = find_journal_events("resume")
    assert resume_event["changed_values"] == {"budget.cost": pytest.approx(1.8)}

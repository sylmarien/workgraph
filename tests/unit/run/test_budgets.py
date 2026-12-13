"""Unit tests of visit limits, time budgets, and cost budgets."""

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
    find_event,
    list_run_records,
    read_node_run_file,
    read_project_journal,
    read_project_state,
    read_run_state_and_run_records_bytes,
)
from tests.util.workflow_files import (
    PLANNER_DEFINITION,
    write_agent,
    write_and_load_workflow,
    write_workflow,
)
from workgraph.harness.harness import NodeFailure
from workgraph.run import (
    BudgetStop,
    DecisionError,
    Escalation,
    compute_cost_limit,
    compute_time_limits,
    is_in_progress,
    resume_run,
    run_workflow,
)
from workgraph.workflow import load_workflow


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


def test_visit_limit_takes_the_limit_transition(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run_workflow("spin", write_and_load_workflow(project, "spin"), "input", project)
    assert mask_durations(capsys.readouterr().out) == "spin: pass\nspin: pass\nEND · spent Ns\n"
    state = read_project_state()
    assert state["node"] == "END"
    assert state["visits"] == {"spin": 2}
    [limit_event] = find_journal_events("limit")
    assert (limit_event["node"], limit_event["target"]) == ("spin", "END")


def test_visit_limit_without_limit_transition_escalates(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(project, "spin", {"nodes.spin.transitions.LIMIT": None})
    with pytest.raises(Escalation) as error_info:
        run_workflow("spin", workflow, "input", project)
    assert str(error_info.value) == (
        "node 'spin' reached its visit limit of 2 and has no LIMIT transition"
    )
    assert mask_durations(capsys.readouterr().out) == (
        "spin: pass\nspin: pass\nescalation at spin · spent Ns\n"
    )
    state = read_project_state()
    assert state["stopped"] == "escalation"
    assert state["reason"] == "node 'spin' reached its visit limit of 2 and has no LIMIT transition"
    assert state["visits"] == {"spin": 2}


def test_looping_limit_transitions_escalate(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(project, "spin", {"nodes.spin.transitions.LIMIT": "spin"})
    with pytest.raises(Escalation) as error_info:
        run_workflow("spin", workflow, "input", project)
    assert str(error_info.value) == (
        "node 'spin' reached its visit limit of 2 and its LIMIT transitions loop without running a node"
    )
    assert mask_durations(capsys.readouterr().out) == (
        "spin: pass\nspin: pass\nescalation at spin · spent Ns\n"
    )
    assert read_project_state()["stopped"] == "escalation"
    [limit_event] = find_journal_events("limit")
    assert (limit_event["node"], limit_event["target"]) == ("spin", "spin")


def test_reset_outcome_clears_the_visit_count(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run_workflow("reset", write_and_load_workflow(project, "reset"), "input", project)
    assert mask_durations(capsys.readouterr().out) == (
        "check: fail\ncheck: pass\nrecheck: fail\ncheck: fail\ncheck: pass\nrecheck: pass\n"
        "END · spent Ns\n"
    )
    assert read_project_state()["visits"] == {"check": 0, "recheck": 2}


def test_limit_trips_without_an_intervening_reset_outcome(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run_workflow(
        "spin_with_reset", write_and_load_workflow(project, "spin_with_reset"), "input", project
    )
    assert mask_durations(capsys.readouterr().out) == "spin: pass\nspin: pass\nEND · spent Ns\n"
    assert read_project_state()["visits"] == {"spin": 2}


def test_the_node_run_of_a_grace_entry_counts_one_visit(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "loop")
    write_previous_run(project, "loop", "check", "failure")
    resume_run(project)
    assert mask_durations(capsys.readouterr().out) == ("check: fail\ncheck: pass\nEND · spent Ns\n")
    assert read_project_state()["visits"] == {"check": 3}


def test_resume_after_a_failure_counts_one_visit_when_the_node_run_of_the_grace_entry_ends(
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


def test_sub_stops_a_visit_count_at_zero_and_takes_a_variable_below_zero(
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
    )
    resume_run(project, value_changes=[("sub", "check.visits", "5"), ("sub", "max_rounds", "5")])
    assert mask_durations(capsys.readouterr().out) == (
        "check: pass\nchecks/lint: pass\nchecks: pass\nEND · spent Ns\n"
    )
    assert read_project_state()["variables"] == {"max_rounds": -2}
    [resume_event] = find_journal_events("resume")
    assert resume_event["changed_values"] == {"check.visits": 0, "max_rounds": -2}


def test_a_resume_keeps_the_current_values_adds_a_newly_declared_value_and_drops_an_undeclared_one(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "value_names")
    write_previous_run(
        project,
        "value_names",
        "check",
        "failure",
        budget={"cost": 9, "time_hard": 60},
        variables={"gone": 1},
    )
    resume_run(project)
    assert mask_durations(capsys.readouterr().out) == (
        "check: pass\nchecks/lint: pass\nchecks: pass\nEND · spent Ns\n"
    )
    state = read_project_state()
    assert state["budget"] == {"cost": 9, "time_soft": 60}
    assert state["variables"] == {"max_rounds": 3}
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


def test_resume_after_an_escalation_runs_one_grace_entry_and_keeps_the_spent_cost_and_the_cost_limit(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project,
        "value_names",
        {
            "nodes.check": {
                "command": "true",
                "limits": {"visits": 1},
                "transitions": {"pass": "check", "fail": "END"},
            }
        },
    )
    write_previous_run(
        project,
        "value_names",
        "check",
        "escalation",
        visits={"check": 1},
        budget={"cost": 9},
        spent_cost=0.5,
    )
    with pytest.raises(Escalation) as error_info:
        resume_run(project)
    assert str(error_info.value) == (
        "node 'check' reached its visit limit of 1 and has no LIMIT transition"
    )
    assert mask_durations(capsys.readouterr().out) == (
        "check: pass\nescalation at check · spent Ns · $0.50\n"
    )
    state = read_project_state()
    assert state["visits"] == {"check": 2}
    assert state["spent_cost"] == 0.5
    assert state["budget"] == {"cost": 9, "time_soft": 60}
    assert not is_in_progress(project)


def test_resume_after_a_looping_limit_escalation_runs_one_grace_entry(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "spin", {"nodes.spin.transitions.LIMIT": "spin"})
    write_previous_run(project, "spin", "spin", "escalation", visits={"spin": 2})
    with pytest.raises(Escalation) as error_info:
        resume_run(project)
    assert str(error_info.value) == (
        "node 'spin' reached its visit limit of 2 and its LIMIT transitions loop without running a node"
    )
    assert mask_durations(capsys.readouterr().out) == "spin: pass\nescalation at spin · spent Ns\n"
    assert read_project_state()["visits"] == {"spin": 3}


def test_soft_limit_stops_the_run_before_the_next_node(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(BudgetStop) as error_info:
        run_workflow("soft", write_and_load_workflow(project, "soft"), "input", project)
    assert str(error_info.value) == "node 'wait': soft time limit of 0.1 s reached"
    assert mask_durations(capsys.readouterr().out) == (
        "wait: pass\nwait: budget\nbudget at wait · spent Ns\n"
    )
    [run_record] = list_run_records()
    assert read_project_state() == {
        "workflow": "soft",
        "run_record": str(run_record),
        "input": "input",
        "node": "wait",
        "visits": {"wait": 1},
        "budget": {"time_soft": 0.1},
        "variables": {},
        "node_runs": {"wait": 1},
        "spent_time": AtLeastSeconds(0.2),
        "spent_cost": 0,
        "stopped": "budget",
        "reason": "node 'wait': soft time limit of 0.1 s reached",
    }
    assert not is_in_progress(project)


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
    assert str(error_info.value) == "node 'wait': soft time limit of 0.1 s reached"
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
        "node_runs": {"plan": 1},
        "spent_time": AtLeastSeconds(0.2),
        "spent_cost": 0,
        "stopped": "budget",
        "reason": "node 'wait': soft time limit of 0.1 s reached",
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
    )
    queue_responses(project, build_outcome_response("done"))
    resume_run(project, value_changes=[("add", "budget.time_soft", "1")])
    assert mask_durations(capsys.readouterr().out) == "build: done\nEND · spent Ns\n"
    assert read_spawn_prompts(project) == ["input\n\nHandoff from plan:\nSplit the work in two."]
    assert read_project_state()["node"] == "END"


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
            "failure",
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
    ids=["soft-budget", "hard-failure", "soft-interrupted", "hard-interrupted"],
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
    assert not is_in_progress(project)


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
        ("hard", HARD_WITH_TRUE_OVERRIDES, "failure", "time_hard", 1.3),
        ("soft", SOFT_TO_END_OVERRIDES, "interrupted", "time_soft", 1.1),
        ("hard", HARD_WITH_TRUE_OVERRIDES, "interrupted", "time_hard", 1.3),
    ],
    ids=["soft-budget", "hard-failure", "soft-interrupted", "hard-interrupted"],
)
def test_resume_at_or_past_a_time_limit_runs_with_an_add_as_a_grace_entry(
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


def test_a_budget_stop_resume_with_an_add_enters_the_node_as_a_grace_entry(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "soft")
    write_previous_run(project, "soft", "wait", "budget", spent_time=0.2)
    with pytest.raises(BudgetStop) as error_info:
        resume_run(project, value_changes=[("add", "budget.time_soft", "0.25")])
    assert str(error_info.value) == "node 'wait': soft time limit of 0.35 s reached"
    assert mask_durations(capsys.readouterr().out) == (
        "wait: pass\nwait: budget\nbudget at wait · spent Ns\n"
    )
    state = read_project_state()
    assert state["visits"] == {"wait": 2}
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


def test_hard_limit_cuts_the_node_run_as_a_failure(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(project, "hard")
    with pytest.raises(NodeFailure) as error_info:
        run_workflow("hard", workflow, "input", project)
    assert str(error_info.value) == "node 'wait': hard time limit of 0.3 s reached"
    assert mask_durations(capsys.readouterr().out) == "wait: failure\nfailure at wait · spent Ns\n"
    [run_record] = list_run_records()
    assert read_project_state() == {
        "workflow": "hard",
        "run_record": str(run_record),
        "input": "input",
        "node": "wait",
        "visits": {},
        "budget": {"time_hard": 0.3},
        "variables": {},
        "node_runs": {"wait": 1},
        "spent_time": AtLeastSeconds(0.3),
        "spent_cost": 0,
        "stopped": "failure",
        "reason": "node 'wait': hard time limit of 0.3 s reached",
    }
    assert not is_in_progress(project)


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
        with pytest.raises(NodeFailure) as error_info:
            run_workflow("hard", workflow, "input", project)
        assert str(error_info.value) == "node 'wait': hard time limit of 0.3 s reached"
        assert mask_durations(capsys.readouterr().out) == (
            "wait: failure\nfailure at wait · spent Ns\n"
        )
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
    with pytest.raises(NodeFailure) as error_info:
        run_workflow("hard", workflow, "input", project)
    assert str(error_info.value) == "node 'wait': hard time limit of 0.3 s reached"
    assert mask_durations(capsys.readouterr().out) == "wait: failure\nfailure at wait · spent Ns\n"
    [stop_event] = find_journal_events("stop")
    assert (stop_event["reason"], stop_event["node"]) == ("failure", "wait")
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
    with pytest.raises(NodeFailure) as error_info:
        run_workflow("hard", workflow, "input", project)
    assert str(error_info.value) == "node 'wait': hard time limit of 0.3 s reached"
    assert mask_durations(capsys.readouterr().out) == "wait: failure\nfailure at wait · spent Ns\n"
    assert read_node_run_file("wait#1", "stdout") == "interrupted\n"
    [stop_event] = find_journal_events("stop")
    assert (stop_event["reason"], stop_event["node"]) == ("failure", "wait")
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
        with pytest.raises(NodeFailure) as error_info:
            run_workflow("hard", workflow, "input", project)
        assert str(error_info.value) == "node 'wait': hard time limit of 0.3 s reached"
        assert mask_durations(capsys.readouterr().out) == (
            "wait: failure\nfailure at wait · spent Ns\n"
        )
        [stop_event] = find_journal_events("stop")
        assert (stop_event["reason"], stop_event["node"]) == ("failure", "wait")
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
            "node_runs": {"wait": 1},
            "spent_time": AtLeastSeconds(0.3),
            "spent_cost": 0,
            "stopped": "interrupted",
        }
        assert not is_in_progress(project)
        wait_until_process_group_ends(int(spawn_pid_file.read_text()))
    finally:
        # Kill the spawn, which loops forever.
        if spawn_pid_file.exists():
            with suppress(ProcessLookupError):
                os.killpg(int(spawn_pid_file.read_text()), signal.SIGKILL)


def test_fanned_out_node_run_cut_by_the_hard_limit_fails_and_the_run_stops_before_the_next_node(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(project, "sleeps_hard_limit")
    with pytest.raises(BudgetStop) as error_info:
        run_workflow("sleeps_hard_limit", workflow, "input", project)
    assert str(error_info.value) == "node 'checks': hard time limit of 0.5 s reached"
    assert sorted(mask_durations(capsys.readouterr().out).splitlines()) == [
        "budget at checks · spent Ns",
        "checks/slow: fail",
        "checks/slower: pass",
        "checks: budget",
        "checks: fail",
    ]
    assert find_event(project, "slow#1", "end")["failure"] == (
        "node 'slow': hard time limit of 0.5 s reached"
    )
    state = read_project_state()
    assert state["stopped"] == "budget"
    assert state["spent_time"] == AtLeastSeconds(0.5)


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
            "node_runs": {"checks": 1, "slow": 1, "slower": 1},
            "spent_time": AtLeastSeconds(0.5),
            "spent_cost": 0,
            "stopped": "interrupted",
        }
        assert not is_in_progress(project)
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
    with pytest.raises(NodeFailure) as error_info:
        run_workflow("rework_hard_limit", workflow, "input", project)
    assert str(error_info.value) == "node 'plan': hard time limit of 0.3 s reached"
    assert mask_durations(capsys.readouterr().out) == "plan: failure\nfailure at plan · spent Ns\n"


def test_cost_limit_stops_the_run_before_the_next_node(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    set_up_cost_run(project, 1.0)
    with pytest.raises(BudgetStop) as error_info:
        run_workflow("cost", load_workflow("cost", project), "input", project)
    assert str(error_info.value) == "node 'build': cost limit of 1 USD reached"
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
        "node_runs": {"plan": 1},
        "handoff": ["plan", "plan 0"],
        "spent_time": ANY_SPENT_SECONDS,
        "spent_cost": 1.0,
        "stopped": "budget",
        "reason": "node 'build': cost limit of 1 USD reached",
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
    assert not is_in_progress(project)


def test_an_add_on_the_cost_limit_enters_the_node_as_a_grace_entry_and_accumulates(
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

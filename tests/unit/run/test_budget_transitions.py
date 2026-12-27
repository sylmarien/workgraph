"""Unit tests of budget transitions and CONTINUE."""

import json
from pathlib import Path
from typing import Any

import pytest

from tests.util.harness_output import (
    build_claude_session_event,
    build_outcome_response,
    find_flag_value,
    queue_agent_responses,
    queue_responses,
    read_agent_prompts,
    read_spawn_argv,
)
from tests.util.journal_events import write_previous_run
from tests.util.processes import (
    build_interrupt_once_command,
    list_progress_lines,
    mask_durations,
    write_executable,
)
from tests.util.run_records import (
    build_command_handoff,
    find_event,
    find_event_index,
    list_run_records,
    list_start_handoffs_after_the_resume,
    read_journal_events,
    read_project_journal,
    read_project_journal_events,
    read_project_state,
)
from tests.util.workflow_files import write_and_load_workflow, write_workflow
from workgraph.harness.harness import NodeFailure
from workgraph.run import BudgetStop, Park, resume_run, run_workflow

SOFT_LIMIT_ADD = [("add", "budget.time_soft", "1h")]
HARD_LIMIT_ADD = [("add", "budget.time_hard", "1h")]
CONTINUE_WITH_AN_HOUR = [{"to": "CONTINUE", "add": {"budget.time_hard": 3600}}]


def read_start_handoff(project: Path, node_run_name: str) -> object:
    """Return the handoff of the start event of the node run."""
    return find_event(project, node_run_name, "start")["handoff"]


def build_failure_handoff_of_a(run_record: Path) -> str:
    """Return the handoff of the failed node run a#1 of soft_budget_note."""
    return f"sh -c 'sleep 0.2; exit 1'\nexit 1 -> fail\n{run_record}/a#1.stdout\n{run_record}/a#1.stderr"


def write_run_at_wait(
    project: Path, stop_reason: str, dropped_instruction: bool = False, **state_fields: Any
) -> None:
    """Write the run of hard_budget_fan at wait, whose run state holds checks as continue.

    In the fan-out of checks, the branch of review has no outcome and the branch of test gave pass.
    """
    handoff = ["first", "first failed"]
    review_entry = {
        "node": "review",
        "handoff": handoff,
        "dropped_instruction": dropped_instruction,
    }
    branches = {"review": review_entry, "test": {"outcome": "pass", "block": "test: pass"}}
    write_previous_run(
        project,
        "hard_budget_fan",
        "wait",
        stop_reason,
        handoff=handoff,
        fan_out={"checks": {"store": {}, "branches": branches}},
        **{"continue": {"node": "checks", "handoff": handoff}},
        **state_fields,
    )


def write_parked_budget_gate(project: Path, overrides: dict[str, object] | None = None) -> None:
    """Write the run of soft_budget_gate parked at approve-more on the way to next."""
    write_workflow(project, "soft_budget_gate", overrides)
    continued: dict[str, Any] = {"continue": {"node": "next", "handoff": ["first", "first failed"]}}
    write_previous_run(
        project,
        "soft_budget_gate",
        "approve-more",
        "gate",
        budget={"time_soft": 0.1},
        handoff=["first", "first failed"],
        spent_time=0.2,
        **continued,
    )


def test_a_reached_limit_with_a_budget_transition_writes_the_budget_event_and_enters_the_target_with_the_handoff(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(project, "soft_budget_gate")
    with pytest.raises(Park):
        run_workflow("soft_budget_gate", workflow, "input", project)
    [run_record] = list_run_records()
    first_handoff = (
        f"sh -c 'sleep 0.2; exit 1'\nexit 1 -> fail\n"
        f"{run_record}/first#1.stdout\n{run_record}/first#1.stderr"
    )
    assert mask_durations(capsys.readouterr().out) == (
        "first: fail\napprove-more: parked\n"
        "parked at approve-more: The soft time limit is reached. Add 1 hour? · spent Ns\n"
        "decisions: accept, reject (--feedback)\n"
        f"Review material from first:\n{first_handoff}\n"
    )
    [budget_event] = [event for event in read_journal_events() if event["event"] == "budget"]
    assert budget_event == {
        "event": "budget",
        "node": "first",
        "budget": "budget.time_soft",
        "target": "approve-more",
    }
    state = read_project_state()
    assert (state["node"], state["stopped"]) == ("approve-more", "gate")
    assert state["handoff"] == ["first", first_handoff]
    assert state["continue"] == {"node": "next", "handoff": ["first", first_handoff]}


def test_an_accept_to_continue_enters_the_continue_node_with_the_handoff_of_continue(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_parked_budget_gate(project)
    resume_run(project, decision="accept")
    assert mask_durations(capsys.readouterr().out) == (
        "approve-more: accept\nnext: pass\nEND · spent Ns\n"
    )
    [resume_event] = [event for event in read_journal_events() if event["event"] == "resume"]
    assert resume_event == {
        "event": "resume",
        "decision": "accept",
        "tone": "success",
        "feedback": None,
        "target": "next",
        "changed_values": {"budget.time_soft": 3600.1},
    }
    assert read_start_handoff(project, "next#1") == {"source": "first", "text": "first failed"}
    state = read_project_state()
    assert state["node"] == "END"
    assert state["budget"] == {"time_soft": 3600.1}
    assert "continue" not in state


@pytest.mark.parametrize(
    ("overrides", "decision", "tone"),
    [
        pytest.param(
            {"nodes.approve-more.transitions.reject": "CONTINUE"},
            "reject",
            "attention",
            id="default-reject",
        ),
        pytest.param(
            {
                "nodes.approve-more": {
                    "gate": "Add 1 hour?",
                    "outcomes": [{"name": "extend", "feedback": True}],
                    "transitions": {"extend": "CONTINUE"},
                }
            },
            "extend",
            "neutral",
            id="declared-decision",
        ),
    ],
)
def test_a_decision_with_feedback_to_continue_delivers_the_handoff_of_continue_and_not_the_feedback(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    overrides: dict[str, object],
    decision: str,
    tone: str,
) -> None:
    write_parked_budget_gate(project, overrides)
    resume_run(project, decision=decision, feedback="no", value_changes=SOFT_LIMIT_ADD)
    assert mask_durations(capsys.readouterr().out) == (
        f"approve-more: {decision}\nnext: pass\nEND · spent Ns\n"
    )
    [resume_event] = [event for event in read_journal_events() if event["event"] == "resume"]
    assert resume_event == {
        "event": "resume",
        "decision": decision,
        "tone": tone,
        "feedback": "no",
        "target": "next",
        "changed_values": {"budget.time_soft": 3600.1},
    }
    assert read_start_handoff(project, "next#1") == {"source": "first", "text": "first failed"}
    assert "continue" not in read_project_state()


def test_a_reject_to_another_node_delivers_the_feedback_and_drops_continue(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_parked_budget_gate(project)
    resume_run(project, decision="reject", feedback="no", value_changes=SOFT_LIMIT_ADD)
    assert mask_durations(capsys.readouterr().out) == (
        "approve-more: reject\nnext: pass\nEND · spent Ns\n"
    )
    [resume_event] = [event for event in read_journal_events() if event["event"] == "resume"]
    assert resume_event == {
        "event": "resume",
        "decision": "reject",
        "tone": "attention",
        "feedback": "no",
        "changed_values": {"budget.time_soft": 3600.1},
    }
    assert read_start_handoff(project, "next#1") == {
        "source": "approve-more",
        "text": '{"received": "first failed", "feedback": "no"}',
    }
    assert "continue" not in read_project_state()


def test_a_node_run_whose_outcome_chooses_end_takes_no_budget_transition(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(
        project, "soft_budget_note", {"nodes.a.transitions.fail": "END"}
    )
    run_workflow("soft_budget_note", workflow, "input", project)
    assert mask_durations(capsys.readouterr().out) == "a: fail\nEND · spent Ns\n"
    assert read_project_journal_events(project, "budget") == []
    assert "continue" not in read_project_state()


def test_a_budget_transition_to_end_ends_the_run(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(
        project,
        "soft_budget_note",
        {"budget.transitions.time_soft": "END", "nodes.note": None},
    )
    run_workflow("soft_budget_note", workflow, "input", project)
    assert mask_durations(capsys.readouterr().out) == "a: fail\nEND · spent Ns\n"
    [budget_event] = [event for event in read_journal_events() if event["event"] == "budget"]
    assert budget_event == {
        "event": "budget",
        "node": "a",
        "budget": "budget.time_soft",
        "target": "END",
    }
    state = read_project_state()
    assert state["node"] == "END"
    assert "continue" not in state
    assert "reached_budget" not in state


def test_a_reached_cost_limit_takes_the_cost_budget_transition(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(
        project,
        "soft_budget_note",
        {
            "budget": {"cost": 1, "transitions": {"cost": "note"}},
            "nodes.a.command": "false",
            "nodes.a.transitions.fail": [{"to": "b", "set": {"budget": {"cost": 0}}}],
            "nodes.note.transitions.pass": [{"to": "b", "add": {"budget": {"cost": 1}}}],
        },
    )
    run_workflow("soft_budget_note", workflow, "input", project)
    assert mask_durations(capsys.readouterr().out) == (
        "a: fail\nnote: pass\nb: pass\nEND · spent Ns\n"
    )
    [budget_event] = [event for event in read_journal_events() if event["event"] == "budget"]
    assert budget_event == {
        "event": "budget",
        "node": "a",
        "budget": "budget.cost",
        "target": "note",
    }


@pytest.mark.parametrize(
    ("overrides", "message", "reached_budget"),
    [
        pytest.param(
            {},
            "node 'note': budget.time_soft of 0.1 s reached",
            "budget.time_soft",
            id="the-budget-of-the-transition",
        ),
        pytest.param(
            {
                "budget": {
                    "time_soft": 0.1,
                    "cost": 1,
                    "transitions": {"time_soft": "note", "cost": "END"},
                },
                "nodes.note.transitions.pass": [
                    {
                        "to": "b",
                        "add": {"budget": {"time_soft": 3600}},
                        "set": {"budget": {"cost": 0}},
                    }
                ],
            },
            "node 'note': budget.cost of 0 USD reached",
            "budget.cost",
            id="another-budget-with-a-transition",
        ),
    ],
)
def test_a_reached_budget_at_the_end_of_the_node_run_of_the_target_gives_the_budget_stop(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    overrides: dict[str, object],
    message: str,
    reached_budget: str,
) -> None:
    workflow = write_and_load_workflow(project, "soft_budget_note", overrides)
    with pytest.raises(BudgetStop) as error_info:
        run_workflow("soft_budget_note", workflow, "input", project)
    assert str(error_info.value) == message
    assert mask_durations(capsys.readouterr().out) == (
        "a: fail\nnote: pass\nb: budget\nbudget at b · spent Ns\n"
    )
    state = read_project_state()
    assert (state["node"], state["stopped"], state["reason"], state["reached_budget"]) == (
        "b",
        "budget",
        message,
        reached_budget,
    )
    assert state["node_runs"] == {"a": 1, "note": 1}
    [run_record] = list_run_records()
    assert state["handoff"] == ["a", build_failure_handoff_of_a(run_record)]
    assert "continue" not in state


def test_a_failure_of_the_node_run_of_the_target_keeps_continue(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(
        project, "soft_budget_note", {"nodes.note.command": "no-such-command"}
    )
    with pytest.raises(NodeFailure):
        run_workflow("soft_budget_note", workflow, "input", project)
    assert mask_durations(capsys.readouterr().out) == (
        "a: fail\nnote: failure\nfailure at note · spent Ns\n"
    )
    state = read_project_state()
    assert state["node"] == "note"
    [run_record] = list_run_records()
    handoff_of_a = ["a", build_failure_handoff_of_a(run_record)]
    assert state["handoff"] == handoff_of_a
    assert state["continue"] == {"node": "b", "handoff": handoff_of_a}


def test_a_target_that_transitions_to_continue_enters_the_continue_node_with_the_handoff_of_continue(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(
        project,
        "soft_budget_note",
        {
            "nodes.note.command": "false",
            "nodes.note.transitions.fail": [
                {"to": "CONTINUE", "add": {"budget": {"time_soft": 3600}}}
            ],
        },
    )
    run_workflow("soft_budget_note", workflow, "input", project)
    assert mask_durations(capsys.readouterr().out) == (
        "a: fail\nnote: fail\nb: pass\nEND · spent Ns\n"
    )
    end_event = find_event(project, "note#1", "end")
    assert (end_event["target"], end_event["changed_values"]) == (
        "b",
        {"budget.time_soft": 3600.1},
    )
    [run_record] = list_run_records()
    assert read_start_handoff(project, "b#1") == {
        "source": "a",
        "text": build_failure_handoff_of_a(run_record),
    }
    assert "continue" not in read_project_state()


def test_the_chosen_transition_entry_of_a_budget_transition_changes_values_before_the_target_runs(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(
        project,
        "soft_budget_note",
        {
            "budget.transitions.time_soft": [
                {
                    "when": "spent_time < 3600",
                    "to": "note",
                    "add": {"budget": {"time_soft": 3600}},
                },
                {"to": "END"},
            ]
        },
    )
    run_workflow("soft_budget_note", workflow, "input", project)
    assert mask_durations(capsys.readouterr().out) == (
        "a: fail\nnote: pass\nb: pass\nEND · spent Ns\n"
    )
    [budget_event] = [event for event in read_journal_events() if event["event"] == "budget"]
    assert budget_event == {
        "event": "budget",
        "node": "a",
        "budget": "budget.time_soft",
        "target": "note",
        "changed_values": {"budget.time_soft": 3600.1},
    }
    assert read_project_state()["budget"] == {"time_soft": 3600.1}


def test_the_hard_limit_kill_takes_the_time_hard_budget_transition_and_continue_runs_the_killed_node_again(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(project, "hard_budget_wait")
    run_workflow("hard_budget_wait", workflow, "input", project)
    assert mask_durations(capsys.readouterr().out) == (
        "first: fail\nslow: failure\nwait: pass\nslow: pass\nEND · spent Ns\n"
    )
    journal = read_project_journal()
    [budget_event] = read_project_journal_events(project, "budget")
    assert (budget_event["node"], budget_event["budget"], budget_event["target"]) == (
        "slow",
        "budget.time_hard",
        "wait",
    )
    positions = [
        find_event_index(journal, "slow#1", "end"),
        journal.index(budget_event),
        find_event_index(journal, "wait#1", "end"),
        find_event_index(journal, "slow#2", "end"),
    ]
    assert positions == sorted(positions)
    for node_run_name in ("wait#1", "slow#2"):
        assert find_event(project, node_run_name, "start")["handoff"]["source"] == "first"
    state = read_project_state()
    assert state["visits"] == {"first": 1, "wait": 1, "slow": 1}
    assert "continue" not in state


def test_the_continue_node_after_a_hard_limit_kill_resumes_the_agent_session_of_the_killed_node_run(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(project, "hard_budget_agent")
    queue_responses(
        project,
        build_claude_session_event("plan-1") + "\tSLEEP10",
        build_outcome_response("done"),
    )
    run_workflow("hard_budget_agent", workflow, "input", project)
    assert mask_durations(capsys.readouterr().out) == (
        "plan: failure\nwait: pass\nplan: done\nEND · spent Ns\n"
    )
    assert [
        find_flag_value(argv, "--resume") if "--resume" in argv else None
        for argv in read_spawn_argv(project)
    ] == [None, "plan-1"]
    assert find_event(project, "plan#2", "start")["session"] == "plan-1"


def test_a_hard_limit_kill_in_a_fan_out_takes_the_budget_transition_and_continue_starts_only_the_killed_branch(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(project, "hard_budget_fan")
    killed_response = json.dumps({"type": "result", "total_cost_usd": 0.5}) + "\tSLEEP10"
    queue_agent_responses(
        project,
        "reviewer",
        build_claude_session_event("review-1") + "\t" + killed_response,
        build_outcome_response("pass"),
    )
    queue_agent_responses(project, "tester", build_outcome_response("pass", cost=0.25))
    run_workflow("hard_budget_fan", workflow, "input", project)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "first: fail",
        "checks/review: failure",
        "checks/test: pass",
        "checks: failure",
        "wait: pass",
        "checks/review: pass",
        "checks: pass",
        "END · spent Ns · $0.75",
    ]
    assert captured.err == ""
    [budget_event] = read_project_journal_events(project, "budget")
    assert (budget_event["node"], budget_event["budget"], budget_event["target"]) == (
        "checks",
        "budget.time_hard",
        "wait",
    )
    first_handoff = {
        "source": "first",
        "text": build_command_handoff("false", 1, "fail", "first#1"),
    }
    for node_run_name in ("checks#2", "review#2"):
        assert read_start_handoff(project, node_run_name) == first_handoff
    assert find_event(project, "checks#2", "start")["kept_branches"] == {"test": "pass"}
    assert read_project_state()["node_runs"] == {
        "first": 1,
        "checks": 2,
        "review": 2,
        "test": 1,
        "wait": 1,
    }
    assert find_event(project, "review#2", "start")["session"] == "review-1"
    assert find_event(project, "checks#1", "end")["cost"] == 0.75
    state = read_project_state()
    assert state["visits"] == {"first": 1, "wait": 1, "checks": 1, "review": 1, "test": 1}
    assert "continue" not in state
    assert "fan_out" not in state


def test_a_map_node_that_its_own_time_hard_budget_transition_targets_starts_only_the_branches_without_an_outcome(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(
        project,
        "hard_budget_fan",
        {"budget.transitions.time_hard": "checks", "nodes.wait": None},
    )
    queue_agent_responses(project, "reviewer", "SLEEP10", build_outcome_response("pass"))
    queue_agent_responses(project, "tester", build_outcome_response("pass"))
    run_workflow("hard_budget_fan", workflow, "input", project)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "first: fail",
        "checks/review: failure",
        "checks/test: pass",
        "checks: failure",
        "checks/review: pass",
        "checks: pass",
        "END · spent Ns",
    ]
    assert captured.err == ""
    [budget_event] = read_project_journal_events(project, "budget")
    assert (budget_event["budget"], budget_event["target"]) == ("budget.time_hard", "checks")
    first_handoff = {
        "source": "first",
        "text": build_command_handoff("false", 1, "fail", "first#1"),
    }
    for node_run_name in ("checks#2", "review#2"):
        assert read_start_handoff(project, node_run_name) == first_handoff
    assert read_project_state()["node_runs"] == {"first": 1, "checks": 2, "review": 2, "test": 1}
    assert "continue" not in read_project_state()


@pytest.mark.parametrize(
    ("wait_node", "stop_reason", "resume_arguments", "wait_line"),
    [
        pytest.param(
            {
                "gate": "Add an hour?",
                "transitions": {"accept": CONTINUE_WITH_AN_HOUR, "reject": "END"},
            },
            "gate",
            {"decision": "accept"},
            "wait: accept",
            id="decision",
        ),
        pytest.param(
            {
                "agent": "waiter",
                "outcomes": ["pass"],
                "transitions": {"pass": CONTINUE_WITH_AN_HOUR},
            },
            "failure",
            {"outcome": "pass"},
            "wait: pass",
            id="outcome",
        ),
    ],
)
def test_a_resume_that_chooses_continue_goes_on_with_the_fan_out_of_the_continue_node(
    project: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    wait_node: dict[str, object],
    stop_reason: str,
    resume_arguments: dict[str, Any],
    wait_line: str,
) -> None:
    write_workflow(project, "hard_budget_fan", {"nodes.wait": wait_node})
    write_run_at_wait(project, stop_reason)
    queue_agent_responses(project, "reviewer", build_outcome_response("pass"))
    resume_run(project, **resume_arguments)
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == (
        f"{wait_line}\nchecks/review: pass\nchecks: pass\nEND · spent Ns\n"
    )
    assert captured.err == ""
    assert list(list_start_handoffs_after_the_resume(project)) == ["checks#1", "review#1"]
    assert find_event(project, "checks#1", "start")["kept_branches"] == {"test": "pass"}
    assert read_start_handoff(project, "review#1") == {"source": "first", "text": "first failed"}
    state = read_project_state()
    assert state["node"] == "END"
    assert "continue" not in state
    assert "fan_out" not in state


def test_a_decision_that_chooses_another_transition_than_continue_drops_the_fan_out_of_the_continue_node(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project,
        "hard_budget_fan",
        {
            "nodes.wait": {
                "gate": "Add an hour?",
                "transitions": {"accept": CONTINUE_WITH_AN_HOUR, "reject": "checks"},
            }
        },
    )
    write_run_at_wait(project, "gate")
    queue_agent_responses(project, "reviewer", build_outcome_response("pass"))
    queue_agent_responses(project, "tester", build_outcome_response("pass"))
    resume_run(project, decision="reject", feedback="no")
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "wait: reject",
        "checks/review: pass",
        "checks/test: pass",
        "checks: pass",
        "END · spent Ns",
    ]
    assert captured.err == ""
    assert sorted(list_start_handoffs_after_the_resume(project)) == [
        "checks#1",
        "review#1",
        "test#1",
    ]
    assert "kept_branches" not in find_event(project, "checks#1", "start")
    feedback_handoff = json.dumps({"received": "first failed", "feedback": "no"})
    assert read_start_handoff(project, "checks#1") == {"source": "wait", "text": feedback_handoff}
    state = read_project_state()
    assert state["node"] == "END"
    assert "continue" not in state
    assert "fan_out" not in state


@pytest.mark.parametrize(
    "wait_target",
    [pytest.param("checks", id="directly"), pytest.param("first", id="through-another-node")],
)
def test_a_transition_other_than_continue_that_leads_to_the_map_node_starts_a_new_fan_out(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str], wait_target: str
) -> None:
    workflow = write_and_load_workflow(
        project,
        "hard_budget_fan",
        {"nodes.wait.transitions.pass": [{"to": wait_target, "add": {"budget.time_hard": 3600}}]},
    )
    queue_agent_responses(project, "reviewer", "SLEEP10", build_outcome_response("pass"))
    queue_agent_responses(
        project, "tester", build_outcome_response("pass"), build_outcome_response("pass")
    )
    run_workflow("hard_budget_fan", workflow, "input", project)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "first: fail",
        "checks/review: failure",
        "checks/test: pass",
        "checks: failure",
        "wait: pass",
        *(["first: fail"] if wait_target == "first" else []),
        "checks/review: pass",
        "checks/test: pass",
        "checks: pass",
        "END · spent Ns",
    ]
    assert captured.err == ""
    assert "kept_branches" not in find_event(project, "checks#2", "start")
    state: dict[str, Any] = read_project_state()
    assert (state["visits"]["review"], state["visits"]["test"]) == (1, 2)
    assert "continue" not in state
    assert "fan_out" not in state


def test_a_budget_stop_after_continue_keeps_the_fan_out_for_the_resume(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(
        project, "hard_budget_fan", {"nodes.wait.transitions.pass": "CONTINUE"}
    )
    queue_agent_responses(project, "reviewer", "SLEEP10", build_outcome_response("pass"))
    queue_agent_responses(project, "tester", build_outcome_response("pass"))
    with pytest.raises(BudgetStop):
        run_workflow("hard_budget_fan", workflow, "input", project)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "first: fail",
        "checks/review: failure",
        "checks/test: pass",
        "checks: failure",
        "wait: pass",
        "checks: budget",
        "budget at checks · spent Ns",
    ]
    assert captured.err == ""
    first_handoff = build_command_handoff("false", 1, "fail", "first#1")
    state = read_project_state()
    assert (state["node"], state["stopped"]) == ("checks", "budget")
    assert "continue" not in state
    assert state["fan_out"] == {
        "checks": {
            "store": {},
            "branches": {
                "review": {
                    "node": "review",
                    "handoff": ["first", first_handoff],
                    "dropped_instruction": False,
                },
                "test": {"outcome": "pass", "block": "test: pass"},
            },
        }
    }
    resume_run(project, value_changes=HARD_LIMIT_ADD)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "checks/review: pass",
        "checks: pass",
        "END · spent Ns",
    ]
    assert captured.err == ""
    assert find_event(project, "checks#2", "start")["kept_branches"] == {"test": "pass"}
    assert "fan_out" not in read_project_state()


@pytest.mark.parametrize(
    ("estimate_command", "stop_error", "stop_lines"),
    [
        pytest.param(
            build_interrupt_once_command("measure#1"),
            KeyboardInterrupt,
            ["extension/measure: pass", "interrupted at extension · spent Ns"],
            id="interrupt",
        ),
        pytest.param(
            "./run-estimate",
            Park,
            [
                "extension/estimate: failure",
                "extension/measure: pass",
                "extension: broken",
                "ask-human: parked",
                "parked at ask-human from extension: Repair the estimate, then resume. · spent Ns",
                "Review material from extension:",
                "measure: pass",
                "",
                "estimate: FAILURE",
                "node 'estimate': spawn failure: [Errno 2] No such file or directory:"
                " './run-estimate'",
            ],
            id="park-through-failure",
        ),
    ],
)
def test_two_map_nodes_each_go_on_with_their_own_fan_out(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    estimate_command: str,
    stop_error: type[BaseException],
    stop_lines: list[str],
) -> None:
    workflow = write_and_load_workflow(
        project, "two_fan_outs", {"nodes.estimate.command": estimate_command}
    )
    with pytest.raises(stop_error):
        run_workflow("two_fan_outs", workflow, "input", project)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "checks/lint: pass",
        "checks/test: failure",
        "checks: failure",
        *stop_lines,
    ]
    assert captured.err == ""
    stopped_state: dict[str, Any] = read_project_state()
    assert sorted(stopped_state["fan_out"]) == ["checks", "extension"]
    # The command of estimate in the park case runs this executable.
    write_executable(project / "run-estimate", "#!/bin/sh\n")
    resume_run(project, value_changes=HARD_LIMIT_ADD)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "extension/estimate: pass",
        "extension: pass",
        "checks/test: pass",
        "checks: pass",
        "END · spent Ns",
    ]
    assert captured.err == ""
    assert list(list_start_handoffs_after_the_resume(project)) == [
        "extension#2",
        "estimate#2",
        "checks#2",
        "test#2",
    ]
    assert find_event(project, "extension#2", "start")["kept_branches"] == {"measure": "pass"}
    assert find_event(project, "checks#2", "start")["kept_branches"] == {"lint": "pass"}
    state = read_project_state()
    assert "continue" not in state
    assert "fan_out" not in state


def test_a_branch_reads_the_slot_of_another_branch_from_the_start_of_the_fan_out_after_continue(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "slot_review")
    write_previous_run(
        project,
        "slot_review",
        "review",
        "failure",
        store={"spec-review": "Report R1", "test-review": "Tests T1"},
    )
    queue_agent_responses(
        project, "spec-review", build_outcome_response("pass", handoff="Report R2")
    )
    queue_agent_responses(
        project, "test-review", build_outcome_response("pass", handoff="Tests T2")
    )
    queue_agent_responses(project, "note", build_outcome_response("pass", handoff="N1"))
    resume_run(project)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "review/spec-review/validate-spec-review: failure",
        "review/spec-review: pass",
        "review/test-review: pass",
        "review: failure",
        "note: pass",
        "review/spec-review/validate-spec-review: pass",
        "review: pass",
        "END · spent Ns",
    ]
    assert captured.err == ""
    assert find_event(project, "validate-spec-review#2", "start")["store"] == {
        "spec-review": "Report R2",
        "test-review": "Tests T1",
        "note": "N1",
    }
    assert read_project_state()["store"] == {
        "spec-review": "Report R2",
        "test-review": "Tests T2",
        "note": "N1",
    }


def test_a_park_of_the_target_of_a_budget_transition_at_a_steer_node_keeps_the_fan_out_of_the_continue_node(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(project, "slot_review")
    queue_agent_responses(
        project, "spec-review", build_outcome_response("pass", handoff="Report R2")
    )
    queue_agent_responses(
        project, "test-review", build_outcome_response("pass", handoff="Tests T2")
    )
    queue_agent_responses(
        project,
        "note",
        build_outcome_response("fail"),
        build_outcome_response("pass", handoff="N1"),
    )
    with pytest.raises(Park):
        run_workflow("slot_review", workflow, "input", project)
    capsys.readouterr()
    parked_state: dict[str, Any] = read_project_state()
    assert (parked_state["node"], parked_state["stopped"]) == ("ask-human", "steer")
    assert parked_state["continue"]["node"] == "review"
    assert list(parked_state["fan_out"]) == ["review"]
    resume_run(project, value_changes=HARD_LIMIT_ADD)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "note: pass",
        "review/spec-review/validate-spec-review: pass",
        "review: pass",
        "END · spent Ns",
    ]
    assert captured.err == ""
    assert list(list_start_handoffs_after_the_resume(project)) == [
        "note#2",
        "review#2",
        "validate-spec-review#2",
    ]
    assert find_event(project, "review#2", "start")["kept_branches"] == {"test-review": "pass"}
    state = read_project_state()
    assert "continue" not in state
    assert "fan_out" not in state


def test_a_new_instruction_that_the_target_of_a_budget_transition_forwards_reaches_a_branch_that_dropped_an_earlier_one(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "hard_budget_fan")
    write_run_at_wait(project, "failure", dropped_instruction=True, instruction="Old")
    queue_agent_responses(project, "reviewer", build_outcome_response("pass"))
    resume_run(project, instruction="New")
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == (
        "wait: pass\nchecks/review: pass\nchecks: pass\nEND · spent Ns\n"
    )
    assert captured.err == ""
    assert read_agent_prompts(project, "reviewer") == [
        "input\n\nHandoff from first:\nfirst failed\n\nInstruction from the human:\nNew"
    ]
    state = read_project_state()
    assert "instruction" not in state
    assert "fan_out" not in state


def test_a_decision_whose_chosen_target_is_a_steer_node_keeps_the_fan_out_of_the_continue_node(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project,
        "slot_review",
        {
            "nodes.validate-spec-review.read": ["spec-review", "test-review"],
            "nodes.note": {
                "gate": "Go on?",
                "transitions": {"accept": CONTINUE_WITH_AN_HOUR, "reject": "ask-human"},
            },
        },
    )
    fan_out = {
        "store": {},
        "branches": {
            "spec-review": {
                "node": "validate-spec-review",
                "handoff": ["spec-review", "Report."],
                "dropped_instruction": False,
            },
            "test-review": {"outcome": "pass", "block": "test-review: pass"},
        },
    }
    continued: dict[str, Any] = {"continue": {"node": "review", "handoff": None}}
    write_previous_run(
        project, "slot_review", "note", "gate", fan_out={"review": fan_out}, **continued
    )
    with pytest.raises(Park):
        resume_run(project, decision="reject", feedback="no")
    captured = capsys.readouterr()
    feedback_handoff = json.dumps({"received": None, "feedback": "no"})
    assert mask_durations(captured.out) == (
        "note: reject\nask-human: parked\n"
        "parked at ask-human from note: Remove the cause that the handoff names, then resume."
        " · spent Ns\n"
        f"Review material from note:\n{feedback_handoff}\n"
    )
    assert captured.err == ""
    assert list(list_start_handoffs_after_the_resume(project)) == []
    state: dict[str, Any] = read_project_state()
    assert (state["node"], state["stopped"]) == ("ask-human", "steer")
    assert state["continue"] == {"node": "review", "handoff": None}
    assert state["fan_out"] == {"review": fan_out}


def test_a_resume_at_the_target_of_a_budget_transition_enters_the_continue_node_that_the_run_state_holds(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "soft_budget_note", {"nodes.note.transitions.pass": "CONTINUE"})
    continued: dict[str, Any] = {"continue": {"node": "b", "handoff": ["a", "text"]}}
    write_previous_run(project, "soft_budget_note", "note", "failure", **continued)
    resume_run(project, value_changes=SOFT_LIMIT_ADD)
    assert mask_durations(capsys.readouterr().out) == "note: pass\nb: pass\nEND · spent Ns\n"
    assert find_event(project, "note#1", "end")["target"] == "b"
    assert read_start_handoff(project, "b#1") == {"source": "a", "text": "text"}
    assert "continue" not in read_project_state()


def test_a_budget_transition_keeps_the_instruction_of_the_run_state(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project,
        "soft_budget_note",
        {
            "nodes.a.command": "sleep 0.2",
            "nodes.a.transitions.pass": "b",
            "nodes.note.command": "sh -c 'cat \"$WORKGRAPH_INSTRUCTION\" > seen'",
        },
    )
    write_previous_run(project, "soft_budget_note", "a", "failure")
    with pytest.raises(BudgetStop):
        resume_run(project, instruction="Use the cache.")
    assert mask_durations(capsys.readouterr().out) == (
        "a: pass\nnote: pass\nb: budget\nbudget at b · spent Ns\n"
    )
    assert (project / "seen").read_text() == "Use the cache."
    assert read_project_state()["instruction"] == "Use the cache."


def test_a_reached_visit_budget_takes_its_budget_transition_and_the_target_receives_the_handoff_of_continue(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(project, "visit_budget_review")
    run_workflow("visit_budget_review", workflow, "input", project)
    assert mask_durations(capsys.readouterr().out) == (
        "review: fail\nloop: pass\nreview: fail\nloop: pass\nsummary: pass\nEND · spent Ns\n"
    )
    node_events = [
        (event["event"], event["node"])
        for event in read_project_journal(project)
        if event["event"] in ("start", "budget")
    ]
    assert node_events == [
        ("start", "review#1"),
        ("start", "loop#1"),
        ("start", "review#2"),
        ("start", "loop#2"),
        ("budget", "loop"),
        ("start", "summary#1"),
    ]
    [budget_event] = read_project_journal_events(project, "budget")
    assert (budget_event["budget"], budget_event["target"]) == ("loop.budget.visits", "summary")
    [run_record] = list_run_records()
    assert read_start_handoff(project, "summary#1") == {
        "source": "review",
        "text": f"false\nexit 1 -> fail\n{run_record}/review#2.stdout\n{run_record}/review#2.stderr",
    }
    assert "continue" not in read_project_state()


def test_the_soft_limit_comes_before_the_visit_budget_of_the_node_that_reached_both(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(project, "visit_budget_and_soft")
    run_workflow("visit_budget_and_soft", workflow, "input", project)
    assert mask_durations(capsys.readouterr().out) == "a: pass\nsoft-target: pass\nEND · spent Ns\n"
    [budget_event] = read_project_journal_events(project, "budget")
    assert (budget_event["budget"], budget_event["target"]) == ("budget.time_soft", "soft-target")
    assert read_project_state()["node"] == "END"

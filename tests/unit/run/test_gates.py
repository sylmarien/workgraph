"""Unit tests of gates, routing, and escalation of a run."""

import contextlib
import fcntl
import functools
import json
import re
import signal
import time
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from tests.util.harness_output import (
    build_codex_response,
    build_outcome_response,
    find_flag_value,
    queue_agent_responses,
    queue_responses,
    read_spawn_argv,
    read_spawn_prompts,
)
from tests.util.journal_events import FROZEN_NOW, write_previous_run
from tests.util.paths import LOCK_FILE, STATE_FILE
from tests.util.podman import CATATONIT_EXEC_FAILURE_LINE
from tests.util.processes import mask_durations, sort_fan_out_lines, write_executable
from tests.util.run_records import (
    ANY_SPENT_SECONDS,
    AtLeastSeconds,
    RunLockHolder,
    create_run_record,
    find_event,
    list_run_records,
    read_project_journal,
    read_project_journal_events,
    read_project_state,
    read_run_state_and_run_records_bytes,
)
from tests.util.workflow_files import PLANNER_DEFINITION, write_agent, write_script, write_workflow
from workgraph.harness.harness import NodeFailure
from workgraph.run import (
    DecisionError,
    Escalation,
    NothingToResume,
    Park,
    RunInProgress,
    format_running_line,
    is_in_progress,
    read_journal,
    resume_run,
    run_workflow,
)
from workgraph.workflow import load_workflow

PARKED_OUTPUT = "approve: parked\nparked at approve: Ship it? · spent Ns\nNo review material.\n"

PARKED_PLAN_OUTPUT = (
    "approve: parked\nparked at approve: Ship the plan? · spent Ns\nNo review material.\n"
)

STALE_PLAN: dict[str, object] = {
    "nodes.plan.outcomes": ["done", "stale"],
    "nodes.plan.transitions": {"done": "END", "stale": "ESCALATE"},
}

STALE_BUILD: dict[str, object] = {
    "nodes.build.outcomes": ["done", "rework", "stale"],
    "nodes.build.transitions": {"done": "check", "rework": "build", "stale": "ESCALATE"},
}

STALE_AUDIT: dict[str, object] = {
    "nodes.audit": {
        "agent": "auditor",
        "outcomes": ["pass", "fail", "stale"],
        "store": "audit",
        "read": ["brief", "critique"],
        "transitions": {"stale": "ESCALATE"},
    }
}


def write_check_park(directory: Path) -> None:
    """Write the run of the gated workflow parked at approve after one node run of check."""
    write_workflow(directory, "gated")
    write_previous_run(
        directory, "gated", "approve", "gate", visits={"check": 1}, node_runs={"check": 1}
    )


def write_plan_park(
    directory: Path, overrides: dict[str, object] | None = None, **state_fields: Any
) -> None:
    """Write the run of the gated_agents workflow parked at approve after one node run of plan."""
    write_workflow(directory, "gated_agents", overrides)
    write_previous_run(
        directory,
        "gated_agents",
        "approve",
        "gate",
        input="issue #9",
        visits={"plan": 1},
        node_runs={"plan": 1},
        **state_fields,
    )


def test_run_parks_at_a_gate(project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write_workflow(project, "gated")
    with pytest.raises(Park):
        run_workflow("gated", load_workflow("gated", project), "issue #5", project)
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: pass\n" + PARKED_OUTPUT
    assert captured.err == ""
    [run_record] = list_run_records()
    assert read_project_state(project) == {
        "workflow": "gated",
        "run_record": str(run_record),
        "input": "issue #5",
        "node": "approve",
        "visits": {"check": 1},
        "budget": {},
        "variables": {},
        "node_runs": {"check": 1},
        "stopped": "gate",
        "spent_time": ANY_SPENT_SECONDS,
        "spent_cost": 0,
    }
    assert not is_in_progress(project)


def test_a_park_prints_the_pending_handoff_as_review_material(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "gated_agents")
    queue_responses(project, build_outcome_response("done", "Split the work in two."))
    with pytest.raises(Park):
        run_workflow("gated_agents", load_workflow("gated_agents", project), "issue #9", project)
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == (
        "plan: done\napprove: parked\nparked at approve: Ship the plan? · spent Ns\n"
        "Review material from plan:\nSplit the work in two.\n"
    )
    assert captured.err == ""
    state = read_project_state(project)
    assert state["handoff"] == ["plan", "Split the work in two."]
    assert state["stopped"] == "gate"


def test_accept_forwards_the_pending_handoff_unchanged(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_plan_park(project, handoff=["plan", "Split the work in two."])
    queue_responses(project, build_outcome_response("done"))
    resume_run(project, decision="accept")
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "approve: accept\nbuild: done\nEND · spent Ns\n"
    assert captured.err == ""
    assert read_spawn_prompts(project) == ["issue #9\n\nHandoff from plan:\nSplit the work in two."]
    [run_record] = list_run_records()
    assert read_project_state(project) == {
        "workflow": "gated_agents",
        "run_record": str(run_record),
        "input": "issue #9",
        "node": "END",
        "visits": {"plan": 1, "approve": 1, "build": 1},
        "budget": {},
        "variables": {},
        "node_runs": {"plan": 1, "build": 1},
        "spent_time": ANY_SPENT_SECONDS,
        "spent_cost": 0,
    }
    assert not is_in_progress(project)


def test_accept_enters_the_target_as_a_grace_entry(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "gated_loop")
    write_previous_run(project, "gated_loop", "approve", "gate", visits={"check": 1})
    with pytest.raises(Park):
        resume_run(project, decision="accept")
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "approve: accept\ncheck: pass\n" + PARKED_OUTPUT
    assert captured.err == ""
    assert read_project_state(project)["visits"] == {"check": 2, "approve": 1}


def test_reject_delivers_the_feedback_as_a_json_handoff_from_the_gate(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_plan_park(project, handoff=["plan", "Split the work in two."])
    queue_responses(project, build_outcome_response("done"))
    with pytest.raises(Park):
        resume_run(project, decision="reject", feedback="Feedback:\nThree parts.")
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "approve: reject\nplan: done\n" + PARKED_PLAN_OUTPUT
    assert captured.err == ""
    [prompt] = read_spawn_prompts(project)
    prefix = "issue #9\n\nHandoff from approve:\n"
    assert prompt.startswith(prefix)
    assert json.loads(prompt.removeprefix(prefix)) == {
        "received": "Split the work in two.",
        "feedback": "Feedback:\nThree parts.",
    }
    assert read_project_state(project)["visits"] == {"plan": 2, "approve": 1}


def test_reject_without_review_material_sends_null(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_plan_park(project)
    queue_responses(project, build_outcome_response("done"))
    with pytest.raises(Park):
        resume_run(project, decision="reject", feedback="No.")
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "approve: reject\nplan: done\n" + PARKED_PLAN_OUTPUT
    assert captured.err == ""
    [prompt] = read_spawn_prompts(project)
    prefix = "issue #9\n\nHandoff from approve:\n"
    assert prompt.startswith(prefix)
    assert json.loads(prompt.removeprefix(prefix)) == {
        "received": None,
        "feedback": "No.",
    }


def test_a_reject_skips_the_visit_limit_check_and_counts_one_visit_of_the_gate_and_of_the_node_run(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_plan_park(project, {"nodes.plan.limits.visits": 1})
    queue_responses(project, build_outcome_response("done"))
    with pytest.raises(Park):
        resume_run(project, decision="reject", feedback="Again.")
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "approve: reject\nplan: done\n" + PARKED_PLAN_OUTPUT
    assert captured.err == ""
    assert len(read_spawn_argv(project)) == 1
    assert read_project_state(project)["visits"] == {"plan": 2, "approve": 1}


def test_gate_as_limit_target_reviews_the_pending_handoff(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_plan_park(project, {"nodes.plan.limits.visits": 1})
    queue_responses(project, build_outcome_response("rework", "Too vague."))
    with pytest.raises(Park):
        resume_run(project, decision="accept")
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == (
        "approve: accept\nbuild: rework\napprove: parked\n"
        "parked at approve: Ship the plan? · spent Ns\n"
        "Review material from build:\nToo vague.\n"
    )
    assert captured.err == ""
    state = read_project_state(project)
    assert state["handoff"] == ["build", "Too vague."]
    assert state["stopped"] == "gate"
    assert [
        (event["node"], event["target"])
        for event in read_project_journal(project)
        if event["event"] == "limit"
    ] == [("plan", "approve")]


def test_accept_into_end_completes_the_run(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_check_park(project)
    resume_run(project, decision="accept")
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "approve: accept\nEND · spent Ns\n"
    assert captured.err == ""
    [run_record] = list_run_records()
    assert read_project_state(project) == {
        "workflow": "gated",
        "run_record": str(run_record),
        "input": "input",
        "node": "END",
        "visits": {"check": 1, "approve": 1},
        "budget": {},
        "variables": {},
        "node_runs": {"check": 1},
        "spent_time": ANY_SPENT_SECONDS,
        "spent_cost": 0,
    }


@pytest.mark.parametrize(
    ("visits", "output", "stops_at_the_gate"),
    [
        pytest.param(
            {"check": 1},
            "approve: accept\ncheck: pass\napprove: parked\n"
            "parked at approve: Ship it? · spent Ns\nNo review material.\n",
            True,
            id="first-decision",
        ),
        pytest.param(
            {"check": 1, "approve": 1},
            "approve: accept\nEND · spent Ns\n",
            False,
            id="second-decision",
        ),
    ],
)
def test_a_decision_routes_through_the_first_transition_entry_whose_condition_holds(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    visits: dict[str, int],
    output: str,
    stops_at_the_gate: bool,
) -> None:
    write_workflow(
        project,
        "gated",
        {
            "nodes.approve.transitions.accept": [
                {"when": "approve.visits < 2", "to": "check"},
                {"to": "END"},
            ]
        },
    )
    write_previous_run(project, "gated", "approve", "gate", visits=visits, node_runs={"check": 1})
    with pytest.raises(Park) if stops_at_the_gate else contextlib.nullcontext():
        resume_run(project, decision="accept")
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == output
    assert captured.err == ""
    assert read_project_state(project)["node"] == ("approve" if stops_at_the_gate else "END")


def write_rounds_park(
    project: Path, overrides: dict[str, object] | None = None, **state_fields: Any
) -> None:
    """Write the run of the gated_rounds workflow parked at approve before any visit."""
    write_workflow(project, "gated_rounds", overrides)
    write_previous_run(
        project,
        "gated_rounds",
        "approve",
        "gate",
        visits={},
        **{"budget": {"cost": 1}, "variables": {"rounds": 0}, **state_fields},
    )


@pytest.mark.parametrize(
    ("overrides", "decision", "feedback"),
    [
        pytest.param({}, "accept", None, id="accept"),
        pytest.param(
            {"nodes.approve.transitions.reject": [{"to": "END", "set": {"rounds": 5}}]},
            "reject",
            "Not yet.",
            id="reject",
        ),
    ],
)
def test_a_decision_applies_the_value_changes_of_the_chosen_transition_entry(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    overrides: dict[str, object],
    decision: str,
    feedback: str | None,
) -> None:
    write_rounds_park(project, overrides)
    resume_run(project, decision=decision, feedback=feedback)
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == f"approve: {decision}\nEND · spent Ns\n"
    assert captured.err == ""
    [resume_event] = read_project_journal_events(project, "resume")
    assert resume_event["changed_values"] == {"rounds": 5}
    assert read_project_state(project)["variables"] == {"rounds": 5}


def test_a_decision_evaluates_its_transition_after_the_value_changes_of_the_options(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_rounds_park(project)
    resume_run(project, decision="accept", value_changes=[("set", "approve.visits", "0")])
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "approve: accept\nx: pass\nEND · spent Ns\n"
    assert captured.err == ""
    [resume_event] = read_project_journal_events(project, "resume")
    assert resume_event["changed_values"] == {"approve.visits": 0}


def test_a_resume_event_carries_each_value_after_the_options_and_the_transition_entry(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_rounds_park(
        project, {"nodes.approve.transitions.accept": [{"to": "END", "add": {"rounds": 5}}]}
    )
    resume_run(
        project,
        decision="accept",
        value_changes=[("add", "rounds", "1"), ("set", "approve.visits", "3")],
    )
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "approve: accept\nEND · spent Ns\n"
    assert captured.err == ""
    [resume_event] = read_project_journal_events(project, "resume")
    assert resume_event["changed_values"] == {"rounds": 6, "approve.visits": 3}
    state = read_project_state(project)
    assert (state["variables"], state["visits"]) == ({"rounds": 6}, {"approve": 3})


def test_an_instruction_with_a_decision_whose_chosen_transition_entry_targets_end_is_refused(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_rounds_park(project)
    bytes_before = read_run_state_and_run_records_bytes(project)
    with pytest.raises(DecisionError) as refusal:
        resume_run(project, decision="accept", instruction="text")
    assert str(refusal.value) == (
        "the accept transition of gate 'approve' targets END; drop --instruction"
    )
    assert capsys.readouterr().out == ""
    assert read_run_state_and_run_records_bytes(project) == bytes_before


def test_a_decision_whose_chosen_transition_entry_raises_the_cost_limit_passes_the_limit_check(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_rounds_park(
        project,
        {"nodes.approve.transitions.accept": [{"to": "x", "add": {"budget": {"cost": 1}}}]},
        spent_cost=1,
    )
    resume_run(project, decision="accept")
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "approve: accept\nx: pass\nEND · spent Ns · $1.00\n"
    assert captured.err == ""
    [resume_event] = read_project_journal_events(project, "resume")
    assert resume_event["changed_values"] == {"budget.cost": 2}


def test_reject_re_enters_the_target_as_a_grace_entry(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_check_park(project)
    with pytest.raises(Park):
        resume_run(project, decision="reject", feedback="Not yet.")
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == (
        "approve: reject\ncheck: pass\napprove: parked\nparked at approve: Ship it? · spent Ns\n"
        'Review material from approve:\n{"received": null, "feedback": "Not yet."}\n'
    )
    assert captured.err == ""
    assert read_project_state(project)["visits"] == {"check": 2, "approve": 1}


@pytest.mark.parametrize(
    ("resume_arguments", "message"),
    [
        pytest.param(
            {},
            "the run is parked at gate 'approve'; pass --decision accept or reject",
            id="no-decision",
        ),
        pytest.param(
            {"decision": "reject"},
            "--decision reject requires --feedback",
            id="reject-without-feedback",
        ),
        pytest.param(
            {"decision": "reject", "feedback": ""},
            "--decision reject requires --feedback",
            id="reject-with-empty-feedback",
        ),
    ],
)
def test_resume_refuses_a_decision_that_does_not_fit_the_park(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    resume_arguments: dict[str, Any],
    message: str,
) -> None:
    write_check_park(project)
    bytes_before = read_run_state_and_run_records_bytes(project)
    with pytest.raises(DecisionError) as refusal:
        resume_run(project, **resume_arguments)
    assert str(refusal.value) == message
    assert capsys.readouterr() == ("", "")
    assert read_run_state_and_run_records_bytes(project) == bytes_before


def test_loop_of_shell_commands_runs_to_end(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "loop")
    run_workflow("loop", load_workflow("loop", project), "issue #5", project)
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: fail\ncheck: pass\nEND · spent Ns\n"
    assert captured.err == ""
    [run_record] = list_run_records()
    assert read_project_state(project) == {
        "workflow": "loop",
        "run_record": str(run_record),
        "input": "issue #5",
        "node": "END",
        "visits": {"check": 2},
        "budget": {},
        "variables": {},
        "node_runs": {"check": 2},
        "spent_time": ANY_SPENT_SECONDS,
        "spent_cost": 0,
    }
    assert not is_in_progress(project)


@pytest.mark.parametrize(
    ("command", "message"),
    [
        pytest.param(
            "workgraph-no-such-cmd",
            "node 'check': spawn failure: [Errno 2] No such file or directory:"
            " 'workgraph-no-such-cmd'",
            id="missing-executable",
        ),
        pytest.param(
            "sh -c 'unterminated",
            "node 'check': spawn failure: No closing quotation",
            id="unterminated-quote",
        ),
    ],
)
def test_non_spawnable_command_stops_the_run(
    project: Path, capsys: pytest.CaptureFixture[str], command: str, message: str
) -> None:
    write_workflow(project, "broken", {"nodes.check.command": command})
    with pytest.raises(NodeFailure) as failure:
        run_workflow("broken", load_workflow("broken", project), "input", project)
    assert str(failure.value) == message
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: failure\nfailure at check · spent Ns\n"
    assert captured.err == ""
    state = read_project_state(project)
    assert state["visits"] == {}
    assert state["stopped"] == "failure"
    assert state["reason"] == message
    assert not is_in_progress(project)


def test_state_is_written_before_each_node_run(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "chain")
    run_workflow("chain", load_workflow("chain", project), "input", project)
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "first: pass\nsecond: pass\nEND · spent Ns\n"
    assert captured.err == ""
    snapshot = json.loads((project / "snapshot.json").read_text())
    [run_record] = list_run_records()
    assert snapshot == {
        "workflow": "chain",
        "run_record": str(run_record),
        "input": "input",
        "node": "second",
        "visits": {"first": 1},
        "budget": {},
        "variables": {},
        "node_runs": {"first": 1, "second": 1},
        "spent_time": ANY_SPENT_SECONDS,
        "spent_cost": 0,
    }
    assert read_project_state(project)["visits"] == {"first": 1, "second": 1}


def test_two_agent_loop_delivers_the_handoff_and_runs_to_end(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "pair")
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(
        project,
        build_outcome_response("done", "Split the work in two."),
        build_outcome_response("rework"),
        build_outcome_response("done"),
        build_outcome_response("done"),
    )
    run_workflow("pair", load_workflow("pair", project), "issue #9", project)
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == (
        "plan: done\nbuild: rework\nplan: done\nbuild: done\nEND · spent Ns\n"
    )
    assert captured.err == ""
    assert read_spawn_prompts(project) == [
        "issue #9",
        "issue #9\n\nHandoff from plan:\nSplit the work in two.",
        "issue #9",
        "issue #9",
    ]
    [run_record] = list_run_records()
    assert read_project_state(project) == {
        "workflow": "pair",
        "run_record": str(run_record),
        "input": "issue #9",
        "node": "END",
        "visits": {"plan": 2, "build": 2},
        "budget": {},
        "variables": {},
        "node_runs": {"plan": 2, "build": 2},
        "spent_time": ANY_SPENT_SECONDS,
        "spent_cost": 0,
    }
    build_argv = read_spawn_argv(project)[1]
    assert json.loads(find_flag_value(build_argv, "--agents")) == {
        "builder": {"description": "builder", "prompt": "You are the builder."}
    }
    assert "--allowedTools" not in build_argv
    assert not is_in_progress(project)


def test_codex_run_delivers_the_input_and_the_handoff(
    project: Path, fake_codex: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "pair", {"defaults.harness": "codex"})
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(
        project,
        build_codex_response("done", handoff="Split the work in two."),
        build_codex_response("rework"),
        build_codex_response("done"),
        build_codex_response("done"),
    )
    run_workflow("pair", load_workflow("pair", project), "issue #9", project)
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == (
        "plan: done\nbuild: rework\nplan: done\nbuild: done\nEND · spent Ns\n"
    )
    assert captured.err == ""
    assert read_spawn_prompts(project, "codex") == [
        "issue #9",
        "issue #9\n\nHandoff from plan:\nSplit the work in two.",
        "issue #9",
        "issue #9",
    ]
    assert "handoff" not in read_project_state(project)


def test_handoff_reported_at_end_is_discarded(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "agents")
    queue_responses(project, build_outcome_response("done", "Nobody follows."))
    run_workflow("agents", load_workflow("agents", project), "issue #9", project)
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "plan: done\nEND · spent Ns\n"
    assert captured.err == ""
    assert "handoff" not in read_project_state(project)


def test_command_before_end_discards_the_handoff(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "agent_then_command")
    queue_responses(project, build_outcome_response("done", handoff="Ship it."))
    run_workflow(
        "agent_then_command", load_workflow("agent_then_command", project), "issue #9", project
    )
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "review: done\nsnapshot: pass\nEND · spent Ns\n"
    assert captured.err == ""
    snapshot = json.loads((project / "snapshot.json").read_text())
    assert snapshot["handoff"] == ["review", "Ship it."]
    assert "handoff" not in read_project_state(project)


def test_command_forwards_the_handoff_it_received(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "sandwich")
    queue_responses(
        project,
        build_outcome_response("done", "Split the work in two."),
        build_outcome_response("done"),
    )
    run_workflow("sandwich", load_workflow("sandwich", project), "issue #9", project)
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == ("plan: done\ntest: pass\nbuild: done\nEND · spent Ns\n")
    assert captured.err == ""
    assert read_spawn_prompts(project) == [
        "issue #9",
        "issue #9\n\nHandoff from plan:\nSplit the work in two.",
    ]
    assert "handoff" not in read_project_state(project)


@pytest.mark.parametrize(
    ("workflow_name", "overrides", "plan_handoff", "progress_output", "expected_handoff"),
    [
        pytest.param(
            "pair",
            None,
            "Split the work in two.",
            "plan: done\n",
            ["plan", "Split the work in two."],
            id="handoff-of-an-agent",
        ),
        pytest.param(
            "sandwich",
            None,
            "Split the work in two.",
            "plan: done\ntest: pass\n",
            ["plan", "Split the work in two."],
            id="handoff-forwarded-by-a-command",
        ),
        pytest.param(
            "sandwich",
            {"nodes.test.command": "sh -c 'exit 3'"},
            None,
            "plan: done\ntest: fail\n",
            [
                "test",
                "sh -c 'exit 3'\nexit 3\n{run_record}/test#1.stdout\n{run_record}/test#1.stderr",
            ],
            id="handoff-of-a-failed-command",
        ),
    ],
)
def test_a_failed_agent_node_run_keeps_the_handoff_it_did_not_deliver(
    project: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    workflow_name: str,
    overrides: dict[str, object] | None,
    plan_handoff: str | None,
    progress_output: str,
    expected_handoff: list[str],
) -> None:
    write_workflow(project, workflow_name, overrides)
    queue_responses(project, build_outcome_response("done", plan_handoff), "EXIT2")
    with pytest.raises(NodeFailure) as failure:
        run_workflow(workflow_name, load_workflow(workflow_name, project), "issue #9", project)
    assert str(failure.value) == "node 'build': agent exited with code 2"
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == (
        progress_output + "build: failure\nfailure at build · spent Ns\n"
    )
    assert captured.err == ""
    [run_record] = list_run_records()
    source, text = expected_handoff
    state = read_project_state(project)
    assert state["stopped"] == "failure"
    assert state["handoff"] == [source, text.format(run_record=run_record)]


def test_resume_after_a_failure_delivers_the_undelivered_handoff(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "sandwich")
    write_previous_run(
        project,
        "sandwich",
        "build",
        "failure",
        input="issue #9",
        handoff=["plan", "Split the work in two."],
        visits={"plan": 1, "test": 1, "build": 1},
        node_runs={"plan": 1, "test": 1, "build": 1},
    )
    queue_responses(project, build_outcome_response("done"))
    resume_run(project)
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "build: done\nEND · spent Ns\n"
    assert captured.err == ""
    assert read_spawn_prompts(project) == ["issue #9\n\nHandoff from plan:\nSplit the work in two."]
    assert read_project_state(project)["visits"] == {"plan": 1, "test": 1, "build": 2}


def test_resume_after_a_failure_completes_the_run(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "broken", {"nodes.check.command": "./fixit"})
    write_previous_run(
        project, "broken", "check", "failure", input="issue #5", node_runs={"check": 1}
    )
    write_executable(project / "fixit", "#!/bin/sh\nexit 0\n")
    resume_run(project)
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: pass\nEND · spent Ns\n"
    assert captured.err == ""
    [run_record] = list_run_records()
    assert read_project_state(project) == {
        "workflow": "broken",
        "run_record": str(run_record),
        "input": "issue #5",
        "node": "END",
        "visits": {"check": 2},
        "budget": {},
        "variables": {},
        "node_runs": {"check": 2},
        "spent_time": ANY_SPENT_SECONDS,
        "spent_cost": 0,
    }
    assert not is_in_progress(project)


def test_resume_after_end_is_refused(project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write_workflow(project, "loop")
    write_previous_run(
        project,
        "loop",
        "check",
        "end",
        node="END",
        visits={"check": 2},
        node_runs={"check": 2},
        stopped=None,
    )
    with pytest.raises(NothingToResume) as refusal:
        resume_run(project)
    assert str(refusal.value) == "the run reached END; nothing to resume"
    assert capsys.readouterr() == ("", "")


def test_a_handled_interrupt_records_a_stop_that_adds_the_cut_node_run_to_the_spent_time(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project,
        "minimal",
        {"nodes.check.command": "sh -c 'sleep 1; kill -INT $PPID; sleep 60'"},
    )
    previous_handler = signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        with pytest.raises(KeyboardInterrupt):
            run_workflow("minimal", load_workflow("minimal", project), "input", project)
    finally:
        signal.signal(signal.SIGINT, previous_handler)
    captured = capsys.readouterr()
    assert re.fullmatch(r"interrupted at check · spent [1-9]\d*s\n", captured.out)
    assert captured.err == ""
    [run_record] = list_run_records()
    assert read_project_state(project) == {
        "workflow": "minimal",
        "run_record": str(run_record),
        "input": "input",
        "node": "check",
        "visits": {},
        "budget": {},
        "variables": {},
        "node_runs": {"check": 1},
        "spent_time": AtLeastSeconds(1),
        "spent_cost": 0,
        "stopped": "interrupted",
    }
    stop_event = read_project_journal(project)[-1]
    assert stop_event["spent_time"] == read_project_state(project)["spent_time"]
    del stop_event["time"]
    assert stop_event == {
        "event": "stop",
        "reason": "interrupted",
        "node": "check",
        "spent_time": AtLeastSeconds(1),
        "spent_cost": 0,
        "message": "node 'check': interrupted",
    }
    assert not is_in_progress(project)


def test_a_failed_command_delivers_its_handoff_to_the_agent_it_routes_to(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "sandwich", {"nodes.test.command": "sh -c 'exit 3'"})
    queue_responses(project, build_outcome_response("done"), build_outcome_response("done"))
    run_workflow("sandwich", load_workflow("sandwich", project), "issue #9", project)
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "plan: done\ntest: fail\nbuild: done\nEND · spent Ns\n"
    assert captured.err == ""
    [run_record] = list_run_records()
    assert read_spawn_prompts(project)[1] == (
        "issue #9\n\nHandoff from test:\n"
        "sh -c 'exit 3'\n"
        "exit 3\n"
        f"{run_record}/test#1.stdout\n"
        f"{run_record}/test#1.stderr"
    )
    assert "handoff" not in read_project_state(project)


def test_a_failed_command_delivers_the_last_lines_of_each_node_run_output(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project, "sandwich", {"nodes.test.command": "sh -c 'echo out; echo err >&2; exit 3'"}
    )
    queue_responses(project, build_outcome_response("done"), build_outcome_response("done"))
    run_workflow("sandwich", load_workflow("sandwich", project), "issue #9", project)
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "plan: done\ntest: fail\nbuild: done\nEND · spent Ns\n"
    assert captured.err == ""
    [run_record] = list_run_records()
    assert read_spawn_prompts(project)[1] == (
        "issue #9\n\nHandoff from test:\n"
        "sh -c 'echo out; echo err >&2; exit 3'\n"
        "exit 3\n"
        f"{run_record}/test#1.stdout\n"
        f"{run_record}/test#1.stderr"
        "\n\nstdout:\nout\n\nstderr:\nerr"
    )


def test_a_failed_command_reports_the_last_100_lines_and_no_section_for_an_empty_node_run_output(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "minimal", {"nodes.check.command": "sh -c 'seq 1 150; exit 1'"})
    run_workflow("minimal", load_workflow("minimal", project), "input", project)
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: fail\nEND · spent Ns\n"
    assert captured.err == ""
    [run_record] = list_run_records()
    assert find_event(project, "check#1", "end")["handoff"] == (
        "sh -c 'seq 1 150; exit 1'\n"
        "exit 1\n"
        f"{run_record}/check#1.stdout\n"
        f"{run_record}/check#1.stderr"
        "\n\nstdout:\n" + "\n".join(str(number) for number in range(51, 151))
    )


def test_a_failed_command_reads_bytes_that_are_not_utf8_as_the_replacement_character(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project, "minimal", {"nodes.check.command": "sh -c 'printf \"a\\377b\"; exit 1'"}
    )
    run_workflow("minimal", load_workflow("minimal", project), "input", project)
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: fail\nEND · spent Ns\n"
    assert captured.err == ""
    [run_record] = list_run_records()
    assert find_event(project, "check#1", "end")["handoff"] == (
        "sh -c 'printf \"a\\377b\"; exit 1'\n"
        "exit 1\n"
        f"{run_record}/check#1.stdout\n"
        f"{run_record}/check#1.stderr"
        "\n\nstdout:\na�b"
    )


def test_a_command_on_the_host_that_writes_the_catatonit_line_and_exits_1_fails_the_node_run(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    command = f"sh -c 'echo \"{CATATONIT_EXEC_FAILURE_LINE}\" >&2; exit 1'"
    write_workflow(project, "minimal", {"nodes.check.command": command})
    run_workflow("minimal", load_workflow("minimal", project), "input", project)
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: fail\nEND · spent Ns\n"
    assert captured.err == ""
    [run_record] = list_run_records()
    end_event = find_event(project, "check#1", "end")
    assert end_event["outcome"] == "fail"
    assert end_event["handoff"] == (
        f"{command}\n"
        "exit 1\n"
        f"{run_record}/check#1.stdout\n"
        f"{run_record}/check#1.stderr"
        f"\n\nstderr:\n{CATATONIT_EXEC_FAILURE_LINE}"
    )


def write_failed_broken_run(directory: Path) -> None:
    """Write the run of the broken workflow stopped at check by a failure."""
    write_previous_run(directory, "broken", "check", "failure")


def run_broken(directory: Path, discard_stopped_run: bool = False) -> None:
    """Run the broken workflow in the directory."""
    run_workflow(
        "broken",
        load_workflow("broken", directory),
        "input",
        directory,
        discard_stopped_run=discard_stopped_run,
    )


@pytest.mark.parametrize(
    "refused_call",
    [run_broken, functools.partial(run_broken, discard_stopped_run=True), resume_run],
    ids=["run", "run-discard", "resume"],
)
@pytest.mark.parametrize(
    "write_stopped_run_of_the_case",
    [write_failed_broken_run, write_check_park],
    ids=["failed", "parked"],
)
def test_a_second_run_in_the_same_directory_is_rejected(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    hold_run_lock: RunLockHolder,
    write_stopped_run_of_the_case: Callable[[Path], None],
    refused_call: Callable[[Path], None],
) -> None:
    write_workflow(project, "broken")
    write_stopped_run_of_the_case(project)
    bytes_before = read_run_state_and_run_records_bytes(project)
    hold_run_lock(project)
    monkeypatch.setattr("workgraph.run._LOCK_RETRY_TIMEOUT_SECONDS", 0)
    with pytest.raises(RunInProgress) as refusal:
        refused_call(project)
    assert str(refusal.value) == f"a run is already in progress in {project}"
    assert capsys.readouterr() == ("", "")
    assert is_in_progress(project)
    assert read_run_state_and_run_records_bytes(project) == bytes_before


@pytest.fixture
def first_resume(project: Path) -> Iterator[Future[None]]:
    """Resume the run of two_gates parked at first on a worker thread, once its node holds the lock."""
    write_workflow(project, "two_gates")
    write_previous_run(project, "two_gates", "first", "gate", visits={})
    with ThreadPoolExecutor(max_workers=1) as executor:
        resume_future = executor.submit(resume_run, project, decision="accept")
        try:
            while not (project / "marker").exists():
                time.sleep(0.01)
            yield resume_future
        finally:
            (project / "release").touch()


def test_a_resume_while_another_resume_runs_is_rejected(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    first_resume: Future[None],
) -> None:
    monkeypatch.setattr("workgraph.run._LOCK_RETRY_TIMEOUT_SECONDS", 0)
    with pytest.raises(RunInProgress) as refusal:
        resume_run(project, decision="accept")
    assert str(refusal.value) == f"a run is already in progress in {project}"
    assert capsys.readouterr() == ("first: accept\n", "")
    (project / "release").touch()
    with pytest.raises(Park):
        first_resume.result()
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == (
        "hold: pass\nsecond: parked\nparked at second: Finish? · spent Ns\nNo review material.\n"
    )
    assert captured.err == ""
    assert (project / "marker").read_text().count("\n") == 1
    assert [event["event"] for event in read_project_journal(project)].count("resume") == 1


def test_a_resume_that_waits_for_the_lock_acts_on_the_state_the_other_resume_left(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    first_resume: Future[None],
) -> None:
    monkeypatch.setattr("workgraph.run._LOCK_RETRY_TIMEOUT_SECONDS", 10)
    with ThreadPoolExecutor(max_workers=1) as executor:
        second_resume = executor.submit(resume_run, project, decision="accept")
        (project / "release").touch()
        with pytest.raises(Park):
            first_resume.result()
        assert second_resume.result() is None
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == (
        "first: accept\nhold: pass\nsecond: parked\nparked at second: Finish? · spent Ns\n"
        "No review material.\nsecond: accept\nEND · spent Ns\n"
    )
    assert captured.err == ""
    assert (project / "marker").read_text().count("\n") == 1
    journal = read_project_journal(project)
    assert [(event["reason"], event["node"]) for event in journal if event["event"] == "stop"] == [
        ("gate", "first"),
        ("gate", "second"),
        ("end", "second"),
    ]
    assert [event["event"] for event in journal].count("resume") == 2
    assert read_project_state(project)["node"] == "END"


def test_a_run_is_in_progress_while_a_lock_is_held(
    project: Path, hold_run_lock: RunLockHolder
) -> None:
    release_run_lock = hold_run_lock(project)
    assert is_in_progress(project)
    release_run_lock()
    assert not is_in_progress(project)


def test_the_progress_check_creates_no_lock_file(project: Path) -> None:
    assert not is_in_progress(project)
    assert not (project / LOCK_FILE).exists()


def test_a_concurrent_progress_check_reports_no_run(project: Path) -> None:
    (project / LOCK_FILE).parent.mkdir()
    (project / LOCK_FILE).touch()
    with (project / LOCK_FILE).open() as sampling_lock_file:
        fcntl.flock(sampling_lock_file, fcntl.LOCK_SH | fcntl.LOCK_NB)
        assert not is_in_progress(project)


def test_a_run_starts_with_an_unlocked_lock_file_and_leaves_it(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "minimal")
    (project / LOCK_FILE).touch()
    run_workflow("minimal", load_workflow("minimal", project), "input", project)
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: pass\nEND · spent Ns\n"
    assert captured.err == ""
    assert (project / LOCK_FILE).exists()
    assert not is_in_progress(project)


def test_a_run_starts_when_the_lock_is_released_within_the_retry_time(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    hold_run_lock: RunLockHolder,
) -> None:
    write_workflow(project, "minimal")
    release_run_lock = hold_run_lock(project)
    monkeypatch.setattr(time, "sleep", lambda _seconds: release_run_lock())
    run_workflow("minimal", load_workflow("minimal", project), "input", project)
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: pass\nEND · spent Ns\n"
    assert captured.err == ""


def test_directory_executes_and_stores_state_in_the_target(
    project: Path, target_directory: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project,
        "loop",
        {"nodes.check.command": "sh -c 'test -f flag && touch marker || { touch flag; exit 1; }'"},
    )
    run_workflow("loop", load_workflow("loop", target_directory), "input", target_directory)
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: fail\ncheck: pass\nEND · spent Ns\n"
    assert captured.err == ""
    assert (target_directory / "marker").exists()
    assert not (project / "marker").exists()
    assert read_project_state(target_directory)["node"] == "END"
    assert not (project / STATE_FILE).exists()
    assert not is_in_progress(target_directory)


def test_directory_agents_resolve_from_invocation_and_run_in_the_target(
    project: Path, target_directory: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "agents")
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(target_directory, build_outcome_response("done"))
    run_workflow("agents", load_workflow("agents", target_directory), "input", target_directory)
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "plan: done\nEND · spent Ns\n"
    assert captured.err == ""
    [argv] = read_spawn_argv(target_directory)
    assert json.loads(find_flag_value(argv, "--agents")) == {
        "planner": {"description": "Plans the work.", "prompt": "You are the planner."}
    }


def test_directory_takes_the_workflow_the_agent_definition_and_the_script_from_the_target_level(
    project: Path,
    home: Path,
    target_directory: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    levels: list[tuple[str, Path, dict[str, object] | None]] = [
        ("target", target_directory, None),
        ("invocation", project, {"defaults.claude.model": "sonnet"}),
        ("home", home, {"defaults.claude.model": "haiku"}),
    ]
    for level, base_directory, overrides in levels:
        write_workflow(base_directory, "agent_then_script", overrides, workflow_name="demo")
        write_agent(base_directory, "planner", f"You are the planner of the {level} level.")
        write_script(
            base_directory,
            "report.py",
            f"#!/usr/bin/env python3\nprint('report of the {level} level')\n",
        )
    queue_responses(target_directory, build_outcome_response("done"))
    run_workflow("demo", load_workflow("demo", target_directory), "input", target_directory)
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "plan: done\nreport: pass\nEND · spent Ns\n"
    assert captured.err == ""
    [argv] = read_spawn_argv(target_directory)
    assert find_flag_value(argv, "--model") == "opus"
    assert json.loads(find_flag_value(argv, "--agents")) == {
        "planner": {"description": "planner", "prompt": "You are the planner of the target level."}
    }
    [run_record] = list_run_records()
    assert (run_record / "report#1.stdout").read_text() == "report of the target level\n"
    assert read_project_state(target_directory) == {
        "workflow": "demo",
        "run_record": str(run_record),
        "input": "input",
        "node": "END",
        "visits": {"plan": 1, "report": 1},
        "budget": {},
        "variables": {},
        "node_runs": {"plan": 1, "report": 1},
        "spent_time": ANY_SPENT_SECONDS,
        "spent_cost": 0,
    }


def test_directory_resume_reads_target_state_and_invocation_workflow(
    project: Path, target_directory: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "broken", {"nodes.check.command": "./fixit"})
    write_previous_run(target_directory, "broken", "check", "failure")
    write_executable(target_directory / "fixit", "#!/bin/sh\nexit 0\n")
    resume_run(target_directory)
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: pass\nEND · spent Ns\n"
    assert captured.err == ""
    assert read_project_state(target_directory)["node"] == "END"


def test_an_agent_outcome_routed_to_escalate_stops_the_run_with_its_handoff(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "agents", STALE_PLAN)
    queue_agent_responses(project, "planner", build_outcome_response("stale", "Spec changed."))
    with pytest.raises(Escalation) as escalation:
        run_workflow("agents", load_workflow("agents", project), "issue #9", project)
    assert str(escalation.value) == "Spec changed."
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "plan: stale\nescalation at plan · spent Ns\n"
    assert captured.err == ""
    state = read_project_state(project)
    assert state["stopped"] == "escalation"
    assert state["node"] == "plan"
    assert state["reason"] == "Spec changed."
    end_event = find_event(project, "plan#1", "end")
    assert end_event["target"] == "ESCALATE"
    assert end_event["handoff"] == "Spec changed."
    stop_event = read_project_journal(project)[-1]
    assert (stop_event["event"], stop_event["reason"], stop_event["node"]) == (
        "stop",
        "escalation",
        "plan",
    )


def test_an_agent_outcome_routed_to_escalate_without_a_handoff_stops_with_the_fallback_message(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "agents", STALE_PLAN)
    queue_agent_responses(project, "planner", build_outcome_response("stale"))
    with pytest.raises(Escalation) as escalation:
        run_workflow("agents", load_workflow("agents", project), "issue #9", project)
    assert str(escalation.value) == "node 'plan': outcome 'stale' routes to ESCALATE"
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "plan: stale\nescalation at plan · spent Ns\n"
    assert captured.err == ""
    assert read_project_state(project)["reason"] == (
        "node 'plan': outcome 'stale' routes to ESCALATE"
    )


def test_a_command_outcome_routed_to_escalate_stops_with_the_fallback_message(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project,
        "minimal",
        {"nodes.check.command": "true", "nodes.check.transitions.pass": "ESCALATE"},
    )
    with pytest.raises(Escalation) as escalation:
        run_workflow("minimal", load_workflow("minimal", project), "issue #9", project)
    assert str(escalation.value) == "node 'check': outcome 'pass' routes to ESCALATE"
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: pass\nescalation at check · spent Ns\n"
    assert captured.err == ""
    assert read_project_state(project)["reason"] == (
        "node 'check': outcome 'pass' routes to ESCALATE"
    )


def test_a_failed_command_routed_to_escalate_stops_with_its_handoff(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project,
        "minimal",
        {"nodes.check.command": "false", "nodes.check.transitions.fail": "ESCALATE"},
    )
    with pytest.raises(Escalation) as escalation:
        run_workflow("minimal", load_workflow("minimal", project), "issue #9", project)
    [run_record] = list_run_records()
    message = f"false\nexit 1\n{run_record}/check#1.stdout\n{run_record}/check#1.stderr"
    assert str(escalation.value) == message
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: fail\nescalation at check · spent Ns\n"
    assert captured.err == ""
    assert read_project_state(project)["reason"] == message


@pytest.mark.parametrize(
    ("design_responses", "expected_output", "expected_store"),
    [
        pytest.param(
            [
                build_outcome_response("again", "Brief 1."),
                build_outcome_response("stale", "Stale."),
            ],
            "design: again\ndesign: stale\nescalation at design · spent Ns\n",
            {"brief": "Brief 1."},
            id="slot-written-before",
        ),
        pytest.param(
            [build_outcome_response("stale", "Stale.")],
            "design: stale\nescalation at design · spent Ns\n",
            None,
            id="slot-never-written",
        ),
    ],
)
def test_an_escalating_node_leaves_its_slot_unchanged(
    project: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    design_responses: list[str],
    expected_output: str,
    expected_store: dict[str, str] | None,
) -> None:
    write_workflow(
        project,
        "store",
        {
            "nodes.design.outcomes": ["done", "again", "stale"],
            "nodes.design.transitions": {"done": "plan", "again": "design", "stale": "ESCALATE"},
        },
    )
    queue_agent_responses(project, "designer", *design_responses)
    with pytest.raises(Escalation) as escalation:
        run_workflow("store", load_workflow("store", project), "issue #9", project)
    assert str(escalation.value) == "Stale."
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == expected_output
    assert captured.err == ""
    assert read_project_state(project).get("store") == expected_store


def test_an_escalation_keeps_the_undelivered_handoff_the_store_and_the_session(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "store", STALE_BUILD)
    queue_agent_responses(project, "designer", build_outcome_response("done", "Brief."))
    queue_agent_responses(project, "planner", build_outcome_response("done", "Plan."))
    queue_agent_responses(
        project, "builder", build_outcome_response("stale", "Spec changed.", session="build-1")
    )
    with pytest.raises(Escalation) as escalation:
        run_workflow("store", load_workflow("store", project), "issue #9", project)
    assert str(escalation.value) == "Spec changed."
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == (
        "design: done\nplan: done\nbuild: stale\nescalation at build · spent Ns\n"
    )
    assert captured.err == ""
    state = read_project_state(project)
    assert state["node"] == "build"
    assert state["handoff"] == ["plan", "Plan."]
    assert state["store"] == {"brief": "Brief.", "plan": "Plan."}
    assert state["sessions"] == {"build": "build-1"}


def test_resume_after_an_escalation_re_enters_the_node_as_a_grace_entry(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "store", STALE_BUILD)
    write_previous_run(
        project,
        "store",
        "build",
        "escalation",
        input="issue #9",
        reason="Spec changed.",
        handoff=["plan", "Plan."],
        store={"brief": "Brief.", "plan": "Plan."},
        sessions={"build": "build-1"},
        visits={"design": 1, "plan": 1, "build": 1},
        node_runs={"design": 1, "plan": 1, "build": 1},
    )
    queue_agent_responses(project, "builder", build_outcome_response("done", session="build-1"))
    resume_run(project)
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "build: done\ncheck: pass\nEND · spent Ns\n"
    assert captured.err == ""
    assert read_project_state(project)["visits"] == {"design": 1, "plan": 1, "build": 2, "check": 1}
    start_event = find_event(project, "build#2", "start")
    assert start_event["handoff"] == {"source": "plan", "text": "Plan."}
    assert start_event["store"] == {"plan": "Plan.", "brief": "Brief."}
    assert start_event["session"] == "build-1"
    [argv] = read_spawn_argv(project)
    assert find_flag_value(argv, "--resume") == "build-1"


def test_a_fanned_out_outcome_routed_to_escalate_stops_the_run_after_the_fan_out(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "escalating_fan")
    queue_agent_responses(
        project, "reviewer", build_outcome_response("stale", "Spec changed.", session="review-1")
    )
    with pytest.raises(Escalation) as escalation:
        run_workflow("escalating_fan", load_workflow("escalating_fan", project), "input", project)
    assert str(escalation.value) == "Spec changed."
    captured = capsys.readouterr()
    assert sort_fan_out_lines(captured.out, 0, 2) == [
        "checks/lint: pass",
        "checks/review: stale",
        "checks: escalation",
        "escalation at review · spent Ns",
    ]
    assert captured.err == ""
    state = read_project_state(project)
    assert state["node"] == "checks"
    assert state["stopped"] == "escalation"
    assert state["reason"] == "Spec changed."
    assert state["sessions"] == {"review": "review-1"}
    assert state["visits"] == {"checks": 1}
    assert "handoff" not in state
    review_end = find_event(project, "review#1", "end")
    assert (review_end["outcome"], review_end["handoff"], review_end["target"]) == (
        "stale",
        "Spec changed.",
        "ESCALATE",
    )
    lint_end = find_event(project, "lint#1", "end")
    assert (lint_end["outcome"], lint_end["target"]) == ("pass", None)
    checks_end = find_event(project, "checks#1", "end")
    assert checks_end["escalation"] == "review"
    assert "outcome" not in checks_end
    assert checks_end["target"] is None
    assert checks_end["handoff"] == "review: stale\nSpec changed.\n\nlint: pass"
    assert read_project_journal(project)[-1]["node"] == "review"


@pytest.mark.parametrize(
    "map_order", [["review", "lint"], ["lint", "review"]], ids=["review-first", "lint-first"]
)
def test_the_first_escalating_node_in_map_order_stops_the_run(
    project: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    map_order: list[str],
) -> None:
    write_workflow(
        project,
        "escalating_fan",
        {
            "nodes.checks.map": map_order,
            "nodes.lint": {
                "agent": "linter",
                "outcomes": ["pass", "stale"],
                "transitions": {"stale": "ESCALATE"},
            },
        },
    )
    queue_agent_responses(project, "reviewer", build_outcome_response("stale", "Review stale."))
    queue_agent_responses(project, "linter", build_outcome_response("stale", "Lint stale."))
    first_node = map_order[0]
    first_message = {"review": "Review stale.", "lint": "Lint stale."}[first_node]
    with pytest.raises(Escalation) as escalation:
        run_workflow("escalating_fan", load_workflow("escalating_fan", project), "input", project)
    assert str(escalation.value) == first_message
    captured = capsys.readouterr()
    assert sort_fan_out_lines(captured.out, 0, 2) == [
        "checks/lint: stale",
        "checks/review: stale",
        "checks: escalation",
        f"escalation at {first_node} · spent Ns",
    ]
    assert captured.err == ""
    state = read_project_state(project)
    assert (state["node"], state["stopped"], state["reason"]) == (
        "checks",
        "escalation",
        first_message,
    )
    assert read_project_journal(project)[-1]["node"] == first_node


def test_a_fanned_out_command_outcome_routed_to_escalate_stops_with_the_fallback_message(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project,
        "escalating_fan",
        {"nodes.lint": {"command": "true", "transitions": {"pass": "ESCALATE"}}},
    )
    queue_agent_responses(project, "reviewer", build_outcome_response("pass"))
    message = "node 'lint': outcome 'pass' routes to ESCALATE"
    with pytest.raises(Escalation) as escalation:
        run_workflow("escalating_fan", load_workflow("escalating_fan", project), "input", project)
    assert str(escalation.value) == message
    captured = capsys.readouterr()
    assert sort_fan_out_lines(captured.out, 0, 2) == [
        "checks/lint: pass",
        "checks/review: pass",
        "checks: escalation",
        "escalation at lint · spent Ns",
    ]
    assert captured.err == ""
    state = read_project_state(project)
    assert (state["node"], state["stopped"], state["reason"]) == ("checks", "escalation", message)
    assert read_project_journal(project)[-1]["node"] == "lint"


def test_a_failed_fanned_out_command_routed_to_escalate_stops_with_its_handoff(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project,
        "escalating_fan",
        {"nodes.lint": {"command": "false", "transitions": {"fail": "ESCALATE"}}},
    )
    queue_agent_responses(project, "reviewer", build_outcome_response("pass"))
    with pytest.raises(Escalation) as escalation:
        run_workflow("escalating_fan", load_workflow("escalating_fan", project), "input", project)
    [run_record] = list_run_records()
    message = f"false\nexit 1\n{run_record}/lint#1.stdout\n{run_record}/lint#1.stderr"
    assert str(escalation.value) == message
    captured = capsys.readouterr()
    assert sort_fan_out_lines(captured.out, 0, 2) == [
        "checks/lint: fail",
        "checks/review: pass",
        "checks: escalation",
        "escalation at lint · spent Ns",
    ]
    assert captured.err == ""
    state = read_project_state(project)
    assert (state["node"], state["stopped"], state["reason"]) == ("checks", "escalation", message)
    assert read_project_journal(project)[-1]["node"] == "lint"


def test_a_fanned_out_failure_never_escalates(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project,
        "fan",
        {
            "nodes.typecheck": {
                "command": "workgraph-no-such-cmd",
                "transitions": {"fail": "ESCALATE"},
            }
        },
    )
    run_workflow("fan", load_workflow("fan", project), "input", project)
    captured = capsys.readouterr()
    assert sort_fan_out_lines(captured.out, 0, 2) == [
        "checks/lint: pass",
        "checks/typecheck: fail",
        "checks: fail",
        "END · spent Ns",
    ]
    assert captured.err == ""
    typecheck_end = find_event(project, "typecheck#1", "end")
    assert typecheck_end["failure"] == (
        "node 'typecheck': spawn failure: [Errno 2] No such file or directory:"
        " 'workgraph-no-such-cmd'"
    )
    assert typecheck_end["target"] is None


def test_an_escalating_fanned_out_node_leaves_its_slot_and_a_sibling_writes_its_own(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "store_fan", STALE_AUDIT)
    queue_agent_responses(project, "designer", build_outcome_response("done", "Brief."))
    queue_agent_responses(project, "critic", build_outcome_response("pass", "Critique 1."))
    queue_agent_responses(project, "auditor", build_outcome_response("stale", "Spec changed."))
    with pytest.raises(Escalation) as escalation:
        run_workflow("store_fan", load_workflow("store_fan", project), "issue #9", project)
    assert str(escalation.value) == "Spec changed."
    captured = capsys.readouterr()
    assert sort_fan_out_lines(captured.out, 1, 4) == [
        "design: done",
        "review/audit: stale",
        "review/critique: pass",
        "review/probe: pass",
        "review: escalation",
        "escalation at audit · spent Ns",
    ]
    assert captured.err == ""
    assert read_project_state(project)["store"] == {"brief": "Brief.", "critique": "Critique 1."}
    assert find_event(project, "audit#1", "start")["store"] == {"brief": "Brief."}


def test_resume_after_a_fan_out_escalation_delivers_the_store_the_siblings_wrote(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "store_fan", STALE_AUDIT)
    write_previous_run(
        project,
        "store_fan",
        "review",
        "escalation",
        input="issue #9",
        reason="Spec changed.",
        handoff=["design", "Brief."],
        store={"brief": "Brief.", "critique": "Critique 1."},
        visits={"design": 1, "review": 1},
        node_runs={"design": 1, "review": 1, "critique": 1, "audit": 1, "probe": 1},
    )
    queue_agent_responses(project, "critic", build_outcome_response("pass", "Critique 2."))
    queue_agent_responses(project, "auditor", build_outcome_response("pass"))
    queue_agent_responses(project, "summarizer", build_outcome_response("done"))
    resume_run(project)
    captured = capsys.readouterr()
    assert sort_fan_out_lines(captured.out, 0, 3) == [
        "review/audit: pass",
        "review/critique: pass",
        "review/probe: pass",
        "review: pass",
        "summarize: done",
        "END · spent Ns",
    ]
    assert captured.err == ""
    assert find_event(project, "audit#2", "start")["store"] == {
        "brief": "Brief.",
        "critique": "Critique 1.",
    }


def test_resume_after_a_fan_out_escalation_re_enters_the_map_node(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "escalating_fan")
    write_previous_run(
        project,
        "escalating_fan",
        "checks",
        "escalation",
        reason="Spec changed.",
        sessions={"review": "review-1"},
        node_runs={"checks": 1, "review": 1, "lint": 1},
    )
    queue_agent_responses(project, "reviewer", build_outcome_response("pass"))
    resume_run(project)
    captured = capsys.readouterr()
    assert sort_fan_out_lines(captured.out, 0, 2) == [
        "checks/lint: pass",
        "checks/review: pass",
        "checks: pass",
        "END · spent Ns",
    ]
    assert captured.err == ""
    assert read_project_state(project)["visits"] == {"checks": 2}
    started_node_runs = {
        event["node"] for event in read_project_journal(project) if event["event"] == "start"
    }
    assert {"checks#2", "review#2", "lint#2"} <= started_node_runs
    assert find_event(project, "review#2", "start")["session"] == "review-1"


@pytest.mark.parametrize(
    ("events", "expected_line"),
    [
        pytest.param(
            [
                {"event": "start", "ago": 60, "node": "verify#1", "kind": "map"},
                {"event": "start", "ago": 7, "node": "lint#1", "kind": "command", "map": "verify"},
            ],
            "running verify/lint#1 7s… · spent 1m05s",
            id="ends-on-start",
        ),
        pytest.param(
            [
                {"event": "start", "ago": 60, "node": "verify#1", "kind": "map"},
                {"event": "start", "ago": 60, "node": "lint#1", "kind": "command", "map": "verify"},
                {"event": "start", "ago": 50, "node": "test#1", "kind": "command", "map": "verify"},
                {"event": "end", "ago": 2, "node": "lint#1", "map": "verify"},
            ],
            "running verify/test#1 50s… · spent 1m05s",
            id="ends-on-a-fanned-out-end",
        ),
        pytest.param(
            [
                {"event": "start", "ago": 20, "node": "verify#1", "kind": "map"},
                {"event": "end", "ago": 10, "node": "verify#1"},
                {"event": "limit", "ago": 10, "node": "verify", "target": "END"},
            ],
            "running verify#1 20s… · spent 1m05s",
            id="ends-on-limit",
        ),
        pytest.param(
            [
                {"event": "start", "ago": 20, "node": "verify#1", "kind": "map"},
                {"event": "end", "ago": 10, "node": "verify#1"},
                {
                    "event": "stop",
                    "ago": 10,
                    "reason": "failure",
                    "node": "verify",
                    "spent_time": 65,
                    "spent_cost": 0,
                    "message": "verify failed",
                },
                {"event": "resume", "ago": 3},
            ],
            "running verify 3s… · spent 1m05s",
            id="ends-on-resume",
        ),
    ],
)
def test_the_running_line_names_the_node_run_of_the_last_start(
    frozen_clock: None, events: list[dict[str, Any]], expected_line: str
) -> None:
    run_event = {"event": "run", "ago": 60, "workflow": "fan", "input": "i", "start": "verify"}
    events = [run_event, *events]
    for event in events:
        event["time"] = (FROZEN_NOW - timedelta(seconds=event.pop("ago"))).isoformat(
            timespec="seconds"
        )
    state = {"workflow": "fan", "input": "i", "node": "verify", "spent_time": 65}
    assert format_running_line(state, events).plain == expected_line


def test_read_journal_drops_a_trailing_partial_line() -> None:
    run_record = create_run_record()
    (run_record / "journal.jsonl").write_text(
        '{"event": "run", "workflow": "fan"}\n{"event": "start", "node": "verify#1"}\n{"event": "sta'
    )
    assert read_journal(run_record) == [
        {"event": "run", "workflow": "fan"},
        {"event": "start", "node": "verify#1"},
    ]

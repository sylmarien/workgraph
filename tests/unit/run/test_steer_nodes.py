"""Unit tests of the park of a run at a steer node and of the resume from it."""

import json
from pathlib import Path
from typing import Any

import pytest

from tests.util.harness_output import (
    build_outcome_response,
    find_flag_value,
    queue_agent_responses,
    read_spawn_argv,
)
from tests.util.processes import mask_durations
from tests.util.run_records import (
    build_command_handoff,
    build_stop_event,
    find_event,
    read_journal_events,
    read_node_run_file,
    read_project_journal_events,
    read_project_state,
    read_run_state_and_run_records_bytes,
)
from tests.util.workflow_files import write_workflow
from workgraph.run import DecisionError, Park, resume_run, run_workflow
from workgraph.workflow import load_workflow

CHECK_COMMAND = "sh -c 'cat \"$WORKGRAPH_INSTRUCTION\" 2>/dev/null; test -f fixed'"
FIRST_SLEEP_COMMAND = "sh -c 'sleep 0.2; exit 1'"


def park_run(workflow_name: str, directory: Path) -> None:
    """Run the workflow that write_workflow wrote until it parks."""
    with pytest.raises(Park):
        run_workflow(workflow_name, load_workflow(workflow_name, directory), "issue #9", directory)


def test_a_node_run_whose_chosen_target_is_a_steer_node_parks_the_run_with_the_handoff_of_the_sender(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "steer")
    park_run("steer", project)
    first_handoff = build_command_handoff("false", 1, "fail", "first#1")
    check_handoff = build_command_handoff(CHECK_COMMAND, 1, "fail", "check#1")
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == (
        "first: fail\ncheck: fail\nask-human: parked\n"
        "parked at ask-human from check: Fix it, then resume. · spent Ns\n"
        f"Review material from check:\n{check_handoff}\n"
    )
    assert captured.err == ""
    state = read_project_state(project)
    assert (state["node"], state["stopped"]) == ("ask-human", "steer")
    assert state["handoff"] == ["check", check_handoff]
    assert state["steer"] == {"sender": "check", "handoff": ["first", first_handoff]}
    assert read_journal_events(project)[-1] == build_stop_event(
        "steer", "ask-human", sender="check", steer="Fix it, then resume."
    )


def test_a_node_run_whose_chosen_target_is_a_steer_node_checks_no_budget(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "steer_soft_limit")
    park_run("steer_soft_limit", project)
    slow_handoff = build_command_handoff("sh -c 'sleep 0.2; exit 1'", 1, "fail", "slow#1")
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == (
        "slow: fail\nask-human: parked\n"
        "parked at ask-human from slow: Fix it, then resume. · spent Ns\n"
        f"Review material from slow:\n{slow_handoff}\n"
    )
    assert captured.err == ""
    assert read_project_journal_events(project, "budget") == []
    assert "reached_budget" not in read_project_state(project)


def test_a_node_run_whose_chosen_target_is_a_steer_node_keeps_continue(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "steer_continue")
    park_run("steer_continue", project)
    first_handoff = build_command_handoff(FIRST_SLEEP_COMMAND, 1, "fail", "first#1")
    note_handoff = build_command_handoff("sh -c 'test -f fixed'", 1, "fail", "note#1")
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == (
        "first: fail\nnote: fail\nask-human: parked\n"
        "parked at ask-human from note: Fix it, then resume. · spent Ns\n"
        f"Review material from note:\n{note_handoff}\n"
    )
    assert captured.err == ""
    state = read_project_state(project)
    assert state["continue"] == {"node": "next", "handoff": ["first", first_handoff]}
    assert state["steer"] == {"sender": "note", "handoff": ["first", first_handoff]}


def test_a_node_run_whose_chosen_target_is_a_steer_node_leaves_its_slot_unchanged(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project,
        "steer_agent",
        {
            "nodes.implement": {
                "agent": "implementer",
                "outcomes": ["done", "blocked"],
                "store": "summary",
                "transitions": {"done": "implement", "blocked": "ask-human"},
            }
        },
    )
    queue_agent_responses(
        project,
        "implementer",
        build_outcome_response("done", "first text"),
        build_outcome_response("blocked", "blocked text"),
    )
    park_run("steer_agent", project)
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == (
        "first: fail\nimplement: done\nimplement: blocked\nask-human: parked\n"
        "parked at ask-human from implement: Fix it, then resume. · spent Ns\n"
        "Review material from implement:\nblocked text\n"
    )
    assert captured.err == ""
    assert read_project_state(project)["store"] == {"summary": "first text"}


def test_a_resume_at_a_steer_node_runs_the_command_sender_again_with_the_handoff_it_first_received_and_the_instruction(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "steer")
    park_run("steer", project)
    (project / "fixed").touch()
    capsys.readouterr()
    resume_run(project, instruction="retry")
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: pass\nEND · spent Ns\n"
    assert captured.err == ""
    assert find_event(project, "check#2", "start")["handoff"] == {
        "source": "first",
        "text": build_command_handoff("false", 1, "fail", "first#1"),
    }
    assert read_node_run_file("check#2", "stdout", project) == "retry"
    state = read_project_state(project)
    assert state["visits"] == {"first": 1, "check": 2, "ask-human": 1}
    assert "steer" not in state
    [resume_event] = [event for event in read_journal_events(project) if event["event"] == "resume"]
    assert resume_event == {"event": "resume", "instruction": "retry"}


def test_a_resume_at_a_steer_node_that_the_workflow_no_longer_declares_runs_the_sender_again(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "steer")
    park_run("steer", project)
    write_workflow(
        project, "steer", {"nodes.ask-human": None, "nodes.check.transitions.fail": "END"}
    )
    (project / "fixed").touch()
    capsys.readouterr()
    resume_run(project)
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: pass\nEND · spent Ns\n"
    assert captured.err == ""


@pytest.mark.parametrize(
    ("instruction", "instruction_block"),
    [
        pytest.param("go on", "\n\nInstruction from the human:\ngo on", id="instruction"),
        pytest.param(None, "", id="no-instruction"),
    ],
)
def test_a_resume_at_a_steer_node_resumes_the_agent_session_of_the_sender(
    project: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    instruction: str | None,
    instruction_block: str,
) -> None:
    write_workflow(project, "steer_agent")
    queue_agent_responses(
        project,
        "implementer",
        build_outcome_response("blocked", "The database is down.", session="implement-1"),
        build_outcome_response("done", session="implement-1"),
    )
    park_run("steer_agent", project)
    capsys.readouterr()
    resume_run(project, instruction=instruction)
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "implement: done\nEND · spent Ns\n"
    assert captured.err == ""
    assert find_event(project, "implement#2", "start")["session"] == "implement-1"
    [_, resumed_argv] = read_spawn_argv(project)
    assert find_flag_value(resumed_argv, "--resume") == "implement-1"
    first_handoff = build_command_handoff("false", 1, "fail", "first#1")
    assert read_node_run_file("implement#2", "prompt", project) == (
        f"Handoff from first:\n{first_handoff}{instruction_block}"
    )


@pytest.mark.parametrize(
    ("resume_options", "message"),
    [
        pytest.param(
            {"decision": "accept"},
            "the run is parked at steer node 'ask-human'; drop --decision",
            id="decision",
        ),
        pytest.param(
            {"feedback": "x"},
            "the run is parked at steer node 'ask-human'; drop --feedback",
            id="feedback",
        ),
    ],
)
def test_a_resume_at_a_steer_node_refuses_a_decision_and_feedback_and_changes_nothing(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    resume_options: dict[str, Any],
    message: str,
) -> None:
    write_workflow(project, "steer")
    park_run("steer", project)
    capsys.readouterr()
    bytes_before = read_run_state_and_run_records_bytes(project)
    with pytest.raises(DecisionError) as error:
        resume_run(project, **resume_options)
    assert str(error.value) == message
    assert read_run_state_and_run_records_bytes(project) == bytes_before
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "")


def park_at_the_steer_node_of_the_gate(project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Park the steer_gate run at approve, then reject it, which parks the run at ask-human."""
    write_workflow(project, "steer_gate")
    park_run("steer_gate", project)
    capsys.readouterr()
    with pytest.raises(Park):
        resume_run(project, decision="reject", feedback="no")


def test_a_decision_whose_chosen_target_is_a_steer_node_parks_there_with_the_gate_as_the_sender(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    park_at_the_steer_node_of_the_gate(project, capsys)
    first_handoff = build_command_handoff("false", 1, "fail", "first#1")
    feedback_handoff = json.dumps({"received": first_handoff, "feedback": "no"})
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == (
        "approve: reject\nask-human: parked\n"
        "parked at ask-human from approve: Fix it, then resume. · spent Ns\n"
        f"Review material from approve:\n{feedback_handoff}\n"
    )
    assert captured.err == ""
    assert read_project_state(project)["steer"] == {
        "sender": "approve",
        "handoff": ["first", first_handoff],
    }


def test_a_resume_at_a_steer_node_whose_sender_is_a_gate_parks_at_the_gate_with_the_handoff_it_first_received(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    park_at_the_steer_node_of_the_gate(project, capsys)
    capsys.readouterr()
    with pytest.raises(Park):
        resume_run(project)
    first_handoff = build_command_handoff("false", 1, "fail", "first#1")
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == (
        "approve: parked\nparked at approve: Ship? · spent Ns\ndecisions: accept, reject (--feedback)\n"
        f"Review material from first:\n{first_handoff}\n"
    )
    assert captured.err == ""
    assert read_project_state(project)["visits"] == {"first": 1, "approve": 1, "ask-human": 1}


def test_a_resume_at_a_steer_node_refuses_a_reached_soft_limit_and_changes_nothing(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "steer_soft_limit")
    park_run("steer_soft_limit", project)
    capsys.readouterr()
    bytes_before = read_run_state_and_run_records_bytes(project)
    with pytest.raises(DecisionError) as error:
        resume_run(project)
    assert str(error.value) == (
        "the run is at or past its soft time limit of 0.1 s;"
        " pass --add budget.time_soft=<duration> to resume"
    )
    assert read_run_state_and_run_records_bytes(project) == bytes_before
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "")


def test_a_resume_at_a_steer_node_runs_the_sender_under_continue_and_its_continue_target_enters_the_continue_node(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "steer_continue")
    park_run("steer_continue", project)
    (project / "fixed").touch()
    capsys.readouterr()
    resume_run(project, value_changes=[("add", "budget.time_soft", "1h")])
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "note: pass\nnext: pass\nEND · spent Ns\n"
    assert captured.err == ""
    assert find_event(project, "next#1", "start")["handoff"] == {
        "source": "first",
        "text": build_command_handoff(FIRST_SLEEP_COMMAND, 1, "fail", "first#1"),
    }


def test_a_decision_whose_chosen_target_is_a_steer_node_keeps_continue_for_the_next_decision_of_the_gate(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project,
        "steer_continue",
        {
            "nodes.note": {
                "gate": "More time?",
                "transitions": {"accept": "CONTINUE", "reject": "ask-human"},
            }
        },
    )
    park_run("steer_continue", project)
    capsys.readouterr()
    first_handoff = build_command_handoff(FIRST_SLEEP_COMMAND, 1, "fail", "first#1")
    with pytest.raises(Park):
        resume_run(
            project,
            decision="reject",
            feedback="wait",
            value_changes=[("add", "budget.time_soft", "1h")],
        )
    feedback_handoff = json.dumps({"received": first_handoff, "feedback": "wait"})
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == (
        "note: reject\nask-human: parked\n"
        "parked at ask-human from note: Fix it, then resume. · spent Ns\n"
        f"Review material from note:\n{feedback_handoff}\n"
    )
    assert captured.err == ""
    state = read_project_state(project)
    assert state["node"] == "ask-human"
    assert state["continue"] == {"node": "next", "handoff": ["first", first_handoff]}
    with pytest.raises(Park):
        resume_run(project)
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == (
        "note: parked\nparked at note: More time? · spent Ns\ndecisions: accept, reject (--feedback)\n"
        f"Review material from first:\n{first_handoff}\n"
    )
    assert captured.err == ""
    resume_run(project, decision="accept")
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "note: accept\nnext: pass\nEND · spent Ns\n"
    assert captured.err == ""
    assert find_event(project, "next#1", "start")["handoff"] == {
        "source": "first",
        "text": first_handoff,
    }

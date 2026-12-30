"""Unit tests of the outcome request, through run_workflow()."""

import json
from pathlib import Path
from typing import Any

import pytest

from tests.util.harness_output import (
    COPILOT_NO_OUTCOME_RESPONSE,
    OUTCOME_REQUEST_MESSAGE,
    build_amp_line,
    build_amp_response,
    build_antigravity_init,
    build_antigravity_response,
    build_antigravity_result,
    build_argument_lists_claude_argv,
    build_codex_event,
    build_codex_response,
    build_codex_thread_event,
    build_copilot_error_response,
    build_copilot_response,
    build_outcome_response,
    build_pi_message_end,
    build_pi_response,
    build_pi_session_event,
    find_flag_value,
    queue_agent_responses,
    queue_responses,
    read_spawn_argv,
    read_spawn_prompts,
)
from tests.util.processes import read_masked_output, sort_fan_out_lines
from tests.util.run_records import (
    ANY_SPENT_SECONDS,
    build_stop_event,
    list_run_records,
    read_journal_events,
    read_node_run_file,
    read_project_state,
)
from tests.util.workflow_files import write_and_load_workflow
from workgraph.harness.harness import NodeFailure
from workgraph.run import BudgetStop, run_workflow

NO_OUTCOME_MESSAGE = "node 'plan': agent reported no outcome from ['done']"
# The stream of a spawn that names the session s1, costs 0.5, and reports no outcome.
NO_OUTCOME_EVENTS: list[dict[str, Any]] = [
    {"type": "system", "subtype": "init", "session_id": "s1"},
    {"type": "result", "session_id": "s1", "total_cost_usd": 0.5},
]
NO_OUTCOME_RESPONSE = "\t".join(json.dumps(event) for event in NO_OUTCOME_EVENTS)
# A spawn that reports `done` in the session s1, whose cost is then 0.8.
DONE_RESPONSE = build_outcome_response("done", "h", cost=0.8, session="s1")
REWORK_NO_OUTCOME_MESSAGE = "node 'plan': agent reported no outcome from ['done', 'rework']"


def read_node_run_events(node_run_name: str, suffix: str) -> list[dict[str, Any]]:
    """Parse the JSON lines of a node run file."""
    return [json.loads(line) for line in read_node_run_file(node_run_name, suffix).splitlines()]


def test_a_spawn_without_outcome_gets_one_outcome_request_that_ends_the_node_run(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(project, "agents")
    queue_responses(project, f"{NO_OUTCOME_RESPONSE}\tSTDERRfirst spawn", DONE_RESPONSE)
    run_workflow("agents", workflow, "issue #9", Path())
    assert read_masked_output(capsys) == ("plan: done\nEND · spent Ns · $0.80\n", "")
    first_argv, second_argv = read_spawn_argv(project)
    assert "--resume" not in first_argv
    assert second_argv == [*first_argv, "--resume", "s1"]
    assert read_spawn_prompts(project) == ["issue #9", OUTCOME_REQUEST_MESSAGE]
    assert read_journal_events()[1:] == [
        {"event": "start", "node": "plan#1", "kind": "agent", "harness": "claude", "handoff": None},
        {
            "event": "outcome_request",
            "node": "plan#1",
            "error": NO_OUTCOME_MESSAGE,
            "session": "s1",
        },
        {
            "event": "end",
            "node": "plan#1",
            "outcome": "done",
            "tone": "neutral",
            "handoff": "h",
            "target": "END",
            "map": None,
            "cost": 0.8,
            "session": "s1",
            "spent_time": ANY_SPENT_SECONDS,
            "spent_cost": 0.8,
        },
        build_stop_event("end", "plan", 0.8),
    ]
    [run_record] = list_run_records()
    assert sorted(path.name for path in run_record.iterdir()) == [
        "journal.jsonl",
        "plan#1.no-outcome.prompt",
        "plan#1.no-outcome.stderr",
        "plan#1.no-outcome.stdout",
        "plan#1.prompt",
        "plan#1.stderr",
        "plan#1.stdout",
        "workflow.toml",
    ]
    assert read_node_run_file("plan#1", "no-outcome.prompt") == "issue #9"
    assert read_node_run_events("plan#1", "no-outcome.stdout") == NO_OUTCOME_EVENTS
    assert read_node_run_file("plan#1", "no-outcome.stderr") == "first spawn\n"
    assert read_node_run_file("plan#1", "prompt") == OUTCOME_REQUEST_MESSAGE
    assert read_node_run_events("plan#1", "stdout") == [json.loads(DONE_RESPONSE)]
    assert read_node_run_file("plan#1", "stderr") == ""
    state = read_project_state()
    assert state["visits"] == {"plan": 1}
    assert state["spent_cost"] == 0.8
    assert state["sessions"] == {"plan": "s1"}
    assert state["session_costs"] == {"plan": 0.8}


def test_an_outcome_request_without_outcome_fails_the_node_run_with_the_cost_of_both_spawns(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(project, "agents")
    # Both spawns report the session cost 0.5, so the outcome request adds no cost.
    queue_responses(project, NO_OUTCOME_RESPONSE, NO_OUTCOME_RESPONSE)
    with pytest.raises(NodeFailure) as error_info:
        run_workflow("agents", workflow, "issue #9", Path())
    assert str(error_info.value) == NO_OUTCOME_MESSAGE
    assert read_masked_output(capsys) == ("plan: failure\nfailure at plan · spent Ns · $0.50\n", "")
    assert read_spawn_prompts(project) == ["issue #9", OUTCOME_REQUEST_MESSAGE]
    assert read_journal_events()[2:] == [
        {
            "event": "outcome_request",
            "node": "plan#1",
            "error": NO_OUTCOME_MESSAGE,
            "session": "s1",
        },
        {
            "event": "end",
            "node": "plan#1",
            "failure": NO_OUTCOME_MESSAGE,
            "handoff": None,
            "target": None,
            "map": None,
            "cost": 0.5,
            "session": "s1",
            "spent_time": ANY_SPENT_SECONDS,
            "spent_cost": 0.5,
        },
        build_stop_event("failure", "plan", 0.5, message=NO_OUTCOME_MESSAGE),
    ]
    state = read_project_state()
    assert state["stopped"] == "failure"
    assert state["visits"] == {}
    assert state["spent_cost"] == 0.5
    assert state["sessions"] == {"plan": "s1"}
    assert state["session_costs"] == {"plan": 0.5}


def test_a_failed_outcome_request_whose_stdout_names_no_session_stores_the_session_it_resumed(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(project, "agents")
    queue_responses(project, NO_OUTCOME_RESPONSE, '{"type": "result"}')
    with pytest.raises(NodeFailure) as error_info:
        run_workflow("agents", workflow, "issue #9", Path())
    assert str(error_info.value) == NO_OUTCOME_MESSAGE
    assert read_masked_output(capsys) == ("plan: failure\nfailure at plan · spent Ns · $0.50\n", "")
    first_argv, second_argv = read_spawn_argv(project)
    assert second_argv == [*first_argv, "--resume", "s1"]
    assert read_node_run_events("plan#1", "stdout") == [{"type": "result"}]
    assert read_journal_events()[2:] == [
        {
            "event": "outcome_request",
            "node": "plan#1",
            "error": NO_OUTCOME_MESSAGE,
            "session": "s1",
        },
        {
            "event": "end",
            "node": "plan#1",
            "failure": NO_OUTCOME_MESSAGE,
            "handoff": None,
            "target": None,
            "map": None,
            "cost": 0.5,
            "session": "s1",
            "spent_time": ANY_SPENT_SECONDS,
            "spent_cost": 0.5,
        },
        build_stop_event("failure", "plan", 0.5, message=NO_OUTCOME_MESSAGE),
    ]
    state = read_project_state()
    assert state["stopped"] == "failure"
    assert state["visits"] == {}
    assert state["spent_cost"] == 0.5
    assert state["sessions"] == {"plan": "s1"}
    assert state["session_costs"] == {"plan": 0.5}


def test_each_node_run_of_a_loop_makes_its_own_outcome_request(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(project, "rework")
    rework_response = build_outcome_response("rework", "Again.", session="s1")
    queue_responses(
        project, NO_OUTCOME_RESPONSE, rework_response, NO_OUTCOME_RESPONSE, DONE_RESPONSE
    )
    run_workflow("rework", workflow, "issue #9", Path())
    assert read_masked_output(capsys) == ("plan: rework\nplan: done\nEND · spent Ns · $0.80\n", "")
    first_argv, *later_argvs = read_spawn_argv(project)
    assert "--resume" not in first_argv
    assert later_argvs == [[*first_argv, "--resume", "s1"]] * 3
    assert read_spawn_prompts(project) == [
        "issue #9",
        OUTCOME_REQUEST_MESSAGE,
        "Handoff from plan:\nAgain.",
        OUTCOME_REQUEST_MESSAGE,
    ]
    assert read_journal_events()[1:] == [
        {"event": "start", "node": "plan#1", "kind": "agent", "harness": "claude", "handoff": None},
        {
            "event": "outcome_request",
            "node": "plan#1",
            "error": REWORK_NO_OUTCOME_MESSAGE,
            "session": "s1",
        },
        {
            "event": "end",
            "node": "plan#1",
            "outcome": "rework",
            "tone": "neutral",
            "handoff": "Again.",
            "target": "plan",
            "map": None,
            "cost": 0.5,
            "session": "s1",
            "spent_time": ANY_SPENT_SECONDS,
            "spent_cost": 0.5,
        },
        {
            "event": "start",
            "node": "plan#2",
            "kind": "agent",
            "harness": "claude",
            "handoff": {"source": "plan", "text": "Again."},
            "session": "s1",
        },
        {
            "event": "outcome_request",
            "node": "plan#2",
            "error": REWORK_NO_OUTCOME_MESSAGE,
            "session": "s1",
        },
        {
            "event": "end",
            "node": "plan#2",
            "outcome": "done",
            "tone": "neutral",
            "handoff": "h",
            "target": "END",
            "map": None,
            # The session holds 0.5 before plan#2, and its last spawn reports 0.8.
            "cost": pytest.approx(0.3),
            "session": "s1",
            "spent_time": ANY_SPENT_SECONDS,
            "spent_cost": 0.8,
        },
        build_stop_event("end", "plan", 0.8),
    ]
    [run_record] = list_run_records()
    assert sorted(path.name for path in run_record.iterdir()) == [
        "journal.jsonl",
        "plan#1.no-outcome.prompt",
        "plan#1.no-outcome.stderr",
        "plan#1.no-outcome.stdout",
        "plan#1.prompt",
        "plan#1.stderr",
        "plan#1.stdout",
        "plan#2.no-outcome.prompt",
        "plan#2.no-outcome.stderr",
        "plan#2.no-outcome.stdout",
        "plan#2.prompt",
        "plan#2.stderr",
        "plan#2.stdout",
        "workflow.toml",
    ]
    assert read_node_run_file("plan#1", "no-outcome.prompt") == "issue #9"
    assert read_node_run_events("plan#1", "no-outcome.stdout") == NO_OUTCOME_EVENTS
    assert read_node_run_file("plan#1", "prompt") == OUTCOME_REQUEST_MESSAGE
    assert read_node_run_events("plan#1", "stdout") == [json.loads(rework_response)]
    assert read_node_run_file("plan#2", "no-outcome.prompt") == "Handoff from plan:\nAgain."
    assert read_node_run_events("plan#2", "no-outcome.stdout") == NO_OUTCOME_EVENTS
    assert read_node_run_file("plan#2", "prompt") == OUTCOME_REQUEST_MESSAGE
    assert read_node_run_events("plan#2", "stdout") == [json.loads(DONE_RESPONSE)]
    state = read_project_state()
    assert state["visits"] == {"plan": 2}
    assert state["spent_cost"] == 0.8
    assert state["sessions"] == {"plan": "s1"}
    assert state["session_costs"] == {"plan": 0.8}


def test_an_outcome_request_that_exits_non_zero_fails_the_node_run_without_a_fallback(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(project, "agents")
    queue_responses(project, NO_OUTCOME_RESPONSE, "EXIT1")
    exit_message = "node 'plan': agent exited with code 1"
    with pytest.raises(NodeFailure) as error_info:
        run_workflow("agents", workflow, "issue #9", Path())
    assert str(error_info.value) == exit_message
    assert read_masked_output(capsys) == ("plan: failure\nfailure at plan · spent Ns · $0.50\n", "")
    first_argv, second_argv = read_spawn_argv(project)
    assert second_argv == [*first_argv, "--resume", "s1"]
    assert read_spawn_prompts(project) == ["issue #9", OUTCOME_REQUEST_MESSAGE]
    assert read_journal_events()[2:] == [
        {
            "event": "outcome_request",
            "node": "plan#1",
            "error": NO_OUTCOME_MESSAGE,
            "session": "s1",
        },
        {
            "event": "end",
            "node": "plan#1",
            "failure": exit_message,
            "handoff": None,
            "target": None,
            "map": None,
            "cost": 0.5,
            "session": "s1",
            "spent_time": ANY_SPENT_SECONDS,
            "spent_cost": 0.5,
        },
        build_stop_event("failure", "plan", 0.5, message=exit_message),
    ]
    [run_record] = list_run_records()
    assert sorted(path.name for path in run_record.iterdir()) == [
        "journal.jsonl",
        "plan#1.no-outcome.prompt",
        "plan#1.no-outcome.stderr",
        "plan#1.no-outcome.stdout",
        "plan#1.prompt",
        "plan#1.stderr",
        "plan#1.stdout",
        "workflow.toml",
    ]
    assert read_node_run_events("plan#1", "no-outcome.stdout") == NO_OUTCOME_EVENTS
    assert read_node_run_file("plan#1", "stdout") == ""
    state = read_project_state()
    assert state["stopped"] == "failure"
    assert state["visits"] == {}
    assert state["spent_cost"] == 0.5
    assert state["sessions"] == {"plan": "s1"}
    assert state["session_costs"] == {"plan": 0.5}


def test_an_outcome_request_that_exits_non_zero_fails_the_node_run_with_the_agent_error_message(
    project: Path, fake_copilot: None, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(project, "agents", {"defaults.harness": "copilot"})
    queue_responses(
        project,
        COPILOT_NO_OUTCOME_RESPONSE,
        build_copilot_error_response(
            "400 The response was filtered due to the prompt triggering the content management"
            " policy."
        ),
    )
    failure_message = (
        "node 'plan': agent exited with code 1: 400 The response was filtered due to the prompt"
        " triggering the content management policy."
    )
    with pytest.raises(NodeFailure) as error_info:
        run_workflow("agents", workflow, "issue #9", Path())
    assert str(error_info.value) == failure_message
    assert read_masked_output(capsys) == ("plan: failure\nfailure at plan · spent Ns\n", "")
    assert read_spawn_prompts(project, "copilot") == ["issue #9", OUTCOME_REQUEST_MESSAGE]
    assert read_journal_events()[2:] == [
        {
            "event": "outcome_request",
            "node": "plan#1",
            "error": NO_OUTCOME_MESSAGE,
            "session": "copilot-session-1",
        },
        {
            "event": "end",
            "node": "plan#1",
            "failure": failure_message,
            "handoff": None,
            "target": None,
            "map": None,
            "cost": 0,
            "session": "copilot-session-1",
            "spent_time": ANY_SPENT_SECONDS,
            "spent_cost": 0,
        },
        build_stop_event("failure", "plan", message=failure_message),
    ]
    state = read_project_state()
    assert state["stopped"] == "failure"
    assert state["reason"] == failure_message
    assert state["visits"] == {}
    assert state["spent_cost"] == 0
    assert state["sessions"] == {"plan": "copilot-session-1"}
    assert state["session_costs"] == {"plan": 0}


def test_an_outcome_request_follows_the_fresh_spawn_of_a_fallback(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(project, "rework")
    rework_response = build_outcome_response("rework", "Again.", cost=0.2, session="s1")
    resumed_spawn_event = {"type": "system", "subtype": "init", "session_id": "s1"}
    fresh_spawn_events = [{**event, "session_id": "s2"} for event in NO_OUTCOME_EVENTS]
    done_response = build_outcome_response("done", "h", cost=0.8, session="s2")
    queue_responses(
        project,
        rework_response,
        f"{json.dumps(resumed_spawn_event)}\tSTDERRresumed spawn\tEXIT1",
        "\t".join([*map(json.dumps, fresh_spawn_events), "STDERRfresh spawn"]),
        done_response,
    )
    run_workflow("rework", workflow, "issue #9", Path())
    assert read_masked_output(capsys) == ("plan: rework\nplan: done\nEND · spent Ns · $1.00\n", "")
    first_argv, resumed_argv, fresh_argv, outcome_request_argv = read_spawn_argv(project)
    assert "--resume" not in first_argv
    assert resumed_argv == [*first_argv, "--resume", "s1"]
    assert fresh_argv == first_argv
    assert outcome_request_argv == [*first_argv, "--resume", "s2"]
    fresh_prompt = "issue #9\n\nHandoff from plan:\nAgain."
    assert read_spawn_prompts(project) == [
        "issue #9",
        "Handoff from plan:\nAgain.",
        fresh_prompt,
        OUTCOME_REQUEST_MESSAGE,
    ]
    assert read_journal_events()[3:] == [
        {
            "event": "start",
            "node": "plan#2",
            "kind": "agent",
            "harness": "claude",
            "handoff": {"source": "plan", "text": "Again."},
            "session": "s1",
        },
        {"event": "fallback", "node": "plan#2", "error": "node 'plan': agent exited with code 1"},
        {
            "event": "outcome_request",
            "node": "plan#2",
            "error": REWORK_NO_OUTCOME_MESSAGE,
            "session": "s2",
        },
        {
            "event": "end",
            "node": "plan#2",
            "outcome": "done",
            "tone": "neutral",
            "handoff": "h",
            "target": "END",
            "map": None,
            # The resumed spawn reports no cost, and the session s2 holds 0.8 after its two spawns.
            "cost": pytest.approx(0.8),
            "session": "s2",
            "spent_time": ANY_SPENT_SECONDS,
            "spent_cost": 1.0,
        },
        build_stop_event("end", "plan", 1.0),
    ]
    [run_record] = list_run_records()
    assert sorted(path.name for path in run_record.iterdir()) == [
        "journal.jsonl",
        "plan#1.prompt",
        "plan#1.stderr",
        "plan#1.stdout",
        "plan#2.no-outcome.prompt",
        "plan#2.no-outcome.stderr",
        "plan#2.no-outcome.stdout",
        "plan#2.prompt",
        "plan#2.resume.stderr",
        "plan#2.resume.stdout",
        "plan#2.stderr",
        "plan#2.stdout",
        "workflow.toml",
    ]
    assert read_node_run_events("plan#2", "resume.stdout") == [resumed_spawn_event]
    assert read_node_run_file("plan#2", "resume.stderr") == "resumed spawn\n"
    assert read_node_run_file("plan#2", "no-outcome.prompt") == fresh_prompt
    assert read_node_run_events("plan#2", "no-outcome.stdout") == fresh_spawn_events
    assert read_node_run_file("plan#2", "no-outcome.stderr") == "fresh spawn\n"
    assert read_node_run_file("plan#2", "prompt") == OUTCOME_REQUEST_MESSAGE
    assert read_node_run_events("plan#2", "stdout") == [json.loads(done_response)]
    assert read_node_run_file("plan#2", "stderr") == ""
    state = read_project_state()
    assert state["visits"] == {"plan": 2}
    assert state["spent_cost"] == 1.0
    assert state["sessions"] == {"plan": "s2"}
    assert state["session_costs"] == {"plan": 0.8}


def test_the_outcome_request_takes_the_resume_argument_list_and_the_fallback_takes_the_fresh_argument_list(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(project, "argument_lists")
    fallback_events = [
        {"type": "system", "subtype": "init", "session_id": "s2"},
        {"type": "result", "session_id": "s2"},
    ]
    queue_responses(
        project,
        build_outcome_response("rework", "Again.", session="s1"),
        '{"type": "system", "subtype": "init", "session_id": "s1"}\tEXIT1',
        "\t".join(json.dumps(event) for event in fallback_events),
        build_outcome_response("done", "h", session="s2"),
        build_outcome_response("done"),
    )
    run_workflow("argument_lists", workflow, "issue #9", Path())
    assert read_masked_output(capsys) == (
        "plan: rework\nplan: done\nbuild: done\nEND · spent Ns\n",
        "",
    )
    plan_argv = build_argument_lists_claude_argv("plan")
    build_argv = build_argument_lists_claude_argv("build")
    assert read_spawn_argv(project) == [
        [*plan_argv, "--fresh-item"],
        [*plan_argv, "--resume", "s1", "--resume-item"],
        [*plan_argv, "--fresh-item"],
        [*plan_argv, "--resume", "s2", "--resume-item"],
        [*build_argv, "--build-item"],
    ]
    assert read_journal_events()[1:] == [
        {"event": "start", "node": "plan#1", "kind": "agent", "harness": "claude", "handoff": None},
        {
            "event": "end",
            "node": "plan#1",
            "outcome": "rework",
            "tone": "neutral",
            "handoff": "Again.",
            "target": "plan",
            "map": None,
            "cost": 0,
            "session": "s1",
            "spent_time": ANY_SPENT_SECONDS,
            "spent_cost": 0,
        },
        {
            "event": "start",
            "node": "plan#2",
            "kind": "agent",
            "harness": "claude",
            "handoff": {"source": "plan", "text": "Again."},
            "session": "s1",
        },
        {"event": "fallback", "node": "plan#2", "error": "node 'plan': agent exited with code 1"},
        {
            "event": "outcome_request",
            "node": "plan#2",
            "error": REWORK_NO_OUTCOME_MESSAGE,
            "session": "s2",
        },
        {
            "event": "end",
            "node": "plan#2",
            "outcome": "done",
            "tone": "neutral",
            "handoff": "h",
            "target": "build",
            "map": None,
            "cost": 0,
            "session": "s2",
            "spent_time": ANY_SPENT_SECONDS,
            "spent_cost": 0,
        },
        {
            "event": "start",
            "node": "build#1",
            "kind": "agent",
            "harness": "claude",
            "handoff": {"source": "plan", "text": "h"},
        },
        {
            "event": "end",
            "node": "build#1",
            "outcome": "done",
            "tone": "neutral",
            "handoff": None,
            "target": "END",
            "map": None,
            "cost": 0,
            "spent_time": ANY_SPENT_SECONDS,
            "spent_cost": 0,
        },
        build_stop_event("end", "build"),
    ]
    state = read_project_state()
    assert state["visits"] == {"plan": 2, "build": 1}
    assert state["sessions"] == {"plan": "s2"}


def test_the_outcome_request_starts_with_the_time_of_the_earlier_spawns_spent(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(project, "rework_hard_limit", {"budget.time_hard": 2})
    # Each sleep is shorter than the hard limit of 2 s, and the two sleeps together exceed it.
    queue_responses(project, f"SLEEP1.2\t{NO_OUTCOME_RESPONSE}", f"SLEEP1.5\t{DONE_RESPONSE}")
    limit_message = "node 'plan': budget.time_hard of 2 s reached"
    with pytest.raises(BudgetStop) as error_info:
        run_workflow("rework_hard_limit", workflow, "issue #9", Path())
    assert str(error_info.value) == limit_message
    assert read_masked_output(capsys) == (
        "plan: failure\nplan: budget\nbudget at plan · spent Ns · $0.50\n",
        "",
    )
    first_argv, second_argv = read_spawn_argv(project)
    assert second_argv == [*first_argv, "--resume", "s1"]
    assert read_spawn_prompts(project) == ["issue #9", OUTCOME_REQUEST_MESSAGE]
    assert read_journal_events()[2:] == [
        {
            "event": "outcome_request",
            "node": "plan#1",
            "error": REWORK_NO_OUTCOME_MESSAGE,
            "session": "s1",
        },
        {
            "event": "end",
            "node": "plan#1",
            "failure": limit_message,
            "handoff": None,
            "target": None,
            "map": None,
            "cost": 0.5,
            "session": "s1",
            "spent_time": ANY_SPENT_SECONDS,
            "spent_cost": 0.5,
        },
        build_stop_event("budget", "plan", 0.5, message=limit_message),
    ]
    assert read_node_run_events("plan#1", "no-outcome.stdout") == NO_OUTCOME_EVENTS
    assert read_node_run_file("plan#1", "stdout") == ""
    state = read_project_state()
    assert (state["stopped"], state["reached_budget"]) == ("budget", "budget.time_hard")
    assert state["visits"] == {}
    assert state["spent_cost"] == 0.5
    assert state["sessions"] == {"plan": "s1"}
    assert state["session_costs"] == {"plan": 0.5}


@pytest.mark.parametrize(
    (
        "harness",
        "no_outcome_events",
        "done_response",
        "session",
        "resume_argv_slice",
        "resume_arguments",
    ),
    [
        pytest.param(
            "codex",
            [
                build_codex_thread_event("codex-thread-1"),
                build_codex_event("agent_message", text="Still working."),
            ],
            f"{build_codex_thread_event('codex-thread-1')}\t{build_codex_response('done', 'h')}",
            "codex-thread-1",
            slice(-5, None),
            ["-C", ".", "resume", "codex-thread-1", "-"],
            id="codex",
        ),
        pytest.param(
            "pi",
            [build_pi_session_event("pi-session-1"), build_pi_message_end("Still working.")],
            f"{build_pi_session_event('pi-session-1')}\t{build_pi_response('done', 'h')}",
            "pi-session-1",
            slice(-2, None),
            ["--session", "pi-session-1"],
            id="pi",
        ),
        pytest.param(
            "copilot",
            [COPILOT_NO_OUTCOME_RESPONSE],
            build_copilot_response("done", "h"),
            "copilot-session-1",
            slice(-1, None),
            ["--resume=copilot-session-1"],
            id="copilot",
        ),
        pytest.param(
            "amp",
            [
                build_amp_line("system", subtype="init", session_id="T-1"),
                build_amp_line(
                    "result",
                    subtype="success",
                    is_error=False,
                    result="Still working.",
                    session_id="T-1",
                ),
            ],
            build_amp_response("done", "h", session="T-1"),
            "T-1",
            slice(0, 3),
            ["threads", "continue", "T-1"],
            id="amp",
        ),
        pytest.param(
            "antigravity",
            [build_antigravity_init("agy-session-1"), build_antigravity_result()],
            build_antigravity_response("done", "h"),
            "agy-session-1",
            slice(-2, None),
            ["--conversation", "agy-session-1"],
            id="antigravity",
        ),
    ],
)
def test_an_outcome_request_resumes_the_agent_session_of_each_harness(
    project: Path,
    fake_codex: None,
    fake_pi: None,
    fake_copilot: None,
    fake_amp: None,
    fake_agy: None,
    capsys: pytest.CaptureFixture[str],
    harness: str,
    no_outcome_events: list[str],
    done_response: str,
    session: str,
    resume_argv_slice: slice,
    resume_arguments: list[str],
) -> None:
    workflow = write_and_load_workflow(project, "agents", {"defaults.harness": harness})
    queue_responses(project, "\t".join(no_outcome_events), done_response)
    run_workflow("agents", workflow, "issue #9", Path())
    assert read_masked_output(capsys) == ("plan: done\nEND · spent Ns\n", "")
    first_argv, second_argv = read_spawn_argv(project, harness)
    assert not any(session in argument for argument in first_argv)
    assert second_argv[resume_argv_slice] == resume_arguments
    assert read_spawn_prompts(project, harness) == ["issue #9", OUTCOME_REQUEST_MESSAGE]
    assert read_journal_events()[2:] == [
        {
            "event": "outcome_request",
            "node": "plan#1",
            "error": NO_OUTCOME_MESSAGE,
            "session": session,
        },
        {
            "event": "end",
            "node": "plan#1",
            "outcome": "done",
            "tone": "neutral",
            "handoff": "h",
            "target": "END",
            "map": None,
            "cost": 0,
            "session": session,
            "spent_time": ANY_SPENT_SECONDS,
            "spent_cost": 0,
        },
        build_stop_event("end", "plan"),
    ]
    state = read_project_state()
    assert state["visits"] == {"plan": 1}
    assert state["sessions"] == {"plan": session}
    assert state["session_costs"] == {"plan": 0}


def test_a_fanned_out_agent_node_run_makes_its_own_outcome_request(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(project, "fan_agents")
    lint_response = build_outcome_response("pass", "Lint clean.", cost=0.8, session="s1")
    review_response = build_outcome_response("pass", "Two nits.", cost=0.25, session="review-1")
    queue_agent_responses(project, "linter", NO_OUTCOME_RESPONSE, lint_response)
    queue_agent_responses(project, "reviewer", review_response)
    queue_agent_responses(project, "summarizer", build_outcome_response("done"))
    run_workflow("fan_agents", workflow, "issue #9", Path())
    captured = capsys.readouterr()
    assert sort_fan_out_lines(captured.out, 0, 3) == [
        "checks/lint: pass",
        "checks/review: pass",
        "checks/smoke: pass",
        "checks: pass",
        "summarize: done",
        "END · spent Ns · $1.05",
    ]
    assert captured.err == ""
    spawns_by_agent: dict[str, list[tuple[list[str], str]]] = {}
    for argv, prompt in zip(read_spawn_argv(project), read_spawn_prompts(project), strict=True):
        spawns_by_agent.setdefault(find_flag_value(argv, "--agent"), []).append((argv, prompt))
    checks_handoff = "lint: pass\nLint clean.\n\nreview: pass\nTwo nits.\n\nsmoke: pass"
    assert {name: [prompt for _, prompt in spawns] for name, spawns in spawns_by_agent.items()} == {
        "linter": ["issue #9", OUTCOME_REQUEST_MESSAGE],
        "reviewer": ["issue #9"],
        "summarizer": [f"issue #9\n\nHandoff from checks:\n{checks_handoff}"],
    }
    first_lint_argv, second_lint_argv = [argv for argv, _ in spawns_by_agent["linter"]]
    assert "--resume" not in first_lint_argv
    assert second_lint_argv == [*first_lint_argv, "--resume", "s1"]
    # The journal order of parallel node runs is not fixed, so the events are grouped by node run.
    *node_run_events, stop_event = read_journal_events()[1:]
    events_by_node_run: dict[object, list[dict[str, object]]] = {}
    for event in node_run_events:
        events_by_node_run.setdefault(event["node"], []).append(event)
    fanned_out_start = {"event": "start", "handoff": None, "map": "checks"}
    claude_start = {**fanned_out_start, "kind": "agent", "harness": "claude"}
    fanned_out_end = {"event": "end", "outcome": "pass", "target": "END", "map": "checks"}
    agent_fanned_out_end = {**fanned_out_end, "tone": "neutral"}
    assert events_by_node_run == {
        "checks#1": [
            {"event": "start", "node": "checks#1", "kind": "map", "handoff": None},
            {
                "event": "end",
                "node": "checks#1",
                "outcome": "pass",
                "tone": "success",
                "handoff": checks_handoff,
                "target": "summarize",
                "map": None,
                "cost": 1.05,
                "spent_time": ANY_SPENT_SECONDS,
                "spent_cost": 1.05,
            },
        ],
        "lint#1": [
            {**claude_start, "node": "lint#1", "branch": "lint"},
            {
                "event": "outcome_request",
                "node": "lint#1",
                "error": "node 'lint': agent reported no outcome from ['pass', 'fail']",
                "session": "s1",
            },
            {
                **agent_fanned_out_end,
                "node": "lint#1",
                "branch": "lint",
                "handoff": "Lint clean.",
                "cost": 0.8,
                "session": "s1",
            },
        ],
        "review#1": [
            {**claude_start, "node": "review#1", "branch": "review"},
            {
                **agent_fanned_out_end,
                "node": "review#1",
                "branch": "review",
                "handoff": "Two nits.",
                "cost": 0.25,
                "session": "review-1",
            },
        ],
        "smoke#1": [
            {**fanned_out_start, "node": "smoke#1", "branch": "smoke", "kind": "command"},
            {
                **fanned_out_end,
                "tone": "success",
                "node": "smoke#1",
                "branch": "smoke",
                "handoff": None,
                "cost": 0,
            },
        ],
        "summarize#1": [
            {
                "event": "start",
                "node": "summarize#1",
                "kind": "agent",
                "harness": "claude",
                "handoff": {"source": "checks", "text": checks_handoff},
            },
            {
                "event": "end",
                "node": "summarize#1",
                "outcome": "done",
                "tone": "neutral",
                "handoff": None,
                "target": "END",
                "map": None,
                "cost": 0,
                "spent_time": ANY_SPENT_SECONDS,
                "spent_cost": 1.05,
            },
        ],
    }
    assert stop_event == build_stop_event("end", "summarize", 1.05)
    [run_record] = list_run_records()
    assert sorted(path.name for path in run_record.iterdir()) == [
        "journal.jsonl",
        "lint#1.no-outcome.prompt",
        "lint#1.no-outcome.stderr",
        "lint#1.no-outcome.stdout",
        "lint#1.prompt",
        "lint#1.stderr",
        "lint#1.stdout",
        "review#1.prompt",
        "review#1.stderr",
        "review#1.stdout",
        "smoke#1.stderr",
        "smoke#1.stdout",
        "summarize#1.prompt",
        "summarize#1.stderr",
        "summarize#1.stdout",
        "workflow.toml",
    ]
    assert read_node_run_file("lint#1", "no-outcome.prompt") == "issue #9"
    assert read_node_run_events("lint#1", "no-outcome.stdout") == NO_OUTCOME_EVENTS
    assert read_node_run_file("lint#1", "prompt") == OUTCOME_REQUEST_MESSAGE
    assert read_node_run_events("lint#1", "stdout") == [json.loads(lint_response)]
    state = read_project_state()
    assert state["visits"] == {"checks": 1, "lint": 1, "review": 1, "smoke": 1, "summarize": 1}
    assert state["node_runs"] == {"checks": 1, "lint": 1, "review": 1, "smoke": 1, "summarize": 1}
    assert state["spent_cost"] == 1.05
    assert state["sessions"] == {"lint": "s1", "review": "review-1"}
    assert state["session_costs"] == {"lint": 0.8, "review": 0.25}

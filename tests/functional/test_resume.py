"""Tests for agent sessions, fallbacks, and cut node runs."""

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from tests.helpers import (
    FALLBACK_RESPONSES,
    PLANNER_DEFINITION,
    SHARED_CLAUDE_FLAGS,
    add_linked_worktree,
    add_origin,
    build_amp_response,
    build_claude_session_event,
    build_codex_response,
    build_codex_thread_event,
    build_codex_usage,
    build_copilot_response,
    build_copilot_session_resume_event,
    build_copilot_session_start_event,
    build_outcome_response,
    build_pi_message_end,
    build_pi_response,
    build_pi_session_event,
    commit_index,
    find_config_overrides,
    find_event,
    find_flag_value,
    find_run_record,
    init_repository,
    list_run_records,
    mask_durations,
    queue_agent_responses,
    queue_responses,
    read_codex_resumed_session,
    read_directory_bytes,
    read_node_run_file,
    read_project_journal,
    read_project_state,
    read_spawn_argv,
    read_spawn_prompts,
    write_agent,
    write_rework_project,
    write_user_configuration,
    write_workflow,
)
from workgraph.cli import main
from workgraph.harness.harness import OUTCOME_INSTRUCTION
from workgraph.run import (
    JOURNAL_FILE_NAME,
    RUN_STATE_DIR,
    STATE_FILE,
    WORKFLOW_FILE_NAME,
)


def write_pair_project(project: Path) -> None:
    """Write the two-agent workflow and its two agent definitions."""
    write_workflow(project, "pair")
    write_agent(project, "planner", PLANNER_DEFINITION)


# At gpt-6-luna rates this usage costs 0.00152216 USD.
FRESH_CODEX_USAGE = {"input_tokens": 26627, "cached_input_tokens": 13056, "output_tokens": 69}
# Codex CLI 0.166.0 reports the cumulative usage of the agent session on a resumed spawn.
# At gpt-6-luna rates this usage costs 0.00287036 USD.
RESUMED_CODEX_USAGE = {"input_tokens": 40004, "cached_input_tokens": 13056, "output_tokens": 90}


def build_codex_spawn_response(thread_id: str, outcome: str, usage: dict[str, int]) -> str:
    """Build the fake codex stream of one spawn that names the thread and reports the usage."""
    return "\t".join(
        [
            build_codex_thread_event(thread_id),
            build_codex_response(outcome),
            build_codex_usage(**usage),
        ]
    )


def write_codex_rework_project(project: Path) -> None:
    """Write the rework workflow with its agent node on codex."""
    write_workflow(project, "rework", {"defaults.harness": "codex", "defaults.model": "gpt-6-luna"})
    write_agent(project, "planner", PLANNER_DEFINITION)


def test_a_re_entered_claude_node_resumes_its_latest_session(
    project: Path, fake_claude: None
) -> None:
    write_pair_project(project)
    queue_responses(
        project,
        build_outcome_response("done", session="plan-1"),
        build_outcome_response("rework", handoff="Redo the plan.", session="build-1"),
        build_outcome_response("done", session="plan-2"),
        build_outcome_response("done", session="build-2"),
    )
    assert main(["run", "pair", "issue #9"]) == 0
    first_plan_argv, _, second_plan_argv, _ = read_spawn_argv(project)
    assert "--resume" not in first_plan_argv
    assert find_flag_value(second_plan_argv, "--resume") == "plan-1"
    for flag in SHARED_CLAUDE_FLAGS:
        assert find_flag_value(second_plan_argv, flag) == find_flag_value(first_plan_argv, flag)
    assert read_spawn_prompts(project)[2] == "Handoff from build:\nRedo the plan."
    assert read_project_state()["sessions"] == {"plan": "plan-2", "build": "build-2"}


@pytest.mark.parametrize(("second_session", "spent_cost"), [("plan-1", 0.75), ("plan-2", 1.25)])
def test_a_resumed_claude_session_counts_only_its_new_cost(
    project: Path, fake_claude: None, second_session: str, spent_cost: float
) -> None:
    write_rework_project(project)
    queue_responses(
        project,
        build_outcome_response("rework", cost=0.5, session="plan-1"),
        build_outcome_response("done", cost=0.75, session=second_session),
    )
    assert main(["run", "rework", "issue #9"]) == 0
    state = read_project_state()
    assert state["spent_cost"] == spent_cost
    assert state["session_costs"] == {"plan": 0.75}


@pytest.mark.parametrize(
    ("second_thread", "spent_cost"), [("thread-1", 0.00287036), ("thread-2", 0.00439252)]
)
def test_a_resumed_codex_session_counts_only_its_new_cost(
    project: Path,
    fake_codex: None,
    capsys: pytest.CaptureFixture[str],
    second_thread: str,
    spent_cost: float,
) -> None:
    write_codex_rework_project(project)
    queue_responses(
        project,
        build_codex_spawn_response("thread-1", "rework", FRESH_CODEX_USAGE),
        build_codex_spawn_response(second_thread, "done", RESUMED_CODEX_USAGE),
    )
    assert main(["run", "rework", "issue #9"]) == 0
    assert mask_durations(capsys.readouterr().out) == "plan: rework\nplan: done\nEND · spent Ns\n"
    state = read_project_state()
    assert state["spent_cost"] == pytest.approx(spent_cost)
    assert state["session_costs"] == {"plan": pytest.approx(0.00287036)}
    assert state["sessions"] == {"plan": second_thread}


def test_three_codex_spawns_of_one_agent_session_count_the_last_cumulative_usage(
    project: Path, fake_codex: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_codex_rework_project(project)
    queue_responses(
        project,
        build_codex_spawn_response("thread-1", "rework", FRESH_CODEX_USAGE),
        build_codex_spawn_response("thread-1", "rework", RESUMED_CODEX_USAGE),
        build_codex_spawn_response(
            "thread-1",
            "done",
            {"input_tokens": 53408, "cached_input_tokens": 26240, "output_tokens": 111},
        ),
    )
    assert main(["run", "rework", "issue #9"]) == 0
    assert (
        mask_durations(capsys.readouterr().out)
        == "plan: rework\nplan: rework\nplan: done\nEND · spent Ns\n"
    )
    state = read_project_state()
    assert state["spent_cost"] == pytest.approx(0.0030347)
    assert state["session_costs"] == {"plan": pytest.approx(0.0030347)}


def test_a_resumed_codex_spawn_below_the_session_cost_adds_no_cost(
    project: Path, fake_codex: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_codex_rework_project(project)
    queue_responses(
        project,
        build_codex_spawn_response("thread-1", "rework", FRESH_CODEX_USAGE),
        build_codex_spawn_response("thread-1", "done", {"input_tokens": 100, "output_tokens": 1}),
    )
    assert main(["run", "rework", "issue #9"]) == 0
    assert mask_durations(capsys.readouterr().out) == "plan: rework\nplan: done\nEND · spent Ns\n"
    state = read_project_state()
    assert state["spent_cost"] == pytest.approx(0.00152216)
    assert state["session_costs"] == {"plan": pytest.approx(0.00152216)}
    assert state["sessions"] == {"plan": "thread-1"}


def test_a_failed_resumed_codex_spawn_carries_its_new_cost(
    project: Path, fake_codex: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_codex_rework_project(project)
    queue_responses(
        project,
        build_codex_spawn_response("thread-1", "rework", FRESH_CODEX_USAGE),
        build_codex_spawn_response("thread-1", "done", RESUMED_CODEX_USAGE)
        + "\t"
        + json.dumps({"type": "error", "message": "boom"}),
    )
    assert main(["run", "rework", "issue #9"]) == 2
    captured = capsys.readouterr()
    assert (
        mask_durations(captured.out) == "plan: rework\nplan: failure\nfailure at plan · spent Ns\n"
    )
    assert captured.err == "node 'plan': agent reported an error: boom\n"
    state = read_project_state()
    assert state["spent_cost"] == pytest.approx(0.00287036)
    assert state["session_costs"] == {"plan": pytest.approx(0.00287036)}


def test_a_codex_fallback_counts_the_new_cost_of_the_resumed_spawn(
    project: Path, fake_codex: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_codex_rework_project(project)
    queue_responses(
        project,
        build_codex_spawn_response("thread-1", "rework", FRESH_CODEX_USAGE),
        build_codex_spawn_response("thread-1", "done", RESUMED_CODEX_USAGE) + "\tEXIT1",
        build_codex_spawn_response("thread-2", "done", FRESH_CODEX_USAGE),
    )
    assert main(["run", "rework", "issue #9"]) == 0
    assert mask_durations(capsys.readouterr().out) == "plan: rework\nplan: done\nEND · spent Ns\n"
    [end_event] = [
        event
        for event in read_project_journal()
        if event["event"] == "end" and event["node"] == "plan#2"
    ]
    assert end_event["cost"] == pytest.approx(0.00287036)
    state = read_project_state()
    assert state["spent_cost"] == pytest.approx(0.00439252)
    assert state["session_costs"] == {"plan": pytest.approx(0.00152216)}
    assert state["sessions"] == {"plan": "thread-2"}


def test_a_fresh_and_a_resumed_claude_spawn_forward_the_sub_agent_text(
    project: Path, fake_claude: None
) -> None:
    write_rework_project(project)
    queue_responses(
        project,
        build_outcome_response("rework", session="plan-1"),
        build_outcome_response("done", session="plan-1"),
    )
    assert main(["run", "rework", "issue #9"]) == 0
    fresh_argv, resumed_argv = read_spawn_argv(project)
    assert find_flag_value(resumed_argv, "--resume") == "plan-1"
    assert find_flag_value(fresh_argv, "--verbose") == "--forward-subagent-text"
    assert find_flag_value(resumed_argv, "--verbose") == "--forward-subagent-text"


def test_a_re_entered_codex_node_resumes_its_session(project: Path, fake_codex: None) -> None:
    write_workflow(project, "pair", {"defaults.harness": "codex"})
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(
        project,
        build_codex_thread_event("plan-1") + "\t" + build_codex_response("done"),
        build_codex_thread_event("build-1")
        + "\t"
        + build_codex_response("rework", handoff="Redo the plan."),
        build_codex_thread_event("plan-2") + "\t" + build_codex_response("done"),
        build_codex_thread_event("build-2") + "\t" + build_codex_response("done"),
    )
    assert main(["run", "pair", "issue #9"]) == 0
    first_plan_argv, _, second_plan_argv, _ = read_spawn_argv(project, "codex")
    assert read_codex_resumed_session(second_plan_argv) == "plan-1"
    assert "-C" not in first_plan_argv
    assert not any("sandbox_workspace_write" in arg for arg in first_plan_argv)
    assert find_config_overrides(second_plan_argv) == [
        'model_reasoning_effort="high"',
        'sandbox_mode="workspace-write"',
        'developer_instructions="You are the planner."',
        "sandbox_workspace_write.writable_roots=[]",
    ]
    for flag in ("--model", "-c"):
        assert find_flag_value(second_plan_argv, flag) == find_flag_value(first_plan_argv, flag)
    assert read_spawn_prompts(project, "codex")[2] == "Handoff from build:\nRedo the plan."
    assert read_project_state()["sessions"] == {"plan": "plan-2", "build": "build-2"}
    assert read_project_state()["session_costs"] == {"plan": 0.0, "build": 0.0}
    end_events = [event for event in read_project_journal() if event["event"] == "end"]
    assert [event["session"] for event in end_events] == ["plan-1", "build-1", "plan-2", "build-2"]


def test_fanned_out_codex_nodes_replay_their_own_streams_and_resume_their_own_threads(
    project: Path, fake_codex: None
) -> None:
    write_workflow(project, "gated_fan_agents", {"defaults.harness": "codex"})
    # The fake codex keys a fresh spawn's responses on the first word of its definition.
    write_agent(project, "linter", "linter checks the code.")
    write_agent(project, "reviewer", "reviewer reads the diff.")
    for agent_name, node_name in (("linter", "lint"), ("reviewer", "review")):
        thread_event = build_codex_thread_event(f"{node_name}-1")
        queue_agent_responses(
            project,
            agent_name,
            f"{thread_event}\t{build_codex_response('pass', handoff=f'{node_name} findings')}",
        )
        queue_agent_responses(
            project,
            f"{node_name}-1",
            f"{thread_event}\t{build_codex_response('pass', handoff=f'{node_name} again')}",
        )
    assert main(["run", "gated_fan_agents", "issue #9"]) == 4
    end_events = {
        event["node"]: event for event in read_project_journal() if event["event"] == "end"
    }
    assert (end_events["lint#1"]["session"], end_events["lint#1"]["handoff"]) == (
        "lint-1",
        "lint findings",
    )
    assert (end_events["review#1"]["session"], end_events["review#1"]["handoff"]) == (
        "review-1",
        "review findings",
    )
    assert main(["resume", "--decision", "reject", "--feedback", "Again."]) == 4
    resumed_threads = map(read_codex_resumed_session, read_spawn_argv(project, "codex"))
    assert sorted(filter(None, resumed_threads)) == ["lint-1", "review-1"]
    end_events = {
        event["node"]: event for event in read_project_journal() if event["event"] == "end"
    }
    assert end_events["lint#2"]["handoff"] == "lint again"
    assert end_events["review#2"]["handoff"] == "review again"
    assert read_project_state()["sessions"] == {"lint": "lint-1", "review": "review-1"}
    assert read_project_state()["session_costs"] == {"lint": 0.0, "review": 0.0}


def test_a_re_entry_without_a_handoff_sends_the_fixed_line(
    project: Path, fake_claude: None
) -> None:
    write_pair_project(project)
    queue_responses(
        project,
        build_outcome_response("done", session="plan-1"),
        build_outcome_response("rework"),
        build_outcome_response("done"),
        build_outcome_response("done"),
    )
    assert main(["run", "pair", "issue #9"]) == 0
    assert read_spawn_prompts(project)[2] == "The run re-entered plan with no handoff."


def test_a_grace_entry_resumes_the_session_of_the_failed_node_run(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "agents")
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, build_claude_session_event("plan-1") + "\tEXIT2")
    assert main(["run", "agents", "issue #9"]) == 2
    assert read_project_state()["sessions"] == {"plan": "plan-1"}
    capsys.readouterr()
    assert main(["status"]) == 0
    assert mask_durations(capsys.readouterr().out) == (
        "failure at plan · spent Ns\nnode 'plan': agent exited with code 2\nspent time: N s\n"
    )
    queue_responses(project, build_outcome_response("done", session="plan-2"))
    assert main(["resume"]) == 0
    assert find_flag_value(read_spawn_argv(project)[1], "--resume") == "plan-1"
    assert "fallback" not in [event["event"] for event in read_project_journal()]


def test_a_grace_entry_after_a_budget_stop_resumes_the_session(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "rework_cost_budget")
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(
        project, build_outcome_response("rework", handoff="Again.", cost=1.0, session="plan-1")
    )
    assert main(["run", "rework_cost_budget", "issue #9"]) == 5
    assert read_project_state()["sessions"] == {"plan": "plan-1"}
    capsys.readouterr()
    queue_responses(project, build_outcome_response("done", cost=1.2, session="plan-1"))
    assert main(["resume", "--add-cost", "1"]) == 0
    assert mask_durations(capsys.readouterr().out) == "plan: done\nEND · spent Ns · $1.20\n"
    assert read_project_state()["session_costs"] == {"plan": 1.2}
    resumed_argv = read_spawn_argv(project)[1]
    assert find_flag_value(resumed_argv, "--resume") == "plan-1"
    assert read_spawn_prompts(project)[1] == "Handoff from plan:\nAgain."
    assert "fallback" not in [event["event"] for event in read_project_journal()]


def test_an_interrupted_claude_node_run_stores_its_session_for_the_resume(
    project: Path, fake_claude: None
) -> None:
    write_workflow(project, "agents")
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, build_claude_session_event("plan-1") + "\tINTERRUPT")
    assert main(["run", "agents", "issue #9"]) == 130
    assert read_project_state()["sessions"] == {"plan": "plan-1"}
    queue_responses(project, build_outcome_response("done", session="plan-1"))
    assert main(["resume"]) == 0
    resumed_argv = read_spawn_argv(project)[1]
    assert find_flag_value(resumed_argv, "--resume") == "plan-1"
    assert read_spawn_prompts(project)[1] == "The run re-entered plan with no handoff."
    journal = read_project_journal()
    start_events = [event for event in journal if event["event"] == "start"]
    assert start_events[1]["node"] == "plan#2"
    assert start_events[1]["session"] == "plan-1"
    assert "fallback" not in [event["event"] for event in journal]


def test_an_interrupted_codex_node_run_stores_its_session_for_the_resume(
    project: Path, fake_codex: None
) -> None:
    write_workflow(project, "agents", {"defaults.harness": "codex"})
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, build_codex_thread_event("plan-1") + "\tINTERRUPT")
    assert main(["run", "agents", "issue #9"]) == 130
    assert read_project_state()["sessions"] == {"plan": "plan-1"}
    assert read_project_state()["session_costs"] == {"plan": 0.0}
    queue_responses(
        project, build_codex_thread_event("plan-1") + "\t" + build_codex_response("done")
    )
    assert main(["resume"]) == 0
    resumed_argv = read_spawn_argv(project, "codex")[1]
    assert read_codex_resumed_session(resumed_argv) == "plan-1"
    assert read_spawn_prompts(project, "codex")[1] == "The run re-entered plan with no handoff."
    journal = read_project_journal()
    start_events = [event for event in journal if event["event"] == "start"]
    assert start_events[1]["node"] == "plan#2"
    assert start_events[1]["session"] == "plan-1"
    assert "fallback" not in [event["event"] for event in journal]


def interrupt_the_second_rework_node_run(project: Path) -> None:
    """Run the rework workflow until an interruption cuts the second node run of session plan-1."""
    write_rework_project(project)
    queue_responses(
        project,
        build_outcome_response("rework", handoff="Again.", session="plan-1"),
        build_claude_session_event("plan-1") + "\tINTERRUPT",
    )
    assert main(["run", "rework", "issue #9"]) == 130


def test_the_resume_of_an_interrupted_session_receives_the_handoff_alone(
    project: Path, fake_claude: None
) -> None:
    interrupt_the_second_rework_node_run(project)
    state = read_project_state()
    assert state["stopped"] == "interrupted"
    assert state["handoff"] == ["plan", "Again."]
    queue_responses(project, build_outcome_response("done", session="plan-1"))
    assert main(["resume"]) == 0
    resumed_argv = read_spawn_argv(project)[2]
    assert find_flag_value(resumed_argv, "--resume") == "plan-1"
    assert read_spawn_prompts(project)[2] == "Handoff from plan:\nAgain."


def test_a_failed_resume_of_an_interrupted_session_falls_back_to_one_fresh_spawn(
    project: Path, fake_claude: None
) -> None:
    interrupt_the_second_rework_node_run(project)
    queue_responses(project, "EXIT1", build_outcome_response("done", session="plan-2"))
    assert main(["resume"]) == 0
    argvs = read_spawn_argv(project)
    assert len(argvs) == 4
    assert find_flag_value(argvs[2], "--resume") == "plan-1"
    assert "--resume" not in argvs[3]
    assert read_spawn_prompts(project)[3] == "issue #9\n\nHandoff from plan:\nAgain."
    assert [event["event"] for event in read_project_journal()].count("fallback") == 1


def test_a_fresh_node_run_cut_before_its_stdout_names_a_session_stores_none(
    project: Path, fake_claude: None
) -> None:
    write_workflow(project, "agents")
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, "INTERRUPT")
    assert main(["run", "agents", "issue #9"]) == 130
    assert read_project_state().get("sessions", {}) == {}
    queue_responses(project, build_outcome_response("done"))
    assert main(["resume"]) == 0
    fresh_argv = read_spawn_argv(project)[1]
    assert "--resume" not in fresh_argv
    assert read_spawn_prompts(project)[1] == "issue #9"
    start_events = [event for event in read_project_journal() if event["event"] == "start"]
    assert start_events[1]["node"] == "plan#2"
    assert "session" not in start_events[1]


def test_a_node_run_cut_before_its_stdout_names_a_session_stores_the_resumed_session(
    project: Path, fake_claude: None
) -> None:
    write_rework_project(project)
    queue_responses(
        project,
        build_outcome_response("rework", handoff="Again.", session="plan-1"),
        "INTERRUPT",
    )
    assert main(["run", "rework", "issue #9"]) == 130
    assert read_project_state()["sessions"] == {"plan": "plan-1"}
    queue_responses(project, build_outcome_response("done"))
    assert main(["resume"]) == 0
    assert find_flag_value(read_spawn_argv(project)[2], "--resume") == "plan-1"
    assert "fallback" not in [event["event"] for event in read_project_journal()]


@pytest.mark.parametrize(
    ("interrupted_session", "stored_session_cost", "spent_cost"),
    [("plan-1", 0.5, 0.75), ("plan-2", 0, 1.25)],
)
def test_an_interruption_keeps_the_session_cost_only_of_the_resumed_session(
    project: Path,
    fake_claude: None,
    interrupted_session: str,
    stored_session_cost: float,
    spent_cost: float,
) -> None:
    write_rework_project(project)
    queue_responses(
        project,
        build_outcome_response("rework", cost=0.5, session="plan-1"),
        build_claude_session_event(interrupted_session) + "\tINTERRUPT",
    )
    assert main(["run", "rework", "issue #9"]) == 130
    state = read_project_state()
    assert state["spent_cost"] == 0.5
    assert state["sessions"] == {"plan": interrupted_session}
    assert state["session_costs"] == {"plan": stored_session_cost}
    queue_responses(project, build_outcome_response("done", cost=0.75, session=interrupted_session))
    assert main(["resume"]) == 0
    state = read_project_state()
    assert state["spent_cost"] == spent_cost
    assert state["session_costs"] == {"plan": 0.75}


def test_a_second_run_starts_its_first_node_run_fresh(project: Path, fake_claude: None) -> None:
    write_workflow(project, "agents")
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(
        project,
        build_outcome_response("done", session="plan-1"),
        build_outcome_response("done", session="plan-2"),
    )
    assert main(["run", "agents", "issue #9"]) == 0
    assert main(["run", "agents", "issue #9"]) == 0
    assert "--resume" not in read_spawn_argv(project)[1]


def test_a_failed_resume_falls_back_to_one_fresh_spawn(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_rework_project(project)
    queue_responses(project, *FALLBACK_RESPONSES)
    assert main(["run", "rework", "issue #9"]) == 0
    assert (
        mask_durations(capsys.readouterr().out)
        == "plan: rework\nplan: done\nEND · spent Ns · $0.95\n"
    )
    argvs = read_spawn_argv(project)
    assert len(argvs) == 3
    assert "--resume" not in argvs[2]
    assert read_spawn_prompts(project) == [
        "issue #9",
        "Handoff from plan:\nAgain.",
        "issue #9\n\nHandoff from plan:\nAgain.",
    ]
    assert read_node_run_file("plan#2", "prompt") == "issue #9\n\nHandoff from plan:\nAgain."
    state = read_project_state()
    assert state["visits"] == {"plan": 2}
    assert state["sessions"] == {"plan": "plan-2"}
    assert state["spent_cost"] == 0.95
    assert state["session_costs"] == {"plan": 0.5}
    spent_time = state["spent_time"]
    assert isinstance(spent_time, float) and spent_time >= 0.4


def test_a_failed_fallback_counts_both_spawns_and_a_resume_continues_the_fresh_session(
    project: Path, fake_claude: None
) -> None:
    write_rework_project(project)
    queue_responses(
        project,
        *FALLBACK_RESPONSES[:2],
        build_outcome_response("done", cost=0.3, session="plan-2") + "\tEXIT2",
    )
    assert main(["run", "rework", "issue #9"]) == 2
    [end_event] = [
        event
        for event in read_project_journal()
        if event["event"] == "end" and event["node"] == "plan#2"
    ]
    assert end_event["cost"] == pytest.approx(0.55)
    state = read_project_state()
    assert state["spent_cost"] == pytest.approx(0.75)
    assert state["session_costs"] == {"plan": pytest.approx(0.3)}
    assert state["sessions"] == {"plan": "plan-2"}
    queue_responses(project, build_outcome_response("done", cost=0.5, session="plan-2"))
    assert main(["resume"]) == 0
    assert find_flag_value(read_spawn_argv(project)[3], "--resume") == "plan-2"
    state = read_project_state()
    assert state["spent_cost"] == pytest.approx(0.95)
    assert state["session_costs"] == {"plan": pytest.approx(0.5)}


def test_a_failed_fresh_spawn_after_a_fallback_stops_the_run(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_rework_project(project)
    queue_responses(
        project,
        build_outcome_response("rework", handoff="Again.", session="plan-1"),
        "EXIT1",
        "EXIT2",
    )
    assert main(["run", "rework", "issue #9"]) == 2
    captured = capsys.readouterr()
    assert (
        mask_durations(captured.out) == "plan: rework\nplan: failure\nfailure at plan · spent Ns\n"
    )
    assert captured.err == "node 'plan': agent exited with code 2\n"
    assert len(read_spawn_argv(project)) == 3
    assert [event["event"] for event in read_project_journal()[3:]] == [
        "start",
        "fallback",
        "end",
        "stop",
    ]


def test_a_resumed_spawn_cut_at_the_hard_time_limit_fails_the_node(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "rework_hard_limit")
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(
        project,
        build_outcome_response("rework", handoff="Again.", session="plan-1"),
        "SLEEP10",
    )
    assert main(["run", "rework_hard_limit", "issue #9"]) == 2
    captured = capsys.readouterr()
    assert (
        mask_durations(captured.out) == "plan: rework\nplan: failure\nfailure at plan · spent Ns\n"
    )
    assert captured.err == "node 'plan': hard time limit of 0.3 s reached\n"
    assert len(read_spawn_argv(project)) == 2
    assert "fallback" not in [event["event"] for event in read_project_journal()]
    assert find_event(project, "plan#2", "end").get("session") == "plan-1"
    assert read_project_state()["sessions"] == {"plan": "plan-1"}


def test_a_failed_codex_resume_falls_back_to_a_fresh_session(
    project: Path, fake_codex: None
) -> None:
    write_workflow(project, "rework", {"defaults.harness": "codex"})
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(
        project,
        build_codex_thread_event("plan-1")
        + "\t"
        + build_codex_response("rework", handoff="Again."),
        "EXIT1",
        build_codex_thread_event("plan-2") + "\t" + build_codex_response("done"),
    )
    assert main(["run", "rework", "issue #9"]) == 0
    argvs = read_spawn_argv(project, "codex")
    assert read_codex_resumed_session(argvs[1]) == "plan-1"
    assert argvs[2][:2] == ["exec", "--json"]
    assert "-C" not in argvs[2]
    schema_file = project / RUN_STATE_DIR / "plan#2.schema.json"
    assert find_flag_value(argvs[1], "--output-schema") == str(schema_file)
    assert find_flag_value(argvs[2], "--output-schema") == str(schema_file)
    assert schema_file.is_file()
    assert read_project_state()["sessions"] == {"plan": "plan-2"}
    assert read_project_state()["session_costs"] == {"plan": 0.0}


@pytest.mark.parametrize("trust", [True, False, None], ids=["true", "false", "unset"])
def test_every_codex_spawn_of_a_resume_and_its_fallback_follows_the_trust_setting(
    project: Path, fake_codex: None, capsys: pytest.CaptureFixture[str], trust: bool | None
) -> None:
    write_workflow(project, "rework", {"defaults.harness": "codex", "defaults.trust": trust})
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(
        project,
        build_codex_thread_event("plan-1")
        + "\t"
        + build_codex_response("rework", handoff="Again."),
        "EXIT1",
        build_codex_thread_event("plan-2") + "\t" + build_codex_response("done"),
    )
    assert main(["run", "rework", "issue #9"]) == 0
    assert mask_durations(capsys.readouterr().out) == "plan: rework\nplan: done\nEND · spent Ns\n"
    argvs = read_spawn_argv(project, "codex")
    assert len(argvs) == 3
    assert read_codex_resumed_session(argvs[1]) == "plan-1"
    for argv in argvs:
        if trust:
            assert argv.count("--trust") == 1
            assert argv[-2:] == ["--trust", "-"]
        else:
            assert "--trust" not in argv


def test_every_codex_spawn_in_a_git_repository_makes_the_run_git_directory_writable(
    project: Path, fake_codex: None
) -> None:
    init_repository(project)
    write_workflow(project, "rework", {"defaults.harness": "codex"})
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(
        project,
        build_codex_thread_event("plan-1")
        + "\t"
        + build_codex_response("rework", handoff="Again."),
        "EXIT1",
        build_codex_thread_event("plan-2") + "\t" + build_codex_response("done"),
    )
    assert main(["run", "rework", "issue #9"]) == 0
    argvs = read_spawn_argv(project, "codex")
    assert [read_codex_resumed_session(argv) for argv in argvs] == [None, "plan-1", None]
    for argv in argvs:
        assert argv[argv.index("--output-schema") - 2 : argv.index("--output-schema")] == [
            "-c",
            f'sandbox_workspace_write.writable_roots=["{project}/.git"]',
        ]
        assert len([arg for arg in argv if arg.startswith("sandbox_workspace_write.")]) == 1


def test_every_codex_spawn_in_a_linked_worktree_makes_both_git_directories_writable(
    project: Path, tmp_path: Path, fake_codex: None, capsys: pytest.CaptureFixture[str]
) -> None:
    init_repository(project)
    commit_index(project, "init")
    linked = tmp_path / "linked"
    add_linked_worktree(project, linked)
    write_workflow(project, "rework", {"defaults.harness": "codex"})
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(
        linked,
        build_codex_thread_event("plan-1")
        + "\t"
        + build_codex_response("rework", handoff="Again."),
        "EXIT1",
        build_codex_thread_event("plan-2") + "\t" + build_codex_response("done"),
    )
    assert main(["--directory", str(linked), "run", "rework", "issue #9"]) == 0
    assert mask_durations(capsys.readouterr().out) == "plan: rework\nplan: done\nEND · spent Ns\n"
    argvs = read_spawn_argv(linked, "codex")
    assert [read_codex_resumed_session(argv) for argv in argvs] == [None, "plan-1", None]
    for argv in argvs:
        assert argv[argv.index("--output-schema") - 2 : argv.index("--output-schema")] == [
            "-c",
            f'sandbox_workspace_write.writable_roots=["{project}/.git", '
            f'"{project}/.git/worktrees/linked"]',
        ]
        assert len([arg for arg in argv if arg.startswith("sandbox_workspace_write.")]) == 1


def test_fanned_out_agent_nodes_resume_their_own_sessions(project: Path, fake_claude: None) -> None:
    write_workflow(project, "gated_fan_agents")
    for agent_name, node_name in (("linter", "lint"), ("reviewer", "review")):
        queue_agent_responses(
            project,
            agent_name,
            build_outcome_response("pass", session=f"{node_name}-1"),
            build_outcome_response("pass", session=f"{node_name}-2"),
        )
    assert main(["run", "gated_fan_agents", "issue #9"]) == 4
    assert read_project_state()["sessions"] == {"lint": "lint-1", "review": "review-1"}
    assert main(["resume", "--decision", "reject", "--feedback", "Again."]) == 4
    resumed_sessions = {
        find_flag_value(argv, "--agent"): find_flag_value(argv, "--resume")
        for argv in read_spawn_argv(project)
        if "--resume" in argv
    }
    assert resumed_sessions == {"linter": "lint-1", "reviewer": "review-1"}
    assert read_project_state()["sessions"] == {"lint": "lint-2", "review": "review-2"}


def test_an_interrupted_fan_out_leaves_the_cut_session_for_the_resume(
    project: Path, fake_claude: None
) -> None:
    write_workflow(
        project, "gated_fan_agents", {"nodes.checks.map": ["lint"], "nodes.review": None}
    )
    queue_agent_responses(
        project,
        "linter",
        build_outcome_response("pass", session="lint-1"),
        "INTERRUPT",
        build_outcome_response("pass", session="lint-1"),
    )
    assert main(["run", "gated_fan_agents", "issue #9"]) == 4
    assert main(["resume", "--decision", "reject", "--feedback", "Again."]) == 130
    journal = read_project_journal()
    assert "lint#2" in [event["node"] for event in journal if event["event"] == "start"]
    assert [
        event
        for event in journal
        if event.get("node") == "lint#2" and event["event"] in ("end", "fallback")
    ] == []
    assert main(["resume"]) == 4
    assert find_flag_value(read_spawn_argv(project)[2], "--resume") == "lint-1"
    start_events = {
        event["node"]: event for event in read_project_journal() if event["event"] == "start"
    }
    assert start_events["lint#3"]["session"] == "lint-1"


def drop_stored_session(node_name: str, session_cost: float | None = None) -> None:
    """Rewrite the run state without the node's stored session, as a cut node run can leave it."""
    state: dict[str, Any] = read_project_state()
    state.get("sessions", {}).pop(node_name, None)
    if session_cost is not None:
        state["session_costs"] = {node_name: session_cost}
    STATE_FILE.write_text(json.dumps(state))


def find_journal_file() -> Path:
    """Return the journal of the run record that the state names."""
    return find_run_record() / "journal.jsonl"


def drop_journal_events(node_run_name: str, event_kind: str) -> None:
    """Rewrite the journal without the node run's events of the kind."""
    kept_events = [
        event
        for event in read_project_journal()
        if (event.get("node"), event["event"]) != (node_run_name, event_kind)
    ]
    find_journal_file().write_text("".join(json.dumps(event) + "\n" for event in kept_events))


def cut_the_first_plan_node_run(
    project: Path, response: str, overrides: dict[str, object] | None = None
) -> None:
    """Run the agent workflow until an interruption cuts plan#1, then drop the stored session."""
    write_workflow(project, "agents", overrides)
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, response)
    assert main(["run", "agents", "issue #9"]) == 130
    drop_stored_session("plan")


def find_plan_stdout_file() -> Path:
    """Return the stdout file of plan#1 in the run record that the state names."""
    return find_run_record() / "plan#1.stdout"


def resume_into_the_next_plan_spawn(project: Path, spawn_index: int = 1) -> list[str]:
    """Resume the interrupted run to its end and return the argv of the spawn at the index."""
    queue_responses(project, build_outcome_response("done"))
    assert main(["resume"]) == 0
    return read_spawn_argv(project)[spawn_index]


def test_a_cut_claude_node_run_is_resumed_from_the_session_its_stdout_names(
    project: Path, fake_claude: None
) -> None:
    cut_the_first_plan_node_run(project, build_claude_session_event("plan-1") + "\tINTERRUPT")
    resumed_argv = resume_into_the_next_plan_spawn(project)
    assert find_flag_value(resumed_argv, "--resume") == "plan-1"
    assert read_spawn_prompts(project)[1] == "The run re-entered plan with no handoff."
    journal = read_project_journal()
    start_events = [event for event in journal if event["event"] == "start"]
    assert start_events[1]["node"] == "plan#2"
    assert start_events[1]["session"] == "plan-1"
    assert "fallback" not in [event["event"] for event in journal]


def test_a_cut_codex_node_run_is_resumed_from_the_session_its_stdout_names(
    project: Path, fake_codex: None
) -> None:
    cut_the_first_plan_node_run(
        project,
        build_codex_thread_event("plan-1") + "\tINTERRUPT",
        {"defaults.harness": "codex"},
    )
    queue_responses(
        project, build_codex_thread_event("plan-1") + "\t" + build_codex_response("done")
    )
    assert main(["resume"]) == 0
    resumed_argv = read_spawn_argv(project, "codex")[1]
    assert read_codex_resumed_session(resumed_argv) == "plan-1"
    assert read_spawn_prompts(project, "codex")[1] == "The run re-entered plan with no handoff."
    assert read_project_state()["session_costs"] == {"plan": 0.0}


def test_the_resume_of_a_cut_node_run_receives_the_handoff_alone(
    project: Path, fake_claude: None
) -> None:
    interrupt_the_second_rework_node_run(project)
    drop_stored_session("plan")
    resumed_argv = resume_into_the_next_plan_spawn(project, spawn_index=2)
    assert find_flag_value(resumed_argv, "--resume") == "plan-1"
    assert read_spawn_prompts(project)[2] == "Handoff from plan:\nAgain."


def test_a_stored_session_wins_over_the_session_the_stdout_names(
    project: Path, fake_claude: None
) -> None:
    cut_the_first_plan_node_run(project, build_claude_session_event("plan-1") + "\tINTERRUPT")
    state = read_project_state()
    state["sessions"] = {"plan": "plan-0"}
    STATE_FILE.write_text(json.dumps(state))
    assert find_flag_value(resume_into_the_next_plan_spawn(project), "--resume") == "plan-0"


def test_an_ended_node_run_without_a_stored_session_starts_fresh(
    project: Path, fake_claude: None
) -> None:
    write_workflow(project, "agents")
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, build_claude_session_event("plan-1") + "\tEXIT2")
    assert main(["run", "agents", "issue #9"]) == 2
    drop_stored_session("plan")
    fresh_argv = resume_into_the_next_plan_spawn(project)
    assert "--resume" not in fresh_argv
    assert read_spawn_prompts(project)[1] == "issue #9"


def test_a_cut_fanned_out_agent_node_run_is_resumed_and_a_command_runs_as_before(
    project: Path, fake_claude: None
) -> None:
    write_workflow(project, "gated_mixed_fan")
    queue_responses(
        project,
        build_outcome_response("pass", session="review-1"),
        build_outcome_response("pass", session="review-1"),
    )
    assert main(["run", "gated_mixed_fan", "issue #9"]) == 4
    drop_stored_session("review")
    drop_journal_events("lint#1", "end")
    drop_journal_events("review#1", "end")
    assert main(["resume", "--decision", "reject", "--feedback", "Again."]) == 4
    assert find_flag_value(read_spawn_argv(project)[1], "--resume") == "review-1"
    start_events = {
        event["node"]: event for event in read_project_journal() if event["event"] == "start"
    }
    assert start_events["review#2"]["session"] == "review-1"
    assert "session" not in start_events["lint#2"]
    assert read_node_run_file("lint#2", "stdout") == '{"session_id": "lint-1"}\n'


@pytest.mark.parametrize(("cut_session", "spent_cost"), [("plan-1", 0.75), ("plan-2", 1.25)])
def test_a_read_session_keeps_the_session_cost_only_of_the_session_the_cut_node_run_resumed(
    project: Path, fake_claude: None, cut_session: str, spent_cost: float
) -> None:
    write_rework_project(project)
    queue_responses(
        project,
        build_outcome_response("rework", cost=0.5, session="plan-1"),
        build_claude_session_event(cut_session) + "\tINTERRUPT",
    )
    assert main(["run", "rework", "issue #9"]) == 130
    drop_stored_session("plan", session_cost=0.5)
    queue_responses(project, build_outcome_response("done", cost=0.75, session=cut_session))
    assert main(["resume"]) == 0
    assert read_project_state()["spent_cost"] == spent_cost


def test_the_session_of_a_cut_first_node_run_starts_with_no_session_cost(
    project: Path, fake_claude: None
) -> None:
    cut_the_first_plan_node_run(project, build_claude_session_event("plan-1") + "\tINTERRUPT")
    drop_stored_session("plan", session_cost=0.5)
    queue_responses(project, build_outcome_response("done", cost=0.75, session="plan-1"))
    assert main(["resume"]) == 0
    assert read_project_state()["spent_cost"] == 0.75


def test_a_cut_node_run_without_a_stdout_file_starts_fresh(
    project: Path, fake_claude: None
) -> None:
    cut_the_first_plan_node_run(project, build_claude_session_event("plan-1") + "\tINTERRUPT")
    find_plan_stdout_file().unlink()
    assert "--resume" not in resume_into_the_next_plan_spawn(project)


def test_a_cut_node_run_whose_stdout_is_not_utf_8_starts_fresh(
    project: Path, fake_claude: None
) -> None:
    cut_the_first_plan_node_run(project, "INTERRUPT")
    find_plan_stdout_file().write_bytes(build_claude_session_event("plan-1").encode() + b"\n\xff\n")
    assert "--resume" not in resume_into_the_next_plan_spawn(project)


def test_a_cut_node_run_is_resumed_from_the_valid_lines_of_its_stdout(
    project: Path, fake_claude: None
) -> None:
    cut_the_first_plan_node_run(project, "INTERRUPT")
    find_plan_stdout_file().write_text(
        "not json\n" + build_claude_session_event("plan-1") + '\n{"type": "assistant", "mess'
    )
    assert find_flag_value(resume_into_the_next_plan_spawn(project), "--resume") == "plan-1"


@pytest.mark.parametrize(
    "stdout_event",
    [{"type": "system"}, {"session_id": None}, {"session_id": 7}, {"session_id": ""}],
    ids=["no identifier", "null", "number", "empty"],
)
def test_a_cut_node_run_whose_stdout_names_no_session_starts_fresh(
    project: Path, fake_claude: None, stdout_event: dict[str, Any]
) -> None:
    cut_the_first_plan_node_run(project, json.dumps(stdout_event) + "\tINTERRUPT")
    assert "--resume" not in resume_into_the_next_plan_spawn(project)


def test_a_read_session_the_harness_cannot_resume_falls_back_to_one_fresh_spawn(
    project: Path, fake_claude: None
) -> None:
    cut_the_first_plan_node_run(project, build_claude_session_event("plan-1") + "\tINTERRUPT")
    queue_responses(project, "EXIT1", build_outcome_response("done"))
    assert main(["resume"]) == 0
    argvs = read_spawn_argv(project)
    assert find_flag_value(argvs[1], "--resume") == "plan-1"
    assert "--resume" not in argvs[2]
    assert read_spawn_prompts(project)[2] == "issue #9"
    assert [event["event"] for event in read_project_journal()].count("fallback") == 1


def test_a_cut_node_run_with_neither_a_start_event_nor_a_stdout_file_starts_fresh(
    project: Path, fake_claude: None
) -> None:
    cut_the_first_plan_node_run(project, "INTERRUPT")
    drop_journal_events("plan#1", "start")
    find_plan_stdout_file().unlink()
    assert "--resume" not in resume_into_the_next_plan_spawn(project)


@pytest.mark.parametrize("journal_line", [b"not json", b"\xff"], ids=["not json", "not utf-8"])
def test_an_unreadable_journal_starts_the_node_run_fresh(
    project: Path, fake_claude: None, journal_line: bytes
) -> None:
    cut_the_first_plan_node_run(project, build_claude_session_event("plan-1") + "\tINTERRUPT")
    with find_journal_file().open("ab") as journal_file:
        journal_file.write(journal_line + b"\n")
    assert "--resume" not in resume_into_the_next_plan_spawn(project)


@pytest.mark.parametrize(
    "journal_line",
    ["7", '{"node": "plan#1"}', '{"node": "plan#1", "event": []}'],
    ids=["not an object", "no event kind", "event kind is a list"],
)
def test_a_journal_line_that_is_no_event_does_not_stop_the_read(
    project: Path, fake_claude: None, journal_line: str
) -> None:
    cut_the_first_plan_node_run(project, build_claude_session_event("plan-1") + "\tINTERRUPT")
    with find_journal_file().open("a") as journal_file:
        journal_file.write(journal_line + "\n")
    assert find_flag_value(resume_into_the_next_plan_spawn(project), "--resume") == "plan-1"


def truncate_stdout_file(stdout_file: Path) -> None:
    stdout_file.write_text("")


def write_undecodable_stdout_file(stdout_file: Path) -> None:
    stdout_file.write_bytes(b"\xff\n")


@pytest.mark.parametrize(
    "change_stdout_file",
    [truncate_stdout_file, Path.unlink, write_undecodable_stdout_file],
    ids=["empty", "deleted", "not utf-8"],
)
def test_a_cut_node_run_whose_stdout_names_no_session_is_resumed_from_the_session_it_resumed(
    project: Path, fake_claude: None, change_stdout_file: Any
) -> None:
    write_rework_project(project)
    queue_responses(
        project,
        build_outcome_response("rework", handoff="Again.", cost=0.5, session="plan-1"),
        "INTERRUPT",
    )
    assert main(["run", "rework", "issue #9"]) == 130
    drop_stored_session("plan", session_cost=0.5)
    change_stdout_file(find_run_record() / "plan#2.stdout")
    queue_responses(project, build_outcome_response("done", cost=0.75, session="plan-1"))
    assert main(["resume"]) == 0
    resumed_argv = read_spawn_argv(project)[2]
    assert find_flag_value(resumed_argv, "--resume") == "plan-1"
    assert read_spawn_prompts(project)[2] == "Handoff from plan:\nAgain."
    assert read_project_state()["spent_cost"] == 0.75


def test_a_cut_node_run_that_fell_back_and_names_no_session_starts_fresh(
    project: Path, fake_claude: None
) -> None:
    write_rework_project(project)
    queue_responses(
        project,
        build_outcome_response("rework", handoff="Again.", session="plan-1"),
        "EXIT1",
        "INTERRUPT",
    )
    assert main(["run", "rework", "issue #9"]) == 130
    drop_stored_session("plan")
    fresh_argv = resume_into_the_next_plan_spawn(project, spawn_index=3)
    assert "--resume" not in fresh_argv
    assert read_spawn_prompts(project)[3] == "issue #9\n\nHandoff from plan:\nAgain."


def test_a_cut_node_run_is_resumed_from_the_session_of_a_start_event_after_its_fallback(
    project: Path, fake_claude: None
) -> None:
    write_rework_project(project)
    queue_responses(
        project,
        build_outcome_response("rework", handoff="Again.", session="plan-1"),
        "EXIT1",
        "INTERRUPT",
    )
    assert main(["run", "rework", "issue #9"]) == 130
    drop_stored_session("plan")
    with find_journal_file().open("a") as journal_file:
        journal_file.write(
            json.dumps(
                {
                    "event": "start",
                    "node": "plan#2",
                    "kind": "agent",
                    "harness": "claude",
                    "session": "plan-9",
                }
            )
        )
        journal_file.write("\n")
    resumed_argv = resume_into_the_next_plan_spawn(project, spawn_index=3)
    assert find_flag_value(resumed_argv, "--resume") == "plan-9"


@pytest.mark.parametrize("start_session", [7, ""], ids=["number", "empty"])
def test_a_start_event_session_that_is_not_a_non_empty_string_starts_the_node_run_fresh(
    project: Path, fake_claude: None, start_session: Any
) -> None:
    write_rework_project(project)
    queue_responses(
        project, build_outcome_response("rework", handoff="Again.", session="plan-1"), "INTERRUPT"
    )
    assert main(["run", "rework", "issue #9"]) == 130
    drop_stored_session("plan")
    journal = read_project_journal()
    cut_start_event = next(event for event in journal if event.get("node") == "plan#2")
    cut_start_event["session"] = start_session
    find_journal_file().write_text("".join(json.dumps(event) + "\n" for event in journal))
    assert "--resume" not in resume_into_the_next_plan_spawn(project, spawn_index=2)


def split_pi_argv_at_session(argv: list[str]) -> tuple[list[str], str | None]:
    """Return the argv without its --session pair, and the session it names."""
    if "--session" not in argv:
        return argv, None
    session_index = argv.index("--session")
    return argv[:session_index] + argv[session_index + 2 :], argv[session_index + 1]


def test_a_re_entered_pi_node_resumes_its_session_and_keeps_every_fresh_flag(
    project: Path, fake_pi: None
) -> None:
    write_workflow(project, "pair", {"defaults.harness": "pi"})
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(
        project,
        build_pi_session_event("plan-1") + "\t" + build_pi_response("done"),
        build_pi_session_event("build-1")
        + "\t"
        + build_pi_response("rework", handoff="Redo the plan."),
        build_pi_session_event("plan-2") + "\t" + build_pi_response("done"),
        build_pi_session_event("build-2") + "\t" + build_pi_response("done"),
    )
    assert main(["run", "pair", "issue #9"]) == 0
    first_plan_argv, _, second_plan_argv, _ = read_spawn_argv(project, "pi")
    assert split_pi_argv_at_session(first_plan_argv)[1] is None
    resumed_argv, session = split_pi_argv_at_session(second_plan_argv)
    assert session == "plan-1"
    assert resumed_argv == first_plan_argv
    assert read_spawn_prompts(project, "pi")[2] == "Handoff from build:\nRedo the plan."
    assert read_project_state()["sessions"] == {"plan": "plan-2", "build": "build-2"}
    assert read_project_state()["session_costs"] == {"plan": 0.0, "build": 0.0}
    end_events = [event for event in read_project_journal() if event["event"] == "end"]
    assert [event["session"] for event in end_events] == ["plan-1", "build-1", "plan-2", "build-2"]


def test_a_failed_pi_resume_falls_back_to_a_fresh_session_and_counts_both_costs(
    project: Path, fake_pi: None
) -> None:
    write_workflow(project, "rework", {"defaults.harness": "pi"})
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(
        project,
        build_pi_session_event("plan-1") + "\t" + build_pi_response("rework", handoff="Again."),
        build_pi_message_end("Working.", cost=0.2) + "\tEXIT1",
        build_pi_session_event("plan-2") + "\t" + build_pi_response("done", cost=0.3),
    )
    assert main(["run", "rework", "issue #9"]) == 0
    argvs = read_spawn_argv(project, "pi")
    assert len(argvs) == 3
    assert split_pi_argv_at_session(argvs[1])[1] == "plan-1"
    fallback_argv, fallback_session = split_pi_argv_at_session(argvs[2])
    assert fallback_session is None
    assert fallback_argv == argvs[2]
    assert read_spawn_prompts(project, "pi")[2] == "issue #9\n\nHandoff from plan:\nAgain."
    state = read_project_state()
    assert state["sessions"] == {"plan": "plan-2"}
    # Session plan-2 holds only the fallback spawn's cost.
    assert state["session_costs"] == {"plan": pytest.approx(0.3)}
    [plan_2_end] = [
        event
        for event in read_project_journal()
        if event["event"] == "end" and event["node"] == "plan#2"
    ]
    assert plan_2_end["session"] == "plan-2"
    assert plan_2_end["cost"] == pytest.approx(0.5)


def test_two_pi_node_runs_in_the_same_session_each_count_only_their_own_events(
    project: Path, fake_pi: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "rework", {"defaults.harness": "pi"})
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(
        project,
        build_pi_session_event("plan-1")
        + "\t"
        + build_pi_response("rework", handoff="Again.", cost=0.5),
        build_pi_session_event("plan-1") + "\t" + build_pi_response("done", cost=0.25),
    )
    assert main(["run", "rework", "issue #9"]) == 0
    assert (
        mask_durations(capsys.readouterr().out)
        == "plan: rework\nplan: done\nEND · spent Ns · $0.75\n"
    )
    state = read_project_state()
    assert state["spent_cost"] == pytest.approx(0.75)
    assert state["session_costs"] == {"plan": pytest.approx(0.75)}
    assert state["sessions"] == {"plan": "plan-1"}


def test_a_resumed_pi_spawn_that_reports_an_error_stores_the_previous_session_cost_plus_its_own(
    project: Path, fake_pi: None, capsys: pytest.CaptureFixture[str]
) -> None:
    """A resumed Pi spawn that exits 0 and reports an error adds its cost to the session cost."""
    write_workflow(project, "rework", {"defaults.harness": "pi"})
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(
        project,
        build_pi_session_event("plan-1")
        + "\t"
        + build_pi_response("rework", handoff="Again.", cost=0.5),
        build_pi_session_event("plan-1")
        + "\t"
        + build_pi_message_end("", cost=0.2, stop_reason="error", error_message="rate limited"),
    )
    assert main(["run", "rework", "issue #9"]) == 2
    captured = capsys.readouterr()
    assert (
        mask_durations(captured.out)
        == "plan: rework\nplan: failure\nfailure at plan · spent Ns · $0.70\n"
    )
    assert captured.err == "node 'plan': agent reported an error: rate limited\n"
    state = read_project_state()
    assert state["spent_cost"] == pytest.approx(0.7)
    assert state["session_costs"] == {"plan": pytest.approx(0.7)}
    assert state["sessions"] == {"plan": "plan-1"}


def test_fanned_out_pi_nodes_replay_their_own_streams_and_resume_their_own_sessions(
    project: Path, fake_pi: None
) -> None:
    write_workflow(project, "gated_fan_agents", {"defaults.harness": "pi"})
    # The fake pi keys a fresh spawn's responses on the first word of its system prompt.
    write_agent(project, "linter", "linter checks the code.")
    write_agent(project, "reviewer", "reviewer reads the diff.")
    for agent_name, node_name in (("linter", "lint"), ("reviewer", "review")):
        session_event = build_pi_session_event(f"{node_name}-1")
        queue_agent_responses(
            project,
            agent_name,
            f"{session_event}\t{build_pi_response('pass', handoff=f'{node_name} findings')}",
        )
        queue_agent_responses(
            project,
            f"{node_name}-1",
            f"{session_event}\t{build_pi_response('pass', handoff=f'{node_name} again')}",
        )
    assert main(["run", "gated_fan_agents", "issue #9"]) == 4
    assert main(["resume", "--decision", "reject", "--feedback", "Again."]) == 4
    resumed_sessions = [
        session
        for _, session in map(split_pi_argv_at_session, read_spawn_argv(project, "pi"))
        if session is not None
    ]
    assert sorted(resumed_sessions) == ["lint-1", "review-1"]
    end_events = {
        event["node"]: event for event in read_project_journal() if event["event"] == "end"
    }
    assert end_events["lint#1"]["handoff"] == "lint findings"
    assert end_events["review#1"]["handoff"] == "review findings"
    assert end_events["lint#2"]["handoff"] == "lint again"
    assert end_events["review#2"]["handoff"] == "review again"
    assert read_project_state()["sessions"] == {"lint": "lint-1", "review": "review-1"}
    assert read_project_state()["session_costs"] == {"lint": 0.0, "review": 0.0}


def test_a_re_entered_amp_node_resumes_its_agent_session_with_the_outcome_instruction_alone(
    project: Path, fake_amp: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "rework", {"defaults.harness": "amp", "defaults.model": "medium"})
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(
        project,
        build_amp_response("rework", handoff="Again.", session="T-1"),
        build_amp_response("done", session="T-1"),
    )
    assert main(["run", "rework", "issue #9"]) == 0
    assert mask_durations(capsys.readouterr().out) == "plan: rework\nplan: done\nEND · spent Ns\n"
    assert read_project_state()["sessions"] == {"plan": "T-1"}
    _, resumed_argv = read_spawn_argv(project, "amp")
    execute_item = resumed_argv[3]
    assert resumed_argv == [
        "threads",
        "continue",
        "T-1",
        execute_item,
        "--stream-json",
        "--no-ide",
    ]
    assert execute_item.startswith("--execute=" + OUTCOME_INSTRUCTION)
    execute_rest = execute_item.removeprefix("--execute=" + OUTCOME_INSTRUCTION)
    assert json.loads(execute_rest) == {
        "type": "object",
        "properties": {
            "outcome": {"enum": ["done", "rework"]},
            "handoff": {
                "type": "string",
                "description": "Optional free text delivered to the next node of the workflow.",
            },
        },
        "required": ["outcome"],
    }
    assert read_spawn_prompts(project, "amp")[1] == "Handoff from plan:\nAgain."
    assert main(["show-node", "plan#2"]) == 0
    shown_lines = capsys.readouterr().out.splitlines()
    time_pattern = r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d"
    assert any(
        re.fullmatch(f"started  {time_pattern}  resumed plan#1", line) for line in shown_lines
    )
    assert "session  T-1" in shown_lines


def test_a_refused_amp_resume_falls_back_to_a_fresh_spawn(
    project: Path, fake_amp: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "rework", {"defaults.harness": "amp", "defaults.model": "medium"})
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(
        project,
        build_amp_response("rework", handoff="Again.", session="T-1"),
        "\t".join(["STDERRfixture refusal", "EXIT1"]),
        build_amp_response("done", session="T-2"),
    )
    assert main(["run", "rework", "issue #9"]) == 0
    assert mask_durations(capsys.readouterr().out) == "plan: rework\nplan: done\nEND · spent Ns\n"
    fresh_argv, resumed_argv, fallback_argv = read_spawn_argv(project, "amp")
    assert resumed_argv[:3] == ["threads", "continue", "T-1"]
    assert fallback_argv == fresh_argv
    assert read_spawn_prompts(project, "amp")[2] == "issue #9\n\nHandoff from plan:\nAgain."
    assert read_node_run_file("plan#2", "resume.stderr") == "fixture refusal\n"
    assert read_node_run_file("plan#2", "resume.stdout") == ""
    assert main(["show-node", "plan#2"]) == 0
    shown_lines = capsys.readouterr().out.splitlines()
    time_pattern = r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d"
    assert any(
        re.fullmatch(f"fallback {time_pattern}  node 'plan': agent exited with code 1", line)
        for line in shown_lines
    )
    assert read_project_state()["sessions"] == {"plan": "T-2"}


def test_a_resume_appends_to_the_run_record_that_the_state_names(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project,
        "agent_then_command",
        {"nodes.snapshot.command": "sh -c 'echo shipped; echo warned >&2'"},
    )
    queue_responses(project, "INTERRUPT")
    assert main(["run", "agent_then_command", "issue #9"]) == 130
    assert read_project_state()["stopped"] == "interrupted"
    run_record = find_run_record()
    stopped_record_bytes = read_directory_bytes(run_record)
    stopped_journal_bytes = (run_record / JOURNAL_FILE_NAME).read_bytes()
    capsys.readouterr()
    agent_response = build_outcome_response("done")
    queue_responses(project, agent_response)
    assert main(["resume"]) == 0
    output = capsys.readouterr()
    assert (mask_durations(output.out), output.err) == (
        "review: done\nsnapshot: pass\nEND · spent Ns\n",
        "",
    )
    assert list_run_records() == [run_record]
    assert find_run_record() == run_record
    assert read_project_state()["node"] == "END"
    resumed_journal_bytes = (run_record / JOURNAL_FILE_NAME).read_bytes()
    assert resumed_journal_bytes.startswith(stopped_journal_bytes)
    resumed_events = [
        json.loads(line)
        for line in resumed_journal_bytes.removeprefix(stopped_journal_bytes).splitlines()
    ]
    assert [(event["event"], event.get("node")) for event in resumed_events] == [
        ("resume", None),
        ("start", "review#2"),
        ("end", "review#2"),
        ("start", "snapshot#1"),
        ("end", "snapshot#1"),
        ("stop", "snapshot"),
    ]
    assert resumed_events[-1]["reason"] == "end"
    resumed_record_bytes = read_directory_bytes(run_record)
    assert sorted(resumed_record_bytes) == [
        "journal.jsonl",
        "review#1.prompt",
        "review#1.stderr",
        "review#1.stdout",
        "review#2.prompt",
        "review#2.stderr",
        "review#2.stdout",
        "snapshot#1.stderr",
        "snapshot#1.stdout",
        "workflow.toml",
    ]
    for file_name, file_bytes in stopped_record_bytes.items():
        if file_name != JOURNAL_FILE_NAME:
            assert resumed_record_bytes[file_name] == file_bytes
    assert resumed_record_bytes["review#2.prompt"] == b"issue #9"
    assert resumed_record_bytes["review#2.stdout"] == f"{agent_response}\n".encode()
    assert resumed_record_bytes["review#2.stderr"] == b""
    assert resumed_record_bytes["snapshot#1.stdout"] == b"shipped\n"
    assert resumed_record_bytes["snapshot#1.stderr"] == b"warned\n"
    run_state_file_names = [path.name for path in (project / RUN_STATE_DIR).iterdir()]
    assert [
        file_name
        for file_name in run_state_file_names
        if file_name == JOURNAL_FILE_NAME or file_name.endswith((".stdout", ".stderr", ".prompt"))
    ] == []


@pytest.mark.parametrize(
    "remove_workflow_file", [False, True], ids=["workflow-file-present", "workflow-file-missing"]
)
def test_resume_refuses_a_missing_run_record(
    project: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    remove_workflow_file: bool,
) -> None:
    write_workflow(project, "agents")
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, "INTERRUPT")
    assert main(["run", "agents", "issue #9"]) == 130
    run_record = read_project_state()["run_record"]
    shutil.rmtree(find_run_record())
    if remove_workflow_file:
        (project / ".workgraph" / "workflows" / "agents.toml").unlink()
    stopped_state_bytes = STATE_FILE.read_bytes()
    stopped_run_state_bytes = read_directory_bytes(project / RUN_STATE_DIR)
    capsys.readouterr()
    assert main(["resume"]) == 1
    output = capsys.readouterr()
    assert (output.out, output.err) == ("", f"no run record at {run_record}; nothing to resume\n")
    assert STATE_FILE.read_bytes() == stopped_state_bytes
    assert read_directory_bytes(project / RUN_STATE_DIR) == stopped_run_state_bytes
    assert list_run_records() == []


def test_a_resume_keeps_its_run_record_after_a_change_of_the_run_records_directory_and_of_the_origin_url(
    project: Path,
    home: Path,
    tmp_path: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    first_run_records_directory = tmp_path / "first-records"
    second_run_records_directory = tmp_path / "second-records"
    init_repository(project)
    add_origin(project, "https://example.com/owner/workgraph.git")
    write_workflow(project, "agent_then_command")
    write_user_configuration(
        home, "every_key", {"run_records_directory": str(first_run_records_directory)}
    )
    queue_responses(project, "INTERRUPT")
    assert main(["run", "agent_then_command", "issue #9"]) == 130
    [run_record] = list_run_records(first_run_records_directory)
    assert run_record.parent == first_run_records_directory / "workgraph"
    assert find_run_record() == run_record
    stopped_journal_bytes = (run_record / JOURNAL_FILE_NAME).read_bytes()
    write_user_configuration(
        home, "every_key", {"run_records_directory": str(second_run_records_directory)}
    )
    subprocess.run(
        ["git", "remote", "set-url", "origin", "https://example.com/owner/renamed.git"],
        check=True,
        cwd=project,
    )
    capsys.readouterr()
    agent_response = build_outcome_response("done")
    queue_responses(project, agent_response)
    assert main(["resume"]) == 0
    output = capsys.readouterr()
    assert (mask_durations(output.out), output.err) == (
        "review: done\nsnapshot: pass\nEND · spent Ns\n",
        "",
    )
    assert list_run_records(first_run_records_directory) == [run_record]
    assert not second_run_records_directory.exists()
    assert not (home / ".workgraph" / "run-records").exists()
    state = read_project_state()
    assert (state["node"], state["run_record"]) == ("END", str(run_record))
    resumed_journal_bytes = (run_record / JOURNAL_FILE_NAME).read_bytes()
    assert resumed_journal_bytes.startswith(stopped_journal_bytes)
    resumed_events = [
        json.loads(line)
        for line in resumed_journal_bytes.removeprefix(stopped_journal_bytes).splitlines()
    ]
    assert [(event["event"], event.get("node")) for event in resumed_events] == [
        ("resume", None),
        ("start", "review#2"),
        ("end", "review#2"),
        ("start", "snapshot#1"),
        ("end", "snapshot#1"),
        ("stop", "snapshot"),
    ]
    assert (run_record / "review#2.stdout").read_text() == f"{agent_response}\n"
    assert (run_record / "snapshot#1.stdout").is_file()


def test_resume_replaces_the_copy_of_the_workflow_file(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow_file = project / ".workgraph" / "workflows" / "agent_then_command.toml"
    write_workflow(project, "agent_then_command", {"nodes.snapshot.command": "echo stopped"})
    stopped_workflow_bytes = workflow_file.read_bytes()
    queue_responses(project, "INTERRUPT")
    assert main(["run", "agent_then_command", "issue #9"]) == 130
    run_record = find_run_record()
    assert (run_record / WORKFLOW_FILE_NAME).read_bytes() == stopped_workflow_bytes
    write_workflow(project, "agent_then_command", {"nodes.snapshot.command": "echo resumed"})
    resumed_workflow_bytes = workflow_file.read_bytes()
    assert resumed_workflow_bytes != stopped_workflow_bytes
    capsys.readouterr()
    queue_responses(project, build_outcome_response("done"))
    assert main(["resume"]) == 0
    output = capsys.readouterr()
    assert (mask_durations(output.out), output.err) == (
        "review: done\nsnapshot: pass\nEND · spent Ns\n",
        "",
    )
    assert (run_record / WORKFLOW_FILE_NAME).read_bytes() == resumed_workflow_bytes
    assert (run_record / "snapshot#1.stdout").read_bytes() == b"resumed\n"
    assert list_run_records() == [run_record]


def test_a_refused_resume_keeps_the_copy_of_the_workflow_file(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow_file = project / ".workgraph" / "workflows" / "gated.toml"
    write_workflow(project, "gated")
    parked_workflow_bytes = workflow_file.read_bytes()
    assert main(["run", "gated", "issue #5"]) == 4
    run_record = find_run_record()
    assert (run_record / WORKFLOW_FILE_NAME).read_bytes() == parked_workflow_bytes
    parked_record_bytes = read_directory_bytes(run_record)
    parked_state_bytes = STATE_FILE.read_bytes()
    write_workflow(project, "gated", {"nodes.approve.gate": "Ship it now?"})
    resumed_workflow_bytes = workflow_file.read_bytes()
    assert resumed_workflow_bytes != parked_workflow_bytes
    capsys.readouterr()
    assert main(["resume"]) == 1
    output = capsys.readouterr()
    assert (output.out, output.err) == (
        "",
        "the run is parked at gate 'approve'; pass --decision accept or reject\n",
    )
    assert read_directory_bytes(run_record) == parked_record_bytes
    assert (run_record / WORKFLOW_FILE_NAME).read_bytes() == parked_workflow_bytes
    assert STATE_FILE.read_bytes() == parked_state_bytes


def test_a_re_entered_copilot_node_with_a_trust_default_resumes_its_session(
    project: Path, fake_copilot: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "rework", {"defaults.harness": "copilot", "defaults.trust": True})
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(
        project, build_copilot_response("rework", handoff="Again."), build_copilot_response("done")
    )
    assert main(["run", "rework", "issue #9"]) == 0
    assert mask_durations(capsys.readouterr().out) == "plan: rework\nplan: done\nEND · spent Ns\n"
    fresh_argv, resumed_argv = read_spawn_argv(project, "copilot")
    assert "--trust-folder" not in fresh_argv
    assert "--trust-folder" not in resumed_argv
    assert not any(argument.startswith("--resume") for argument in fresh_argv)
    assert resumed_argv[-1] == "--resume=copilot-session-1"
    assert read_spawn_prompts(project, "copilot") == ["issue #9", "Handoff from plan:\nAgain."]
    assert read_project_state()["sessions"] == {"plan": "copilot-session-1"}
    journal = read_project_journal()
    assert not [event for event in journal if event["event"] == "fallback"]
    start_events = [event for event in journal if event["event"] == "start"]
    assert start_events[1]["node"] == "plan#2"
    assert start_events[1]["session"] == "copilot-session-1"
    end_events = [event for event in journal if event["event"] == "end"]
    assert [event["session"] for event in end_events] == ["copilot-session-1", "copilot-session-1"]


def test_a_copilot_spawn_cancelled_at_the_hard_limit_keeps_the_session_of_its_session_start(
    project: Path, fake_copilot: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "rework_hard_limit", {"defaults.harness": "copilot"})
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, build_copilot_session_start_event("killed-1") + "\tSLEEP10")
    assert main(["run", "rework_hard_limit", "issue #9"]) == 2
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "plan: failure\nfailure at plan · spent Ns\n"
    assert captured.err == "node 'plan': hard time limit of 0.3 s reached\n"
    assert find_event(project, "plan#1", "end").get("session") == "killed-1"
    assert read_project_state()["sessions"] == {"plan": "killed-1"}
    queue_responses(project, build_copilot_response("done"))
    assert main(["resume", "--add-time", "60"]) == 0
    assert mask_durations(capsys.readouterr().out) == "plan: done\nEND · spent Ns\n"
    assert read_spawn_argv(project, "copilot")[1][-1] == "--resume=killed-1"
    assert find_event(project, "plan#2", "start")["session"] == "killed-1"
    assert main(["show-node", "plan#2"]) == 0
    shown_lines = capsys.readouterr().out.splitlines()
    time_pattern = r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d"
    assert any(
        re.fullmatch(f"started  {time_pattern}  resumed plan#1", line) for line in shown_lines
    )


def test_a_copilot_spawn_that_exits_after_its_session_start_keeps_that_session(
    project: Path, fake_copilot: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "agents", {"defaults.harness": "copilot"})
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, build_copilot_session_start_event("killed-1") + "\tEXIT1")
    assert main(["run", "agents", "issue #9"]) == 2
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "plan: failure\nfailure at plan · spent Ns\n"
    assert captured.err == "node 'plan': agent exited with code 1\n"
    assert find_event(project, "plan#1", "end").get("session") == "killed-1"
    assert read_project_state()["sessions"] == {"plan": "killed-1"}


def test_an_interrupted_copilot_node_run_stores_the_session_of_its_session_start(
    project: Path, fake_copilot: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "agents", {"defaults.harness": "copilot"})
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, build_copilot_session_start_event("plan-1") + "\tINTERRUPT")
    assert main(["run", "agents", "issue #9"]) == 130
    interrupted_output = capsys.readouterr()
    assert mask_durations(interrupted_output.out) == "interrupted at plan · spent Ns\n"
    assert interrupted_output.err == ""
    assert read_project_state()["sessions"] == {"plan": "plan-1"}
    assert read_project_state()["session_costs"] == {"plan": 0.0}
    queue_responses(project, build_copilot_response("done"))
    assert main(["resume"]) == 0
    resumed_output = capsys.readouterr()
    assert mask_durations(resumed_output.out) == "plan: done\nEND · spent Ns\n"
    assert resumed_output.err == ""
    assert read_spawn_argv(project, "copilot")[1][-1] == "--resume=plan-1"
    assert read_spawn_prompts(project, "copilot")[1] == "The run re-entered plan with no handoff."
    journal = read_project_journal()
    start_events = [event for event in journal if event["event"] == "start"]
    assert start_events[1]["node"] == "plan#2"
    assert start_events[1]["session"] == "plan-1"
    assert "fallback" not in [event["event"] for event in journal]


def test_a_resumed_copilot_spawn_cancelled_at_the_hard_limit_keeps_the_resumed_session(
    project: Path, fake_copilot: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "rework_hard_limit", {"defaults.harness": "copilot"})
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(
        project,
        build_copilot_response("rework", handoff="Again.", nano_aiu=100_000_000_000),
        build_copilot_session_resume_event() + "\tSLEEP10",
    )
    assert main(["run", "rework_hard_limit", "issue #9"]) == 2
    captured = capsys.readouterr()
    assert (
        mask_durations(captured.out)
        == "plan: rework\nplan: failure\nfailure at plan · spent Ns · $1.00\n"
    )
    assert captured.err == "node 'plan': hard time limit of 0.3 s reached\n"
    assert find_event(project, "plan#2", "end").get("session") == "copilot-session-1"
    assert read_project_state()["sessions"] == {"plan": "copilot-session-1"}
    queue_responses(project, build_copilot_response("done", nano_aiu=300_000_000_000))
    assert main(["resume", "--add-time", "60"]) == 0
    assert mask_durations(capsys.readouterr().out) == "plan: done\nEND · spent Ns · $3.00\n"
    assert find_event(project, "plan#3", "start")["session"] == "copilot-session-1"
    assert find_event(project, "plan#3", "end")["cost"] == pytest.approx(2.0)
    assert read_project_state()["spent_cost"] == pytest.approx(3.0)


@pytest.mark.parametrize(
    ("workflow_name", "responses", "failure_message", "expected_session", "expected_sessions"),
    [
        pytest.param(
            "rework_hard_limit",
            ["SLEEP10"],
            "node 'plan': hard time limit of 0.3 s reached\n",
            "thread-1",
            {"plan": "thread-1"},
            id="cancelled",
        ),
        pytest.param(
            "rework",
            ["EXIT1", "EXIT2"],
            "node 'plan': agent exited with code 2\n",
            None,
            {},
            id="fell-back",
        ),
    ],
)
def test_a_failed_resumed_codex_node_run_keeps_the_resumed_session_unless_it_fell_back(
    project: Path,
    fake_codex: None,
    capsys: pytest.CaptureFixture[str],
    workflow_name: str,
    responses: list[str],
    failure_message: str,
    expected_session: str | None,
    expected_sessions: dict[str, str],
) -> None:
    write_workflow(project, workflow_name, {"defaults.harness": "codex"})
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(
        project,
        build_codex_thread_event("thread-1")
        + "\t"
        + build_codex_response("rework", handoff="Again."),
        *responses,
    )
    assert main(["run", workflow_name, "issue #9"]) == 2
    captured = capsys.readouterr()
    assert (
        mask_durations(captured.out) == "plan: rework\nplan: failure\nfailure at plan · spent Ns\n"
    )
    assert captured.err == failure_message
    end_event = find_event(project, "plan#2", "end")
    assert end_event.get("session") == expected_session
    assert ("session" in end_event) == (expected_session is not None)
    assert read_project_state()["sessions"] == expected_sessions

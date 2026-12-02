"""Tests of the cost of resumed Codex spawns, the sub-agent text flag, and the writable git directories of Codex."""

import json
from pathlib import Path

import pytest

from tests.helpers import (
    PLANNER_DEFINITION,
    add_linked_worktree,
    build_codex_response,
    build_codex_thread_event,
    build_codex_usage,
    build_outcome_response,
    commit_index,
    find_flag_value,
    init_repository,
    mask_durations,
    queue_responses,
    read_codex_resumed_session,
    read_project_journal,
    read_project_state,
    read_spawn_argv,
    write_agent,
    write_rework_project,
    write_workflow,
)
from workgraph.cli import main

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

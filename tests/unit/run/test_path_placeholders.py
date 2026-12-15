"""Unit tests of the path placeholders of the argument lists, through run_workflow() and resume_run()."""

import os
from pathlib import Path

import pytest

from tests.util.git_repositories import (
    add_linked_worktree,
    commit_index,
    init_repository,
    read_repository_head,
)
from tests.util.harness_output import (
    build_argument_lists_claude_argv,
    build_codex_response,
    build_outcome_response,
    queue_responses,
    read_spawn_argv,
)
from tests.util.paths import LOCK_FILE, RUN_STATE_DIR, STATE_FILE
from tests.util.processes import read_masked_output
from tests.util.run_records import (
    ANY_SPENT_SECONDS,
    COMMAND_END_FIELDS,
    build_stop_event,
    list_run_records,
    read_journal_events,
    read_project_journal,
    read_project_state,
)
from tests.util.workflow_files import (
    PASS_AND_FAIL_OUTCOME_ENTRIES,
    write_and_load_workflow,
    write_workflow,
)
from workgraph.harness.harness import NodeFailure
from workgraph.run import resume_run, run_workflow
from workgraph.workflow import WorkflowError


def test_a_spawn_in_a_linked_worktree_receives_the_git_directories_in_place_of_the_path_placeholders(
    project: Path, tmp_path: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()
    init_repository(repository)
    commit_index(repository, "init")
    linked_worktree = tmp_path / "linked"
    add_linked_worktree(repository, linked_worktree)
    workflow = write_and_load_workflow(
        linked_worktree,
        "argument_lists",
        {
            "defaults.claude.arguments": [
                '{"a": "{run_git_directory}", "b": "{working_tree_git_directory}"} {other}',
                "{run_git_directory}{run_git_directory}",
            ]
        },
    )
    queue_responses(
        linked_worktree, build_outcome_response("done", "h"), build_outcome_response("done")
    )
    run_workflow("argument_lists", workflow, "issue #9", linked_worktree)
    assert read_masked_output(capsys) == ("plan: done\nbuild: done\nEND · spent Ns\n", "")
    run_git_directory = f"{os.path.realpath(repository)}/.git"
    working_tree_git_directory = f"{run_git_directory}/worktrees/linked"
    plan_argv = build_argument_lists_claude_argv("plan")
    build_argv = build_argument_lists_claude_argv("build")
    assert read_spawn_argv(linked_worktree) == [
        [
            *plan_argv,
            '{"a": "' + run_git_directory + '", "b": "' + working_tree_git_directory + '"} {other}',
            run_git_directory + run_git_directory,
        ],
        [*build_argv, "--build-item"],
    ]
    head = read_repository_head(linked_worktree)
    assert read_journal_events(linked_worktree) == [
        {
            "event": "run",
            "workflow": "argument_lists",
            "input": "issue #9",
            "start": "plan",
            "directory": str(linked_worktree),
        },
        {
            "event": "start",
            "node": "plan#1",
            "kind": "agent",
            "harness": "claude",
            "handoff": None,
            "head": head,
        },
        {
            "event": "end",
            "node": "plan#1",
            "outcome": "done",
            "tone": "neutral",
            "handoff": "h",
            "target": "build",
            "map": None,
            "cost": 0,
            "spent_time": ANY_SPENT_SECONDS,
            "spent_cost": 0,
            "head": head,
        },
        {
            "event": "start",
            "node": "build#1",
            "kind": "agent",
            "harness": "claude",
            "handoff": {"source": "plan", "text": "h"},
            "head": head,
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
            "head": head,
        },
        build_stop_event("end", "build"),
    ]
    state = read_project_state(linked_worktree)
    assert state["node"] == "END"
    assert state["visits"] == {"plan": 1, "build": 1}


@pytest.mark.parametrize(
    ("overrides", "expected_message"),
    [
        pytest.param(
            {
                "defaults.claude.arguments": [
                    "--x",
                    "{working_tree_git_directory} {run_git_directory}",
                ]
            },
            "argument_lists: node 'plan': '{working_tree_git_directory}' has no value, "
            "because the target directory is in no git repository",
            id="fresh-argument-list",
        ),
        pytest.param(
            {"defaults.claude.resume_arguments": ["{run_git_directory}"]},
            "argument_lists: node 'plan': '{run_git_directory}' has no value, "
            "because the target directory is in no git repository",
            id="resume-argument-list",
        ),
        pytest.param(
            {
                "defaults.claude.arguments": ["{run_git_directory}"],
                "defaults.claude.resume_arguments": ["{working_tree_git_directory}"],
            },
            "argument_lists: node 'plan': '{run_git_directory}' has no value, "
            "because the target directory is in no git repository",
            id="fresh-argument-list-before-resume-argument-list",
        ),
        pytest.param(
            {
                "nodes.build.arguments": ["{run_git_directory}"],
                "defaults.claude.resume_arguments": ["{working_tree_git_directory}"],
            },
            "argument_lists: node 'plan': '{working_tree_git_directory}' has no value, "
            "because the target directory is in no git repository",
            id="first-node-in-file-order",
        ),
    ],
)
def test_run_refuses_a_path_placeholder_outside_a_git_repository_and_creates_no_run_record(
    project: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    overrides: dict[str, object],
    expected_message: str,
) -> None:
    workflow = write_and_load_workflow(project, "argument_lists", overrides)
    queue_responses(project, build_outcome_response("done", "h"), build_outcome_response("done"))
    with pytest.raises(WorkflowError) as error_info:
        run_workflow("argument_lists", workflow, "issue #9", Path())
    assert str(error_info.value) == expected_message
    assert capsys.readouterr() == ("", "")
    assert list_run_records() == []
    assert not RUN_STATE_DIR.exists()
    assert not LOCK_FILE.exists()
    assert not (project / "claude-calls.txt").exists()


@pytest.mark.parametrize(
    ("overrides", "expected_plan_items"),
    [
        pytest.param(
            {"defaults.codex.arguments": ["{run_git_directory}"]},
            ["--fresh-item"],
            id="harness-table-that-no-agent-node-takes",
        ),
        pytest.param(
            {"defaults.claude.arguments": ["{other}", '{"a": 1}']},
            ["{other}", '{"a": 1}'],
            id="braces-that-are-no-path-placeholder",
        ),
    ],
)
def test_run_ignores_a_path_placeholder_in_a_harness_table_that_no_agent_node_takes_outside_a_git_repository(
    project: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    overrides: dict[str, object],
    expected_plan_items: list[str],
) -> None:
    workflow = write_and_load_workflow(project, "argument_lists", overrides)
    queue_responses(project, build_outcome_response("done"), build_outcome_response("done"))
    run_workflow("argument_lists", workflow, "issue #9", project)
    assert read_masked_output(capsys) == ("plan: done\nbuild: done\nEND · spent Ns\n", "")
    plan_argv = build_argument_lists_claude_argv("plan")
    build_argv = build_argument_lists_claude_argv("build")
    assert read_spawn_argv(project) == [
        [*plan_argv, *expected_plan_items],
        [*build_argv, "--build-item"],
    ]
    assert len(list_run_records()) == 1
    assert read_journal_events(project) == [
        {
            "event": "run",
            "workflow": "argument_lists",
            "input": "issue #9",
            "start": "plan",
            "directory": str(project),
        },
        {"event": "start", "node": "plan#1", "kind": "agent", "harness": "claude", "handoff": None},
        {
            "event": "end",
            "node": "plan#1",
            "outcome": "done",
            "tone": "neutral",
            "handoff": None,
            "target": "build",
            "map": None,
            "cost": 0,
            "spent_time": ANY_SPENT_SECONDS,
            "spent_cost": 0,
        },
        {
            "event": "start",
            "node": "build#1",
            "kind": "agent",
            "harness": "claude",
            "handoff": None,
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
    state = read_project_state(project)
    assert state["node"] == "END"
    assert state["visits"] == {"plan": 1, "build": 1}


def test_run_ignores_a_path_placeholder_in_the_harness_table_that_only_a_command_node_takes_outside_a_git_repository(
    project: Path, fake_codex: None, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(
        project,
        "argument_lists",
        {
            "defaults.claude.arguments": ["{run_git_directory}"],
            "defaults.claude.resume_arguments": ["{working_tree_git_directory}"],
            "defaults.codex": {
                "model": "gpt-6.2-sol",
                "effort": "high",
                "arguments": ["--codex-item"],
            },
            "nodes.plan": {
                "agent": "planner",
                "harness": "codex",
                "outcomes": ["done"],
                "transitions": {"done": "build"},
            },
            "nodes.build": {
                "command": "true",
                "outcomes": PASS_AND_FAIL_OUTCOME_ENTRIES,
                "transitions": {"pass": "END", "fail": "END"},
            },
        },
    )
    queue_responses(project, build_codex_response("done"))
    run_workflow("argument_lists", workflow, "issue #9", project)
    assert read_masked_output(capsys) == ("plan: done\nbuild: pass\nEND · spent Ns\n", "")
    assert read_spawn_argv(project, "codex") == [
        [
            "exec",
            "--json",
            "--model",
            "gpt-6.2-sol",
            "-c",
            'model_reasoning_effort="high"',
            "-c",
            'developer_instructions="You are the planner."',
            "--output-schema",
            str(project / RUN_STATE_DIR / "plan#1.schema.json"),
            "--codex-item",
            "-",
        ]
    ]
    assert len(list_run_records()) == 1
    assert read_journal_events(project) == [
        {
            "event": "run",
            "workflow": "argument_lists",
            "input": "issue #9",
            "start": "plan",
            "directory": str(project),
        },
        {"event": "start", "node": "plan#1", "kind": "agent", "harness": "codex", "handoff": None},
        {
            "event": "end",
            "node": "plan#1",
            "outcome": "done",
            "tone": "neutral",
            "handoff": None,
            "target": "build",
            "map": None,
            "cost": 0,
            "spent_time": ANY_SPENT_SECONDS,
            "spent_cost": 0,
        },
        {"event": "start", "node": "build#1", "kind": "command", "handoff": None},
        {
            "event": "end",
            "node": "build#1",
            "outcome": "pass",
            "tone": "success",
            "target": "END",
            **COMMAND_END_FIELDS,
        },
        build_stop_event("end", "build"),
    ]
    state = read_project_state(project)
    assert state["node"] == "END"
    assert state["visits"] == {"plan": 1, "build": 1}


def test_run_passes_a_path_placeholder_unchanged_to_a_spawn_after_the_target_directory_leaves_its_git_repository(
    git_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(
        git_project,
        "argument_lists",
        {
            "nodes.plan": {
                "command": "rm -rf .git",
                "outcomes": PASS_AND_FAIL_OUTCOME_ENTRIES,
                "transitions": {"pass": "build", "fail": "END"},
            },
            "nodes.build.arguments": [
                "--run",
                "{run_git_directory}",
                "--working-tree={working_tree_git_directory}",
            ],
        },
    )
    queue_responses(git_project, build_outcome_response("done"))
    head = read_repository_head(git_project)
    run_workflow("argument_lists", workflow, "issue #9", git_project)
    assert read_masked_output(capsys) == ("plan: pass\nbuild: done\nEND · spent Ns\n", "")
    build_argv = build_argument_lists_claude_argv("build")
    assert read_spawn_argv(git_project) == [
        [*build_argv, "--run", "{run_git_directory}", "--working-tree={working_tree_git_directory}"]
    ]
    assert len(list_run_records()) == 1
    assert read_journal_events(git_project) == [
        {
            "event": "run",
            "workflow": "argument_lists",
            "input": "issue #9",
            "start": "plan",
            "directory": str(git_project),
        },
        {"event": "start", "node": "plan#1", "kind": "command", "handoff": None, "head": head},
        {
            "event": "end",
            "node": "plan#1",
            "outcome": "pass",
            "tone": "success",
            "target": "build",
            **COMMAND_END_FIELDS,
        },
        {
            "event": "start",
            "node": "build#1",
            "kind": "agent",
            "harness": "claude",
            "handoff": None,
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
    state = read_project_state(git_project)
    assert state["node"] == "END"
    assert state["visits"] == {"plan": 1, "build": 1}


def test_resume_refuses_a_path_placeholder_outside_a_git_repository_and_keeps_the_journal_and_the_state_file(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(project, "argument_lists")
    queue_responses(
        project, "EXIT1", build_outcome_response("done", "h"), build_outcome_response("done")
    )
    with pytest.raises(NodeFailure) as stop_info:
        run_workflow("argument_lists", workflow, "issue #9", project)
    assert str(stop_info.value) == "node 'plan': agent exited with code 1"
    assert read_masked_output(capsys) == ("plan: failure\nfailure at plan · spent Ns\n", "")
    journal_before = read_project_journal(project)
    state_bytes_before = (project / STATE_FILE).read_bytes()
    spawns_before = read_spawn_argv(project)
    write_workflow(
        project, "argument_lists", {"defaults.claude.arguments": ["{run_git_directory}"]}
    )
    with pytest.raises(WorkflowError) as error_info:
        resume_run(project)
    assert str(error_info.value) == (
        "argument_lists: node 'plan': '{run_git_directory}' has no value, "
        "because the target directory is in no git repository"
    )
    assert capsys.readouterr() == ("", "")
    assert read_project_journal(project) == journal_before
    assert (project / STATE_FILE).read_bytes() == state_bytes_before
    assert read_spawn_argv(project) == spawns_before

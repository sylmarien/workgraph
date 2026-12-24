"""Unit tests of the lines of a take-over of a stopped run."""

import json
import shutil
import subprocess
import tomllib
from collections.abc import Callable, Mapping
from pathlib import Path

import pytest

from tests.util.harness_output import queue_responses, read_spawn_argv
from tests.util.journal_events import write_cut_node_run, write_previous_run
from tests.util.paths import RUN_STATE_DIR, STATE_FILE
from tests.util.run_records import (
    RunLockHolder,
    build_default_run_records_directory,
    find_run_record,
    read_directory_bytes,
    read_project_state,
)
from tests.util.workflow_files import write_agent, write_user_configuration, write_workflow
from workgraph.run import (
    DecisionError,
    NothingToResume,
    RecordError,
    RunInProgress,
    build_take_over_lines,
)
from workgraph.sandboxing.sandboxing import SandboxingError
from workgraph.user_configuration import UserConfigurationError
from workgraph.workflow import WorkflowError

# An agent prompt that holds each character a shell reads, without its trailing newlines.
AGENT_PROMPT_LINES = (
    'You are the "planner" of the team\'s project.\n'
    "Read $HOME, run `date`, and keep a back\\slash.\n"
    "Write naïvely."
)
AGENT_PROMPT = f"{AGENT_PROMPT_LINES}\n\n"


def build_claude_line(
    project: Path, node_name: str, agent_name: str, session: str, assignment: str = ""
) -> str:
    """Return the take-over line of a Claude Code node with the model opus and the effort high.

    The assignment holds the text between `&&` and the harness command.
    """
    agents_path = project / RUN_STATE_DIR / f"{node_name}.take-over.claude"
    return (
        f'cd {project} && {assignment}claude --agents "$(cat {agents_path})" --agent {agent_name}'
        f" --model opus --effort high --resume {session}"
    )


def write_interrupted_plan(directory: Path, overrides: dict[str, object] | None = None) -> None:
    """Write the run of the workflow agents that an interrupt stopped at plan, with a stored session."""
    write_workflow(directory, "agents", overrides)
    write_previous_run(
        directory,
        "agents",
        "plan",
        "interrupted",
        sessions={"plan": "plan-1"},
        node_runs={"plan": 1},
    )


def assert_refused(
    project: Path, error_type: type[Exception], message: str, **options: str
) -> None:
    """Assert that build_take_over_lines refuses with the error and leaves every file unchanged."""
    records_directory = build_default_run_records_directory()
    project_entries = read_directory_bytes(project)
    record_entries = read_directory_bytes(records_directory)
    with pytest.raises(error_type) as refusal:
        build_take_over_lines(Path(), **options)
    assert str(refusal.value) == message
    assert read_directory_bytes(project) == project_entries
    assert read_directory_bytes(records_directory) == record_entries


def test_build_take_over_lines_returns_the_line_of_the_stored_agent_session_and_writes_only_the_agent_prompt_file(
    project: Path,
) -> None:
    write_interrupted_plan(project)
    project_entries = read_directory_bytes(project)
    record_entries = read_directory_bytes(build_default_run_records_directory())
    assert build_take_over_lines(Path()) == [
        build_claude_line(project, "plan", "planner", "plan-1")
    ]
    entries_after = read_directory_bytes(project)
    assert entries_after.pop(str(RUN_STATE_DIR / "plan.take-over.claude")) == (
        b'{"planner": {"description": "planner", "prompt": "You are the planner."}}'
    )
    assert entries_after == project_entries
    assert read_directory_bytes(build_default_run_records_directory()) == record_entries


@pytest.mark.parametrize(
    ("harness_name", "prompt_index", "read_prompt", "expected_argv"),
    [
        pytest.param(
            "codex",
            7,
            lambda argument: tomllib.loads(argument)["developer_instructions"],
            [
                "resume",
                "--no-daemon",
                "--model",
                "opus",
                "-c",
                'model_reasoning_effort="high"',
                "-c",
                AGENT_PROMPT,
                "plan-1",
            ],
            id="codex",
        ),
        pytest.param(
            "pi",
            5,
            str,
            [
                "--model",
                "opus",
                "--thinking",
                "high",
                "--system-prompt",
                AGENT_PROMPT_LINES,
                "--session",
                "plan-1",
            ],
            id="pi",
        ),
    ],
)
def test_build_take_over_lines_quotes_each_value_for_a_posix_shell(
    tmp_path: Path,
    fake_codex: None,
    fake_pi: None,
    harness_name: str,
    prompt_index: int,
    read_prompt: Callable[[str], str],
    expected_argv: list[str],
) -> None:
    target_directory = tmp_path / "it's a target"
    write_interrupted_plan(target_directory, {"defaults.harness": harness_name})
    write_agent(target_directory, "planner", AGENT_PROMPT)
    queue_responses(target_directory, "")
    target_link = tmp_path / "link"
    target_link.symlink_to(target_directory)
    [shell_line] = build_take_over_lines(target_link)
    # workgraph names the real path of the target directory in the line, not the link.
    target_link.unlink()
    subprocess.run(["sh", "-c", shell_line], stdin=subprocess.DEVNULL, check=True)
    [argv] = read_spawn_argv(target_directory, harness_name)
    argv[prompt_index] = read_prompt(argv[prompt_index])
    assert argv == expected_argv


def test_build_take_over_lines_starts_the_harness_command_of_the_configuration_files(
    home: Path, project: Path
) -> None:
    write_interrupted_plan(project, {"defaults.harness": "pi"})
    write_user_configuration(project, "every_key", {"harnesses.pi": ["~/bin/pi", "--verbose"]})
    agent_prompt_path = project / RUN_STATE_DIR / "plan.take-over.pi"
    assert build_take_over_lines(Path()) == [
        f"cd {project} && {home}/bin/pi --verbose --model opus --thinking high"
        f' --system-prompt "$(cat {agent_prompt_path})" --session plan-1'
    ]


def test_build_take_over_lines_takes_the_model_and_the_effort_of_the_edited_workflow_file(
    project: Path,
) -> None:
    write_interrupted_plan(project)
    write_workflow(
        project, "agents", {"defaults.claude.model": "sonnet", "defaults.claude.effort": "low"}
    )
    agents_path = project / RUN_STATE_DIR / "plan.take-over.claude"
    assert build_take_over_lines(Path()) == [
        f'cd {project} && claude --agents "$(cat {agents_path})" --agent planner'
        " --model sonnet --effort low --resume plan-1"
    ]


def test_build_take_over_lines_leaves_out_the_argument_lists_of_the_node_and_of_the_harness_table(
    project: Path,
) -> None:
    # The path placeholder has no value in the project, which is in no git repository.
    write_workflow(
        project,
        "harness_tables",
        {
            "nodes.build.arguments": ["{run_git_directory}"],
            "nodes.build.resume_arguments": ["{run_git_directory}"],
        },
    )
    write_previous_run(
        project,
        "harness_tables",
        "build",
        "interrupted",
        sessions={"build": "build-1"},
        node_runs={"build": 1},
    )
    assert build_take_over_lines(Path()) == [
        build_claude_line(project, "build", "builder", "build-1")
    ]


@pytest.mark.parametrize(
    ("stop_reason", "state_fields"),
    [
        pytest.param("failure", {}, id="failure"),
        pytest.param(
            "budget",
            {"reached_budget": "budget.time_hard", "budget": {"time_hard": 10}, "spent_time": 10},
            id="hard-limit",
        ),
        pytest.param(
            "budget",
            {"reached_budget": "budget.cost", "budget": {"cost": 1}, "spent_cost": 1},
            id="cost-limit",
        ),
        pytest.param(
            "budget",
            {
                "reached_budget": "visit_budgets.plan",
                "visit_budgets": {"plan": 1},
                "visits": {"plan": 1},
            },
            id="visit-budget",
        ),
    ],
)
def test_build_take_over_lines_opens_the_stored_agent_session_after_a_stop_other_than_a_park(
    project: Path, stop_reason: str, state_fields: dict[str, object]
) -> None:
    write_workflow(project, "agents")
    write_previous_run(
        project,
        "agents",
        "plan",
        stop_reason,
        sessions={"plan": "plan-1"},
        node_runs={"plan": 2},
        **state_fields,
    )
    assert build_take_over_lines(Path()) == [
        build_claude_line(project, "plan", "planner", "plan-1")
    ]


def test_build_take_over_lines_opens_the_agent_session_of_the_sender_after_a_park_at_a_steer_node(
    project: Path,
) -> None:
    write_workflow(project, "steer_agent")
    write_previous_run(
        project,
        "steer_agent",
        "ask-human",
        "steer",
        steer={"sender": "implement", "handoff": None},
        sessions={"implement": "implement-2"},
        node_runs={"implement": 2},
    )
    assert build_take_over_lines(Path()) == [
        build_claude_line(project, "implement", "implementer", "implement-2")
    ]


@pytest.mark.parametrize(
    ("stdout", "session"),
    [
        pytest.param(b'{"type": "system", "session_id": "plan-2"}\n', "plan-2", id="stdout"),
        pytest.param(b"", "plan-1", id="start-event"),
    ],
)
def test_build_take_over_lines_opens_the_agent_session_of_a_cut_node_run(
    project: Path, stdout: bytes, session: str
) -> None:
    write_workflow(project, "agents")
    write_previous_run(
        project, "agents", "plan", node_runs={"plan": 2}, session_costs={"plan": 0.5}
    )
    write_cut_node_run(project, "plan#2", stdout, session="plan-1")
    state_bytes = (project / STATE_FILE).read_bytes()
    assert build_take_over_lines(Path()) == [build_claude_line(project, "plan", "planner", session)]
    assert (project / STATE_FILE).read_bytes() == state_bytes


@pytest.mark.parametrize(
    "options",
    [
        pytest.param({}, id="no-option"),
        pytest.param({"decision": "accept"}, id="accept"),
        pytest.param({"decision": "reject", "feedback": "x"}, id="reject"),
    ],
)
def test_build_take_over_lines_refuses_a_run_that_is_parked_at_a_gate(
    project: Path, options: dict[str, str]
) -> None:
    write_workflow(project, "gated")
    write_previous_run(project, "gated", "approve", "gate", node_runs={"check": 1})
    assert_refused(
        project,
        DecisionError,
        "the run is parked at gate 'approve'; drop --interactive",
        **options,
    )


@pytest.mark.parametrize(
    ("workflow_name", "node_name", "stop_reason", "options", "message"),
    [
        pytest.param(
            "gated",
            "check",
            "interrupted",
            {"decision": "accept"},
            "the run stopped at node 'check', not at a gate; drop --decision",
            id="decision-after-an-interrupt",
        ),
        pytest.param(
            "steer_agent",
            "ask-human",
            "steer",
            {"decision": "accept"},
            "the run is parked at steer node 'ask-human'; drop --decision",
            id="decision-at-a-steer-node",
        ),
        pytest.param(
            "steer_agent",
            "ask-human",
            "steer",
            {"feedback": "x"},
            "the run is parked at steer node 'ask-human'; drop --feedback",
            id="feedback-at-a-steer-node",
        ),
    ],
)
def test_build_take_over_lines_refuses_the_options_that_resume_refuses_at_another_stop(
    project: Path,
    workflow_name: str,
    node_name: str,
    stop_reason: str,
    options: dict[str, str],
    message: str,
) -> None:
    write_workflow(project, workflow_name)
    write_previous_run(
        project,
        workflow_name,
        node_name,
        stop_reason,
        steer={"sender": "implement", "handoff": None},
        sessions={"implement": "implement-1"},
        node_runs={"implement": 1},
    )
    assert_refused(project, DecisionError, message, **options)


@pytest.mark.parametrize(
    ("workflow_name", "overrides", "node_name", "stop_reason", "sender", "message"),
    [
        pytest.param(
            "gated",
            None,
            "check",
            "interrupted",
            None,
            "node 'check' is a command node; drop --interactive",
            id="command-node",
        ),
        pytest.param(
            "gated_fan_agents",
            None,
            "checks",
            "interrupted",
            None,
            "node 'checks' is a map node; drop --interactive",
            id="map-node",
        ),
        pytest.param(
            "gated",
            None,
            "approve",
            "budget",
            None,
            "node 'approve' is a gate node; drop --interactive",
            id="gate-node-after-a-budget-stop",
        ),
        pytest.param(
            "steer",
            None,
            "ask-human",
            None,
            None,
            "node 'ask-human' is a steer node; drop --interactive",
            id="steer-node-without-a-stop",
        ),
        pytest.param(
            "steer",
            None,
            "ask-human",
            "steer",
            "check",
            "node 'check' is a command node; drop --interactive",
            id="command-node-as-the-sender",
        ),
        pytest.param(
            "gated_fan_agents",
            {"nodes.approve": {"steer": "Fix it, then resume."}},
            "approve",
            "steer",
            "checks",
            "node 'checks' is a map node; drop --interactive",
            id="map-node-as-the-sender",
        ),
        pytest.param(
            "steer_gate",
            None,
            "ask-human",
            "steer",
            "approve",
            "node 'approve' is a gate node; drop --interactive",
            id="gate-node-as-the-sender",
        ),
    ],
)
def test_build_take_over_lines_refuses_a_node_that_is_no_agent_node(
    project: Path,
    workflow_name: str,
    overrides: dict[str, object] | None,
    node_name: str,
    stop_reason: str | None,
    sender: str | None,
    message: str,
) -> None:
    write_workflow(project, workflow_name, overrides)
    steer_field = {} if sender is None else {"steer": {"sender": sender, "handoff": None}}
    write_previous_run(project, workflow_name, node_name, stop_reason, **steer_field)
    assert_refused(project, DecisionError, message)


@pytest.mark.parametrize(
    ("stop_reason", "state_fields", "cuts_the_node_run"),
    [
        pytest.param(
            "budget",
            {"reached_budget": "budget.cost", "node_runs": {}},
            False,
            id="budget-stop-before-the-first-node-run",
        ),
        pytest.param(None, {"node_runs": {"plan": 1}}, True, id="cut-node-run-without-a-session"),
        pytest.param(None, {}, False, id="state-without-node-runs"),
    ],
)
def test_build_take_over_lines_refuses_an_agent_node_without_an_agent_session(
    project: Path,
    stop_reason: str | None,
    state_fields: dict[str, object],
    cuts_the_node_run: bool,
) -> None:
    write_workflow(project, "agents")
    write_previous_run(project, "agents", "plan", stop_reason, **state_fields)
    if cuts_the_node_run:
        write_cut_node_run(project, "plan#1", b"")
    assert_refused(project, DecisionError, "node 'plan' has no agent session; drop --interactive")


def test_build_take_over_lines_refuses_a_directory_whose_lock_a_process_holds(
    project: Path, hold_run_lock: RunLockHolder
) -> None:
    hold_run_lock(project)
    assert_refused(project, RunInProgress, "a run is already in progress in .")


def remove_state(project: Path) -> None:
    """Remove the state file, so the project holds no stopped run."""
    (project / STATE_FILE).unlink()


def end_run(project: Path) -> None:
    """Set the node of the run state to END."""
    state = {**read_project_state(project), "node": "END"}
    (project / STATE_FILE).write_text(json.dumps(state))


def empty_state(project: Path) -> None:
    """Empty the state file, so it holds no JSON."""
    (project / STATE_FILE).write_text("")


def remove_budget_of_state(project: Path) -> None:
    """Remove the key budget of the run state, as a run of an earlier format holds none."""
    state = read_project_state(project)
    del state["budget"]
    (project / STATE_FILE).write_text(json.dumps(state))


def remove_run_record(project: Path) -> None:
    """Remove the run record that the run state names."""
    shutil.rmtree(find_run_record(project))


def break_workflow_file(project: Path) -> None:
    """Give the workflow file a start node that it does not declare."""
    write_workflow(project, "agents", {"start": "ghost"})


def break_configuration_file(project: Path) -> None:
    """Write a configuration file with an unknown key."""
    write_user_configuration(project, "unknown_top_level_key")


@pytest.mark.parametrize(
    ("break_run", "error_type", "message"),
    [
        pytest.param(
            remove_state,
            NothingToResume,
            "no run state at .workgraph/run-state/state.json; nothing to resume",
            id="no-state",
        ),
        pytest.param(end_run, NothingToResume, "the run reached END; nothing to resume", id="end"),
        pytest.param(
            empty_state,
            RecordError,
            "malformed run state at .workgraph/run-state/state.json:"
            " Expecting value: line 1 column 1 (char 0)",
            id="malformed-state",
        ),
        pytest.param(
            remove_budget_of_state,
            RecordError,
            "the run state at .workgraph/run-state/state.json predates the current format;"
            " start a new run with workgraph run --discard",
            id="state-without-budget",
        ),
        pytest.param(
            remove_run_record,
            NothingToResume,
            "no run record at {home}/.workgraph/run-records/default/20260831T100000Z-observed-0000;"
            " nothing to resume",
            id="missing-run-record",
        ),
        pytest.param(
            break_workflow_file,
            WorkflowError,
            "agents: start node 'ghost' does not exist",
            id="invalid-workflow-file",
        ),
        pytest.param(
            break_configuration_file,
            UserConfigurationError,
            "{project}/.workgraph/config.toml: unknown key 'editor'",
            id="invalid-configuration-file",
        ),
    ],
)
def test_build_take_over_lines_refuses_a_run_that_resume_cannot_load(
    home: Path,
    project: Path,
    break_run: Callable[[Path], None],
    error_type: type[Exception],
    message: str,
) -> None:
    write_interrupted_plan(project)
    break_run(project)
    assert_refused(project, error_type, message.format(home=home, project=project))


# The first line of a take-over of the node plan with sandboxing "podman".
HOST_LINE = "the interactive session runs on the host: the access of node 'plan' does not apply"


def set_up_podman_take_over(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    mount: Mapping[str, object],
) -> None:
    """Write an interrupted run with sandboxing "podman" whose node reaches the mount through a group.

    PATH holds one empty directory and no podman.
    """
    write_interrupted_plan(project, {"defaults.access": ["agent"]})
    write_user_configuration(
        project,
        "podman",
        {"mounts": {"agent-home": mount}, "groups": {"agent": ["agent-home"]}},
    )
    empty_directory = project.parent / "empty"
    empty_directory.mkdir()
    monkeypatch.setenv("PATH", str(empty_directory))


@pytest.mark.parametrize(
    ("source_name", "creates_source", "mount_keys", "quoted_source"),
    [
        pytest.param("claude home", True, {}, "'{}/claude home'", id="bound"),
        pytest.param("claude-home", False, {}, "{}/claude-home", id="missing-source"),
        pytest.param("claude-home", True, {"copy": True}, "{}/claude-home", id="prepared"),
    ],
)
def test_build_take_over_lines_names_the_host_and_sets_the_harness_home_to_the_source_of_the_home_mount(
    tmp_path: Path,
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    source_name: str,
    creates_source: bool,
    mount_keys: dict[str, object],
    quoted_source: str,
) -> None:
    source = tmp_path / source_name
    if creates_source:
        source.mkdir()
    mount = {"source": str(source), "mode": "rw", "home": "claude", **mount_keys}
    set_up_podman_take_over(project, monkeypatch, mount)
    assignment = f"CLAUDE_CONFIG_DIR={quoted_source.format(tmp_path)} "
    assert build_take_over_lines(Path()) == [
        HOST_LINE,
        build_claude_line(project, "plan", "planner", "plan-1", assignment),
    ]


def test_build_take_over_lines_sets_no_harness_home_for_a_home_mount_of_the_default_harness_home(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mount = {"source": "~/.claude/../.claude/", "mode": "rw", "home": "claude"}
    set_up_podman_take_over(project, monkeypatch, mount)
    assert build_take_over_lines(Path()) == [
        HOST_LINE,
        build_claude_line(project, "plan", "planner", "plan-1"),
    ]


def test_build_take_over_lines_refuses_an_access_without_a_home_mount_of_the_harness(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mount = {"source": "/srv/codex-home", "mode": "rw", "home": "codex"}
    set_up_podman_take_over(project, monkeypatch, mount)
    assert_refused(
        project, SandboxingError, "agents: node 'plan': harness claude has no home mount"
    )

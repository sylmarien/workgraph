"""Unit tests of a take-over of a stopped run."""

import json
import os
import shutil
import signal
import subprocess
import termios
import time
import tomllib
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest

from tests.util.harness_output import queue_responses, read_spawn_argv
from tests.util.journal_events import write_cut_node_run, write_previous_run
from tests.util.paths import FIXTURES_DIR, LOCK_FILE, RUN_STATE_DIR, STATE_FILE
from tests.util.podman import (
    install_failing_podman,
    install_logging_podman_wrapper,
    start_labelled_container,
)
from tests.util.processes import install_script
from tests.util.run_records import (
    RunLockHolder,
    build_default_run_records_directory,
    find_run_record,
    read_directory_bytes,
    read_project_state,
)
from tests.util.terminal import PseudoTerminal
from tests.util.workflow_files import write_agent, write_user_configuration, write_workflow
from workgraph.run import (
    DecisionError,
    NothingToResume,
    RecordError,
    RunInProgress,
    build_take_over_lines,
    run_take_over,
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
    project: Path,
    node_name: str,
    agent_name: str,
    session: str,
    assignment: str = "",
    harness_command: str = "claude",
) -> str:
    """Return the take-over line of a Claude Code node with the model opus and the effort high.

    The assignment holds the text between `&&` and the harness command.
    """
    agents_path = project / RUN_STATE_DIR / f"{node_name}.take-over.claude"
    return (
        f"cd {project} && {assignment}{harness_command}"
        f' --agents "$(cat {agents_path})" --agent {agent_name}'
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


def assert_interrupted_plan_output(
    project: Path, capsys: pytest.CaptureFixture[str], error_output: str = ""
) -> None:
    """Assert the take-over line of the node plan, the stop line of an interrupt, and the errors."""
    captured = capsys.readouterr()
    assert captured.out == (
        f"{build_claude_line(project, 'plan', 'planner', 'plan-1')}\n"
        "interrupted at plan · spent 0s\n"
    )
    assert captured.err == error_output


@pytest.fixture(
    params=[build_take_over_lines, run_take_over], ids=["build_take_over_lines", "run_take_over"]
)
def assert_refused(
    request: pytest.FixtureRequest,
    project: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
) -> Callable[..., None]:
    """Return a function that asserts that a take-over function refuses and changes no file.

    The one new file that run_take_over may leave is the lock file.
    """
    take_over_function = request.param

    def assert_refusal(error_type: type[Exception], message: str, **options: str) -> None:
        records_directory = build_default_run_records_directory()
        project_entries = read_directory_bytes(project)
        record_entries = read_directory_bytes(records_directory)
        with pytest.raises(error_type) as refusal:
            take_over_function(Path(), **options)
        assert str(refusal.value) == message
        assert capsys.readouterr().out == ""
        entries_after = read_directory_bytes(project)
        if take_over_function is run_take_over and str(LOCK_FILE) not in project_entries:
            entries_after.pop(str(LOCK_FILE), None)
        assert entries_after == project_entries
        assert read_directory_bytes(records_directory) == record_entries

    return assert_refusal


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


# The stop reason, the state fields, and the stop line of each stop that is no park, by case id.
STOPS_OTHER_THAN_A_PARK: dict[str, tuple[str, dict[str, object], str]] = {
    "failure": ("failure", {}, "failure at plan · spent 0s"),
    "hard-limit": (
        "budget",
        {"reached_budget": "budget.time_hard", "budget": {"time_hard": 10}, "spent_time": 10},
        "budget at plan · spent 10s",
    ),
    "cost-limit": (
        "budget",
        {"reached_budget": "budget.cost", "budget": {"cost": 1}, "spent_cost": 1},
        "budget at plan · spent 0s · $1.00",
    ),
    "visit-budget": (
        "budget",
        {
            "reached_budget": "visit_budgets.plan",
            "visit_budgets": {"plan": 1},
            "visits": {"plan": 1},
        },
        "budget at plan · spent 0s",
    ),
}


def write_stopped_plan(directory: Path, stop_reason: str, state_fields: dict[str, object]) -> None:
    """Write the run of the workflow agents that stopped at plan, with a stored session."""
    write_workflow(directory, "agents")
    write_previous_run(
        directory,
        "agents",
        "plan",
        stop_reason,
        sessions={"plan": "plan-1"},
        node_runs={"plan": 2},
        **state_fields,
    )


@pytest.mark.parametrize(
    ("stop_reason", "state_fields", "stop_line"),
    STOPS_OTHER_THAN_A_PARK.values(),
    ids=STOPS_OTHER_THAN_A_PARK,
)
def test_build_take_over_lines_opens_the_stored_agent_session_after_a_stop_other_than_a_park(
    project: Path, stop_reason: str, state_fields: dict[str, object], stop_line: str
) -> None:
    write_stopped_plan(project, stop_reason, state_fields)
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
def test_a_take_over_refuses_a_run_that_is_parked_at_a_gate(
    project: Path, assert_refused: Callable[..., None], options: dict[str, str]
) -> None:
    write_workflow(project, "gated")
    write_previous_run(project, "gated", "approve", "gate", node_runs={"check": 1})
    assert_refused(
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
def test_a_take_over_refuses_the_options_that_resume_refuses_at_another_stop(
    project: Path,
    assert_refused: Callable[..., None],
    workflow_name: str,
    node_name: str,
    stop_reason: str,
    options: dict[str, str],
    message: str,
) -> None:
    write_workflow(project, workflow_name)
    steer_field = (
        {"steer": {"sender": "implement", "handoff": None}} if stop_reason == "steer" else {}
    )
    write_previous_run(
        project,
        workflow_name,
        node_name,
        stop_reason,
        **steer_field,
        sessions={"implement": "implement-1"},
        node_runs={"implement": 1},
    )
    assert_refused(DecisionError, message, **options)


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
def test_a_take_over_refuses_a_node_that_is_no_agent_node(
    project: Path,
    assert_refused: Callable[..., None],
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
    assert_refused(DecisionError, message)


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
def test_a_take_over_refuses_an_agent_node_without_an_agent_session(
    project: Path,
    assert_refused: Callable[..., None],
    stop_reason: str | None,
    state_fields: dict[str, object],
    cuts_the_node_run: bool,
) -> None:
    write_workflow(project, "agents")
    write_previous_run(project, "agents", "plan", stop_reason, **state_fields)
    if cuts_the_node_run:
        write_cut_node_run(project, "plan#1", b"")
    assert_refused(DecisionError, "node 'plan' has no agent session; drop --interactive")


def test_a_take_over_refuses_a_directory_whose_lock_a_process_holds(
    project: Path,
    assert_refused: Callable[..., None],
    hold_run_lock: RunLockHolder,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("workgraph.run._LOCK_RETRY_TIMEOUT_SECONDS", 0)
    hold_run_lock(project)
    assert_refused(RunInProgress, "a run is already in progress in .")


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
def test_a_take_over_refuses_a_run_that_resume_cannot_load(
    home: Path,
    project: Path,
    assert_refused: Callable[..., None],
    break_run: Callable[[Path], None],
    error_type: type[Exception],
    message: str,
) -> None:
    write_interrupted_plan(project)
    break_run(project)
    assert_refused(error_type, message.format(home=home, project=project))


def test_a_take_over_refuses_a_run_whose_node_the_workflow_file_does_not_declare(
    project: Path, assert_refused: Callable[..., None]
) -> None:
    write_workflow(project, "minimal", workflow_name="gated")
    write_previous_run(project, "gated", "approve", "gate")
    assert_refused(
        WorkflowError,
        "gated: the workflow declares no node 'approve', which the stopped run needs;"
        " restore the node in the workflow file",
    )


# The first line of a take-over of the node plan with sandboxing "podman".
HOST_LINE = "the interactive session runs on the host: the access of node 'plan' does not apply"


def write_podman_interrupted_plan(
    project: Path, mount: Mapping[str, object], overrides: dict[str, object] | None = None
) -> None:
    """Write an interrupted run with sandboxing "podman" whose node reaches the mount through a group."""
    write_interrupted_plan(project, {"defaults.access": ["agent"]})
    write_user_configuration(
        project,
        "podman",
        {"mounts": {"agent-home": mount}, "groups": {"agent": ["agent-home"]}, **(overrides or {})},
    )


def set_up_podman_take_over(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    mount: Mapping[str, object],
) -> None:
    """Write the run of write_podman_interrupted_plan, and leave no podman on PATH."""
    write_podman_interrupted_plan(project, mount)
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


def test_a_take_over_refuses_an_access_without_a_home_mount_of_the_harness(
    project: Path, assert_refused: Callable[..., None], monkeypatch: pytest.MonkeyPatch
) -> None:
    mount = {"source": "/srv/codex-home", "mode": "rw", "home": "codex"}
    set_up_podman_take_over(project, monkeypatch, mount)
    assert_refused(SandboxingError, "agents: node 'plan': harness claude has no home mount")


def test_run_take_over_prints_the_line_and_the_stop_line_and_changes_no_run_state(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_interrupted_plan(project)
    queue_responses(project, "")
    state_entries = read_directory_bytes(project / RUN_STATE_DIR)
    record_entries = read_directory_bytes(build_default_run_records_directory())
    assert run_take_over(Path()) is True
    assert_interrupted_plan_output(project, capsys)
    entries_after = read_directory_bytes(project / RUN_STATE_DIR)
    assert entries_after.pop("plan.take-over.claude") == (
        b'{"planner": {"description": "planner", "prompt": "You are the planner."}}'
    )
    assert entries_after == state_entries
    assert read_directory_bytes(build_default_run_records_directory()) == record_entries


def test_run_take_over_starts_the_harness_when_the_lock_is_released_within_the_retry_time(
    project: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    hold_run_lock: RunLockHolder,
) -> None:
    write_interrupted_plan(project)
    queue_responses(project, "")
    release_run_lock = hold_run_lock(project)
    monkeypatch.setattr(time, "sleep", lambda _seconds: release_run_lock())
    assert run_take_over(Path()) is True
    assert_interrupted_plan_output(project, capsys)
    assert len(read_spawn_argv(project)) == 1


@pytest.mark.parametrize(
    ("harness_name", "prompt_index", "read_prompt", "expected_argv"),
    [
        pytest.param(
            "claude",
            1,
            json.loads,
            [
                "--agents",
                {"planner": {"description": "planner", "prompt": AGENT_PROMPT}},
                "--agent",
                "planner",
                "--model",
                "opus",
                "--effort",
                "high",
                "--resume",
                "plan-1",
            ],
            id="claude",
        ),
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
        pytest.param(
            "copilot",
            1,
            str,
            [
                "--add-dir",
                "{target}/.workgraph/run-state/plan.take-over.copilot",
                "--agent",
                "planner",
                "--model",
                "opus",
                "--reasoning-effort",
                "high",
                "--resume=plan-1",
            ],
            id="copilot",
        ),
        pytest.param("amp", 2, str, ["threads", "continue", "plan-1"], id="amp"),
    ],
)
def test_run_take_over_passes_the_arguments_that_a_shell_passes_for_the_printed_line(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    fake_claude: None,
    fake_codex: None,
    fake_pi: None,
    fake_copilot: None,
    fake_amp: None,
    harness_name: str,
    prompt_index: int,
    read_prompt: Callable[[str], object],
    expected_argv: list[object],
) -> None:
    target_directory = tmp_path / "it's a target"
    write_interrupted_plan(target_directory, {"defaults.harness": harness_name})
    write_agent(target_directory, "planner", AGENT_PROMPT)
    queue_responses(target_directory, "")
    assert run_take_over(target_directory) is True
    captured = capsys.readouterr()
    assert captured.err == ""
    shell_line, stop_line = captured.out.splitlines()
    assert stop_line == "interrupted at plan · spent 0s"
    subprocess.run(["sh", "-c", shell_line], stdin=subprocess.DEVNULL, check=True)
    spawns = read_spawn_argv(target_directory, harness_name)
    assert len(spawns) == 2
    for argv in spawns:
        parsed_argv: list[object] = list(argv)
        parsed_argv[prompt_index] = read_prompt(argv[prompt_index])
        assert parsed_argv == [
            item.replace("{target}", str(target_directory)) if isinstance(item, str) else item
            for item in expected_argv
        ]


@pytest.mark.parametrize("sandboxing", ["none", "podman"])
def test_run_take_over_starts_the_harness_in_the_real_target_directory_with_the_environment_of_workgraph(
    tmp_path: Path,
    project: Path,
    capsys: pytest.CaptureFixture[str],
    fake_claude: None,
    podman_image_store: None,
    sandboxing: str,
) -> None:
    target_directory = tmp_path / "target"
    home_mount_source = tmp_path / "claude-home"
    if sandboxing == "podman":
        home_mount_source.mkdir()
        write_podman_interrupted_plan(
            target_directory, {"source": str(home_mount_source), "mode": "rw", "home": "claude"}
        )
    else:
        write_interrupted_plan(target_directory)
    queue_responses(
        target_directory, "RUNreadlink /proc/$$/cwd > cwd.txt; cat /proc/$$/environ > environ.bin"
    )
    target_link = tmp_path / "link"
    target_link.symlink_to(target_directory)
    assert run_take_over(target_link) is True
    expected_environment = dict(os.environ)
    if sandboxing == "podman":
        expected_environment["CLAUDE_CONFIG_DIR"] = str(home_mount_source)
    environment_entries = (target_directory / "environ.bin").read_bytes().split(b"\0")[:-1]
    assert (
        dict(os.fsdecode(entry).split("=", 1) for entry in environment_entries)
        == expected_environment
    )
    assert (target_directory / "cwd.txt").read_text() == f"{target_directory}\n"
    preceding_lines = [HOST_LINE] if sandboxing == "podman" else []
    assignment = f"CLAUDE_CONFIG_DIR={home_mount_source} " if sandboxing == "podman" else ""
    captured = capsys.readouterr()
    assert captured.out.splitlines() == [
        *preceding_lines,
        build_claude_line(target_directory, "plan", "planner", "plan-1", assignment),
        "interrupted at plan · spent 0s",
    ]
    assert captured.err == ""


def test_run_take_over_gives_the_harness_the_terminal_and_the_process_group_of_workgraph(
    project: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    standard_streams_on_pty: Callable[[], PseudoTerminal],
) -> None:
    write_interrupted_plan(project)
    queue_responses(
        project,
        "RUNinput=$(readlink /proc/$$/fd/0); output=$(readlink /proc/$$/fd/1);"
        " error=$(readlink /proc/$$/fd/2);"
        ' printf \'%s\\n\' "$input" "$output" "$error" > streams.txt;'
        " cut -d ' ' -f 5 /proc/$$/stat > process_group.txt",
    )
    pseudo_terminal = standard_streams_on_pty()
    assert run_take_over(Path()) is True
    assert_interrupted_plan_output(project, capsys)
    terminal_name = os.ttyname(pseudo_terminal.child_fd)
    assert (project / "streams.txt").read_text() == f"{terminal_name}\n" * 3
    assert (project / "process_group.txt").read_text() == f"{os.getpgrp()}\n"


def test_run_take_over_resolves_a_relative_harness_command_against_the_target_directory(
    project: Path, target_directory: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_interrupted_plan(target_directory)
    write_user_configuration(target_directory, "every_key", {"harnesses.claude": "tools/claude"})
    install_script(
        FIXTURES_DIR / "harness" / "fake_harness.sh", target_directory / "tools" / "claude"
    )
    queue_responses(target_directory, "")
    assert run_take_over(target_directory) is True
    line = build_claude_line(
        target_directory, "plan", "planner", "plan-1", harness_command="tools/claude"
    )
    captured = capsys.readouterr()
    assert captured.out == f"{line}\ninterrupted at plan · spent 0s\n"
    assert captured.err == ""
    assert len(read_spawn_argv(target_directory)) == 1


@pytest.mark.parametrize(
    ("stop_reason", "state_fields", "stop_line"),
    STOPS_OTHER_THAN_A_PARK.values(),
    ids=STOPS_OTHER_THAN_A_PARK,
)
def test_run_take_over_starts_the_harness_after_a_stop_other_than_a_park(
    project: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    stop_reason: str,
    state_fields: dict[str, object],
    stop_line: str,
) -> None:
    write_stopped_plan(project, stop_reason, state_fields)
    queue_responses(project, "")
    assert run_take_over(Path()) is True
    captured = capsys.readouterr()
    assert captured.out == (
        f"{build_claude_line(project, 'plan', 'planner', 'plan-1')}\n{stop_line}\n"
    )
    assert captured.err == ""
    assert len(read_spawn_argv(project)) == 1


def test_run_take_over_ends_on_the_stop_line_of_the_park_at_a_steer_node(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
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
    queue_responses(project, "")
    state_bytes = (project / STATE_FILE).read_bytes()
    assert run_take_over(Path()) is True
    captured = capsys.readouterr()
    assert captured.out == (
        f"{build_claude_line(project, 'implement', 'implementer', 'implement-2')}\n"
        "parked at ask-human from implement: Fix it, then resume. · spent 0s\n"
    )
    assert captured.err == ""
    [argv] = read_spawn_argv(project)
    assert argv[-2:] == ["--resume", "implement-2"]
    assert (project / STATE_FILE).read_bytes() == state_bytes


def test_run_take_over_ends_on_an_interrupted_stop_line_for_a_run_without_a_stop_event(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "agents")
    write_previous_run(project, "agents", "plan", node_runs={"plan": 2}, spent_time=720)
    write_cut_node_run(project, "plan#2", b"", session="plan-1")
    queue_responses(project, "")
    assert run_take_over(Path()) is True
    captured = capsys.readouterr()
    assert captured.out == (
        f"{build_claude_line(project, 'plan', 'planner', 'plan-1')}\n"
        "interrupted at plan · spent 12m00s\n"
    )
    assert captured.err == ""


@pytest.mark.parametrize(
    ("harness_command", "response", "line_command", "failure_line"),
    [
        pytest.param(
            "ghost-claude",
            "",
            "ghost-claude",
            "cannot start ghost-claude: No such file or directory",
            id="missing-executable",
        ),
        pytest.param(
            "~/bin/ghost-claude",
            "",
            "{home}/bin/ghost-claude",
            "cannot start {home}/bin/ghost-claude: No such file or directory",
            id="missing-executable-in-home",
        ),
        pytest.param("claude", "EXIT3", "claude", "claude exited with code 3", id="exit-code"),
        pytest.param(
            "claude", "RUNkill -9 $$", "claude", "claude was ended by SIGKILL", id="signal"
        ),
        pytest.param(
            ["special-claude.sh", "--flag"],
            "EXIT1",
            "special-claude.sh --flag",
            "special-claude.sh exited with code 1",
            id="leading-argument",
        ),
    ],
)
def test_run_take_over_prints_the_failure_line_of_the_harness_before_the_stop_line(
    home: Path,
    project: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    harness_command: str | list[str],
    response: str,
    line_command: str,
    failure_line: str,
) -> None:
    write_interrupted_plan(project)
    write_user_configuration(project, "every_key", {"harnesses.claude": harness_command})
    install_script(FIXTURES_DIR / "harness" / "fake_harness.sh", project / "bin/special-claude.sh")
    queue_responses(project, response)
    state_bytes = (project / STATE_FILE).read_bytes()
    journal_path = find_run_record(project) / "journal.jsonl"
    journal_bytes = journal_path.read_bytes()
    assert run_take_over(Path()) is False
    captured = capsys.readouterr()
    line = build_claude_line(
        project, "plan", "planner", "plan-1", harness_command=line_command.format(home=home)
    )
    assert captured.out == f"{line}\ninterrupted at plan · spent 0s\n"
    assert captured.err == f"{failure_line.format(home=home)}\n"
    assert (project / STATE_FILE).read_bytes() == state_bytes
    assert journal_path.read_bytes() == journal_bytes


# The command of a harness that sends SIGINT to workgraph every 0.1 s and never exits.
REPEATED_SIGINT_RESPONSE = "RUNwhile :; do kill -INT $PPID; sleep 0.1; done"


@pytest.fixture
def restore_signal_handlers() -> Iterator[None]:
    """Restore the handlers of SIGTERM and SIGHUP after the test."""
    signal_numbers = (signal.SIGTERM, signal.SIGHUP)
    previous_handlers = [signal.getsignal(signal_number) for signal_number in signal_numbers]
    yield
    for signal_number, previous_handler in zip(signal_numbers, previous_handlers, strict=True):
        signal.signal(signal_number, previous_handler)


def test_run_take_over_kills_no_harness_at_a_sigint_after_the_harness_has_cleared_isig(
    project: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    standard_streams_on_pty: Callable[[], PseudoTerminal],
) -> None:
    monkeypatch.setattr("workgraph.run._TAKE_OVER_SIGINT_TIMEOUT_SECONDS", 0.1)
    get_terminal_attributes = termios.tcgetattr

    def get_and_report_terminal_attributes(file_descriptor: int) -> list[Any]:
        attributes = get_terminal_attributes(file_descriptor)
        if not attributes[3] & termios.ISIG:
            (project / "cleared_isig.txt").touch()
        return attributes

    monkeypatch.setattr(termios, "tcgetattr", get_and_report_terminal_attributes)
    write_interrupted_plan(project)
    queue_responses(
        project,
        "RUNstty -isig; until test -e cleared_isig.txt; do sleep 0.01; done;"
        " stty isig; kill -INT $PPID; sleep 1",
    )
    standard_streams_on_pty()
    assert run_take_over(Path()) is True
    assert_interrupted_plan_output(project, capsys)


def test_run_take_over_kills_no_harness_that_clears_isig_within_the_timeout_after_a_sigint(
    project: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    standard_streams_on_pty: Callable[[], PseudoTerminal],
) -> None:
    monkeypatch.setattr("workgraph.run._TAKE_OVER_SIGINT_TIMEOUT_SECONDS", 2)
    write_interrupted_plan(project)
    queue_responses(project, "RUNkill -INT $PPID; stty -isig; sleep 3")
    standard_streams_on_pty()
    assert run_take_over(Path()) is True
    assert_interrupted_plan_output(project, capsys)


def assert_the_harness_is_killed(project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Assert that run_take_over reports the SIGKILL of the harness, then the stop line."""
    assert run_take_over(Path()) is False
    assert_interrupted_plan_output(project, capsys, "claude was ended by SIGKILL\n")


def test_run_take_over_kills_a_harness_that_never_clears_isig_5_seconds_after_the_first_sigint(
    project: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    standard_streams_on_pty: Callable[[], PseudoTerminal],
) -> None:
    write_interrupted_plan(project)
    queue_responses(project, REPEATED_SIGINT_RESPONSE)
    standard_streams_on_pty()
    start_time = time.monotonic()
    assert_the_harness_is_killed(project, capsys)
    assert time.monotonic() - start_time >= 5


def test_run_take_over_kills_the_harness_after_a_sigint_when_stdin_is_no_terminal(
    project: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("workgraph.run._TAKE_OVER_SIGINT_TIMEOUT_SECONDS", 0.1)
    write_interrupted_plan(project)
    queue_responses(project, REPEATED_SIGINT_RESPONSE)
    assert_the_harness_is_killed(project, capsys)


def test_run_take_over_sets_no_limit_on_a_harness_that_never_clears_isig_without_a_sigint(
    project: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    standard_streams_on_pty: Callable[[], PseudoTerminal],
) -> None:
    monkeypatch.setattr("workgraph.run._TAKE_OVER_SIGINT_TIMEOUT_SECONDS", 0.1)
    write_interrupted_plan(project)
    queue_responses(project, "SLEEP1")
    standard_streams_on_pty()
    assert run_take_over(Path()) is True
    assert_interrupted_plan_output(project, capsys)


def test_run_take_over_starts_the_harness_with_the_default_action_for_sigint(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_interrupted_plan(project)
    queue_responses(project, "RUNgrep '^SigIgn:' /proc/$$/status > ignored_signals.txt")
    assert run_take_over(Path()) is True
    assert_interrupted_plan_output(project, capsys)
    ignored_signal_mask = int((project / "ignored_signals.txt").read_text().split()[1], 16)
    assert not ignored_signal_mask & (1 << (signal.SIGINT - 1))


@pytest.mark.parametrize("signal_name", ["TERM", "HUP"])
def test_run_take_over_sends_sighup_to_the_harness_on_a_termination_signal_and_waits_for_its_exit(
    project: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    restore_signal_handlers: None,
    signal_name: str,
) -> None:
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    signal.signal(signal.SIGHUP, signal.SIG_DFL)
    write_interrupted_plan(project)
    queue_responses(
        project,
        "RUNtrap 'sleep 0.5; echo hangup > hangup.txt; exit 0' HUP;"
        f" kill -{signal_name} $PPID; while :; do sleep 0.1; done",
    )
    with pytest.raises(KeyboardInterrupt):
        run_take_over(Path())
    assert (project / "hangup.txt").read_text() == "hangup\n"
    captured = capsys.readouterr()
    assert captured.out == f"{build_claude_line(project, 'plan', 'planner', 'plan-1')}\n"
    assert captured.err == ""


@pytest.mark.parametrize(
    ("harness_command", "response"),
    [
        pytest.param("claude", "RUNexec sleep 60", id="running-harness"),
        pytest.param("ghost-claude", "", id="missing-executable"),
    ],
)
def test_run_take_over_prints_no_failure_line_for_a_sigterm_during_the_start_of_the_harness(
    project: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    harness_command: str,
    response: str,
) -> None:
    write_interrupted_plan(project)
    write_user_configuration(project, "every_key", {"harnesses.claude": harness_command})
    queue_responses(project, response)
    start_process = subprocess.Popen

    def start_process_after_a_sigterm(*arguments: Any, **keyword_arguments: Any) -> Any:
        signal.raise_signal(signal.SIGTERM)
        return start_process(*arguments, **keyword_arguments)

    monkeypatch.setattr(subprocess, "Popen", start_process_after_a_sigterm)
    with pytest.raises(KeyboardInterrupt):
        run_take_over(Path())
    captured = capsys.readouterr()
    line = build_claude_line(project, "plan", "planner", "plan-1", harness_command=harness_command)
    assert captured.out == f"{line}\n"
    assert captured.err == ""


def test_run_take_over_keeps_an_ignored_sighup_ignored(
    project: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    restore_signal_handlers: None,
) -> None:
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    write_interrupted_plan(project)
    queue_responses(project, "RUNkill -HUP $PPID")
    assert run_take_over(Path()) is True
    assert_interrupted_plan_output(project, capsys)


def test_run_take_over_restores_the_signal_handlers(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_interrupted_plan(project)
    queue_responses(project, "")
    signal_numbers = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
    previous_handlers = [signal.getsignal(signal_number) for signal_number in signal_numbers]
    assert run_take_over(Path()) is True
    assert_interrupted_plan_output(project, capsys)
    assert [signal.getsignal(signal_number) for signal_number in signal_numbers] == (
        previous_handlers
    )


def build_podman_claude_line(project: Path, home_mount_source: Path) -> str:
    """Return the take-over line of the node plan with the source of its home mount."""
    return build_claude_line(
        project, "plan", "planner", "plan-1", f"CLAUDE_CONFIG_DIR={home_mount_source} "
    )


@pytest.mark.usefixtures("remove_project_containers")
def test_run_take_over_removes_the_leftover_containers_before_it_starts_the_harness(
    tmp_path: Path,
    project: Path,
    capsys: pytest.CaptureFixture[str],
    fake_claude: None,
) -> None:
    home_mount_source = tmp_path / "claude-home"
    home_mount_source.mkdir()
    write_podman_interrupted_plan(
        project, {"source": str(home_mount_source), "mode": "rw", "home": "claude"}
    )
    node_run_container = start_labelled_container(str(project), node_run_name="plan#1")
    unlabelled_container = start_labelled_container(str(project))
    queue_responses(
        project,
        f"RUNif podman container exists {node_run_container}"
        f" || podman container exists {unlabelled_container}; then echo > found.txt; fi",
    )
    state_bytes = (project / STATE_FILE).read_bytes()
    journal_path = find_run_record(project) / "journal.jsonl"
    journal_bytes = journal_path.read_bytes()
    assert run_take_over(Path()) is True
    captured = capsys.readouterr()
    printed_lines = captured.out.splitlines()
    assert sorted(printed_lines[:2]) == sorted(
        [
            f"leftover container {node_run_container} of plan#1 removed",
            f"leftover container {unlabelled_container} removed",
        ]
    )
    assert printed_lines[2:] == [
        HOST_LINE,
        build_podman_claude_line(project, home_mount_source),
        "interrupted at plan · spent 0s",
    ]
    assert captured.err == ""
    assert len(read_spawn_argv(project)) == 1
    assert not (project / "found.txt").exists()
    assert (project / STATE_FILE).read_bytes() == state_bytes
    assert journal_path.read_bytes() == journal_bytes


@pytest.mark.usefixtures("remove_project_containers")
@pytest.mark.parametrize("podman_failure", ["missing-podman", "failed-podman-rm"])
def test_run_take_over_starts_no_harness_when_podman_is_missing_or_fails(
    tmp_path: Path,
    project: Path,
    capsys: pytest.CaptureFixture[str],
    fake_claude: None,
    monkeypatch: pytest.MonkeyPatch,
    podman_failure: str,
) -> None:
    write_podman_interrupted_plan(
        project, {"source": "/srv/claude-home", "mode": "rw", "home": "claude"}
    )
    queue_responses(project, "")
    if podman_failure == "missing-podman":
        monkeypatch.setenv("PATH", str(project / "bin"))
        message = 'sandboxing "podman" needs podman on PATH'
    else:
        container_name = start_labelled_container(str(project))
        install_failing_podman(tmp_path, monkeypatch, "rm")
        message = (
            f"cannot remove leftover container {container_name}: podman rm exited with code 125"
        )
    project_entries = read_directory_bytes(project)
    record_entries = read_directory_bytes(build_default_run_records_directory())
    with pytest.raises(SandboxingError) as raised:
        run_take_over(Path())
    assert str(raised.value) == message
    assert capsys.readouterr().out == ""
    entries_after = read_directory_bytes(project)
    entries_after.pop(str(LOCK_FILE))
    assert entries_after == project_entries
    assert read_directory_bytes(build_default_run_records_directory()) == record_entries


def test_run_take_over_starts_the_harness_without_the_image_and_builds_no_prepared_mount(
    tmp_path: Path,
    project: Path,
    capsys: pytest.CaptureFixture[str],
    fake_claude: None,
    podman_image_store: None,
) -> None:
    home_mount_source = tmp_path / "claude-home"
    home_mount_source.mkdir()
    mount = {"source": str(home_mount_source), "mode": "rw", "home": "claude", "copy": True}
    write_podman_interrupted_plan(
        project, mount, {"podman.image": "localhost/workgraph-absent-image:latest"}
    )
    queue_responses(project, "")
    assert run_take_over(Path()) is True
    captured = capsys.readouterr()
    assert captured.out.splitlines() == [
        HOST_LINE,
        build_podman_claude_line(project, home_mount_source),
        "interrupted at plan · spent 0s",
    ]
    assert captured.err == ""
    assert not (project / RUN_STATE_DIR / "mounts").exists()


def test_run_take_over_runs_no_podman_command_without_sandboxing(
    tmp_path: Path,
    project: Path,
    capsys: pytest.CaptureFixture[str],
    fake_claude: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    podman_log = install_logging_podman_wrapper(tmp_path, monkeypatch)
    write_interrupted_plan(project)
    queue_responses(project, "")
    assert run_take_over(Path()) is True
    assert_interrupted_plan_output(project, capsys)
    assert not podman_log.exists()

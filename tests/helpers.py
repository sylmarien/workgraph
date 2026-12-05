"""Shared run records, builders, and helpers of the test suites."""

import contextlib
import io
import json
import os
import pty
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import tomlkit
from rich.console import Console
from rich.text import Text

from workgraph.cli import main
from workgraph.harness.harness import AgentInvocation
from workgraph.run import JOURNAL_FILE_NAME, get_run_record
from workgraph.view.show import StderrLine
from workgraph.workflow import WorkflowDefinition, load_workflow

RunLockHolder = Callable[[Path], Callable[[], None]]

# The run state directory, the state file, and the lock file, relative to the target directory.
RUN_STATE_DIR = Path(".workgraph/run-state")
STATE_FILE = Path(".workgraph/run-state/state.json")
LOCK_FILE = Path(".workgraph/run.lock")

FIXTURES_DIR = Path(__file__).parent / "fixtures"
WORKFLOW_CONFIGS_DIR = Path(__file__).parent / "configs" / "workflows"
USER_CONFIGURATION_CONFIGS_DIR = Path(__file__).parent / "configs" / "user_configurations"
# Git ignores the paths of the fake executables and their records.
GIT_PROJECT_GITIGNORE = "/bin/\n/responses*\n/*-calls.txt\n"
# What a command prints on stderr for an empty state file in the working directory.
EMPTY_STATE_ERROR = (
    "malformed run state at .workgraph/run-state/state.json:"
    " Expecting value: line 1 column 1 (char 0)\n"
)

# A measured duration is a whole number; a number with a point, such as a declared limit, stays.
DURATION_PATTERN = re.compile(r"(?<![\w.])\d+( ?s)\b")
# The stderr line of catatonit, the init process of a container, for a path that does not exist.
CATATONIT_EXEC_FAILURE_LINE = "ERROR (catatonit:2): failed to exec pid1: No such file or directory"


def mask_durations(output: str) -> str:
    """Replace the count of every duration with N, since a real run takes a variable time."""
    return DURATION_PATTERN.sub(r"N\1", output)


def write_executable(path: Path, text: str) -> None:
    """Write the text to the path as an executable file."""
    path.write_text(text)
    path.chmod(0o755)


def sort_fan_out_lines(output: str, first: int, end: int) -> list[str]:
    """Return the masked lines of the output, with the lines of one fan-out sorted."""
    lines = mask_durations(output).splitlines()
    return lines[:first] + sorted(lines[first:end]) + lines[end:]


def read_masked_output(capture: pytest.CaptureFixture[str]) -> tuple[str, str]:
    """Read the captured stdout with its durations masked, and the captured stderr."""
    captured = capture.readouterr()
    return mask_durations(captured.out), captured.err


def run_workgraph(directory: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    """Run the `workgraph` executable of the project environment in the directory."""
    return subprocess.run(
        [Path(sys.executable).with_name("workgraph"), *arguments],
        cwd=directory,
        capture_output=True,
        text=True,
        check=False,
    )


def start_workgraph(directory: Path, *arguments: str) -> subprocess.Popen[str]:
    """Start the `workgraph` executable of the project environment in the directory, in the background."""
    return subprocess.Popen(
        [Path(sys.executable).with_name("workgraph"), *arguments],
        cwd=directory,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def install_script(script_path: Path, target_path: Path) -> None:
    """Copy the script to the target path as an executable."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    target_path.write_text(script_path.read_text())
    target_path.chmod(0o755)


def init_repository(directory: Path) -> None:
    """Make the directory a git repository with no commit."""
    subprocess.run(["git", "init", "-q", "-b", "main"], check=True, cwd=directory)


def add_origin(directory: Path, url: str) -> None:
    """Add the remote origin with the URL to the directory's repository."""
    subprocess.run(["git", "remote", "add", "origin", url], check=True, cwd=directory)


def add_linked_worktree(repository: Path, linked_worktree: Path) -> None:
    """Add a linked worktree of the repository at the path."""
    subprocess.run(
        ["git", "worktree", "add", "-q", str(linked_worktree)], check=True, cwd=repository
    )


def stage_paths(directory: Path, *paths: str) -> None:
    """Stage the paths in the directory's repository."""
    subprocess.run(["git", "add", "--", *paths], check=True, cwd=directory)


def commit_index(directory: Path, message: str) -> None:
    """Commit the index of the directory's repository, which may be empty."""
    # The fake home has no git config, so the commit names its author.
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=workgraph",
            "-c",
            "user.email=workgraph@example.com",
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            message,
        ],
        check=True,
        cwd=directory,
    )


def read_repository_head(directory: Path) -> str:
    """Return the SHA of HEAD in the directory's repository."""
    completed_process = subprocess.run(
        ["git", "rev-parse", "HEAD"], check=True, cwd=directory, capture_output=True, text=True
    )
    return completed_process.stdout.strip()


FROZEN_NOW = datetime(2026, 8, 31, 10, 2, 0, tzinfo=UTC)


def write_workflow_text(base_directory: Path, workflow_name: str, workflow_toml: str) -> None:
    """Write a workflow file into .workgraph/workflows under the base directory.

    Only a test of a file that does not parse as TOML writes the text itself.
    """
    directory = base_directory / ".workgraph" / "workflows"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{workflow_name}.toml").write_text(workflow_toml)


PLANNER_DEFINITION = (Path(__file__).parent / "configs" / "agents" / "planner.md").read_text()


def write_agent(base_directory: Path, agent_name: str, definition_text: str) -> None:
    """Write an agent definition into .workgraph/agents under the base directory."""
    directory = base_directory / ".workgraph" / "agents"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{agent_name}.md").write_text(definition_text)


def write_script(base_directory: Path, script_name: str, script_text: str) -> None:
    """Write an executable script file into .workgraph/scripts under the base directory."""
    directory = base_directory / ".workgraph" / "scripts"
    directory.mkdir(parents=True, exist_ok=True)
    script_file = directory / script_name
    script_file.write_text(script_text)
    script_file.chmod(0o755)


def write_user_configuration_text(base_directory: Path, configuration: str | bytes) -> Path:
    """Write the configuration file into .workgraph under the base directory and return its path.

    Only a test of a file that does not parse as TOML writes the text itself.
    """
    path = base_directory / ".workgraph" / "config.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(configuration, str):
        path.write_text(configuration)
    else:
        path.write_bytes(configuration)
    return path


def write_user_configuration(
    base_directory: Path, name: str, overrides: dict[str, object] | None = None
) -> Path:
    """Write the configuration file of tests/configs under the base directory and return its path.

    The overrides follow the rules of write_workflow.
    """
    configuration_document = tomlkit.parse(
        (USER_CONFIGURATION_CONFIGS_DIR / f"{name}.toml").read_text()
    )
    _apply_overrides(configuration_document, overrides or {})
    return write_user_configuration_text(base_directory, configuration_document.as_string())


VALID_MOUNT: dict[str, str] = {"source": "/srv/x", "mode": "ro"}


PODMAN_IMAGE = "docker.io/library/debian:bookworm-slim"

# The destination does not exist on the host, so a command that runs there cannot reach a mount.
READ_WRITE_DESTINATION = "/workgraph-probe-rw"

# The `/usr` mount gives the container its shell, and the tree mount holds a fake harness on PATH.
AGENT_CONTAINER_ACCESS = ["usr", "tree", "harness-home"]

# A variable entry that sets a literal and a variable renamed from the host variable `WG_HOST_SOURCE`.
VARIABLE_ENTRY_WITH_A_LITERAL_AND_A_RENAMED_HOST_VARIABLE: dict[str, object] = {
    "probe-variables": {
        "set": {
            "WG_LITERAL": "literal value",
            "WG_RENAMED": {"source": "WG_HOST_SOURCE"},
        }
    }
}


def set_up_agent_container_mounts(
    harness_name: str, harness_home: Path
) -> dict[str, dict[str, str]]:
    """Create the harness home and return the `[mounts]` table that gives an agent node its container."""
    harness_home.mkdir(parents=True, exist_ok=True)
    return {
        "usr": {"source": "/usr", "mode": "ro"},
        "tree": {"source": "@tree", "mode": "rw"},
        "harness-home": {"source": str(harness_home), "mode": "rw", "home": harness_name},
    }


def build_podman_only_path(tmp_path: Path) -> str:
    """Create a directory that holds only a `podman` script and return it as a PATH value.

    The script runs the real podman with the PATH of the test process.
    """
    podman_path = shutil.which("podman")
    assert podman_path is not None
    podman_only_directory = tmp_path / "podman-only-path"
    podman_only_directory.mkdir()
    write_executable(
        podman_only_directory / "podman",
        f'#!/bin/sh\nPATH={shlex.quote(os.environ["PATH"])} exec {shlex.quote(podman_path)} "$@"\n',
    )
    return str(podman_only_directory)


def write_logging_podman_wrapper(directory: Path, podman_path: str, log_file: Path) -> None:
    """Write a `podman` wrapper in the directory that logs its arguments to the file, then runs podman."""
    directory.mkdir()
    podman_wrapper = directory / "podman"
    podman_wrapper.write_text(
        f'#!/bin/sh\nprintf \'%s\\n\' "$*" >> {log_file}\nexec {podman_path} "$@"\n'
    )
    podman_wrapper.chmod(0o755)


def install_logging_podman_wrapper(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Put a logging `podman` wrapper first on PATH and return the log file of its calls.

    The directory of the wrapper is `tmp_path / "podman-wrapper"`.
    """
    podman_path = shutil.which("podman")
    assert podman_path is not None
    podman_log = tmp_path / "podman.log"
    wrapper_directory = tmp_path / "podman-wrapper"
    write_logging_podman_wrapper(wrapper_directory, podman_path, podman_log)
    monkeypatch.setenv("PATH", f"{wrapper_directory}{os.pathsep}{os.environ['PATH']}")
    return podman_log


def find_logged_hooks_directory(podman_log: Path) -> Path:
    """Return the value after `--hooks-dir` in the logged podman call that holds it."""
    [spawn_arguments] = [
        podman_call.split()
        for podman_call in podman_log.read_text().splitlines()
        if "--hooks-dir" in podman_call.split()
    ]
    return Path(find_flag_value(spawn_arguments, "--hooks-dir"))


def list_run_containers(directory: Path) -> list[str]:
    """List the names of the containers that the runs in the directory created, stopped ones too."""
    completed_process = subprocess.run(
        [
            "podman",
            "ps",
            "-a",
            "--filter",
            f"label=workgraph.directory={os.path.realpath(directory)}",
            "--format",
            "{{.Names}}",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return completed_process.stdout.split()


def inspect_run_container(directory: Path) -> dict[str, Any]:
    """Return the `podman inspect` record of the one container of the directory's runs."""
    (container_name,) = list_run_containers(directory)
    completed_process = subprocess.run(
        ["podman", "inspect", container_name],
        check=True,
        capture_output=True,
        text=True,
    )
    inspections: list[dict[str, Any]] = json.loads(completed_process.stdout)
    (inspection,) = inspections
    return inspection


def start_labelled_container(directory_label: str, *, node_run_name: str | None = None) -> str:
    """Start a container with the directory label and the node run label when given, and return its name."""
    container_name = f"leftover-{secrets.token_hex(8)}"
    node_run_label_argv = (
        [] if node_run_name is None else ["--label", f"workgraph.node-run={node_run_name}"]
    )
    subprocess.run(
        [
            "podman",
            "run",
            "--detach",
            "--rm",
            "--name",
            container_name,
            "--label",
            f"workgraph.directory={directory_label}",
            *node_run_label_argv,
            PODMAN_IMAGE,
            "sleep",
            "60",
        ],
        check=True,
        capture_output=True,
    )
    return container_name


def is_container_running(container_name: str) -> bool:
    """Return whether the container exists and runs."""
    completed_process = subprocess.run(
        ["podman", "container", "inspect", "--format", "{{.State.Running}}", container_name],
        capture_output=True,
        text=True,
    )
    return completed_process.returncode == 0 and completed_process.stdout.strip() == "true"


def install_failing_podman(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failing_subcommand: str
) -> None:
    """Put a podman on PATH that exits 125 for the subcommand and runs the real podman otherwise."""
    podman_path = shutil.which("podman")
    assert podman_path is not None
    script_path = tmp_path / "failing-podman" / "podman"
    script_path.parent.mkdir()
    script_path.write_text(
        "#!/bin/sh\n"
        f'if [ "$1" = {shlex.quote(failing_subcommand)} ]; then exit 125; fi\n'
        f'exec {shlex.quote(podman_path)} "$@"\n'
    )
    script_path.chmod(0o755)
    monkeypatch.setenv("PATH", f"{script_path.parent}{os.pathsep}{os.environ['PATH']}")


def list_env_file_memfd_descriptors() -> set[str]:
    """List the open descriptors of the test process that hold a workgraph env file memfd."""
    descriptors = set()
    for descriptor in os.listdir("/proc/self/fd"):
        try:
            link = os.readlink(f"/proc/self/fd/{descriptor}")
        except FileNotFoundError:
            continue
        if link.startswith("/memfd:workgraph-env-file"):
            descriptors.add(descriptor)
    return descriptors


def parse_environment(env_output: str) -> dict[str, str]:
    """Parse the `NAME=value` lines of an environment listing."""
    return dict(line.split("=", 1) for line in env_output.splitlines())


def poll_until(condition: Callable[[], bool]) -> None:
    """Call the condition every 0.01 s until it returns `True`; `pytest-timeout` ends a stuck poll."""
    while not condition():
        time.sleep(0.01)


def wait_until_process_group_ends(group_id: int) -> None:
    """Poll until no process is left in the group."""

    def is_process_group_gone() -> bool:
        try:
            os.killpg(group_id, 0)
        except ProcessLookupError:
            return True
        return False

    poll_until(is_process_group_gone)


def send_signal_when_every_file_exists(ready_files: list[Path], signal_number: int) -> None:
    """Start a thread that sends the signal to this process once every file exists."""

    def send_signal() -> None:
        poll_until(lambda: all(ready_file.exists() for ready_file in ready_files))
        os.kill(os.getpid(), signal_number)

    threading.Thread(target=send_signal, daemon=True).start()


def remove_agent(base_directory: Path, agent_name: str) -> None:
    """Delete an agent definition from .workgraph/agents under the base directory."""
    (base_directory / ".workgraph" / "agents" / f"{agent_name}.md").unlink()


def map_levels_to_base_directories(
    target_directory: Path, invocation_directory: Path, home: Path
) -> dict[str, Path]:
    """Map the level names target, invocation, and home to their base directories."""
    return {"target": target_directory, "invocation": invocation_directory, "home": home}


def build_missing_agent_definition_message(node_name: str, agent_name: str) -> str:
    """Build the message for an agent node whose definition no directory holds."""
    return (
        f"node '{node_name}': agent definition '{agent_name}' not found in .workgraph/agents "
        "of the target directory, the invocation directory, or the home directory"
    )


def _apply_overrides(document: tomlkit.TOMLDocument, overrides: dict[str, object]) -> None:
    """Set each dotted key path to its value; the key must exist, and a None value deletes it."""
    for key_path, value in overrides.items():
        *table_keys, last_key = key_path.split(".")
        table: Any = document
        for key in table_keys:
            if key not in table:
                raise KeyError(key_path)
            table = table[key]
        if last_key not in table:
            raise KeyError(key_path)
        if value is None:
            del table[last_key]
        else:
            table[last_key] = value


def _build_workflow_document(
    name: str, overrides: dict[str, object] | None
) -> tomlkit.TOMLDocument:
    """Parse the scenario file of tests/configs and apply the overrides."""
    workflow_document = tomlkit.parse((WORKFLOW_CONFIGS_DIR / f"{name}.toml").read_text())
    _apply_overrides(workflow_document, overrides or {})
    return workflow_document


def write_workflow(
    base_directory: Path,
    name: str,
    overrides: dict[str, object] | None = None,
    workflow_name: str | None = None,
) -> None:
    """Write the scenario file with the overrides and a one-line definition per missing agent.

    Each override key is a dotted key path that must exist; a None value deletes the key.
    """
    workflow_document = _build_workflow_document(name, overrides)
    write_workflow_text(base_directory, workflow_name or name, workflow_document.as_string())
    nodes = workflow_document["nodes"]
    # A scenario of an invalid workflow may override the nodes or a node with a scalar.
    for node_definition in nodes.values() if isinstance(nodes, dict) else ():
        agent_name = node_definition.get("agent") if isinstance(node_definition, dict) else None
        agents_directory = base_directory / ".workgraph" / "agents"
        if agent_name and not (agents_directory / f"{agent_name}.md").exists():
            write_agent(base_directory, agent_name, f"You are the {agent_name}.")


def write_and_load_workflow(
    base_directory: Path,
    name: str,
    overrides: dict[str, object] | None = None,
    workflow_name: str | None = None,
) -> WorkflowDefinition:
    """Write the scenario file with the overrides, as write_workflow does, and load it."""
    write_workflow(base_directory, name, overrides, workflow_name)
    return load_workflow(workflow_name or name, base_directory)


def queue_responses(project: Path, *responses: str) -> None:
    """Queue one fake-claude response per upcoming spawn."""
    (project / "responses").write_text("\n".join(responses) + "\n")


def queue_usage_responses(project: Path, *answers: str) -> None:
    """Queue the answers of the Amp usage reads, each answer read twice, with \\n for a newline.

    A settled report needs two equal reads, so one spawn consumes two answers of the same text.
    """
    (project / "usage-responses").write_text(
        "\n".join(answer for answer in answers for _ in (0, 1)) + "\n"
    )


def queue_agent_responses(project: Path, response_key: str, *responses: str) -> None:
    """Queue fake-harness responses under one response file key; parallel spawns need their own.

    The response key is a Claude agent name, the first word of a Codex agent definition or of a
    Pi system prompt, a Codex thread id, or a Pi session id.
    """
    (project / f"responses-{response_key}").write_text("\n".join(responses) + "\n")


def build_outcome_response(
    outcome: str,
    handoff: str | None = None,
    cost: float | None = None,
    session: str | None = None,
) -> str:
    """Build a fake claude result JSON reporting the outcome and an optional handoff, cost, session."""
    structured_output: dict[str, str] = {"outcome": outcome}
    if handoff is not None:
        structured_output["handoff"] = handoff
    result_event: dict[str, object] = {
        "type": "result",
        "is_error": False,
        "structured_output": structured_output,
    }
    if cost is not None:
        result_event["total_cost_usd"] = cost
    if session is not None:
        result_event["session_id"] = session
    return json.dumps(result_event)


def build_codex_event(
    item_type: str, *, event_type: str = "item.completed", **item_fields: object
) -> str:
    """Build a fake codex item event of the item type, carrying the fields."""
    return json.dumps({"type": event_type, "item": {"type": item_type, **item_fields}})


def build_claude_session_event(session_id: object) -> str:
    """Build a fake Claude stream event naming the session."""
    return json.dumps({"type": "system", "session_id": session_id})


def build_permission_denials_event(tool_name: str, **tool_input: Any) -> str:
    """Build a fake Claude result event that denied one call of the tool, carrying the input."""
    denial = {"tool_name": tool_name, "tool_use_id": "toolu_01", "tool_input": tool_input}
    return json.dumps({"type": "result", "permission_denials": [denial]})


def build_codex_thread_event(thread_id: object) -> str:
    """Build a fake codex thread.started event naming the thread."""
    return json.dumps({"type": "thread.started", "thread_id": thread_id})


def build_codex_response(outcome: str, handoff: str | None = None) -> str:
    """Build a fake codex agent message reporting the outcome; strict mode nulls an absent handoff."""
    structured_output = {"outcome": outcome, "handoff": handoff}
    return build_codex_event("agent_message", text=json.dumps(structured_output))


def build_codex_usage(**usage: object) -> str:
    """Build a fake codex turn.completed event carrying the usage."""
    return json.dumps({"type": "turn.completed", "usage": usage})


def build_pi_session_event(session_id: object) -> str:
    """Build a fake Pi session header naming the session."""
    return json.dumps({"type": "session", "id": session_id})


def build_pi_message_end(
    *texts: str,
    cost: object = None,
    stop_reason: str = "stop",
    error_message: str | None = None,
    role: str = "assistant",
) -> str:
    """Build a fake Pi message_end with one text block per text."""
    message: dict[str, object] = {
        "role": role,
        "content": [{"type": "text", "text": text} for text in texts],
        "stopReason": stop_reason,
    }
    if cost is not None:
        message["usage"] = {"cost": {"total": cost}}
    if error_message is not None:
        message["errorMessage"] = error_message
    return json.dumps({"type": "message_end", "message": message})


def build_agent_invocation(**fields: Any) -> AgentInvocation:
    """Build an agent invocation with the shared test defaults, overriding them with the fields.

    The caller passes the model and the effort, which have no shared default.
    """
    defaults: dict[str, Any] = {
        "agent_node_name": "plan",
        "agent_name": "planner",
        "agent_definition": {"description": "Plans the work.", "prompt": "You are the planner."},
        "prompt": "issue #9",
        "outcomes": ["done"],
        "outcome_schema_path": Path("plan#1.schema.json"),
        "agent_directory": Path("plan#1.agent"),
    }
    return AgentInvocation(**{**defaults, **fields})


# The instruction that precedes the outcome schema in what a Pi, Copilot, or Amp spawn receives.
OUTCOME_INSTRUCTION_TEXT = (
    "Your final message is a single JSON object and nothing else. "
    "Write no sentence before or after it, and no explanation outside it. "
    "Do not wrap it in a code fence. Put every explanation in the handoff field. "
    "The object matches this JSON schema: "
)
# What the outcome request of a node run sends on stdin.
OUTCOME_REQUEST_MESSAGE = (
    "workgraph received no outcome from your last run of this node. "
    "Either your last message was not the outcome report, "
    "or the harness stopped background work that still ran after your last message. "
    "Check the state of your work, and complete it when it is not complete. "
    "Wait until all your background work has ended. Then report your outcome."
)
# The outcome schema text that a spawn receives for the outcomes done and again.
TWO_OUTCOMES_SCHEMA_TEXT = (
    '{"type": "object", "properties": {"outcome": {"enum": ["done", "again"]}, '
    '"handoff": {"type": "string", "description": '
    '"Optional free text delivered to the next node of the workflow."}}, '
    '"required": ["outcome"]}'
)
# The start and the end of the time window of a spawn, passed to `read_usage_cost`.
WINDOW_START = datetime(2026, 11, 24, 19, 5, 52, tzinfo=UTC)
WINDOW_END = datetime(2026, 11, 24, 19, 6, 0, tzinfo=UTC)
# The session values that a session reader ignores, by case id.
MALFORMED_SESSIONS: dict[str, Any] = {"null": None, "number": 7, "empty": ""}


def read_row_texts_and_styles(rows: Iterable[Text]) -> list[tuple[str, str]]:
    """Return the text and the style of each rendered row."""
    return [(str(row), str(row.style)) for row in rows]


def build_amp_line(line_type: str, **fields: object) -> str:
    """Build one fake Amp stream line of the type, carrying the fields."""
    return json.dumps({"type": line_type, **fields})


def build_amp_response(outcome: str, handoff: str | None = None, session: str = "T-1") -> str:
    """Build a fake Amp spawn that reports the outcome and an optional handoff in the session."""
    structured_output = {"outcome": outcome}
    if handoff is not None:
        structured_output["handoff"] = handoff
    output_text = json.dumps(structured_output)
    lines = [
        build_amp_line("system", subtype="init", session_id=session),
        build_amp_line(
            "assistant",
            message={"role": "assistant", "content": [{"type": "text", "text": output_text}]},
            session_id=session,
        ),
        build_amp_line(
            "result", subtype="success", is_error=False, result=output_text, session_id=session
        ),
    ]
    return "\t".join(lines)


def build_copilot_response(outcome: str, handoff: str | None = None, nano_aiu: int = 0) -> str:
    """Build a fake Copilot spawn that checkpoints the nano AI units and reports the outcome."""
    structured_output = {"outcome": outcome}
    if handoff is not None:
        structured_output["handoff"] = handoff
    events = [
        {"type": "session.usage_checkpoint", "data": {"totalNanoAiu": nano_aiu}},
        {"type": "assistant.message", "data": {"content": json.dumps(structured_output)}},
        {"type": "result", "sessionId": "copilot-session-1", "exitCode": 0},
    ]
    return "\t".join(json.dumps(event) for event in events)


def build_pi_response(outcome: str, handoff: str | None = None, cost: object = None) -> str:
    """Build a fake Pi assistant message reporting the outcome and an optional handoff, cost."""
    structured_output = {"outcome": outcome}
    if handoff is not None:
        structured_output["handoff"] = handoff
    return build_pi_message_end(json.dumps(structured_output), cost=cost)


HARNESS_DONE_RESPONSES = [
    pytest.param("claude", build_outcome_response("done"), id="claude"),
    pytest.param("codex", build_codex_response("done"), id="codex"),
    pytest.param("pi", build_pi_response("done"), id="pi"),
    pytest.param("copilot", build_copilot_response("done"), id="copilot"),
    pytest.param("amp", build_amp_response("done"), id="amp"),
]


def build_pi_tool_event(tool_name: str, **args: object) -> str:
    """Build a fake Pi tool_execution_start of the tool, carrying the args."""
    return json.dumps({"type": "tool_execution_start", "toolName": tool_name, "args": args})


def build_pi_compaction_event(cost: object) -> str:
    """Build a fake Pi compaction_end whose summary call cost the amount."""
    return json.dumps({"type": "compaction_end", "result": {"usage": {"cost": {"total": cost}}}})


def build_pi_cache_warm_event(cost: object) -> str:
    """Build a fake Pi entry_appended event of a cache warm that cost the amount."""
    entry = {"type": "usage", "kind": "cache_warm", "usage": {"cost": {"total": cost}}}
    return json.dumps({"type": "entry_appended", "entry": entry})


def _read_spawn_records(project: Path, harness_name: str) -> list[tuple[list[str], str]]:
    """Read the argv and the stdin of each fake-harness spawn, in order.

    A record without a stdin section has an empty stdin.
    """
    calls_text = (project / f"{harness_name}-calls.txt").read_bytes().decode()
    records = []
    for call in calls_text.split("\0===\0"):
        if call:
            argv_text, _, stdin = call.partition("\0===stdin\0")
            records.append((argv_text.split("\0"), stdin))
    return records


def read_spawn_argv(project: Path, harness_name: str = "claude") -> list[list[str]]:
    """Read the argv of each fake-harness spawn, in order."""
    return [argv for argv, _ in _read_spawn_records(project, harness_name)]


def read_spawn_prompts(project: Path, harness_name: str = "claude") -> list[str]:
    """Read the stdin of each fake-harness spawn, in the order of `read_spawn_argv`."""
    return [stdin for _, stdin in _read_spawn_records(project, harness_name)]


def find_flag_value(argv: list[str], flag: str) -> str:
    """Return the value following the flag in the argv."""
    return argv[argv.index(flag) + 1]


def find_config_overrides(argv: list[str]) -> list[str]:
    """Return the value following every -c flag in the argv."""
    return [argv[index + 1] for index, argument in enumerate(argv) if argument == "-c"]


def read_project_state(directory: Path = Path()) -> dict[str, object]:
    """Read the run state file of the directory."""
    return dict(json.loads((directory / STATE_FILE).read_text()))


RECORDED_RUN_ID = "20260831T100000Z-observed-0000"
# The suffixes of the node run files that stay in the run state directory.
RUN_STATE_FILE_SUFFIXES = ("schema.json", "agent", "home", "store", "handoff", "instruction")


def build_default_run_records_directory() -> Path:
    """Return the run records directory that a run uses without `run_records_directory`."""
    return Path.home() / ".workgraph" / "run-records"


def create_run_record(
    run_id: str = RECORDED_RUN_ID,
    repository_folder: str = "default",
    run_records_directory: Path | None = None,
) -> Path:
    """Create the run record of the run id in the repository folder and return it."""
    records_directory = run_records_directory or build_default_run_records_directory()
    run_record = records_directory / repository_folder / run_id
    run_record.mkdir(parents=True, exist_ok=True)
    return run_record


def write_run_event(run_record: Path, target_directory: Path) -> None:
    """Write the journal of the run record with the one `run` event of a run in the target directory."""
    run_event = {
        "event": "run",
        "workflow": "implement",
        "input": "#1",
        "start": "check",
        "directory": str(target_directory),
    }
    (run_record / JOURNAL_FILE_NAME).write_text(json.dumps(run_event) + "\n")


def find_run_record(directory: Path = Path()) -> Path:
    """Return the run record that the state of the directory names."""
    return get_run_record(read_project_state(directory))


def list_run_records(run_records_directory: Path | None = None) -> list[Path]:
    """List the run records of every repository folder of the run records directory, sorted."""
    records_directory = run_records_directory or build_default_run_records_directory()
    return sorted(path for path in records_directory.glob("*/*") if path.is_dir())


def read_directory_bytes(directory: Path) -> dict[str, bytes | None]:
    """Read the bytes of every file under the directory by relative path, with None for a directory."""
    return {
        str(path.relative_to(directory)): None if path.is_dir() else path.read_bytes()
        for path in directory.rglob("*")
    }


def read_run_state_and_run_records_bytes(directory: Path = Path()) -> dict[str, bytes | None]:
    """Read the entries of the run state directory and of the run records directory.

    Each key starts with the root of its entry.
    """
    roots = {
        "run-state": directory / RUN_STATE_DIR,
        "run-records": build_default_run_records_directory(),
    }
    return {
        f"{root_name}/{relative_path}": entry_bytes
        for root_name, root in roots.items()
        for relative_path, entry_bytes in read_directory_bytes(root).items()
    }


def read_project_journal(directory: Path = Path()) -> list[dict[str, Any]]:
    """Read the journal events of the run record that the state of the directory names."""
    journal_path = find_run_record(directory) / JOURNAL_FILE_NAME
    return [json.loads(line) for line in journal_path.read_text().splitlines()]


TIME_PATTERN = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00")


def read_journal_events(directory: Path = Path()) -> list[dict[str, object]]:
    """Read the journal events of the directory; check and drop each time stamp."""
    events = read_project_journal(directory)
    for event in events:
        assert TIME_PATTERN.fullmatch(str(event.pop("time")))
    return events


def read_project_journal_events(directory: Path, event_name: str) -> list[dict[str, Any]]:
    """Read the journal events of that name of the run record that the state of the directory names."""
    return [
        journal_event
        for journal_event in read_project_journal(directory)
        if journal_event["event"] == event_name
    ]


def read_node_run_file(node_run_name: str, suffix: str, directory: Path = Path()) -> str:
    """Read a node run file: a run state file from the run state directory, else from the run record."""
    file_directory = (
        directory / RUN_STATE_DIR
        if suffix in RUN_STATE_FILE_SUFFIXES
        else find_run_record(directory)
    )
    return (file_directory / f"{node_run_name}.{suffix}").read_text()


class AtLeastSeconds:
    """Equal to any number of seconds at or above the minimum, since a real run takes a variable time."""

    def __init__(self, minimum: float) -> None:
        self.minimum = minimum

    def __eq__(self, other: object) -> bool:
        return (
            isinstance(other, int | float) and not isinstance(other, bool) and other >= self.minimum
        )

    def __repr__(self) -> str:
        return f"<at least {self.minimum} seconds>"


ANY_SPENT_SECONDS = AtLeastSeconds(0)
COMMAND_END_FIELDS = {
    "handoff": None,
    "map": None,
    "cost": 0,
    "spent_time": ANY_SPENT_SECONDS,
    "spent_cost": 0,
}


def build_stop_event(
    reason: str, node: str, spent_cost: float = 0, **fields: object
) -> dict[str, object]:
    """Build the stop event a run writes: the spent time is any number of seconds."""
    return {
        "event": "stop",
        "reason": reason,
        "node": node,
        "spent_time": ANY_SPENT_SECONDS,
        "spent_cost": spent_cost,
        **fields,
    }


def set_up_cost_run(project: Path, *costs: float | None) -> None:
    """Write the cost workflow and queue one planner or builder response per cost."""
    write_workflow(project, "cost")
    queue_responses(
        project,
        *(
            build_outcome_response("done", f"plan {index}", cost)
            for index, cost in enumerate(costs)
        ),
    )


def build_event(event_name: str, offset_seconds: int, **fields: Any) -> dict[str, Any]:
    """Build one journal event <offset_seconds> seconds after 10:00:00 UTC."""
    event_time = datetime(2026, 8, 31, 10, tzinfo=UTC) + timedelta(seconds=offset_seconds)
    return {"event": event_name, "time": event_time.isoformat(timespec="seconds"), **fields}


def build_start_event(
    node_run_name: str,
    offset_seconds: int,
    handoff: dict[str, str] | None = None,
    *,
    kind: str,
    **fields: Any,
) -> dict[str, Any]:
    """Build a start event; an agent node run passes `harness` in fields."""
    return build_event(
        "start", offset_seconds, node=node_run_name, kind=kind, handoff=handoff, **fields
    )


def build_end_event(node_run_name: str, offset_seconds: int, **fields: Any) -> dict[str, Any]:
    return build_event(
        "end",
        offset_seconds,
        node=node_run_name,
        **{"handoff": None, "target": None, "map": None, **fields},
    )


def build_assistant_event(*blocks: dict[str, Any]) -> str:
    return json.dumps(
        {"type": "assistant", "message": {"role": "assistant", "content": list(blocks)}}
    )


def build_text_block(text: str) -> dict[str, Any]:
    return {"type": "text", "text": text}


def build_tool_use_block(name: str, **fields: Any) -> dict[str, Any]:
    return {"type": "tool_use", "id": "toolu_01", "name": name, "input": fields}


def read_journal_fixture(name: str) -> list[dict[str, Any]]:
    """Read the events of a prepared journal under fixtures/journals."""
    journal_text = (FIXTURES_DIR / "journals" / f"{name}.jsonl").read_text()
    return [json.loads(line) for line in journal_text.splitlines()]


def read_transcript(name: str) -> str:
    """Read a recorded harness stream under fixtures/transcripts."""
    return (FIXTURES_DIR / "transcripts" / f"{name}.jsonl").read_text()


PLAN_STDOUT = read_transcript("plan_claude")


PLAN_TRANSCRIPT = """The handoff names run.py.
Reading it.
▸ Read: src/workgraph/run.py
▸ Bash: uv run pytest -q
▸ Grep: def _journal
▸ WebFetch: https://example.com
▸ Agent: {"description": "Explore", "prompt": "Find the journal writer."}
Done.
"""

PLAN_1_NODE_RUN_OUTPUT = f"""plan#1
started  2026-08-31T12:00:01+02:00
ended    2026-08-31T12:00:31+02:00  30s
cost     $0.42  spent $0.42
session  plan-1

── input ──
issue #5

── stdout ──
{PLAN_TRANSCRIPT}
── stderr ──
(empty)

── permission denials ──
(none)

── outcome ──
done → checks

── handoff ──
Plan.
Two steps.

"""


def render_view_lines(lines: Iterable[Text | str], color: bool = False) -> tuple[str, str]:
    """Return the stdout text and the stderr text that the lines of a view function print.

    With color, the console is a terminal whose color system comes from the environment.
    """
    stdout_buffer = io.StringIO()
    stderr_text = ""
    console = Console(file=stdout_buffer, force_terminal=color)
    for line in lines:
        if isinstance(line, StderrLine):
            stderr_text += line
        elif isinstance(line, str):
            stdout_buffer.write(line)
        else:
            console.print(line, soft_wrap=True)
    return stdout_buffer.getvalue(), stderr_text


def find_event_index(events: list[dict[str, Any]], node_run_name: str, event_name: str) -> int:
    """Return the index of the node run's event of that name."""
    return next(
        index
        for index, event in enumerate(events)
        if event.get("node") == node_run_name and event["event"] == event_name
    )


def find_event(project: Path, node_run_name: str, event_name: str) -> dict[str, Any]:
    """Return the node run's event of that name in the project's journal."""
    journal = read_project_journal(project)
    return journal[find_event_index(journal, node_run_name, event_name)]


def write_record(
    base_directory: Path,
    events: list[dict[str, Any]],
    map_node_names: set[str],
    output_files: dict[str, str] | None = None,
    run_id: str = RECORDED_RUN_ID,
) -> Path:
    """Write the journal, the given output files, and an empty file per other stream.

    The files go to the run record of the run id, and the state of the base directory names it.
    A map node run has no output files. The state is at the start node of the run event.
    """
    run_record = create_run_record(run_id)
    (run_record / JOURNAL_FILE_NAME).write_text(
        "".join(json.dumps(journal_event) + "\n" for journal_event in events)
    )
    for journal_event in events:
        node_name = str(journal_event.get("node", "")).partition("#")[0]
        if journal_event["event"] == "start" and node_name not in map_node_names:
            for stream in ("stdout", "stderr"):
                (run_record / f"{journal_event['node']}.{stream}").touch()
    for file_name, content in {"plan#1.stdout": PLAN_STDOUT, **(output_files or {})}.items():
        (run_record / file_name).write_bytes(content.encode())
    run_event = events[0]
    (base_directory / RUN_STATE_DIR).mkdir(parents=True, exist_ok=True)
    (base_directory / STATE_FILE).write_text(
        json.dumps(
            {
                "workflow": run_event["workflow"],
                "node": run_event["start"],
                "run_record": str(run_record),
            }
        )
    )
    return run_record


def write_workflow_copy(run_record: Path, scenario_name: str) -> None:
    """Copy the scenario file of tests/configs to workflow.toml in the run record, as `run` does."""
    shutil.copyfile(WORKFLOW_CONFIGS_DIR / f"{scenario_name}.toml", run_record / "workflow.toml")


# A loop through plan and checks, a LIMIT diversion into the ship gate, which parks, a reject
# with a cost grant, one more loop, an accept, then END.
ENDED_EVENTS = read_journal_fixture("observed_ended")
PARKED_EVENTS = ENDED_EVENTS[:13]
PLAN_2_ENDED_EVENTS = PARKED_EVENTS[:11]
LIMITED_EVENTS = PARKED_EVENTS[:12]
# The escalation stop at checks, after PLAN_2_ENDED_EVENTS.
ESCALATION_STOP_EVENT = build_event(
    "stop",
    100,
    reason="escalation",
    node="checks",
    spent_time=99,
    spent_cost=1.0213,
    message="node 'checks' reached its visit limit of 2 and has no LIMIT transition",
)
# The budget stop at ship, after LIMITED_EVENTS.
BUDGET_STOP_EVENT = build_event(
    "stop",
    100,
    reason="budget",
    node="ship",
    spent_time=99,
    spent_cost=1.0213,
    message="node 'ship': cost limit of 1 USD reached",
)


JOURNAL_ENDED_OUTPUT = """2026-08-31T12:00:00+02:00  run: observed "issue #5"
2026-08-31T12:00:01+02:00  plan#1: started
2026-08-31T12:00:31+02:00  plan#1: done → checks  30s  $0.42
2026-08-31T12:00:31+02:00  checks#1: started
2026-08-31T12:00:31+02:00  checks/lint#1: started
2026-08-31T12:00:31+02:00  checks/test#1: started
2026-08-31T12:00:33+02:00  checks/lint#1: pass  2s
2026-08-31T12:01:31+02:00  checks/test#1: failure: node 'test': agent reported an error  1m00s
2026-08-31T12:01:31+02:00  checks#1: fail → plan  1m00s
2026-08-31T12:01:31+02:00  plan#2: started
2026-08-31T12:01:40+02:00  plan#2: done → checks  9s  $0.10
2026-08-31T12:01:40+02:00  checks: LIMIT → ship
2026-08-31T12:01:40+02:00  parked at ship: Ship it? · spent 1m39s · $1.02
2026-08-31T12:03:20+02:00  ship: reject  +$1.00
2026-08-31T12:03:20+02:00  plan#3: started
2026-08-31T12:03:50+02:00  plan#3: done → checks  30s  $0.50
2026-08-31T12:03:50+02:00  checks#2: started
2026-08-31T12:03:50+02:00  checks/lint#2: started
2026-08-31T12:03:50+02:00  checks/test#2: started
2026-08-31T12:03:51+02:00  checks/lint#2: pass  1s
2026-08-31T13:03:50+02:00  checks/test#2: pass  1h00m  $0.75
2026-08-31T13:03:50+02:00  checks#2: pass → ship  1h00m
2026-08-31T13:03:50+02:00  parked at ship: Ship it? · spent 1h02m · $2.27
2026-08-31T13:06:40+02:00  ship: accept
2026-08-31T13:06:40+02:00  pr#1: started
2026-08-31T13:06:50+02:00  pr#1: done → END  10s  $0.20
2026-08-31T13:06:50+02:00  END · spent 1h02m · $2.47
"""


GRAPH_ENDED_OUTPUT = """◇ plan#1    30s  $0.42
│ done
✗ checks#1  1m00s ─────┬ ✓ lint#1  2s  pass
│ fail                 └ ✗ test#1  1m00s  $0.50  failure
◇ plan#2    9s  $0.10
│ done
┆ checks → LIMIT
⬡ ship      1m40s
│ reject
◇ plan#3    30s  $0.50
│ done
✓ checks#2  1h00m ─────┬ ✓ lint#2  1s  pass
│ pass                 └ ◇ test#2  1h00m  $0.75  pass
⬡ ship      2m50s
│ accept
◇ pr#1      10s  $0.20
│ done
END

run: observed "issue #5" · spent 1h02m · $2.47 · END
"""


def write_state(project: Path, **state: Any) -> None:
    """Replace the state of the project; the new state keeps the run record of the old one."""
    state_path = project / STATE_FILE
    previous_state = json.loads(state_path.read_text()) if state_path.exists() else {}
    kept_state = (
        {"run_record": previous_state["run_record"]} if "run_record" in previous_state else {}
    )
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps({"workflow": "observed", **kept_state, **state}))


def write_previous_run(
    directory: Path,
    workflow_name: str,
    node_name: str,
    stop_reason: str | None = None,
    **state_fields: Any,
) -> Path:
    """Write the run record and the state of an earlier run at the node, and return the run record.

    The run stopped for the stop reason, or holds no stop without one.
    """
    events = [build_event("run", 0, workflow=workflow_name, input="input", start=node_name)]
    stopped_field = {}
    if stop_reason is not None:
        events.append(
            build_event("stop", 1, reason=stop_reason, node=node_name, spent_time=0, spent_cost=0)
        )
        stopped_field = {"stopped": stop_reason}
    run_record = write_record(directory, events, set())
    write_state(
        directory,
        **{
            "workflow": workflow_name,
            "input": "input",
            "node": node_name,
            "visits": {node_name: 1},
            **stopped_field,
            **state_fields,
        },
    )
    return run_record


FAILED_EVENTS = read_journal_fixture("observed_failed")
# checks#2 in progress: lint#2 has ended, test#2 is running.
IN_PROGRESS_EVENTS = read_journal_fixture("observed_in_progress")
# The run stopped as interrupted at checks, with the spent amounts of its stop event.
INTERRUPTED_STOP_EVENT = build_event(
    "stop",
    160,
    reason="interrupted",
    node="checks",
    spent_time=159,
    spent_cost=1.5,
    message="node 'checks': interrupted",
)
INTERRUPTED_EVENTS = [*IN_PROGRESS_EVENTS, INTERRUPTED_STOP_EVENT]
# The plan#2 node run resumed the session of plan#1 and ended with it.
RESUMED_EVENTS = read_journal_fixture("observed_resumed")
# The plan#2 node run resumed a session no end event carries.
UNMATCHED_SESSION_EVENTS = read_journal_fixture("observed_unmatched_session")
# The plan#2 node run resumed the session of plan#1, then fell back to a fresh spawn.
FALLBACK_EVENTS = read_journal_fixture("observed_fallback")
# The run in progress at plan#2, which resumed the session of plan#1.
RESUMED_EVENTS_AT_PLAN_2 = RESUMED_EVENTS[:10]
# The fallback of plan#2 to a fresh spawn, after RESUMED_EVENTS_AT_PLAN_2.
FALLBACK_EVENT = build_event("fallback", 95, node="plan#2", error="boom")
# The plan#1 node run made an outcome request, and the plan#2 node run resumed its session.
OUTCOME_REQUEST_EVENTS = read_journal_fixture("observed_outcome_request")
# The plan#2 node run resumed the session of plan#1, fell back, then made an outcome request.
PLAN_2_FELL_BACK_AND_REQUESTED_OUTCOME_EVENTS = read_journal_fixture(
    "observed_plan_2_fell_back_and_requested_outcome"
)
# The run through checks#2, which passes into END.
TEST_2_ENDED_EVENTS = read_journal_fixture("observed_checks_2_ended")


def append_events(project: Path, *events: dict[str, Any]) -> None:
    """Append events to the journal of the project's run record, one write per line as the run does."""
    with (find_run_record(project) / JOURNAL_FILE_NAME).open("a") as journal_file:
        for journal_event in events:
            journal_file.write(json.dumps(journal_event) + "\n")


def append_output(
    project: Path, output_name: str, output_text: str, *events: dict[str, Any]
) -> None:
    """Append text to a node run output file of the run record, then the events to the journal."""
    with (find_run_record(project) / output_name).open("a") as output_file:
        output_file.write(output_text)
    append_events(project, *events)


class PseudoTerminal:
    """A pseudo-terminal whose output a test can read during and after a run of main."""

    def __init__(self) -> None:
        self.parent_fd, self.child_fd = pty.openpty()
        os.set_blocking(self.parent_fd, False)
        self._received_bytes = b""

    def read_output(self) -> str:
        """Return all the output that the pseudo-terminal has received so far."""
        with contextlib.suppress(OSError):
            while chunk := os.read(self.parent_fd, 65536):
                self._received_bytes += chunk
        return self._received_bytes.decode()


def run_on_pty(argv: list[str], pseudo_terminal: PseudoTerminal | None = None) -> tuple[int, str]:
    """Run main with stdout on a pseudo-terminal; return the exit code and the terminal output."""
    pseudo_terminal = pseudo_terminal or PseudoTerminal()
    with os.fdopen(pseudo_terminal.child_fd, "w") as stdout, contextlib.redirect_stdout(stdout):
        exit_code = main(argv)
    terminal_output = pseudo_terminal.read_output()
    os.close(pseudo_terminal.parent_fd)
    return exit_code, terminal_output


# One token of terminal output: a cursor up, an erase of the line, a sequence that changes no text
# (a style, or the hiding or showing of the cursor), any other escape sequence, or one character.
_TERMINAL_TOKEN_PATTERN = re.compile(
    r"\x1b\[(?P<cursor_up_count>\d+)A"
    r"|(?P<line_erase>\x1b\[2K)"
    r"|(?P<ignored_sequence>\x1b\[[0-9;]*m|\x1b\[\?25[lh])"
    r"|(?P<other_token>\x1b\[[0-9;?]*[A-Za-z]|.)",
    re.DOTALL,
)


def replay_terminal_lines(terminal_output: str, terminal_height: int) -> list[str]:
    """Return the lines of the scrollback and the screen after the output, without trailing empty lines.

    The screen is the last `terminal_height` lines. An escape sequence that the replay neither
    applies nor ignores fails an assertion.
    """
    terminal_lines = [""]
    cursor_line = cursor_column = 0
    for token in _TERMINAL_TOKEN_PATTERN.finditer(terminal_output):
        other_token = token["other_token"]
        if token["cursor_up_count"]:
            screen_top_line = max(len(terminal_lines) - terminal_height, 0)
            cursor_line = max(cursor_line - int(token["cursor_up_count"]), screen_top_line)
        elif token["line_erase"]:
            terminal_lines[cursor_line] = ""
        elif other_token == "\r":
            cursor_column = 0
        elif other_token == "\n":
            cursor_line += 1
            if cursor_line == len(terminal_lines):
                terminal_lines.append("")
        elif other_token:
            assert other_token.isprintable(), f"unknown terminal sequence {other_token!r}"
            old_line = terminal_lines[cursor_line].ljust(cursor_column)
            new_line = old_line[:cursor_column] + other_token + old_line[cursor_column + 1 :]
            terminal_lines[cursor_line] = new_line
            cursor_column += 1
    while terminal_lines and not terminal_lines[-1]:
        terminal_lines.pop()
    return terminal_lines


# checks#2 in progress: lint#2 and test#2 are running.
AT_CHECKS_2_EVENTS = IN_PROGRESS_EVENTS[:-1]
# The graph of AT_CHECKS_2_EVENTS under frozen_clock, without a workflow copy.
GRAPH_AT_CHECKS_2_OUTPUT = """◇ plan#1    30s  $0.42
│ done
✗ checks#1  1m00s ─────┬ ✓ lint#1  2s  pass
│ fail                 └ ✗ test#1  1m00s  $0.50  failure
◇ plan#2    9s  $0.10
│ done
◆ checks#2  20s… ──────┬ ◆ lint#2  20s…
                       └ ◆ test#2  20s…

run: observed "issue #5" · spent 1m59s · $1.02 · running checks#2 20s…
"""


CHECKS_2_ENDED_EVENTS = [
    IN_PROGRESS_EVENTS[-1],
    build_end_event("test#2", 102, outcome="pass", map="checks", cost=0.75),
    build_end_event(
        "checks#2", 102, outcome="pass", target="END", cost=0.75, spent_time=101, spent_cost=1.7713
    ),
    build_event("stop", 102, reason="end", node="checks", spent_time=101, spent_cost=1.7713),
]
# The graph of AT_CHECKS_2_EVENTS and CHECKS_2_ENDED_EVENTS, without a workflow copy.
GRAPH_CHECKS_2_ENDED_OUTPUT = """◇ plan#1    30s  $0.42
│ done
✗ checks#1  1m00s ─────┬ ✓ lint#1  2s  pass
│ fail                 └ ✗ test#1  1m00s  $0.50  failure
◇ plan#2    9s  $0.10
│ done
✓ checks#2  2s ────────┬ ✓ lint#2  1s  pass
│ pass                 └ ◇ test#2  2s  $0.75  pass
END

run: observed "issue #5" · spent 1m41s · $1.77 · END
"""
# The four sleeps of a follow that redraw the graph between two reads of the journal.
REDRAWS_WITHOUT_A_READ = [lambda: None] * 4


# checks#2 starts at 100 s and an interrupt cuts it at 105 s; a resume starts checks#3 at 110 s.
CHECKS_2_CUT_EVENTS = [
    *PLAN_2_ENDED_EVENTS,
    build_start_event("checks#2", 100, kind="map"),
    build_start_event("lint#2", 100, kind="command", map="checks"),
    build_start_event("test#2", 100, kind="agent", harness="claude", map="checks"),
    build_end_event("lint#2", 101, outcome="pass", map="checks", cost=0),
    build_event(
        "stop",
        105,
        reason="interrupted",
        node="checks",
        spent_time=104,
        spent_cost=1.0213,
        message="node 'checks': interrupted",
    ),
    build_event("resume", 110),
    build_start_event("checks#3", 110, kind="map"),
    build_start_event("lint#3", 110, kind="command", map="checks"),
    build_start_event("test#3", 110, kind="agent", harness="claude", map="checks"),
]
# The same record without the stop: the resume cuts checks#2.
CHECKS_2_CUT_BY_RESUME_EVENTS = [event for event in CHECKS_2_CUT_EVENTS if event["event"] != "stop"]


# Follows ENDED_EVENTS[:-2]: the run was interrupted during pr#1, then resumed.
INTERRUPTED_PR_RESUMED_EVENTS = [
    build_event("resume", 4020),
    build_start_event("pr#2", 4020, kind="agent", harness="claude"),
    build_end_event(
        "pr#2", 4030, outcome="done", target="END", cost=0.2, spent_time=3739, spent_cost=2.4713
    ),
    build_event("stop", 4030, reason="end", node="pr", spent_time=3739, spent_cost=2.4713),
]


# checks#1 fans out to review and lint; review reports stale, which routes to ESCALATE.
FAN_ESCALATION_EVENTS = [
    build_event("run", 0, workflow="escalating_fan", input="issue #9", start="checks"),
    build_start_event("checks#1", 1, kind="map"),
    build_start_event("review#1", 1, kind="agent", harness="claude", map="checks"),
    build_start_event("lint#1", 1, kind="command", map="checks"),
    build_end_event("lint#1", 3, outcome="pass", map="checks", cost=0.0),
    build_end_event(
        "review#1",
        31,
        outcome="stale",
        handoff="Spec changed.",
        target="ESCALATE",
        map="checks",
        cost=0.42,
    ),
    build_end_event(
        "checks#1",
        31,
        escalation="review",
        handoff="review: stale\nSpec changed.\n\nlint: pass",
        cost=0.42,
        spent_time=30.0,
        spent_cost=0.42,
    ),
    build_event(
        "stop",
        31,
        reason="escalation",
        node="review",
        spent_time=30.0,
        spent_cost=0.42,
        message="Spec changed.",
    ),
]


# plan#1 ends with an agent outcome named failure, which routes back to plan; plan#2 fails.
FAILURE_OUTCOME_EVENTS = [
    build_event("run", 0, workflow="observed", input="issue #5", start="plan"),
    build_start_event("plan#1", 1, kind="agent", harness="claude"),
    build_end_event(
        "plan#1",
        31,
        outcome="failure",
        target="plan",
        cost=0.42,
        spent_time=30,
        spent_cost=0.42,
    ),
    build_start_event("plan#2", 31, kind="agent", harness="claude"),
    build_end_event(
        "plan#2",
        61,
        failure="node 'plan': agent exited with code 1",
        cost=0.1,
        spent_time=60,
        spent_cost=0.52,
    ),
    build_event(
        "stop",
        61,
        reason="failure",
        node="plan",
        spent_time=60,
        spent_cost=0.52,
        message="node 'plan': agent exited with code 1",
    ),
]


def write_rework_project(project: Path) -> None:
    """Write the workflow whose single agent node loops back into itself."""
    write_workflow(project, "rework")
    write_agent(project, "planner", PLANNER_DEFINITION)


FALLBACK_RESPONSES = (
    build_outcome_response("rework", handoff="Again.", cost=0.2, session="plan-1"),
    "\t".join(
        [
            build_outcome_response("done", cost=0.45, session="plan-1"),
            "SLEEP0.4",
            "EXIT1",
        ]
    ),
    build_outcome_response("done", cost=0.5, session="plan-2"),
)

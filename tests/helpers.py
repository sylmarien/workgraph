"""Shared run records, builders, and helpers of the test suites."""

import json
import os
import re
import shutil
import subprocess
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import tomlkit

from workgraph.cli import main
from workgraph.run import JOURNAL_FILE, RUN_DIR, STATE_FILE

RunLockHolder = Callable[[Path], Callable[[], None]]

FIXTURES_DIR = Path(__file__).parent / "fixtures"
WORKFLOW_CONFIGS_DIR = Path(__file__).parent / "configs" / "workflows"
TMUX_EXECUTABLE: str = shutil.which("tmux") or "tmux"
USER_CONFIGURATION_CONFIGS_DIR = Path(__file__).parent / "configs" / "user_configurations"
# The paths of the fake executables and their records, which `reset-tree` must keep.
BUNDLED_PROJECT_GITIGNORE = "/bin/\n/responses*\n/uv-exits\n/*-calls.txt\n/gh-api/\n"
# What a command prints on stderr for an empty state file in the working directory.
EMPTY_STATE_ERROR = (
    "malformed run state at .workgraph/run/state.json: Expecting value: line 1 column 1 (char 0)\n"
)

DURATION_PATTERN = re.compile(r"\b\d+( ?s)\b")


def mask_durations(output: str) -> str:
    """Replace the count of every duration with N, since a real run takes a variable time."""
    return DURATION_PATTERN.sub(r"N\1", output)


def install_script(script_path: Path, target_path: Path) -> None:
    """Copy the script to the target path as an executable."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    target_path.write_text(script_path.read_text())
    target_path.chmod(0o755)


def init_repository(directory: Path) -> None:
    """Make the directory a git repository with no commit."""
    subprocess.run(["git", "init", "-q", "-b", "main"], check=True, cwd=directory)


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
    """Write a script into .workgraph/scripts under the base directory."""
    directory = base_directory / ".workgraph" / "scripts"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{script_name}.py").write_text(script_text)


def write_user_configuration_text(home: Path, configuration: str | bytes) -> Path:
    """Write the user configuration file under the home directory and return its path.

    Only a test of a file that does not parse as TOML writes the text itself.
    """
    path = home / ".workgraph" / "config.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(configuration, str):
        path.write_text(configuration)
    else:
        path.write_bytes(configuration)
    return path


def write_user_configuration(
    home: Path, name: str, overrides: dict[str, object] | None = None
) -> Path:
    """Write the user configuration file of tests/configs with the overrides and return its path.

    The overrides follow the rules of write_workflow.
    """
    configuration_document = tomlkit.parse(
        (USER_CONFIGURATION_CONFIGS_DIR / f"{name}.toml").read_text()
    )
    _apply_overrides(configuration_document, overrides or {})
    return write_user_configuration_text(home, configuration_document.as_string())


PODMAN_IMAGE = "docker.io/library/debian:bookworm-slim"

# The `/usr` mount gives the container its shell, and the tree mount holds a fake harness on PATH.
AGENT_CONTAINER_ACCESS = ["usr", "tree", "harness-home"]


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


def parse_environment(env_output: str) -> dict[str, str]:
    """Parse the `NAME=value` lines of an environment listing."""
    return dict(line.split("=", 1) for line in env_output.splitlines())


def run_claude_agent_and_read_container_environment(
    project: Path,
    home: Path,
    capsys: pytest.CaptureFixture[str],
    mounts: dict[str, dict[str, str]],
    networks: dict[str, object],
    access: list[str],
    configuration_overrides: dict[str, object] | None = None,
) -> dict[str, str]:
    """Run the `agents` workflow with the mounts, the network rules, and the access.

    The configuration overrides apply to the user configuration file after the mounts and the
    network rules. Assert that the Claude agent node `plan` ends at END, and return the
    environment of its container.
    """
    # The script exits 1 on the host, which has no `/run/.containerenv`. It reads the initial
    # environment of its shell, since `env` also shows the `PWD` that the shell exports.
    harness_script = (
        "test -e /run/.containerenv || exit 1; "
        "tr '\\0' '\\n' < /proc/$$/environ > env.txt; "
        'exec claude "$@"'
    )
    write_user_configuration(
        home,
        "podman_harnesses",
        {
            "harnesses": {"claude": ["sh", "-c", harness_script, "sh"]},
            "mounts": mounts,
            "networks": networks,
            **(configuration_overrides or {}),
        },
    )
    write_workflow(project, "agents", {"defaults.access": access})
    queue_responses(project, build_outcome_response("done"))
    assert main(["run", "agents", "issue #9"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "plan: done\nEND · spent Ns\n"
    assert captured.err == ""
    assert read_project_output("plan#1", "stderr") == ""
    end_event = find_event(project, "plan#1", "end")
    assert end_event["outcome"] == "done"
    assert end_event["target"] == "END"
    assert end_event["handoff"] is None
    assert read_spawn_prompts(project) == ["issue #9"]
    return parse_environment((project / "env.txt").read_text())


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


def remove_agent(base_directory: Path, agent_name: str) -> None:
    """Delete an agent definition from .workgraph/agents under the base directory."""
    (base_directory / ".workgraph" / "agents" / f"{agent_name}.md").unlink()


def build_missing_agent_definition_message(node_name: str, agent_name: str) -> str:
    """Build the message for an agent node whose definition no directory holds."""
    return (
        f"node '{node_name}': agent definition '{agent_name}' not found in .workgraph/agents "
        "of the invocation directory or the home directory, nor among the bundled agents"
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


def write_workflow(
    base_directory: Path,
    name: str,
    overrides: dict[str, object] | None = None,
    workflow_name: str | None = None,
) -> None:
    """Write the scenario file with the overrides and a one-line definition per missing agent.

    Each override key is a dotted key path that must exist; a None value deletes the key.
    """
    workflow_document = tomlkit.parse((WORKFLOW_CONFIGS_DIR / f"{name}.toml").read_text())
    _apply_overrides(workflow_document, overrides or {})
    write_workflow_text(base_directory, workflow_name or name, workflow_document.as_string())
    nodes = workflow_document["nodes"]
    # A scenario of an invalid workflow may override the nodes or a node with a scalar.
    for node_definition in nodes.values() if isinstance(nodes, dict) else ():
        agent_name = node_definition.get("agent") if isinstance(node_definition, dict) else None
        agents_directory = base_directory / ".workgraph" / "agents"
        if agent_name and not (agents_directory / f"{agent_name}.md").exists():
            write_agent(base_directory, agent_name, f"You are the {agent_name}.")


def queue_responses(project: Path, *responses: str) -> None:
    """Queue one fake-claude response per upcoming spawn."""
    (project / "responses").write_text("\n".join(responses) + "\n")


def queue_agent_responses(project: Path, response_key: str, *responses: str) -> None:
    """Queue fake-harness responses under one response file key; parallel spawns need their own.

    The response key is a Claude agent name, the first word of a Codex agent definition or of a
    Pi system prompt, a Codex thread id, or a Pi session id.
    """
    (project / f"responses-{response_key}").write_text("\n".join(responses) + "\n")


def queue_tmux_answers(project: Path, subcommand: str, *answers: str) -> None:
    """Queue one shell line per upcoming call of the tmux subcommand; the fake tmux runs it in place of tmux."""
    (project / f"tmux-answers-{subcommand}").write_text("\n".join(answers) + "\n")


def run_private_tmux(*tmux_arguments: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    """Run the real tmux against the default server of TMUX_TMPDIR and capture its text output."""
    environment = {name: value for name, value in os.environ.items() if name != "TMUX"}
    return subprocess.run(
        [TMUX_EXECUTABLE, *tmux_arguments],
        check=check,
        capture_output=True,
        text=True,
        env=environment,
    )


def list_workgraph_panes(format_text: str) -> str:
    """List the panes of the tmux session workgraph in the format; empty while the session is absent."""
    return run_private_tmux(
        "list-panes", "-s", "-t", "=workgraph", "-F", format_text, check=False
    ).stdout


def wait_until(condition: Callable[[], bool]) -> None:
    """Poll the condition every 0.01 s until it holds; pytest-timeout bounds the wait."""
    while not condition():
        time.sleep(0.01)


def wait_until_process_group_ends(group_id: int) -> None:
    """Poll until no process is left in the group; init reaps a killed descendant asynchronously."""
    while True:
        try:
            os.killpg(group_id, 0)
        except ProcessLookupError:
            return
        time.sleep(0.01)


def queue_uv_exits(project: Path, *exit_codes: int) -> None:
    """Queue the exit codes of the fake uv calls, one per call."""
    (project / "uv-exits").write_text("".join(f"{exit_code}\n" for exit_code in exit_codes))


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


def build_codex_event(item_type: str, **item_fields: object) -> str:
    """Build a fake codex completed item event of the type, carrying the fields."""
    return json.dumps({"type": "item.completed", "item": {"type": item_type, **item_fields}})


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


def build_pi_response(outcome: str, handoff: str | None = None, cost: object = None) -> str:
    """Build a fake Pi assistant message reporting the outcome and an optional handoff, cost."""
    structured_output = {"outcome": outcome}
    if handoff is not None:
        structured_output["handoff"] = handoff
    return build_pi_message_end(json.dumps(structured_output), cost=cost)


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


# Every Claude flag a fresh and a resumed spawn of the same agent node carry with the same value.
SHARED_CLAUDE_FLAGS = (
    "--output-format",
    "--json-schema",
    "--agents",
    "--agent",
    "--permission-mode",
    "--disallowedTools",
    "--model",
    "--effort",
    "--allowedTools",
    "--settings",
)


def read_project_state(directory: Path = Path()) -> dict[str, object]:
    """Read the run state file of the directory."""
    return dict(json.loads((directory / STATE_FILE).read_text()))


def read_project_journal(directory: Path = Path()) -> list[dict[str, Any]]:
    """Read the journal events of the directory."""
    return [json.loads(line) for line in (directory / JOURNAL_FILE).read_text().splitlines()]


def read_record_bytes(directory: Path = Path()) -> dict[str, bytes]:
    """Read the bytes of every file of the directory's run record, by file name."""
    return {path.name: path.read_bytes() for path in (directory / RUN_DIR).iterdir()}


def read_project_output(node_run_name: str, stream: str, directory: Path = Path()) -> str:
    """Read the output file of the node run's stream in the directory."""
    return (directory / RUN_DIR / f"{node_run_name}.{stream}").read_text()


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


PLAN_HANDOFF = "Plan.\nTwo steps."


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
) -> None:
    """Write the journal, the given output files, and an empty file per other stream.

    A map node run has no output files.
    """
    run_dir = base_directory / RUN_DIR
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "journal.jsonl").write_text(
        "".join(json.dumps(journal_event) + "\n" for journal_event in events)
    )
    for journal_event in events:
        node_name = str(journal_event.get("node", "")).partition("#")[0]
        if journal_event["event"] == "start" and node_name not in map_node_names:
            for stream in ("stdout", "stderr"):
                (run_dir / f"{journal_event['node']}.{stream}").touch()
    for file_name, content in {"plan#1.stdout": PLAN_STDOUT, **(output_files or {})}.items():
        (run_dir / file_name).write_bytes(content.encode())


# A loop through plan and checks, a LIMIT diversion into the ship gate, which parks, a reject
# with a cost grant, one more loop, an accept, then END.
ENDED_EVENTS = read_journal_fixture("observed_ended")
PARKED_EVENTS = ENDED_EVENTS[:13]
PLAN_1_STARTED_EVENTS = PARKED_EVENTS[:2]
AT_PLAN_2_EVENTS = PARKED_EVENTS[:10]
PLAN_2_ENDED_EVENTS = PARKED_EVENTS[:11]
LIMITED_EVENTS = PARKED_EVENTS[:12]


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


def write_state(project: Path, **state: Any) -> None:
    (project / STATE_FILE).write_text(json.dumps({"workflow": "observed", **state}))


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


FALLBACK_WITH_NODES_LINES = """[plan#2] Resuming.
[plan#2 stderr] resumed warn
[workgraph#] 2026-08-31T12:01:35+02:00  plan#2: FALLBACK → fresh spawn  boom
[plan#2] Starting over.
[workgraph#] 2026-08-31T12:01:40+02:00  plan#2: done → checks  9s  $0.10
"""


def append_events(project: Path, *events: dict[str, Any]) -> None:
    """Append events to the journal, one write per line as the run does."""
    with (project / JOURNAL_FILE).open("a") as journal_file:
        for journal_event in events:
            journal_file.write(json.dumps(journal_event) + "\n")


# checks#2 in progress: lint#2 and test#2 are running.
AT_CHECKS_2_EVENTS = IN_PROGRESS_EVENTS[:-1]


CHECKS_2_ENDED_EVENTS = [
    IN_PROGRESS_EVENTS[-1],
    build_end_event("test#2", 102, outcome="pass", map="checks", cost=0.75),
    build_end_event(
        "checks#2", 102, outcome="pass", target="END", cost=0.75, spent_time=101, spent_cost=1.7713
    ),
    build_event("stop", 102, reason="end", node="checks", spent_time=101, spent_cost=1.7713),
]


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

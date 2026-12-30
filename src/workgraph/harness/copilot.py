"""The GitHub Copilot CLI harness: argv, result reading, and transcript rendering."""

import json
import textwrap
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

from rich.text import Text

from workgraph.harness.harness import (
    BACKGROUND_WAIT_LIMIT_SECONDS,
    OUTCOME_INSTRUCTION,
    AgentInvocation,
    FileArgument,
    InteractiveInvocation,
    NodeFailure,
    iter_jsonl_events,
    read_last_value,
    read_narration,
    split_lines,
    summarize_tool_input,
    zero_invalid_cost,
)

HOME_VARIABLE = "COPILOT_HOME"
DEFAULT_HOME = "~/.copilot"
SPAWN_VARIABLES = {"COPILOT_TASK_WAIT_TIMEOUT_SECONDS": str(BACKGROUND_WAIT_LIMIT_SECONDS)}
# The usage checkpoint counts nano AI units; 1 AI credit is 10^9 of them and 1 credit is 0.01 USD.
_NANO_AIU_PER_USD = 1e11


def _write_agent_file(
    agent_directory: Path, agent_name: str, agent_definition: dict[str, str], instructions: str
) -> None:
    """Write the agent file that `--agent` loads from the agent directory.

    The file holds the front matter and the instructions. It carries no tool list. The
    argument lists of the workflow alone decide the tools of a Copilot node run.
    """
    agents_directory = agent_directory / ".github" / "agents"
    description = agent_definition.get("description") or agent_name
    agents_directory.mkdir(parents=True, exist_ok=True)
    (agents_directory / f"{agent_name}.agent.md").write_text(
        f"---\nname: {json.dumps(agent_name)}\ndescription: {json.dumps(description)}\n---\n"
        f"{instructions}\n"
    )


@contextmanager
def build_argv(invocation: AgentInvocation) -> Iterator[list[str]]:
    """Yield the argv that runs the agent through the Copilot CLI.

    The argv holds the arguments of workgraph, then `--resume` on a resumed spawn, then the items
    of the argument list of the spawn. The prompt arrives on stdin and the argv holds no `-p`.
    """
    try:
        _write_agent_file(
            invocation.agent_directory,
            invocation.agent_name,
            invocation.agent_definition,
            f"{invocation.agent_definition['prompt']}\n\n"
            f"{OUTCOME_INSTRUCTION}{json.dumps(invocation.outcome_schema)}",
        )
    except OSError as error:
        raise NodeFailure(f"node '{invocation.agent_node_name}': spawn failure: {error}") from error
    argv = [
        "copilot",
        "--output-format",
        "json",
        "--add-dir",
        str(invocation.agent_directory),
        "--agent",
        invocation.agent_name,
        "--model",
        invocation.model,
        "--reasoning-effort",
        invocation.effort,
    ]
    if invocation.session is not None:
        argv.append(f"--resume={invocation.session}")
    argv += invocation.spawn_arguments
    yield argv


def build_interactive_arguments(invocation: InteractiveInvocation) -> list[str | FileArgument]:
    """Write the agent file and return the arguments that resume the agent session."""
    _write_agent_file(
        invocation.agent_prompt_path,
        invocation.agent_name,
        invocation.agent_definition,
        invocation.agent_definition["prompt"],
    )
    return [
        "--add-dir",
        str(invocation.agent_prompt_path),
        "--agent",
        invocation.agent_name,
        "--model",
        invocation.model,
        "--reasoning-effort",
        invocation.effort,
        f"--resume={invocation.session}",
    ]


def build_interactive_home_variable(home: Path) -> tuple[str, str]:
    """Return the variable and the value that make Copilot read the harness home on the host."""
    return HOME_VARIABLE, str(home)


def _read_data(event: dict[str, Any]) -> dict[str, Any]:
    """Return the data object of an event, or an empty object when it has none."""
    data = event.get("data")
    return data if isinstance(data, dict) else {}


def _read_total_cost(events: list[dict[str, Any]]) -> float:
    """Return the USD cost of the session so far, from its last usage checkpoint.

    The checkpoint counts the whole session, including the spawns that resumed it.
    """
    checkpoint_totals = [
        _read_data(event).get("totalNanoAiu")
        for event in events
        if event.get("type") == "session.usage_checkpoint"
    ]
    if not checkpoint_totals:
        return 0.0
    total = checkpoint_totals[-1]
    if isinstance(total, bool) or not isinstance(total, int | float):
        return 0.0
    try:
        return zero_invalid_cost(float(total) / _NANO_AIU_PER_USD)
    except OverflowError:
        return 0.0


def _read_error_message(events: list[dict[str, Any]]) -> str | None:
    """Return the message of the last session error that has a string one, else None."""
    messages = [
        _read_data(event).get("message") for event in events if event.get("type") == "session.error"
    ]
    strings = [message for message in messages if isinstance(message, str)]
    return strings[-1] if strings else None


def _read_agent_ids(events: list[dict[str, Any]], *event_types: str) -> set[str]:
    """Return the agent ids that the events of the types name."""
    agent_ids = (event.get("agentId") for event in events if event.get("type") in event_types)
    return {agent_id for agent_id in agent_ids if isinstance(agent_id, str)}


def _was_background_agent_stopped(events: list[dict[str, Any]]) -> bool:
    """Return whether Copilot reached the background wait limit before a background agent ended."""
    was_wait_limit_reached = any(
        event.get("type") == "session.warning"
        and _read_data(event).get("warningType") == "background_task_wait_timeout"
        for event in events
    )
    unended_agent_ids = _read_agent_ids(events, "subagent.started") - _read_agent_ids(
        events, "subagent.completed", "subagent.failed"
    )
    return was_wait_limit_reached and bool(unended_agent_ids)


def read_result(invocation: AgentInvocation, stdout_lines: Sequence[str]) -> tuple[Any, float]:
    """Return the structured output of the last agent message and the USD cost of the spawn.

    The cost of a resumed spawn excludes the cost its session already holds. A nonzero exit code
    is a failure, and every NodeFailure carries the cost. The structured output is None when
    Copilot stopped a background agent at the background wait limit.
    """
    agent_node_name = invocation.agent_node_name
    events = list(iter_jsonl_events(stdout_lines))
    cost = max(
        0.0,
        _read_total_cost(events) - invocation.get_previous_cost(read_session(stdout_lines)),
    )
    result_events = [event for event in events if event.get("type") == "result"]
    if not result_events:
        raise NodeFailure(f"node '{agent_node_name}': agent output holds no result event", cost)
    exit_code = result_events[-1].get("exitCode")
    if exit_code != 0:
        agent_error_message = _read_error_message(events)
        reason = f"exit code {exit_code}" if agent_error_message is None else agent_error_message
        raise NodeFailure(
            f"node '{agent_node_name}': agent reported an error: {reason}",
            cost,
            agent_error_message,
        )
    agent_messages = [event for event in events if event.get("type") == "assistant.message"]
    if not agent_messages:
        raise NodeFailure(f"node '{agent_node_name}': agent output holds no agent message", cost)
    if _was_background_agent_stopped(events):
        return None, cost
    try:
        structured_output = json.loads(_read_data(agent_messages[-1]).get("content") or "")
    except (json.JSONDecodeError, TypeError):
        structured_output = None
    return structured_output, cost


def read_usage_cost(
    invocation: AgentInvocation,
    command: Sequence[str],
    session: str,
    window_start: datetime,
    window_end: datetime,
) -> float | None:
    """Return 0: this harness reports its cost in its output."""
    return 0.0


def read_session(stdout_lines: Sequence[str]) -> str | None:
    """Return the session id of the last result event that names one, else of the last session.start event."""
    events = list(iter_jsonl_events(stdout_lines))
    result_events = (event for event in events if event.get("type") == "result")
    session_start_data = (
        _read_data(event) for event in events if event.get("type") == "session.start"
    )
    return read_last_value(result_events, "sessionId") or read_last_value(
        session_start_data, "sessionId"
    )


def _summarize_arguments(arguments: object) -> str:
    """Return the summary of a tool call. Copilot passes some tools a string, not an object."""
    if isinstance(arguments, dict):
        return summarize_tool_input(arguments)
    return textwrap.shorten(str(arguments), 100, placeholder="...")


def render_transcript(stdout_lines: Sequence[str]) -> list[Text]:
    """Render the narration of the agent messages and one row per tool execution.

    Streamed deltas and every other event are dropped.
    """
    transcript_rows: list[Text] = []
    for event in iter_jsonl_events(stdout_lines):
        if event.get("type") == "assistant.message":
            content = _read_data(event).get("content")
            if content:
                transcript_rows += split_lines(read_narration(content))
        elif event.get("type") == "tool.execution_start":
            data = _read_data(event)
            summary = _summarize_arguments(data.get("arguments", {}))
            transcript_rows.append(Text(f"▸ {data.get('toolName')}: {summary}", "bold"))
    return transcript_rows


def count_followed_lines(stdout_lines: Sequence[str]) -> tuple[int, int]:
    """Return the count of all lines two times: every line is printable and complete."""
    return len(stdout_lines), len(stdout_lines)

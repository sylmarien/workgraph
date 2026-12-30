"""The Claude Code harness: argv, result reading, and transcript rendering."""

import json
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

from rich.text import Text

from workgraph.harness.harness import (
    AgentInvocation,
    FileArgument,
    InteractiveInvocation,
    NodeFailure,
    iter_jsonl_events,
    read_last_value,
    render_assistant_rows,
    split_lines,
    summarize_tool_input,
    zero_invalid_cost,
)

HOME_VARIABLE = "CLAUDE_CONFIG_DIR"
DEFAULT_HOME = "~/.claude"
SPAWN_VARIABLES: dict[str, str] = {}


def _format_agents_json(agent_name: str, agent_definition: dict[str, str]) -> str:
    """Return the JSON text that `--agents` takes."""
    agents = {
        agent_name: {
            "description": agent_definition.get("description") or agent_name,
            "prompt": agent_definition["prompt"],
        }
    }
    return json.dumps(agents)


@contextmanager
def build_argv(invocation: AgentInvocation) -> Iterator[list[str]]:
    """Yield the argv that runs the agent through the Claude Code CLI."""
    argv = [
        "claude",
        # -p with no prompt argument reads the prompt from stdin.
        "-p",
        "--output-format",
        "stream-json",
        "--verbose",
        "--forward-subagent-text",
        "--json-schema",
        json.dumps(invocation.outcome_schema),
        "--agents",
        _format_agents_json(invocation.agent_name, invocation.agent_definition),
        "--agent",
        invocation.agent_name,
        "--model",
        invocation.model,
        "--effort",
        invocation.effort,
    ]
    if invocation.session is not None:
        argv += ["--resume", invocation.session]
    argv += invocation.spawn_arguments
    yield argv


def build_interactive_arguments(invocation: InteractiveInvocation) -> list[str | FileArgument]:
    """Write the agents JSON and return the arguments that resume the agent session."""
    invocation.agent_prompt_path.write_text(
        _format_agents_json(invocation.agent_name, invocation.agent_definition)
    )
    return [
        "--agents",
        FileArgument("", invocation.agent_prompt_path),
        "--agent",
        invocation.agent_name,
        "--model",
        invocation.model,
        "--effort",
        invocation.effort,
        "--resume",
        invocation.session,
    ]


def build_interactive_home_variable(home: Path) -> tuple[str, str]:
    """Return the variable and the value that make Claude Code read the harness home on the host."""
    return HOME_VARIABLE, str(home)


def _was_background_agent_stopped(events: list[dict[str, Any]]) -> bool:
    """Return whether a background agent stopped after the last assistant event of the main agent."""
    started_agent_task_ids: set[str] = set()
    was_stopped_after_main_agent = False
    for event in events:
        if event.get("type") == "assistant" and event.get("parent_tool_use_id") is None:
            was_stopped_after_main_agent = False
        task_id = event.get("task_id")
        if event.get("type") != "system" or not isinstance(task_id, str):
            continue
        if event.get("subtype") == "task_started" and event.get("task_type") == "local_agent":
            started_agent_task_ids.add(task_id)
        elif (
            event.get("subtype") == "task_notification"
            and event.get("status") == "stopped"
            and task_id in started_agent_task_ids
        ):
            was_stopped_after_main_agent = True
    return was_stopped_after_main_agent


def read_result(invocation: AgentInvocation, stdout_lines: Sequence[str]) -> tuple[Any, float]:
    """Return the structured output of the last result event and the cost it reports.

    The structured output is None when the harness stopped a background agent after the last
    turn of the main agent.
    """
    agent_node_name = invocation.agent_node_name
    events = list(iter_jsonl_events(stdout_lines))
    result_events = [event for event in events if event.get("type") == "result"]
    if not result_events:
        raise NodeFailure(f"node '{agent_node_name}': agent output holds no result event")
    result_event = result_events[-1]
    try:
        # A malformed cost counts as zero; the run continues.
        cost = zero_invalid_cost(float(result_event.get("total_cost_usd") or 0))
    except (TypeError, ValueError, OverflowError):
        cost = 0.0
    cost = max(0.0, cost - invocation.get_previous_cost(read_session(stdout_lines)))
    if result_event.get("is_error"):
        result_text = result_event.get("result")
        raise NodeFailure(
            f"node '{agent_node_name}': agent reported an error",
            cost,
            result_text if isinstance(result_text, str) else None,
        )
    if _was_background_agent_stopped(events):
        return None, cost
    return result_event.get("structured_output"), cost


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
    """Return the session id of the last stream event that carries one."""
    return read_last_value(iter_jsonl_events(stdout_lines), "session_id")


def read_permission_denials(stdout_lines: Sequence[str]) -> list[Text]:
    """Return one row per permission denial of every result event, in stdout order."""
    return [
        Text(f"{denial['tool_name']}: {summarize_tool_input(denial['tool_input'])}")
        for event in iter_jsonl_events(stdout_lines)
        if event.get("type") == "result"
        for denial in event.get("permission_denials", [])
    ]


def render_transcript(stdout_lines: Sequence[str]) -> list[Text]:
    """Render the text blocks and tool calls of stream-json lines. Drop every other line.

    Each row of a sub-agent starts with two spaces.
    """
    return render_assistant_rows(stdout_lines, split_lines, hidden_tool_names=("StructuredOutput",))


def count_followed_lines(stdout_lines: Sequence[str]) -> tuple[int, int]:
    """Return the count of all lines two times: every line is printable and complete."""
    return len(stdout_lines), len(stdout_lines)

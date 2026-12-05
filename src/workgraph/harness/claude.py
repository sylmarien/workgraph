"""The Claude Code harness: argv, result reading, and transcript rendering."""

import json
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime
from typing import Any

from rich.text import Text

from workgraph.harness.harness import (
    BACKGROUND_WAIT_LIMIT_SECONDS,
    AgentInvocation,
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


@contextmanager
def build_argv(invocation: AgentInvocation) -> Iterator[list[str]]:
    """Yield the argv that runs the agent through the Claude Code CLI."""
    agent_definition = invocation.agent_definition
    agents = {
        invocation.agent_name: {
            "description": agent_definition.get("description") or invocation.agent_name,
            "prompt": agent_definition["prompt"],
        }
    }
    claude_settings = {
        "env": {"CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS": str(BACKGROUND_WAIT_LIMIT_SECONDS * 1000)}
    }
    # No --bare: bare mode reads no OAuth credentials, so agent nodes cannot
    # authenticate for subscription users. Accepted cost: hooks and plugins
    # load on every spawn.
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
        json.dumps(agents),
        "--agent",
        invocation.agent_name,
        "--permission-mode",
        "dontAsk",
        "--disallowedTools",
        "ScheduleWakeup",
        "--model",
        invocation.model,
        "--effort",
        invocation.effort,
        # The value bounds the wait for background agents and Monitor watches.
        "--settings",
        json.dumps(claude_settings),
    ]
    allowed_tools = agent_definition.get("tools", invocation.allowed_tools)
    if allowed_tools is not None:
        argv += ["--allowedTools", allowed_tools]
    if invocation.session is not None:
        # The node run continues the session in place.
        argv += ["--resume", invocation.session]
    yield argv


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
        raise NodeFailure(f"node '{agent_node_name}': agent reported an error", cost)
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

"""The Claude Code harness: argv, result reading, and transcript rendering."""

import json
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import Any

from rich.text import Text

from workgraph.harness.harness import (
    AgentInvocation,
    NodeFailure,
    iter_jsonl_events,
    read_last_value,
    split_lines,
    summarize_tool_input,
    zero_invalid_cost,
)

HOME_VARIABLE = "CLAUDE_CONFIG_DIR"
DEFAULT_HOME = "~/.claude"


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
        "ScheduleWakeup,Monitor",
        "--model",
        invocation.model,
        "--effort",
        invocation.effort,
        # Background tasks off: every Agent and Bash call runs in the foreground.
        "--settings",
        json.dumps({"env": {"CLAUDE_CODE_DISABLE_BACKGROUND_TASKS": "1"}}),
    ]
    allowed_tools = agent_definition.get("tools", invocation.allowed_tools)
    if allowed_tools is not None:
        argv += ["--allowedTools", allowed_tools]
    if invocation.session is not None:
        # The node run continues the session in place.
        argv += ["--resume", invocation.session]
    yield argv


def read_result(invocation: AgentInvocation, stdout_lines: Sequence[str]) -> tuple[Any, float]:
    """Return the structured output of the last result event and the cost it reports."""
    agent_node_name = invocation.agent_node_name
    result_events = [
        event for event in iter_jsonl_events(stdout_lines) if event.get("type") == "result"
    ]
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
    return result_event.get("structured_output"), cost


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
    transcript_rows: list[Text] = []
    for stream_event in iter_jsonl_events(stdout_lines):
        if stream_event.get("type") != "assistant":
            continue
        event_rows: list[Text] = []
        for block in stream_event["message"]["content"]:
            if block["type"] == "text":
                event_rows += split_lines(block["text"])
            elif block["type"] == "tool_use" and block["name"] != "StructuredOutput":
                event_rows.append(
                    Text(f"▸ {block['name']}: {summarize_tool_input(block['input'])}", "bold")
                )
        if stream_event.get("parent_tool_use_id"):
            for row in event_rows:
                row.pad_left(2)
        transcript_rows += event_rows
    return transcript_rows

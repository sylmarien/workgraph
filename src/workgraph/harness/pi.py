"""The Pi harness: argv, result reading, and transcript rendering."""

import json
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

from rich.text import Text

from workgraph.harness.harness import (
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

HOME_VARIABLE = "PI_CODING_AGENT_DIR"
DEFAULT_HOME = "~/.pi/agent"
SPAWN_VARIABLES: dict[str, str] = {}


@contextmanager
def build_argv(invocation: AgentInvocation) -> Iterator[list[str]]:
    """Yield the argv that runs the agent through the Pi CLI.

    The argv holds the arguments of workgraph, then `--session` on a resumed spawn, then the
    items of the argument list of the spawn. Pi reads the prompt from stdin and trims its
    leading and trailing whitespace.
    """
    argv = [
        "pi",
        "--mode",
        "json",
        "--model",
        invocation.model,
        "--thinking",
        invocation.effort,
        "--system-prompt",
        invocation.agent_definition["prompt"],
        "--append-system-prompt",
        OUTCOME_INSTRUCTION + json.dumps(invocation.outcome_schema),
    ]
    if invocation.session is not None:
        argv += ["--session", invocation.session]
    argv += invocation.spawn_arguments
    yield argv


def build_interactive_arguments(invocation: InteractiveInvocation) -> list[str | FileArgument]:
    """Write the agent prompt and return the arguments that open the agent session."""
    invocation.agent_prompt_path.write_text(invocation.agent_definition["prompt"], encoding="utf-8")
    return [
        "--model",
        invocation.model,
        "--thinking",
        invocation.effort,
        "--system-prompt",
        FileArgument("", invocation.agent_prompt_path),
        "--session",
        invocation.session,
    ]


def build_interactive_home_variable(home: Path) -> tuple[str, str]:
    """Return the variable and the value that make Pi read the harness home on the host."""
    return HOME_VARIABLE, str(home)


def _read_assistant_message(event: dict[str, Any]) -> dict[str, Any] | None:
    """Return the message of a message_end record when its role is assistant."""
    message = event.get("message")
    if event.get("type") == "message_end" and isinstance(message, dict):
        return message if message.get("role") == "assistant" else None
    return None


def _read_text_blocks(message: dict[str, Any]) -> list[str]:
    content = message.get("content")
    if not isinstance(content, list):
        return []
    return [
        block["text"]
        for block in content
        if isinstance(block, dict)
        and block.get("type") == "text"
        and isinstance(block.get("text"), str)
    ]


def _read_cost_total(priced_object: Any) -> float:
    """Return the usage.cost.total of the object.

    A missing, non-numeric, negative, non-finite, or too-large value counts as 0.
    """
    value = priced_object
    for key in ("usage", "cost", "total"):
        if not isinstance(value, dict):
            return 0.0
        value = value.get(key)
    if isinstance(value, bool) or not isinstance(value, int | float):
        return 0.0
    try:
        return zero_invalid_cost(float(value))
    except OverflowError:
        return 0.0


def read_result(invocation: AgentInvocation, stdout_lines: Sequence[str]) -> tuple[Any, float]:
    """Return the structured output of the last assistant message and the summed cost.

    The cost sums every assistant message, every compaction, and every usage entry, because Pi
    reports the cost per model call. A resumed spawn emits only its own events, so previous_cost
    plays no part. Every NodeFailure it raises carries the summed cost too.
    """
    agent_node_name = invocation.agent_node_name
    events = list(iter_jsonl_events(stdout_lines))
    assistant_messages = [
        message for event in events if (message := _read_assistant_message(event)) is not None
    ]
    compaction_results = [
        event.get("result") for event in events if event.get("type") == "compaction_end"
    ]
    usage_entries = [
        entry
        for event in events
        if event.get("type") == "entry_appended"
        and isinstance(entry := event.get("entry"), dict)
        and entry.get("type") == "usage"
    ]
    cost = sum(
        _read_cost_total(priced)
        for priced in (*assistant_messages, *compaction_results, *usage_entries)
    )
    if not assistant_messages:
        raise NodeFailure(
            f"node '{agent_node_name}': agent output holds no assistant message", cost
        )
    last_message = assistant_messages[-1]
    if last_message.get("stopReason") in ("error", "aborted"):
        error_message = last_message.get("errorMessage")
        raise NodeFailure(
            f"node '{agent_node_name}': agent reported an error: {error_message}",
            cost,
            error_message if isinstance(error_message, str) else None,
        )
    try:
        structured_output = json.loads("".join(_read_text_blocks(last_message)))
    except json.JSONDecodeError:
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
    """Return the id of the last session header."""
    session_headers = (
        event for event in iter_jsonl_events(stdout_lines) if event.get("type") == "session"
    )
    return read_last_value(session_headers, "id")


def render_transcript(stdout_lines: Sequence[str]) -> list[Text]:
    """Render the text blocks of the assistant messages and one row per tool execution.

    Thinking blocks, tool calls, tool results, and every other record are dropped.
    """
    transcript_rows: list[Text] = []
    for event in iter_jsonl_events(stdout_lines):
        if (message := _read_assistant_message(event)) is not None:
            for text in _read_text_blocks(message):
                transcript_rows += split_lines(read_narration(text))
        elif event.get("type") == "tool_execution_start":
            summary = summarize_tool_input(event["args"])
            transcript_rows.append(Text(f"▸ {event['toolName']}: {summary}", "bold"))
    return transcript_rows


def count_followed_lines(stdout_lines: Sequence[str]) -> tuple[int, int]:
    """Return the count of all lines two times: every line is printable and complete."""
    return len(stdout_lines), len(stdout_lines)

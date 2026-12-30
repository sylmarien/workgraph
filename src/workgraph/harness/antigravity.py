"""The Antigravity CLI harness: argv, result reading, and transcript rendering."""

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
    read_narration,
    split_lines,
    summarize_tool_input,
    zero_invalid_cost,
)

HOME_VARIABLE = None
DEFAULT_HOME = "~/.gemini"
SPAWN_VARIABLES = {"AGY_CLI_DISABLE_AUTO_UPDATE": "true"}
_TRANSCRIPT_STEP_TYPES = ("agent_response", "tool", "subagent")
# The largest rule file in bytes that agy reads.
_RULE_FILE_SIZE_LIMIT = 24_000
# USD per million tokens: input, cached input, output.
# Source: https://ai.google.dev/gemini-api/docs/pricing, read 2026-12-30.
_MODEL_RATES: dict[str, tuple[float, float, float]] = {
    "gemini-4-neon": (3.00, 0.15, 15.00),
    "gemini-4-carbon": (4.00, 0.20, 20.00),
    "gemini-helium": (1.50, 0.075, 7.50),
    "gemini-4-hydrogen": (1.50, 0.075, 7.50),
}


def _write_rule_file(directory: Path, agent_name: str, prompt: str) -> None:
    """Write the agent prompt as the rule file that agy reads from a directory that `--add-dir` names.

    A rule file above the size limit is a NodeFailure, and the function then writes nothing.
    """
    content = f"---\ntrigger: always_on\n---\n{prompt}\n".encode()
    if len(content) > _RULE_FILE_SIZE_LIMIT:
        raise NodeFailure(
            f"agent '{agent_name}': the rule file has {len(content)} bytes,"
            f" and agy reads at most {_RULE_FILE_SIZE_LIMIT}"
        )
    rules_directory = directory / ".agents" / "rules"
    rules_directory.mkdir(parents=True, exist_ok=True)
    (rules_directory / "agent.md").write_bytes(content)


@contextmanager
def build_argv(invocation: AgentInvocation) -> Iterator[list[str]]:
    """Yield the argv that runs the agent through the Antigravity CLI.

    The argv holds the arguments of workgraph, then `--conversation` on a resumed spawn, then the
    items of the argument list of the spawn. The prompt arrives on stdin and the argv holds no `-p`.
    The rule file and the outcome schema file stay after the with block.
    """
    try:
        _write_rule_file(
            invocation.agent_directory, invocation.agent_name, invocation.agent_definition["prompt"]
        )
        invocation.outcome_schema_path.write_text(json.dumps(invocation.outcome_schema))
    except OSError as error:
        raise NodeFailure(f"node '{invocation.agent_node_name}': spawn failure: {error}") from error
    argv = [
        "agy",
        "--output-format",
        "stream-json",
        "--disable-slash-commands",
        "--json-schema",
        str(invocation.outcome_schema_path),
        "--add-dir",
        str(invocation.agent_directory),
        "--model",
        invocation.model,
        "--effort",
        invocation.effort,
    ]
    if invocation.session is not None:
        argv += ["--conversation", invocation.session]
    argv += invocation.spawn_arguments
    yield argv


def build_interactive_arguments(invocation: InteractiveInvocation) -> list[str | FileArgument]:
    """Write the rule file and return the arguments that resume the agent session."""
    _write_rule_file(
        invocation.agent_prompt_path, invocation.agent_name, invocation.agent_definition["prompt"]
    )
    home_arguments: list[str | FileArgument] = []
    if invocation.harness_home is not None:
        home_arguments.append(f"--gemini_dir={invocation.harness_home}")
    return [
        *home_arguments,
        "--add-dir",
        str(invocation.agent_prompt_path),
        "--model",
        invocation.model,
        "--effort",
        invocation.effort,
        "--conversation",
        invocation.session,
    ]


def build_interactive_home_variable(home: Path) -> tuple[str, str] | None:
    """Return None, because no variable names the harness home of Antigravity."""
    return None


def _read_event_data(event: dict[str, Any]) -> dict[str, Any]:
    """Return the object under the key that the event names, or an empty object when there is none."""
    data = event.get(event["event"])
    return data if isinstance(data, dict) else {}


def _estimate_step_cost_usd(usage: Any, rates: tuple[float, float, float]) -> float:
    """Return the USD cost of the usage of one step; unexpected usage counts 0."""
    if not isinstance(usage, dict):
        return 0.0
    counts = (
        usage.get("input_tokens"),
        usage.get("cache_read_tokens", 0),
        usage.get("output_tokens"),
    )
    if not all(
        isinstance(count, int | float) and not isinstance(count, bool) and count >= 0
        for count in counts
    ):
        return 0.0
    try:
        estimate = sum(count * rate for count, rate in zip(counts, rates, strict=True)) / 1_000_000
    except OverflowError:
        return 0.0
    return zero_invalid_cost(estimate)


def _estimate_cost_usd(invocation: AgentInvocation, events: list[dict[str, Any]]) -> float:
    """Estimate the USD cost of the usage of the agent_response steps at list API prices.

    An unknown model or a non-finite estimate counts 0.
    """
    model = invocation.model.removesuffix(f"-{invocation.effort}")
    if model not in _MODEL_RATES:
        return 0.0
    steps = (_read_event_data(event) for event in events if event.get("event") == "step_update")
    return zero_invalid_cost(
        sum(
            (
                _estimate_step_cost_usd(step.get("usage"), _MODEL_RATES[model])
                for step in steps
                if step.get("step_type") == "agent_response"
            ),
            0.0,
        )
    )


def read_result(invocation: AgentInvocation, stdout_lines: Sequence[str]) -> tuple[Any, float]:
    """Return the structured output of the last result event and the estimated cost.

    Every NodeFailure it raises carries the estimated cost too.
    """
    agent_node_name = invocation.agent_node_name
    events = list(iter_jsonl_events(stdout_lines))
    cost = _estimate_cost_usd(invocation, events)
    result_events = [event for event in events if event.get("event") == "result"]
    if not result_events:
        raise NodeFailure(f"node '{agent_node_name}': agent output holds no result event", cost)
    result = _read_event_data(result_events[-1])
    if result.get("status") != "SUCCESS":
        error = result.get("error")
        error_message = error if isinstance(error, str) else None
        reason = result.get("status") if error_message is None else error_message
        raise NodeFailure(
            f"node '{agent_node_name}': agent reported an error: {reason}", cost, error_message
        )
    return result.get("structured_output"), cost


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
    """Return the session the last init event names by its conversation id."""
    init_events = (
        event for event in iter_jsonl_events(stdout_lines) if event.get("event") == "init"
    )
    return read_last_value(init_events, "conversation_id")


def _group_step_events(stdout_lines: Sequence[str]) -> list[list[tuple[int, dict[str, Any]]]]:
    """Return the line index and the step_update data of each event of each step that gives rows.

    The steps come in the order of the first event of each step.
    """
    events_by_step_index: dict[int, list[tuple[int, dict[str, Any]]]] = {}
    for line_index, line in enumerate(stdout_lines):
        for event in iter_jsonl_events([line]):
            if event.get("event") != "step_update":
                continue
            step = _read_event_data(event)
            step_index = step.get("step_index")
            if step.get("step_type") in _TRANSCRIPT_STEP_TYPES and type(step_index) is int:
                events_by_step_index.setdefault(step_index, []).append((line_index, step))
    return list(events_by_step_index.values())


def _render_tool_rows(step: dict[str, Any]) -> list[Text]:
    """Return the row of the tool call that a tool step event names, or no row."""
    tool_info = step.get("tool_info")
    if not isinstance(tool_info, dict):
        return []
    name, parameters = tool_info.get("name"), tool_info.get("parameters")
    if not isinstance(name, str) or not isinstance(parameters, dict):
        return []
    return [Text(f"▸ {name}: {summarize_tool_input(parameters)}", "bold")]


def _render_subagent_rows(step: dict[str, Any]) -> list[Text]:
    """Return one row per sub-agent with a role that a subagent step event names."""
    subagent_info = step.get("subagent_info")
    subagents = subagent_info.get("subagents") if isinstance(subagent_info, dict) else None
    if not isinstance(subagents, list):
        return []
    tool_name = step.get("tool_name")
    if not isinstance(tool_name, str):
        tool_name = "subagent"
    return [
        Text(f"▸ {tool_name}: {subagent['role']}", "bold")
        for subagent in subagents
        if isinstance(subagent, dict) and isinstance(subagent.get("role"), str)
    ]


def _render_call_rows(step: dict[str, Any]) -> list[Text]:
    """Return the rows of the call that a tool or subagent step event names; a message gives none."""
    match step["step_type"]:
        case "tool":
            return _render_tool_rows(step)
        case "subagent":
            return _render_subagent_rows(step)
        case _:
            return []


def render_transcript(stdout_lines: Sequence[str]) -> list[Text]:
    """Render the messages, tool calls, and sub-agent calls, each at the place of its first event.

    A tool step and a subagent step give their rows one time, from their first event that gives one.
    """
    transcript_rows: list[Text] = []
    for step_events in _group_step_events(stdout_lines):
        steps = [step for _, step in step_events]
        if steps[0]["step_type"] == "agent_response":
            message = "".join(
                step["text_delta"] for step in steps if isinstance(step.get("text_delta"), str)
            )
            transcript_rows += split_lines(read_narration(message))
        else:
            transcript_rows += next(filter(None, map(_render_call_rows, steps)), [])
    return transcript_rows


def _count_lines_before_open_steps(line_count: int, step_spans: list[tuple[int, int]]) -> int:
    """Return how many of the first lines hold no step that is open at their end.

    A span holds the first and the last line index of a step, in the order of the first index. The
    last index of a step that has not ended is the line count.
    """
    for first_line_index, last_line_index in reversed(step_spans):
        if first_line_index < line_count <= last_line_index:
            line_count = first_line_index
    return line_count


def count_followed_lines(stdout_lines: Sequence[str]) -> tuple[int, int]:
    """Return how many of the first lines are printable, then how many of them are complete.

    A step is complete when its last event is not ACTIVE. A tool or subagent step is printable from
    the event that gives its rows, and a message when it is complete. A result event makes every
    line printable and complete.
    """
    line_count = len(stdout_lines)
    if any(event.get("event") == "result" for event in iter_jsonl_events(stdout_lines)):
        return line_count, line_count
    printable_spans: list[tuple[int, int]] = []
    complete_spans: list[tuple[int, int]] = []
    for step_events in _group_step_events(stdout_lines):
        first_line_index = step_events[0][0]
        last_line_index, last_step = step_events[-1]
        if last_step.get("state") == "ACTIVE":
            last_line_index = line_count
        row_line_index = next(
            (line_index for line_index, step in step_events if _render_call_rows(step)),
            last_line_index,
        )
        printable_spans.append((first_line_index, row_line_index))
        complete_spans.append((first_line_index, last_line_index))
    return (
        _count_lines_before_open_steps(line_count, printable_spans),
        _count_lines_before_open_steps(line_count, complete_spans),
    )

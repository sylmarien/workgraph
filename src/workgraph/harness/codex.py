"""The Codex harness: argv, result reading, and transcript rendering."""

import json
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

import tomlkit
from rich.text import Text

from workgraph.harness.harness import (
    AgentInvocation,
    NodeFailure,
    iter_jsonl_events,
    read_last_value,
    read_narration,
    split_lines,
    zero_invalid_cost,
)

HOME_VARIABLE = "CODEX_HOME"
DEFAULT_HOME = "~/.codex"
SPAWN_VARIABLES: dict[str, str] = {}
# The search app of the ChatGPT account: `SEARCH_CONNECTOR` in codex-rs/codex-mcp/src/model_search.rs of Codex.
_SEARCH_CONNECTOR_ID = "connector_openai_search_service"

# USD per million tokens: uncached input, cached input, cache write, output.
# A Pro model offers no cached input discount, so its cached rate is its input rate.
# Source: https://developers.openai.com/api/docs/pricing, read 2026-11-20.
_MODEL_RATES: dict[str, tuple[float, float, float, float]] = {
    "gpt-6.2-sol": (2.00, 0.10, 2.50, 10.00),
    "gpt-6.2-astra": (8.00, 0.40, 10.00, 40.00),
    "gpt-6.1-sol": (2.00, 0.10, 2.50, 10.00),
    "gpt-6.1-terra": (1.00, 0.05, 1.25, 5.00),
    "gpt-6-astra": (10.00, 1.00, 12.50, 50.00),
    "gpt-6-sol": (2.00, 0.20, 2.50, 10.00),
    "gpt-6-luna": (0.10, 0.01, 0.125, 0.50),
    "gpt-5.6-sol": (4.00, 0.40, 5.00, 20.00),
    "gpt-5.6": (4.00, 0.40, 5.00, 20.00),  # the documented alias of gpt-5.6-sol
    "gpt-daybreak-blue-latest": (4.00, 0.40, 5.00, 20.00),  # the Daybreak alias of gpt-5.6-sol
    "gpt-5.6-cyber": (12.50, 1.25, 15.625, 75.00),
    "gpt-daybreak-red-latest": (12.50, 1.25, 15.625, 75.00),  # the Daybreak alias of gpt-5.6-cyber
    "gpt-5.6-terra": (2.00, 0.20, 2.50, 12.00),
    "gpt-5.6-luna": (0.20, 0.02, 0.25, 1.20),
    "gpt-5.5": (5.00, 0.50, 0.0, 30.00),
    "gpt-5.5-pro": (30.00, 30.00, 0.0, 180.00),
    "gpt-5.4": (2.50, 0.25, 0.0, 15.00),
    "gpt-5.4-mini": (0.75, 0.075, 0.0, 4.50),
    "gpt-5.4-nano": (0.20, 0.02, 0.0, 1.25),
    "gpt-5.4-pro": (30.00, 30.00, 0.0, 180.00),
    "gpt-5.3-codex": (1.75, 0.175, 0.0, 14.00),
    "gpt-5.2": (1.75, 0.175, 0.0, 14.00),
    "gpt-5.1": (1.25, 0.125, 0.0, 10.00),
    "gpt-5": (1.25, 0.125, 0.0, 10.00),
    "gpt-5-mini": (0.25, 0.025, 0.0, 2.00),
    "gpt-5-nano": (0.05, 0.005, 0.0, 0.40),
    "gpt-5-pro": (15.00, 15.00, 0.0, 120.00),
}


def _build_strict_schema(outcome_schema: dict[str, Any]) -> dict[str, Any]:
    """Adapt the outcome schema to OpenAI strict mode, which Codex structured output requires.

    Strict mode forbids extra properties and requires every property, so an absent handoff
    comes back as null.
    """
    properties = dict(outcome_schema["properties"])
    properties["handoff"] = {**properties["handoff"], "type": ["string", "null"]}
    return {
        **outcome_schema,
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


def _format_toml_value(value: Any) -> str:
    """Format a value as the inline TOML value a `-c` override takes."""
    wrapper = tomlkit.inline_table()
    wrapper["value"] = value
    return str(tomlkit.item(wrapper["value"]).as_string())


def _build_session_dependent_argv(invocation: AgentInvocation) -> list[str]:
    """Return the Codex sandbox and developer instructions argv elements of a spawn."""
    # Every spawn passes the prompt of the agent definition as developer instructions. A resumed
    # spawn passes the Codex sandbox as `-c sandbox_mode` because `codex exec resume` has no
    # `--sandbox` flag.
    developer_instructions = (
        f"developer_instructions={_format_toml_value(invocation.agent_definition['prompt'])}"
    )
    if invocation.session is None:
        return ["--sandbox", invocation.sandbox, "-c", developer_instructions]
    sandbox_mode = f"sandbox_mode={_format_toml_value(invocation.sandbox)}"
    return ["-c", sandbox_mode, "-c", developer_instructions]


def _build_writable_roots_argv(invocation: AgentInvocation) -> list[str]:
    """Return the `-c` override that makes the run git directory and the working tree git
    directory writable, the empty override for a resumed spawn without a run git
    directory, or nothing."""
    if invocation.sandbox != "workspace-write":
        return []
    if invocation.run_git_directory is None:
        if invocation.session is None:
            return []
        return ["-c", "sandbox_workspace_write.writable_roots=[]"]
    git_directories = [invocation.run_git_directory]
    if invocation.working_tree_git_directory not in (None, invocation.run_git_directory):
        git_directories.append(invocation.working_tree_git_directory)
    writable_roots = ", ".join(
        _format_toml_value(str(git_directory)) for git_directory in git_directories
    )
    return ["-c", f"sandbox_workspace_write.writable_roots=[{writable_roots}]"]


def _build_web_search_argv(invocation: AgentInvocation) -> list[str]:
    """Return the `-c` overrides of the web search setting, or nothing without the setting."""
    web_search = invocation.web_search
    if web_search is None:
        return []
    if isinstance(web_search, dict):
        return ["-c", f"tools.web_search={_format_toml_value(web_search)}"]
    if isinstance(web_search, bool):
        web_search = "live" if web_search else "disabled"
    mode_argv = ["-c", f"web_search={_format_toml_value(web_search)}"]
    if web_search == "disabled":
        return [*mode_argv, "-c", f"apps.{_SEARCH_CONNECTOR_ID}.enabled=false"]
    return mode_argv


@contextmanager
def build_argv(invocation: AgentInvocation) -> Iterator[list[str]]:
    """Yield the argv that runs the agent through the Codex CLI.

    The outcome schema lives in the run state directory file that the invocation names,
    and the file stays after the with block.
    """
    session = invocation.session
    try:
        invocation.outcome_schema_path.write_text(
            json.dumps(_build_strict_schema(invocation.outcome_schema))
        )
    except OSError as error:
        raise NodeFailure(f"node '{invocation.agent_node_name}': spawn failure: {error}") from error
    argv = [
        "codex",
        "exec",
        # `-C .` makes the directory where the spawn starts the working directory of the
        # resumed agent session.
        *([] if session is None else ["-C", ".", "resume", session]),
        "--json",
        # The target directory of a run is any directory; codex exec refuses a non-git one.
        "--skip-git-repo-check",
        "--model",
        invocation.model,
        "-c",
        f"model_reasoning_effort={_format_toml_value(invocation.effort)}",
        *_build_session_dependent_argv(invocation),
        *_build_writable_roots_argv(invocation),
        "--output-schema",
        str(invocation.outcome_schema_path),
        *_build_web_search_argv(invocation),
        *(["--trust"] if invocation.trust else []),
    ]
    # The prompt `-` makes Codex read the prompt from stdin.
    yield [*argv, "-"]


def _read_auth_mode(home_mount_source: Path | None) -> str:
    """Return the Codex login mode; without a readable auth file, Codex runs on an API key."""
    codex_home = Path(DEFAULT_HOME).expanduser() if home_mount_source is None else home_mount_source
    auth_file = codex_home / "auth.json"
    try:
        return str(json.loads(auth_file.read_text()).get("auth_mode", "apikey"))
    except (OSError, ValueError, AttributeError):
        return "apikey"


def _estimate_cost_usd(model: str, usage: Any, home_mount_source: Path | None = None) -> float:
    """Estimate the USD cost of the usage at list API prices for the model.

    Cost is secondary to the run: an unknown model, unexpected usage, or a non-finite estimate
    yields 0, never a failure.
    """
    if model not in _MODEL_RATES or not isinstance(usage, dict):
        return 0.0
    input_rate, cached_rate, cache_write_rate, output_rate = _MODEL_RATES[model]
    if _read_auth_mode(home_mount_source) == "chatgpt":
        # A ChatGPT login pays nothing for cache writes.
        cache_write_rate = 0.0
    try:
        input_tokens = int(usage["input_tokens"])
        cached_tokens = int(usage.get("cached_input_tokens", 0))
        cache_write_tokens = int(usage.get("cache_write_input_tokens", 0))
        output_tokens = int(usage["output_tokens"])
        # Reasoning tokens are a breakdown of the output tokens, not an addition.
        uncached_tokens = input_tokens - cached_tokens - cache_write_tokens
        if min(uncached_tokens, cached_tokens, cache_write_tokens, output_tokens) < 0:
            return 0.0
        estimate = (
            uncached_tokens * input_rate
            + cached_tokens * cached_rate
            + cache_write_tokens * cache_write_rate
            + output_tokens * output_rate
        ) / 1_000_000
    except (KeyError, TypeError, ValueError, OverflowError):
        return 0.0
    return zero_invalid_cost(estimate)


def read_result(invocation: AgentInvocation, stdout_lines: Sequence[str]) -> tuple[Any, float]:
    """Return the structured output of the last agent message and the estimated cost.

    The cost of a resumed spawn excludes the cost its agent session already holds.
    Every NodeFailure it raises carries the estimated cost too.
    """
    agent_node_name = invocation.agent_node_name
    error_messages = []
    last_agent_message = None
    usage = None
    for event in iter_jsonl_events(stdout_lines):
        event_type = event.get("type")
        if event_type in ("turn.failed", "error"):
            # A turn.failed carries its message under `error`; an error event carries it directly.
            error = event.get("error")
            error_messages.append(
                event.get("message") or (error.get("message") if isinstance(error, dict) else error)
            )
        item = event.get("item")
        if (
            event_type == "item.completed"
            and isinstance(item, dict)
            and item.get("type") == "agent_message"
            and isinstance(item.get("text"), str)
        ):
            last_agent_message = item["text"]
        if event_type == "turn.completed":
            usage = event.get("usage")
    cost = max(
        0.0,
        _estimate_cost_usd(invocation.model, usage, invocation.home_mount_source)
        - invocation.get_previous_cost(read_session(stdout_lines)),
    )
    if error_messages:
        raise NodeFailure(
            f"node '{agent_node_name}': agent reported an error: {error_messages[0]}", cost
        )
    if last_agent_message is None:
        raise NodeFailure(f"node '{agent_node_name}': agent output holds no agent message", cost)
    try:
        structured_output = json.loads(last_agent_message)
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
    """Return the session the last thread.started event names by its Codex thread id."""
    thread_events = (
        event for event in iter_jsonl_events(stdout_lines) if event.get("type") == "thread.started"
    )
    return read_last_value(thread_events, "thread_id")


def render_transcript(stdout_lines: Sequence[str]) -> list[Text]:
    """Render the narration of the agent messages, command executions, file changes, web searches,
    and MCP tool calls.

    Reasoning and every other item are dropped.
    """
    completed_items = [
        event["item"]
        for event in iter_jsonl_events(stdout_lines)
        if event.get("type") == "item.completed" and isinstance(event.get("item"), dict)
    ]
    transcript_rows: list[Text] = []
    for item in completed_items:
        match item.get("type"):
            case "agent_message":
                transcript_rows += split_lines(read_narration(item["text"]))
            case "command_execution":
                transcript_rows.append(Text(f"▸ command_execution: {item['command']}", "bold"))
            case "file_change":
                paths = ", ".join(change["path"] for change in item["changes"])
                transcript_rows.append(Text(f"▸ file_change: {paths}", "bold"))
            case "web_search":
                transcript_rows.append(Text(f"▸ web_search: {item['query']}", "bold"))
            case "mcp_tool_call":
                transcript_rows.append(
                    Text(f"▸ mcp_tool_call: {item['server']}.{item['tool']}", "bold")
                )
    return transcript_rows

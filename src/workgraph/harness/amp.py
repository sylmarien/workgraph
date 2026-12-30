"""The Amp CLI harness: argv, result reading, and transcript rendering."""

import json
import os
import re
import subprocess
import time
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
    render_assistant_rows,
    split_lines,
)

HOME_VARIABLE = None
DEFAULT_HOME = "~/.local/share/amp"
SPAWN_VARIABLES: dict[str, str] = {}
_USAGE_TIMEOUT_SECONDS = 60
# Amp records a request's usage a few seconds after the request, so the usage read repeats.
_USAGE_SETTLE_SECONDS = 5
_MAX_USAGE_READS = 6
_UNAVAILABLE_USAGE_TEXT = "Usage information is currently unavailable"
# The Amp credits the thread consumed in the window. Amp prints it as the first cost line.
_CREDIT_COST_PATTERN = re.compile(r"^Cost: \$(\d+(?:\.\d+)?)$", re.MULTILINE)
# The list price of the inference that the personal provider keys served. Amp does not bill it.
_ESTIMATE_PATTERN = re.compile(r"estimated token list price of \$(\d+(?:\.\d+)?)")


@contextmanager
def build_argv(invocation: AgentInvocation) -> Iterator[list[str]]:
    """Yield the argv that runs the agent through the Amp CLI.

    Amp puts the prompt on stdin before the `--execute` message in one user message.
    `--no-archive-after-execute` keeps the agent session resumable.
    A fresh spawn adds `--effort` when the model holds `/`.
    A resumed spawn keeps the agent prompt, the model, and the effort of its agent session.
    Both spawns end with the items of `invocation.spawn_arguments`.
    """
    outcome_instruction = f"{OUTCOME_INSTRUCTION}{json.dumps(invocation.outcome_schema)}"
    if invocation.session is not None:
        argv = [
            "amp",
            "threads",
            "continue",
            invocation.session,
            f"--execute={outcome_instruction}",
            "--stream-json",
        ]
    else:
        message = f"{invocation.agent_definition['prompt']}\n\n{outcome_instruction}"
        argv = [
            "amp",
            f"--execute={message}",
            "--stream-json",
            "--no-archive-after-execute",
            "--mode",
            invocation.model,
        ]
        if "/" in invocation.model:
            argv += ["--effort", invocation.effort]
    argv += invocation.spawn_arguments
    yield argv


def build_interactive_arguments(invocation: InteractiveInvocation) -> list[str | FileArgument]:
    """Return the arguments that continue the agent session, and write no file."""
    return ["threads", "continue", invocation.session]


def build_interactive_home_variable(home: Path) -> tuple[str, str]:
    """Return the variable and the value that make Amp read the harness home on the host."""
    return "XDG_DATA_HOME", str(home.parent)


def read_result(invocation: AgentInvocation, stdout_lines: Sequence[str]) -> tuple[Any, float]:
    """Return the JSON value of the last result line and the cost 0.0, because the stream holds no cost."""
    events = list(iter_jsonl_events(stdout_lines))
    result_events = [event for event in events if event.get("type") == "result"]
    if not result_events:
        system_events = (event for event in events if event.get("type") == "system")
        system_error = read_last_value(system_events, "error")
        if system_error is None:
            raise NodeFailure(
                f"node '{invocation.agent_node_name}': agent output holds no result event"
            )
        raise NodeFailure(
            f"node '{invocation.agent_node_name}': agent reported an error: {system_error}",
            agent_error_message=system_error,
        )
    last_result = result_events[-1]
    if last_result.get("is_error"):
        error = last_result.get("error")
        if not isinstance(error, str):
            error = last_result.get("subtype")
        raise NodeFailure(
            f"node '{invocation.agent_node_name}': agent reported an error: {error}",
            agent_error_message=error if isinstance(error, str) else None,
        )
    try:
        structured_output = json.loads(last_result.get("result", ""))
    except (json.JSONDecodeError, TypeError):
        structured_output = None
    return structured_output, 0.0


def read_usage_cost(
    invocation: AgentInvocation,
    command: Sequence[str],
    session: str,
    window_start: datetime,
    window_end: datetime,
) -> float | None:
    """Return the Amp credits and the list-price estimate of a thread in a window; None when Amp reports none.

    The sum counts both: the credits cover the inference that Amp serves, and the estimate covers
    the inference that personal provider keys serve. Amp reports the usage of a whole thread, so
    the window bounds the report to one spawn. The read repeats until two reads agree, so a
    usage that Amp has not recorded yet is not counted short. The read uses the harness home of
    the node's Amp home mount.
    """
    environment = dict(os.environ)
    if invocation.home_mount_source is not None:
        variable, value = build_interactive_home_variable(invocation.home_mount_source)
        environment[variable] = value
    previous_cost: float | None = None
    for read_index in range(_MAX_USAGE_READS):
        cost = _read_usage_cost_once(command, session, window_start, window_end, environment)
        if cost is None or cost == previous_cost:
            return cost
        previous_cost = cost
        if read_index + 1 < _MAX_USAGE_READS:
            time.sleep(_USAGE_SETTLE_SECONDS)
    return previous_cost


def _read_usage_cost_once(
    command: Sequence[str],
    session: str,
    window_start: datetime,
    window_end: datetime,
    environment: dict[str, str],
) -> float | None:
    """Return the usage cost of one read of the window; None when Amp reports none."""
    arguments = [
        *command,
        "threads",
        "usage",
        session,
        "--details",
        "--start",
        window_start.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "--end",
        window_end.strftime("%Y-%m-%dT%H:%M:%SZ"),
    ]
    try:
        completed = subprocess.run(
            arguments,
            capture_output=True,
            text=True,
            timeout=_USAGE_TIMEOUT_SECONDS,
            check=False,
            env=environment,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    credits = _CREDIT_COST_PATTERN.search(completed.stdout)
    estimate = _ESTIMATE_PATTERN.search(completed.stdout)
    if _UNAVAILABLE_USAGE_TEXT in completed.stdout or (credits is None and estimate is None):
        return None
    credit_cost = float(credits.group(1)) if credits is not None else 0.0
    estimate_cost = float(estimate.group(1)) if estimate is not None else 0.0
    return credit_cost + estimate_cost


def read_session(stdout_lines: Sequence[str]) -> str | None:
    """Return the agent session ID of the output, or None."""
    return read_last_value(iter_jsonl_events(stdout_lines), "session_id")


def render_transcript(stdout_lines: Sequence[str]) -> list[Text]:
    """Render the text blocks and tool calls of the assistant lines. Drop every other line.

    Each row of a sub-agent starts with two spaces.
    """
    return render_assistant_rows(stdout_lines, lambda text: split_lines(read_narration(text)))


def count_followed_lines(stdout_lines: Sequence[str]) -> tuple[int, int]:
    """Return the count of all lines two times: every line is printable and complete."""
    return len(stdout_lines), len(stdout_lines)

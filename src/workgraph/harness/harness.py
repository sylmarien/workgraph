"""The harness interface: the runtimes that execute an agent node run."""

import json
import math
import os
import textwrap
from collections.abc import Callable, Collection, Iterable, Iterator, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from rich.text import Text

# The accepted harness names; find_harness maps each to the module that implements Harness.
HARNESS_NAMES: tuple[str, ...] = ("claude", "codex", "pi", "copilot", "amp", "antigravity")

# The instruction that makes an agent without a structured output end with the outcome JSON.
OUTCOME_INSTRUCTION = (
    "Your final message is a single JSON object and nothing else. "
    "Write no sentence before or after it, and no explanation outside it. "
    "Do not wrap it in a code fence. Put every explanation in the handoff field. "
    "The object matches this JSON schema: "
)

# The idle time after the last turn of the main agent at which a harness stops background work.
BACKGROUND_WAIT_LIMIT_SECONDS: int = 1800


class NodeFailure(Exception):
    """A node run ended without an outcome; the run stops."""

    def __init__(
        self, message: str, cost: float = 0.0, agent_error_message: str | None = None
    ) -> None:
        super().__init__(message)
        # The cost the harness reported before the failure, so the run still counts it.
        self.cost = cost
        # The error message of the agent that the harness read from the output.
        self.agent_error_message = agent_error_message
        # The agent session the failed node run ended with, so a re-entry resumes it.
        self.session: str | None = None


@dataclass(frozen=True)
class AgentInvocation:
    """What a harness needs to run an agent node."""

    agent_node_name: str
    agent_name: str
    agent_definition: dict[str, str]
    prompt: str
    model: str
    effort: str
    outcomes: list[str]
    # The absolute path of the run state directory file that holds the node run's outcome schema.
    outcome_schema_path: Path
    # The absolute path of the run state directory folder where the node run writes its agent files.
    agent_directory: Path
    # The argument list of a fresh spawn.
    arguments: list[str] = field(default_factory=list)
    # The argument list of a resumed spawn.
    resume_arguments: list[str] = field(default_factory=list)
    # The agent session to resume; None spawns a fresh session.
    session: str | None = None
    previous_cost: float = 0.0
    # The source of the home mount of the node's harness with sandboxing "podman"; None with "none".
    home_mount_source: Path | None = None

    def get_previous_cost(self, spawn_session: str | None) -> float:
        """Return the cost the session held before the spawn; 0 when the spawn did not resume it."""
        if spawn_session is not None and spawn_session == self.session:
            return self.previous_cost
        return 0.0

    @property
    def spawn_arguments(self) -> list[str]:
        """The argument list of the spawn: the resume argument list with a session, else the fresh one."""
        return self.arguments if self.session is None else self.resume_arguments

    @property
    def outcome_schema(self) -> dict[str, Any]:
        """The JSON schema of the structured output the agent reports."""
        return {
            "type": "object",
            "properties": {
                "outcome": {"enum": self.outcomes},
                "handoff": {
                    "type": "string",
                    "description": "Optional free text delivered to the next node of the workflow.",
                },
            },
            "required": ["outcome"],
        }


@dataclass(frozen=True)
class InteractiveInvocation:
    """What a harness needs to open an agent session in an interactive harness session."""

    agent_name: str
    agent_definition: dict[str, str]
    model: str
    effort: str
    session: str
    # The absolute path of the file of the agent prompt, which is the agent directory for Copilot
    # and Antigravity.
    agent_prompt_path: Path
    # The harness home that the invocation names, or None with sandboxing "none" and with the
    # default harness home.
    harness_home: Path | None = None


@dataclass(frozen=True)
class FileArgument:
    """An argument whose value is the prefix, then the content of the file."""

    prefix: str
    path: Path


class Harness(Protocol):
    """What workgraph needs of a harness to run an agent node and render its output."""

    # The harness home when no variable names another one.
    DEFAULT_HOME: str
    # The environment variables that workgraph sets for every spawn of the harness.
    SPAWN_VARIABLES: dict[str, str]

    @property
    def HOME_VARIABLE(self) -> str | None:
        """The variable that names the harness home; None when no variable names it."""

    def build_argv(self, invocation: AgentInvocation) -> AbstractContextManager[list[str]]:
        """Yield the argv that runs the agent; a file the argv names exists for the with block.

        The spawn replaces the first item of the argv with the harness command.
        The argv holds no prompt; the spawn delivers `invocation.prompt` on stdin.
        The items of `invocation.spawn_arguments` follow the arguments of workgraph, in list order.
        The `-C . resume <session>` of a resumed Codex spawn and the last argument `-` of Codex
        follow the items.
        """

    def build_interactive_arguments(
        self, invocation: InteractiveInvocation
    ) -> list[str | FileArgument]:
        """Write the file of the agent prompt and return the arguments of the interactive session.

        The arguments follow the harness command. An OSError of the write passes to the caller.
        It can raise NodeFailure before it writes a file.
        """

    def build_interactive_home_variable(self, home: Path) -> tuple[str, str] | None:
        """Return the variable and the value that make the harness read the harness home on the host.

        None means that no variable names the harness home.
        """

    def read_result(
        self, invocation: AgentInvocation, stdout_lines: Sequence[str]
    ) -> tuple[Any, float]:
        """Return the structured output the agent reported and the USD cost of the node run.

        read_result raises NodeFailure when the output holds no result or the agent reported
        an error; the failure carries the cost. The cost is finite and 0 or more, both in the
        returned tuple and in every NodeFailure. A NodeFailure for an error that the agent
        reported carries the message in agent_error_message when the harness reads it from the
        output as a string; every other NodeFailure carries None.
        """

    def read_usage_cost(
        self,
        invocation: AgentInvocation,
        command: Sequence[str],
        session: str,
        window_start: datetime,
        window_end: datetime,
    ) -> float | None:
        """Return the USD cost that the harness reports for a session in a time window, outside its output.

        command is the harness command. window_start is inclusive and window_end exclusive. A
        harness that reports its cost in its output returns 0. None means the harness reports no
        usage for the window.
        """

    def read_session(self, stdout_lines: Sequence[str]) -> str | None:
        """Return the agent session the output names; None when it names none."""

    def render_transcript(self, stdout_lines: Sequence[str]) -> list[Text]:
        """Render agent stdout lines as transcript rows."""

    def count_followed_lines(self, stdout_lines: Sequence[str]) -> tuple[int, int]:
        """Return how many of the first lines are printable, then how many of them are complete.

        No later line changes the rows of the printable lines or adds a row between them. No later
        line belongs to a message or a call of the complete lines. A followed view calls it before
        the output ends.
        """


def iter_jsonl_events(lines: Iterable[str]) -> Iterator[dict[str, Any]]:
    """Yield the JSON objects among JSONL lines; drop every other line."""
    for line in lines:
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict):
            yield event


def zero_invalid_cost(cost: float) -> float:
    """Return the cost; a negative or non-finite cost counts as 0."""
    return cost if math.isfinite(cost) and cost >= 0 else 0.0


def read_last_value(events: Iterable[dict[str, Any]], key: str) -> str | None:
    """Return the last value of the key that is a non-empty string; None when none is."""
    values = [event.get(key) for event in events]
    strings = [value for value in values if isinstance(value, str) and value]
    return strings[-1] if strings else None


def split_at_newlines(text: str) -> list[str]:
    """Split on newlines only, with no empty last line; a `\\r` or `\\f` stays in its line."""
    lines = text.split("\n")
    if not lines[-1]:
        lines.pop()
    return lines


def split_lines(text: str | None) -> list[Text]:
    """Split on newlines only into rendered rows; a `\\r` or `\\f` stays in its line."""
    return [Text(line) for line in split_at_newlines(text or "")]


def summarize_tool_input(tool_input: dict[str, Any]) -> str:
    """Return the value of the first well-known key of a tool input, else the input shortened."""
    for key in ("command", "file_path", "pattern", "url", "CommandLine", "Path"):
        if key in tool_input:
            return str(tool_input[key])
    return textwrap.shorten(json.dumps(tool_input), 100, placeholder="...")


def read_narration(agent_message_text: str) -> str | None:
    """Return the handoff of a text that is a JSON object with a handoff key, else the text itself.

    Under a structured output a harness shapes every agent message like the outcome, so the
    narration of a message sits in its handoff.
    """
    try:
        handoff: str | None = json.loads(agent_message_text)["handoff"]
    except (json.JSONDecodeError, TypeError, KeyError):
        return agent_message_text
    return handoff


def render_assistant_rows(
    stdout_lines: Sequence[str],
    render_text: Callable[[str], list[Text]],
    hidden_tool_names: Collection[str] = (),
) -> list[Text]:
    """Render the text blocks and tool calls of the assistant lines. Drop every other line.

    Each row of a sub-agent starts with two spaces.
    """
    transcript_rows: list[Text] = []
    for event in iter_jsonl_events(stdout_lines):
        if event.get("type") != "assistant":
            continue
        message = event.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, list):
            continue
        event_rows: list[Text] = []
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "text" and isinstance(block.get("text"), str):
                event_rows += render_text(block["text"])
            elif (
                block.get("type") == "tool_use"
                and isinstance(block.get("name"), str)
                and block["name"] not in hidden_tool_names
                and isinstance(block.get("input"), dict)
            ):
                summary = summarize_tool_input(block["input"])
                event_rows.append(Text(f"▸ {block['name']}: {summary}", "bold"))
        if event.get("parent_tool_use_id"):
            for row in event_rows:
                row.pad_left(2)
        transcript_rows += event_rows
    return transcript_rows


def resolve_default_home(harness: Harness) -> str:
    """Return the default home of the harness with ~ expanded and the path normalized."""
    return os.path.normpath(os.path.expanduser(harness.DEFAULT_HOME))


def find_harness(harness_name: str) -> Harness:
    """Return the harness module the name selects."""
    # The harness modules import this module, so the import waits for the call.
    from workgraph.harness import amp, antigravity, claude, codex, copilot, pi

    harnesses: dict[str, Harness] = {
        "claude": claude,
        "codex": codex,
        "pi": pi,
        "copilot": copilot,
        "amp": amp,
        "antigravity": antigravity,
    }
    return harnesses[harness_name]

"""Builders of the output of a fake harness, and readers of the spawn records."""

import json
import shlex
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from rich.text import Text

from tests.util.paths import FIXTURES_DIR
from tests.util.processes import build_journal_wait
from tests.util.workflow_files import write_workflow
from workgraph.harness.harness import AgentInvocation, InteractiveInvocation


def queue_responses(project: Path, *responses: str) -> None:
    """Queue one fake-claude response per upcoming spawn."""
    (project / "responses").write_text("\n".join(responses) + "\n")


def queue_usage_responses(project: Path, *answers: str) -> None:
    """Queue the answers of the Amp usage reads, each answer read twice, with \\n for a newline.

    A settled report needs two equal reads, so one spawn consumes two answers of the same text.
    """
    (project / "usage-responses").write_text(
        "\n".join(answer for answer in answers for _ in (0, 1)) + "\n"
    )


def queue_agent_responses(project: Path, response_key: str, *responses: str) -> None:
    """Queue fake-harness responses under one response file key; parallel spawns need their own.

    The response key is a Claude agent name, the first word of a Codex agent definition or of a
    Pi system prompt, a Codex thread id, or a Pi session id.
    """
    (project / f"responses-{response_key}").write_text("\n".join(responses) + "\n")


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


def build_response_after_the_budget_event(
    node_name: str, response: str, command: str = "true"
) -> str:
    """Return the response that ends after the budget event of the node, and after the command."""
    wait = build_journal_wait(f'"budget".*"{node_name}"')
    return "\t".join(
        [f"RUN{shlex.join(['timeout', '10', 'sh', '-c', wait])} && {command}", response]
    )


def queue_budgeted_review_responses(
    project: Path, spec_review_responses: list[str], test_review_responses: list[str]
) -> None:
    """Queue the responses of budgeted_review, in which implement costs 28 USD."""
    queue_agent_responses(project, "implementer", build_outcome_response("done", cost=28))
    queue_agent_responses(project, "spec-review", *spec_review_responses)
    queue_agent_responses(project, "test-review", *test_review_responses)


def build_codex_event(
    item_type: str, *, event_type: str = "item.completed", **item_fields: object
) -> str:
    """Build a fake codex item event of the item type, carrying the fields."""
    return json.dumps({"type": event_type, "item": {"type": item_type, **item_fields}})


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
    error_message: object = None,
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


def build_agent_invocation(**fields: Any) -> AgentInvocation:
    """Build an agent invocation with the shared test defaults, overriding them with the fields.

    The caller passes the model and the effort, which have no shared default.
    """
    defaults: dict[str, Any] = {
        "agent_node_name": "plan",
        "agent_name": "planner",
        "agent_definition": {"description": "Plans the work.", "prompt": "You are the planner."},
        "prompt": "issue #9",
        "outcomes": ["done"],
        "outcome_schema_path": Path("plan#1.schema.json"),
        "agent_directory": Path("plan#1.agent"),
    }
    return AgentInvocation(**{**defaults, **fields})


def build_interactive_invocation(agent_prompt_path: Path, **fields: Any) -> InteractiveInvocation:
    """Build an interactive invocation with the shared test defaults, overriding them with the fields."""
    defaults: dict[str, Any] = {
        "agent_name": "planner",
        "agent_definition": {"description": "Plans the work.", "prompt": "You are the planner."},
        "model": "opus",
        "effort": "high",
        "session": "session-1",
    }
    return InteractiveInvocation(agent_prompt_path=agent_prompt_path, **{**defaults, **fields})


# The instruction that precedes the outcome schema in what a Pi, Copilot, or Amp spawn receives.
OUTCOME_INSTRUCTION_TEXT = (
    "Your final message is a single JSON object and nothing else. "
    "Write no sentence before or after it, and no explanation outside it. "
    "Do not wrap it in a code fence. Put every explanation in the handoff field. "
    "The object matches this JSON schema: "
)


# What the outcome request of a node run sends on stdin.
OUTCOME_REQUEST_MESSAGE = (
    "workgraph received no outcome from your last run of this node. "
    "Either your last message was not the outcome report, "
    "or the harness stopped background work that still ran after your last message. "
    "Check the state of your work, and complete it when it is not complete. "
    "Wait until all your background work has ended. Then report your outcome."
)


# The outcome schema text that a spawn receives for the outcomes done and again.
TWO_OUTCOMES_SCHEMA_TEXT = (
    '{"type": "object", "properties": {"outcome": {"enum": ["done", "again"]}, '
    '"handoff": {"type": "string", "description": '
    '"Optional free text delivered to the next node of the workflow."}}, '
    '"required": ["outcome"]}'
)


# The outcome schema text, the agents JSON, and the agent name that a Claude spawn of each
# node of the argument_lists workflow receives.
_ARGUMENT_LISTS_SPAWN_VALUES = {
    "plan": (
        '{"type": "object", "properties": {"outcome": {"enum": ["done", "rework"]}, '
        '"handoff": {"type": "string", "description": '
        '"Optional free text delivered to the next node of the workflow."}}, '
        '"required": ["outcome"]}',
        '{"planner": {"description": "planner", "prompt": "You are the planner."}}',
        "planner",
    ),
    "build": (
        '{"type": "object", "properties": {"outcome": {"enum": ["done"]}, '
        '"handoff": {"type": "string", "description": '
        '"Optional free text delivered to the next node of the workflow."}}, '
        '"required": ["outcome"]}',
        '{"builder": {"description": "builder", "prompt": "You are the builder."}}',
        "builder",
    ),
}


def build_argument_lists_claude_argv(node_name: str) -> list[str]:
    """Build the Claude argv, without argument list items, of the plan or build node of argument_lists."""
    outcome_schema, agents_json, agent_name = _ARGUMENT_LISTS_SPAWN_VALUES[node_name]
    return [
        "-p",
        "--output-format",
        "stream-json",
        "--verbose",
        "--forward-subagent-text",
        "--json-schema",
        outcome_schema,
        "--agents",
        agents_json,
        "--agent",
        agent_name,
        "--model",
        "opus",
        "--effort",
        "high",
    ]


# The start and the end of the time window of a spawn, passed to `read_usage_cost`.
WINDOW_START = datetime(2026, 11, 24, 19, 5, 52, tzinfo=UTC)


WINDOW_END = datetime(2026, 11, 24, 19, 6, 0, tzinfo=UTC)


# The session values that a session reader ignores, by case id.
MALFORMED_SESSIONS: dict[str, Any] = {"null": None, "number": 7, "empty": ""}


def read_row_texts_and_styles(rows: Iterable[Text]) -> list[tuple[str, str]]:
    """Return the text and the style of each rendered row."""
    return [(str(row), str(row.style)) for row in rows]


def build_amp_line(line_type: str, **fields: object) -> str:
    """Build one fake Amp stream line of the type, carrying the fields."""
    return json.dumps({"type": line_type, **fields})


def build_amp_response(outcome: str, handoff: str | None = None, session: str = "T-1") -> str:
    """Build a fake Amp spawn that reports the outcome and an optional handoff in the session."""
    structured_output = {"outcome": outcome}
    if handoff is not None:
        structured_output["handoff"] = handoff
    output_text = json.dumps(structured_output)
    lines = [
        build_amp_line("system", subtype="init", session_id=session),
        build_amp_line(
            "assistant",
            message={"role": "assistant", "content": [{"type": "text", "text": output_text}]},
            session_id=session,
        ),
        build_amp_line(
            "result", subtype="success", is_error=False, result=output_text, session_id=session
        ),
    ]
    return "\t".join(lines)


def build_copilot_response(outcome: str, handoff: str | None = None, nano_aiu: int = 0) -> str:
    """Build a fake Copilot spawn that checkpoints the nano AI units and reports the outcome."""
    structured_output = {"outcome": outcome}
    if handoff is not None:
        structured_output["handoff"] = handoff
    events = [
        {"type": "session.usage_checkpoint", "data": {"totalNanoAiu": nano_aiu}},
        {"type": "assistant.message", "data": {"content": json.dumps(structured_output)}},
        {"type": "result", "sessionId": "copilot-session-1", "exitCode": 0},
    ]
    return "\t".join(json.dumps(event) for event in events)


# A fake Copilot spawn that names the session copilot-session-1, exits 0, and reports no outcome.
COPILOT_NO_OUTCOME_RESPONSE = "\t".join(
    [
        json.dumps({"type": "assistant.message", "data": {"content": "Still working."}}),
        json.dumps({"type": "result", "sessionId": "copilot-session-1", "exitCode": 0}),
    ]
)


def build_copilot_error_response(message: str, nano_aiu: int = 0) -> str:
    """Build a fake Copilot spawn that checkpoints the nano AI units, reports the error, and exits 1."""
    events = [
        {"type": "session.usage_checkpoint", "data": {"totalNanoAiu": nano_aiu}},
        {"type": "session.error", "data": {"message": message}},
        {"type": "result", "sessionId": "copilot-session-1", "exitCode": 1},
    ]
    return "\t".join([*(json.dumps(event) for event in events), "EXIT1"])


def build_pi_response(outcome: str, handoff: str | None = None, cost: object = None) -> str:
    """Build a fake Pi assistant message reporting the outcome and an optional handoff, cost."""
    structured_output = {"outcome": outcome}
    if handoff is not None:
        structured_output["handoff"] = handoff
    return build_pi_message_end(json.dumps(structured_output), cost=cost)


def build_antigravity_init(conversation_id: object) -> str:
    """Build a fake agy init event naming the conversation."""
    return json.dumps({"event": "init", "conversation_id": conversation_id})


def build_antigravity_step(step_index: object, step_type: str, state: str, **data: object) -> str:
    """Build a fake agy step_update event of the step, carrying the data."""
    step_update = {"step_index": step_index, "step_type": step_type, "state": state, **data}
    return json.dumps({"event": "step_update", "step_update": step_update})


def build_antigravity_result(status: object = "SUCCESS", **data: object) -> str:
    """Build a fake agy result event with the status, carrying the data."""
    return json.dumps({"event": "result", "result": {"status": status, **data}})


def build_antigravity_response(outcome: str, handoff: str | None = None) -> str:
    """Build a fake agy spawn that reports the outcome and an optional handoff."""
    structured_output = {"outcome": outcome}
    if handoff is not None:
        structured_output["handoff"] = handoff
    lines = [
        build_antigravity_init("agy-session-1"),
        build_antigravity_step(
            1, "agent_response", "DONE", text_delta=json.dumps(structured_output)
        ),
        build_antigravity_result(structured_output=structured_output),
    ]
    return "\t".join(lines)


HARNESS_DONE_RESPONSES = [
    pytest.param("claude", build_outcome_response("done"), id="claude"),
    pytest.param("codex", build_codex_response("done"), id="codex"),
    pytest.param("pi", build_pi_response("done"), id="pi"),
    pytest.param("copilot", build_copilot_response("done"), id="copilot"),
    pytest.param("amp", build_amp_response("done"), id="amp"),
    pytest.param("antigravity", build_antigravity_response("done"), id="antigravity"),
]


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
    # The fake harness names its call log after its executable.
    executable_name = "agy" if harness_name == "antigravity" else harness_name
    calls_text = (project / f"{executable_name}-calls.txt").read_bytes().decode()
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


def read_agent_prompts(project: Path, agent_name: str) -> list[str]:
    """Return the prompts of the spawns of the agent, in order."""
    return [
        prompt
        for argv, prompt in zip(read_spawn_argv(project), read_spawn_prompts(project), strict=True)
        if find_flag_value(argv, "--agent") == agent_name
    ]


def find_config_overrides(argv: list[str]) -> list[str]:
    """Return the value following every -c flag in the argv."""
    return [argv[index + 1] for index, argument in enumerate(argv) if argument == "-c"]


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


def build_assistant_event(*blocks: dict[str, Any]) -> str:
    return json.dumps(
        {"type": "assistant", "message": {"role": "assistant", "content": list(blocks)}}
    )


def build_text_block(text: str) -> dict[str, Any]:
    return {"type": "text", "text": text}


def build_tool_use_block(name: str, **fields: Any) -> dict[str, Any]:
    return {"type": "tool_use", "id": "toolu_01", "name": name, "input": fields}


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

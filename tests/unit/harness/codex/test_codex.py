"""Tests for the Codex harness: the argv, the result reader, the cost estimate, the session reader,
and the transcript, called without a run."""

import json
import tomllib
from functools import partial
from pathlib import Path
from typing import Any

import pytest

from tests.util.harness_output import (
    MALFORMED_SESSIONS,
    WINDOW_END,
    WINDOW_START,
    build_agent_invocation,
    build_codex_event,
    build_codex_response,
    build_codex_thread_event,
    build_codex_usage,
    build_interactive_invocation,
    find_config_overrides,
    find_flag_value,
    read_row_texts_and_styles,
    read_transcript,
)
from workgraph.harness import codex
from workgraph.harness.harness import FileArgument, NodeFailure

build_invocation = partial(build_agent_invocation, model="opus", effort="high")
USAGE_EVENT = build_codex_usage(
    input_tokens=100_000,
    cached_input_tokens=80_000,
    output_tokens=10_000,
    reasoning_output_tokens=4_000,
)
CUMULATIVE_USAGE_EVENT = build_codex_usage(
    input_tokens=200_000,
    cached_input_tokens=160_000,
    output_tokens=20_000,
    reasoning_output_tokens=8_000,
)
DONE_MESSAGE = build_codex_response("done")
THOUSANDS_OF_TOKENS_USAGE = {
    "input_tokens": 3_000,
    "cached_input_tokens": 1_000,
    "cache_write_input_tokens": 1_000,
    "output_tokens": 1_000,
}
MILLIONS_OF_TOKENS_USAGE = {
    "input_tokens": 4_000_000,
    "cached_input_tokens": 1_000_000,
    "cache_write_input_tokens": 1_000_000,
    "output_tokens": 1_000_000,
}
RECOVERED_CONNECTION_DROP_STDOUT_LINES = [
    build_codex_thread_event("01a24d99-6906-7ef1-a35c-95176e830be4"),
    json.dumps({"type": "turn.started"}),
    *[
        json.dumps(
            {
                "type": "error",
                "message": (
                    f"Reconnecting... {attempt}/5 (stream disconnected before completion: "
                    "URL error: Proxy connection failed: HTTP CONNECT failed with status 502)"
                ),
            }
        )
        for attempt in (2, 3, 4)
    ],
    build_codex_response("done", "result: pass"),
    build_codex_usage(
        input_tokens=13_883,
        cached_input_tokens=10_624,
        cache_write_input_tokens=0,
        output_tokens=23,
        reasoning_output_tokens=0,
    ),
]


def read_estimated_result(
    model: str, usage: object, home_mount_source: Path | None = None
) -> tuple[Any, float]:
    """Return the structured output and the estimated cost of a done spawn with the usage."""
    invocation = build_invocation(model=model, home_mount_source=home_mount_source)
    stdout_lines = [DONE_MESSAGE, json.dumps({"type": "turn.completed", "usage": usage})]
    return codex.read_result(invocation, stdout_lines)


def test_the_interactive_codex_arguments_resume_the_session_with_the_developer_instructions_of_a_file(
    tmp_path: Path,
) -> None:
    instructions_path = tmp_path / "plan.take-over.codex"
    arguments = codex.build_interactive_arguments(build_interactive_invocation(instructions_path))
    assert arguments == [
        "resume",
        "--no-daemon",
        "--model",
        "opus",
        "-c",
        'model_reasoning_effort="high"',
        "-c",
        FileArgument("developer_instructions=", instructions_path),
        "session-1",
    ]
    assert instructions_path.read_text() == '"You are the planner."'


def test_the_interactive_home_variable_of_codex_names_the_harness_home() -> None:
    home_variable = codex.build_interactive_home_variable(Path("/srv/codex-home"))
    assert home_variable == ("CODEX_HOME", "/srv/codex-home")


def test_workgraph_writes_the_strict_codex_schema_to_the_invocation_path_and_leaves_it(
    tmp_path: Path,
) -> None:
    schema_path = tmp_path / "plan#1.schema.json"
    schema_path.write_text("stale")
    with codex.build_argv(build_invocation(outcome_schema_path=schema_path)) as argv:
        assert find_flag_value(argv, "--output-schema") == str(schema_path)
    schema = json.loads(schema_path.read_text())
    assert schema["required"] == ["outcome", "handoff"]
    assert schema["additionalProperties"] is False


def test_a_codex_schema_path_in_a_missing_directory_is_a_spawn_failure(tmp_path: Path) -> None:
    schema_path = tmp_path / "missing" / "plan#1.schema.json"
    invocation = build_invocation(outcome_schema_path=schema_path)
    with pytest.raises(NodeFailure) as failure, codex.build_argv(invocation):
        pass
    assert str(failure.value) == (
        f"node 'plan': spawn failure: [Errno 2] No such file or directory: '{schema_path}'"
    )
    assert failure.value.cost == 0.0


@pytest.mark.parametrize(
    "arguments",
    [[], ["--skip-git-repo-check", "--sandbox", "workspace-write"]],
    ids=["empty list", "list with items"],
)
def test_a_fresh_codex_argv_holds_the_arguments_of_workgraph_then_the_fresh_argument_list_before_the_stdin_prompt(
    tmp_path: Path, arguments: list[str]
) -> None:
    schema_path = tmp_path / "plan#1.schema.json"
    invocation = build_invocation(
        model="gpt-5",
        outcomes=["done", "again"],
        agent_definition={
            "description": "Plans the work.",
            "prompt": "You are the planner.",
            "tools": "Read, Grep",
        },
        outcome_schema_path=schema_path,
        arguments=arguments,
        resume_arguments=["--resume-item"],
    )
    with codex.build_argv(invocation) as argv:
        pass
    assert argv == [
        "codex",
        "exec",
        "--json",
        "--model",
        "gpt-5",
        "--effort",
        "high",
        "-c",
        'developer_instructions="You are the planner."',
        "--output-schema",
        str(schema_path),
        *arguments,
        "-",
    ]
    assert json.loads(schema_path.read_text()) == {
        "type": "object",
        "properties": {
            "outcome": {"enum": ["done", "again"]},
            "handoff": {
                "type": ["string", "null"],
                "description": "Optional free text delivered to the next node of the workflow.",
            },
        },
        "required": ["outcome", "handoff"],
        "additionalProperties": False,
    }


@pytest.mark.parametrize(
    "resume_arguments",
    [[], ["--skip-git-repo-check", "--sandbox", "workspace-write"]],
    ids=["empty list", "list with items"],
)
def test_a_resumed_codex_argv_holds_the_resume_argument_list_then_the_session_before_the_stdin_prompt(
    tmp_path: Path, resume_arguments: list[str]
) -> None:
    schema_path = tmp_path / "plan#1.schema.json"
    invocation = build_invocation(
        model="gpt-5",
        session="session-1",
        outcome_schema_path=schema_path,
        arguments=["--fresh-item"],
        resume_arguments=resume_arguments,
    )
    with codex.build_argv(invocation) as argv:
        pass
    assert argv == [
        "codex",
        "exec",
        "--json",
        "--model",
        "gpt-5",
        "--effort",
        "high",
        "-c",
        'developer_instructions="You are the planner."',
        "--output-schema",
        str(schema_path),
        *resume_arguments,
        "-C",
        ".",
        "resume",
        "session-1",
        "-",
    ]


def test_codex_developer_instructions_survive_toml_parsing(project: Path) -> None:
    invocation = build_invocation(
        agent_definition={"prompt": 'You are the planner.\nUse "quotes" and é.'}
    )
    with codex.build_argv(invocation) as argv:
        pass
    [override] = [
        value
        for value in find_config_overrides(argv)
        if value.startswith("developer_instructions=")
    ]
    assert tomllib.loads(override) == {
        "developer_instructions": 'You are the planner.\nUse "quotes" and é.'
    }


def test_workgraph_estimates_the_cost_of_a_codex_spawn_from_its_usage() -> None:
    stdout_lines = [build_codex_thread_event("thread-1"), DONE_MESSAGE, USAGE_EVENT]
    structured_output, cost = codex.read_result(build_invocation(model="gpt-5.4"), stdout_lines)
    assert structured_output == {"outcome": "done", "handoff": None}
    assert cost == pytest.approx(0.22)


@pytest.mark.parametrize(
    ("stdout_lines", "expected_output"),
    [
        ([DONE_MESSAGE], {"outcome": "done", "handoff": None}),
        (
            [build_codex_response("again", "Early."), build_codex_response("done", "Plan.")],
            {"outcome": "done", "handoff": "Plan."},
        ),
        ([build_codex_event("agent_message", text="not json")], None),
    ],
    ids=["one message", "two messages", "not json"],
)
def test_workgraph_reads_the_structured_output_of_the_last_codex_agent_message(
    stdout_lines: list[str], expected_output: dict[str, Any] | None
) -> None:
    assert codex.read_result(build_invocation(model="gpt-5.4"), stdout_lines) == (
        expected_output,
        0.0,
    )


@pytest.mark.parametrize(
    ("previous_cost", "thread_id", "usage_event", "expected_cost"),
    [
        (0.22, "plan-1", CUMULATIVE_USAGE_EVENT, 0.22),
        (0.22, "plan-2", CUMULATIVE_USAGE_EVENT, 0.44),
        (0.5, "plan-1", USAGE_EVENT, 0.0),
    ],
    ids=["same session", "another session", "usage under the previous cost"],
)
def test_workgraph_counts_what_the_session_gained_as_the_cost_of_a_resumed_codex_spawn(
    previous_cost: float, thread_id: str, usage_event: str, expected_cost: float
) -> None:
    invocation = build_invocation(model="gpt-5.4", session="plan-1", previous_cost=previous_cost)
    stdout_lines = [build_codex_thread_event(thread_id), DONE_MESSAGE, usage_event]
    structured_output, cost = codex.read_result(invocation, stdout_lines)
    assert structured_output == {"outcome": "done", "handoff": None}
    assert cost == pytest.approx(expected_cost)


@pytest.mark.parametrize(
    ("stdout_lines", "expected_message", "expected_agent_error_message"),
    [
        (
            [json.dumps({"type": "turn.failed", "error": {"message": "boom"}})],
            "node 'plan': agent reported an error: boom",
            "boom",
        ),
        (
            [json.dumps({"type": "turn.failed", "error": "boom"})],
            "node 'plan': agent reported an error: boom",
            "boom",
        ),
        (
            [json.dumps({"type": "turn.failed", "error": None})],
            "node 'plan': agent reported an error: None",
            None,
        ),
        (
            [
                json.dumps({"type": "turn.failed", "error": {"message": "first"}}),
                json.dumps({"type": "turn.failed", "error": {"message": "second"}}),
            ],
            "node 'plan': agent reported an error: first",
            "first",
        ),
        (
            [json.dumps({"type": "turn.failed", "error": {"message": "boom"}}), DONE_MESSAGE],
            "node 'plan': agent reported an error: boom",
            "boom",
        ),
        (
            [json.dumps({"type": "turn.failed", "message": "top", "error": {"message": "boom"}})],
            "node 'plan': agent reported an error: boom",
            "boom",
        ),
        (
            [json.dumps({"type": "turn.failed", "error": {}})],
            "node 'plan': agent reported an error: None",
            None,
        ),
        (
            [json.dumps({"type": "turn.failed", "error": {"message": 5}})],
            "node 'plan': agent reported an error: 5",
            None,
        ),
    ],
    ids=[
        "turn failed with an error object",
        "turn failed with an error string",
        "turn failed with a null error",
        "two turn failed events",
        "turn failed then agent message",
        "turn failed with a top-level message",
        "turn failed with an error object without a message",
        "turn failed with a number message",
    ],
)
def test_workgraph_fails_with_the_first_error_message_of_the_codex_stdout(
    stdout_lines: list[str], expected_message: str, expected_agent_error_message: str | None
) -> None:
    with pytest.raises(NodeFailure) as failure:
        codex.read_result(build_invocation(), stdout_lines)
    assert str(failure.value) == expected_message
    assert failure.value.agent_error_message == expected_agent_error_message
    assert failure.value.cost == 0.0


@pytest.mark.parametrize(
    ("session", "stdout_lines", "expected_output", "expected_cost"),
    [
        (
            None,
            RECOVERED_CONNECTION_DROP_STDOUT_LINES,
            {"outcome": "done", "handoff": "result: pass"},
            0.0111485,
        ),
        (
            "01a24d99-6906-7ef1-a35c-95176e830be4",
            RECOVERED_CONNECTION_DROP_STDOUT_LINES,
            {"outcome": "done", "handoff": "result: pass"},
            0.0111485,
        ),
        (
            None,
            [
                DONE_MESSAGE,
                USAGE_EVENT,
                json.dumps({"type": "error", "message": "Reconnecting... 2/5 (x)"}),
            ],
            {"outcome": "done", "handoff": None},
            0.22,
        ),
    ],
    ids=["fresh", "resumed", "error event after the turn"],
)
def test_workgraph_reads_the_outcome_of_a_codex_stdout_with_error_events(
    session: str | None,
    stdout_lines: list[str],
    expected_output: dict[str, Any],
    expected_cost: float,
) -> None:
    invocation = build_invocation(model="gpt-5.4", session=session)
    structured_output, cost = codex.read_result(invocation, stdout_lines)
    assert structured_output == expected_output
    assert cost == pytest.approx(expected_cost)


@pytest.mark.parametrize(
    ("stdout_lines", "expected_message"),
    [
        (
            [
                build_codex_thread_event("01a24d99-6906-7ef1-a35c-95176e830be4"),
                json.dumps({"type": "turn.started"}),
                json.dumps(
                    {
                        "type": "error",
                        "message": "Reconnecting... 2/5 (workspace routing discovery failed)",
                    }
                ),
                json.dumps({"type": "error", "message": "workspace routing discovery failed"}),
                json.dumps(
                    {
                        "type": "turn.failed",
                        "error": {"message": "workspace routing discovery failed"},
                    }
                ),
            ],
            "node 'plan': agent reported an error: workspace routing discovery failed",
        ),
        (
            [
                json.dumps({"type": "error", "message": "Reconnecting... 2/5 (x)"}),
                json.dumps({"type": "error", "message": "Reconnecting... 3/5 (x)"}),
                json.dumps({"type": "turn.completed"}),
            ],
            "node 'plan': agent output holds no agent message",
        ),
    ],
    ids=["turn failed after error events", "error events without an agent message"],
)
def test_workgraph_takes_no_failure_message_from_a_codex_error_event(
    stdout_lines: list[str], expected_message: str
) -> None:
    with pytest.raises(NodeFailure) as failure:
        codex.read_result(build_invocation(), stdout_lines)
    assert str(failure.value) == expected_message
    assert failure.value.cost == 0.0


@pytest.mark.parametrize(
    "stdout_lines",
    [
        [json.dumps({"type": "item.completed", "item": None})],
        [build_codex_event("agent_message")],
        [build_codex_event("agent_message", text=5)],
        [json.dumps({"type": "turn.completed"})],
        ["not json"],
        [],
    ],
    ids=["null item", "no text", "number text", "turn completed alone", "not json", "no line"],
)
def test_workgraph_fails_on_a_codex_stdout_without_an_agent_message(
    stdout_lines: list[str],
) -> None:
    with pytest.raises(NodeFailure) as failure:
        codex.read_result(build_invocation(), stdout_lines)
    assert str(failure.value) == "node 'plan': agent output holds no agent message"
    assert failure.value.cost == 0.0


@pytest.mark.parametrize(
    ("stdout_lines", "expected_message"),
    [
        ([USAGE_EVENT], "node 'plan': agent output holds no agent message"),
        (
            [json.dumps({"type": "turn.failed", "error": {"message": "boom"}}), USAGE_EVENT],
            "node 'plan': agent reported an error: boom",
        ),
    ],
    ids=["no agent message", "turn failed"],
)
def test_workgraph_puts_the_estimated_cost_of_a_failed_codex_spawn_in_its_failure(
    stdout_lines: list[str], expected_message: str
) -> None:
    with pytest.raises(NodeFailure) as failure:
        codex.read_result(build_invocation(model="gpt-5.4"), stdout_lines)
    assert str(failure.value) == expected_message
    assert failure.value.cost == pytest.approx(0.22)


@pytest.mark.parametrize(
    ("auth_mode", "cost"),
    [("chatgpt", 0.0244), ("apikey", 0.0294), (None, 0.0294)],
    ids=["chatgpt", "apikey", "no auth file"],
)
def test_workgraph_prices_codex_cache_writes_by_the_login(
    home: Path, auth_mode: str | None, cost: float
) -> None:
    if auth_mode is not None:
        auth_file = home / ".codex" / "auth.json"
        auth_file.parent.mkdir()
        auth_file.write_text(json.dumps({"auth_mode": auth_mode}))
    structured_output, estimated_cost = read_estimated_result(
        "gpt-5.6-sol", THOUSANDS_OF_TOKENS_USAGE
    )
    assert structured_output == {"outcome": "done", "handoff": None}
    assert estimated_cost == pytest.approx(cost)


@pytest.mark.parametrize("auth_text", ["not json", "[]", "{}"])
def test_workgraph_prices_codex_cache_writes_as_an_api_key_login_without_a_login_mode(
    home: Path, auth_text: str
) -> None:
    auth_file = home / ".codex" / "auth.json"
    auth_file.parent.mkdir()
    auth_file.write_text(auth_text)
    structured_output, cost = read_estimated_result("gpt-5.6-sol", THOUSANDS_OF_TOKENS_USAGE)
    assert structured_output == {"outcome": "done", "handoff": None}
    assert cost == pytest.approx(0.0294)


@pytest.mark.parametrize(
    ("mount_auth_mode", "home_auth_mode", "cost"),
    [("chatgpt", "apikey", 0.0244), ("apikey", "chatgpt", 0.0294), (None, "chatgpt", 0.0294)],
    ids=["chatgpt", "apikey", "no auth file"],
)
def test_workgraph_prices_codex_cache_writes_by_the_login_in_the_home_mount_source(
    tmp_path: Path, home: Path, mount_auth_mode: str | None, home_auth_mode: str, cost: float
) -> None:
    home_auth_file = home / ".codex" / "auth.json"
    home_auth_file.parent.mkdir()
    home_auth_file.write_text(json.dumps({"auth_mode": home_auth_mode}))
    home_mount_source = tmp_path / "codex-home"
    home_mount_source.mkdir()
    if mount_auth_mode is not None:
        (home_mount_source / "auth.json").write_text(json.dumps({"auth_mode": mount_auth_mode}))
    structured_output, estimated_cost = read_estimated_result(
        "gpt-5.6-sol", THOUSANDS_OF_TOKENS_USAGE, home_mount_source
    )
    assert structured_output == {"outcome": "done", "handoff": None}
    assert estimated_cost == pytest.approx(cost)


def test_workgraph_prices_the_cached_input_of_a_codex_pro_model() -> None:
    cached_only = {"input_tokens": 1_000_000, "cached_input_tokens": 1_000_000, "output_tokens": 0}
    structured_output, cost = read_estimated_result("gpt-5.5-pro", cached_only)
    assert structured_output == {"outcome": "done", "handoff": None}
    assert cost == pytest.approx(30.0)


@pytest.mark.parametrize(
    ("model", "cost"),
    [
        ("gpt-6.3-astra", 66.40),
        ("gpt-6.2-sol", 16.60),
        ("gpt-6.2-astra", 66.40),
        ("gpt-6.1-sol", 16.60),
        ("gpt-6.1-terra", 8.30),
    ],
)
def test_workgraph_prices_the_usage_of_the_codex_gpt_6_models(model: str, cost: float) -> None:
    structured_output, estimated_cost = read_estimated_result(model, MILLIONS_OF_TOKENS_USAGE)
    assert structured_output == {"outcome": "done", "handoff": None}
    assert estimated_cost == pytest.approx(cost)


@pytest.mark.parametrize(
    ("alias", "cost"),
    [
        ("gpt-5.6", 33.40),
        ("gpt-daybreak-blue-latest", 33.40),
        ("gpt-daybreak-red-latest", 116.875),
    ],
)
def test_workgraph_prices_a_codex_alias_as_its_model(alias: str, cost: float) -> None:
    structured_output, estimated_cost = read_estimated_result(alias, MILLIONS_OF_TOKENS_USAGE)
    assert structured_output == {"outcome": "done", "handoff": None}
    assert estimated_cost == pytest.approx(cost)


@pytest.mark.parametrize(
    ("model", "usage"),
    [
        ("unknown-model", {"input_tokens": 100, "output_tokens": 10}),
        ("gpt-5.4", None),
        ("gpt-5.4", {"output_tokens": 10}),
        ("gpt-5.4", {"input_tokens": "many", "output_tokens": 10}),
        ("gpt-5.4", {"input_tokens": -1, "output_tokens": 10}),
        ("gpt-5.4", {"input_tokens": 10, "cached_input_tokens": 20, "output_tokens": 10}),
        ("gpt-5.4", {"input_tokens": float("inf"), "output_tokens": 10}),
        ("gpt-5.4", {"input_tokens": float("nan"), "output_tokens": 10}),
        ("gpt-5.4", {"input_tokens": 10**400, "output_tokens": 10}),
        ("gpt-5.4", {"input_tokens": 1e308, "output_tokens": 10}),
    ],
    ids=[
        "unknown model",
        "no usage",
        "missing count",
        "non-numeric",
        "negative",
        "over-cached",
        "infinite count",
        "NaN count",
        "400-digit count",
        "infinite estimate",
    ],
)
def test_workgraph_estimates_zero_for_an_unknown_codex_model_or_an_invalid_usage(
    model: str, usage: object
) -> None:
    assert read_estimated_result(model, usage) == ({"outcome": "done", "handoff": None}, 0.0)


def test_workgraph_counts_no_codex_cost_outside_the_stdout() -> None:
    assert (
        codex.read_usage_cost(build_invocation(), ["codex"], "plan-1", WINDOW_START, WINDOW_END)
        == 0.0
    )


CODEX_SESSION_EVENT = build_codex_thread_event("thread-1")


@pytest.mark.parametrize(
    ("stdout_lines", "session"),
    [
        ([build_codex_thread_event("thread-1")], "thread-1"),
        (
            [build_codex_thread_event("thread-1"), build_codex_thread_event("thread-2")],
            "thread-2",
        ),
        ([json.dumps({"type": "thread.started"})], None),
        ([json.dumps({"type": "turn.completed", "thread_id": "thread-1"})], None),
        (["not json"], None),
        *[([build_codex_thread_event(session)], None) for session in MALFORMED_SESSIONS.values()],
        *[
            ([CODEX_SESSION_EVENT, build_codex_thread_event(session)], "thread-1")
            for session in MALFORMED_SESSIONS.values()
        ],
    ],
    ids=[
        "one",
        "last of several",
        "no thread id",
        "another event",
        "not json",
        *MALFORMED_SESSIONS,
        *[f"string then {case_name}" for case_name in MALFORMED_SESSIONS],
    ],
)
def test_workgraph_reads_the_codex_session_from_the_last_thread_started_event(
    stdout_lines: list[str], session: str | None
) -> None:
    assert codex.read_session(stdout_lines) == session


def test_workgraph_renders_each_codex_web_search_as_one_bold_row() -> None:
    web_search_stdout = read_transcript("web_search_codex")
    expected_rows = [
        (
            "I’ll search for the official Python 3.13 release notes, then open the specified page.",
            "",
        ),
        ("▸ web_search: Python 3.13 release notes official", "bold"),
        ("▸ web_search: https://docs.python.org/3.13/whatsnew/3.13.html", "bold"),
        (
            "Python’s official release notes say Python 3.13 introduced a new interactive "
            "interpreter, experimental free-threaded mode and JIT support, plus standard library "
            "and typing changes. [Python 3.13 release notes]"
            "(https://docs.python.org/3.13/whatsnew/3.13.html)",
            "",
        ),
    ]
    rows = codex.render_transcript(web_search_stdout.splitlines())
    assert read_row_texts_and_styles(rows) == expected_rows


@pytest.mark.parametrize(
    ("status", "result", "error"),
    [
        ("completed", {"content": [{"type": "text", "text": "What's New In Python 3.13"}]}, None),
        ("failed", None, {"message": "search_service is unavailable"}),
    ],
    ids=["completed", "failed"],
)
def test_workgraph_renders_the_completed_event_of_a_codex_mcp_tool_call_as_one_bold_row(
    status: str, result: dict[str, Any] | None, error: dict[str, str] | None
) -> None:
    line = build_codex_event(
        "mcp_tool_call",
        id="item_1",
        server="codex_apps",
        tool="search_service.web_run",
        arguments={"query": "Python 3.13 release notes"},
        result=result,
        error=error,
        status=status,
    )
    assert read_row_texts_and_styles(codex.render_transcript([line])) == [
        ("▸ mcp_tool_call: codex_apps.search_service.web_run", "bold")
    ]


def test_workgraph_renders_the_codex_mcp_tool_call_stream_in_event_order() -> None:
    mcp_tool_call_stdout = read_transcript("mcp_tool_call_codex")
    expected_rows = [
        ("Searching the Python 3.13 release notes.", ""),
        ("▸ mcp_tool_call: codex_apps.search_service.web_run", "bold"),
        ("Python 3.13 adds a new interactive interpreter.", ""),
    ]
    rows = codex.render_transcript(mcp_tool_call_stdout.splitlines())
    assert read_row_texts_and_styles(rows) == expected_rows


def test_workgraph_renders_the_codex_plan_stream_in_event_order() -> None:
    rows = codex.render_transcript(read_transcript("plan_codex").splitlines())
    assert read_row_texts_and_styles(rows) == [
        ("▸ command_execution: bash -lc ls", "bold"),
        ("Reading run.py.", ""),
        ("Done.", ""),
        ("Now editing.", ""),
        ('{"note": "prose that is a JSON object"}', ""),
        ("▸ file_change: src/workgraph/run.py", "bold"),
        ("Plan.", ""),
        ("Two steps.", ""),
    ]


def test_workgraph_renders_every_new_codex_line_in_a_followed_view() -> None:
    stdout_lines = [
        build_codex_event("agent_message", text="Reading run.py."),
        build_codex_event("command_execution", event_type="item.started", command="bash -lc ls"),
    ]
    assert codex.count_followed_lines(stdout_lines) == (2, 2)

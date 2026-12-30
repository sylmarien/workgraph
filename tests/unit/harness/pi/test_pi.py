"""Tests for the Pi harness: the argv, the result reader, the session reader, and the transcript,
called without a run."""

import json
from functools import partial
from pathlib import Path
from typing import Any

import pytest

from tests.util.harness_output import (
    MALFORMED_SESSIONS,
    OUTCOME_INSTRUCTION_TEXT,
    TWO_OUTCOMES_SCHEMA_TEXT,
    WINDOW_END,
    WINDOW_START,
    build_agent_invocation,
    build_interactive_invocation,
    build_pi_cache_warm_event,
    build_pi_compaction_event,
    build_pi_message_end,
    build_pi_response,
    build_pi_session_event,
    build_pi_tool_event,
    read_row_texts_and_styles,
    read_transcript,
)
from workgraph.harness import pi
from workgraph.harness.harness import FileArgument, NodeFailure

build_invocation = partial(build_agent_invocation, model="opus", effort="high")


def test_the_interactive_pi_arguments_open_the_session_with_the_system_prompt_of_a_file(
    tmp_path: Path,
) -> None:
    prompt_path = tmp_path / "plan.take-over.pi"
    invocation = build_interactive_invocation(
        prompt_path, agent_definition={"prompt": "You are the planner.\n\n"}
    )
    arguments = pi.build_interactive_arguments(invocation)
    assert arguments == [
        "--model",
        "opus",
        "--thinking",
        "high",
        "--system-prompt",
        FileArgument("", prompt_path),
        "--session",
        "session-1",
    ]
    assert prompt_path.read_text() == "You are the planner.\n\n"


def test_the_interactive_home_variable_of_pi_names_the_harness_home() -> None:
    home_variable = pi.build_interactive_home_variable(Path("/srv/pi-home"))
    assert home_variable == ("PI_CODING_AGENT_DIR", "/srv/pi-home")


@pytest.mark.parametrize("session", [None, "sess-1"], ids=["fresh", "resumed"])
def test_no_pi_argv_holds_the_prompt_or_a_separator(session: str | None) -> None:
    invocation = build_invocation(prompt="issue #9", session=session)
    with pi.build_argv(invocation) as argv:
        pass
    assert "issue #9" not in argv
    assert "--" not in argv


@pytest.mark.parametrize(
    "arguments",
    [[], ["--tools", "read,bash"]],
    ids=["empty list", "list with items"],
)
def test_a_fresh_pi_argv_holds_the_arguments_of_workgraph_then_the_fresh_argument_list(
    arguments: list[str],
) -> None:
    invocation = build_invocation(
        outcomes=["done", "again"],
        agent_definition={
            "description": "Plans the work.",
            "prompt": "You are the planner.",
            "tools": "Read, Grep",
        },
        arguments=arguments,
        resume_arguments=["--resume-item"],
    )
    with pi.build_argv(invocation) as argv:
        pass
    assert argv == [
        "pi",
        "--mode",
        "json",
        "--model",
        "opus",
        "--thinking",
        "high",
        "--system-prompt",
        "You are the planner.",
        "--append-system-prompt",
        OUTCOME_INSTRUCTION_TEXT + TWO_OUTCOMES_SCHEMA_TEXT,
        *arguments,
    ]


@pytest.mark.parametrize(
    "resume_arguments",
    [[], ["--no-tools"]],
    ids=["empty list", "list with items"],
)
def test_a_resumed_pi_argv_holds_the_session_then_the_resume_argument_list(
    resume_arguments: list[str],
) -> None:
    invocation = build_invocation(
        outcomes=["done", "again"],
        session="sess-1",
        arguments=["--fresh-item"],
        resume_arguments=resume_arguments,
    )
    with pi.build_argv(invocation) as argv:
        pass
    assert argv == [
        "pi",
        "--mode",
        "json",
        "--model",
        "opus",
        "--thinking",
        "high",
        "--system-prompt",
        "You are the planner.",
        "--append-system-prompt",
        OUTCOME_INSTRUCTION_TEXT + TWO_OUTCOMES_SCHEMA_TEXT,
        "--session",
        "sess-1",
        *resume_arguments,
    ]


PI_SESSION_EVENT = build_pi_session_event("pi-session-1")


@pytest.mark.parametrize(
    ("stdout_lines", "session"),
    [
        ([PI_SESSION_EVENT], "pi-session-1"),
        ([PI_SESSION_EVENT, build_pi_session_event("pi-session-2")], "pi-session-2"),
        ([json.dumps({"type": "session"})], None),
        ([json.dumps({"type": "agent_start", "id": "pi-session-1"})], None),
        (["not json"], None),
        *[([build_pi_session_event(session)], None) for session in MALFORMED_SESSIONS.values()],
        *[
            ([PI_SESSION_EVENT, build_pi_session_event(session)], "pi-session-1")
            for session in MALFORMED_SESSIONS.values()
        ],
    ],
    ids=[
        "one",
        "last of several",
        "no id",
        "another record",
        "not json",
        *MALFORMED_SESSIONS,
        *[f"string then {case_name}" for case_name in MALFORMED_SESSIONS],
    ],
)
def test_workgraph_reads_the_pi_session_from_the_last_session_header(
    stdout_lines: list[str], session: str | None
) -> None:
    assert pi.read_session(stdout_lines) == session


def test_workgraph_sums_every_pi_message_compaction_and_cache_warm_cost_and_reads_the_last_outcome() -> (
    None
):
    stdout_lines = [
        PI_SESSION_EVENT,
        build_pi_message_end("Reading.", cost=0.1),
        build_pi_tool_event("bash", command="ls"),
        build_pi_message_end('{"outcome": "done"}', cost=5, role="user"),
        build_pi_compaction_event(0.05),
        build_pi_response("done", "Plan.", cost=0.2),
        build_pi_cache_warm_event(0.05),
    ]
    invocation = build_invocation(session="pi-session-1", previous_cost=1.0)
    structured_output, cost = pi.read_result(invocation, stdout_lines)
    assert structured_output == {"outcome": "done", "handoff": "Plan."}
    assert cost == pytest.approx(0.4)


def test_workgraph_reads_the_pi_handoff_from_the_last_assistant_message() -> None:
    stdout_lines = [
        build_pi_response("done", "Early."),
        build_pi_tool_event("bash", command="ls"),
        build_pi_response("done", "Plan."),
    ]
    assert pi.read_result(build_invocation(), stdout_lines) == (
        {"outcome": "done", "handoff": "Plan."},
        0,
    )


def test_workgraph_joins_the_text_blocks_of_the_last_pi_assistant_message() -> None:
    stdout_lines = [build_pi_message_end('{"outcome"', ': "done"}')]
    assert pi.read_result(build_invocation(), stdout_lines) == ({"outcome": "done"}, 0)


def build_message_end_of_content(content: object) -> str:
    return json.dumps({"type": "message_end", "message": {"role": "assistant", "content": content}})


@pytest.mark.parametrize(
    "last_message",
    [
        build_pi_message_end('```json\n{"outcome": "done"}\n```'),
        build_pi_message_end("Finished the plan."),
        build_message_end_of_content("not a list"),
        build_message_end_of_content(["not an object"]),
        build_message_end_of_content([{"type": "text", "text": 7}]),
    ],
    ids=["fenced", "prose", "content not a list", "block not an object", "text not a string"],
)
def test_workgraph_reads_no_structured_output_from_a_last_pi_message_that_is_not_a_json_object(
    last_message: str,
) -> None:
    structured_output, cost = pi.read_result(build_invocation(), [last_message])
    assert structured_output is None
    assert cost == 0


@pytest.mark.parametrize(
    "usage",
    [
        None,
        {},
        {"cost": None},
        {"cost": {}},
        {"cost": {"total": "0.4"}},
        {"cost": {"total": True}},
        {"cost": {"total": -0.5}},
        {"cost": {"total": float("nan")}},
        {"cost": {"total": float("inf")}},
        {"cost": {"total": float("-inf")}},
        {"cost": {"total": 10**400}},
    ],
    ids=[
        "usage null",
        "no cost",
        "cost null",
        "no total",
        "string total",
        "boolean total",
        "negative total",
        "NaN total",
        "Infinity total",
        "-Infinity total",
        "400-digit total",
    ],
)
def test_workgraph_counts_a_malformed_pi_cost_total_as_zero(usage: Any) -> None:
    message_end = json.loads(build_pi_message_end('{"outcome": "done"}'))
    message_end["message"]["usage"] = usage
    structured_output, cost = pi.read_result(build_invocation(), [json.dumps(message_end)])
    assert structured_output == {"outcome": "done"}
    assert cost == 0


def test_workgraph_sums_the_finite_pi_costs_around_a_nan_cost_total() -> None:
    stdout_lines = [
        build_pi_message_end("Working.", cost=0.3),
        build_pi_response("done", cost=float("nan")),
    ]
    structured_output, cost = pi.read_result(build_invocation(), stdout_lines)
    assert structured_output == {"outcome": "done"}
    assert cost == pytest.approx(0.3)


def test_workgraph_counts_a_pi_compaction_without_a_result_as_zero() -> None:
    compaction_event = json.dumps({"type": "compaction_end", "aborted": True})
    stdout_lines = [compaction_event, build_pi_response("done")]
    assert pi.read_result(build_invocation(), stdout_lines) == ({"outcome": "done"}, 0)


@pytest.mark.parametrize(
    ("entry_appended_line", "cost"),
    [
        (build_pi_cache_warm_event(0.05), 0.25),
        (
            json.dumps(
                {
                    "type": "entry_appended",
                    "entry": {"type": "usage", "kind": "probe", "usage": {"cost": {"total": 0.05}}},
                }
            ),
            0.25,
        ),
        (build_pi_cache_warm_event("0.4"), 0.2),
        (build_pi_cache_warm_event(True), 0.2),
        (build_pi_cache_warm_event(-0.5), 0.2),
        (build_pi_cache_warm_event(float("nan")), 0.2),
        (build_pi_cache_warm_event(float("inf")), 0.2),
        (build_pi_cache_warm_event(10**400), 0.2),
        (
            json.dumps(
                {"type": "entry_appended", "entry": {"type": "usage", "kind": "cache_warm"}}
            ),
            0.2,
        ),
        (
            json.dumps(
                {
                    "type": "entry_appended",
                    "entry": {"type": "message", "usage": {"cost": {"total": 0.05}}},
                }
            ),
            0.2,
        ),
        (
            json.dumps(
                {
                    "type": "message_update",
                    "entry": {"type": "usage", "usage": {"cost": {"total": 0.05}}},
                }
            ),
            0.2,
        ),
        (json.dumps({"type": "entry_appended", "entry": "not an object"}), 0.2),
        (json.dumps({"type": "entry_appended"}), 0.2),
    ],
    ids=[
        "cache warm",
        "usage entry of kind probe",
        "string cost",
        "boolean cost",
        "negative cost",
        "NaN cost",
        "Infinity cost",
        "400-digit cost",
        "cache warm without usage",
        "message entry",
        "usage entry of another event type",
        "entry not an object",
        "no entry",
    ],
)
def test_workgraph_adds_the_valid_cost_of_a_pi_entry_appended_event_only_for_a_usage_entry(
    entry_appended_line: str, cost: float
) -> None:
    stdout_lines = [entry_appended_line, build_pi_response("done", cost=0.2)]
    structured_output, summed_cost = pi.read_result(build_invocation(), stdout_lines)
    assert structured_output == {"outcome": "done"}
    assert summed_cost == pytest.approx(cost)


@pytest.mark.parametrize("stop_reason", ["error", "aborted"])
def test_workgraph_fails_on_a_last_pi_assistant_message_that_stopped_with_an_error(
    stop_reason: str,
) -> None:
    stdout_lines = [
        build_pi_message_end("Working.", cost=0.1),
        build_pi_cache_warm_event(0.05),
        build_pi_message_end("", cost=0.2, stop_reason=stop_reason, error_message="rate limited"),
    ]
    with pytest.raises(NodeFailure) as failure:
        pi.read_result(build_invocation(), stdout_lines)
    assert str(failure.value) == "node 'plan': agent reported an error: rate limited"
    assert failure.value.cost == pytest.approx(0.35)
    assert failure.value.agent_error_message == "rate limited"


@pytest.mark.parametrize(
    ("error_message", "failure_text"),
    [
        (None, "node 'plan': agent reported an error: None"),
        (5, "node 'plan': agent reported an error: 5"),
    ],
    ids=["no error message", "error message not a string"],
)
def test_workgraph_fails_without_an_agent_error_message_on_a_pi_error_stop_without_a_string_error_message(
    error_message: object, failure_text: str
) -> None:
    stdout_lines = [build_pi_message_end("", stop_reason="error", error_message=error_message)]
    with pytest.raises(NodeFailure) as failure:
        pi.read_result(build_invocation(), stdout_lines)
    assert str(failure.value) == failure_text
    assert failure.value.cost == 0
    assert failure.value.agent_error_message is None


def test_workgraph_reads_the_pi_outcome_that_follows_a_message_that_stopped_with_an_error() -> None:
    stdout_lines = [
        build_pi_message_end("", stop_reason="error", error_message="rate limited"),
        build_pi_response("done"),
    ]
    assert pi.read_result(build_invocation(), stdout_lines) == ({"outcome": "done"}, 0)


@pytest.mark.parametrize(
    ("stdout_lines", "cost"),
    [
        ([build_pi_compaction_event(0.1), build_pi_message_end("{}", cost=0.2, role="user")], 0.1),
        ([], 0),
        ([build_pi_cache_warm_event(0.0078884)], 0.0078884),
        ([PI_SESSION_EVENT], 0),
        (["not json"], 0),
        ([json.dumps({"type": "message_end", "message": "text"})], 0),
    ],
    ids=[
        "compaction and user message",
        "no lines",
        "cache warm alone",
        "session header alone",
        "not json",
        "message not an object",
    ],
)
def test_workgraph_fails_on_a_pi_stdout_without_an_assistant_message(
    stdout_lines: list[str], cost: float
) -> None:
    with pytest.raises(NodeFailure) as failure:
        pi.read_result(build_invocation(), stdout_lines)
    assert str(failure.value) == "node 'plan': agent output holds no assistant message"
    assert failure.value.cost == pytest.approx(cost)


def test_workgraph_counts_no_pi_cost_outside_the_stdout() -> None:
    assert (
        pi.read_usage_cost(build_invocation(), ["pi"], "pi-session-1", WINDOW_START, WINDOW_END)
        == 0.0
    )


PLAN_ROWS = [
    ("Reading run.py.", ""),
    ("Done.", ""),
    ("▸ bash: ls", "bold"),
    ('▸ read: {"path": "src/workgraph/run.py"}', "bold"),
    ('{"note": "prose that is a JSON object"}', ""),
    ("Plan.", ""),
    ("Two steps.", ""),
]


def test_workgraph_renders_the_text_blocks_and_tool_executions_of_a_pi_stream() -> None:
    rows = pi.render_transcript(read_transcript("plan_pi").splitlines())
    assert read_row_texts_and_styles(rows) == PLAN_ROWS


def test_workgraph_renders_the_rows_of_a_pi_stream_one_line_at_a_time() -> None:
    rows = [
        row
        for line in read_transcript("plan_pi").splitlines()
        for row in read_row_texts_and_styles(pi.render_transcript([line]))
    ]
    assert rows == PLAN_ROWS


def test_workgraph_renders_every_new_pi_line_in_a_followed_view() -> None:
    stdout_lines = [
        build_pi_message_end("Reading run.py."),
        build_pi_tool_event("bash", command="ls"),
    ]
    assert pi.count_followed_lines(stdout_lines) == (2, 2)

"""Tests for the Claude harness: the argv, the result reader, the session reader, the permission
denials, and the transcript, called without a run."""

import json
from functools import partial
from pathlib import Path

import pytest

from tests.util.harness_output import (
    MALFORMED_SESSIONS,
    PLAN_STDOUT,
    PLAN_TRANSCRIPT,
    TWO_OUTCOMES_SCHEMA_TEXT,
    WINDOW_END,
    WINDOW_START,
    build_agent_invocation,
    build_assistant_event,
    build_claude_session_event,
    build_interactive_invocation,
    build_permission_denials_event,
    build_text_block,
    build_tool_use_block,
    find_flag_value,
    read_row_texts_and_styles,
    read_transcript,
)
from workgraph.harness import claude
from workgraph.harness.harness import AgentInvocation, FileArgument, NodeFailure

build_invocation = partial(build_agent_invocation, model="opus", effort="high")


@pytest.mark.parametrize(
    "arguments",
    [[], ["--permission-mode", "dontAsk", "--allowedTools", "Read, Grep"]],
    ids=["empty list", "list with items"],
)
def test_a_fresh_claude_argv_holds_the_arguments_of_workgraph_then_the_fresh_argument_list(
    arguments: list[str],
) -> None:
    invocation = build_invocation(
        outcomes=["done", "again"], arguments=arguments, resume_arguments=["--resume-item"]
    )
    with claude.build_argv(invocation) as argv:
        pass
    assert argv == [
        "claude",
        "-p",
        "--output-format",
        "stream-json",
        "--verbose",
        "--forward-subagent-text",
        "--json-schema",
        TWO_OUTCOMES_SCHEMA_TEXT,
        "--agents",
        '{"planner": {"description": "Plans the work.", "prompt": "You are the planner."}}',
        "--agent",
        "planner",
        "--model",
        "opus",
        "--effort",
        "high",
        *arguments,
    ]


def test_the_interactive_claude_arguments_resume_the_session_with_the_agents_json_of_a_file(
    tmp_path: Path,
) -> None:
    agents_path = tmp_path / "plan.take-over.claude"
    arguments = claude.build_interactive_arguments(build_interactive_invocation(agents_path))
    assert arguments == [
        "--agents",
        FileArgument("", agents_path),
        "--agent",
        "planner",
        "--model",
        "opus",
        "--effort",
        "high",
        "--resume",
        "session-1",
    ]
    assert agents_path.read_text() == (
        '{"planner": {"description": "Plans the work.", "prompt": "You are the planner."}}'
    )


def test_the_interactive_home_variable_of_claude_names_the_harness_home() -> None:
    home_variable = claude.build_interactive_home_variable(Path("/srv/claude-home"))
    assert home_variable == ("CLAUDE_CONFIG_DIR", "/srv/claude-home")


@pytest.mark.parametrize("session", [None, "sess-1"], ids=["fresh", "resumed"])
def test_no_claude_argv_holds_the_prompt_or_a_separator(session: str | None) -> None:
    invocation = build_invocation(prompt="issue #9", session=session)
    with claude.build_argv(invocation) as argv:
        pass
    assert "issue #9" not in argv
    assert "--" not in argv


@pytest.mark.parametrize(
    "resume_arguments",
    [[], ["--permission-mode", "dontAsk"]],
    ids=["empty list", "list with items"],
)
def test_a_resumed_claude_argv_holds_the_session_then_the_resume_argument_list(
    resume_arguments: list[str],
) -> None:
    invocation = build_invocation(
        outcomes=["done", "again"],
        session="sess-1",
        arguments=["--fresh-item"],
        resume_arguments=resume_arguments,
    )
    with claude.build_argv(invocation) as argv:
        pass
    assert argv == [
        "claude",
        "-p",
        "--output-format",
        "stream-json",
        "--verbose",
        "--forward-subagent-text",
        "--json-schema",
        TWO_OUTCOMES_SCHEMA_TEXT,
        "--agents",
        '{"planner": {"description": "Plans the work.", "prompt": "You are the planner."}}',
        "--agent",
        "planner",
        "--model",
        "opus",
        "--effort",
        "high",
        "--resume",
        "sess-1",
        *resume_arguments,
    ]


@pytest.mark.parametrize(
    "definition_tools", ["Read, Grep", ""], ids=["tools value", "empty tools value"]
)
@pytest.mark.parametrize(
    ("session", "expected_session_items"),
    [(None, []), ("sess-1", ["--resume", "sess-1"])],
    ids=["fresh", "resumed"],
)
def test_a_claude_argv_ignores_the_tools_of_the_agent_definition(
    session: str | None, expected_session_items: list[str], definition_tools: str
) -> None:
    invocation = build_invocation(
        outcomes=["done", "again"],
        session=session,
        agent_definition={
            "description": "Plans the work.",
            "prompt": "You are the planner.",
            "tools": definition_tools,
        },
    )
    with claude.build_argv(invocation) as argv:
        pass
    assert argv == [
        "claude",
        "-p",
        "--output-format",
        "stream-json",
        "--verbose",
        "--forward-subagent-text",
        "--json-schema",
        TWO_OUTCOMES_SCHEMA_TEXT,
        "--agents",
        '{"planner": {"description": "Plans the work.", "prompt": "You are the planner."}}',
        "--agent",
        "planner",
        "--model",
        "opus",
        "--effort",
        "high",
        *expected_session_items,
    ]


@pytest.mark.parametrize(
    ("session", "list_name", "expected_session_items"),
    [(None, "arguments", []), ("sess-1", "resume_arguments", ["--resume", "sess-1"])],
    ids=["fresh", "resumed"],
)
def test_a_claude_argv_holds_an_item_that_repeats_an_argument_of_workgraph_unchanged(
    session: str | None, list_name: str, expected_session_items: list[str]
) -> None:
    items = ["--model", "sonnet"]
    invocation = build_invocation(outcomes=["done", "again"], session=session, **{list_name: items})
    with claude.build_argv(invocation) as argv:
        pass
    assert argv == [
        "claude",
        "-p",
        "--output-format",
        "stream-json",
        "--verbose",
        "--forward-subagent-text",
        "--json-schema",
        TWO_OUTCOMES_SCHEMA_TEXT,
        "--agents",
        '{"planner": {"description": "Plans the work.", "prompt": "You are the planner."}}',
        "--agent",
        "planner",
        "--model",
        "opus",
        "--effort",
        "high",
        *expected_session_items,
        "--model",
        "sonnet",
    ]


@pytest.mark.parametrize(
    ("session", "list_name", "expected_session_items"),
    [(None, "arguments", []), ("sess-1", "resume_arguments", ["--resume", "sess-1"])],
    ids=["fresh", "resumed"],
)
def test_a_claude_argv_holds_an_empty_item_and_an_item_with_braces_unchanged(
    session: str | None, list_name: str, expected_session_items: list[str]
) -> None:
    items = ["", '{"a": 1} {other}']
    invocation = build_invocation(outcomes=["done", "again"], session=session, **{list_name: items})
    with claude.build_argv(invocation) as argv:
        pass
    assert argv == [
        "claude",
        "-p",
        "--output-format",
        "stream-json",
        "--verbose",
        "--forward-subagent-text",
        "--json-schema",
        TWO_OUTCOMES_SCHEMA_TEXT,
        "--agents",
        '{"planner": {"description": "Plans the work.", "prompt": "You are the planner."}}',
        "--agent",
        "planner",
        "--model",
        "opus",
        "--effort",
        "high",
        *expected_session_items,
        "",
        '{"a": 1} {other}',
    ]


@pytest.mark.parametrize(
    ("agent_definition", "expected_description"),
    [
        ({"prompt": "You are the planner."}, "planner"),
        ({"description": "", "prompt": "You are the planner."}, "planner"),
        ({"description": "Plans the work.", "prompt": "You are the planner."}, "Plans the work."),
    ],
    ids=["no-description-key", "empty-description", "non-empty-description"],
)
def test_a_claude_argv_sends_the_description_or_the_agent_name(
    agent_definition: dict[str, str], expected_description: str
) -> None:
    with claude.build_argv(build_invocation(agent_definition=agent_definition)) as argv:
        pass
    assert json.loads(find_flag_value(argv, "--agents")) == {
        "planner": {"description": expected_description, "prompt": "You are the planner."}
    }


CLAUDE_SESSION_EVENT = build_claude_session_event("sess-1")


@pytest.mark.parametrize(
    ("stdout_lines", "session"),
    [
        ([CLAUDE_SESSION_EVENT], "sess-1"),
        ([CLAUDE_SESSION_EVENT, json.dumps({"type": "result", "session_id": "sess-2"})], "sess-2"),
        ([json.dumps({"type": "system"})], None),
        (["not json"], None),
        ([], None),
        *[([build_claude_session_event(session)], None) for session in MALFORMED_SESSIONS.values()],
        *[
            ([CLAUDE_SESSION_EVENT, build_claude_session_event(session)], "sess-1")
            for session in MALFORMED_SESSIONS.values()
        ],
    ],
    ids=[
        "one",
        "last of several",
        "no session id",
        "not json",
        "no lines",
        *MALFORMED_SESSIONS,
        *[f"string then {case_name}" for case_name in MALFORMED_SESSIONS],
    ],
)
def test_workgraph_reads_the_claude_session_from_the_last_event_that_carries_one(
    stdout_lines: list[str], session: str | None
) -> None:
    assert claude.read_session(stdout_lines) == session


def build_claude_result_line(
    cost_json: str, session: str, is_error: bool = False, **result_fields: object
) -> str:
    """Build a Claude result event whose total_cost_usd is the raw JSON text.

    json.dumps cannot write 1e400, so the text goes in as given.
    """
    result_event = json.dumps(
        {
            "type": "result",
            "is_error": is_error,
            "structured_output": {"outcome": "done"},
            "session_id": session,
            **result_fields,
        }
    )
    return f'{result_event[:-1]}, "total_cost_usd": {cost_json}}}'


@pytest.mark.parametrize(
    "stdout_lines",
    [[json.dumps({"type": "system", "subtype": "task_summary"})], ["not json"], ["5"], []],
)
def test_workgraph_fails_on_a_claude_stdout_without_a_result_event(stdout_lines: list[str]) -> None:
    with pytest.raises(NodeFailure) as failure:
        claude.read_result(build_invocation(), stdout_lines)
    assert str(failure.value) == "node 'plan': agent output holds no result event"
    assert failure.value.cost == 0
    assert failure.value.agent_error_message is None


@pytest.mark.parametrize(
    ("result_texts", "expected_agent_error_message"),
    [
        (["M"], "M"),
        (["first", "last"], "last"),
        (["first line\nsecond line"], "first line\nsecond line"),
        ([""], ""),
    ],
    ids=["one error result", "last of two error results", "text of several lines", "empty text"],
)
def test_workgraph_fails_with_the_result_text_of_the_last_claude_error_result_as_the_agent_error_message(
    result_texts: list[str], expected_agent_error_message: str
) -> None:
    stdout_lines = [
        build_claude_result_line("0.4", "s-1", is_error=True, result=text) for text in result_texts
    ]
    with pytest.raises(NodeFailure) as failure:
        claude.read_result(build_invocation(), stdout_lines)
    assert str(failure.value) == "node 'plan': agent reported an error"
    assert failure.value.cost == pytest.approx(0.4)
    assert failure.value.agent_error_message == expected_agent_error_message


@pytest.mark.parametrize(
    "result_fields", [{}, {"result": 5}], ids=["no result", "result not a string"]
)
def test_workgraph_fails_without_an_agent_error_message_on_a_claude_error_result_without_a_result_string(
    result_fields: dict[str, object],
) -> None:
    error_result_line = build_claude_result_line("0.4", "s-1", is_error=True, **result_fields)
    with pytest.raises(NodeFailure) as failure:
        claude.read_result(build_invocation(), [error_result_line])
    assert str(failure.value) == "node 'plan': agent reported an error"
    assert failure.value.cost == pytest.approx(0.4)
    assert failure.value.agent_error_message is None


PLAN_RESULT = json.dumps(
    {
        "type": "result",
        "structured_output": {"outcome": "done", "handoff": "Plan."},
        "total_cost_usd": 0.5,
    }
)


@pytest.mark.parametrize(
    ("stdout_lines", "expected_output", "expected_cost"),
    [
        ([PLAN_RESULT], {"outcome": "done", "handoff": "Plan."}, 0.5),
        ([json.dumps({"type": "result"})], None, 0.0),
        (
            [
                json.dumps(
                    {
                        "type": "result",
                        "structured_output": {"outcome": "again"},
                        "total_cost_usd": 0.2,
                    }
                ),
                PLAN_RESULT,
            ],
            {"outcome": "done", "handoff": "Plan."},
            0.5,
        ),
        (
            [json.dumps({"type": "result", "is_error": False, "result": "M", "session_id": "s-1"})],
            None,
            0.0,
        ),
    ],
    ids=[
        "one result",
        "no structured output",
        "last of two results",
        "result text without an error",
    ],
)
def test_workgraph_reads_the_structured_output_and_the_cost_of_the_last_claude_result(
    stdout_lines: list[str], expected_output: dict[str, str] | None, expected_cost: float
) -> None:
    structured_output, cost = claude.read_result(build_invocation(), stdout_lines)
    assert structured_output == expected_output
    assert cost == pytest.approx(expected_cost)


# The stdout lines of an agent call in the background, the start of its task, and its stop.
BACKGROUND_AGENT_CALL_LINE = json.dumps(
    {
        "type": "assistant",
        "message": {
            "content": [{"type": "tool_use", "name": "Agent", "input": {"run_in_background": True}}]
        },
    }
)
TASK_STARTED_LINE = json.dumps(
    {"type": "system", "subtype": "task_started", "task_id": "t1", "task_type": "local_agent"}
)
TASK_STOPPED_LINE = json.dumps(
    {"type": "system", "subtype": "task_notification", "task_id": "t1", "status": "stopped"}
)
DONE_RESULT_LINE = json.dumps(
    {"type": "result", "total_cost_usd": 0.4, "structured_output": {"outcome": "done"}}
)
SUBAGENT_TEXT_LINE = json.dumps(
    {
        "type": "assistant",
        "parent_tool_use_id": "toolu_01",
        "message": {"content": [{"type": "text", "text": "Reading."}]},
    }
)


@pytest.mark.parametrize(
    "lines_after_the_stop",
    [[], [SUBAGENT_TEXT_LINE]],
    ids=["no later assistant event", "later sub-agent event"],
)
def test_workgraph_ignores_the_outcome_when_the_claude_stdout_ends_on_a_stopped_agent_task(
    lines_after_the_stop: list[str],
) -> None:
    stdout_lines = [
        BACKGROUND_AGENT_CALL_LINE,
        TASK_STARTED_LINE,
        TASK_STOPPED_LINE,
        *lines_after_the_stop,
        DONE_RESULT_LINE,
    ]
    structured_output, cost = claude.read_result(build_invocation(), stdout_lines)
    assert structured_output is None
    assert cost == pytest.approx(0.4)


NULL_PARENT_TEXT_LINE = json.dumps(
    {
        "type": "assistant",
        "parent_tool_use_id": None,
        "message": {"content": [{"type": "text", "text": "Reporting."}]},
    }
)
TASK_COMPLETED_LINE = json.dumps(
    {"type": "system", "subtype": "task_notification", "task_id": "t1", "status": "completed"}
)
COMMAND_STARTED_LINE = json.dumps(
    {"type": "system", "subtype": "task_started", "task_id": "t1", "task_type": "local_bash"}
)
OTHER_TASK_STOPPED_LINE = json.dumps(
    {"type": "system", "subtype": "task_notification", "task_id": "t2", "status": "stopped"}
)


@pytest.mark.parametrize(
    "lines_between_the_call_and_the_result",
    [
        [TASK_STARTED_LINE, TASK_STOPPED_LINE, NULL_PARENT_TEXT_LINE],
        [TASK_STARTED_LINE, TASK_STOPPED_LINE, BACKGROUND_AGENT_CALL_LINE],
        [TASK_STOPPED_LINE],
        [TASK_STARTED_LINE, TASK_COMPLETED_LINE],
        [COMMAND_STARTED_LINE, TASK_STOPPED_LINE],
        [TASK_STARTED_LINE, OTHER_TASK_STOPPED_LINE],
    ],
    ids=[
        "later main-agent event with a null parent",
        "later main-agent event without a parent",
        "no task start",
        "completed agent",
        "stopped command",
        "stop of another task",
    ],
)
def test_workgraph_keeps_the_outcome_when_no_stopped_agent_task_ends_the_claude_stdout(
    lines_between_the_call_and_the_result: list[str],
) -> None:
    stdout_lines = [
        BACKGROUND_AGENT_CALL_LINE,
        *lines_between_the_call_and_the_result,
        DONE_RESULT_LINE,
    ]
    structured_output, cost = claude.read_result(build_invocation(), stdout_lines)
    assert structured_output == {"outcome": "done"}
    assert cost == pytest.approx(0.4)


def test_workgraph_fails_on_a_claude_error_result_that_follows_a_stopped_agent_task() -> None:
    error_result_line = json.dumps({**json.loads(DONE_RESULT_LINE), "is_error": True})
    stdout_lines = [
        BACKGROUND_AGENT_CALL_LINE,
        TASK_STARTED_LINE,
        TASK_STOPPED_LINE,
        error_result_line,
    ]
    with pytest.raises(NodeFailure) as failure:
        claude.read_result(build_invocation(), stdout_lines)
    assert str(failure.value) == "node 'plan': agent reported an error"
    assert failure.value.cost == pytest.approx(0.4)


@pytest.mark.parametrize(
    ("cost_json", "session", "expected_cost"),
    [("1.0", "plan-1", 0.6), ("1.0", "plan-2", 1.0), ("0.3", "plan-1", 0.0)],
    ids=["same session", "other session", "cost under the previous cost"],
)
def test_workgraph_counts_what_the_session_gained_as_the_cost_of_a_resumed_claude_spawn(
    cost_json: str, session: str, expected_cost: float
) -> None:
    invocation = build_invocation(session="plan-1", previous_cost=0.4)
    structured_output, cost = claude.read_result(
        invocation, [build_claude_result_line(cost_json, session)]
    )
    assert structured_output == {"outcome": "done"}
    assert cost == pytest.approx(expected_cost)


@pytest.mark.parametrize(
    ("invocation", "session"),
    [
        (build_invocation(), "plan-1"),
        (build_invocation(session="plan-1", previous_cost=0.2), "plan-1"),
        (build_invocation(session="plan-1", previous_cost=0.2), "plan-2"),
    ],
    ids=["fresh", "resumed same session", "resumed other session"],
)
@pytest.mark.parametrize(
    "cost_json",
    [
        "-0.5",
        "NaN",
        "Infinity",
        "-Infinity",
        "1e400",
        "1" + "0" * 399,
        '"nan"',
        "null",
        '"abc"',
        "[1]",
    ],
    ids=[
        "negative",
        "NaN",
        "Infinity",
        "-Infinity",
        "1e400",
        "400-digit integer",
        "nan string",
        "null",
        "abc string",
        "list",
    ],
)
def test_workgraph_counts_a_negative_non_finite_or_overflowing_claude_cost_as_zero(
    invocation: AgentInvocation, session: str, cost_json: str
) -> None:
    structured_output, cost = claude.read_result(
        invocation, [build_claude_result_line(cost_json, session)]
    )
    assert structured_output == {"outcome": "done"}
    assert cost == 0


def test_workgraph_fails_with_zero_cost_on_a_claude_error_result_with_a_nan_cost() -> None:
    with pytest.raises(NodeFailure) as failure:
        claude.read_result(
            build_invocation(), [build_claude_result_line("NaN", "plan-1", is_error=True)]
        )
    assert str(failure.value) == "node 'plan': agent reported an error"
    assert failure.value.cost == 0


def test_workgraph_counts_no_claude_cost_outside_the_stdout() -> None:
    assert (
        claude.read_usage_cost(build_invocation(), ["claude"], "plan-1", WINDOW_START, WINDOW_END)
        == 0.0
    )


SUBAGENT_ROWS = [
    (
        '▸ Agent: {"description": "Read two files and report", '
        '"prompt": "Read the file ./secret.txt with the Read...',
        "bold",
    ),
    ("  ▸ Read: /tmp/wg202-claude/secret.txt", "bold"),
    ("  ▸ Read: /tmp/wg202-claude/notes.txt", "bold"),
    (
        "  secret.txt was not read because its directory is blocked by the permission "
        'settings, and notes.txt was read successfully and contains "Notes: ship on Friday."',
        "",
    ),
    (
        "The sub-agent couldn't read `./secret.txt` because its directory is blocked by "
        'permission settings, but it read `./notes.txt`, which says "Notes: ship on Friday."',
        "",
    ),
]


def test_workgraph_indents_the_text_and_tool_call_rows_of_a_claude_sub_agent() -> None:
    rows = claude.render_transcript(read_transcript("subagent_claude").splitlines())
    assert read_row_texts_and_styles(rows) == SUBAGENT_ROWS


def test_workgraph_renders_the_rows_of_a_claude_sub_agent_one_line_at_a_time() -> None:
    rows = [
        row
        for line in read_transcript("subagent_claude").splitlines()
        for row in read_row_texts_and_styles(claude.render_transcript([line]))
    ]
    assert rows == SUBAGENT_ROWS


def test_workgraph_renders_the_claude_plan_stream_to_the_plan_transcript() -> None:
    rows = claude.render_transcript(PLAN_STDOUT.splitlines())
    assert "".join(f"{row}\n" for row in rows) == PLAN_TRANSCRIPT


def test_workgraph_lists_the_permission_denials_of_every_claude_result_event_in_stdout_order() -> (
    None
):
    result_line_without_denials = PLAN_STDOUT.splitlines()[-1]
    lines = [
        build_permission_denials_event("Read", file_path="secret.txt"),
        result_line_without_denials,
        build_permission_denials_event("Bash", command="git push"),
    ]
    assert [str(row) for row in claude.read_permission_denials(lines)] == [
        "Read: secret.txt",
        "Bash: git push",
    ]


def test_workgraph_lists_every_permission_denial_of_one_claude_result_event_in_list_order() -> None:
    denials = [
        {"tool_name": "Bash", "tool_use_id": "toolu_01", "tool_input": {"command": "git push"}},
        {"tool_name": "Read", "tool_use_id": "toolu_02", "tool_input": {"file_path": "secret.txt"}},
    ]
    line = json.dumps({"type": "result", "permission_denials": denials})
    assert [str(row) for row in claude.read_permission_denials([line])] == [
        "Bash: git push",
        "Read: secret.txt",
    ]


def test_workgraph_renders_every_new_claude_line_in_a_followed_view() -> None:
    stdout_lines = [
        build_assistant_event(build_text_block("Reading run.py.")),
        build_assistant_event(build_tool_use_block("Read", file_path="run.py")),
    ]
    assert claude.count_followed_lines(stdout_lines) == (2, 2)

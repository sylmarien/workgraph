"""Tests for the Antigravity harness: the rule file, the argv, the result reader, the cost estimate,
the session reader, and the transcript, called without a run."""

import json
from functools import partial
from pathlib import Path

import pytest

from tests.util.harness_output import (
    MALFORMED_SESSIONS,
    TWO_OUTCOMES_SCHEMA_TEXT,
    WINDOW_END,
    WINDOW_START,
    build_agent_invocation,
    build_antigravity_init,
    build_antigravity_result,
    build_antigravity_step,
    build_interactive_invocation,
    read_row_texts_and_styles,
)
from workgraph.harness import antigravity
from workgraph.harness.harness import AgentInvocation, NodeFailure

build_invocation = partial(build_agent_invocation, model="gemini-4-neon", effort="high")
INIT = build_antigravity_init("conversation-1")


def read_argv(invocation: AgentInvocation) -> list[str]:
    """Return the argv of the invocation, read inside the with block."""
    with antigravity.build_argv(invocation) as argv:
        return list(argv)


@pytest.mark.parametrize(
    "arguments",
    [[], ["--dangerously-skip-permissions", "--sandbox"]],
    ids=["empty list", "list with items"],
)
def test_a_fresh_antigravity_argv_holds_the_arguments_of_workgraph_then_the_fresh_argument_list(
    tmp_path: Path, arguments: list[str]
) -> None:
    schema_path = tmp_path / "plan#1.schema.json"
    agent_directory = tmp_path / "plan#1.agent"
    argv = read_argv(
        build_invocation(
            outcome_schema_path=schema_path,
            agent_directory=agent_directory,
            arguments=arguments,
            resume_arguments=["--resume-item"],
        )
    )
    assert argv == [
        "agy",
        "--output-format",
        "stream-json",
        "--disable-slash-commands",
        "--json-schema",
        str(schema_path),
        "--add-dir",
        str(agent_directory),
        "--model",
        "gemini-4-neon",
        "--effort",
        "high",
        *arguments,
    ]


@pytest.mark.parametrize(
    "resume_arguments",
    [[], ["--dangerously-skip-permissions", "--sandbox"]],
    ids=["empty list", "list with items"],
)
def test_a_resumed_antigravity_argv_holds_the_session_then_the_resume_argument_list(
    tmp_path: Path, resume_arguments: list[str]
) -> None:
    schema_path = tmp_path / "plan#1.schema.json"
    agent_directory = tmp_path / "plan#1.agent"
    argv = read_argv(
        build_invocation(
            outcome_schema_path=schema_path,
            agent_directory=agent_directory,
            arguments=["--fresh-item"],
            resume_arguments=resume_arguments,
            session="conversation-1",
        )
    )
    assert argv == [
        "agy",
        "--output-format",
        "stream-json",
        "--disable-slash-commands",
        "--json-schema",
        str(schema_path),
        "--add-dir",
        str(agent_directory),
        "--model",
        "gemini-4-neon",
        "--effort",
        "high",
        "--conversation",
        "conversation-1",
        *resume_arguments,
    ]


def test_workgraph_writes_the_antigravity_rule_file_and_the_unchanged_outcome_schema(
    tmp_path: Path,
) -> None:
    schema_path = tmp_path / "plan#1.schema.json"
    agent_directory = tmp_path / "plan#1.agent"
    read_argv(
        build_invocation(
            outcomes=["done", "again"],
            agent_definition={
                "description": "Plans the work.",
                "prompt": "You are the planner.\n\nPlan é.",
            },
            outcome_schema_path=schema_path,
            agent_directory=agent_directory,
        )
    )
    rule_file = agent_directory / ".agents" / "rules" / "agent.md"
    assert rule_file.read_bytes() == (
        "---\ntrigger: always_on\n---\nYou are the planner.\n\nPlan é.\n".encode()
    )
    assert json.loads(schema_path.read_text()) == json.loads(TWO_OUTCOMES_SCHEMA_TEXT)


@pytest.mark.parametrize(
    ("file_in_the_way", "expected_reason"),
    [
        ("plan#1.agent", "[Errno 20] Not a directory: '{}/plan#1.agent/.agents/rules'"),
        ("schemas", "[Errno 20] Not a directory: '{}/schemas/plan#1.schema.json'"),
    ],
    ids=["rule file", "outcome schema"],
)
def test_a_file_that_workgraph_cannot_write_for_an_antigravity_spawn_is_a_spawn_failure(
    tmp_path: Path, file_in_the_way: str, expected_reason: str
) -> None:
    (tmp_path / file_in_the_way).write_text("")
    invocation = build_invocation(
        outcome_schema_path=tmp_path / "schemas" / "plan#1.schema.json",
        agent_directory=tmp_path / "plan#1.agent",
    )
    if file_in_the_way != "schemas":
        (tmp_path / "schemas").mkdir()
    with pytest.raises(NodeFailure) as failure, antigravity.build_argv(invocation):
        pass
    assert str(failure.value) == f"node 'plan': spawn failure: {expected_reason.format(tmp_path)}"
    assert failure.value.cost == 0.0


def test_workgraph_writes_an_antigravity_rule_file_of_24000_bytes(tmp_path: Path) -> None:
    agent_directory = tmp_path / "plan#1.agent"
    read_argv(
        build_invocation(
            agent_definition={"prompt": "a" * 23_972},
            outcome_schema_path=tmp_path / "plan#1.schema.json",
            agent_directory=agent_directory,
        )
    )
    rule_file_content = (agent_directory / ".agents" / "rules" / "agent.md").read_bytes()
    assert len(rule_file_content) == 24_000
    assert rule_file_content == b"---\ntrigger: always_on\n---\n" + b"a" * 23_972 + b"\n"


def test_workgraph_refuses_an_antigravity_rule_file_of_24001_bytes_and_writes_no_file(
    tmp_path: Path,
) -> None:
    invocation = build_invocation(
        agent_definition={"prompt": "é" + "a" * 23_971},
        outcome_schema_path=tmp_path / "plan#1.schema.json",
        agent_directory=tmp_path / "plan#1.agent",
    )
    with pytest.raises(NodeFailure) as failure, antigravity.build_argv(invocation):
        pass
    assert str(failure.value) == (
        "agent 'planner': the rule file has 24001 bytes, and agy reads at most 24000"
    )
    assert failure.value.cost == 0.0
    assert not invocation.agent_directory.exists()
    assert not invocation.outcome_schema_path.exists()


def test_the_interactive_antigravity_arguments_resume_the_session_with_a_rule_file(
    tmp_path: Path,
) -> None:
    agent_directory = tmp_path / "plan.take-over.antigravity"
    arguments = antigravity.build_interactive_arguments(
        build_interactive_invocation(agent_directory, model="gemini-4-neon")
    )
    assert arguments == [
        "--add-dir",
        str(agent_directory),
        "--model",
        "gemini-4-neon",
        "--effort",
        "high",
        "--conversation",
        "session-1",
    ]
    rule_file = agent_directory / ".agents" / "rules" / "agent.md"
    assert rule_file.read_bytes() == b"---\ntrigger: always_on\n---\nYou are the planner.\n"


def test_the_interactive_antigravity_arguments_refuse_a_rule_file_of_24001_bytes_and_write_no_file(
    tmp_path: Path,
) -> None:
    agent_directory = tmp_path / "plan.take-over.antigravity"
    invocation = build_interactive_invocation(
        agent_directory, agent_definition={"prompt": "é" + "a" * 23_971}
    )
    with pytest.raises(NodeFailure) as failure:
        antigravity.build_interactive_arguments(invocation)
    assert str(failure.value) == (
        "agent 'planner': the rule file has 24001 bytes, and agy reads at most 24000"
    )
    assert not agent_directory.exists()


def test_the_interactive_antigravity_arguments_pass_on_the_error_of_a_rule_file_they_cannot_write(
    tmp_path: Path,
) -> None:
    agent_directory = tmp_path / "plan.take-over.antigravity"
    agent_directory.write_text("")
    with pytest.raises(NotADirectoryError) as error:
        antigravity.build_interactive_arguments(build_interactive_invocation(agent_directory))
    assert error.value.filename == f"{agent_directory}/.agents/rules"


def test_workgraph_reads_the_structured_output_of_the_last_antigravity_result() -> None:
    stdout_lines = [
        build_antigravity_init("conversation-1"),
        build_antigravity_result(structured_output={"outcome": "again"}),
        "not json",
        build_antigravity_result(structured_output={"outcome": "done", "handoff": "Plan."}),
    ]
    structured_output, cost = antigravity.read_result(build_invocation(), stdout_lines)
    assert structured_output == {"outcome": "done", "handoff": "Plan."}
    assert cost == 0.0


def test_workgraph_reads_no_structured_output_from_an_antigravity_result_without_the_key() -> None:
    stdout_lines = [build_antigravity_init("conversation-1"), build_antigravity_result()]
    assert antigravity.read_result(build_invocation(), stdout_lines) == (None, 0.0)


def test_workgraph_fails_with_the_cost_on_an_antigravity_stdout_without_a_result_event() -> None:
    stdout_lines = [
        build_antigravity_init("conversation-1"),
        build_antigravity_step(
            1,
            "agent_response",
            "DONE",
            usage={"input_tokens": 1_000_000, "output_tokens": 1_000_000},
        ),
    ]
    with pytest.raises(NodeFailure) as failure:
        antigravity.read_result(build_invocation(), stdout_lines)
    assert str(failure.value) == "node 'plan': agent output holds no result event"
    assert failure.value.cost == pytest.approx(18.0)
    assert failure.value.agent_error_message is None


def test_workgraph_fails_with_the_error_of_an_antigravity_result_that_holds_a_structured_output() -> (
    None
):
    stdout_lines = [
        build_antigravity_step(
            1,
            "agent_response",
            "DONE",
            usage={"input_tokens": 1_000_000, "output_tokens": 1_000_000},
        ),
        build_antigravity_result(
            "ERROR",
            error="model overloaded",
            structured_output={"outcome": "done"},
        ),
    ]
    with pytest.raises(NodeFailure) as failure:
        antigravity.read_result(build_invocation(), stdout_lines)
    assert str(failure.value) == "node 'plan': agent reported an error: model overloaded"
    assert failure.value.cost == pytest.approx(18.0)
    assert failure.value.agent_error_message == "model overloaded"


@pytest.mark.parametrize(
    "error_data", [{}, {"error": {"code": 400}}], ids=["no error", "object error"]
)
def test_workgraph_fails_with_the_status_of_an_antigravity_result_without_an_error_string(
    error_data: dict[str, object],
) -> None:
    stdout_lines = [build_antigravity_result("ERROR", **error_data)]
    with pytest.raises(NodeFailure) as failure:
        antigravity.read_result(build_invocation(), stdout_lines)
    assert str(failure.value) == "node 'plan': agent reported an error: ERROR"
    assert failure.value.cost == 0.0
    assert failure.value.agent_error_message is None


@pytest.mark.parametrize("result_data", [{"result": {}}, {}], ids=["no status", "no result object"])
def test_workgraph_fails_for_an_antigravity_result_event_without_a_status(
    result_data: dict[str, object],
) -> None:
    stdout_lines = [json.dumps({"event": "result", **result_data})]
    with pytest.raises(NodeFailure) as failure:
        antigravity.read_result(build_invocation(), stdout_lines)
    assert str(failure.value) == "node 'plan': agent reported an error: None"
    assert failure.value.cost == 0.0
    assert failure.value.agent_error_message is None


@pytest.mark.parametrize(
    ("model", "effort", "usage", "expected_cost"),
    [
        (
            "gemini-4-neon",
            "high",
            {"input_tokens": 1_000_000, "cache_read_tokens": 2_000_000, "output_tokens": 100_000},
            4.8,
        ),
        (
            "gemini-4-carbon",
            "high",
            {"input_tokens": 1_000_000, "cache_read_tokens": 2_000_000, "output_tokens": 100_000},
            6.4,
        ),
        (
            "gemini-helium",
            "high",
            {"input_tokens": 1_000_000, "cache_read_tokens": 2_000_000, "output_tokens": 100_000},
            2.4,
        ),
        (
            "gemini-4-hydrogen",
            "high",
            {"input_tokens": 1_000_000, "cache_read_tokens": 2_000_000, "output_tokens": 100_000},
            2.4,
        ),
        ("gemini-4-neon", "high", {"input_tokens": 1_000_000, "output_tokens": 100_000}, 4.5),
        (
            "gemini-helium-low",
            "low",
            {"input_tokens": 1_000_000, "cache_read_tokens": 2_000_000, "output_tokens": 100_000},
            2.4,
        ),
    ],
    ids=["neon", "carbon", "helium", "hydrogen", "no cached tokens", "effort suffix"],
)
def test_workgraph_estimates_the_cost_of_each_antigravity_model(
    model: str, effort: str, usage: dict[str, int], expected_cost: float
) -> None:
    stdout_lines = [
        build_antigravity_step(1, "agent_response", "DONE", usage=usage),
        build_antigravity_result(),
    ]
    invocation = build_invocation(model=model, effort=effort)
    _, cost = antigravity.read_result(invocation, stdout_lines)
    assert cost == pytest.approx(expected_cost)


@pytest.mark.parametrize(
    ("model", "input_tokens"),
    [("gemini-9", 1_000_000), ("gemini-4-neon", float("inf"))],
    ids=["unknown model", "non-finite estimate"],
)
def test_workgraph_estimates_zero_for_an_unknown_antigravity_model_or_a_non_finite_estimate(
    model: str, input_tokens: float
) -> None:
    usage = {"input_tokens": input_tokens, "output_tokens": 1_000_000}
    stdout_lines = [
        build_antigravity_step(1, "agent_response", "DONE", usage=usage),
        build_antigravity_result(structured_output={"outcome": "done"}),
    ]
    invocation = build_invocation(model=model)
    assert antigravity.read_result(invocation, stdout_lines) == ({"outcome": "done"}, 0.0)


@pytest.mark.parametrize(
    "unexpected_usage",
    [
        {"output_tokens": 1_000_000},
        {"input_tokens": 1_000_000},
        {"input_tokens": "many", "output_tokens": 1_000_000},
        {"input_tokens": 1_000_000, "cache_read_tokens": None, "output_tokens": 1_000_000},
        {"input_tokens": -1_000_000, "output_tokens": 1_000_000},
        {"input_tokens": True, "output_tokens": 1_000_000},
        {"input_tokens": float("nan"), "output_tokens": 1_000_000},
        {"input_tokens": float("inf"), "output_tokens": 1_000_000},
        {"input_tokens": 10**400, "output_tokens": 1_000_000},
        "many",
    ],
    ids=[
        "no input tokens",
        "no output tokens",
        "non-numeric count",
        "null count",
        "negative count",
        "boolean count",
        "nan count",
        "infinite count",
        "400-digit count",
        "no usage object",
    ],
)
def test_workgraph_counts_the_other_step_beside_an_antigravity_step_with_unexpected_usage(
    unexpected_usage: object,
) -> None:
    stdout_lines = [
        build_antigravity_step(1, "agent_response", "DONE", usage=unexpected_usage),
        build_antigravity_step(
            2,
            "agent_response",
            "DONE",
            usage={"input_tokens": 1_000_000, "output_tokens": 100_000},
        ),
        build_antigravity_result(),
    ]
    _, cost = antigravity.read_result(build_invocation(), stdout_lines)
    assert cost == pytest.approx(4.5)


def test_workgraph_counts_only_the_steps_of_a_resumed_antigravity_spawn() -> None:
    step_usage = {"input_tokens": 1_000_000, "output_tokens": 100_000}
    session_usage = {"input_tokens": 5_000_000, "output_tokens": 500_000}
    stdout_lines = [
        build_antigravity_init("conversation-1"),
        build_antigravity_step(3, "agent_response", "DONE", usage=step_usage),
        build_antigravity_step(4, "tool", "DONE", usage=step_usage),
        build_antigravity_result(structured_output={"outcome": "done"}, usage=session_usage),
    ]
    invocation = build_invocation(session="conversation-1", previous_cost=3.0)
    structured_output, cost = antigravity.read_result(invocation, stdout_lines)
    assert structured_output == {"outcome": "done"}
    assert cost == pytest.approx(4.5)


@pytest.mark.parametrize(
    ("stdout_lines", "expected_session"),
    [
        (
            [
                build_antigravity_init("conversation-1"),
                build_antigravity_step(1, "agent_response", "ACTIVE", text_delta="Reading"),
            ],
            "conversation-1",
        ),
        (
            [
                build_antigravity_init("conversation-1"),
                build_antigravity_init("conversation-2"),
                json.dumps({"event": "result", "conversation_id": "conversation-3"}),
            ],
            "conversation-2",
        ),
        *(
            (
                [build_antigravity_init("conversation-1"), build_antigravity_init(malformed)],
                "conversation-1",
            )
            for malformed in MALFORMED_SESSIONS.values()
        ),
        ([build_antigravity_result()], None),
    ],
    ids=["killed spawn", "two init events", *MALFORMED_SESSIONS, "no init event"],
)
def test_workgraph_reads_the_antigravity_session_from_the_last_init_event(
    stdout_lines: list[str], expected_session: str | None
) -> None:
    assert antigravity.read_session(stdout_lines) == expected_session


def test_workgraph_counts_no_antigravity_cost_outside_the_stdout() -> None:
    cost = antigravity.read_usage_cost(
        build_invocation(), ["agy"], "conversation-1", WINDOW_START, WINDOW_END
    )
    assert cost == 0.0


def test_workgraph_renders_the_joined_text_of_an_antigravity_message_at_the_place_of_its_first_event() -> (
    None
):
    stdout_lines = [
        build_antigravity_init("conversation-1"),
        build_antigravity_step(1, "agent_response", "ACTIVE", text_delta="Read"),
        build_antigravity_step(2, "agent_response", "DONE", text_delta="Second message."),
        build_antigravity_step(1, "agent_response", "ACTIVE", text_delta="ing the code.\nThen"),
        build_antigravity_step(1, "agent_response", "DONE", text_delta=" editing."),
        build_antigravity_result(),
    ]
    assert read_row_texts_and_styles(antigravity.render_transcript(stdout_lines)) == [
        ("Reading the code.", ""),
        ("Then editing.", ""),
        ("Second message.", ""),
    ]


@pytest.mark.parametrize(
    ("handoff", "expected_rows"),
    [("The plan.\nIts steps.", [("The plan.", ""), ("Its steps.", "")]), (None, [])],
    ids=["handoff", "null handoff"],
)
def test_workgraph_renders_the_handoff_of_an_antigravity_message_that_is_an_outcome(
    handoff: str | None, expected_rows: list[tuple[str, str]]
) -> None:
    message = json.dumps({"outcome": "done", "handoff": handoff})
    stdout_lines = [
        build_antigravity_step(1, "agent_response", "ACTIVE", text_delta=message[:9]),
        build_antigravity_step(1, "agent_response", "DONE", text_delta=message[9:]),
    ]
    rows = antigravity.render_transcript(stdout_lines)
    assert read_row_texts_and_styles(rows) == expected_rows


def test_workgraph_renders_one_row_per_antigravity_tool_step() -> None:
    command = {"name": "run_command", "parameters": {"CommandLine": "uv run pytest"}}
    later_command = {"name": "run_command", "parameters": {"CommandLine": "uv run mypy"}}
    listing = {"name": "list_dir", "parameters": {"Path": "src"}}
    stdout_lines = [
        build_antigravity_step(1, "tool", "ACTIVE", tool_info=command),
        build_antigravity_step(2, "tool", "ACTIVE", tool_info={"name": "list_dir"}),
        build_antigravity_step(1, "tool", "DONE", tool_info=later_command),
        build_antigravity_step(2, "tool", "ERROR", tool_info=listing),
    ]
    assert read_row_texts_and_styles(antigravity.render_transcript(stdout_lines)) == [
        ("▸ run_command: uv run pytest", "bold"),
        ("▸ list_dir: src", "bold"),
    ]


@pytest.mark.parametrize(
    ("tool_name_data", "expected_tool_name"),
    [
        ({"tool_name": "invoke_subagent"}, "invoke_subagent"),
        ({}, "subagent"),
        ({"tool_name": None}, "subagent"),
    ],
    ids=["string tool name", "no tool name", "null tool name"],
)
def test_workgraph_renders_one_row_per_antigravity_sub_agent(
    tool_name_data: dict[str, object], expected_tool_name: str
) -> None:
    subagent_info = {
        "subagents": [
            {"role": "explorer", "conversation_id": "conversation-2"},
            {"role": "reviewer"},
        ]
    }
    stdout_lines = [
        build_antigravity_step(1, "subagent", "ACTIVE", **tool_name_data),
        build_antigravity_step(
            1, "subagent", "ACTIVE", subagent_info=subagent_info, **tool_name_data
        ),
        build_antigravity_step(
            1,
            "subagent",
            "DONE",
            subagent_info={"subagents": [{"role": "finisher"}]},
            **tool_name_data,
        ),
    ]
    assert read_row_texts_and_styles(antigravity.render_transcript(stdout_lines)) == [
        (f"▸ {expected_tool_name}: explorer", "bold"),
        (f"▸ {expected_tool_name}: reviewer", "bold"),
    ]


def test_workgraph_renders_no_row_for_a_malformed_antigravity_event_or_another_step_type() -> None:
    tool_info = {"name": "run_command", "parameters": {"CommandLine": "ls"}}
    stdout_lines = [
        "not json",
        "[1]",
        json.dumps({"event": "step_update"}),
        json.dumps({"event": "step_update", "step_update": "text"}),
        json.dumps({"event": ["step_update"]}),
        json.dumps({"step_update": {"step_index": 1, "step_type": "tool", "tool_info": tool_info}}),
        build_antigravity_step(None, "tool", "DONE", tool_info=tool_info),
        build_antigravity_step("2", "tool", "DONE", tool_info=tool_info),
        build_antigravity_step([2], "tool", "DONE", tool_info=tool_info),
        build_antigravity_step(True, "tool", "DONE", tool_info=tool_info),
        build_antigravity_step(3, "user_input", "DONE", text_delta="Plan."),
        build_antigravity_step(4, "agent_response", "DONE"),
        build_antigravity_step(5, "agent_response", "DONE", text_delta=None),
        build_antigravity_step(6, "agent_response", "DONE", text_delta=7),
        build_antigravity_step(7, "tool", "DONE"),
        build_antigravity_step(8, "tool", "DONE", tool_info="run_command"),
        build_antigravity_step(9, "tool", "DONE", tool_info={"name": 7, "parameters": {}}),
        build_antigravity_step(10, "tool", "DONE", tool_info={"name": "run_command"}),
        build_antigravity_step(
            11, "tool", "DONE", tool_info={"name": "run_command", "parameters": "ls"}
        ),
        build_antigravity_step(12, "subagent", "DONE"),
        build_antigravity_step(13, "subagent", "DONE", subagent_info="explorer"),
        build_antigravity_step(14, "subagent", "DONE", subagent_info={"subagents": "explorer"}),
        build_antigravity_step(
            15, "subagent", "DONE", subagent_info={"subagents": ["explorer", {}, {"role": 7}]}
        ),
    ]
    assert antigravity.render_transcript(stdout_lines) == []


def build_tool_step(step_index: int, state: str) -> str:
    """Return one event of a tool step in the state, which gives the row of the tool call."""
    tool_info = {"name": "run_command", "parameters": {"CommandLine": "ls"}}
    return build_antigravity_step(step_index, "tool", state, tool_info=tool_info)


@pytest.mark.parametrize(
    ("stdout_lines", "expected_counts"),
    [
        ([INIT, build_tool_step(1, "ACTIVE"), build_tool_step(1, "DONE"), "not json"], (4, 4)),
        (
            [
                INIT,
                build_antigravity_step(1, "agent_response", "ACTIVE", text_delta="Read"),
                build_antigravity_step(1, "agent_response", "ACTIVE", text_delta="ing."),
            ],
            (1, 1),
        ),
        (
            [INIT, build_tool_step(1, "DONE"), build_tool_step(2, "ACTIVE"), "not json"],
            (4, 2),
        ),
        ([INIT, build_tool_step(1, "ACTIVE"), build_tool_step(1, "ERROR")], (3, 3)),
        (
            [
                INIT,
                build_antigravity_step(
                    1, "subagent", "ACTIVE", subagent_info={"subagents": [{"role": "explorer"}]}
                ),
            ],
            (2, 1),
        ),
        (
            [
                INIT,
                build_antigravity_step(1, "tool", "ACTIVE", tool_info={"name": "run_command"}),
                build_tool_step(2, "ACTIVE"),
            ],
            (1, 1),
        ),
        (
            [
                INIT,
                build_antigravity_step(1, "tool", "ACTIVE", tool_info={"name": "run_command"}),
                build_tool_step(2, "ACTIVE"),
                build_tool_step(1, "ACTIVE"),
            ],
            (4, 1),
        ),
        (
            [
                INIT,
                build_antigravity_step(1, "agent_response", "ACTIVE", text_delta="Read"),
                build_tool_step(2, "ACTIVE"),
                build_tool_step(2, "DONE"),
            ],
            (1, 1),
        ),
        (
            [
                INIT,
                build_tool_step(1, "ACTIVE"),
                build_antigravity_step(2, "agent_response", "ACTIVE", text_delta="Read"),
                build_tool_step(1, "DONE"),
            ],
            (2, 1),
        ),
        (
            [
                INIT,
                build_antigravity_step(1, "agent_response", "ACTIVE", text_delta="Read"),
                build_antigravity_step(2, "agent_response", "ACTIVE", text_delta="Edit"),
                build_antigravity_step(1, "agent_response", "DONE", text_delta="ing."),
            ],
            (1, 1),
        ),
        (
            [
                INIT,
                build_tool_step(1, "ACTIVE"),
                build_tool_step(2, "ACTIVE"),
                build_tool_step(1, "DONE"),
            ],
            (4, 1),
        ),
        (
            [
                INIT,
                build_tool_step(1, "ACTIVE"),
                build_tool_step(2, "ACTIVE"),
                build_tool_step(1, "DONE"),
                build_antigravity_step(3, "subagent", "ACTIVE"),
                build_tool_step(2, "DONE"),
            ],
            (4, 1),
        ),
        ([INIT, build_antigravity_step(1, "user_input", "ACTIVE"), "not json"], (3, 3)),
        (
            [
                INIT,
                build_antigravity_step(1, "agent_response", "ACTIVE", text_delta="Read"),
                build_antigravity_result("ERROR"),
            ],
            (3, 3),
        ),
    ],
    ids=[
        "no unfinished step",
        "message without its last event",
        "tool step without its last event",
        "tool step that ends with ERROR",
        "sub-agent step without its last event",
        "tool step without a row before one with a row",
        "tool step with a row from its second event",
        "tool step during an unfinished message",
        "message that starts during a tool step",
        "finished message that overlaps an unfinished one",
        "finished tool step that overlaps an unfinished one",
        "chain of two finished steps that overlap",
        "unfinished step of another type",
        "result event after an unfinished step",
    ],
)
def test_workgraph_counts_the_printable_and_the_complete_lines_of_an_antigravity_stdout(
    stdout_lines: list[str], expected_counts: tuple[int, int]
) -> None:
    assert antigravity.count_followed_lines(stdout_lines) == expected_counts


def test_no_variable_names_the_harness_home_of_antigravity() -> None:
    assert antigravity.build_interactive_home_variable(Path("/srv/agy-home")) is None


def test_the_interactive_antigravity_arguments_start_with_the_harness_home_of_the_invocation(
    tmp_path: Path,
) -> None:
    agent_directory = tmp_path / "plan.take-over.antigravity"
    invocation = build_interactive_invocation(
        agent_directory, model="gemini-4-neon", harness_home=Path("/srv/agy home")
    )
    assert antigravity.build_interactive_arguments(invocation) == [
        "--gemini_dir=/srv/agy home",
        "--add-dir",
        str(agent_directory),
        "--model",
        "gemini-4-neon",
        "--effort",
        "high",
        "--conversation",
        "session-1",
    ]
    rule_file = agent_directory / ".agents" / "rules" / "agent.md"
    assert rule_file.read_bytes() == b"---\ntrigger: always_on\n---\nYou are the planner.\n"

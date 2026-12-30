"""Tests for the Amp harness: the argv, the result reader, the session reader, and the transcript,
called without a run."""

from functools import partial
from pathlib import Path
from typing import Any

import pytest

from tests.util.harness_output import (
    OUTCOME_INSTRUCTION_TEXT,
    TWO_OUTCOMES_SCHEMA_TEXT,
    WINDOW_END,
    WINDOW_START,
    build_agent_invocation,
    build_amp_line,
    build_interactive_invocation,
    read_row_texts_and_styles,
)
from workgraph.harness import amp
from workgraph.harness.harness import AgentInvocation, NodeFailure

build_invocation = partial(build_agent_invocation, model="medium", effort="high")


def read_argv(invocation: AgentInvocation) -> list[str]:
    """Return the argv of the invocation, read inside the with block."""
    with amp.build_argv(invocation) as argv:
        return list(argv)


def test_the_interactive_amp_arguments_continue_the_session_and_write_no_file(
    tmp_path: Path,
) -> None:
    entries_before = sorted(tmp_path.iterdir())
    invocation = build_interactive_invocation(tmp_path / "plan.take-over.amp")
    assert amp.build_interactive_arguments(invocation) == ["threads", "continue", "session-1"]
    assert sorted(tmp_path.iterdir()) == entries_before


def test_the_interactive_home_variable_of_amp_names_the_parent_directory_of_the_harness_home() -> (
    None
):
    home_variable = amp.build_interactive_home_variable(Path("/srv/amp-data/amp"))
    assert home_variable == ("XDG_DATA_HOME", "/srv/amp-data")


@pytest.mark.parametrize(
    "arguments",
    [[], ["--no-ide"]],
    ids=["empty list", "list with items"],
)
def test_a_fresh_amp_argv_holds_the_arguments_of_workgraph_then_the_fresh_argument_list(
    arguments: list[str],
) -> None:
    argv = read_argv(
        build_invocation(
            model="medium",
            outcomes=["done", "again"],
            agent_definition={
                "description": "Plans the work.",
                "prompt": "You are the planner.",
                "tools": "Read, Grep",
            },
            arguments=arguments,
            resume_arguments=["--resume-item"],
        )
    )
    assert argv == [
        "amp",
        "--execute=You are the planner.\n\n" + OUTCOME_INSTRUCTION_TEXT + TWO_OUTCOMES_SCHEMA_TEXT,
        "--stream-json",
        "--no-archive-after-execute",
        "--mode",
        "medium",
        *arguments,
    ]


def test_a_fresh_amp_argv_of_a_provider_model_holds_the_effort_before_the_fresh_argument_list() -> (
    None
):
    argv = read_argv(
        build_invocation(
            model="openai/gpt-6-astra",
            effort="xhigh",
            outcomes=["done", "again"],
            arguments=["--no-ide"],
        )
    )
    assert argv == [
        "amp",
        "--execute=You are the planner.\n\n" + OUTCOME_INSTRUCTION_TEXT + TWO_OUTCOMES_SCHEMA_TEXT,
        "--stream-json",
        "--no-archive-after-execute",
        "--mode",
        "openai/gpt-6-astra",
        "--effort",
        "xhigh",
        "--no-ide",
    ]


@pytest.mark.parametrize(
    "resume_arguments",
    [[], ["--no-ide"]],
    ids=["empty list", "list with items"],
)
def test_a_resumed_amp_argv_continues_the_agent_session_with_the_outcome_instruction_then_the_resume_argument_list(
    resume_arguments: list[str],
) -> None:
    argv = read_argv(
        build_invocation(
            session="T-1",
            model="openai/gpt-6-astra",
            outcomes=["done", "again"],
            arguments=["--fresh-item"],
            resume_arguments=resume_arguments,
        )
    )
    assert argv == [
        "amp",
        "threads",
        "continue",
        "T-1",
        "--execute=" + OUTCOME_INSTRUCTION_TEXT + TWO_OUTCOMES_SCHEMA_TEXT,
        "--stream-json",
        *resume_arguments,
    ]


@pytest.mark.parametrize("session", [None, "T-1"])
def test_no_amp_argv_holds_the_stdin_prompt(session: str | None) -> None:
    argv = read_argv(build_invocation(prompt="issue #9", session=session))
    assert [item for item in argv if "issue #9" in item] == []


def test_workgraph_reads_the_json_of_an_amp_success_result_text_and_no_cost() -> None:
    stdout_lines = [
        build_amp_line(
            "system", subtype="init", session_id="T-1", tools=["Bash", "Read"], agent_mode="medium"
        ),
        build_amp_line(
            "assistant",
            message={
                "role": "assistant",
                "content": [{"type": "text", "text": "Planning the work."}],
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 1200, "output_tokens": 80},
            },
            parent_tool_use_id=None,
            session_id="T-1",
        ),
        build_amp_line(
            "result",
            subtype="success",
            is_error=False,
            result='{"outcome": "done", "handoff": "Plan."}',
            session_id="T-1",
        ),
    ]
    assert amp.read_result(build_invocation(), stdout_lines) == (
        {"outcome": "done", "handoff": "Plan."},
        0.0,
    )


@pytest.mark.parametrize(
    "result_field",
    [{"result": "I am done."}, {"result": ""}, {"result": None}, {"result": 5}, {}],
    ids=["prose", "empty-string", "none", "number", "no-result-key"],
)
def test_workgraph_reads_no_structured_output_from_an_amp_result_text_without_json(
    result_field: dict[str, object],
) -> None:
    stdout_lines = [
        build_amp_line(
            "result", subtype="success", is_error=False, session_id="T-1", **result_field
        )
    ]
    assert amp.read_result(build_invocation(), stdout_lines) == (None, 0.0)


def test_workgraph_reads_the_outcome_from_the_last_amp_result_line() -> None:
    stdout_lines = [
        build_amp_line(
            "result",
            subtype="success",
            is_error=False,
            result='{"outcome": "done"}',
            session_id="T-1",
        ),
        build_amp_line(
            "result", subtype="error_during_execution", is_error=True, error="fixture error"
        ),
    ]
    with pytest.raises(NodeFailure) as failure:
        amp.read_result(build_invocation(), stdout_lines)
    assert str(failure.value) == "node 'plan': agent reported an error: fixture error"
    assert failure.value.cost == 0.0
    assert failure.value.agent_error_message == "fixture error"


@pytest.mark.parametrize(
    "error_fields",
    [{}, {"error": 5}],
    ids=["no-error-key", "error-not-a-string"],
)
def test_workgraph_fails_with_the_subtype_of_an_amp_error_result_without_an_error_string(
    error_fields: dict[str, object],
) -> None:
    stdout_lines = [
        build_amp_line("result", subtype="error_max_turns", is_error=True, **error_fields)
    ]
    with pytest.raises(NodeFailure) as failure:
        amp.read_result(build_invocation(), stdout_lines)
    assert str(failure.value) == "node 'plan': agent reported an error: error_max_turns"
    assert failure.value.cost == 0.0
    assert failure.value.agent_error_message == "error_max_turns"


@pytest.mark.parametrize(
    ("result_fields", "reported_value"),
    [
        ({}, "None"),
        ({"error": 5}, "None"),
        ({"subtype": 7}, "7"),
        ({"error": 5, "subtype": 7}, "7"),
    ],
    ids=["no-error-or-subtype", "error-not-a-string", "subtype-not-a-string", "neither-a-string"],
)
def test_workgraph_fails_without_an_agent_error_message_on_an_amp_error_result_without_an_error_or_a_subtype_string(
    result_fields: dict[str, object], reported_value: str
) -> None:
    stdout_lines = [build_amp_line("result", is_error=True, **result_fields)]
    with pytest.raises(NodeFailure) as failure:
        amp.read_result(build_invocation(), stdout_lines)
    assert str(failure.value) == f"node 'plan': agent reported an error: {reported_value}"
    assert failure.value.cost == 0.0
    assert failure.value.agent_error_message is None


def test_workgraph_fails_with_the_last_system_error_of_an_amp_stdout_without_a_result() -> None:
    stdout_lines = [
        build_amp_line("system", subtype="error_during_execution", error="first"),
        build_amp_line("system", subtype="error_max_turns", error="fixture system error"),
        build_amp_line(
            "system", subtype="init", session_id="T-1", tools=["Bash", "Read"], agent_mode="medium"
        ),
    ]
    with pytest.raises(NodeFailure) as failure:
        amp.read_result(build_invocation(), stdout_lines)
    assert str(failure.value) == "node 'plan': agent reported an error: fixture system error"
    assert failure.value.cost == 0.0
    assert failure.value.agent_error_message == "fixture system error"


def test_workgraph_fails_on_an_amp_stdout_without_a_result_or_a_system_error() -> None:
    stdout_lines = [
        "not json",
        build_amp_line(
            "system", subtype="init", session_id="T-1", tools=["Bash", "Read"], agent_mode="medium"
        ),
        build_amp_line(
            "assistant",
            message={
                "role": "assistant",
                "content": [{"type": "text", "text": "Planning the work."}],
                "stop_reason": "end_turn",
            },
            parent_tool_use_id=None,
            session_id="T-1",
        ),
    ]
    with pytest.raises(NodeFailure) as failure:
        amp.read_result(build_invocation(), stdout_lines)
    assert str(failure.value) == "node 'plan': agent output holds no result event"
    assert failure.value.cost == 0.0


def test_workgraph_reads_the_amp_session_from_the_last_non_empty_session_id() -> None:
    stdout_lines = [
        build_amp_line("system", subtype="init", session_id="T-1"),
        build_amp_line("user", session_id="T-2"),
        build_amp_line("assistant", session_id=""),
        build_amp_line("result", subtype="success", session_id=7),
    ]
    assert amp.read_session(stdout_lines) == "T-2"


def test_workgraph_reads_no_session_from_an_amp_stdout_without_a_session_id() -> None:
    stdout_lines = [
        "not json",
        build_amp_line(
            "assistant",
            message={
                "role": "assistant",
                "content": [{"type": "text", "text": "Planning the work."}],
                "stop_reason": "end_turn",
            },
            parent_tool_use_id=None,
        ),
    ]
    assert amp.read_session(stdout_lines) is None


def build_assistant_line(content: list[dict[str, Any]], parent_tool_use_id: str | None) -> str:
    """Build one assistant line of the session T-1 with the content blocks."""
    return build_amp_line(
        "assistant",
        message={"role": "assistant", "content": content, "stop_reason": "end_turn"},
        parent_tool_use_id=parent_tool_use_id,
        session_id="T-1",
    )


def test_workgraph_renders_the_amp_text_blocks_tool_calls_sub_agent_rows_and_the_handoff() -> None:
    stdout_lines = [
        build_amp_line(
            "system", subtype="init", session_id="T-1", tools=["Bash", "Read"], agent_mode="medium"
        ),
        build_amp_line(
            "user",
            message={"role": "user", "content": [{"type": "text", "text": "issue #9"}]},
            parent_tool_use_id=None,
            session_id="T-1",
        ),
        build_assistant_line(
            [{"type": "text", "text": "Reading run.py.\nDone."}], parent_tool_use_id=None
        ),
        build_assistant_line(
            [{"type": "tool_use", "id": "toolu_01", "name": "Bash", "input": {"command": "ls"}}],
            parent_tool_use_id=None,
        ),
        build_assistant_line(
            [
                {
                    "type": "tool_use",
                    "id": "toolu_03",
                    "name": "Read",
                    "input": {"file_path": "run.py"},
                },
                {"type": "text", "text": "Sub-agent notes."},
            ],
            parent_tool_use_id="toolu_02",
        ),
        build_assistant_line(
            [{"type": "text", "text": '{"outcome": "done", "handoff": "Plan.\\nTwo steps."}'}],
            parent_tool_use_id=None,
        ),
        build_amp_line(
            "result",
            subtype="success",
            is_error=False,
            result='{"outcome": "done", "handoff": "Plan.\\nTwo steps."}',
            session_id="T-1",
        ),
    ]
    assert read_row_texts_and_styles(amp.render_transcript(stdout_lines)) == [
        ("Reading run.py.", ""),
        ("Done.", ""),
        ("▸ Bash: ls", "bold"),
        ("  ▸ Read: run.py", "bold"),
        ("  Sub-agent notes.", ""),
        ("Plan.", ""),
        ("Two steps.", ""),
    ]


@pytest.mark.parametrize(
    "message",
    ["text", {"content": "text"}, {"content": None}],
    ids=["message-is-a-string", "content-is-a-string", "content-is-none"],
)
def test_workgraph_renders_no_row_for_an_amp_assistant_line_without_a_content_list(
    message: object,
) -> None:
    stdout_lines = [
        build_amp_line("assistant", message=message, parent_tool_use_id=None, session_id="T-1")
    ]
    assert amp.render_transcript(stdout_lines) == []


@pytest.mark.parametrize(
    "block",
    [
        {"type": "thinking", "thinking": "x"},
        "text",
        {"type": "text", "text": 5},
        {"type": "tool_use", "name": "Bash", "input": "ls"},
        {"type": "tool_use", "input": {"command": "ls"}},
    ],
    ids=[
        "thinking-block",
        "block-is-a-string",
        "text-is-not-a-string",
        "tool-input-is-not-an-object",
        "tool-call-has-no-name",
    ],
)
def test_workgraph_renders_no_row_for_an_amp_block_of_another_type_or_shape(block: object) -> None:
    stdout_lines = [
        build_amp_line(
            "assistant",
            message={"role": "assistant", "content": [block], "stop_reason": "end_turn"},
            parent_tool_use_id=None,
            session_id="T-1",
        )
    ]
    assert amp.render_transcript(stdout_lines) == []


def write_usage_command(directory: Path, output: str) -> list[str]:
    """Write an executable that records its arguments and XDG_DATA_HOME, then prints output."""
    script = directory / "amp"
    script.write_text(
        "#!/bin/sh\n"
        f'printf \'%s\\n\' "$*" > "{directory}/argv.txt"\n'
        f'printf \'%s\' "$XDG_DATA_HOME" > "{directory}/xdg.txt"\n'
        f"cat <<'FIXTURE'\n{output}\nFIXTURE\n"
    )
    script.chmod(0o755)
    return [str(script)]


@pytest.fixture(autouse=True)
def no_settle_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    """Disable the wait between usage reads, so a test does not sleep."""
    monkeypatch.setattr(amp, "_USAGE_SETTLE_SECONDS", 0)


def write_sequenced_usage_command(directory: Path, outputs: list[str]) -> list[str]:
    """Write an executable that prints one output per call, and the last output after that."""
    script = directory / "amp"
    (directory / "outputs.txt").write_text("\n".join(outputs) + "\n")
    script.write_text(
        "#!/bin/sh\n"
        f'count=$(cat "{directory}/count.txt" 2>/dev/null || echo 0)\n'
        f'echo $((count + 1)) > "{directory}/count.txt"\n'
        f'line=$(sed -n "$((count + 1))p" "{directory}/outputs.txt")\n'
        f'[ -n "$line" ] || line=$(tail -n 1 "{directory}/outputs.txt")\n'
        'echo "$line"\n'
    )
    script.chmod(0o755)
    return [str(script)]


@pytest.mark.parametrize(
    ("output", "cost"),
    [
        (
            "Cost: $0.10\nYour personal Anthropic was used for some inference, with an estimated "
            "token list price of $0.02.",
            0.12,
        ),
        ("Cost: $0.07\nTotal tokens: 4,000", 0.07),
        (
            "Cost: $0.00\nYour personal Anthropic was used for some inference, with an estimated "
            "token list price of $0.43.",
            0.43,
        ),
        (
            "Your personal Anthropic was used for some inference, with an estimated "
            "token list price of $0.43.",
            0.43,
        ),
    ],
    ids=["credits-and-estimate", "credits-only", "estimate-only", "estimate-without-cost-line"],
)
def test_workgraph_sums_the_credits_and_the_list_price_estimate_of_an_amp_usage_window(
    tmp_path: Path, output: str, cost: float
) -> None:
    command = write_usage_command(tmp_path, output)
    assert amp.read_usage_cost(
        build_invocation(), command, "T-1", WINDOW_START, WINDOW_END
    ) == pytest.approx(cost)


@pytest.mark.parametrize(
    "output",
    ["Usage information is currently unavailable for this thread.", "Thread not found."],
    ids=["unavailable", "no-cost-line"],
)
def test_workgraph_reads_no_cost_from_an_amp_usage_report_without_usage(
    tmp_path: Path, output: str
) -> None:
    command = write_usage_command(tmp_path, output)
    assert amp.read_usage_cost(build_invocation(), command, "T-1", WINDOW_START, WINDOW_END) is None


def test_workgraph_reads_no_cost_when_the_amp_command_is_missing(tmp_path: Path) -> None:
    command = [str(tmp_path / "missing-amp")]
    assert amp.read_usage_cost(build_invocation(), command, "T-1", WINDOW_START, WINDOW_END) is None


def test_the_usage_query_names_the_thread_and_the_window_in_utc(tmp_path: Path) -> None:
    command = write_usage_command(tmp_path, "Cost: $0.00")
    assert amp.read_usage_cost(build_invocation(), command, "T-1", WINDOW_START, WINDOW_END) == 0.0
    assert (tmp_path / "argv.txt").read_text() == (
        "threads usage T-1 --details --start 2026-11-24T19:05:52Z --end 2026-11-24T19:06:00Z\n"
    )


def test_the_usage_query_reads_the_data_directory_of_the_node_amp_home(tmp_path: Path) -> None:
    command = write_usage_command(tmp_path, "Cost: $0.00")
    invocation = build_invocation(home_mount_source=tmp_path / "amp-home" / "amp")
    assert amp.read_usage_cost(invocation, command, "T-1", WINDOW_START, WINDOW_END) == 0.0
    assert (tmp_path / "xdg.txt").read_text() == str(tmp_path / "amp-home")


def test_workgraph_repeats_the_amp_usage_read_until_two_reads_agree(tmp_path: Path) -> None:
    outputs = ["Cost: $0.01", "Cost: $0.02", "Cost: $0.02"]
    command = write_sequenced_usage_command(tmp_path, outputs)
    cost = amp.read_usage_cost(build_invocation(), command, "T-1", WINDOW_START, WINDOW_END)
    assert cost == pytest.approx(0.02)
    assert (tmp_path / "count.txt").read_text() == "3\n"


def test_workgraph_stops_reading_an_amp_usage_that_keeps_changing_after_the_last_allowed_read(
    tmp_path: Path,
) -> None:
    outputs = [f"Cost: $0.0{read_index}" for read_index in range(1, 7)]
    command = write_sequenced_usage_command(tmp_path, outputs)
    cost = amp.read_usage_cost(build_invocation(), command, "T-1", WINDOW_START, WINDOW_END)
    assert cost == pytest.approx(0.06)
    assert (tmp_path / "count.txt").read_text() == "6\n"


def test_workgraph_renders_every_new_amp_line_in_a_followed_view() -> None:
    stdout_lines = [
        build_assistant_line(
            [{"type": "text", "text": "Reading run.py."}], parent_tool_use_id=None
        ),
        build_assistant_line(
            [{"type": "tool_use", "id": "toolu_01", "name": "Bash", "input": {"command": "ls"}}],
            parent_tool_use_id=None,
        ),
    ]
    assert amp.count_followed_lines(stdout_lines) == (2, 2)

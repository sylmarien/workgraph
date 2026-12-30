"""Tests for the harness interface: the node failure, the agent invocation, the shared readers and
renderers, and the harness lookup."""

from functools import partial
from pathlib import Path
from typing import Any

import pytest
from rich.text import Text

from tests.util.harness_output import (
    build_agent_invocation,
    build_assistant_event,
    build_text_block,
    build_tool_use_block,
    read_row_texts_and_styles,
)
from workgraph.harness.harness import (
    NodeFailure,
    find_harness,
    iter_jsonl_events,
    read_last_value,
    read_narration,
    render_assistant_rows,
    resolve_default_home,
    split_at_newlines,
    split_lines,
    summarize_tool_input,
    zero_invalid_cost,
)

build_invocation = partial(build_agent_invocation, model="opus", effort="high")


@pytest.mark.parametrize(
    ("arguments", "keyword_arguments", "expected_cost", "expected_agent_error_message"),
    [
        (("boom",), {}, 0.0, None),
        (("boom", 0.4), {}, 0.4, None),
        (("boom", 0.4), {"agent_error_message": "M"}, 0.4, "M"),
    ],
    ids=["without cost", "with cost", "with agent error message"],
)
def test_a_node_failure_carries_its_message_its_cost_its_agent_error_message_and_no_session(
    arguments: tuple[Any, ...],
    keyword_arguments: dict[str, Any],
    expected_cost: float,
    expected_agent_error_message: str | None,
) -> None:
    failure = NodeFailure(*arguments, **keyword_arguments)
    assert str(failure) == "boom"
    assert failure.cost == pytest.approx(expected_cost)
    assert failure.agent_error_message == expected_agent_error_message
    assert failure.session is None


def test_the_outcome_schema_enumerates_the_outcomes_of_the_invocation() -> None:
    assert build_invocation(outcomes=["done", "again"]).outcome_schema == {
        "type": "object",
        "properties": {
            "outcome": {"enum": ["done", "again"]},
            "handoff": {
                "type": "string",
                "description": "Optional free text delivered to the next node of the workflow.",
            },
        },
        "required": ["outcome"],
    }


@pytest.mark.parametrize(
    ("spawn_session", "expected_cost"),
    [("plan-1", 0.2), ("plan-2", 0.0), (None, 0.0)],
)
def test_the_previous_cost_counts_only_for_the_session_that_the_invocation_resumes(
    spawn_session: str | None, expected_cost: float
) -> None:
    invocation = build_invocation(session="plan-1", previous_cost=0.2)
    assert invocation.get_previous_cost(spawn_session) == pytest.approx(expected_cost)


def test_an_invocation_without_a_session_has_no_previous_cost() -> None:
    assert build_invocation(previous_cost=0.2).get_previous_cost("plan-1") == 0.0


@pytest.mark.parametrize(
    ("session", "argument_lists", "expected_arguments"),
    [
        (
            None,
            {"arguments": ["--fresh-item"], "resume_arguments": ["--resume-item"]},
            ["--fresh-item"],
        ),
        (
            "sess-1",
            {"arguments": ["--fresh-item"], "resume_arguments": ["--resume-item"]},
            ["--resume-item"],
        ),
        ("sess-1", {"arguments": ["--fresh-item"], "resume_arguments": []}, []),
        (None, {"arguments": [], "resume_arguments": ["--resume-item"]}, []),
        ("sess-1", {}, []),
        (None, {}, []),
    ],
    ids=[
        "fresh spawn",
        "resumed spawn",
        "resumed spawn with an empty resume list",
        "fresh spawn with an empty fresh list",
        "resumed spawn with no list",
        "fresh spawn with no list",
    ],
)
def test_the_spawn_arguments_of_an_invocation_are_its_resume_argument_list_with_a_session_and_its_fresh_argument_list_without(  # noqa: E501
    session: str | None, argument_lists: dict[str, list[str]], expected_arguments: list[str]
) -> None:
    invocation = build_invocation(session=session, **argument_lists)
    assert invocation.spawn_arguments == expected_arguments


def test_iter_jsonl_events_yields_only_the_json_objects_among_the_lines() -> None:
    lines = ['{"type": "result"}', "not json", "5", "[1]", '"text"', "null"]
    assert list(iter_jsonl_events(lines)) == [{"type": "result"}]


@pytest.mark.parametrize(
    ("cost", "expected_cost"),
    [
        (0.42, 0.42),
        (0.0, 0.0),
        (-0.5, 0.0),
        (float("nan"), 0.0),
        (float("inf"), 0.0),
        (float("-inf"), 0.0),
    ],
    ids=["positive", "zero", "negative", "nan", "infinity", "negative infinity"],
)
def test_zero_invalid_cost_returns_zero_for_a_negative_or_non_finite_cost(
    cost: float, expected_cost: float
) -> None:
    assert zero_invalid_cost(cost) == pytest.approx(expected_cost)


@pytest.mark.parametrize(
    ("events", "expected_value"),
    [
        ([{"id": "a"}, {"id": "b"}, {"id": ""}, {"id": 7}, {}], "b"),
        ([{"id": 7}, {}], None),
        ([], None),
    ],
    ids=["strings", "no string", "no event"],
)
def test_read_last_value_returns_the_last_non_empty_string_of_the_key(
    events: list[dict[str, Any]], expected_value: str | None
) -> None:
    assert read_last_value(events, "id") == expected_value


@pytest.mark.parametrize(
    ("text", "expected_lines"),
    [
        ("a\nb\n", ["a", "b"]),
        ("a\nb", ["a", "b"]),
        ("", []),
        ("a\r\x0cb\n", ["a\r\x0cb"]),
        ("a\n\n", ["a", ""]),
    ],
    ids=["final newline", "no final newline", "empty", "carriage return", "empty line"],
)
def test_split_at_newlines_splits_at_newlines_only_and_drops_an_empty_last_line(
    text: str, expected_lines: list[str]
) -> None:
    assert split_at_newlines(text) == expected_lines


@pytest.mark.parametrize(
    ("text", "expected_rows"), [(None, []), ("a\nb\n", ["a", "b"])], ids=["none", "two lines"]
)
def test_split_lines_returns_one_row_per_line(text: str | None, expected_rows: list[str]) -> None:
    assert [str(row) for row in split_lines(text)] == expected_rows


@pytest.mark.parametrize(
    ("tool_input", "expected_summary"),
    [
        ({"file_path": "a.py", "command": "ls"}, "ls"),
        ({"pattern": "def", "url": "https://example.com"}, "def"),
        ({"url": 5}, "5"),
        ({"Path": "a.py", "CommandLine": "ls"}, "ls"),
        ({"Path": "a.py"}, "a.py"),
        ({"CommandLine": "ls", "url": "https://example.com"}, "https://example.com"),
        ({"path": "a.py"}, '{"path": "a.py"}'),
    ],
    ids=[
        "command first",
        "pattern before url",
        "non-string value",
        "CommandLine before Path",
        "Path",
        "url before CommandLine",
        "no well-known key",
    ],
)
def test_summarize_tool_input_returns_the_first_well_known_value_else_the_json(
    tool_input: dict[str, Any], expected_summary: str
) -> None:
    assert summarize_tool_input(tool_input) == expected_summary


def test_summarize_tool_input_shortens_a_long_tool_input_without_a_well_known_key() -> None:
    tool_input = {
        "description": "Explore",
        "prompt": "Find the journal writer and name every function that appends an event to the journal file.",
    }
    assert (
        summarize_tool_input(tool_input)
        == '{"description": "Explore", "prompt": "Find the journal writer and name every function that...'
    )


@pytest.mark.parametrize(
    ("agent_message_text", "expected_narration"),
    [
        ('{"outcome": "done", "handoff": "Plan."}', "Plan."),
        ('{"outcome": "done", "handoff": null}', None),
        ('{"note": 1}', '{"note": 1}'),
        ("[1]", "[1]"),
        ("5", "5"),
        ("prose", "prose"),
    ],
    ids=["handoff", "null handoff", "no handoff", "list", "number", "prose"],
)
def test_read_narration_returns_the_handoff_of_a_json_object_else_the_text(
    agent_message_text: str, expected_narration: str | None
) -> None:
    assert read_narration(agent_message_text) == expected_narration


def test_render_assistant_rows_returns_the_rendered_text_and_the_tool_calls_that_are_not_hidden() -> (
    None
):
    line = build_assistant_event(
        build_text_block("Reading."),
        build_tool_use_block("Hidden", command="pwd"),
        build_tool_use_block("Bash", command="ls"),
    )

    def render_text(text: str) -> list[Text]:
        return [Text(f"first {text}"), Text(f"second {text}")]

    rows = render_assistant_rows([line], render_text, hidden_tool_names=("Hidden",))
    assert read_row_texts_and_styles(rows) == [
        ("first Reading.", ""),
        ("second Reading.", ""),
        ("▸ Bash: ls", "bold"),
    ]


@pytest.mark.parametrize(
    ("harness_name", "home_variable", "default_home"),
    [
        ("claude", "CLAUDE_CONFIG_DIR", "~/.claude"),
        ("codex", "CODEX_HOME", "~/.codex"),
        ("pi", "PI_CODING_AGENT_DIR", "~/.pi/agent"),
        ("copilot", "COPILOT_HOME", "~/.copilot"),
        ("amp", None, "~/.local/share/amp"),
        ("antigravity", None, "~/.gemini"),
    ],
)
def test_find_harness_returns_the_module_that_the_harness_name_selects(
    harness_name: str, home_variable: str | None, default_home: str
) -> None:
    assert home_variable == find_harness(harness_name).HOME_VARIABLE
    assert default_home == find_harness(harness_name).DEFAULT_HOME


@pytest.mark.parametrize(
    ("harness_name", "relative_home"),
    [
        ("claude", ".claude"),
        ("codex", ".codex"),
        ("pi", ".pi/agent"),
        ("copilot", ".copilot"),
        ("amp", ".local/share/amp"),
        ("antigravity", ".gemini"),
    ],
)
def test_the_default_home_of_a_harness_resolves_under_the_home_directory(
    home: Path, harness_name: str, relative_home: str
) -> None:
    assert resolve_default_home(find_harness(harness_name)) == f"{home}/{relative_home}"

"""Tests for the Copilot harness: the agent file, the argv, the result reader, and the transcript,
called without a run."""

import json
from functools import partial
from pathlib import Path

import pytest

from tests.util.harness_output import (
    OUTCOME_INSTRUCTION_TEXT,
    TWO_OUTCOMES_SCHEMA_TEXT,
    WINDOW_END,
    WINDOW_START,
    build_agent_invocation,
    build_interactive_invocation,
    read_row_texts_and_styles,
)
from workgraph.harness import copilot
from workgraph.harness.harness import AgentInvocation, NodeFailure

build_invocation = partial(build_agent_invocation, model="mai-code-2-flash", effort="medium")


def build_agent_file_text(description: str) -> str:
    """Return the whole text of the agent file of the planner with the description."""
    return (
        f'---\nname: "planner"\ndescription: "{description}"\n---\n'
        "You are the planner.\n\n"
        f"{OUTCOME_INSTRUCTION_TEXT}{TWO_OUTCOMES_SCHEMA_TEXT}\n"
    )


def build_event(event_type: str, **data: object) -> str:
    """Return one JSONL event of the Copilot CLI with the data."""
    return json.dumps({"type": event_type, "data": data})


def build_result(exit_code: object = 0, session_id: object = "sess-1") -> str:
    """Return the result event that closes a spawn."""
    return json.dumps({"type": "result", "sessionId": session_id, "exitCode": exit_code})


def build_agent_message(content: object) -> str:
    """Return an assistant message event with the content."""
    return build_event("assistant.message", content=content, toolRequests=[])


def build_checkpoint(total_nano_aiu: object) -> str:
    """Return a usage checkpoint event with the cumulative session cost."""
    return build_event("session.usage_checkpoint", totalNanoAiu=total_nano_aiu)


def build_subagent_event(event_type: str, agent_id: str = "x1") -> str:
    """Return an event of a sub-agent, which names its agent outside the data."""
    return json.dumps({"type": event_type, "agentId": agent_id, "data": {}})


DONE_MESSAGE = build_agent_message('{"outcome": "done"}')
SESSION_START = build_event("session.start", sessionId="sess-1")
SUBAGENT_STARTED = build_subagent_event("subagent.started")
BACKGROUND_WAIT_TIMEOUT_WARNING = build_event(
    "session.warning",
    warningType="background_task_wait_timeout",
    message="Timed out after 600s waiting for background tasks to finish.",
)


def read_argv(invocation: AgentInvocation) -> list[str]:
    """Return the argv of the invocation, read inside the with block."""
    with copilot.build_argv(invocation) as argv:
        return list(argv)


@pytest.mark.parametrize(
    "arguments",
    [[], ["--no-ask-user", "--allow-tool", "shell(git:*)"]],
    ids=["empty list", "list with items"],
)
def test_a_fresh_copilot_argv_holds_the_arguments_of_workgraph_then_the_fresh_argument_list(
    tmp_path: Path, arguments: list[str]
) -> None:
    argv = read_argv(
        build_invocation(
            outcomes=["done", "again"],
            agent_directory=tmp_path / "plan#1.agent",
            arguments=arguments,
            resume_arguments=["--resume-item"],
        )
    )
    assert argv == [
        "copilot",
        "--output-format",
        "json",
        "--add-dir",
        str(tmp_path / "plan#1.agent"),
        "--agent",
        "planner",
        "--model",
        "mai-code-2-flash",
        "--reasoning-effort",
        "medium",
        *arguments,
    ]
    agent_file = tmp_path / "plan#1.agent" / ".github" / "agents" / "planner.agent.md"
    assert agent_file.read_text() == build_agent_file_text("Plans the work.")


def test_the_interactive_copilot_arguments_resume_the_session_with_an_agent_file_without_the_outcome_instruction(
    tmp_path: Path,
) -> None:
    agent_directory = tmp_path / "plan.take-over.copilot"
    arguments = copilot.build_interactive_arguments(build_interactive_invocation(agent_directory))
    assert arguments == [
        "--add-dir",
        str(agent_directory),
        "--agent",
        "planner",
        "--model",
        "opus",
        "--reasoning-effort",
        "high",
        "--resume=session-1",
    ]
    agent_file = agent_directory / ".github" / "agents" / "planner.agent.md"
    assert agent_file.read_text() == (
        '---\nname: "planner"\ndescription: "Plans the work."\n---\nYou are the planner.\n'
    )


def test_the_interactive_home_variable_of_copilot_names_the_harness_home() -> None:
    home_variable = copilot.build_interactive_home_variable(Path("/srv/copilot-home"))
    assert home_variable == ("COPILOT_HOME", "/srv/copilot-home")


def test_the_prompt_is_not_an_argument(tmp_path: Path) -> None:
    argv = read_argv(build_invocation(prompt="issue #9", agent_directory=tmp_path / "x.agent"))
    assert "issue #9" not in argv
    assert "-p" not in argv and "--prompt" not in argv


@pytest.mark.parametrize(
    "resume_arguments",
    [[], ["--no-ask-user"]],
    ids=["empty list", "list with items"],
)
def test_a_resumed_copilot_argv_holds_the_session_then_the_resume_argument_list(
    tmp_path: Path, resume_arguments: list[str]
) -> None:
    argv = read_argv(
        build_invocation(
            session="sess-1",
            agent_directory=tmp_path / "x.agent",
            arguments=["--fresh-item"],
            resume_arguments=resume_arguments,
        )
    )
    assert argv == [
        "copilot",
        "--output-format",
        "json",
        "--add-dir",
        str(tmp_path / "x.agent"),
        "--agent",
        "planner",
        "--model",
        "mai-code-2-flash",
        "--reasoning-effort",
        "medium",
        "--resume=sess-1",
        *resume_arguments,
    ]


def test_workgraph_leaves_the_frontmatter_tools_out_of_the_copilot_argv_and_the_agent_file(
    tmp_path: Path,
) -> None:
    argv = read_argv(
        build_invocation(
            outcomes=["done", "again"],
            agent_definition={
                "description": "Plans the work.",
                "prompt": "You are the planner.",
                "tools": "bash",
            },
            agent_directory=tmp_path,
        )
    )
    assert argv == [
        "copilot",
        "--output-format",
        "json",
        "--add-dir",
        str(tmp_path),
        "--agent",
        "planner",
        "--model",
        "mai-code-2-flash",
        "--reasoning-effort",
        "medium",
    ]
    agent_file = tmp_path / ".github" / "agents" / "planner.agent.md"
    assert agent_file.read_text() == build_agent_file_text("Plans the work.")


def test_an_agent_without_a_description_is_named_by_its_agent(tmp_path: Path) -> None:
    read_argv(
        build_invocation(
            outcomes=["done", "again"],
            agent_definition={"prompt": "You are the planner."},
            agent_directory=tmp_path,
        )
    )
    agent_file = tmp_path / ".github" / "agents" / "planner.agent.md"
    assert agent_file.read_text() == build_agent_file_text("planner")


def test_an_agent_directory_that_cannot_be_written_is_a_spawn_failure(tmp_path: Path) -> None:
    blocked = tmp_path / "blocked"
    blocked.write_text("a file, not a directory")
    with (
        pytest.raises(NodeFailure) as failure,
        copilot.build_argv(build_invocation(agent_directory=blocked)),
    ):
        pass
    assert str(failure.value) == (
        f"node 'plan': spawn failure: [Errno 20] Not a directory: '{blocked}/.github/agents'"
    )
    assert failure.value.cost == 0.0


def test_workgraph_reads_the_copilot_cost_from_the_checkpoint_total_in_usd() -> None:
    stdout = [build_checkpoint(15_436_000), DONE_MESSAGE, build_result()]
    output, cost = copilot.read_result(build_invocation(), stdout)
    assert output == {"outcome": "done"}
    assert cost == pytest.approx(0.00015436)


def test_workgraph_reads_the_copilot_cost_from_the_last_checkpoint_total() -> None:
    stdout = [
        build_checkpoint(100_000_000_000),
        build_checkpoint(200_000_000_000),
        DONE_MESSAGE,
        build_result(),
    ]
    output, cost = copilot.read_result(build_invocation(), stdout)
    assert output == {"outcome": "done"}
    assert cost == pytest.approx(2.0)


@pytest.mark.parametrize(
    "total", [None, "not a number", 10**400, True, -5, float("nan"), float("inf")]
)
def test_workgraph_counts_an_invalid_copilot_checkpoint_total_as_no_cost(total: object) -> None:
    stdout = [build_checkpoint(total), DONE_MESSAGE, build_result()]
    assert copilot.read_result(build_invocation(), stdout) == ({"outcome": "done"}, 0.0)


def test_workgraph_counts_no_cost_for_a_copilot_stdout_without_a_checkpoint() -> None:
    stdout = [DONE_MESSAGE, build_result()]
    assert copilot.read_result(build_invocation(), stdout) == ({"outcome": "done"}, 0.0)


def test_workgraph_counts_what_the_session_gained_as_the_cost_of_a_resumed_copilot_spawn() -> None:
    invocation = build_invocation(session="sess-1", previous_cost=1.0, agent_node_name="plan")
    stdout = [build_checkpoint(150_000_000_000), DONE_MESSAGE, build_result(session_id="sess-1")]
    output, cost = copilot.read_result(invocation, stdout)
    assert output == {"outcome": "done"}
    assert cost == pytest.approx(0.5)


def test_workgraph_counts_no_cost_for_a_resumed_copilot_spawn_whose_session_gained_nothing() -> (
    None
):
    invocation = build_invocation(session="sess-1", previous_cost=3.0)
    stdout = [build_checkpoint(100_000_000_000), DONE_MESSAGE, build_result(session_id="sess-1")]
    assert copilot.read_result(invocation, stdout) == ({"outcome": "done"}, 0.0)


def test_workgraph_reads_the_last_copilot_agent_message_as_the_structured_output() -> None:
    stdout = [
        build_agent_message(""),
        build_agent_message('{"outcome": "done", "handoff": "ship it"}'),
        build_result(),
    ]
    assert copilot.read_result(build_invocation(), stdout) == (
        {"outcome": "done", "handoff": "ship it"},
        0.0,
    )


def test_workgraph_reads_no_structured_output_from_a_copilot_message_that_is_not_json() -> None:
    stdout = [build_agent_message("done, I think"), build_result()]
    assert copilot.read_result(build_invocation(), stdout) == (None, 0.0)


@pytest.mark.parametrize("content", [None, 5])
def test_workgraph_reads_no_structured_output_from_a_copilot_message_without_text(
    content: object,
) -> None:
    stdout = [build_agent_message(content), build_result()]
    assert copilot.read_result(build_invocation(), stdout) == (None, 0.0)


def test_workgraph_fails_on_a_copilot_stdout_without_a_result_event() -> None:
    with pytest.raises(NodeFailure) as failure:
        copilot.read_result(build_invocation(), [build_agent_message('{"outcome": "done"}')])
    assert str(failure.value) == "node 'plan': agent output holds no result event"
    assert failure.value.cost == 0.0


def test_workgraph_fails_with_the_last_session_error_on_a_nonzero_copilot_exit_code() -> None:
    stdout = [
        build_event("session.error", message="first"),
        build_event("session.error", message='Model "x" is not available.'),
        build_result(exit_code=1),
    ]
    with pytest.raises(NodeFailure) as failure:
        copilot.read_result(build_invocation(), stdout)
    assert (
        str(failure.value) == "node 'plan': agent reported an error: Model \"x\" is not available."
    )
    assert failure.value.agent_error_message == 'Model "x" is not available.'
    assert failure.value.cost == 0.0


def test_workgraph_fails_with_the_exit_code_on_a_nonzero_copilot_exit_code_without_a_message() -> (
    None
):
    stdout = [build_event("session.error", message=None), build_result(exit_code=3)]
    with pytest.raises(NodeFailure) as failure:
        copilot.read_result(build_invocation(), stdout)
    assert str(failure.value) == "node 'plan': agent reported an error: exit code 3"
    assert failure.value.agent_error_message is None
    assert failure.value.cost == 0.0


def test_workgraph_fails_on_a_copilot_result_without_an_exit_code() -> None:
    with pytest.raises(NodeFailure) as failure:
        copilot.read_result(build_invocation(), [build_result(exit_code=None)])
    assert str(failure.value) == "node 'plan': agent reported an error: exit code None"
    assert failure.value.cost == 0.0


def test_workgraph_puts_the_cost_of_a_failed_copilot_spawn_in_its_failure() -> None:
    stdout = [build_checkpoint(100_000_000_000), build_result(exit_code=1)]
    with pytest.raises(NodeFailure) as failure:
        copilot.read_result(build_invocation(), stdout)
    assert str(failure.value) == "node 'plan': agent reported an error: exit code 1"
    assert failure.value.cost == pytest.approx(1.0)


def test_workgraph_fails_on_a_copilot_stdout_without_an_agent_message() -> None:
    with pytest.raises(NodeFailure) as failure:
        copilot.read_result(build_invocation(), [build_result()])
    assert str(failure.value) == "node 'plan': agent output holds no agent message"
    assert failure.value.cost == 0.0


@pytest.mark.parametrize(
    "events_before_the_cost",
    [
        pytest.param(
            [SESSION_START, SUBAGENT_STARTED, DONE_MESSAGE, BACKGROUND_WAIT_TIMEOUT_WARNING],
            id="no-agent-ended",
        ),
        pytest.param(
            [
                SESSION_START,
                SUBAGENT_STARTED,
                build_subagent_event("subagent.started", agent_id="x2"),
                DONE_MESSAGE,
                build_subagent_event("subagent.completed", agent_id="x2"),
                BACKGROUND_WAIT_TIMEOUT_WARNING,
            ],
            id="another-agent-completed",
        ),
    ],
)
def test_workgraph_ignores_the_copilot_outcome_after_a_wait_timeout_warning_with_an_unended_subagent(
    events_before_the_cost: list[str],
) -> None:
    stdout = [*events_before_the_cost, build_checkpoint(40_000_000_000), build_result()]
    structured_output, cost = copilot.read_result(build_invocation(), stdout)
    assert structured_output is None
    assert cost == pytest.approx(0.4)


@pytest.mark.parametrize(
    "events_before_the_cost",
    [
        pytest.param(
            [
                SESSION_START,
                SUBAGENT_STARTED,
                DONE_MESSAGE,
                build_subagent_event("subagent.completed"),
                BACKGROUND_WAIT_TIMEOUT_WARNING,
            ],
            id="agent-completed",
        ),
        pytest.param(
            [
                SESSION_START,
                SUBAGENT_STARTED,
                DONE_MESSAGE,
                build_subagent_event("subagent.failed"),
                BACKGROUND_WAIT_TIMEOUT_WARNING,
            ],
            id="agent-failed",
        ),
        pytest.param(
            [SESSION_START, DONE_MESSAGE, BACKGROUND_WAIT_TIMEOUT_WARNING],
            id="no-agent-started",
        ),
        pytest.param([SESSION_START, SUBAGENT_STARTED, DONE_MESSAGE], id="no-warning"),
        pytest.param(
            [
                SESSION_START,
                SUBAGENT_STARTED,
                DONE_MESSAGE,
                build_event("session.warning", warningType="another_warning"),
            ],
            id="another-warning-type",
        ),
    ],
)
def test_workgraph_keeps_the_copilot_outcome_without_the_wait_timeout_warning_or_the_unended_subagent(
    events_before_the_cost: list[str],
) -> None:
    stdout = [*events_before_the_cost, build_checkpoint(40_000_000_000), build_result()]
    structured_output, cost = copilot.read_result(build_invocation(), stdout)
    assert structured_output == {"outcome": "done"}
    assert cost == pytest.approx(0.4)


def test_workgraph_fails_on_a_copilot_error_that_follows_a_wait_timeout_warning() -> None:
    stdout = [
        SESSION_START,
        SUBAGENT_STARTED,
        DONE_MESSAGE,
        BACKGROUND_WAIT_TIMEOUT_WARNING,
        build_event("session.error", message="The model request failed."),
        build_checkpoint(40_000_000_000),
        build_result(exit_code=1),
    ]
    with pytest.raises(NodeFailure) as failure:
        copilot.read_result(build_invocation(), stdout)
    assert str(failure.value) == "node 'plan': agent reported an error: The model request failed."
    assert failure.value.cost == pytest.approx(0.4)


def test_workgraph_reads_the_copilot_session_from_the_last_result_event() -> None:
    stdout = [build_result(session_id="first"), build_result(session_id="second")]
    assert copilot.read_session(stdout) == "second"


@pytest.mark.parametrize(
    ("stdout_lines", "expected_session"),
    [
        ([build_event("session.start", sessionId="killed-1")], "killed-1"),
        (
            [
                build_event("session.start", sessionId="start-1"),
                build_result(session_id="result-1"),
            ],
            "result-1",
        ),
        ([build_event("session.resume")], None),
        (
            [
                build_event("session.start", sessionId="first"),
                build_event("session.start", sessionId="second"),
                build_event("session.start", sessionId=""),
            ],
            "second",
        ),
        (
            [build_event("session.start", sessionId="killed-1"), build_result(session_id=None)],
            "killed-1",
        ),
        ([json.dumps({"type": "session.start", "data": "killed-1"})], None),
        ([build_event("session.start", sessionId=5)], None),
    ],
    ids=[
        "session-start-alone",
        "result-over-session-start",
        "session-resume-alone",
        "last-session-start",
        "result-without-session",
        "data-not-an-object",
        "session-id-not-a-string",
    ],
)
def test_workgraph_reads_the_copilot_session_from_the_last_result_else_the_last_session_start(
    stdout_lines: list[str], expected_session: str | None
) -> None:
    assert copilot.read_session(stdout_lines) == expected_session


def test_workgraph_counts_no_copilot_cost_outside_the_stdout() -> None:
    assert (
        copilot.read_usage_cost(build_invocation(), ["copilot"], "sess-1", WINDOW_START, WINDOW_END)
        == 0.0
    )


def test_workgraph_renders_the_copilot_narration_and_one_row_per_tool_call() -> None:
    stdout = [
        build_event(
            "tool.execution_start",
            toolName="bash",
            arguments={"command": "echo bee > b.txt"},
        ),
        build_agent_message("I wrote the file."),
        build_event(
            "tool.execution_start",
            toolName="apply_patch",
            arguments="*** Begin Patch\n*** Add File: c.txt\n*** End Patch\n",
        ),
        build_agent_message(""),
        build_agent_message('{"outcome": "done", "handoff": "Handed off."}'),
        build_event("assistant.message_delta", deltaContent="ignored"),
        build_result(),
    ]
    assert read_row_texts_and_styles(copilot.render_transcript(stdout)) == [
        ("▸ bash: echo bee > b.txt", "bold"),
        ("I wrote the file.", ""),
        ("▸ apply_patch: *** Begin Patch *** Add File: c.txt *** End Patch", "bold"),
        ("Handed off.", ""),
    ]


def test_workgraph_renders_an_empty_summary_for_a_copilot_tool_call_without_arguments() -> None:
    stdout = [build_event("tool.execution_start", toolName="list_bash")]
    assert read_row_texts_and_styles(copilot.render_transcript(stdout)) == [
        ("▸ list_bash: {}", "bold")
    ]


def test_workgraph_renders_no_row_for_a_copilot_agent_message_without_a_data_object() -> None:
    stdout = [json.dumps({"type": "assistant.message", "data": "not an object"}), build_result()]
    assert copilot.render_transcript(stdout) == []


def test_workgraph_reads_no_structured_output_from_a_copilot_message_without_a_data_object() -> (
    None
):
    stdout = [json.dumps({"type": "assistant.message", "data": "not an object"}), build_result()]
    assert copilot.read_result(build_invocation(), stdout) == (None, 0.0)


def test_workgraph_renders_every_new_copilot_line_in_a_followed_view() -> None:
    stdout_lines = [
        build_agent_message("Reading run.py."),
        build_event("tool.execution_start", toolName="bash", arguments={"command": "ls"}),
    ]
    assert copilot.count_followed_lines(stdout_lines) == (2, 2)

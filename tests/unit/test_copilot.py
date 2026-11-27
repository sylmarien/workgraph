"""Tests for the Copilot harness: the agent file, the argv, the result reader, and the transcript,
called without a run."""

import json
from functools import partial
from pathlib import Path

import pytest

from tests.helpers import build_agent_invocation
from workgraph.harness import copilot
from workgraph.harness.harness import AgentInvocation, NodeFailure

build_invocation = partial(build_agent_invocation, model="mai-code-2-flash", effort="medium")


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


DONE_MESSAGE = build_agent_message('{"outcome": "done"}')


def read_argv(invocation: AgentInvocation) -> list[str]:
    """Return the argv of the invocation, read inside the with block."""
    with copilot.build_argv(invocation) as argv:
        return list(argv)


def flag_values(argv: list[str], flag: str) -> list[str]:
    """Return the value after each occurrence of the flag."""
    return [argv[index + 1] for index, element in enumerate(argv[:-1]) if element == flag]


def test_a_fresh_spawn_argv_names_the_agent_and_the_run_settings(tmp_path: Path) -> None:
    argv = read_argv(build_invocation(agent_directory=tmp_path / "plan#1.agent"))
    assert argv[0] == "copilot"
    assert flag_values(argv, "--add-dir") == [str(tmp_path / "plan#1.agent")]
    assert flag_values(argv, "--agent") == ["planner"]
    assert flag_values(argv, "--model") == ["mai-code-2-flash"]
    assert flag_values(argv, "--reasoning-effort") == ["medium"]
    assert "--output-format" in argv and "json" in argv
    assert "--no-ask-user" in argv and "--no-auto-update" in argv
    assert "--resume" not in " ".join(argv)


def test_the_prompt_is_not_an_argument(tmp_path: Path) -> None:
    argv = read_argv(build_invocation(prompt="issue #9", agent_directory=tmp_path / "x.agent"))
    assert "issue #9" not in argv
    assert "-p" not in argv and "--prompt" not in argv


def test_allowed_tools_and_tools_pass_their_values_as_they_are(tmp_path: Path) -> None:
    argv = read_argv(
        build_invocation(
            allowed_tools="Bash,Read", tools="bash,view", agent_directory=tmp_path / "x.agent"
        )
    )
    assert flag_values(argv, "--allow-tool") == ["Bash,Read"]
    assert flag_values(argv, "--available-tools") == ["bash,view"]


def test_no_tool_setting_adds_no_tool_flag(tmp_path: Path) -> None:
    argv = read_argv(build_invocation(agent_directory=tmp_path / "x.agent"))
    assert "--allow-tool" not in argv
    assert "--available-tools" not in argv


@pytest.mark.parametrize("session", [None, "sess-1"], ids=["fresh", "resumed"])
def test_trust_changes_no_copilot_argv(tmp_path: Path, session: str | None) -> None:
    trusted_argv = read_argv(
        build_invocation(trust=True, session=session, agent_directory=tmp_path / "x.agent")
    )
    untrusted_argv = read_argv(
        build_invocation(trust=False, session=session, agent_directory=tmp_path / "x.agent")
    )
    assert trusted_argv == untrusted_argv
    assert "--trust-folder" not in trusted_argv


def test_a_resumed_spawn_repeats_the_flags_and_names_the_session(tmp_path: Path) -> None:
    fresh = read_argv(build_invocation(agent_directory=tmp_path / "x.agent"))
    resumed = read_argv(build_invocation(session="sess-1", agent_directory=tmp_path / "x.agent"))
    assert resumed == [*fresh, "--resume=sess-1"]


def test_the_agent_file_holds_the_prompt_and_the_outcome_schema_without_tools(
    tmp_path: Path,
) -> None:
    read_argv(build_invocation(allowed_tools="Bash", tools="bash", agent_directory=tmp_path))
    agent_file = tmp_path / ".github" / "agents" / "planner.agent.md"
    text = agent_file.read_text()
    assert text.startswith('---\nname: "planner"\ndescription: "Plans the work."\n---\n')
    assert "You are the planner." in text
    assert json.dumps(build_invocation().outcome_schema) in text
    assert "tools" not in text


def test_an_agent_without_a_description_is_named_by_its_agent(tmp_path: Path) -> None:
    read_argv(
        build_invocation(
            agent_definition={"prompt": "You are the planner."}, agent_directory=tmp_path
        )
    )
    text = (tmp_path / ".github" / "agents" / "planner.agent.md").read_text()
    assert 'description: "planner"' in text


def test_an_agent_directory_that_cannot_be_written_is_a_spawn_failure(tmp_path: Path) -> None:
    blocked = tmp_path / "blocked"
    blocked.write_text("a file, not a directory")
    with (
        pytest.raises(NodeFailure, match="spawn failure"),
        copilot.build_argv(build_invocation(agent_directory=blocked)),
    ):
        pass


def test_the_cost_is_the_checkpoint_total_in_usd() -> None:
    stdout = [build_checkpoint(15_436_000), DONE_MESSAGE, build_result()]
    _output, cost = copilot.read_result(build_invocation(), stdout)
    assert cost == pytest.approx(0.00015436)


def test_the_cost_is_the_last_checkpoint_total() -> None:
    stdout = [
        build_checkpoint(100_000_000_000),
        build_checkpoint(200_000_000_000),
        DONE_MESSAGE,
        build_result(),
    ]
    _output, cost = copilot.read_result(build_invocation(), stdout)
    assert cost == pytest.approx(2.0)


@pytest.mark.parametrize("total", [None, "not a number", 10**400])
def test_an_invalid_checkpoint_total_counts_as_no_cost(total: object) -> None:
    _output, cost = copilot.read_result(
        build_invocation(), [build_checkpoint(total), DONE_MESSAGE, build_result()]
    )
    assert cost == 0.0


def test_a_run_without_a_checkpoint_costs_nothing() -> None:
    _output, cost = copilot.read_result(build_invocation(), [DONE_MESSAGE, build_result()])
    assert cost == 0.0


def test_a_resumed_spawn_pays_only_what_the_session_grew_by() -> None:
    invocation = build_invocation(session="sess-1", previous_cost=1.0, agent_node_name="plan")
    stdout = [build_checkpoint(150_000_000_000), DONE_MESSAGE, build_result(session_id="sess-1")]
    _output, cost = copilot.read_result(invocation, stdout)
    assert cost == pytest.approx(0.5)


def test_a_resumed_spawn_costs_nothing_when_the_session_did_not_grow() -> None:
    invocation = build_invocation(session="sess-1", previous_cost=3.0)
    stdout = [build_checkpoint(100_000_000_000), DONE_MESSAGE, build_result(session_id="sess-1")]
    _output, cost = copilot.read_result(invocation, stdout)
    assert cost == 0.0


def test_the_structured_output_is_the_last_agent_message_as_json() -> None:
    stdout = [
        build_agent_message(""),
        build_agent_message('{"outcome": "done", "handoff": "ship it"}'),
        build_result(),
    ]
    output, _cost = copilot.read_result(build_invocation(), stdout)
    assert output == {"outcome": "done", "handoff": "ship it"}


def test_a_message_that_is_not_json_is_no_structured_output() -> None:
    output, _cost = copilot.read_result(
        build_invocation(), [build_agent_message("done, I think"), build_result()]
    )
    assert output is None


@pytest.mark.parametrize("content", [None, 5])
def test_a_message_without_text_is_no_structured_output(content: object) -> None:
    output, _cost = copilot.read_result(
        build_invocation(), [build_agent_message(content), build_result()]
    )
    assert output is None


def test_a_run_without_a_result_event_is_a_failure() -> None:
    with pytest.raises(NodeFailure, match="holds no result event"):
        copilot.read_result(build_invocation(), [build_agent_message('{"outcome": "done"}')])


def test_a_nonzero_exit_reports_the_last_session_error() -> None:
    stdout = [
        build_event("session.error", message="first"),
        build_event("session.error", message='Model "x" is not available.'),
        build_result(exit_code=1),
    ]
    with pytest.raises(NodeFailure, match='agent reported an error: Model "x" is not available.'):
        copilot.read_result(build_invocation(), stdout)


def test_a_nonzero_exit_without_a_message_reports_the_exit_code() -> None:
    stdout = [build_event("session.error", message=None), build_result(exit_code=3)]
    with pytest.raises(NodeFailure, match="agent reported an error: exit code 3"):
        copilot.read_result(build_invocation(), stdout)


def test_a_missing_exit_code_is_a_failure() -> None:
    with pytest.raises(NodeFailure, match="exit code None"):
        copilot.read_result(build_invocation(), [build_result(exit_code=None)])


def test_a_failure_carries_the_cost_of_the_spawn() -> None:
    stdout = [build_checkpoint(100_000_000_000), build_result(exit_code=1)]
    with pytest.raises(NodeFailure) as error:
        copilot.read_result(build_invocation(), stdout)
    assert error.value.cost == pytest.approx(1.0)


def test_a_successful_run_without_an_agent_message_is_a_failure() -> None:
    with pytest.raises(NodeFailure, match="holds no agent message"):
        copilot.read_result(build_invocation(), [build_result()])


def test_the_session_is_the_id_of_the_last_result_event() -> None:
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
def test_the_session_is_the_last_result_session_else_the_last_session_start_session(
    stdout_lines: list[str], expected_session: str | None
) -> None:
    assert copilot.read_session(stdout_lines) == expected_session


def test_a_stream_without_a_result_names_no_session() -> None:
    assert copilot.read_session([build_checkpoint(1)]) is None


def test_the_transcript_renders_the_narration_and_one_row_per_tool_call() -> None:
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
    rows = [row.plain for row in copilot.render_transcript(stdout)]
    assert rows == [
        "▸ bash: echo bee > b.txt",
        "I wrote the file.",
        "▸ apply_patch: *** Begin Patch *** Add File: c.txt *** End Patch",
        "Handed off.",
    ]


def test_a_tool_call_without_arguments_renders_an_empty_summary() -> None:
    stdout = [build_event("tool.execution_start", toolName="list_bash")]
    assert [row.plain for row in copilot.render_transcript(stdout)] == ["▸ list_bash: {}"]


def test_an_event_without_a_data_object_is_ignored() -> None:
    stdout = [json.dumps({"type": "assistant.message", "data": "not an object"}), build_result()]
    assert copilot.render_transcript(stdout) == []
    assert copilot.read_result(build_invocation(), stdout)[0] is None

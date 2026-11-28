"""Tests for the harness argv forms, the session readers, the Claude and Pi result readers, and
the Claude, Codex, and Pi transcripts, called without a run."""

import json
from dataclasses import replace
from functools import partial
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from tests.helpers import (
    PLAN_STDOUT,
    PLAN_TRANSCRIPT,
    SHARED_CLAUDE_FLAGS,
    build_agent_invocation,
    build_claude_session_event,
    build_codex_event,
    build_codex_thread_event,
    build_permission_denials_event,
    build_pi_cache_warm_event,
    build_pi_compaction_event,
    build_pi_message_end,
    build_pi_response,
    build_pi_session_event,
    build_pi_tool_event,
    find_config_overrides,
    find_flag_value,
    read_transcript,
)
from workgraph.harness import claude, codex, pi
from workgraph.harness.harness import AgentInvocation, NodeFailure

build_invocation = partial(
    build_agent_invocation, model="opus", effort="high", allowed_tools="Read, Grep"
)


@pytest.mark.parametrize("harness_module", [claude, codex, pi], ids=["claude", "codex", "pi"])
@pytest.mark.parametrize("session", [None, "sess-1"], ids=["fresh", "resumed"])
def test_no_harness_argv_holds_the_prompt_or_a_separator(
    project: Path, harness_module: ModuleType, session: str | None
) -> None:
    invocation = build_invocation(prompt="issue #9", session=session)
    with harness_module.build_argv(invocation) as argv:
        pass
    assert "issue #9" not in argv
    assert "--" not in argv


def test_a_fresh_codex_argv_names_no_session_and_no_working_directory(project: Path) -> None:
    with codex.build_argv(build_invocation()) as fresh_argv:
        pass
    assert fresh_argv[:3] == ["codex", "exec", "--json"]
    assert "-C" not in fresh_argv


def test_a_codex_argv_ends_with_the_stdin_prompt_argument(project: Path) -> None:
    with codex.build_argv(build_invocation()) as argv:
        pass
    assert argv[-1] == "-"


def test_codex_writes_the_strict_schema_to_the_invocation_path_and_leaves_it(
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


def test_a_resumed_claude_argv_names_the_session_and_keeps_every_fresh_flag() -> None:
    invocation = build_invocation()
    with claude.build_argv(invocation) as fresh_argv:
        pass
    with claude.build_argv(replace(invocation, session="sess-1")) as resumed_argv:
        pass
    assert "--resume" not in fresh_argv
    assert find_flag_value(resumed_argv, "--resume") == "sess-1"
    assert "--fork-session" not in resumed_argv
    assert "--verbose" in resumed_argv
    for flag in SHARED_CLAUDE_FLAGS:
        assert find_flag_value(resumed_argv, flag) == find_flag_value(fresh_argv, flag)
    assert fresh_argv[1:3] == ["-p", "--output-format"]
    assert resumed_argv[1:3] == ["-p", "--output-format"]


@pytest.mark.parametrize("session", [None, "sess-1"], ids=["fresh", "resumed"])
@pytest.mark.parametrize(
    ("invocation_fields", "expected_allowed_tools"),
    [
        ({"allowed_tools": "Read, Grep"}, "Read, Grep"),
        ({"allowed_tools": None}, None),
        ({"allowed_tools": "Read, Monitor"}, "Read, Monitor"),
        (
            {
                "allowed_tools": None,
                "agent_definition": {
                    "description": "Plans the work.",
                    "prompt": "You are the planner.",
                    "tools": "Read, Monitor",
                },
            },
            "Read, Monitor",
        ),
    ],
    ids=[
        "with-allowed-tools",
        "without-allowed-tools",
        "allowed-tools-naming-monitor",
        "agent-tools-naming-monitor",
    ],
)
def test_every_claude_argv_disallows_schedule_wakeup_and_monitor(
    session: str | None, invocation_fields: dict[str, Any], expected_allowed_tools: str | None
) -> None:
    with claude.build_argv(build_invocation(session=session, **invocation_fields)) as argv:
        pass
    if expected_allowed_tools is None:
        assert "--allowedTools" not in argv
    else:
        assert find_flag_value(argv, "--allowedTools") == expected_allowed_tools
    assert argv.count("--disallowedTools") == 1
    permission_mode_index = argv.index("--permission-mode")
    assert argv[permission_mode_index : permission_mode_index + 5] == [
        "--permission-mode",
        "dontAsk",
        "--disallowedTools",
        "ScheduleWakeup,Monitor",
        "--model",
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


def test_a_resumed_codex_argv_names_the_session_and_overrides_the_sandbox(project: Path) -> None:
    invocation = build_invocation(session="session-1", sandbox="read-only", web_search=True)
    with codex.build_argv(invocation) as resumed_argv:
        pass
    schema = json.loads((project / "plan#1.schema.json").read_text())
    assert resumed_argv[:7] == ["codex", "exec", "-C", ".", "resume", "session-1", "--json"]
    assert "--skip-git-repo-check" in resumed_argv
    assert "--sandbox" not in resumed_argv
    assert find_flag_value(resumed_argv, "--model") == "opus"
    assert find_config_overrides(resumed_argv) == [
        'model_reasoning_effort="high"',
        'sandbox_mode="read-only"',
        'developer_instructions="You are the planner."',
        'web_search="live"',
    ]
    assert resumed_argv[-1] == "-"
    assert schema["required"] == ["outcome", "handoff"]
    assert schema["additionalProperties"] is False


@pytest.mark.parametrize("session", [None, "sess-1"], ids=["fresh", "resumed"])
@pytest.mark.parametrize(
    ("web_search", "expected_overrides"),
    [
        (None, []),
        (
            False,
            [
                "-c",
                'web_search="disabled"',
                "-c",
                "apps.connector_openai_search_service.enabled=false",
            ],
        ),
        (
            "disabled",
            [
                "-c",
                'web_search="disabled"',
                "-c",
                "apps.connector_openai_search_service.enabled=false",
            ],
        ),
        (True, ["-c", 'web_search="live"']),
        ("cached", ["-c", 'web_search="cached"']),
    ],
    ids=["unset", "false", "disabled-string", "true", "cached-string"],
)
def test_a_codex_argv_places_the_web_search_overrides_after_the_output_schema(
    project: Path, session: str | None, web_search: Any, expected_overrides: list[str]
) -> None:
    with codex.build_argv(build_invocation(session=session, web_search=web_search)) as argv:
        pass
    assert argv[argv.index("--output-schema") + 2 : -1] == expected_overrides


@pytest.mark.parametrize("session", [None, "sess-1"], ids=["fresh", "resumed"])
def test_trust_adds_only_the_trust_flag_to_a_codex_argv(project: Path, session: str | None) -> None:
    argvs = []
    for trust_fields in ({}, {"trust": False}, {"trust": True}):
        invocation = build_invocation(session=session, web_search=True, **trust_fields)
        with codex.build_argv(invocation) as argv:
            argvs.append(argv)
    argv_without_trust, argv_with_trust_false, argv_with_trust_true = argvs
    assert "--trust" not in argv_without_trust
    assert argv_with_trust_false == argv_without_trust
    assert argv_with_trust_true == [*argv_without_trust[:-1], "--trust", "-"]


@pytest.mark.parametrize("session", [None, "sess-1"], ids=["fresh", "resumed"])
def test_a_codex_argv_in_a_linked_worktree_makes_both_git_directories_writable(
    project: Path, session: str | None
) -> None:
    invocation = build_invocation(
        run_git_directory=Path("/repo/.git"),
        working_tree_git_directory=Path("/repo/.git/worktrees/linked"),
        session=session,
    )
    with codex.build_argv(invocation) as argv:
        pass
    schema_index = argv.index("--output-schema")
    assert argv[schema_index - 2 : schema_index] == [
        "-c",
        'sandbox_workspace_write.writable_roots=["/repo/.git", "/repo/.git/worktrees/linked"]',
    ]
    assert [arg for arg in argv if arg.startswith("sandbox_workspace_write.")] == [
        'sandbox_workspace_write.writable_roots=["/repo/.git", "/repo/.git/worktrees/linked"]'
    ]


@pytest.mark.parametrize("session", [None, "sess-1"], ids=["fresh", "resumed"])
@pytest.mark.parametrize(
    "working_tree_git_directory",
    [Path("/repo/.git"), None],
    ids=["equal-git-directories", "no-working-tree-git-directory"],
)
def test_a_codex_argv_under_workspace_write_makes_the_run_git_directory_writable(
    project: Path, session: str | None, working_tree_git_directory: Path | None
) -> None:
    invocation = build_invocation(
        run_git_directory=Path("/repo/.git"),
        working_tree_git_directory=working_tree_git_directory,
        session=session,
    )
    with codex.build_argv(invocation) as argv:
        pass
    schema_index = argv.index("--output-schema")
    assert argv[schema_index - 2 : schema_index] == [
        "-c",
        'sandbox_workspace_write.writable_roots=["/repo/.git"]',
    ]
    assert [arg for arg in argv if arg.startswith("sandbox_workspace_write.")] == [
        'sandbox_workspace_write.writable_roots=["/repo/.git"]'
    ]


@pytest.mark.parametrize(
    "working_tree_git_directory",
    [None, Path("/repo/.git/worktrees/linked")],
    ids=["no-working-tree-git-directory", "working-tree-git-directory"],
)
def test_only_a_resumed_codex_argv_outside_a_repository_holds_the_empty_writable_roots_override(
    project: Path, working_tree_git_directory: Path | None
) -> None:
    invocation = build_invocation(
        sandbox="workspace-write",
        run_git_directory=None,
        working_tree_git_directory=working_tree_git_directory,
    )
    with codex.build_argv(invocation) as fresh_argv:
        pass
    with codex.build_argv(replace(invocation, session="sess-1")) as resumed_argv:
        pass
    assert [arg for arg in fresh_argv if "sandbox_workspace_write" in arg] == []
    schema_index = resumed_argv.index("--output-schema")
    assert resumed_argv[schema_index - 2 : schema_index] == [
        "-c",
        "sandbox_workspace_write.writable_roots=[]",
    ]
    assert [arg for arg in resumed_argv if arg.startswith("sandbox_workspace_write.")] == [
        "sandbox_workspace_write.writable_roots=[]"
    ]


@pytest.mark.parametrize("session", [None, "sess-1"], ids=["fresh", "resumed"])
@pytest.mark.parametrize("sandbox", ["read-only", "danger-full-access"])
@pytest.mark.parametrize(
    "run_git_directory",
    [Path("/repo/.git"), None],
    ids=["in-a-repository", "outside-a-repository"],
)
@pytest.mark.parametrize(
    "working_tree_git_directory",
    [None, Path("/repo/.git/worktrees/linked")],
    ids=["no-working-tree-git-directory", "working-tree-git-directory"],
)
def test_a_codex_argv_holds_no_writable_root_under_another_sandbox(
    project: Path,
    sandbox: str,
    run_git_directory: Path | None,
    working_tree_git_directory: Path | None,
    session: str | None,
) -> None:
    invocation = build_invocation(
        sandbox=sandbox,
        run_git_directory=run_git_directory,
        working_tree_git_directory=working_tree_git_directory,
        session=session,
    )
    with codex.build_argv(invocation) as argv:
        pass
    assert [arg for arg in argv if "sandbox_workspace_write" in arg] == []


CLAUDE_SESSION_EVENT = build_claude_session_event("sess-1")
CODEX_SESSION_EVENT = build_codex_thread_event("thread-1")
MALFORMED_SESSIONS: dict[str, Any] = {"null": None, "number": 7, "empty": ""}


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
def test_claude_reads_the_session_of_the_last_event_that_carries_one(
    stdout_lines: list[str], session: str | None
) -> None:
    assert claude.read_session(stdout_lines) == session


def build_claude_result_line(cost_json: str, session: str, is_error: bool = False) -> str:
    """Build a Claude result event whose total_cost_usd is the raw JSON text.

    json.dumps cannot write 1e400, so the text goes in as given.
    """
    result_event = json.dumps(
        {
            "type": "result",
            "is_error": is_error,
            "structured_output": {"outcome": "done"},
            "session_id": session,
        }
    )
    return f'{result_event[:-1]}, "total_cost_usd": {cost_json}}}'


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
    ["-0.5", "NaN", "Infinity", "-Infinity", "1e400", "1" + "0" * 399, '"nan"'],
    ids=["negative", "NaN", "Infinity", "-Infinity", "1e400", "400-digit integer", "nan string"],
)
def test_claude_counts_a_negative_non_finite_or_overflowing_cost_as_zero(
    invocation: AgentInvocation, session: str, cost_json: str
) -> None:
    structured_output, cost = claude.read_result(
        invocation, [build_claude_result_line(cost_json, session)]
    )
    assert structured_output == {"outcome": "done"}
    assert cost == 0


def test_a_claude_error_result_with_a_nan_cost_fails_with_zero_cost() -> None:
    with pytest.raises(NodeFailure) as failure:
        claude.read_result(
            build_invocation(), [build_claude_result_line("NaN", "plan-1", is_error=True)]
        )
    assert str(failure.value) == "node 'plan': agent reported an error"
    assert failure.value.cost == 0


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
def test_codex_reads_the_session_of_the_last_thread_started_event(
    stdout_lines: list[str], session: str | None
) -> None:
    assert codex.read_session(stdout_lines) == session


PI_INSTRUCTION_START = (
    "Your final message is a single JSON object and nothing else. "
    "Write no sentence before or after it, and no explanation outside it. "
    "Do not wrap it in a code fence. Put every explanation in the handoff field. "
    "The object matches this JSON schema: "
)
PI_FRESH_ARGV_START = [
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
]


def test_a_fresh_pi_argv_carries_the_definition_body_and_the_outcome_instruction() -> None:
    with pi.build_argv(build_invocation()) as argv:
        pass
    assert argv[:-2] == PI_FRESH_ARGV_START
    instruction, no_tools = argv[-2:]
    assert instruction.startswith(PI_INSTRUCTION_START)
    outcome_schema = json.loads(instruction.removeprefix(PI_INSTRUCTION_START))
    assert outcome_schema["properties"]["outcome"] == {"enum": ["done"]}
    assert outcome_schema["required"] == ["outcome"]
    assert no_tools == "--no-tools"
    assert "Plans the work." not in argv
    assert "Read, Grep" not in argv


@pytest.mark.parametrize("tools", ["bash", "read,grep", ""])
def test_a_pi_argv_with_tools_carries_them_once_in_place_of_no_tools(tools: str) -> None:
    with pi.build_argv(build_invocation(tools=tools)) as argv:
        pass
    assert argv.count("--tools") == 1
    assert find_flag_value(argv, "--tools") == tools
    assert "--no-tools" not in argv


def test_a_resumed_pi_argv_names_the_session_and_keeps_every_fresh_flag() -> None:
    invocation = build_invocation()
    with pi.build_argv(invocation) as fresh_argv:
        pass
    with pi.build_argv(replace(invocation, session="sess-1")) as resumed_argv:
        pass
    assert resumed_argv[-2:] == ["--session", "sess-1"]
    assert resumed_argv[:-2] == fresh_argv
    assert "--session" not in fresh_argv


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
def test_pi_reads_the_session_of_the_last_session_header(
    stdout_lines: list[str], session: str | None
) -> None:
    assert pi.read_session(stdout_lines) == session


def test_pi_sums_the_cost_of_every_assistant_message_compaction_and_cache_warm_and_reads_the_last_outcome() -> (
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


def test_pi_joins_the_text_blocks_of_the_last_assistant_message() -> None:
    stdout_lines = [build_pi_message_end('{"outcome"', ': "done"}')]
    structured_output, _ = pi.read_result(build_invocation(), stdout_lines)
    assert structured_output == {"outcome": "done"}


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
def test_pi_reports_no_structured_output_for_a_last_message_that_is_not_a_json_object(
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
def test_pi_counts_a_malformed_cost_total_as_zero(usage: Any) -> None:
    message_end = json.loads(build_pi_message_end('{"outcome": "done"}'))
    message_end["message"]["usage"] = usage
    structured_output, cost = pi.read_result(build_invocation(), [json.dumps(message_end)])
    assert structured_output == {"outcome": "done"}
    assert cost == 0


def test_pi_sums_the_finite_costs_around_a_nan_cost_total() -> None:
    stdout_lines = [
        build_pi_message_end("Working.", cost=0.3),
        build_pi_response("done", cost=float("nan")),
    ]
    _, cost = pi.read_result(build_invocation(), stdout_lines)
    assert cost == pytest.approx(0.3)


def test_pi_counts_a_compaction_without_a_result_as_zero() -> None:
    compaction_event = json.dumps({"type": "compaction_end", "aborted": True})
    _, cost = pi.read_result(build_invocation(), [compaction_event, build_pi_response("done")])
    assert cost == 0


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
def test_pi_adds_the_valid_cost_of_an_entry_appended_event_only_for_a_usage_entry(
    entry_appended_line: str, cost: float
) -> None:
    stdout_lines = [entry_appended_line, build_pi_response("done", cost=0.2)]
    structured_output, summed_cost = pi.read_result(build_invocation(), stdout_lines)
    assert structured_output == {"outcome": "done"}
    assert summed_cost == pytest.approx(cost)


@pytest.mark.parametrize("stop_reason", ["error", "aborted"])
def test_pi_fails_on_a_last_assistant_message_that_stopped_with_an_error(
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


def test_pi_reads_the_outcome_that_follows_a_message_that_stopped_with_an_error() -> None:
    stdout_lines = [
        build_pi_message_end("", stop_reason="error", error_message="rate limited"),
        build_pi_response("done"),
    ]
    structured_output, _ = pi.read_result(build_invocation(), stdout_lines)
    assert structured_output == {"outcome": "done"}


@pytest.mark.parametrize(
    ("stdout_lines", "cost"),
    [
        ([build_pi_compaction_event(0.1), build_pi_message_end("{}", cost=0.2, role="user")], 0.1),
        ([], 0),
        ([build_pi_cache_warm_event(0.0078884)], 0.0078884),
    ],
    ids=["compaction and user message", "no lines", "cache warm alone"],
)
def test_pi_fails_on_output_without_an_assistant_message(
    stdout_lines: list[str], cost: float
) -> None:
    with pytest.raises(NodeFailure) as failure:
        pi.read_result(build_invocation(), stdout_lines)
    assert str(failure.value) == "node 'plan': agent output holds no assistant message"
    assert failure.value.cost == cost


def render_transcript_rows(
    harness_module: ModuleType, stdout_lines: list[str]
) -> list[tuple[str, str]]:
    return [(str(row), str(row.style)) for row in harness_module.render_transcript(stdout_lines)]


def test_claude_indents_the_text_and_tool_call_rows_of_a_sub_agent() -> None:
    subagent_stdout = read_transcript("subagent_claude")
    expected_rows = [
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
    assert render_transcript_rows(claude, subagent_stdout.splitlines()) == expected_rows
    one_line_at_a_time = [
        row
        for line in subagent_stdout.splitlines()
        for row in render_transcript_rows(claude, [line])
    ]
    assert one_line_at_a_time == expected_rows


def test_claude_renders_the_plan_stream_to_the_plan_transcript() -> None:
    rows = claude.render_transcript(PLAN_STDOUT.splitlines())
    assert "".join(f"{row}\n" for row in rows) == PLAN_TRANSCRIPT


def test_claude_lists_the_permission_denials_of_every_result_event_in_stdout_order() -> None:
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


def test_claude_lists_every_permission_denial_of_one_result_event_in_list_order() -> None:
    denials = [
        {"tool_name": "Bash", "tool_use_id": "toolu_01", "tool_input": {"command": "git push"}},
        {"tool_name": "Read", "tool_use_id": "toolu_02", "tool_input": {"file_path": "secret.txt"}},
    ]
    line = json.dumps({"type": "result", "permission_denials": denials})
    assert [str(row) for row in claude.read_permission_denials([line])] == [
        "Bash: git push",
        "Read: secret.txt",
    ]


def test_codex_renders_each_web_search_as_one_bold_row() -> None:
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
    assert render_transcript_rows(codex, web_search_stdout.splitlines()) == expected_rows


@pytest.mark.parametrize(
    ("status", "result", "error"),
    [
        ("completed", {"content": [{"type": "text", "text": "What's New In Python 3.13"}]}, None),
        ("failed", None, {"message": "search_service is unavailable"}),
    ],
    ids=["completed", "failed"],
)
def test_codex_renders_the_completed_event_of_an_mcp_tool_call_as_one_bold_row(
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
    assert render_transcript_rows(codex, [line]) == [
        ("▸ mcp_tool_call: codex_apps.search_service.web_run", "bold")
    ]


def test_codex_renders_no_row_for_the_started_event_of_an_mcp_tool_call() -> None:
    line = build_codex_event(
        "mcp_tool_call",
        event_type="item.started",
        id="item_1",
        server="codex_apps",
        tool="search_service.web_run",
        arguments={"query": "Python 3.13 release notes"},
        result=None,
        error=None,
        status="in_progress",
    )
    assert render_transcript_rows(codex, [line]) == []


def test_codex_renders_the_mcp_tool_call_stream_in_event_order() -> None:
    mcp_tool_call_stdout = read_transcript("mcp_tool_call_codex")
    expected_rows = [
        ("Searching the Python 3.13 release notes.", ""),
        ("▸ mcp_tool_call: codex_apps.search_service.web_run", "bold"),
        ("Python 3.13 adds a new interactive interpreter.", ""),
    ]
    assert render_transcript_rows(codex, mcp_tool_call_stdout.splitlines()) == expected_rows


def test_pi_renders_the_text_blocks_and_tool_executions_of_a_stream() -> None:
    plan_stdout = read_transcript("plan_pi")
    expected_rows = [
        ("Reading run.py.", ""),
        ("Done.", ""),
        ("▸ bash: ls", "bold"),
        ('▸ read: {"path": "src/workgraph/run.py"}', "bold"),
        ('{"note": "prose that is a JSON object"}', ""),
        ("Plan.", ""),
        ("Two steps.", ""),
    ]
    assert render_transcript_rows(pi, plan_stdout.splitlines()) == expected_rows
    one_line_at_a_time = [
        row for line in plan_stdout.splitlines() for row in render_transcript_rows(pi, [line])
    ]
    assert one_line_at_a_time == expected_rows

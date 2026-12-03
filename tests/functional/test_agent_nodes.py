"""Tests for agent node runs: spawn argv, agent definition resolution, and failure kinds."""

import json
from pathlib import Path

import pytest

from tests.helpers import (
    PLANNER_DEFINITION,
    RUN_STATE_DIR,
    build_amp_line,
    build_amp_response,
    build_codex_event,
    build_codex_response,
    build_copilot_response,
    build_missing_agent_definition_message,
    build_outcome_response,
    build_pi_message_end,
    build_pi_response,
    find_config_overrides,
    find_flag_value,
    find_run_record,
    mask_durations,
    queue_responses,
    read_node_run_file,
    read_project_journal,
    read_project_state,
    read_spawn_argv,
    read_spawn_prompts,
    remove_agent,
    write_agent,
    write_workflow,
)
from workgraph.cli import main
from workgraph.run import is_in_progress

HARNESS_DONE_RESPONSES = [
    pytest.param("claude", build_outcome_response("done"), id="claude"),
    pytest.param("codex", build_codex_response("done"), id="codex"),
    pytest.param("pi", build_pi_response("done"), id="pi"),
    pytest.param("copilot", build_copilot_response("done"), id="copilot"),
    pytest.param("amp", build_amp_response("done"), id="amp"),
]


def test_spawn_flags_follow_the_decisions(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "claude_settings")
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, build_outcome_response("done"))
    assert main(["run", "claude_settings", "issue #9"]) == 0
    assert mask_durations(capsys.readouterr().out) == "plan: done\nEND · spent Ns\n"
    [argv] = read_spawn_argv(project)
    [prompt] = read_spawn_prompts(project)
    assert "--bare" not in argv
    assert prompt == "issue #9"
    assert argv[:2] == ["-p", "--output-format"]
    assert find_flag_value(argv, "--output-format") == "stream-json"
    assert "--verbose" in argv
    schema = json.loads(find_flag_value(argv, "--json-schema"))
    assert schema["properties"]["outcome"] == {"enum": ["done"]}
    assert schema["properties"]["handoff"]["type"] == "string"
    assert schema["required"] == ["outcome"]
    assert json.loads(find_flag_value(argv, "--agents")) == {
        "planner": {"description": "Plans the work.", "prompt": "You are the planner."}
    }
    assert find_flag_value(argv, "--agent") == "planner"
    assert find_flag_value(argv, "--permission-mode") == "dontAsk"
    assert find_flag_value(argv, "--disallowedTools") == "ScheduleWakeup,Monitor"
    assert find_flag_value(argv, "--allowedTools") == "Read, Grep"
    assert find_flag_value(argv, "--model") == "haiku"
    assert find_flag_value(argv, "--effort") == "high"
    assert argv.count("--settings") == 1
    assert json.loads(find_flag_value(argv, "--settings")) == {
        "env": {"CLAUDE_CODE_DISABLE_BACKGROUND_TASKS": "1"}
    }
    assert "sonnet" not in " ".join(argv)


@pytest.mark.parametrize(("harness", "response"), HARNESS_DONE_RESPONSES)
def test_agent_prompts_over_128_kib_reach_the_harness_on_stdin(
    project: Path,
    fake_claude: None,
    fake_codex: None,
    fake_pi: None,
    fake_copilot: None,
    fake_amp: None,
    capsys: pytest.CaptureFixture[str],
    harness: str,
    response: str,
) -> None:
    prompt = "x" * 140_000
    write_workflow(project, "agents", {"defaults.harness": harness})
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, response)
    assert main(["run", "agents", prompt]) == 0
    assert mask_durations(capsys.readouterr().out) == "plan: done\nEND · spent Ns\n"
    assert read_spawn_prompts(project, harness) == [prompt]
    assert read_node_run_file("plan#1", "prompt") == prompt


@pytest.mark.parametrize(("harness", "response"), HARNESS_DONE_RESPONSES)
def test_a_prompt_that_starts_with_a_hyphen_reaches_the_harness_on_stdin(
    project: Path,
    fake_claude: None,
    fake_codex: None,
    fake_pi: None,
    fake_copilot: None,
    fake_amp: None,
    capsys: pytest.CaptureFixture[str],
    harness: str,
    response: str,
) -> None:
    write_workflow(project, "agents", {"defaults.harness": harness})
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, response)
    assert main(["run", "agents", "--", "-input"]) == 0
    assert mask_durations(capsys.readouterr().out) == "plan: done\nEND · spent Ns\n"
    assert read_spawn_prompts(project, harness) == ["-input"]
    [argv] = read_spawn_argv(project, harness)
    assert "-input" not in argv


@pytest.mark.parametrize("allowed_tools", ["Read, BogusTool", "", "Bash(echo *)"])
@pytest.mark.parametrize("on_node", [False, True])
@pytest.mark.parametrize("definition_tools", [None, "Read, Grep", ""])
def test_claude_allowed_tools_resolve_with_definition_precedence(
    project: Path,
    fake_claude: None,
    allowed_tools: str,
    on_node: bool,
    definition_tools: str | None,
) -> None:
    if on_node:
        overrides: dict[str, object] = {"nodes.plan.allowed_tools": allowed_tools}
    else:
        overrides = {"defaults.allowed_tools": allowed_tools, "nodes.plan.allowed_tools": None}
    definition = "You are the planner."
    if definition_tools is not None:
        definition = f"---\ntools: {definition_tools}\n---\n{definition}"
    write_workflow(project, "claude_settings", overrides)
    write_agent(project, "planner", definition)
    queue_responses(project, build_outcome_response("done"))
    assert main(["run", "claude_settings", "input"]) == 0
    [argv] = read_spawn_argv(project)
    assert argv.count("--allowedTools") == 1
    assert find_flag_value(argv, "--allowedTools") == (
        allowed_tools if definition_tools is None else definition_tools
    )


@pytest.mark.parametrize(
    ("response", "message"),
    [
        pytest.param("EXIT2", "node 'plan': agent exited with code 2", id="exit-code"),
        pytest.param(
            json.dumps({"type": "result", "is_error": True}),
            "node 'plan': agent reported an error",
            id="error-result",
        ),
        pytest.param(
            json.dumps({"type": "result", "result": "done"}),
            "node 'plan': agent reported no outcome from ['done']",
            id="no-outcome",
        ),
    ],
)
def test_each_agent_failure_kind_stops_the_run(
    project: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    response: str,
    message: str,
) -> None:
    write_workflow(project, "agents")
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, response)
    assert main(["run", "agents", "input"]) == 2
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "plan: failure\nfailure at plan · spent Ns\n"
    assert captured.err == f"{message}\n"
    assert read_project_state()["visits"] == {"plan": 1}
    assert not is_in_progress(project)
    # A first entry has no session to resume, so a non-zero exit has no fallback.
    assert len(read_spawn_argv(project)) == 1
    assert "fallback" not in [event["event"] for event in read_project_journal()]


@pytest.mark.parametrize(
    ("response", "message"),
    [
        pytest.param(
            build_amp_line(
                "result", subtype="error_during_execution", is_error=True, error="fixture error"
            ),
            "node 'plan': agent reported an error: fixture error",
            id="error-result",
        ),
        pytest.param(
            build_amp_line("result", subtype="success", is_error=False, result="I am done."),
            "node 'plan': agent reported no outcome from ['done']",
            id="no-outcome",
        ),
    ],
)
def test_each_amp_failure_kind_stops_the_run(
    project: Path,
    fake_amp: None,
    capsys: pytest.CaptureFixture[str],
    response: str,
    message: str,
) -> None:
    write_workflow(project, "agents", {"defaults.harness": "amp"})
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, response)
    assert main(["run", "agents", "input"]) == 2
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "plan: failure\nfailure at plan · spent Ns\n"
    assert captured.err == f"{message}\n"
    assert read_project_state()["visits"] == {"plan": 1}
    assert not is_in_progress(project)


def test_project_agent_definition_shadows_user_scope(
    project: Path, home: Path, fake_claude: None
) -> None:
    write_workflow(project, "agents")
    write_agent(home, "planner", "You are the home planner.")
    write_agent(project, "planner", "You are the project planner.")
    queue_responses(project, build_outcome_response("done"))
    assert main(["run", "agents", "input"]) == 0
    [argv] = read_spawn_argv(project)
    assert "project planner" in find_flag_value(argv, "--agents")


def test_user_scope_agent_definition_is_found(project: Path, home: Path, fake_claude: None) -> None:
    write_workflow(project, "agents")
    remove_agent(project, "planner")
    write_agent(home, "planner", "You are the home planner.")
    queue_responses(project, build_outcome_response("done"))
    assert main(["run", "agents", "input"]) == 0
    [argv] = read_spawn_argv(project)
    assert "home planner" in find_flag_value(argv, "--agents")


def test_an_agent_definition_removed_after_the_load_fails_the_agent_node(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "sandwich", {"nodes.test.command": "rm .workgraph/agents/builder.md"})
    queue_responses(project, build_outcome_response("done"))
    assert main(["run", "sandwich", "input"]) == 2
    captured = capsys.readouterr()
    assert (
        mask_durations(captured.out)
        == "plan: done\ntest: pass\nbuild: failure\nfailure at build · spent Ns\n"
    )
    assert captured.err == f"{build_missing_agent_definition_message('build', 'builder')}\n"
    state = read_project_state()
    assert state["stopped"] == "failure"
    assert state["visits"] == {"plan": 1, "test": 1, "build": 1}


@pytest.mark.parametrize(
    "overrides",
    [None, {"defaults.harness": "codex"}, {"defaults.harness": "pi"}],
    ids=["claude", "codex", "pi"],
)
def test_unspawnable_harness_stops_the_run(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    overrides: dict[str, object] | None,
) -> None:
    write_workflow(project, "agents", overrides)
    write_agent(project, "planner", PLANNER_DEFINITION)
    empty_bin_dir = project / "empty_bin_dir-bin"
    empty_bin_dir.mkdir()
    monkeypatch.setenv("PATH", str(empty_bin_dir))
    assert main(["run", "agents", "input"]) == 2
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "plan: failure\nfailure at plan · spent Ns\n"
    assert "node 'plan': spawn failure" in captured.err


def test_a_prompt_file_that_cannot_be_written_is_a_spawn_failure(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    # The run record is the one folder under the repository folder `default` of the home.
    write_workflow(
        project,
        "sandwich",
        {
            "nodes.test.command": (
                'sh -c \'mkdir "$(echo "$HOME"/.workgraph/run-records/default/*)"/build#1.prompt\''
            )
        },
    )
    queue_responses(project, build_outcome_response("done"))
    assert main(["run", "sandwich", "input"]) == 2
    captured = capsys.readouterr()
    assert (
        mask_durations(captured.out)
        == "plan: done\ntest: pass\nbuild: failure\nfailure at build · spent Ns\n"
    )
    prompt_path = find_run_record() / "build#1.prompt"
    assert captured.err == (
        f"node 'build': spawn failure: [Errno 21] Is a directory: '{prompt_path}'\n"
    )
    state = read_project_state()
    assert state["stopped"] == "failure"
    assert state["visits"] == {"plan": 1, "test": 1, "build": 1}


def test_a_codex_schema_file_that_cannot_be_written_is_a_spawn_failure(
    project: Path, fake_codex: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project,
        "sandwich",
        {
            "defaults.harness": "codex",
            "nodes.test.command": f"mkdir {RUN_STATE_DIR}/build#1.schema.json",
        },
    )
    queue_responses(project, build_codex_response("done"))
    assert main(["run", "sandwich", "input"]) == 2
    captured = capsys.readouterr()
    assert (
        mask_durations(captured.out)
        == "plan: done\ntest: pass\nbuild: failure\nfailure at build · spent Ns\n"
    )
    schema_path = project / RUN_STATE_DIR / "build#1.schema.json"
    assert (
        captured.err == f"node 'build': spawn failure: [Errno 21] Is a directory: '{schema_path}'\n"
    )
    state = read_project_state()
    assert state["stopped"] == "failure"
    assert state["visits"] == {"plan": 1, "test": 1, "build": 1}
    # Only the spawn of plan started a process; the failed write stopped build before its spawn.
    assert len(read_spawn_argv(project, "codex")) == 1


def test_a_run_input_that_utf8_cannot_encode_is_a_spawn_failure(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "agents")
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, build_outcome_response("done"))
    assert main(["run", "agents", "\udcff"]) == 2
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "plan: failure\nfailure at plan · spent Ns\n"
    assert captured.err == (
        "node 'plan': spawn failure: "
        "'utf-8' codec can't encode character '\\udcff' in position 0: surrogates not allowed\n"
    )
    state = read_project_state()
    assert state["stopped"] == "failure"
    assert state["visits"] == {"plan": 1}
    assert not (project / "claude-calls.txt").exists()


@pytest.mark.parametrize(
    ("harness", "response"),
    [entry for entry in HARNESS_DONE_RESPONSES if entry.values[0] != "codex"],
)
def test_a_node_run_of_a_harness_other_than_codex_writes_no_schema_file(
    project: Path,
    fake_claude: None,
    fake_pi: None,
    fake_copilot: None,
    fake_amp: None,
    capsys: pytest.CaptureFixture[str],
    harness: str,
    response: str,
) -> None:
    write_workflow(project, "agents", {"defaults.harness": harness})
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, response)
    assert main(["run", "agents", "issue #9"]) == 0
    assert mask_durations(capsys.readouterr().out) == "plan: done\nEND · spent Ns\n"
    assert read_node_run_file("plan#1", "prompt") == "issue #9"
    assert list((project / RUN_STATE_DIR).glob("*.schema.json")) == []


def test_mixed_harness_defaults_apply_only_to_the_owning_harness(
    project: Path, fake_claude: None, fake_codex: None
) -> None:
    write_workflow(project, "mixed_harnesses")
    queue_responses(project, build_outcome_response("done"), build_codex_response("done"))
    assert main(["run", "mixed_harnesses", "input"]) == 0
    [claude_argv] = read_spawn_argv(project)
    [codex_argv] = read_spawn_argv(project, "codex")
    assert find_flag_value(claude_argv, "--allowedTools") == "Read"
    assert "--sandbox" not in claude_argv
    assert "-c" not in claude_argv
    assert "--trust" not in claude_argv
    assert find_flag_value(codex_argv, "--sandbox") == "read-only"
    assert [
        value
        for value in find_config_overrides(codex_argv)
        if value.startswith(("web_search=", "tools.web_search=", "apps."))
    ] == ['web_search="disabled"', "apps.connector_openai_search_service.enabled=false"]
    assert codex_argv.count("--trust") == 1
    assert "--allowedTools" not in codex_argv


def test_a_trust_default_reaches_no_claude_or_pi_node(
    project: Path, fake_claude: None, fake_pi: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "mixed_harnesses", {"nodes.build.harness": "pi"})
    queue_responses(project, build_outcome_response("done"), build_pi_response("done"))
    assert main(["run", "mixed_harnesses", "input"]) == 0
    assert mask_durations(capsys.readouterr().out) == "plan: done\nbuild: done\nEND · spent Ns\n"
    [claude_argv] = read_spawn_argv(project)
    [pi_argv] = read_spawn_argv(project, "pi")
    assert find_flag_value(claude_argv, "--allowedTools") == "Read"
    assert find_flag_value(pi_argv, "--model") == "opus"
    assert "--trust" not in claude_argv
    assert "--trust" not in pi_argv


@pytest.mark.parametrize(
    ("response", "message"),
    [
        pytest.param("EXIT2", "node 'plan': agent exited with code 2", id="exit-code"),
        pytest.param(
            json.dumps({"type": "turn.failed", "error": {"message": "boom"}}),
            "node 'plan': agent reported an error: boom",
            id="turn-failed",
        ),
        pytest.param(
            build_codex_event("agent_message", text="not json"),
            "node 'plan': agent reported no outcome from ['done']",
            id="no-outcome",
        ),
    ],
)
def test_each_codex_failure_kind_stops_the_run(
    project: Path,
    fake_codex: None,
    capsys: pytest.CaptureFixture[str],
    response: str,
    message: str,
) -> None:
    write_workflow(project, "agents", {"defaults.harness": "codex"})
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, response)
    assert main(["run", "agents", "input"]) == 2
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "plan: failure\nfailure at plan · spent Ns\n"
    assert captured.err == f"{message}\n"
    assert read_project_state()["visits"] == {"plan": 1}
    assert not is_in_progress(project)


def test_a_codex_node_run_keeps_the_jsonl_in_its_stdout_file(
    project: Path, fake_codex: None
) -> None:
    write_workflow(project, "agents", {"defaults.harness": "codex"})
    write_agent(project, "planner", PLANNER_DEFINITION)
    response = build_codex_response("done")
    queue_responses(project, response)
    assert main(["run", "agents", "input"]) == 0
    assert read_node_run_file("plan#1", "stdout") == f"{response}\n"


@pytest.mark.parametrize("tools", ["bash", "read,grep", ""])
@pytest.mark.parametrize("on_node", [False, True])
def test_pi_tools_pass_through(project: Path, fake_pi: None, tools: str, on_node: bool) -> None:
    if on_node:
        overrides: dict[str, object] = {"nodes.plan.tools": tools}
    else:
        overrides = {"defaults.tools": tools, "nodes.plan.tools": None}
    write_workflow(project, "pi_settings", overrides)
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, build_pi_response("done"))
    assert main(["run", "pi_settings", "input"]) == 0
    [argv] = read_spawn_argv(project, "pi")
    assert argv.count("--tools") == 1
    assert find_flag_value(argv, "--tools") == tools
    assert "--no-tools" not in argv


@pytest.mark.parametrize(
    ("response", "message"),
    [
        pytest.param("EXIT2", "node 'plan': agent exited with code 2", id="exit-code"),
        pytest.param(
            build_pi_message_end('```json\n{"outcome": "done"}\n```'),
            "node 'plan': agent reported no outcome from ['done']",
            id="no-outcome",
        ),
        pytest.param(
            build_pi_message_end("", stop_reason="error", error_message="rate limited"),
            "node 'plan': agent reported an error: rate limited",
            id="error-stop",
        ),
    ],
)
def test_each_pi_failure_kind_stops_the_run(
    project: Path,
    fake_pi: None,
    capsys: pytest.CaptureFixture[str],
    response: str,
    message: str,
) -> None:
    write_workflow(project, "agents", {"defaults.harness": "pi"})
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, response)
    assert main(["run", "agents", "input"]) == 2
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "plan: failure\nfailure at plan · spent Ns\n"
    assert captured.err == f"{message}\n"
    assert read_project_state()["visits"] == {"plan": 1}
    assert not is_in_progress(project)


@pytest.mark.parametrize(
    ("allowed_tools", "tools"),
    [("Bash,Read", None), ("bash", "bash,view"), (None, "")],
)
def test_copilot_tool_settings_pass_through_as_they_are(
    project: Path,
    fake_copilot: None,
    capsys: pytest.CaptureFixture[str],
    allowed_tools: str | None,
    tools: str | None,
) -> None:
    overrides: dict[str, object] = {
        "defaults.allowed_tools": allowed_tools,
        "defaults.tools": tools,
    }
    write_workflow(project, "copilot_settings", overrides)
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, build_copilot_response("done"))
    assert main(["run", "copilot_settings", "input"]) == 0
    assert mask_durations(capsys.readouterr().out) == "plan: done\nEND · spent Ns\n"
    [argv] = read_spawn_argv(project, "copilot")
    assert ("--allow-tool" in argv) is (allowed_tools is not None)
    if allowed_tools is not None:
        assert find_flag_value(argv, "--allow-tool") == allowed_tools
    assert ("--available-tools" in argv) is (tools is not None)
    if tools is not None:
        assert find_flag_value(argv, "--available-tools") == tools
    assert "--trust-folder" not in argv


@pytest.mark.parametrize(
    ("response", "message"),
    [
        pytest.param("EXIT2", "node 'plan': agent exited with code 2", id="exit-code"),
        pytest.param(
            "\t".join(
                [
                    json.dumps(
                        {"type": "session.error", "data": {"message": "Model is not available."}}
                    ),
                    json.dumps({"type": "result", "sessionId": "s", "exitCode": 1}),
                ]
            ),
            "node 'plan': agent reported an error: Model is not available.",
            id="session-error",
        ),
    ],
)
def test_each_copilot_failure_kind_stops_the_run(
    project: Path,
    fake_copilot: None,
    capsys: pytest.CaptureFixture[str],
    response: str,
    message: str,
) -> None:
    write_workflow(project, "agents", {"defaults.harness": "copilot"})
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, response)
    assert main(["run", "agents", "input"]) == 2
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "plan: failure\nfailure at plan · spent Ns\n"
    assert captured.err == f"{message}\n"
    assert read_project_state()["visits"] == {"plan": 1}
    assert not is_in_progress(project)

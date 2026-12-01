"""Tests for agent node runs: spawn argv, agent definition resolution, and failure kinds."""

import json
import os
import tomllib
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
    build_pi_session_event,
    build_pi_tool_event,
    find_config_overrides,
    find_flag_value,
    find_run_record,
    init_repository,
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
from workgraph.harness.harness import OUTCOME_INSTRUCTION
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


def test_an_amp_node_passes_the_agent_prompt_and_the_outcome_instruction_in_execute(
    project: Path, fake_amp: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project,
        "agents",
        {"defaults.harness": "amp", "defaults.model": "medium", "defaults.effort": "high"},
    )
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, build_amp_response("done"))
    assert main(["run", "agents", "issue #9"]) == 0
    assert mask_durations(capsys.readouterr().out) == "plan: done\nEND · spent Ns\n"
    assert read_spawn_prompts(project, "amp") == ["issue #9"]
    [argv] = read_spawn_argv(project, "amp")
    execute_item, *other_items = argv
    assert other_items == [
        "--stream-json",
        "--no-ide",
        "--no-archive-after-execute",
        "--mode",
        "medium",
    ]
    execute_start = "--execute=You are the planner.\n\n" + OUTCOME_INSTRUCTION
    assert execute_item.startswith(execute_start)
    assert json.loads(execute_item.removeprefix(execute_start)) == {
        "type": "object",
        "properties": {
            "outcome": {"enum": ["done"]},
            "handoff": {
                "type": "string",
                "description": "Optional free text delivered to the next node of the workflow.",
            },
        },
        "required": ["outcome"],
    }


def test_an_amp_provider_model_passes_the_effort_on_a_fresh_spawn(
    project: Path, fake_amp: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project,
        "agents",
        {
            "defaults.harness": "amp",
            "defaults.model": "openai/gpt-6-astra",
            "defaults.effort": "xhigh",
        },
    )
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, build_amp_response("done"))
    assert main(["run", "agents", "issue #9"]) == 0
    assert mask_durations(capsys.readouterr().out) == "plan: done\nEND · spent Ns\n"
    [argv] = read_spawn_argv(project, "amp")
    assert argv[-4:] == ["--mode", "openai/gpt-6-astra", "--effort", "xhigh"]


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
        ("EXIT2", "exited with code 2"),
        (json.dumps({"type": "result", "is_error": True}), "reported an error"),
        (json.dumps({"type": "result", "result": "done"}), "reported no outcome"),
        (
            json.dumps({"type": "result", "structured_output": {"outcome": "maybe"}}),
            "reported no outcome",
        ),
        (json.dumps({"type": "system", "subtype": "task_summary"}), "holds no result event"),
        ("not json", "holds no result event"),
        ("5", "holds no result event"),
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
    assert "node 'plan'" in captured.err
    assert message in captured.err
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
            build_amp_line(
                "system", subtype="error_during_execution", error="fixture system error"
            ),
            "node 'plan': agent reported an error: fixture system error",
            id="system-error",
        ),
        pytest.param(
            build_amp_line("system", subtype="init", session_id="T-1"),
            "node 'plan': agent output holds no result event",
            id="no-result",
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


MISSING_PLANNER_MESSAGE = f"agents: {build_missing_agent_definition_message('plan', 'planner')}"


def test_missing_agent_definition_refuses_the_run(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "agents")
    remove_agent(project, "planner")
    assert main(["run", "agents", "input"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == f"{MISSING_PLANNER_MESSAGE}\n"
    assert not RUN_STATE_DIR.exists()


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


def test_a_missing_agent_definition_refuses_viz(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "agents")
    remove_agent(project, "planner")
    assert main(["viz", "agents"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == f"{MISSING_PLANNER_MESSAGE}\n"


def test_a_missing_agent_definition_is_the_load_error_of_list_workflows(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "agents")
    remove_agent(project, "planner")
    assert main(["list-workflows"]) == 0
    workflow_file = os.path.realpath(project / ".workgraph" / "workflows" / "agents.toml")
    assert (
        f"agents  target  {workflow_file}\n    error: {MISSING_PLANNER_MESSAGE}\n"
        in capsys.readouterr().out
    )


def test_a_missing_agent_definition_refuses_status_on_a_stopped_run(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "agents")
    queue_responses(project, "EXIT2")
    assert main(["run", "agents", "input"]) == 2
    remove_agent(project, "planner")
    capsys.readouterr()
    assert main(["status"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == f"{MISSING_PLANNER_MESSAGE}\n"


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


def test_codex_argv_carries_the_definition_model_effort_and_schema(
    project: Path, fake_codex: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "agents", {"defaults.harness": "codex", "defaults.model": "gpt-5"})
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, build_codex_response("done"))
    assert main(["run", "agents", "issue #9"]) == 0
    assert mask_durations(capsys.readouterr().out) == "plan: done\nEND · spent Ns\n"
    # read_spawn_argv drops the executable name; codex-calls.txt names it.
    [argv] = read_spawn_argv(project, "codex")
    assert argv[:2] == ["exec", "--json"]
    assert "--skip-git-repo-check" in argv
    assert find_flag_value(argv, "--sandbox") == "workspace-write"
    assert find_flag_value(argv, "--model") == "gpt-5"
    assert find_config_overrides(argv) == [
        'model_reasoning_effort="high"',
        'developer_instructions="You are the planner."',
    ]
    assert argv[-1] == "-"
    assert read_spawn_prompts(project, "codex") == ["issue #9"]
    # Codex ignores the definition's tools.
    assert "Read, Grep" not in argv
    # The response holds no usage event, so the node run adds nothing to the spent cost.
    assert read_project_state()["spent_cost"] == 0
    schema_path = Path(f"{project}/.workgraph/run-state/plan#1.schema.json")
    assert find_flag_value(argv, "--output-schema") == str(schema_path)
    # Codex structured output is OpenAI strict mode.
    schema = json.loads(schema_path.read_text())
    assert schema["properties"]["outcome"] == {"enum": ["done"]}
    assert schema["properties"]["handoff"]["type"] == ["string", "null"]
    assert schema["required"] == ["outcome", "handoff"]
    assert schema["additionalProperties"] is False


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


@pytest.mark.parametrize("sandbox", ["read-only", "", "future-sandbox"])
@pytest.mark.parametrize("on_node", [False, True])
def test_codex_sandbox_passes_through(
    project: Path, fake_codex: None, sandbox: str, on_node: bool
) -> None:
    if on_node:
        overrides: dict[str, object] = {"nodes.plan.sandbox": sandbox}
    else:
        overrides = {"defaults.sandbox": sandbox, "nodes.plan.sandbox": None}
    write_workflow(project, "codex_settings", overrides)
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, build_codex_response("done"))
    assert main(["run", "codex_settings", "input"]) == 0
    [argv] = read_spawn_argv(project, "codex")
    assert argv.count("--sandbox") == 1
    assert find_flag_value(argv, "--sandbox") == sandbox


@pytest.mark.parametrize(
    ("overrides", "in_repository"),
    [
        pytest.param({"nodes.plan.sandbox": "read-only"}, True, id="read-only-in-repository"),
        pytest.param(
            {"defaults.sandbox": None, "nodes.plan.sandbox": None},
            False,
            id="default-outside-repository",
        ),
    ],
)
def test_a_codex_spawn_holds_no_writable_root_under_read_only_or_outside_a_repository(
    project: Path, fake_codex: None, overrides: dict[str, object], in_repository: bool
) -> None:
    if in_repository:
        init_repository(project)
    write_workflow(project, "codex_settings", overrides)
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, build_codex_response("done"))
    assert main(["run", "codex_settings", "input"]) == 0
    [argv] = read_spawn_argv(project, "codex")
    assert [argument for argument in argv if "sandbox_workspace_write" in argument] == []


def run_codex_settings_with_web_search(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    web_search: object,
    arguments: list[str],
    *,
    on_node: bool = False,
) -> list[str]:
    """Run codex_settings with web_search on the node or in [defaults], and return the Codex argv.

    A web_search of None leaves the setting unset, and on_node has no effect.
    """
    if web_search is None:
        overrides: dict[str, object] = {"defaults.web_search": None, "nodes.plan.web_search": None}
    elif on_node:
        overrides = {"nodes.plan.web_search": web_search}
    else:
        overrides = {"defaults.web_search": web_search, "nodes.plan.web_search": None}
    write_workflow(project, "codex_settings", overrides)
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, build_codex_response("done"))
    assert main(["run", "codex_settings", *arguments]) == 0
    assert mask_durations(capsys.readouterr().out) == "plan: done\nEND · spent Ns\n"
    [argv] = read_spawn_argv(project, "codex")
    return argv


@pytest.mark.parametrize("on_node", [False, True])
@pytest.mark.parametrize(
    "web_search_toml",
    [
        '"future mode 😀"',
        '""',
        '"false"',
        "42",
        "1.25",
        "inf",
        "2026-09-05",
        "12:34:56",
        "2026-09-05T12:34:56Z",
        '[false, "cached"]',
        '[{mode = "future"}]',
    ],
)
def test_codex_web_search_passes_another_value_as_toml_on_the_web_search_key(
    project: Path,
    fake_codex: None,
    capsys: pytest.CaptureFixture[str],
    on_node: bool,
    web_search_toml: str,
) -> None:
    web_search = tomllib.loads(f"value = {web_search_toml}")["value"]
    argv = run_codex_settings_with_web_search(
        project, capsys, web_search, ["--", "-input"], on_node=on_node
    )
    config_overrides = find_config_overrides(argv)
    [override] = [value for value in config_overrides if value.startswith("web_search=")]
    assert tomllib.loads(override)["web_search"] == web_search
    assert [
        value for value in config_overrides if value.startswith(("tools.web_search=", "apps."))
    ] == []
    assert argv[-1] == "-"
    assert read_spawn_prompts(project, "codex") == ["-input"]


@pytest.mark.parametrize("on_node", [False, True])
@pytest.mark.parametrize(
    ("web_search_toml", "expected_overrides"),
    [
        pytest.param(
            "false",
            ['web_search="disabled"', "apps.connector_openai_search_service.enabled=false"],
            id="false",
        ),
        pytest.param(
            '"disabled"',
            ['web_search="disabled"', "apps.connector_openai_search_service.enabled=false"],
            id="disabled",
        ),
        pytest.param("true", ['web_search="live"'], id="true"),
        pytest.param('"cached"', ['web_search="cached"'], id="cached"),
        pytest.param(
            '{mode = "future", options = {enabled = false}}',
            ['tools.web_search={mode = "future", options = {enabled = false}}'],
            id="table",
        ),
    ],
)
def test_codex_web_search_maps_a_value_to_its_overrides(
    project: Path,
    fake_codex: None,
    capsys: pytest.CaptureFixture[str],
    on_node: bool,
    web_search_toml: str,
    expected_overrides: list[str],
) -> None:
    web_search = tomllib.loads(f"value = {web_search_toml}")["value"]
    argv = run_codex_settings_with_web_search(
        project, capsys, web_search, ["input"], on_node=on_node
    )
    # The parsed overrides are compared, because the spacing of an inline table is tomlkit's.
    assert [
        tomllib.loads(value)
        for value in find_config_overrides(argv)
        if value.startswith(("web_search=", "tools.web_search=", "apps."))
    ] == [tomllib.loads(override) for override in expected_overrides]


def test_codex_without_web_search_passes_no_web_search_override(
    project: Path, fake_codex: None, capsys: pytest.CaptureFixture[str]
) -> None:
    argv = run_codex_settings_with_web_search(project, capsys, None, ["input"])
    assert [
        argument
        for argument in argv
        if argument.startswith(("web_search=", "tools.web_search=", "apps."))
    ] == []


@pytest.mark.parametrize("on_node", [False, True])
def test_codex_trust_adds_the_trust_flag_before_the_stdin_prompt_argument(
    project: Path, fake_codex: None, capsys: pytest.CaptureFixture[str], on_node: bool
) -> None:
    if on_node:
        overrides: dict[str, object] = {"nodes.plan.trust": True}
    else:
        overrides = {"defaults.trust": True, "nodes.plan.trust": None}
    write_workflow(project, "codex_settings", overrides)
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, build_codex_response("done"))
    assert main(["run", "codex_settings", "input"]) == 0
    assert mask_durations(capsys.readouterr().out) == "plan: done\nEND · spent Ns\n"
    [argv] = read_spawn_argv(project, "codex")
    assert argv.count("--trust") == 1
    assert argv[-4:] == ["-c", 'web_search="cached"', "--trust", "-"]


@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param({"defaults.trust": None, "nodes.plan.trust": None}, id="unset"),
        pytest.param({"nodes.plan.trust": False}, id="false-on-node"),
        pytest.param({"defaults.trust": False, "nodes.plan.trust": None}, id="false-in-defaults"),
    ],
)
def test_codex_without_trust_or_with_trust_false_passes_no_trust_flag(
    project: Path,
    fake_codex: None,
    capsys: pytest.CaptureFixture[str],
    overrides: dict[str, object],
) -> None:
    write_workflow(project, "codex_settings", overrides)
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, build_codex_response("done"))
    assert main(["run", "codex_settings", "input"]) == 0
    assert mask_durations(capsys.readouterr().out) == "plan: done\nEND · spent Ns\n"
    [argv] = read_spawn_argv(project, "codex")
    assert "--trust" not in argv
    assert argv[-3:] == ["-c", 'web_search="cached"', "-"]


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


def test_trust_on_a_copilot_node_refuses_viz_and_run(
    project: Path, fake_copilot: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project,
        "codex_settings",
        {
            "nodes.plan.harness": "copilot",
            "nodes.plan.sandbox": None,
            "nodes.plan.web_search": None,
            "nodes.plan.trust": True,
        },
    )
    message = (
        "codex_settings: node 'plan': 'trust' belongs to harness 'codex', "
        "but the node uses 'copilot'\n"
    )
    assert main(["viz", "codex_settings"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == message
    assert main(["run", "codex_settings", "input"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == message
    assert not (project / "copilot-calls.txt").exists()
    assert not RUN_STATE_DIR.exists()


def test_codex_developer_instructions_survive_toml_parsing(project: Path, fake_codex: None) -> None:
    agent_body = 'You are the planner.\nUse "quotes" and é.'
    write_workflow(project, "agents", {"defaults.harness": "codex"})
    write_agent(project, "planner", agent_body)
    queue_responses(project, build_codex_response("done"))
    assert main(["run", "agents", "issue #9"]) == 0
    [argv] = read_spawn_argv(project, "codex")
    setting = next(
        value
        for value in find_config_overrides(argv)
        if value.startswith("developer_instructions=")
    )
    assert tomllib.loads(setting)["developer_instructions"] == agent_body


@pytest.mark.parametrize(
    ("response", "message"),
    [
        ("EXIT2", "exited with code 2"),
        (
            json.dumps({"type": "turn.failed", "error": {"message": "boom"}}),
            "reported an error: boom",
        ),
        (json.dumps({"type": "error", "message": "boom"}), "reported an error: boom"),
        (json.dumps({"type": "turn.failed", "error": "boom"}), "reported an error: boom"),
        (json.dumps({"type": "turn.failed", "error": None}), "reported an error: None"),
        (json.dumps({"type": "item.completed", "item": None}), "holds no agent message"),
        (build_codex_event("agent_message"), "holds no agent message"),
        (build_codex_event("agent_message", text=5), "holds no agent message"),
        (build_codex_event("agent_message", text="not json"), "reported no outcome"),
        (build_codex_event("agent_message", text='{"outcome": "maybe"}'), "reported no outcome"),
        (json.dumps({"type": "turn.completed"}), "holds no agent message"),
        ("not json", "holds no agent message"),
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
    assert "node 'plan'" in captured.err
    assert message in captured.err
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


def test_pi_argv_carries_the_definition_body_model_effort_and_outcome_instruction(
    project: Path, fake_pi: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "agents", {"defaults.harness": "pi"})
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, build_pi_response("done"))
    assert main(["run", "agents", "issue #9"]) == 0
    assert mask_durations(capsys.readouterr().out) == "plan: done\nEND · spent Ns\n"
    [argv] = read_spawn_argv(project, "pi")
    assert argv[:-2] == [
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
    instruction, no_tools = argv[-2:]
    assert no_tools == "--no-tools"
    assert read_spawn_prompts(project, "pi") == ["issue #9"]
    assert instruction.startswith("Your final message is a single JSON object")
    schema = json.loads(instruction[instruction.index("{") :])
    assert schema["properties"]["outcome"] == {"enum": ["done"]}
    assert schema["required"] == ["outcome"]
    assert "Read, Grep" not in argv
    assert "Plans the work." not in argv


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


def test_the_pi_handoff_comes_from_the_last_assistant_message(project: Path, fake_pi: None) -> None:
    write_workflow(project, "agents", {"defaults.harness": "pi"})
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(
        project,
        "\t".join(
            [
                build_pi_response("done", "Early."),
                build_pi_tool_event("bash", command="ls"),
                build_pi_response("done", "Plan."),
            ]
        ),
    )
    assert main(["run", "agents", "input"]) == 0
    [end_event] = [
        event
        for event in read_project_journal()
        if event["event"] == "end" and event["node"] == "plan#1"
    ]
    assert (end_event["outcome"], end_event["handoff"]) == ("done", "Plan.")


@pytest.mark.parametrize(
    ("response", "message"),
    [
        ("EXIT2", "exited with code 2"),
        (build_pi_message_end('```json\n{"outcome": "done"}\n```'), "reported no outcome"),
        (build_pi_message_end('{"outcome": "maybe"}'), "reported no outcome"),
        (
            build_pi_message_end("", stop_reason="error", error_message="rate limited"),
            "reported an error: rate limited",
        ),
        (
            build_pi_message_end("", stop_reason="aborted", error_message="Request was aborted"),
            "reported an error: Request was aborted",
        ),
        (build_pi_session_event("pi-session-1"), "holds no assistant message"),
        (build_pi_message_end('{"outcome": "done"}', role="user"), "holds no assistant message"),
        ("not json", "holds no assistant message"),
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
    assert "node 'plan'" in captured.err
    assert message in captured.err
    assert read_project_state()["visits"] == {"plan": 1}
    assert not is_in_progress(project)


def test_copilot_argv_carries_the_definition_model_effort_and_outcome_instruction(
    project: Path, fake_copilot: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project,
        "agents",
        {
            "defaults.harness": "copilot",
            "defaults.model": "mai-code-2-flash",
            "defaults.effort": "medium",
        },
    )
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, build_copilot_response("done", nano_aiu=100_000_000_000))
    assert main(["run", "agents", "issue #9"]) == 0
    assert mask_durations(capsys.readouterr().out) == "plan: done\nEND · spent Ns · $1.00\n"
    [argv] = read_spawn_argv(project, "copilot")
    assert read_spawn_prompts(project, "copilot") == ["issue #9"]
    assert "-p" not in argv
    assert find_flag_value(argv, "--model") == "mai-code-2-flash"
    assert find_flag_value(argv, "--reasoning-effort") == "medium"
    assert find_flag_value(argv, "--agent") == "planner"
    assert find_flag_value(argv, "--output-format") == "json"
    agent_directory = f"{project}/.workgraph/run-state/plan#1.agent"
    assert find_flag_value(argv, "--add-dir") == agent_directory
    agent_file = Path(agent_directory) / ".github" / "agents" / "planner.agent.md"
    assert agent_file.read_text() == (
        '---\nname: "planner"\ndescription: "Plans the work."\n---\n'
        "You are the planner.\n\n"
        "Your final message is a single JSON object and nothing else. "
        "Write no sentence before or after it, and no explanation outside it. "
        "Do not wrap it in a code fence. Put every explanation in the handoff field. "
        "The object matches this JSON schema: "
        '{"type": "object", "properties": {"outcome": {"enum": ["done"]}, "handoff": '
        '{"type": "string", "description": '
        '"Optional free text delivered to the next node of the workflow."}}, '
        '"required": ["outcome"]}\n'
    )
    assert "--allow-tool" not in argv and "--available-tools" not in argv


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
        ("EXIT2", "exited with code 2"),
        (
            "\t".join(
                [
                    json.dumps(
                        {"type": "session.error", "data": {"message": "Model is not available."}}
                    ),
                    json.dumps({"type": "result", "sessionId": "s", "exitCode": 1}),
                ]
            ),
            "reported an error: Model is not available.",
        ),
        (
            json.dumps({"type": "result", "sessionId": "s", "exitCode": 0}),
            "holds no agent message",
        ),
        ("not json", "holds no result event"),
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
    assert message in captured.err
    assert read_project_state()["visits"] == {"plan": 1}
    assert not is_in_progress(project)

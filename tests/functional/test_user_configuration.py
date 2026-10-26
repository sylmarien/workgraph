"""Tests for the user configuration file: the harness command of each spawn of an agent node."""

import json
import tomllib
from pathlib import Path

import pytest

from tests.helpers import (
    FIXTURES_DIR,
    build_claude_session_event,
    build_codex_response,
    build_outcome_response,
    build_pi_response,
    find_flag_value,
    install_script,
    queue_agent_responses,
    queue_responses,
    read_record_bytes,
    read_spawn_argv,
    read_spawn_prompts,
    write_rework_project,
    write_user_configuration,
    write_workflow,
)
from workgraph.cli import main
from workgraph.run import RUN_DIR

FIRST_HARNESS_ARGUMENTS = {"claude": "-p", "codex": "exec", "pi": "--mode"}
DONE_RESPONSES = {
    "claude": build_outcome_response("done"),
    "codex": build_codex_response("done"),
    "pi": build_pi_response("done"),
}


def write_agents_project(project: Path, harness: str) -> None:
    """Write the single-node agents workflow for the harness and queue its done response."""
    write_workflow(project, "agents", {"defaults.harness": harness})
    queue_responses(project, DONE_RESPONSES[harness])


@pytest.mark.parametrize("harness", ["claude", "codex", "pi"])
@pytest.mark.parametrize("other_harnesses_configured", [False, True], ids=["no-file", "others-set"])
def test_a_harness_without_a_harness_command_runs_its_name(
    project: Path,
    home: Path,
    fake_claude: None,
    fake_codex: None,
    fake_pi: None,
    capsys: pytest.CaptureFixture[str],
    harness: str,
    other_harnesses_configured: bool,
) -> None:
    write_agents_project(project, harness)
    if other_harnesses_configured:
        other_harnesses = [name for name in FIRST_HARNESS_ARGUMENTS if name != harness]
        write_user_configuration(
            home,
            "[harnesses]\n"
            + "".join(f'{name} = "no-such-executable"\n' for name in other_harnesses),
        )
    assert main(["run", "agents", "issue #9"]) == 0
    captured = capsys.readouterr()
    assert captured.out == "plan: done\nEND · spent 0s\n"
    assert captured.err == ""
    [argv] = read_spawn_argv(project, harness)
    assert argv[0] == FIRST_HARNESS_ARGUMENTS[harness]
    assert "issue #9" not in argv
    assert read_spawn_prompts(project, harness) == ["issue #9"]


@pytest.mark.parametrize("harness", ["claude", "codex", "pi"])
def test_a_string_harness_command_runs_the_executable_on_path(
    project: Path,
    home: Path,
    fake_claude: None,
    fake_codex: None,
    fake_pi: None,
    capsys: pytest.CaptureFixture[str],
    harness: str,
) -> None:
    special_executable = f"special-{harness}.sh"
    install_script(
        FIXTURES_DIR / "harness" / "fake_harness.sh", project / "bin" / special_executable
    )
    write_agents_project(project, harness)
    write_user_configuration(home, f'[harnesses]\n{harness} = "{special_executable}"\n')
    assert main(["run", "agents", "issue #9"]) == 0
    captured = capsys.readouterr()
    assert captured.out == "plan: done\nEND · spent 0s\n"
    assert captured.err == ""
    [argv] = read_spawn_argv(project, special_executable)
    assert argv[0] == FIRST_HARNESS_ARGUMENTS[harness]
    assert "issue #9" not in argv
    assert read_spawn_prompts(project, special_executable) == ["issue #9"]
    assert not (project / f"{harness}-calls.txt").exists()


@pytest.mark.parametrize("harness", ["claude", "codex", "pi"])
def test_a_list_harness_command_runs_its_items_before_the_harness_arguments(
    project: Path,
    home: Path,
    fake_claude: None,
    fake_codex: None,
    fake_pi: None,
    capsys: pytest.CaptureFixture[str],
    harness: str,
) -> None:
    special_executable = f"special-{harness}.sh"
    special_path = project / "tools" / special_executable
    install_script(FIXTURES_DIR / "harness" / "fake_harness.sh", special_path)
    write_agents_project(project, harness)
    harness_command = [str(special_path), "--profile", "work"]
    write_user_configuration(home, f"[harnesses]\n{harness} = {json.dumps(harness_command)}\n")
    assert main(["run", "agents", "issue #9"]) == 0
    captured = capsys.readouterr()
    assert captured.out == "plan: done\nEND · spent 0s\n"
    assert captured.err == ""
    [argv] = read_spawn_argv(project, special_executable)
    assert argv[:3] == ["--profile", "work", FIRST_HARNESS_ARGUMENTS[harness]]
    assert "issue #9" not in argv
    assert read_spawn_prompts(project, special_executable) == ["issue #9"]


def test_a_separator_at_the_end_of_a_harness_command_precedes_the_harness_arguments(
    project: Path,
    home: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    install_script(FIXTURES_DIR / "harness" / "fake_harness.sh", project / "bin" / "wrapper")
    write_agents_project(project, "claude")
    write_user_configuration(home, '[harnesses]\nclaude = ["wrapper", "--"]\n')
    assert main(["run", "agents", "issue #9"]) == 0
    captured = capsys.readouterr()
    assert captured.out == "plan: done\nEND · spent 0s\n"
    assert captured.err == ""
    [argv] = read_spawn_argv(project, "wrapper")
    assert argv[:2] == ["--", FIRST_HARNESS_ARGUMENTS["claude"]]
    assert "issue #9" not in argv
    assert read_spawn_prompts(project, "wrapper") == ["issue #9"]
    assert not (project / "claude-calls.txt").exists()


@pytest.mark.parametrize(
    ("configured_value", "leading_arguments"),
    [("~/bin/pi", []), (["~/bin/pi", "~/unexpanded"], ["~/unexpanded"])],
    ids=["string", "list"],
)
def test_a_leading_tilde_expands_only_in_the_executable(
    project: Path,
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    configured_value: str | list[str],
    leading_arguments: list[str],
) -> None:
    # The system directories hold the tools of the fake script and no `pi`.
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    install_script(FIXTURES_DIR / "harness" / "fake_harness.sh", home / "bin" / "pi")
    write_agents_project(project, "pi")
    write_user_configuration(home, f"[harnesses]\npi = {json.dumps(configured_value)}\n")
    assert main(["run", "agents", "issue #9"]) == 0
    captured = capsys.readouterr()
    assert captured.out == "plan: done\nEND · spent 0s\n"
    assert captured.err == ""
    [argv] = read_spawn_argv(project, "pi")
    assert argv[: len(leading_arguments) + 1] == [*leading_arguments, FIRST_HARNESS_ARGUMENTS["pi"]]
    assert "issue #9" not in argv
    assert read_spawn_prompts(project, "pi") == ["issue #9"]


def test_a_resumed_spawn_and_its_fallback_run_the_harness_command(
    project: Path,
    home: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    install_script(
        FIXTURES_DIR / "harness" / "fake_harness.sh", project / "bin" / "special-claude.sh"
    )
    write_rework_project(project)
    queue_responses(
        project,
        build_outcome_response("rework", session="plan-1"),
        "EXIT1",
        build_outcome_response("done"),
    )
    write_user_configuration(home, '[harnesses]\nclaude = "special-claude.sh"\n')
    assert main(["run", "rework", "issue #9"]) == 0
    captured = capsys.readouterr()
    assert captured.out == "plan: rework\nplan: done\nEND · spent 0s\n"
    assert captured.err == ""
    first_argv, resumed_argv, fallback_argv = read_spawn_argv(project, "special-claude.sh")
    assert "--resume" not in first_argv
    assert find_flag_value(resumed_argv, "--resume") == "plan-1"
    assert "--resume" not in fallback_argv
    assert not (project / "claude-calls.txt").exists()


def test_resume_runs_the_harness_command(
    project: Path,
    home: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    install_script(
        FIXTURES_DIR / "harness" / "fake_harness.sh", project / "bin" / "special-claude.sh"
    )
    write_workflow(project, "agents")
    write_user_configuration(home, '[harnesses]\nclaude = "special-claude.sh"\n')
    queue_responses(project, build_claude_session_event("plan-1") + "\tEXIT2")
    assert main(["run", "agents", "issue #9"]) == 2
    captured = capsys.readouterr()
    assert captured.out == "plan: failure\nfailure at plan · spent 0s\n"
    assert captured.err == "node 'plan': agent exited with code 2\n"
    queue_responses(project, DONE_RESPONSES["claude"])
    assert main(["resume"]) == 0
    captured = capsys.readouterr()
    assert captured.out == "plan: done\nEND · spent 0s\n"
    assert captured.err == ""
    first_argv, resumed_argv = read_spawn_argv(project, "special-claude.sh")
    assert "--resume" not in first_argv
    assert find_flag_value(resumed_argv, "--resume") == "plan-1"
    assert not (project / "claude-calls.txt").exists()


def test_fanned_out_agent_node_runs_run_the_harness_command(
    project: Path,
    home: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    install_script(
        FIXTURES_DIR / "harness" / "fake_harness.sh", project / "bin" / "special-claude.sh"
    )
    write_workflow(project, "fan_agents")
    queue_agent_responses(project, "linter", build_outcome_response("pass"))
    queue_agent_responses(project, "reviewer", build_outcome_response("pass"))
    queue_agent_responses(project, "summarizer", DONE_RESPONSES["claude"])
    write_user_configuration(home, '[harnesses]\nclaude = "special-claude.sh"\n')
    assert main(["run", "fan_agents", "issue #9"]) == 0
    captured = capsys.readouterr()
    lines = captured.out.splitlines()
    assert sorted(lines[:3]) == ["checks/lint: pass", "checks/review: pass", "checks/smoke: pass"]
    assert lines[3:] == ["checks: pass", "summarize: done", "END · spent 0s"]
    assert captured.err == ""
    spawns = read_spawn_argv(project, "special-claude.sh")
    assert sorted(find_flag_value(argv, "--agent") for argv in spawns) == [
        "linter",
        "reviewer",
        "summarizer",
    ]
    assert not (project / "claude-calls.txt").exists()


def test_a_missing_harness_executable_fails_the_node_run(
    project: Path,
    home: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_agents_project(project, "claude")
    write_user_configuration(home, '[harnesses]\nclaude = "no-such-claude"\n')
    assert main(["run", "agents", "issue #9"]) == 2
    captured = capsys.readouterr()
    assert captured.out == "plan: failure\nfailure at plan · spent 0s\n"
    assert captured.err == (
        "node 'plan': spawn failure: [Errno 2] No such file or directory: 'no-such-claude'\n"
    )
    assert not (project / "claude-calls.txt").exists()


def read_toml_error_reason(configuration_text: str) -> str:
    """Return the reason the TOML parser gives for the text, which is not valid TOML."""
    with pytest.raises(tomllib.TOMLDecodeError) as error_info:
        tomllib.loads(configuration_text)
    return str(error_info.value)


INVALID_HARNESS_COMMAND_VALUES = {
    "empty-string": '""',
    "empty-list": "[]",
    "list-of-empty-string": '[""]',
    "integer": "3",
    "list-with-integer": '["x", 3]',
}
# The pytest id of each case maps to the file content and the message after `<path>: `.
INVALID_CONFIGURATION_CASES: dict[str, tuple[str | bytes, str]] = {
    "unknown-top-level-key": ('editor = "vim"\n', "unknown key 'editor'"),
    "unknown-harness": ('[harnesses]\ngemini = "x"\n', "unknown key 'harnesses.gemini'"),
    "harnesses-not-a-table": ('harnesses = "claude"\n', "'harnesses' must be a table"),
    **{
        f"{harness}-{value_name}": (
            f"[harnesses]\n{harness} = {value}\n",
            f"'harnesses.{harness}' must be a non-empty string"
            " or a non-empty list of non-empty strings",
        )
        for harness in ["claude", "codex", "pi"]
        for value_name, value in INVALID_HARNESS_COMMAND_VALUES.items()
    },
    "invalid-toml": ("[harnesses", f"invalid TOML: {read_toml_error_reason('[harnesses')}"),
    "invalid-utf-8": (
        b"\xff",
        "invalid TOML: 'utf-8' codec can't decode byte 0xff in position 0: invalid start byte",
    ),
}


@pytest.mark.parametrize(
    ("configuration", "message"),
    INVALID_CONFIGURATION_CASES.values(),
    ids=INVALID_CONFIGURATION_CASES.keys(),
)
def test_an_invalid_user_configuration_file_refuses_the_run(
    project: Path,
    home: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    configuration: str | bytes,
    message: str,
) -> None:
    write_agents_project(project, "claude")
    assert main(["run", "agents", "issue #9"]) == 0
    capsys.readouterr()
    record_bytes = read_record_bytes()
    configuration_path = write_user_configuration(home, configuration)
    assert main(["run", "agents", "issue #9"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == f"{configuration_path}: {message}\n"
    assert read_record_bytes() == record_bytes
    assert len(read_spawn_argv(project)) == 1


@pytest.mark.parametrize(
    ("configuration", "message"),
    INVALID_CONFIGURATION_CASES.values(),
    ids=INVALID_CONFIGURATION_CASES.keys(),
)
def test_an_invalid_user_configuration_file_refuses_the_resume(
    project: Path,
    home: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    configuration: str | bytes,
    message: str,
) -> None:
    write_workflow(project, "agents")
    queue_responses(project, build_claude_session_event("plan-1") + "\tEXIT2")
    assert main(["run", "agents", "issue #9"]) == 2
    capsys.readouterr()
    record_bytes = read_record_bytes()
    configuration_path = write_user_configuration(home, configuration)
    assert main(["resume"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == f"{configuration_path}: {message}\n"
    assert read_record_bytes() == record_bytes
    assert len(read_spawn_argv(project)) == 1


def test_an_unreadable_user_configuration_file_refuses_the_run(
    project: Path,
    home: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_agents_project(project, "claude")
    configuration_path = home / ".workgraph" / "config.toml"
    configuration_path.mkdir(parents=True)
    assert main(["run", "agents", "issue #9"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == f"{configuration_path}: Is a directory\n"
    assert not (project / "claude-calls.txt").exists()
    assert not RUN_DIR.exists()

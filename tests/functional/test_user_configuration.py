"""Tests for the user configuration file: the harness command of each spawn of an agent node."""

import json
import re
from pathlib import Path

import pytest

from tests.helpers import (
    FIXTURES_DIR,
    RUN_STATE_DIR,
    VALID_MOUNT,
    build_claude_session_event,
    build_codex_response,
    build_outcome_response,
    build_pi_response,
    find_flag_value,
    install_script,
    list_run_records,
    mask_durations,
    queue_agent_responses,
    queue_responses,
    read_project_state,
    read_spawn_argv,
    read_spawn_prompts,
    write_rework_project,
    write_user_configuration,
    write_workflow,
)
from workgraph.cli import main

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
            "every_key",
            {
                f"harnesses.{harness}": None,
                **{f"harnesses.{name}": "no-such-executable" for name in other_harnesses},
            },
        )
    assert main(["run", "agents", "issue #9"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "plan: done\nEND · spent Ns\n"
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
    write_user_configuration(home, "every_key", {f"harnesses.{harness}": special_executable})
    assert main(["run", "agents", "issue #9"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "plan: done\nEND · spent Ns\n"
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
    write_user_configuration(home, "every_key", {f"harnesses.{harness}": harness_command})
    assert main(["run", "agents", "issue #9"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "plan: done\nEND · spent Ns\n"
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
    write_user_configuration(home, "every_key", {"harnesses.claude": ["wrapper", "--"]})
    assert main(["run", "agents", "issue #9"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "plan: done\nEND · spent Ns\n"
    assert captured.err == ""
    [argv] = read_spawn_argv(project, "wrapper")
    assert argv[:2] == ["--", FIRST_HARNESS_ARGUMENTS["claude"]]
    assert "issue #9" not in argv
    assert read_spawn_prompts(project, "wrapper") == ["issue #9"]
    assert not (project / "claude-calls.txt").exists()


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
    write_user_configuration(home, "every_key", {"harnesses.claude": "special-claude.sh"})
    assert main(["run", "rework", "issue #9"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "plan: rework\nplan: done\nEND · spent Ns\n"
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
    write_user_configuration(home, "every_key", {"harnesses.claude": "special-claude.sh"})
    queue_responses(project, build_claude_session_event("plan-1") + "\tEXIT2")
    assert main(["run", "agents", "issue #9"]) == 2
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "plan: failure\nfailure at plan · spent Ns\n"
    assert captured.err == "node 'plan': agent exited with code 2\n"
    queue_responses(project, DONE_RESPONSES["claude"])
    assert main(["resume"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "plan: done\nEND · spent Ns\n"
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
    write_user_configuration(home, "every_key", {"harnesses.claude": "special-claude.sh"})
    assert main(["run", "fan_agents", "issue #9"]) == 0
    captured = capsys.readouterr()
    lines = mask_durations(captured.out).splitlines()
    assert sorted(lines[:3]) == ["checks/lint: pass", "checks/review: pass", "checks/smoke: pass"]
    assert lines[3:] == ["checks: pass", "summarize: done", "END · spent Ns"]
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
    write_user_configuration(home, "every_key", {"harnesses.claude": "no-such-claude"})
    assert main(["run", "agents", "issue #9"]) == 2
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "plan: failure\nfailure at plan · spent Ns\n"
    assert captured.err == (
        "node 'plan': spawn failure: [Errno 2] No such file or directory: 'no-such-claude'\n"
    )
    assert not (project / "claude-calls.txt").exists()


@pytest.mark.usefixtures("podman_image_store")
@pytest.mark.parametrize("sandboxing_mode", ["none", "podman"])
def test_a_prepared_mount_that_no_node_lists_loads_in_both_sandboxing_modes(
    project: Path,
    home: Path,
    capsys: pytest.CaptureFixture[str],
    sandboxing_mode: str,
) -> None:
    write_workflow(project, "command_with_access")
    write_user_configuration(
        home,
        "every_key",
        {
            "sandboxing": sandboxing_mode,
            "mounts.cache": {
                **VALID_MOUNT,
                "include": ["uv", {"pattern": "bin/*", "copy": True}],
                "exclude": ["uv/cache"],
                "copy": False,
            },
        },
    )
    assert main(["run", "command_with_access", "input"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: pass\nEND · spent Ns\n"
    assert captured.err == ""
    assert not (RUN_STATE_DIR / "mounts").exists()


@pytest.mark.parametrize(
    ("configured_value", "records_path_below_tmp"),
    [("{tmp_path}/records", "records"), ("~/records", "home/records")],
    ids=["absolute", "tilde"],
)
def test_run_creates_the_run_record_under_the_configured_run_records_directory(
    project: Path,
    home: Path,
    tmp_path: Path,
    frozen_clock: None,
    capsys: pytest.CaptureFixture[str],
    configured_value: str,
    records_path_below_tmp: str,
) -> None:
    run_records_directory = tmp_path / records_path_below_tmp
    write_workflow(project, "minimal")
    write_user_configuration(
        home,
        "every_key",
        {"run_records_directory": configured_value.format(tmp_path=tmp_path)},
    )
    assert main(["run", "minimal", "input"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: pass\nEND · spent Ns\n"
    assert captured.err == ""
    [run_record] = list_run_records(run_records_directory)
    assert run_record.parent == run_records_directory / "default"
    assert re.fullmatch(r"20260831T100200Z-minimal-[0-9a-f]{4}", run_record.name)
    assert read_project_state()["run_record"] == str(run_record)
    journal_lines = (run_record / "journal.jsonl").read_text().splitlines()
    run_event = json.loads(journal_lines[0])
    assert (run_event["event"], run_event["workflow"], run_event["input"]) == (
        "run",
        "minimal",
        "input",
    )
    assert not (home / ".workgraph" / "run-records").exists()


def test_run_takes_the_run_records_directory_of_the_target_configuration_file(
    project: Path,
    home: Path,
    tmp_path: Path,
    frozen_clock: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    target = tmp_path / "target"
    target.mkdir()
    target_records_directory = tmp_path / "target-records"
    home_records_directory = tmp_path / "home-records"
    write_workflow(project, "minimal")
    write_user_configuration(
        target, "every_key", {"run_records_directory": str(target_records_directory)}
    )
    write_user_configuration(
        home, "every_key", {"run_records_directory": str(home_records_directory)}
    )
    assert main(["--directory", str(target), "run", "minimal", "input"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: pass\nEND · spent Ns\n"
    assert captured.err == ""
    [run_record] = list_run_records(target_records_directory)
    assert run_record.parent == target_records_directory / "default"
    assert re.fullmatch(r"20260831T100200Z-minimal-[0-9a-f]{4}", run_record.name)
    assert read_project_state(target)["run_record"] == str(run_record)
    run_event = json.loads((run_record / "journal.jsonl").read_text().splitlines()[0])
    assert (run_event["event"], run_event["workflow"], run_event["input"]) == (
        "run",
        "minimal",
        "input",
    )
    assert not home_records_directory.exists()
    assert not (home / ".workgraph" / "run-records").exists()

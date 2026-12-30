"""Unit tests of the prepare command at run_workflow and resume_run."""

import os
import shlex
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from tests.util.journal_events import write_previous_run
from tests.util.prepare_commands import build_log_command, install_prepare_command
from tests.util.processes import poll_until, read_masked_output, write_executable
from tests.util.run_records import (
    RunLockHolder,
    list_run_records,
    read_project_journal,
    read_run_state_and_run_records_bytes,
)
from tests.util.workflow_files import write_and_load_workflow, write_user_configuration
from tests.util.workflow_runs import resume_run_of_the_project, run_minimal_workflow
from workgraph.run import (
    NothingToResume,
    PrepareCommandError,
    RunInProgress,
    StoppedRunExists,
    resume_run,
    run_workflow,
)
from workgraph.user_configuration import UserConfigurationError
from workgraph.workflow import WorkflowError


@pytest.fixture
def prepare_log(tmp_path: Path) -> Path:
    """Return the log file of the prepare command, which does not exist yet."""
    return tmp_path / "prepare.log"


def resume_stopped_minimal_run(project: Path) -> None:
    """Write a run of the minimal workflow that stopped at check, then resume it."""
    write_and_load_workflow(project, "minimal")
    write_previous_run(project, "minimal", "check", "failure")
    resume_run(Path())


def test_run_workflow_runs_the_prepare_command_with_its_leading_arguments_and_the_absolute_target_directory(
    home: Path, project: Path, target_directory: Path, prepare_log: Path
) -> None:
    install_prepare_command(home, build_log_command(prepare_log), ["--flag", "two words"])
    workflow = write_and_load_workflow(target_directory, "minimal")

    run_workflow("minimal", workflow, "input", Path("../target"))

    assert prepare_log.read_text().splitlines() == [
        "--flag",
        "two words",
        str(target_directory),
        str(target_directory),
    ]
    events = [journal_event["event"] for journal_event in read_project_journal(target_directory)]
    assert events == ["run", "start", "end", "stop"]


def test_run_workflow_keeps_a_symbolic_link_in_the_argument_of_the_prepare_command(
    home: Path, project: Path, target_directory: Path, tmp_path: Path, prepare_log: Path
) -> None:
    install_prepare_command(home, build_log_command(prepare_log))
    workflow = write_and_load_workflow(target_directory, "minimal")
    link = tmp_path / "link"
    link.symlink_to(target_directory)

    run_workflow("minimal", workflow, "input", link)

    assert prepare_log.read_text().splitlines() == [str(link), str(target_directory)]


@pytest.mark.parametrize(
    "configured_executable",
    ["prepare-target", "./prepare-target"],
    ids=["name-on-path", "relative-path-in-the-target-directory"],
)
def test_run_workflow_finds_the_executable_of_the_prepare_command(
    home: Path,
    project: Path,
    target_directory: Path,
    monkeypatch: pytest.MonkeyPatch,
    prepare_log: Path,
    configured_executable: str,
) -> None:
    executable_directory = (
        target_directory if "/" in configured_executable else target_directory.parent / "bin"
    )
    executable_directory.mkdir(exist_ok=True)
    write_executable(
        executable_directory / "prepare-target", f"#!/bin/sh\n{build_log_command(prepare_log)}\n"
    )
    monkeypatch.setenv("PATH", f"{target_directory.parent / 'bin'}{os.pathsep}{os.environ['PATH']}")
    write_user_configuration(home, "prepare", {"prepare": configured_executable})
    workflow = write_and_load_workflow(target_directory, "minimal")

    run_workflow("minimal", workflow, "input", target_directory)

    assert prepare_log.read_text().splitlines() == [str(target_directory), str(target_directory)]


def test_run_workflow_sends_the_output_of_the_prepare_command_to_stderr_and_gives_it_no_stdin(
    home: Path,
    project: Path,
    stdin_holding_a_line: None,
    capfd: pytest.CaptureFixture[str],
) -> None:
    install_prepare_command(home, "echo out\necho err >&2\ncat")

    run_minimal_workflow(project)

    assert read_masked_output(capfd) == ("check: pass\nEND · spent Ns\n", "out\nerr\n")


def test_run_workflow_runs_the_prepare_command_with_the_environment_of_workgraph(
    home: Path, project: Path, monkeypatch: pytest.MonkeyPatch, prepare_log: Path
) -> None:
    monkeypatch.setenv("WORKGRAPH_HANDOFF", "/srv/handoff")
    monkeypatch.setenv("WG_PREPARE_VALUE", "from-workgraph")
    install_prepare_command(
        home, f'echo "$WORKGRAPH_HANDOFF $WG_PREPARE_VALUE" > {shlex.quote(str(prepare_log))}'
    )

    run_minimal_workflow(project)

    assert prepare_log.read_text() == "/srv/handoff from-workgraph\n"


@pytest.mark.parametrize(
    "start_or_resume",
    [run_minimal_workflow, resume_stopped_minimal_run],
    ids=["run_workflow", "resume_run"],
)
def test_a_configuration_file_that_the_prepare_command_corrects_is_valid(
    home: Path,
    project: Path,
    capsys: pytest.CaptureFixture[str],
    start_or_resume: Callable[[Path], None],
) -> None:
    configuration_path = write_user_configuration(project, "unknown_top_level_key")
    install_prepare_command(home, f": > {shlex.quote(str(configuration_path))}")

    start_or_resume(project)

    assert read_masked_output(capsys) == ("check: pass\nEND · spent Ns\n", "")


def test_run_workflow_uses_a_prepare_key_that_the_prepare_command_writes_at_the_next_run(
    home: Path, project: Path, tmp_path: Path, prepare_log: Path
) -> None:
    second_script = tmp_path / "second-prepare"
    write_executable(second_script, f"#!/bin/sh\n{build_log_command(prepare_log)}\n")
    next_configuration = write_user_configuration(
        tmp_path, "prepare", {"prepare": str(second_script)}
    )
    home_configuration = home / ".workgraph" / "config.toml"
    install_prepare_command(
        home, f"cp {shlex.quote(str(next_configuration))} {shlex.quote(str(home_configuration))}"
    )

    run_minimal_workflow(project)

    assert not prepare_log.exists()

    run_minimal_workflow(project)

    assert prepare_log.read_text().splitlines() == [str(project), str(project)]


def test_run_workflow_refuses_a_prepare_key_that_the_prepare_command_writes_into_the_target_configuration_file(  # noqa: E501
    home: Path, project: Path, tmp_path: Path
) -> None:
    target_configuration = write_user_configuration(tmp_path, "prepare")
    configuration_path = project / ".workgraph" / "config.toml"
    install_prepare_command(
        home,
        f"cp {shlex.quote(str(target_configuration))} {shlex.quote(str(configuration_path))}",
    )

    with pytest.raises(UserConfigurationError) as refusal:
        run_minimal_workflow(project)

    assert str(refusal.value) == (
        f"{configuration_path}: 'prepare' is allowed only in ~/.workgraph/config.toml"
    )
    assert list_run_records() == []


# The id of each case maps to the shell commands of the script, the value of prepare, the mode of
# the script, and the message. `{script}` stands for the path of the script.
PREPARE_FAILURE_CASES: dict[str, tuple[str, str | list[str], int, str]] = {
    "exit-code": (
        "exit 3",
        "{script}",
        0o755,
        "the prepare command {script} exited with code 3",
    ),
    "missing-file": (
        "",
        "/absent/command",
        0o755,
        "cannot start the prepare command /absent/command: No such file or directory",
    ),
    "file-not-executable": (
        "",
        "{script}",
        0o644,
        "cannot start the prepare command {script}: Permission denied",
    ),
    "signal": (
        "kill -KILL $$",
        "{script}",
        0o755,
        "the prepare command {script} was ended by SIGKILL",
    ),
    "signal-without-a-name": (
        "kill -35 $$",
        "{script}",
        0o755,
        "the prepare command {script} was ended by signal 35",
    ),
    "nul-character-in-an-argument": (
        "",
        ["{script}", "a\0b"],
        0o755,
        "cannot start the prepare command {script}: embedded null byte",
    ),
    "nul-character-in-the-user-name": (
        "",
        "~a\0",
        0o755,
        "cannot start the prepare command ~a\0: embedded null byte",
    ),
}


@pytest.mark.parametrize(
    ("script_commands", "configured_command", "script_mode", "message"),
    PREPARE_FAILURE_CASES.values(),
    ids=PREPARE_FAILURE_CASES.keys(),
)
def test_run_workflow_reports_a_failure_of_the_prepare_command_and_changes_no_run_state(
    home: Path,
    project: Path,
    script_commands: str,
    configured_command: str | list[str],
    script_mode: int,
    message: str,
) -> None:
    run_minimal_workflow(project)
    script = install_prepare_command(home, script_commands)
    script.chmod(script_mode)
    write_user_configuration(
        home,
        "prepare",
        {
            "prepare": configured_command.format(script=script)
            if isinstance(configured_command, str)
            else [item.format(script=script) for item in configured_command]
        },
    )
    entries_before = read_run_state_and_run_records_bytes()

    with pytest.raises(PrepareCommandError) as failure:
        run_minimal_workflow(project)

    assert str(failure.value) == message.format(script=script)
    assert read_run_state_and_run_records_bytes() == entries_before


def test_run_workflow_with_discard_keeps_the_stopped_run_after_a_failure_of_the_prepare_command(
    home: Path, project: Path
) -> None:
    workflow = write_and_load_workflow(project, "minimal")
    write_previous_run(project, "minimal", "check", "failure")
    script = install_prepare_command(home, "exit 3")
    entries_before = read_run_state_and_run_records_bytes()

    with pytest.raises(PrepareCommandError) as failure:
        run_workflow("minimal", workflow, "input", Path(), discard_stopped_run=True)

    assert str(failure.value) == f"the prepare command {script} exited with code 3"
    assert read_run_state_and_run_records_bytes() == entries_before


def test_resume_run_keeps_the_stopped_run_after_a_failure_of_the_prepare_command(
    home: Path, project: Path
) -> None:
    write_and_load_workflow(project, "minimal")
    write_previous_run(project, "minimal", "check", "failure")
    script = install_prepare_command(home, "exit 3")
    entries_before = read_run_state_and_run_records_bytes()

    with pytest.raises(PrepareCommandError) as failure:
        resume_run(Path())

    assert str(failure.value) == f"the prepare command {script} exited with code 3"
    assert read_run_state_and_run_records_bytes() == entries_before


def start_run_on_a_stopped_run(project: Path) -> None:
    """Write a run that stopped at check, then start a new run in the project directory."""
    workflow = write_and_load_workflow(project, "minimal")
    write_previous_run(project, "minimal", "check", "failure")
    run_workflow("minimal", workflow, "input", Path())


@pytest.mark.parametrize(
    ("start_or_resume", "refusal_type", "message"),
    [
        (
            start_run_on_a_stopped_run,
            StoppedRunExists,
            "a run is stopped at check; resume it, or pass --discard to start a new run",
        ),
        (
            resume_run_of_the_project,
            NothingToResume,
            "no run state at .workgraph/run-state/state.json; nothing to resume",
        ),
    ],
    ids=["run_workflow-on-a-stopped-run", "resume_run-without-a-run-state"],
)
def test_the_prepare_command_runs_before_the_check_of_the_run_state(
    home: Path,
    project: Path,
    prepare_log: Path,
    start_or_resume: Callable[[Path], None],
    refusal_type: type[Exception],
    message: str,
) -> None:
    install_prepare_command(home, build_log_command(prepare_log))

    with pytest.raises(refusal_type) as refusal:
        start_or_resume(project)

    assert str(refusal.value) == message
    assert prepare_log.read_text().splitlines() == [str(project), str(project)]


def hold_the_run_lock_of_the_project(project: Path, hold_run_lock: RunLockHolder) -> None:
    """Hold the run lock of the project, as a run in progress does."""
    hold_run_lock(project)


def set_prepare_in_the_target_configuration_file(
    project: Path, hold_run_lock: RunLockHolder
) -> None:
    """Write a target configuration file that sets prepare."""
    write_user_configuration(project, "prepare")


@pytest.mark.parametrize(
    ("break_run", "start_or_resume", "error_type", "message"),
    [
        (
            hold_the_run_lock_of_the_project,
            run_minimal_workflow,
            RunInProgress,
            "a run is already in progress in .",
        ),
        (
            hold_the_run_lock_of_the_project,
            resume_stopped_minimal_run,
            RunInProgress,
            "a run is already in progress in .",
        ),
        (
            set_prepare_in_the_target_configuration_file,
            run_minimal_workflow,
            UserConfigurationError,
            "{project}/.workgraph/config.toml: 'prepare' is allowed only in"
            " ~/.workgraph/config.toml",
        ),
        (
            set_prepare_in_the_target_configuration_file,
            resume_stopped_minimal_run,
            UserConfigurationError,
            "{project}/.workgraph/config.toml: 'prepare' is allowed only in"
            " ~/.workgraph/config.toml",
        ),
    ],
    ids=[
        "held-lock-at-run_workflow",
        "held-lock-at-resume_run",
        "prepare-of-the-target-level-at-run_workflow",
        "prepare-of-the-target-level-at-resume_run",
    ],
)
def test_an_earlier_error_keeps_the_prepare_command_from_running(
    home: Path,
    project: Path,
    prepare_log: Path,
    hold_run_lock: RunLockHolder,
    monkeypatch: pytest.MonkeyPatch,
    break_run: Callable[[Path, RunLockHolder], None],
    start_or_resume: Callable[[Path], None],
    error_type: type[Exception],
    message: str,
) -> None:
    monkeypatch.setattr("workgraph.run._LOCK_RETRY_TIMEOUT_SECONDS", 0)
    install_prepare_command(home, build_log_command(prepare_log))
    break_run(project, hold_run_lock)

    with pytest.raises(error_type) as refusal:
        start_or_resume(project)

    assert str(refusal.value) == message.format(project=project)
    assert not prepare_log.exists()


def test_a_path_placeholder_without_a_value_keeps_the_prepare_command_from_running(
    home: Path, project: Path, prepare_log: Path
) -> None:
    install_prepare_command(home, build_log_command(prepare_log))
    workflow = write_and_load_workflow(
        project, "argument_lists", {"defaults.claude.arguments": ["{run_git_directory}"]}
    )

    with pytest.raises(WorkflowError) as refusal:
        run_workflow("argument_lists", workflow, "input", Path())

    assert str(refusal.value) == (
        "argument_lists: node 'plan': '{run_git_directory}' has no value,"
        " because the target directory is in no git repository"
    )
    assert not prepare_log.exists()


def test_run_workflow_holds_the_lock_while_the_prepare_command_runs(
    home: Path, project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("workgraph.run._LOCK_RETRY_TIMEOUT_SECONDS", 0)
    started_file = tmp_path / "prepare-started"
    release_file = tmp_path / "prepare-release"
    install_prepare_command(
        home,
        f"touch {shlex.quote(str(started_file))}\n"
        f"while [ ! -f {shlex.quote(str(release_file))} ]; do sleep 0.01; done",
    )
    workflow = write_and_load_workflow(project, "minimal")

    with ThreadPoolExecutor(max_workers=1) as pool:
        first_run = pool.submit(run_workflow, "minimal", workflow, "input", Path())
        try:
            poll_until(started_file.exists)
            with pytest.raises(RunInProgress) as refusal:
                run_workflow("minimal", workflow, "input", Path())
        finally:
            release_file.touch()
        first_run.result()

    assert str(refusal.value) == "a run is already in progress in ."
    assert len(list_run_records()) == 1

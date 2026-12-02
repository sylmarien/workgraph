"""Tests of the removal of the leftover containers of a killed run by `run` and `resume`."""

import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.helpers import (
    install_failing_podman,
    is_container_running,
    list_run_containers,
    mask_durations,
    read_project_journal,
    read_run_state_and_run_records_bytes,
    remove_labelled_containers_at_teardown,
    start_labelled_container,
    write_user_configuration,
    write_workflow,
)
from workgraph.cli import main

pytestmark = pytest.mark.usefixtures("podman_image_store")

COMMAND_ARGV_CASES = pytest.mark.parametrize(
    "command_argv",
    [
        pytest.param(["resume"], id="resume"),
        pytest.param(["run", "--discard", "command_with_access", "input"], id="run-discard"),
    ],
)


@pytest.fixture(autouse=True)
def remove_test_containers(project: Path, podman_image_store: None) -> Iterator[None]:
    """Remove the containers of the project at teardown."""
    yield from remove_labelled_containers_at_teardown(os.path.realpath(project))


def start_killed_run(project: Path, workflow_overrides: dict[str, object] | None = None) -> str:
    """Kill a run while its container runs, rewrite the workflow to run `true`, and return the container name."""
    write_workflow(
        project,
        "command_with_access",
        {**(workflow_overrides or {}), "nodes.check.command": "sleep 60"},
    )
    run_process = subprocess.Popen(
        [str(Path(sys.executable).with_name("workgraph")), "run", "command_with_access", "input"],
        cwd=project,
        stdout=subprocess.DEVNULL,
    )
    try:
        # Each listing is a podman process, so the loop does not spin.
        while not (container_names := list_run_containers(project)):
            pass
        (container_name,) = container_names
        subprocess.run(
            ["podman", "wait", "--condition", "running", container_name],
            check=True,
            capture_output=True,
        )
    finally:
        run_process.kill()
        run_process.wait()
    write_workflow(project, "command_with_access", workflow_overrides)
    return container_name


@COMMAND_ARGV_CASES
def test_a_command_removes_the_leftover_container_of_a_killed_run_before_its_first_spawn(
    project: Path, home: Path, capsys: pytest.CaptureFixture[str], command_argv: list[str]
) -> None:
    write_user_configuration(home, "podman")
    container_name = start_killed_run(project)

    assert main(command_argv) == 0

    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: pass\nEND · spent Ns\n"
    assert captured.err == ""
    journal = read_project_journal(project)
    command_event_index = max(
        index for index, event in enumerate(journal) if event["event"] == command_argv[0]
    )
    assert [event["event"] for event in journal[command_event_index:]][:3] == [
        command_argv[0],
        "container_removed",
        "start",
    ]
    assert [
        (event["container"], event["node_run"])
        for event in journal
        if event["event"] == "container_removed"
    ] == [(container_name, "check#1")]
    container_exists = subprocess.run(["podman", "container", "exists", container_name])
    assert container_exists.returncode == 1


@COMMAND_ARGV_CASES
def test_the_removal_event_follows_the_skipped_mount_and_skipped_variable_events(
    project: Path,
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    command_argv: list[str],
) -> None:
    monkeypatch.delenv("WG_MISSING", raising=False)
    write_user_configuration(
        home,
        "podman",
        {
            "mounts": {
                "cache": {"source": str(tmp_path / "missing"), "mode": "ro", "optional": True}
            },
            "variables": {
                "token": {"optional": True, "set": {"WG_TOKEN": {"source": "WG_MISSING"}}}
            },
        },
    )
    start_killed_run(project, {"nodes.check.access": ["cache", "token"]})

    assert main(command_argv) == 0

    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: pass\nEND · spent Ns\n"
    assert captured.err == ""
    journal = read_project_journal(project)
    command_event_index = max(
        index for index, event in enumerate(journal) if event["event"] == command_argv[0]
    )
    assert [event["event"] for event in journal[command_event_index:]][:5] == [
        command_argv[0],
        "mount_skipped",
        "variable_skipped",
        "container_removed",
        "start",
    ]


@pytest.mark.parametrize(
    "none_command_argv",
    [
        pytest.param(["resume", "--add-time", "1s"], id="resume"),
        pytest.param(["run", "--discard", "hard", "input"], id="run-discard"),
    ],
)
def test_sandboxing_none_leaves_a_container_of_the_target_directory(
    project: Path, home: Path, capsys: pytest.CaptureFixture[str], none_command_argv: list[str]
) -> None:
    write_user_configuration(home, "podman", {"sandboxing": "none"})
    write_workflow(project, "hard")
    assert main(["run", "hard", "input"]) == 2
    container_name = start_labelled_container(os.path.realpath(project))
    capsys.readouterr()

    assert main(none_command_argv) == 0

    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "wait: pass\nEND · spent Ns\n"
    assert captured.err == ""
    assert is_container_running(container_name)
    journal = read_project_journal(project)
    assert [event for event in journal if event["event"] == "container_removed"] == []


def test_a_resume_that_a_limit_refuses_leaves_the_leftover_container(
    project: Path, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_user_configuration(home, "podman", {"sandboxing": "none"})
    write_workflow(project, "hard")
    assert main(["run", "hard", "input"]) == 2
    write_user_configuration(home, "podman")
    container_name = start_labelled_container(os.path.realpath(project))
    record_before_resume = read_run_state_and_run_records_bytes(project)
    capsys.readouterr()

    assert main(["resume"]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert (
        captured.err
        == "the run is at or past its hard time limit of 0.3 s; pass --add-time to resume\n"
    )
    assert read_run_state_and_run_records_bytes(project) == record_before_resume
    assert is_container_running(container_name)


@COMMAND_ARGV_CASES
def test_a_failed_podman_ps_refuses_the_command_and_keeps_the_run_record(
    project: Path,
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    command_argv: list[str],
) -> None:
    write_user_configuration(home, "podman")
    container_name = start_killed_run(project)
    record_before_command = read_run_state_and_run_records_bytes(project)
    install_failing_podman(tmp_path, monkeypatch, "ps")

    assert main(command_argv) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "cannot list leftover containers: podman ps exited with code 125\n"
    assert read_run_state_and_run_records_bytes(project) == record_before_command
    assert is_container_running(container_name)


@COMMAND_ARGV_CASES
def test_a_failed_podman_rm_refuses_the_command_and_keeps_the_run_record(
    project: Path,
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    command_argv: list[str],
) -> None:
    write_user_configuration(home, "podman")
    container_name = start_killed_run(project)
    record_before_command = read_run_state_and_run_records_bytes(project)
    install_failing_podman(tmp_path, monkeypatch, "rm")

    assert main(command_argv) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert (
        captured.err
        == f"cannot remove leftover container {container_name}: podman rm exited with code 125\n"
    )
    assert read_run_state_and_run_records_bytes(project) == record_before_command
    assert is_container_running(container_name)

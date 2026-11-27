"""Tests of the removal of the leftover containers of a killed run by `run` and `resume`."""

import os
import secrets
import shlex
import shutil
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.helpers import (
    PODMAN_IMAGE,
    list_run_containers,
    mask_durations,
    read_project_journal,
    read_run_state_and_run_records_bytes,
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
    """Remove the containers of the project and of its `-other` directory at teardown."""
    # A test may put a fake podman first on PATH, so the fixture keeps the real path.
    podman_path = shutil.which("podman")
    assert podman_path is not None
    yield
    for directory_label in (os.path.realpath(project), f"{os.path.realpath(project)}-other"):
        subprocess.run(
            [
                podman_path,
                "rm",
                "-f",
                "-t0",
                "--filter",
                f"label=workgraph.directory={directory_label}",
            ],
            check=True,
            capture_output=True,
        )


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


def start_labelled_container(directory_label: str) -> str:
    """Start a container that carries the directory label and no node run label, and return its name."""
    container_name = f"leftover-{secrets.token_hex(8)}"
    subprocess.run(
        [
            "podman",
            "run",
            "--detach",
            "--rm",
            "--name",
            container_name,
            "--label",
            f"workgraph.directory={directory_label}",
            PODMAN_IMAGE,
            "sleep",
            "60",
        ],
        check=True,
        capture_output=True,
    )
    return container_name


def is_container_running(container_name: str) -> bool:
    """Return whether the container exists and runs."""
    completed_process = subprocess.run(
        ["podman", "container", "inspect", "--format", "{{.State.Running}}", container_name],
        capture_output=True,
        text=True,
    )
    return completed_process.returncode == 0 and completed_process.stdout.strip() == "true"


def install_failing_podman(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failing_subcommand: str
) -> None:
    """Put a podman on PATH that exits 125 for the subcommand and runs the real podman otherwise."""
    podman_path = shutil.which("podman")
    assert podman_path is not None
    script_path = tmp_path / "failing-podman" / "podman"
    script_path.parent.mkdir()
    script_path.write_text(
        "#!/bin/sh\n"
        f'if [ "$1" = {shlex.quote(failing_subcommand)} ]; then exit 125; fi\n'
        f'exec {shlex.quote(podman_path)} "$@"\n'
    )
    script_path.chmod(0o755)
    monkeypatch.setenv("PATH", f"{script_path.parent}{os.pathsep}{os.environ['PATH']}")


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
def test_a_container_of_another_directory_keeps_running(
    project: Path, home: Path, capsys: pytest.CaptureFixture[str], command_argv: list[str]
) -> None:
    write_user_configuration(home, "podman")
    killed_container_name = start_killed_run(project)
    other_container_name = start_labelled_container(f"{os.path.realpath(project)}-other")

    assert main(command_argv) == 0

    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: pass\nEND · spent Ns\n"
    assert captured.err == ""
    assert is_container_running(other_container_name)
    journal = read_project_journal(project)
    assert [event["container"] for event in journal if event["event"] == "container_removed"] == [
        killed_container_name
    ]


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


def test_a_container_without_a_node_run_label_gets_a_removal_event_with_a_null_node_run(
    project: Path, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_user_configuration(home, "podman")
    write_workflow(project, "command_with_access")
    container_name = start_labelled_container(os.path.realpath(project))

    assert main(["run", "command_with_access", "input"]) == 0

    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: pass\nEND · spent Ns\n"
    assert captured.err == ""
    journal = read_project_journal(project)
    assert [
        (event["container"], event["node_run"])
        for event in journal
        if event["event"] == "container_removed"
    ] == [(container_name, None)]
    container_exists = subprocess.run(["podman", "container", "exists", container_name])
    assert container_exists.returncode == 1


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

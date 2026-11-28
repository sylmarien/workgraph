"""Tests of the removal of the container of a podman spawn when a cancellation ends the spawn."""

import contextlib
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.helpers import (
    AGENT_CONTAINER_ACCESS,
    AtLeastSeconds,
    find_flag_value,
    find_logged_hooks_directory,
    init_repository,
    install_logging_podman_wrapper,
    list_run_containers,
    mask_durations,
    queue_responses,
    read_node_run_file,
    read_project_journal,
    read_project_state,
    set_up_agent_container_mounts,
    write_logging_podman_wrapper,
    write_user_configuration,
    write_workflow,
)
from workgraph.cli import main
from workgraph.run import RUN_STATE_DIR

pytestmark = pytest.mark.usefixtures("podman_image_store")

# The `hard` workflow without its budget runs one command node `wait`.
SLEEP_OVERRIDES: dict[str, object] = {"budget": None, "nodes.wait.command": "sleep 60"}


def list_home_directories(directory: Path) -> list[str]:
    """List the names of the node run home directories in the run record of the directory."""
    return sorted(path.name for path in (directory / RUN_STATE_DIR).glob("*.home"))


@pytest.fixture(autouse=True)
def remove_run_containers(project: Path, podman_image_store: None) -> Iterator[None]:
    """Remove every container of the project's runs at teardown, so a failing test leaves none."""
    yield
    subprocess.run(
        [
            "podman",
            "rm",
            "-f",
            "-t0",
            "--filter",
            f"label=workgraph.directory={os.path.realpath(project)}",
        ],
        check=True,
        capture_output=True,
    )


def inspect_run_container(directory: Path) -> dict[str, Any]:
    """Return the `podman inspect` record of the one container of the directory's runs."""
    (container_name,) = list_run_containers(directory)
    completed_process = subprocess.run(
        ["podman", "inspect", container_name],
        check=True,
        capture_output=True,
        text=True,
    )
    inspections: list[dict[str, Any]] = json.loads(completed_process.stdout)
    (inspection,) = inspections
    return inspection


@contextlib.contextmanager
def perform_step_once_containers_exist(
    directory: Path, container_count: int, step: Callable[[], None]
) -> Iterator[None]:
    """Run a thread that performs the step once the directory's runs have created the containers.

    The thread stops polling when the with block ends.
    """
    block_ended = threading.Event()

    def poll_then_perform_step() -> None:
        while len(list_run_containers(directory)) < container_count:
            if block_ended.wait(0.05):
                return
        step()

    thread = threading.Thread(target=poll_then_perform_step, daemon=True)
    thread.start()
    try:
        yield
    finally:
        block_ended.set()
        thread.join()


@pytest.mark.parametrize(
    ("selinux", "expected_security_options"),
    [
        pytest.param(None, [], id="selinux-unset"),
        pytest.param("confined", [], id="selinux-confined"),
        pytest.param("disabled", ["label=disable"], id="selinux-disabled"),
    ],
)
def test_the_container_shows_its_name_labels_network_working_directory_and_create_command(
    project: Path,
    home: Path,
    capsys: pytest.CaptureFixture[str],
    selinux: str | None,
    expected_security_options: list[str],
) -> None:
    write_user_configuration(home, "podman", {"podman.selinux": selinux})
    write_workflow(project, "hard", SLEEP_OVERRIDES)
    inspections: list[dict[str, Any]] = []

    def inspect_container_then_interrupt() -> None:
        try:
            inspections.append(inspect_run_container(project))
        finally:
            os.kill(os.getpid(), signal.SIGINT)

    with perform_step_once_containers_exist(project, 1, inspect_container_then_interrupt):
        assert main(["run", "hard", "input"]) == 130
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "interrupted at wait · spent Ns\n"
    assert captured.err == ""
    (inspection,) = inspections
    target_directory = os.path.realpath(project)
    assert re.fullmatch(r"workgraph-[0-9a-f]{16}", inspection["Name"])
    assert inspection["Config"]["Labels"]["workgraph.directory"] == target_directory
    assert inspection["Config"]["Labels"]["workgraph.node-run"] == "wait#1"
    assert inspection["HostConfig"]["NetworkMode"] == "none"
    assert inspection["Config"]["WorkingDir"] == target_directory
    create_command = inspection["Config"]["CreateCommand"]
    assert {"--rm", "--init", "--userns=keep-id"} <= set(create_command)
    assert find_flag_value(create_command, "--pull") == "never"
    security_options = [
        value
        for flag, value in zip(create_command, create_command[1:], strict=False)
        if flag == "--security-opt"
    ]
    assert security_options == expected_security_options


def test_an_interrupt_removes_the_container(
    project: Path, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_user_configuration(home, "podman")
    write_workflow(project, "hard", SLEEP_OVERRIDES)
    with perform_step_once_containers_exist(
        project, 1, lambda: os.kill(os.getpid(), signal.SIGINT)
    ):
        assert main(["run", "hard", "input"]) == 130
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "interrupted at wait · spent Ns\n"
    assert captured.err == ""
    assert list_run_containers(project) == []
    assert list_home_directories(project) == []
    stop_event = read_project_journal()[-1]
    assert (stop_event["event"], stop_event["reason"], stop_event["node"]) == (
        "stop",
        "interrupted",
        "wait",
    )
    assert read_project_state()["stopped"] == "interrupted"


def test_an_interrupt_closes_the_listener_and_removes_the_hook_directory_of_a_node_run_with_hosts(
    project: Path,
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    podman_log = install_logging_podman_wrapper(tmp_path, monkeypatch)
    write_user_configuration(home, "podman", {"networks": {"web": {"hosts": ["example.com"]}}})
    write_workflow(
        project,
        "command_with_access",
        {"nodes.check.command": "sleep 60", "nodes.check.access": ["web"]},
    )
    listener_ports: list[int] = []
    # The check during the spawn shows that the interrupt is what removes the hook directory.
    hooks_directory_existed_during_spawn: list[bool] = []

    def connect_to_the_listener_then_interrupt() -> None:
        try:
            create_command = inspect_run_container(project)["Config"]["CreateCommand"]
            # The network value ends with the port of the listener.
            listener_port = int(find_flag_value(create_command, "--network").rpartition(",")[2])
            socket.create_connection(("127.0.0.1", listener_port), timeout=5).close()
            listener_ports.append(listener_port)
            hooks_directory_existed_during_spawn.append(
                find_logged_hooks_directory(podman_log).is_dir()
            )
        finally:
            os.kill(os.getpid(), signal.SIGINT)

    with perform_step_once_containers_exist(project, 1, connect_to_the_listener_then_interrupt):
        assert main(["run", "command_with_access", "input"]) == 130
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "interrupted at check · spent Ns\n"
    assert captured.err == ""
    (listener_port,) = listener_ports
    with pytest.raises(ConnectionRefusedError):
        socket.create_connection(("127.0.0.1", listener_port), timeout=5)
    assert hooks_directory_existed_during_spawn == [True]
    assert not find_logged_hooks_directory(podman_log).exists()


def test_an_interrupt_removes_the_container_of_every_fanned_out_node_run(
    project: Path, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_user_configuration(home, "podman")
    write_workflow(
        project, "sleeps", {"nodes.slow.command": "sleep 60", "nodes.slower.command": "sleep 60"}
    )
    with perform_step_once_containers_exist(
        project, 2, lambda: os.kill(os.getpid(), signal.SIGINT)
    ):
        assert main(["run", "sleeps", "input"]) == 130
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "interrupted at checks · spent Ns\n"
    assert captured.err == ""
    assert list_run_containers(project) == []
    assert list_home_directories(project) == []
    stop_event = read_project_journal()[-1]
    assert (stop_event["event"], stop_event["reason"], stop_event["node"]) == (
        "stop",
        "interrupted",
        "checks",
    )
    assert read_project_state()["stopped"] == "interrupted"


def test_an_interrupt_removes_the_container_of_an_agent_node_spawn(
    project: Path,
    home: Path,
    tmp_path: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    init_repository(project)
    write_user_configuration(
        home,
        "podman",
        {"mounts": set_up_agent_container_mounts("claude", tmp_path / "claude-home")},
    )
    write_workflow(project, "agents", {"defaults.access": AGENT_CONTAINER_ACCESS})
    # The fake harness sleeps 60 s, so the spawn runs until the interrupt.
    queue_responses(project, "SLEEP60")
    with perform_step_once_containers_exist(
        project, 1, lambda: os.kill(os.getpid(), signal.SIGINT)
    ):
        assert main(["run", "agents", "issue #9"]) == 130
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "interrupted at plan · spent Ns\n"
    assert captured.err == ""
    assert list_run_containers(project) == []
    assert list_home_directories(project) == []
    stop_event = read_project_journal()[-1]
    assert (stop_event["event"], stop_event["reason"], stop_event["node"]) == (
        "stop",
        "interrupted",
        "plan",
    )
    assert read_project_state()["stopped"] == "interrupted"


def test_the_removal_runs_podman_in_the_environment_of_the_podman_run_process(
    project: Path,
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    podman_path = shutil.which("podman")
    assert podman_path is not None
    original_path = os.environ["PATH"]
    workgraph_log = tmp_path / "workgraph.log"
    workgraph_wrapper_directory = tmp_path / "workgraph-wrapper"
    write_logging_podman_wrapper(workgraph_wrapper_directory, podman_path, workgraph_log)
    monkeypatch.setenv("PATH", f"{workgraph_wrapper_directory}{os.pathsep}{original_path}")
    entry_log = tmp_path / "entry.log"
    entry_wrapper_directory = tmp_path / "entry-wrapper"
    write_logging_podman_wrapper(entry_wrapper_directory, podman_path, entry_log)
    entry_path = f"{entry_wrapper_directory}{os.pathsep}{original_path}"
    write_user_configuration(
        home, "podman", {"variables": {"podman-path": {"set": {"PATH": entry_path}}}}
    )
    write_workflow(
        project,
        "hard",
        {
            "budget.time_hard": 3,
            "nodes.wait": {
                "command": "sleep 60",
                "access": ["podman-path"],
                "transitions": {"pass": "END", "fail": "END"},
            },
        },
    )

    assert main(["run", "hard", "input"]) == 2

    capsys.readouterr()
    podman_calls = workgraph_log.read_text().splitlines()
    assert any(podman_call.startswith("run ") for podman_call in podman_calls)
    assert re.fullmatch(r"rm -f -t0 workgraph-[0-9a-f]{16}", podman_calls[-1])
    assert not entry_log.exists()
    assert list_run_containers(project) == []


def test_the_hard_limit_removes_the_container(
    project: Path, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_user_configuration(home, "podman")
    write_workflow(project, "hard", {"budget.time_hard": 3, "nodes.wait.command": "sleep 60"})
    assert main(["run", "hard", "input"]) == 2
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "wait: failure\nfailure at wait · spent Ns\n"
    assert captured.err == "node 'wait': hard time limit of 3 s reached\n"
    assert list_run_containers(project) == []
    assert list_home_directories(project) == []
    state = read_project_state()
    assert (state["stopped"], state["reason"]) == (
        "failure",
        "node 'wait': hard time limit of 3 s reached",
    )


def test_podman_run_passes_the_sigint_at_the_hard_limit_to_the_container(
    project: Path, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_user_configuration(home, "podman")
    write_workflow(
        project,
        "hard",
        {
            "budget.time_hard": 3,
            "nodes.wait.command": "sh -c 'trap \"echo interrupted; exit 0\" INT; sleep 30 & wait'",
        },
    )
    assert main(["run", "hard", "input"]) == 2
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "wait: failure\nfailure at wait · spent Ns\n"
    assert captured.err == "node 'wait': hard time limit of 3 s reached\n"
    assert read_node_run_file("wait#1", "stdout") == "interrupted\n"
    assert list_run_containers(project) == []
    assert list_home_directories(project) == []
    stop_event = read_project_journal()[-1]
    assert (stop_event["event"], stop_event["reason"], stop_event["node"]) == (
        "stop",
        "failure",
        "wait",
    )
    assert stop_event["spent_time"] == AtLeastSeconds(3)

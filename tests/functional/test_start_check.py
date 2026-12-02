"""Tests of the start check of a podman run: the access of the agent, command, and script nodes."""

from collections.abc import Callable
from pathlib import Path

import pytest

from tests.helpers import (
    RUN_STATE_DIR,
    build_outcome_response,
    mask_durations,
    queue_responses,
    read_run_state_and_run_records_bytes,
    read_spawn_argv,
    write_user_configuration,
    write_workflow,
)
from workgraph.cli import main

pytestmark = pytest.mark.usefixtures("podman_image_store")

WORKFLOW_NAME = "command_with_access"
MountsBuilder = Callable[[Path], dict[str, object]]


# The pytest id of each case maps to the access list, the builder of the `[mounts]` table from an
# existing directory, and the message after `<workflow>: node 'check': `. In the message,
# `{sources}` is the existing directory.
START_CHECK_CASES: dict[str, tuple[list[str], MountsBuilder, str]] = {
    "source-is-missing": (
        ["cache"],
        lambda sources: {"cache": {"source": f"{sources}/missing", "mode": "ro"}},
        "mount 'cache': source {sources}/missing is missing",
    ),
}


@pytest.mark.parametrize(
    ("access", "build_mounts", "message"),
    START_CHECK_CASES.values(),
    ids=START_CHECK_CASES.keys(),
)
def test_a_start_check_message_refuses_the_run_and_keeps_the_ended_run_record(
    project: Path,
    home: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    access: list[str],
    build_mounts: MountsBuilder,
    message: str,
) -> None:
    sources = tmp_path / "sources"
    sources.mkdir()
    write_workflow(project, WORKFLOW_NAME, {"nodes.check.access": access})
    assert main(["run", WORKFLOW_NAME, "input"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: pass\nEND · spent Ns\n"
    assert captured.err == ""
    record_bytes = read_run_state_and_run_records_bytes()
    write_user_configuration(home, "podman", {"mounts": build_mounts(sources)})
    assert main(["run", WORKFLOW_NAME, "input"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == f"{WORKFLOW_NAME}: node 'check': {message.format(sources=sources)}\n"
    assert read_run_state_and_run_records_bytes() == record_bytes
    assert not (sources / "missing").exists()


AGENT_WORKFLOW_NAME = "agents"


def build_home_mount(sources: Path, destination: str, harness: str) -> dict[str, object]:
    """Build the table of a read-write home mount of the harness at the destination."""
    return {"source": str(sources), "mode": "rw", "destination": destination, "home": harness}


# The pytest id of each case maps to the access list, the builder of the `[mounts]` table, the
# configured executable of claude, and the message after `agents: node 'plan': `. In the message,
# `{home}` is the home directory of the user.
AGENT_START_CHECK_CASES: dict[str, tuple[list[str], MountsBuilder, str, str]] = {
    "missing-executable-after-tilde-expansion": (
        ["claude-home"],
        lambda sources: {"claude-home": build_home_mount(sources, "/srv/claude", "claude")},
        "~/no-such-claude",
        "harness claude executable {home}/no-such-claude is missing",
    ),
}


@pytest.mark.usefixtures("fake_claude")
@pytest.mark.parametrize(
    ("access", "build_mounts", "claude_executable", "message"),
    AGENT_START_CHECK_CASES.values(),
    ids=AGENT_START_CHECK_CASES.keys(),
)
def test_a_start_check_message_of_an_agent_node_refuses_the_run_and_keeps_the_ended_run_record(
    project: Path,
    home: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    access: list[str],
    build_mounts: MountsBuilder,
    claude_executable: str,
    message: str,
) -> None:
    sources = tmp_path / "sources"
    sources.mkdir()
    write_workflow(project, AGENT_WORKFLOW_NAME, {"defaults.access": access})
    queue_responses(project, build_outcome_response("done"))
    assert main(["run", AGENT_WORKFLOW_NAME, "input"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "plan: done\nEND · spent Ns\n"
    assert captured.err == ""
    record_bytes = read_run_state_and_run_records_bytes()
    spawns = read_spawn_argv(project)
    write_user_configuration(
        home,
        "podman_harnesses",
        {
            "mounts": build_mounts(sources),
            "harnesses.claude": claude_executable,
        },
    )
    assert main(["run", AGENT_WORKFLOW_NAME, "input"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == f"{AGENT_WORKFLOW_NAME}: node 'plan': {message.format(home=home)}\n"
    assert read_run_state_and_run_records_bytes() == record_bytes
    assert read_spawn_argv(project) == spawns


MISSING_COMMAND = "workgraph-no-such-cmd"


@pytest.mark.parametrize(
    ("access", "build_mounts", "message"),
    START_CHECK_CASES.values(),
    ids=START_CHECK_CASES.keys(),
)
def test_a_start_check_message_refuses_the_resume_and_keeps_the_stopped_run(
    project: Path,
    home: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    access: list[str],
    build_mounts: MountsBuilder,
    message: str,
) -> None:
    sources = tmp_path / "sources"
    sources.mkdir()
    write_workflow(
        project,
        WORKFLOW_NAME,
        {"nodes.check.command": MISSING_COMMAND, "nodes.check.access": access},
    )
    assert main(["run", WORKFLOW_NAME, "input"]) == 2
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: failure\nfailure at check · spent Ns\n"
    assert captured.err == (
        f"node 'check': spawn failure: [Errno 2] No such file or directory: '{MISSING_COMMAND}'\n"
    )
    record_bytes = read_run_state_and_run_records_bytes()
    write_user_configuration(home, "podman", {"mounts": build_mounts(sources)})
    assert main(["resume"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == f"{WORKFLOW_NAME}: node 'check': {message.format(sources=sources)}\n"
    assert read_run_state_and_run_records_bytes() == record_bytes
    assert not (sources / "missing").exists()


MISSING_IMAGE = "localhost/workgraph-no-such-image"


def test_a_missing_image_refuses_the_run(
    project: Path, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_user_configuration(home, "podman", {"podman.image": MISSING_IMAGE})
    write_workflow(project, WORKFLOW_NAME)
    assert main(["run", WORKFLOW_NAME, "input"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        f"image {MISSING_IMAGE} is not present; pull it with podman pull {MISSING_IMAGE}\n"
    )
    assert not (project / RUN_STATE_DIR).exists()


def test_run_without_podman_on_path_creates_no_workgraph_directory(
    project: Path,
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    empty_directory = tmp_path / "empty-path"
    empty_directory.mkdir()
    write_user_configuration(home, "podman")
    write_workflow(home, WORKFLOW_NAME)
    monkeypatch.setenv("PATH", str(empty_directory))
    assert main(["run", WORKFLOW_NAME, "input"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == 'sandboxing "podman" needs podman on PATH\n'
    assert not (project / ".workgraph").exists()


def test_resume_without_podman_on_path_refuses_the_resume(
    project: Path,
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    empty_directory = tmp_path / "empty-path"
    empty_directory.mkdir()
    write_workflow(project, WORKFLOW_NAME, {"nodes.check.command": MISSING_COMMAND})
    assert main(["run", WORKFLOW_NAME, "input"]) == 2
    capsys.readouterr()
    record_bytes = read_run_state_and_run_records_bytes()
    write_user_configuration(home, "podman")
    monkeypatch.setenv("PATH", str(empty_directory))
    assert main(["resume"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == 'sandboxing "podman" needs podman on PATH\n'
    assert read_run_state_and_run_records_bytes() == record_bytes

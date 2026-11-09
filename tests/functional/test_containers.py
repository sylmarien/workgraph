"""Tests of the container of a podman run: the mounts, the environment, and the files of a node run."""

import os
import sys
from pathlib import Path

import pytest

from tests.helpers import (
    build_outcome_response,
    find_event,
    mask_durations,
    queue_agent_responses,
    queue_responses,
    read_project_output,
    read_project_state,
    read_spawn_argv,
    write_script,
    write_user_configuration,
    write_workflow,
)
from workgraph.cli import main
from workgraph.run import RUN_DIR

pytestmark = pytest.mark.usefixtures("podman_image_store")

WORKFLOW_NAME = "contained"
# The destination does not exist on the host, so a command that runs there cannot reach a mount.
READ_ONLY_DESTINATION = "/workgraph-probe-ro"
READ_WRITE_DESTINATION = "/workgraph-probe-rw"
RUN_RECORD_DESTINATION = "/workgraph-run-record"
# The harness command runs `claude` only on the host (no `/run/.containerenv`) with the
# environment of workgraph (`WG_PROBE`).
HOST_ONLY_HARNESS_SCRIPT = (
    'test ! -e /run/.containerenv && test "$WG_PROBE" = secret && exec claude "$@"'
)
# One line per fact, so the stdout file of the script node run shows each of them.
PRINT_DELIVERY_SCRIPT = """\
import os
import sys
from pathlib import Path

print((Path(os.environ["WORKGRAPH_STORE"]) / "brief").read_text())
print(Path(os.environ["WORKGRAPH_HANDOFF"]).read_text())
print(sys.executable)
print(os.path.exists("/run/.containerenv"))
"""


def write_command_workflow(project: Path, command: str, access: list[str]) -> None:
    """Write a workflow of one command node `check` with the command and the access."""
    write_workflow(
        project,
        "command_with_access",
        {"nodes.check.command": command, "nodes.check.access": access},
        WORKFLOW_NAME,
    )


def build_mount(source: Path, mode: str, destination: str) -> dict[str, str]:
    """Build the table of one mount of the user configuration file."""
    return {"source": str(source), "mode": mode, "destination": destination}


def test_a_write_to_a_read_only_mount_fails_the_node_run(
    project: Path, home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    command = f"touch {READ_ONLY_DESTINATION}/probe"
    write_user_configuration(
        home,
        "podman",
        {"mounts": {"data": build_mount(source, "ro", READ_ONLY_DESTINATION)}},
    )
    write_command_workflow(project, command, ["data"])
    assert main(["run", WORKFLOW_NAME, "input"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: fail\nEND · spent Ns\n"
    assert captured.err == ""
    assert read_project_output("check#1", "stdout") == ""
    stderr_text = read_project_output("check#1", "stderr").removesuffix("\n")
    assert "Read-only file system" in stderr_text
    end_event = find_event(project, "check#1", "end")
    assert end_event["outcome"] == "fail"
    assert end_event["handoff"] == (
        f"{command}\n"
        "exit 1\n"
        f"{project / RUN_DIR / 'check#1.stdout'}\n"
        f"{project / RUN_DIR / 'check#1.stderr'}\n"
        "\n"
        "stderr:\n"
        f"{stderr_text}"
    )
    assert not (source / "probe").exists()


def test_a_write_to_a_read_write_mount_reaches_the_source(
    project: Path, home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    write_user_configuration(
        home,
        "podman",
        {"mounts": {"data": build_mount(source, "rw", READ_WRITE_DESTINATION)}},
    )
    write_command_workflow(project, f"touch {READ_WRITE_DESTINATION}/probe", ["data"])
    assert main(["run", WORKFLOW_NAME, "input"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: pass\nEND · spent Ns\n"
    assert captured.err == ""
    assert read_project_output("check#1", "stdout") == ""
    assert read_project_output("check#1", "stderr") == ""
    end_event = find_event(project, "check#1", "end")
    assert end_event["outcome"] == "pass"
    assert end_event["handoff"] is None
    assert (source / "probe").is_file()
    assert os.stat(source / "probe").st_uid == os.getuid()


def test_a_command_node_run_sees_only_home_path_and_the_image_variables(
    project: Path,
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("WG_PROBE", "secret")
    write_user_configuration(home, "podman")
    write_command_workflow(project, "env", [])
    assert main(["run", WORKFLOW_NAME, "input"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: pass\nEND · spent Ns\n"
    assert captured.err == ""
    assert read_project_output("check#1", "stderr") == ""
    container_environment = dict(
        line.split("=", 1) for line in read_project_output("check#1", "stdout").splitlines()
    )
    assert set(container_environment) == {"HOME", "PATH", "container", "HOSTNAME"}
    assert container_environment["HOME"] == os.environ["HOME"]
    assert container_environment["PATH"] == os.environ["PATH"]
    end_event = find_event(project, "check#1", "end")
    assert end_event["outcome"] == "pass"
    assert end_event["handoff"] is None


def test_a_script_node_run_reads_its_slot_and_handoff_with_the_interpreter_of_workgraph(
    project: Path,
    home: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_user_configuration(home, "podman")
    write_workflow(
        project,
        "store",
        {
            "nodes.check": {
                "script": "print_delivery",
                "read": ["brief"],
                "transitions": {"pass": "END", "fail": "END"},
            }
        },
    )
    write_script(project, "print_delivery", PRINT_DELIVERY_SCRIPT)
    queue_agent_responses(project, "designer", build_outcome_response("done", "Brief."))
    queue_agent_responses(project, "planner", build_outcome_response("done"))
    queue_agent_responses(project, "builder", build_outcome_response("done", "Built."))
    assert main(["run", "store", "issue #9"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == (
        "design: done\nplan: done\nbuild: done\ncheck: pass\nEND · spent Ns\n"
    )
    assert captured.err == ""
    assert read_project_output("check#1", "stderr") == ""
    assert read_project_output("check#1", "stdout") == f"Brief.\nBuilt.\n{sys.executable}\nTrue\n"
    end_event = find_event(project, "check#1", "end")
    assert end_event["outcome"] == "pass"
    assert end_event["handoff"] is None


def test_a_command_node_run_after_a_resume_reads_the_instruction(
    project: Path,
    home: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_user_configuration(home, "podman")
    write_workflow(
        project,
        "gated_reset",
        {
            # The `test` makes the command pass only in a container.
            "nodes.reset.command": "sh -c 'test -e /run/.containerenv && cat \"$WORKGRAPH_INSTRUCTION\"'",
            # The snapshot copies a file of the run record, which the container does not hold.
            "nodes.snapshot.command": "true",
        },
    )
    assert main(["run", "gated_reset", "issue #9"]) == 4
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == (
        "check: pass\napprove: parked\nparked at approve: Reset? · spent Ns\nNo review material.\n"
    )
    assert captured.err == ""
    queue_agent_responses(project, "designer", build_outcome_response("done"))
    assert main(["resume", "--decision", "accept", "--instruction", "I"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == (
        "approve: accept\nreset: pass\ndesign: done\nsnapshot: pass\nEND · spent Ns\n"
    )
    assert captured.err == ""
    assert read_project_output("reset#1", "stdout") == "I"
    assert read_project_output("reset#1", "stderr") == ""
    assert read_project_output("reset#1", "instruction") == "I"
    end_event = find_event(project, "reset#1", "end")
    assert end_event["outcome"] == "pass"
    assert end_event["handoff"] is None
    assert read_project_output("design#1", "prompt") == "issue #9\n\nInstruction from the human:\nI"


def test_a_command_node_run_without_access_sees_an_empty_target_directory(
    project: Path, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_user_configuration(home, "podman")
    write_command_workflow(project, "sh -c 'pwd; ls -A'", [])
    assert main(["run", WORKFLOW_NAME, "input"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: pass\nEND · spent Ns\n"
    assert captured.err == ""
    # The host target directory holds `.workgraph`, which the container must not show.
    assert read_project_output("check#1", "stdout") == f"{os.path.realpath(project)}\n"
    assert read_project_output("check#1", "stderr") == ""
    end_event = find_event(project, "check#1", "end")
    assert end_event["outcome"] == "pass"
    assert end_event["handoff"] is None


def test_a_mount_point_under_the_home_path_belongs_to_the_user_and_the_home_directory_is_deleted(
    project: Path, home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    write_user_configuration(
        home,
        "podman",
        {"mounts": {"probe": build_mount(source, "ro", "~/.config/workgraph-probe")}},
    )
    # Podman creates a missing parent of a mount point as root, so the user owning `~/.config` shows
    # that workgraph made it. The command has no shell, so the `sh` expands `~` with `HOME`.
    write_command_workflow(project, "sh -c 'stat -c %u ~/.config'", ["probe"])
    assert main(["run", WORKFLOW_NAME, "input"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: pass\nEND · spent Ns\n"
    assert captured.err == ""
    assert read_project_output("check#1", "stdout") == f"{os.getuid()}\n"
    assert read_project_output("check#1", "stderr") == ""
    end_event = find_event(project, "check#1", "end")
    assert end_event["outcome"] == "pass"
    assert end_event["handoff"] is None
    assert not (project / RUN_DIR / "check#1.home").exists()


def test_a_file_mount_under_the_home_path_shows_the_file(
    project: Path, home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "probe.txt"
    source.write_text("mounted text\n")
    write_user_configuration(
        home,
        "podman",
        {"mounts": {"probe": build_mount(source, "ro", "~/.config/probe.txt")}},
    )
    # The command has no shell, so the `sh` expands `~` with `HOME`.
    write_command_workflow(project, "sh -c 'cat ~/.config/probe.txt'", ["probe"])
    assert main(["run", WORKFLOW_NAME, "input"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: pass\nEND · spent Ns\n"
    assert captured.err == ""
    assert read_project_output("check#1", "stdout") == "mounted text\n"
    assert read_project_output("check#1", "stderr") == ""
    end_event = find_event(project, "check#1", "end")
    assert end_event["outcome"] == "pass"
    assert end_event["handoff"] is None
    assert not (project / RUN_DIR / "check#1.home").exists()


def test_a_mount_at_the_home_path_replaces_the_home_directory(
    project: Path, home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    # The run-record mount lets the command list the run record while the node run runs.
    (project / RUN_DIR).mkdir(parents=True)
    write_user_configuration(
        home,
        "podman",
        {
            "mounts": {
                "home": build_mount(source, "rw", "~"),
                "run-record": build_mount(project / RUN_DIR, "ro", RUN_RECORD_DESTINATION),
            }
        },
    )
    # The command has no shell, so the `sh` expands `~` with `HOME`.
    write_command_workflow(
        project, f"sh -c 'touch ~/probe; ls {RUN_RECORD_DESTINATION}'", ["home", "run-record"]
    )
    assert main(["run", WORKFLOW_NAME, "input"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: pass\nEND · spent Ns\n"
    assert captured.err == ""
    # The run record holds the output files of the node run, the journal, and the state, and no home directory.
    assert read_project_output("check#1", "stdout") == (
        "check#1.stderr\ncheck#1.stdout\njournal.jsonl\nstate.json\n"
    )
    assert read_project_output("check#1", "stderr") == ""
    end_event = find_event(project, "check#1", "end")
    assert end_event["outcome"] == "pass"
    assert end_event["handoff"] is None
    assert (source / "probe").is_file()
    assert os.stat(source / "probe").st_uid == os.getuid()
    assert not (project / RUN_DIR / "check#1.home").exists()


def test_a_mount_at_the_target_directory_replaces_the_tmpfs(
    project: Path, home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "marker.txt").write_text("marker\n")
    write_user_configuration(
        home,
        "podman",
        {"mounts": {"target": build_mount(source, "ro", os.path.realpath(project))}},
    )
    write_command_workflow(project, "ls", ["target"])
    assert main(["run", WORKFLOW_NAME, "input"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: pass\nEND · spent Ns\n"
    assert captured.err == ""
    # The host target directory holds only `.workgraph`, which `ls` hides.
    assert read_project_output("check#1", "stdout") == "marker.txt\n"
    assert read_project_output("check#1", "stderr") == ""
    end_event = find_event(project, "check#1", "end")
    assert end_event["outcome"] == "pass"
    assert end_event["handoff"] is None
    assert sorted(path.name for path in source.iterdir()) == ["marker.txt"]


def test_a_target_directory_at_the_home_path_gets_no_tmpfs(
    project: Path, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_user_configuration(home, "podman")
    write_command_workflow(home, "sh -c 'pwd; ls -A'", [])
    assert main(["--directory", str(home), "run", WORKFLOW_NAME, "input"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: pass\nEND · spent Ns\n"
    assert captured.err == ""
    # The host home path holds `.workgraph`, which the empty home directory of the node run hides.
    assert read_project_output("check#1", "stdout", home) == f"{os.path.realpath(home)}\n"
    assert read_project_output("check#1", "stderr", home) == ""
    end_event = find_event(home, "check#1", "end")
    assert end_event["outcome"] == "pass"
    assert end_event["handoff"] is None
    assert not (home / RUN_DIR / "check#1.home").exists()


def test_a_command_that_shlex_cannot_split_is_a_spawn_failure(
    project: Path, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_user_configuration(home, "podman")
    # The quote is never closed, so `shlex.split` cannot split the command.
    write_command_workflow(project, "sh -c 'x", [])
    assert main(["run", WORKFLOW_NAME, "input"]) == 2
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: failure\nfailure at check · spent Ns\n"
    message = "node 'check': spawn failure: No closing quotation"
    assert captured.err == f"{message}\n"
    end_event = find_event(project, "check#1", "end")
    assert end_event["failure"] == message
    assert end_event["target"] is None
    assert read_project_state()["stopped"] == "failure"
    assert not (project / RUN_DIR / "check#1.home").exists()


def test_an_agent_node_spawns_on_the_host(
    project: Path,
    home: Path,
    fake_claude: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("WG_PROBE", "secret")
    harness_command = ["sh", "-c", HOST_ONLY_HARNESS_SCRIPT, "sh"]
    write_user_configuration(home, "podman_harnesses", {"harnesses.claude": harness_command})
    write_workflow(
        project,
        "command_then_agent",
        # The `test -e` passes only inside a container, which creates `/run/.containerenv`.
        {"nodes.check.command": "sh -c 'test -e /run/.containerenv'"},
        WORKFLOW_NAME,
    )
    queue_responses(project, build_outcome_response("done"))
    assert main(["run", WORKFLOW_NAME, "input"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: pass\nplan: done\nEND · spent Ns\n"
    assert captured.err == ""
    assert read_project_output("check#1", "stdout") == ""
    assert read_project_output("check#1", "stderr") == ""
    check_end_event = find_event(project, "check#1", "end")
    assert check_end_event["outcome"] == "pass"
    assert check_end_event["target"] == "plan"
    assert check_end_event["handoff"] is None
    assert read_project_output("plan#1", "stderr") == ""
    plan_end_event = find_event(project, "plan#1", "end")
    assert plan_end_event["outcome"] == "done"
    assert plan_end_event["target"] == "END"
    assert plan_end_event["handoff"] is None
    assert len(read_spawn_argv(project)) == 1

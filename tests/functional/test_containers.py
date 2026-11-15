"""Tests of the container of a podman run: the mounts, the environment, and the files of a node run."""

import os
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.helpers import (
    build_outcome_response,
    commit_index,
    find_event,
    init_repository,
    mask_durations,
    queue_agent_responses,
    queue_responses,
    read_project_journal,
    read_project_output,
    read_project_state,
    read_spawn_argv,
    stage_paths,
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
MISSING_COMMAND = "workgraph-no-such-cmd"
# The commit succeeds only where the git directory is writable, and the touch fails where the
# working tree is read-only.
RUN_GIT_COMMIT_AND_TOUCH_COMMAND = (
    "sh -c 'git -c user.name=probe -c user.email=probe@example.com commit --allow-empty -m probe"
    " && touch README'"
)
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


def commit_readme(repository: Path) -> None:
    """Commit a tracked `README` in the repository."""
    (repository / "README").write_text("readme\n")
    stage_paths(repository, "README")
    commit_index(repository, "init")


def set_up_linked_worktree(project: Path, tmp_path: Path) -> None:
    """Make the project a linked worktree of a repository under tmp_path."""
    repository = tmp_path / "repository"
    repository.mkdir()
    init_repository(repository)
    commit_readme(repository)
    subprocess.run(["git", "worktree", "add", "-q", str(project)], check=True, cwd=repository)


def set_up_main_working_tree(project: Path, tmp_path: Path) -> None:
    """Make the project the main working tree of a repository."""
    init_repository(project)
    commit_readme(project)


@pytest.mark.parametrize(
    ("set_up_repository", "access"),
    [
        (set_up_linked_worktree, ["usr", "tree", "git"]),
        (set_up_main_working_tree, ["usr", "git", "tree"]),
    ],
    ids=["linked-worktree", "main-working-tree"],
)
def test_a_read_only_run_working_tree_and_a_read_write_run_git_directory_allow_a_commit_and_refuse_an_edit(
    project: Path,
    home: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    set_up_repository: Callable[[Path, Path], None],
    access: list[str],
) -> None:
    set_up_repository(project, tmp_path)
    readme_modification_time = os.stat(project / "README").st_mtime_ns
    # The image has no git, so the read-only `/usr` of the host gives the container its git.
    write_user_configuration(
        home,
        "podman",
        {
            "mounts": {
                "usr": {"source": "/usr", "mode": "ro"},
                "tree": {"source": "@tree", "mode": "ro"},
                "git": {"source": "@git", "mode": "rw"},
            }
        },
    )
    write_command_workflow(project, RUN_GIT_COMMIT_AND_TOUCH_COMMAND, access)
    assert main(["run", WORKFLOW_NAME, "input"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: fail\nEND · spent Ns\n"
    assert captured.err == ""
    # The commit prints its summary on stdout, and the touch fails on stderr.
    stdout_text = read_project_output("check#1", "stdout").removesuffix("\n")
    assert re.fullmatch(r"\[\S+ [0-9a-f]+\] probe", stdout_text)
    stderr_text = read_project_output("check#1", "stderr").removesuffix("\n")
    assert "Read-only file system" in stderr_text
    end_event = find_event(project, "check#1", "end")
    assert end_event["outcome"] == "fail"
    assert end_event["handoff"] == (
        f"{RUN_GIT_COMMIT_AND_TOUCH_COMMAND}\n"
        "exit 1\n"
        f"{project / RUN_DIR / 'check#1.stdout'}\n"
        f"{project / RUN_DIR / 'check#1.stderr'}\n"
        "\n"
        "stdout:\n"
        f"{stdout_text}\n"
        "\n"
        "stderr:\n"
        f"{stderr_text}"
    )
    last_commit_summary = subprocess.run(
        ["git", "log", "-1", "--format=%s"], check=True, cwd=project, capture_output=True, text=True
    )
    assert last_commit_summary.stdout == "probe\n"
    assert os.stat(project / "README").st_mtime_ns == readme_modification_time


def test_an_optional_run_working_tree_outside_a_git_working_tree_is_skipped_with_a_journal_event(
    project: Path,
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    frozen_clock: None,
) -> None:
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", os.path.realpath(tmp_path))
    write_user_configuration(
        home,
        "podman",
        {"mounts": {"tree": {"source": "@tree", "mode": "rw", "optional": True}}},
    )
    write_command_workflow(project, "sh -c 'pwd; ls -A'", ["tree"])
    assert main(["run", WORKFLOW_NAME, "input"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: pass\nEND · spent Ns\n"
    assert captured.err == ""
    # The container gets no run working tree, so it holds the empty tmpfs at the target directory.
    assert read_project_output("check#1", "stdout") == f"{os.path.realpath(project)}\n"
    assert read_project_output("check#1", "stderr") == ""
    end_event = find_event(project, "check#1", "end")
    assert end_event["outcome"] == "pass"
    assert end_event["handoff"] is None
    journal = read_project_journal(project)
    assert [event["event"] for event in journal[:3]] == ["run", "mount_skipped", "start"]
    assert [event["event"] for event in journal].count("mount_skipped") == 1
    skipped_event = journal[1]
    assert set(skipped_event) == {"event", "time", "mount", "source"}
    assert skipped_event["mount"] == "tree"
    assert skipped_event["source"] == "@tree"
    assert main(["show-journal"]) == 0
    assert mask_durations(capsys.readouterr().out) == (
        '2026-08-31T12:02:00+02:00  run: contained "input"\n'
        "2026-08-31T12:02:00+02:00  mount 'tree' skipped: @tree is missing\n"
        "2026-08-31T12:02:00+02:00  check#1: started\n"
        "2026-08-31T12:02:00+02:00  check#1: pass → END  Ns\n"
        "2026-08-31T12:02:00+02:00  END · spent Ns\n"
    )


def test_an_optional_mount_with_a_missing_source_is_skipped_once_for_two_command_nodes(
    project: Path,
    home: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    frozen_clock: None,
) -> None:
    missing_source = tmp_path / "missing"
    write_user_configuration(
        home,
        "podman",
        {
            "mounts": {
                "absent": {
                    **build_mount(missing_source, "ro", READ_ONLY_DESTINATION),
                    "optional": True,
                }
            }
        },
    )
    write_workflow(
        project,
        "chain",
        {
            "nodes.first.command": "true",
            "nodes.first.access": ["absent"],
            "nodes.second.command": "true",
            "nodes.second.access": ["absent"],
        },
        WORKFLOW_NAME,
    )
    assert main(["run", WORKFLOW_NAME, "input"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "first: pass\nsecond: pass\nEND · spent Ns\n"
    assert captured.err == ""
    assert find_event(project, "first#1", "end")["outcome"] == "pass"
    assert find_event(project, "second#1", "end")["outcome"] == "pass"
    skipped_events = [
        event for event in read_project_journal(project) if event["event"] == "mount_skipped"
    ]
    assert len(skipped_events) == 1
    assert set(skipped_events[0]) == {"event", "time", "mount", "source"}
    assert skipped_events[0]["mount"] == "absent"
    assert skipped_events[0]["source"] == str(missing_source)
    assert main(["show-journal"]) == 0
    assert mask_durations(capsys.readouterr().out) == (
        '2026-08-31T12:02:00+02:00  run: contained "input"\n'
        f"2026-08-31T12:02:00+02:00  mount 'absent' skipped: {missing_source} is missing\n"
        "2026-08-31T12:02:00+02:00  first#1: started\n"
        "2026-08-31T12:02:00+02:00  first#1: pass → second  Ns\n"
        "2026-08-31T12:02:00+02:00  second#1: started\n"
        "2026-08-31T12:02:00+02:00  second#1: pass → END  Ns\n"
        "2026-08-31T12:02:00+02:00  END · spent Ns\n"
    )


def test_a_resume_writes_the_mount_skipped_event_after_its_resume_event(
    project: Path, home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    missing_source = tmp_path / "missing"
    write_command_workflow(project, MISSING_COMMAND, ["absent"])
    assert main(["run", WORKFLOW_NAME, "input"]) == 2
    capsys.readouterr()
    write_command_workflow(project, "true", ["absent"])
    write_user_configuration(
        home,
        "podman",
        {
            "mounts": {
                "absent": {
                    **build_mount(missing_source, "ro", READ_ONLY_DESTINATION),
                    "optional": True,
                }
            }
        },
    )
    assert main(["resume"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: pass\nEND · spent Ns\n"
    assert captured.err == ""
    assert find_event(project, "check#2", "end")["outcome"] == "pass"
    journal = read_project_journal(project)
    event_names = [event["event"] for event in journal]
    assert event_names.count("mount_skipped") == 1
    skipped_event = journal[event_names.index("resume") + 1]
    assert set(skipped_event) == {"event", "time", "mount", "source"}
    assert skipped_event["event"] == "mount_skipped"
    assert skipped_event["mount"] == "absent"
    assert skipped_event["source"] == str(missing_source)


def test_nested_mounts_of_the_run_working_tree_leave_no_host_path_of_another_uid(
    project: Path, home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    set_up_main_working_tree(project, tmp_path)
    (project / "sub").mkdir()
    sub_source = tmp_path / "sub-source"
    sub_source.mkdir()
    real_project = os.path.realpath(project)
    write_user_configuration(
        home,
        "podman",
        {
            "mounts": {
                "tree": {"source": "@tree", "mode": "rw"},
                "git": {"source": "@git", "mode": "ro"},
                "sub": build_mount(sub_source, "ro", os.path.join(real_project, "sub")),
            }
        },
    )
    write_command_workflow(project, "true", ["tree", "git", "sub"])
    assert main(["run", WORKFLOW_NAME, "input"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: pass\nEND · spent Ns\n"
    assert captured.err == ""
    assert find_event(project, "check#1", "end")["outcome"] == "pass"
    # A mount point that podman creates on the host gets a subordinate uid.
    foreign_paths = subprocess.run(
        ["find", real_project, "!", "-uid", str(os.getuid())], capture_output=True, text=True
    )
    assert foreign_paths.returncode == 0
    assert foreign_paths.stdout == ""


def test_a_command_node_run_receives_the_mounts_of_nested_groups(
    project: Path, home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    notes_source = tmp_path / "notes"
    notes_source.mkdir()
    (notes_source / "notes.txt").write_text("from the notes mount\n")
    cache_source = tmp_path / "cache"
    cache_source.mkdir()
    (cache_source / "cache.txt").write_text("from the cache mount\n")
    write_user_configuration(
        home,
        "podman",
        {
            "mounts": {
                "notes": build_mount(notes_source, "ro", "/srv/notes"),
                "cache": build_mount(cache_source, "ro", "/srv/cache"),
            },
            "groups": {"inner": ["cache"], "base": ["notes", "inner"]},
        },
    )
    write_command_workflow(project, "cat /srv/notes/notes.txt /srv/cache/cache.txt", ["base"])
    assert main(["run", WORKFLOW_NAME, "input"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: pass\nEND · spent Ns\n"
    assert captured.err == ""
    assert read_project_output("check#1", "stdout") == (
        "from the notes mount\nfrom the cache mount\n"
    )
    assert read_project_output("check#1", "stderr") == ""
    end_event = find_event(project, "check#1", "end")
    assert end_event["outcome"] == "pass"
    assert end_event["handoff"] is None


def test_a_mount_reached_twice_through_groups_mounts_once(
    project: Path, home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sources = {name: tmp_path / name for name in ("one", "two")}
    for source in sources.values():
        source.mkdir()
    write_user_configuration(
        home,
        "podman",
        {
            "mounts": {
                name: build_mount(source, "ro", f"/workgraph-probe-{name}")
                for name, source in sources.items()
            },
            "groups": {"pair": ["one", "two"], "second": ["two"]},
        },
    )
    write_command_workflow(project, "true", ["pair", "second", "one"])
    assert main(["run", WORKFLOW_NAME, "input"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: pass\nEND · spent Ns\n"
    assert captured.err == ""
    assert read_project_output("check#1", "stdout") == ""
    assert read_project_output("check#1", "stderr") == ""
    end_event = find_event(project, "check#1", "end")
    assert end_event["outcome"] == "pass"
    assert end_event["handoff"] is None
    assert "mount_skipped" not in [event["event"] for event in read_project_journal(project)]


def test_an_optional_mount_reached_through_two_groups_is_skipped_once(
    project: Path, home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    missing_source = tmp_path / "missing"
    write_user_configuration(
        home,
        "podman",
        {
            "mounts": {
                "spare": {
                    **build_mount(missing_source, "ro", READ_ONLY_DESTINATION),
                    "optional": True,
                }
            },
            "groups": {"first": ["spare"], "second": ["spare"]},
        },
    )
    write_command_workflow(project, "true", ["first", "second"])
    assert main(["run", WORKFLOW_NAME, "input"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: pass\nEND · spent Ns\n"
    assert captured.err == ""
    assert read_project_output("check#1", "stdout") == ""
    assert read_project_output("check#1", "stderr") == ""
    end_event = find_event(project, "check#1", "end")
    assert end_event["outcome"] == "pass"
    assert end_event["handoff"] is None
    skipped_events = [
        event for event in read_project_journal(project) if event["event"] == "mount_skipped"
    ]
    assert len(skipped_events) == 1
    assert set(skipped_events[0]) == {"event", "time", "mount", "source"}
    assert skipped_events[0]["mount"] == "spare"
    assert skipped_events[0]["source"] == str(missing_source)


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

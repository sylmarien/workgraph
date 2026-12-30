"""Tests of the sandboxing functions whose cases start a podman container."""

import json
import os
import secrets
import shlex
import socket
import stat
import subprocess
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import NamedTuple

import pytest

from tests.util.git_repositories import commit_index, init_repository
from tests.util.harness_output import find_flag_value
from tests.util.paths import RUN_STATE_DIR
from tests.util.podman import (
    PODMAN_IMAGE,
    READ_WRITE_DESTINATION,
    VARIABLE_ENTRY_WITH_A_LITERAL_AND_A_RENAMED_HOST_VARIABLE,
    inspect_run_container,
    install_failing_podman,
    install_podman_that_records_its_process_group,
    is_container_running,
    list_run_containers,
    parse_environment,
    set_default_seccomp_profile,
    start_labelled_container,
)
from tests.util.processes import write_logging_wrapper
from tests.util.workflow_files import write_and_load_workflow, write_user_configuration
from workgraph.sandboxing.sandboxing import (
    SandboxingError,
    build_podman_argv,
    build_prepared_mounts,
    create_env_file,
    create_home_directory,
    create_seccomp_profile_file,
    is_proc_unmasked,
    list_container_mounts,
    list_entry_variables,
    list_home_variables,
    merge_network_rules,
    remove_container,
    remove_leftover_containers,
    run_start_check,
)
from workgraph.user_configuration import UserConfiguration, load_user_configuration

WORKFLOW_NAME = "contained"
NESTED_PODMAN_DIRECTORY = Path(__file__).parents[4] / "docs" / "nested-podman"

pytestmark = pytest.mark.usefixtures("remove_project_containers")


def test_remove_leftover_containers_returns_no_container_without_a_container_of_the_directory(
    project: Path,
) -> None:
    assert remove_leftover_containers(os.path.realpath(project)) == []


def test_remove_leftover_containers_removes_the_containers_of_the_directory_and_no_other(
    project: Path,
) -> None:
    node_run_container_name = start_labelled_container(
        os.path.realpath(project), node_run_name="check#1"
    )
    unlabelled_node_run_container_name = start_labelled_container(os.path.realpath(project))
    other_directory_container_name = start_labelled_container(f"{os.path.realpath(project)}-other")

    removed_containers = remove_leftover_containers(os.path.realpath(project))

    assert sorted(removed_containers) == sorted(
        [(node_run_container_name, "check#1"), (unlabelled_node_run_container_name, None)]
    )
    for removed_container_name in (node_run_container_name, unlabelled_node_run_container_name):
        container_exists = subprocess.run(["podman", "container", "exists", removed_container_name])
        assert container_exists.returncode == 1
    assert is_container_running(other_directory_container_name)


def test_remove_leftover_containers_fails_when_podman_ps_fails(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    container_name = start_labelled_container(os.path.realpath(project))
    install_failing_podman(tmp_path, monkeypatch, "ps")

    with pytest.raises(SandboxingError) as raised:
        remove_leftover_containers(os.path.realpath(project))

    assert str(raised.value) == "cannot list leftover containers: podman ps exited with code 125"
    assert is_container_running(container_name)


def test_remove_leftover_containers_fails_at_the_first_podman_rm_that_fails(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    container_names = [
        start_labelled_container(os.path.realpath(project)),
        start_labelled_container(os.path.realpath(project)),
    ]
    install_failing_podman(tmp_path, monkeypatch, "rm")

    with pytest.raises(SandboxingError) as raised:
        remove_leftover_containers(os.path.realpath(project))

    assert str(raised.value) in {
        f"cannot remove leftover container {container_name}: podman rm exited with code 125"
        for container_name in container_names
    }
    assert all(is_container_running(container_name) for container_name in container_names)


def test_remove_container_runs_podman_outside_the_process_group_of_workgraph(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    container_name = start_labelled_container(os.path.realpath(project))
    process_group_file = install_podman_that_records_its_process_group(tmp_path, monkeypatch, "rm")

    remove_container(container_name, None)

    assert int(process_group_file.read_text()) != os.getpgrp()
    container_exists = subprocess.run(["podman", "container", "exists", container_name])
    assert container_exists.returncode == 1


def test_remove_container_ignores_a_failed_podman_rm_of_a_name_that_no_container_has(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_failing_podman(tmp_path, monkeypatch, "rm")

    remove_container(f"absent-{secrets.token_hex(8)}", None)


def test_remove_container_ignores_an_environment_without_podman_on_path(
    project: Path, tmp_path: Path
) -> None:
    container_name = start_labelled_container(os.path.realpath(project))
    empty_directory = tmp_path / "empty"
    empty_directory.mkdir()

    remove_container(container_name, {**os.environ, "PATH": str(empty_directory)})

    assert is_container_running(container_name)


def test_remove_container_runs_podman_in_the_given_environment(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    container_name = start_labelled_container(os.path.realpath(project))
    environment_podman_log = tmp_path / "environment-podman.log"
    environment_podman_directory = tmp_path / "environment-podman"
    write_logging_wrapper(environment_podman_directory, "podman", environment_podman_log)
    process_podman_log = tmp_path / "process-podman.log"
    process_podman_directory = tmp_path / "process-podman"
    write_logging_wrapper(process_podman_directory, "podman", process_podman_log)
    environment = {
        **os.environ,
        "PATH": f"{environment_podman_directory}{os.pathsep}{os.environ['PATH']}",
    }
    monkeypatch.setenv("PATH", f"{process_podman_directory}{os.pathsep}{os.environ['PATH']}")

    remove_container(container_name, environment)

    assert environment_podman_log.read_text() == f"rm -f -t0 {container_name}\n"
    assert not process_podman_log.exists()


class ContainerCommand(NamedTuple):
    """The podman run command of one command node run, its environment, and its descriptors."""

    argv: list[str]
    env: dict[str, str]
    pass_fds: tuple[int, ...]


def build_container_command(
    user_configuration: UserConfiguration,
    access: list[str],
    command: str,
    target_directory: Path,
    run_state_directory: Path,
) -> ContainerCommand:
    """Build the container of the command node run `check#1` with the calls that a podman run makes."""
    workflow = write_and_load_workflow(
        target_directory,
        "command_with_access",
        {"nodes.check.command": command, "nodes.check.access": access},
        WORKFLOW_NAME,
    )
    real_target_directory = os.path.realpath(target_directory)
    start_check_result = run_start_check(
        WORKFLOW_NAME,
        workflow,
        user_configuration,
        real_target_directory,
        str(run_state_directory),
    )
    checked_configuration = replace(
        user_configuration,
        mounts=start_check_result.resolved_mounts,
        resolved_variables=start_check_result.resolved_variables,
    )
    build_prepared_mounts(checked_configuration.mounts)
    run_state_directory.mkdir(parents=True, exist_ok=True)
    env = {
        name: value
        for name, value in os.environ.items()
        if name not in {"WORKGRAPH_STORE", "WORKGRAPH_HANDOFF", "WORKGRAPH_INSTRUCTION"}
    }
    home_directory = run_state_directory / "check#1.home"
    container_mounts = list_container_mounts(
        checked_configuration, access, env, None, [], real_target_directory, home_directory
    )
    home_variables = list_home_variables(checked_configuration, access)
    entry_variables = list_entry_variables(checked_configuration, access)
    network_rule = merge_network_rules(checked_configuration, access)
    create_home_directory(home_directory, container_mounts)
    env_file_descriptor = create_env_file(entry_variables)
    unmask_proc = is_proc_unmasked(checked_configuration, access)
    seccomp_profile_descriptor = create_seccomp_profile_file(start_check_result.seccomp_profile)
    podman_argv = build_podman_argv(
        f"workgraph-{secrets.token_hex(8)}",
        "check#1",
        checked_configuration,
        real_target_directory,
        container_mounts,
        env,
        home_variables,
        shlex.split(command),
        interactive=False,
        network_rule=network_rule,
        proxy_port=None,
        proxy_variables={},
        harness_variables={},
        entry_variables=entry_variables,
        env_file_descriptor=env_file_descriptor,
        unmask_proc=unmask_proc,
        hooks_directory=None,
        pinned_addresses={},
        seccomp_profile_descriptor=seccomp_profile_descriptor,
    )
    pass_fds = (
        seccomp_profile_descriptor,
        *([] if env_file_descriptor is None else [env_file_descriptor]),
    )
    return ContainerCommand(podman_argv, {**env, **home_variables}, pass_fds)


def start_podman_run_process(
    container_command: ContainerCommand, output: int
) -> subprocess.Popen[str]:
    """Start the podman run process of the container command and close its descriptors here."""
    try:
        return subprocess.Popen(
            container_command.argv,
            env=container_command.env,
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=output,
            text=True,
            pass_fds=container_command.pass_fds,
        )
    finally:
        for descriptor in container_command.pass_fds:
            os.close(descriptor)


def run_command_in_container(
    user_configuration: UserConfiguration,
    access: list[str],
    command: str,
    target_directory: Path,
    run_state_directory: Path,
) -> subprocess.CompletedProcess[str]:
    """Run the command in the container of build_container_command and return the finished process."""
    container_command = build_container_command(
        user_configuration, access, command, target_directory, run_state_directory
    )
    podman_run_process = start_podman_run_process(container_command, subprocess.PIPE)
    stdout, stderr = podman_run_process.communicate()
    return subprocess.CompletedProcess(
        podman_run_process.args, podman_run_process.returncode, stdout, stderr
    )


def test_a_write_to_a_read_write_mount_reaches_the_source(
    project: Path, home: Path, tmp_path: Path
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    write_user_configuration(
        home,
        "podman",
        {
            "mounts": {
                "data": {"source": str(source), "mode": "rw", "destination": READ_WRITE_DESTINATION}
            }
        },
    )

    completed_process = run_command_in_container(
        load_user_configuration(project),
        ["data"],
        f"touch {READ_WRITE_DESTINATION}/probe",
        project,
        project / RUN_STATE_DIR,
    )

    assert completed_process.returncode == 0
    assert completed_process.stdout == ""
    assert completed_process.stderr == ""
    assert (source / "probe").is_file()
    assert os.stat(source / "probe").st_uid == os.getuid()


def test_a_mount_whose_source_and_destination_hold_a_comma_and_a_double_quote_gives_the_node_run_its_files(
    project: Path, home: Path, tmp_path: Path
) -> None:
    source = tmp_path / 'q"uo,te'
    source.mkdir()
    (source / "file").write_text("probe")
    write_user_configuration(
        home,
        "podman",
        {"mounts": {"data": {"source": str(source), "mode": "ro", "destination": '/pro,be"x'}}},
    )

    completed_process = run_command_in_container(
        load_user_configuration(project),
        ["data"],
        "cat '/pro,be\"x/file'",
        project,
        project / RUN_STATE_DIR,
    )

    assert completed_process.returncode == 0
    assert completed_process.stdout == "probe"
    assert completed_process.stderr == ""


def test_nested_mounts_of_the_run_working_tree_leave_no_host_path_of_another_uid(
    project: Path, home: Path, tmp_path: Path
) -> None:
    init_repository(project)
    commit_index(project, "init")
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
                "sub": {
                    "source": str(sub_source),
                    "mode": "ro",
                    "destination": os.path.join(real_project, "sub"),
                },
            }
        },
    )

    completed_process = run_command_in_container(
        load_user_configuration(project),
        ["tree", "git", "sub"],
        "true",
        project,
        project / RUN_STATE_DIR,
    )

    assert completed_process.returncode == 0
    assert completed_process.stdout == ""
    assert completed_process.stderr == ""
    # A mount point that podman creates on the host gets a subordinate uid.
    foreign_paths = subprocess.run(
        ["find", real_project, "!", "-uid", str(os.getuid())], capture_output=True, text=True
    )
    assert foreign_paths.returncode == 0
    assert foreign_paths.stdout == ""


def test_a_command_node_run_receives_the_mounts_of_nested_groups(
    project: Path, home: Path, tmp_path: Path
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
                "notes": {"source": str(notes_source), "mode": "ro", "destination": "/srv/notes"},
                "cache": {"source": str(cache_source), "mode": "ro", "destination": "/srv/cache"},
            },
            "groups": {"inner": ["cache"], "base": ["notes", "inner"]},
        },
    )

    completed_process = run_command_in_container(
        load_user_configuration(project),
        ["base"],
        "cat /srv/notes/notes.txt /srv/cache/cache.txt",
        project,
        project / RUN_STATE_DIR,
    )

    assert completed_process.returncode == 0
    assert completed_process.stdout == "from the notes mount\nfrom the cache mount\n"
    assert completed_process.stderr == ""


def set_up_prepared_claude_home(source: Path) -> dict[str, object]:
    """Fill the source with the entries of a Claude home and return a prepared mount that excludes its configuration."""
    for directory_name in ("hooks", "skills", "plugins", "projects"):
        (source / directory_name).mkdir(parents=True)
    for file_name in ("CLAUDE.md", "settings.json", ".credentials.json"):
        (source / file_name).write_text(file_name)
    return {
        "source": str(source),
        "mode": "rw",
        "home": "claude",
        "exclude": ["CLAUDE.md", "settings.json", "hooks", "skills", "plugins"],
    }


def test_a_prepared_home_mount_shows_the_entries_that_exclude_leaves_and_a_write_to_a_bound_entry_reaches_the_source(
    project: Path, home: Path, tmp_path: Path
) -> None:
    source = tmp_path / "claude-home"
    prepared_mount = {
        **set_up_prepared_claude_home(source),
        "destination": READ_WRITE_DESTINATION,
    }
    write_user_configuration(home, "podman", {"mounts": {"claude-home": prepared_mount}})

    # The command has no shell, so the `sh` runs the two commands.
    completed_process = run_command_in_container(
        load_user_configuration(project),
        ["claude-home"],
        f"sh -c 'ls -A {READ_WRITE_DESTINATION}; touch {READ_WRITE_DESTINATION}/projects/probe'",
        project,
        project / RUN_STATE_DIR,
    )

    assert completed_process.returncode == 0
    assert completed_process.stdout == ".credentials.json\nprojects\n"
    assert completed_process.stderr == ""
    assert (source / "projects" / "probe").is_file()


def test_a_top_level_write_to_a_prepared_mount_stays_in_the_prepared_directory(
    project: Path, home: Path, tmp_path: Path
) -> None:
    source = tmp_path / "claude-home"
    prepared_mount = {
        **set_up_prepared_claude_home(source),
        "destination": READ_WRITE_DESTINATION,
    }
    write_user_configuration(home, "podman", {"mounts": {"claude-home": prepared_mount}})

    completed_process = run_command_in_container(
        load_user_configuration(project),
        ["claude-home"],
        f"touch {READ_WRITE_DESTINATION}/top-level-probe",
        project,
        project / RUN_STATE_DIR,
    )

    assert completed_process.returncode == 0
    assert completed_process.stdout == ""
    assert completed_process.stderr == ""
    assert (project / RUN_STATE_DIR / "mounts" / "claude-home" / "top-level-probe").is_file()
    assert not (source / "top-level-probe").exists()


def test_an_excluded_path_inside_a_directory_is_absent_and_its_siblings_are_bound(
    project: Path, home: Path, tmp_path: Path
) -> None:
    source = tmp_path / "claude-home"
    prepared_mount = {
        **set_up_prepared_claude_home(source),
        "destination": READ_WRITE_DESTINATION,
        "exclude": ["projects/secret"],
    }
    (source / "projects" / "other").mkdir()
    (source / "projects" / "secret").mkdir()
    write_user_configuration(home, "podman", {"mounts": {"claude-home": prepared_mount}})

    completed_process = run_command_in_container(
        load_user_configuration(project),
        ["claude-home"],
        f"sh -c 'ls -A {READ_WRITE_DESTINATION}/projects;"
        f" touch {READ_WRITE_DESTINATION}/projects/other/probe'",
        project,
        project / RUN_STATE_DIR,
    )

    assert completed_process.returncode == 0
    assert completed_process.stdout == "other\n"
    assert completed_process.stderr == ""
    assert (source / "projects" / "other" / "probe").is_file()
    assert (source / "projects" / "secret").is_dir()


def test_a_copied_entry_keeps_its_execute_bit_and_a_write_to_it_leaves_the_source_unchanged(
    project: Path, home: Path, tmp_path: Path
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    tool = source / "tool"
    tool.write_text("#!/bin/sh\necho from-tool\n")
    tool.chmod(0o755)
    write_user_configuration(
        home,
        "podman",
        {
            "mounts": {
                "data": {
                    "source": str(source),
                    "mode": "rw",
                    "destination": READ_WRITE_DESTINATION,
                    "include": [{"pattern": "tool", "copy": True}],
                }
            }
        },
    )

    completed_process = run_command_in_container(
        load_user_configuration(project),
        ["data"],
        f"sh -c '{READ_WRITE_DESTINATION}/tool; echo changed > {READ_WRITE_DESTINATION}/tool'",
        project,
        project / RUN_STATE_DIR,
    )

    assert completed_process.returncode == 0
    assert completed_process.stdout == "from-tool\n"
    assert completed_process.stderr == ""
    assert tool.read_text() == "#!/bin/sh\necho from-tool\n"
    assert stat.S_IMODE(tool.stat().st_mode) == 0o755


def test_copy_alone_copies_every_entry_of_a_directory_source(
    project: Path, home: Path, tmp_path: Path
) -> None:
    source = tmp_path / "source"
    (source / "sub").mkdir(parents=True)
    (source / "a.txt").write_text("a content")
    (source / ".hidden").write_text("hidden content")
    (source / "sub" / "file.txt").write_text("sub content")
    write_user_configuration(
        home,
        "podman",
        {
            "mounts": {
                "data": {
                    "source": str(source),
                    "mode": "rw",
                    "destination": READ_WRITE_DESTINATION,
                    "copy": True,
                }
            }
        },
    )

    completed_process = run_command_in_container(
        load_user_configuration(project),
        ["data"],
        f"sh -c 'ls -A {READ_WRITE_DESTINATION}; echo changed > {READ_WRITE_DESTINATION}/a.txt'",
        project,
        project / RUN_STATE_DIR,
    )

    assert completed_process.returncode == 0
    assert completed_process.stdout == ".hidden\na.txt\nsub\n"
    assert completed_process.stderr == ""
    assert (source / "a.txt").read_text() == "a content"
    assert (source / ".hidden").read_text() == "hidden content"
    assert (source / "sub" / "file.txt").read_text() == "sub content"


def test_copy_on_a_file_source_copies_the_file_to_the_destination(
    project: Path, home: Path, tmp_path: Path
) -> None:
    source = tmp_path / "source.txt"
    source.write_text("file content\n")
    write_user_configuration(
        home,
        "podman",
        {
            "mounts": {
                "data": {
                    "source": str(source),
                    "mode": "rw",
                    "destination": READ_WRITE_DESTINATION,
                    "copy": True,
                }
            }
        },
    )

    completed_process = run_command_in_container(
        load_user_configuration(project),
        ["data"],
        f"sh -c 'cat {READ_WRITE_DESTINATION}; echo changed > {READ_WRITE_DESTINATION}'",
        project,
        project / RUN_STATE_DIR,
    )

    assert completed_process.returncode == 0
    assert completed_process.stdout == "file content\n"
    assert completed_process.stderr == ""
    assert source.read_text() == "file content\n"


def test_a_mount_at_the_destination_of_a_bound_entry_replaces_the_entry(
    project: Path, home: Path, tmp_path: Path
) -> None:
    source = tmp_path / "claude-home"
    prepared_mount = {
        **set_up_prepared_claude_home(source),
        "destination": READ_WRITE_DESTINATION,
    }
    (source / "projects" / "own.txt").write_text("own content")
    other_source = tmp_path / "other-source"
    other_source.mkdir()
    (other_source / "marker").write_text("from-other\n")
    entry_destination = f"{READ_WRITE_DESTINATION}/projects"
    write_user_configuration(
        home,
        "podman",
        {
            "mounts": {
                "claude-home": prepared_mount,
                "other": {
                    "source": str(other_source),
                    "mode": "ro",
                    "destination": entry_destination,
                },
            }
        },
    )

    completed_process = run_command_in_container(
        load_user_configuration(project),
        ["claude-home", "other"],
        f"sh -c 'cat {entry_destination}/marker; ls -A {entry_destination}'",
        project,
        project / RUN_STATE_DIR,
    )

    assert completed_process.returncode == 0
    assert completed_process.stdout == "from-other\nmarker\n"
    assert completed_process.stderr == ""
    assert (source / "projects" / "own.txt").read_text() == "own content"
    assert sorted(path.name for path in other_source.iterdir()) == ["marker"]


def load_guarded_tree_configuration(
    project: Path, home: Path, readonly: list[str], other_mounts: dict[str, object] | None = None
) -> UserConfiguration:
    """Make the project a git repository and load the mount `guarded` of the run working tree.

    `guarded` is read-write with the read-only paths of readonly, and other_mounts follow it.
    """
    init_repository(project)
    write_user_configuration(
        home,
        "podman",
        {
            "mounts": {
                "guarded": {"source": "@tree", "mode": "rw", "readonly": readonly},
                **(other_mounts or {}),
            }
        },
    )
    return load_user_configuration(project)


def test_a_read_only_path_shows_its_entries_and_refuses_a_creation_a_change_a_removal_and_a_rename_inside_it(  # noqa: E501
    project: Path, home: Path
) -> None:
    (project / ".workgraph").mkdir()
    (project / ".workgraph" / "kept.txt").write_text("kept")

    completed_process = run_command_in_container(
        load_guarded_tree_configuration(project, home, [".workgraph"]),
        ["guarded"],
        "sh -c 'cat .workgraph/kept.txt; echo; touch .workgraph/probe;"
        " echo changed >> .workgraph/kept.txt; rm .workgraph/kept.txt;"
        " mv .workgraph/kept.txt .workgraph/moved.txt'",
        project,
        project / RUN_STATE_DIR,
    )

    assert completed_process.returncode == 1
    assert completed_process.stdout == "kept\n"
    stderr_lines = completed_process.stderr.splitlines()
    assert len(stderr_lines) == 4
    assert all(line.endswith("Read-only file system") for line in stderr_lines)
    assert (project / ".workgraph" / "kept.txt").read_text() == "kept"
    assert not (project / ".workgraph" / "probe").exists()
    assert not (project / ".workgraph" / "moved.txt").exists()


def test_a_read_only_path_refuses_its_own_rename(project: Path, home: Path) -> None:
    (project / ".workgraph").mkdir()

    completed_process = run_command_in_container(
        load_guarded_tree_configuration(project, home, [".workgraph"]),
        ["guarded"],
        "mv .workgraph renamed",
        project,
        project / RUN_STATE_DIR,
    )

    assert completed_process.returncode == 1
    assert completed_process.stdout == ""
    [stderr_line] = completed_process.stderr.splitlines()
    assert stderr_line.endswith("Device or resource busy")
    assert (project / ".workgraph").is_dir()
    assert not (project / "renamed").exists()


def test_a_read_only_path_that_is_a_file_refuses_a_change_a_removal_and_a_rename(
    project: Path, home: Path
) -> None:
    (project / "kept.txt").write_text("kept")

    completed_process = run_command_in_container(
        load_guarded_tree_configuration(project, home, ["kept.txt"]),
        ["guarded"],
        "sh -c 'cat kept.txt; echo; echo changed >> kept.txt; rm kept.txt; mv kept.txt moved.txt'",
        project,
        project / RUN_STATE_DIR,
    )

    assert completed_process.returncode == 1
    assert completed_process.stdout == "kept\n"
    first_line, *other_lines = completed_process.stderr.splitlines()
    assert first_line.endswith("Read-only file system")
    assert len(other_lines) == 2
    assert all(line.endswith("Device or resource busy") for line in other_lines)
    assert (project / "kept.txt").read_text() == "kept"
    assert not (project / "moved.txt").exists()


def test_an_ancestor_of_a_read_only_path_refuses_its_own_rename_and_takes_a_write_outside_the_path(
    project: Path, home: Path
) -> None:
    (project / "conf" / "locked").mkdir(parents=True)

    completed_process = run_command_in_container(
        load_guarded_tree_configuration(project, home, ["conf/locked"]),
        ["guarded"],
        "sh -c 'touch conf/locked/probe; mv conf renamed; touch conf/sibling'",
        project,
        project / RUN_STATE_DIR,
    )

    assert completed_process.returncode == 0
    assert completed_process.stdout == ""
    first_line, second_line = completed_process.stderr.splitlines()
    assert first_line.endswith("Read-only file system")
    assert second_line.endswith("Device or resource busy")
    assert not (project / "conf" / "locked" / "probe").exists()
    assert not (project / "renamed").exists()
    assert (project / "conf").is_dir()
    assert (project / "conf" / "sibling").is_file()
    assert os.stat(project / "conf" / "sibling").st_uid == os.getuid()


def test_a_read_only_path_of_a_mount_with_a_destination_is_read_only_below_that_destination(
    project: Path, home: Path, tmp_path: Path
) -> None:
    source = tmp_path / "source"
    (source / "locked").mkdir(parents=True)
    write_user_configuration(
        home,
        "podman",
        {
            "mounts": {
                "data": {
                    "source": str(source),
                    "destination": READ_WRITE_DESTINATION,
                    "mode": "rw",
                    "readonly": ["locked"],
                }
            }
        },
    )

    completed_process = run_command_in_container(
        load_user_configuration(project),
        ["data"],
        f"sh -c '! touch {READ_WRITE_DESTINATION}/locked/probe"
        f" && touch {READ_WRITE_DESTINATION}/open'",
        project,
        project / RUN_STATE_DIR,
    )

    assert completed_process.returncode == 0
    assert completed_process.stdout == ""
    [stderr_line] = completed_process.stderr.splitlines()
    assert stderr_line.endswith("Read-only file system")
    assert (source / "open").exists()
    assert not (source / "locked" / "probe").exists()


def test_a_mount_of_the_access_at_a_read_only_path_keeps_its_own_mode(
    project: Path, home: Path
) -> None:
    (project / "data").mkdir()
    user_configuration = load_guarded_tree_configuration(
        project,
        home,
        ["data"],
        {"data-rw": {"source": f"{os.path.realpath(project)}/data", "mode": "rw"}},
    )

    completed_process = run_command_in_container(
        user_configuration,
        ["guarded", "data-rw"],
        "touch data/probe",
        project,
        project / RUN_STATE_DIR,
    )

    assert completed_process.returncode == 0
    assert completed_process.stdout == ""
    assert completed_process.stderr == ""
    assert (project / "data" / "probe").exists()


def test_a_command_node_run_sees_only_home_path_and_the_image_variables(
    project: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WG_PROBE", "secret")
    write_user_configuration(home, "podman")

    completed_process = run_command_in_container(
        load_user_configuration(project), [], "env", project, project / RUN_STATE_DIR
    )

    assert completed_process.returncode == 0
    assert completed_process.stderr == ""
    container_environment = parse_environment(completed_process.stdout)
    # podman generates the host name of the container.
    assert container_environment.pop("HOSTNAME") != ""
    assert container_environment == {
        "HOME": os.environ["HOME"],
        "PATH": os.environ["PATH"],
        "container": "podman",
    }


def test_a_command_node_run_receives_a_literal_and_a_renamed_host_variable(
    project: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WG_HOST_SOURCE", "host source value")
    write_user_configuration(
        home, "podman", {"variables": VARIABLE_ENTRY_WITH_A_LITERAL_AND_A_RENAMED_HOST_VARIABLE}
    )

    completed_process = run_command_in_container(
        load_user_configuration(project),
        ["probe-variables"],
        "env",
        project,
        project / RUN_STATE_DIR,
    )

    assert completed_process.returncode == 0
    assert completed_process.stderr == ""
    container_environment = parse_environment(completed_process.stdout)
    assert container_environment.pop("HOSTNAME") != ""
    assert container_environment == {
        "HOME": os.environ["HOME"],
        "PATH": os.environ["PATH"],
        "container": "podman",
        "WG_LITERAL": "literal value",
        "WG_RENAMED": "host source value",
    }


def test_an_optional_entry_gives_the_node_run_its_other_variables_and_not_the_skipped_one(
    project: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WG_HOST_PRESENT", "host present value")
    monkeypatch.delenv("WG_MISSING", raising=False)
    write_user_configuration(
        home,
        "podman",
        {
            "variables": {
                "probe-variables": {
                    "optional": True,
                    "set": {
                        "WG_LITERAL": "literal value",
                        "WG_PRESENT": {"source": "WG_HOST_PRESENT"},
                        "WG_ABSENT": {"source": "WG_MISSING"},
                    },
                }
            }
        },
    )

    completed_process = run_command_in_container(
        load_user_configuration(project),
        ["probe-variables"],
        "env",
        project,
        project / RUN_STATE_DIR,
    )

    assert completed_process.returncode == 0
    assert completed_process.stderr == ""
    container_environment = parse_environment(completed_process.stdout)
    assert container_environment.pop("HOSTNAME") != ""
    assert container_environment == {
        "HOME": os.environ["HOME"],
        "PATH": os.environ["PATH"],
        "container": "podman",
        "WG_LITERAL": "literal value",
        "WG_PRESENT": "host present value",
    }


def test_a_host_variable_set_to_the_empty_string_reaches_the_container_as_an_empty_variable(
    project: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WG_HOST_EMPTY", "")
    write_user_configuration(
        home,
        "podman",
        {
            "variables": {
                "probe-variables": {
                    "set": {
                        "WG_LITERAL": "literal value",
                        "WG_RENAMED": {"source": "WG_HOST_EMPTY"},
                    }
                }
            }
        },
    )

    completed_process = run_command_in_container(
        load_user_configuration(project),
        ["probe-variables"],
        "env",
        project,
        project / RUN_STATE_DIR,
    )

    assert completed_process.returncode == 0
    assert completed_process.stderr == ""
    container_environment = parse_environment(completed_process.stdout)
    assert container_environment.pop("HOSTNAME") != ""
    assert container_environment == {
        "HOME": os.environ["HOME"],
        "PATH": os.environ["PATH"],
        "container": "podman",
        "WG_LITERAL": "literal value",
        "WG_RENAMED": "",
    }


@pytest.mark.parametrize(
    ("access", "expected_returncode", "expected_stderr"),
    [
        (["nested-group"], 0, ""),
        (["masked"], 1, "unshare: mount /proc failed: Operation not permitted\n"),
        ([], 1, "unshare: mount /proc failed: Operation not permitted\n"),
    ],
    ids=["unmask-proc-through-a-group", "unmask-proc-false", "no-container-setting"],
)
def test_only_a_container_setting_that_unmasks_proc_lets_a_command_node_run_mount_a_new_proc(
    project: Path, home: Path, access: list[str], expected_returncode: int, expected_stderr: str
) -> None:
    write_user_configuration(
        home,
        "podman",
        {
            "containers": {"nested": {"unmask_proc": True}, "masked": {"unmask_proc": False}},
            "groups": {"nested-group": ["nested"]},
        },
    )

    completed_process = run_command_in_container(
        load_user_configuration(project),
        access,
        "unshare --user --map-root-user --pid --fork --mount-proc true",
        project,
        project / RUN_STATE_DIR,
    )

    assert completed_process.returncode == expected_returncode
    assert completed_process.stdout == ""
    assert completed_process.stderr == expected_stderr


def test_a_command_node_run_without_access_sees_an_empty_target_directory(
    project: Path, home: Path
) -> None:
    write_user_configuration(home, "podman")

    # The host target directory holds `.workgraph`, which the container must not show.
    completed_process = run_command_in_container(
        load_user_configuration(project),
        [],
        "sh -c 'pwd; ls -A'",
        project,
        project / RUN_STATE_DIR,
    )

    assert completed_process.returncode == 0
    assert completed_process.stdout == f"{os.path.realpath(project)}\n"
    assert completed_process.stderr == ""


def test_a_mount_at_the_home_path_replaces_the_home_directory(
    project: Path, home: Path, tmp_path: Path
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    write_user_configuration(
        home,
        "podman",
        {"mounts": {"home": {"source": str(source), "mode": "rw", "destination": "~"}}},
    )

    # The command has no shell, so the `sh` expands `~` with `HOME`.
    completed_process = run_command_in_container(
        load_user_configuration(project),
        ["home"],
        "sh -c 'touch ~/probe'",
        project,
        project / RUN_STATE_DIR,
    )

    assert completed_process.returncode == 0
    assert completed_process.stdout == ""
    assert completed_process.stderr == ""
    assert (source / "probe").is_file()
    assert os.stat(source / "probe").st_uid == os.getuid()
    assert not (project / RUN_STATE_DIR / "check#1.home").exists()


def test_a_mount_at_the_target_directory_replaces_the_tmpfs(
    project: Path, home: Path, tmp_path: Path
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "marker.txt").write_text("marker\n")
    write_user_configuration(
        home,
        "podman",
        {
            "mounts": {
                "target": {
                    "source": str(source),
                    "mode": "ro",
                    "destination": os.path.realpath(project),
                }
            }
        },
    )

    # The host target directory holds only `.workgraph`, which `ls` hides.
    completed_process = run_command_in_container(
        load_user_configuration(project),
        ["target"],
        "ls",
        project,
        project / RUN_STATE_DIR,
    )

    assert completed_process.returncode == 0
    assert completed_process.stdout == "marker.txt\n"
    assert completed_process.stderr == ""
    assert sorted(path.name for path in source.iterdir()) == ["marker.txt"]


def test_a_command_node_run_finds_a_blocked_host_in_etc_hosts_at_the_unspecified_ipv4_and_ipv6_addresses(  # noqa: E501
    project: Path, home: Path
) -> None:
    write_user_configuration(
        home,
        "podman",
        {"networks": {"internet": {"open": True, "blocked_hosts": ["example.com"]}}},
    )

    completed_process = run_command_in_container(
        load_user_configuration(project),
        ["internet"],
        "cat /etc/hosts",
        project,
        project / RUN_STATE_DIR,
    )

    assert completed_process.returncode == 0
    assert completed_process.stderr == ""
    assert [
        fields
        for fields in map(str.split, completed_process.stdout.splitlines())
        if fields.count("example.com")
    ] == [["0.0.0.0", "example.com"], ["::", "example.com"]]


def test_a_command_node_run_connects_to_host_containers_internal_and_is_refused_at_a_blocked_host(
    project: Path, home: Path
) -> None:
    write_user_configuration(
        home,
        "podman",
        {"networks": {"internet": {"open": True, "blocked_hosts": ["example.com"]}}},
    )

    with socket.create_server(("0.0.0.0", 0)) as host_listener:
        port = host_listener.getsockname()[1]
        completed_process = run_command_in_container(
            load_user_configuration(project),
            ["internet"],
            f"bash -c 'exec 3<>/dev/tcp/host.containers.internal/{port} && echo connected;"
            f" exec 3<>/dev/tcp/example.com/{port}'",
            project,
            project / RUN_STATE_DIR,
        )

    assert completed_process.returncode == 1
    assert completed_process.stdout == "connected\n"
    assert completed_process.stderr == (
        "bash: connect: Connection refused\n"
        f"bash: line 1: /dev/tcp/example.com/{port}: Connection refused\n"
    )


def test_the_container_shows_its_labels_network_working_directory_and_create_command(
    project: Path, home: Path
) -> None:
    write_user_configuration(home, "podman")
    container_command = build_container_command(
        load_user_configuration(project), [], "sleep 60", project, project / RUN_STATE_DIR
    )
    podman_run_process = start_podman_run_process(container_command, subprocess.DEVNULL)
    container_names: list[str] = []
    try:
        while not container_names:
            assert podman_run_process.poll() is None
            container_names = list_run_containers(project)
        (container_name,) = container_names
        subprocess.run(
            ["podman", "wait", "--condition", "running", container_name],
            check=True,
            capture_output=True,
        )
        inspection = inspect_run_container(project)
    finally:
        for container_name in container_names:
            subprocess.run(
                ["podman", "rm", "-f", "-t0", container_name], check=True, capture_output=True
            )
        podman_run_process.wait()

    target_directory = os.path.realpath(project)
    assert inspection["Config"]["Labels"]["workgraph.directory"] == target_directory
    assert inspection["Config"]["Labels"]["workgraph.node-run"] == "check#1"
    assert inspection["HostConfig"]["NetworkMode"] == "none"
    assert inspection["Config"]["WorkingDir"] == target_directory
    create_command = inspection["Config"]["CreateCommand"]
    assert {"--rm", "--init", "--userns=keep-id"} <= set(create_command)
    assert find_flag_value(create_command, "--pull") == "never"


# The system call 250 is keyctl on x86_64, and the probe asks for the ID of its own session keyring.
KEYCTL_PROBE = (
    "perl -e '$! = 0; my $id = syscall(250, 0, -3, 0);"
    ' print $id == -1 ? "refused errno=" . ($! + 0) : "allowed", "\\n"\''
)


@pytest.mark.parametrize("access", [["nested"], []], ids=["unmask-proc", "no-container-setting"])
def test_the_container_of_a_command_node_run_refuses_keyctl(
    project: Path, home: Path, access: list[str]
) -> None:
    write_user_configuration(home, "podman", {"containers": {"nested": {"unmask_proc": True}}})

    completed_process = run_command_in_container(
        load_user_configuration(project), access, KEYCTL_PROBE, project, project / RUN_STATE_DIR
    )

    assert completed_process.returncode == 0
    assert completed_process.stdout == "refused errno=38\n"
    assert completed_process.stderr == ""


def build_default_profile_with_eperm_as_default_error() -> dict[str, object]:
    """Return the default seccomp profile of podman with EPERM as the error of its default action."""
    completed_process = subprocess.run(
        ["podman", "info", "--format", "{{.Host.Security.SECCOMPProfilePath}}"],
        check=True,
        capture_output=True,
        text=True,
    )
    default_profile = json.loads(Path(completed_process.stdout.strip()).read_text())
    return {**default_profile, "defaultErrno": "EPERM", "defaultErrnoRet": 1}


@pytest.mark.parametrize(
    "build_default_profile",
    [
        pytest.param(build_default_profile_with_eperm_as_default_error, id="eperm"),
        pytest.param(lambda: {"defaultAction": "SCMP_ACT_ALLOW"}, id="allow"),
    ],
)
def test_keyctl_fails_with_enosys_in_a_container_for_each_default_action_of_the_default_seccomp_profile(  # noqa: E501
    project: Path,
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    build_default_profile: Callable[[], dict[str, object]],
) -> None:
    profile_path = tmp_path / "default-seccomp.json"
    profile_path.write_text(json.dumps(build_default_profile()))
    set_default_seccomp_profile(tmp_path, monkeypatch, profile_path)
    write_user_configuration(home, "podman")

    completed_process = run_command_in_container(
        load_user_configuration(project), [], KEYCTL_PROBE, project, project / RUN_STATE_DIR
    )

    assert completed_process.returncode == 0
    assert completed_process.stdout == "refused errno=38\n"
    assert completed_process.stderr == ""


# The system calls 95 and 139 are umask and sysfs on x86_64.
UMASK_AND_SYSFS_PROBE = (
    """perl -e 'for (["umask", 95, 18], ["sysfs", 139, 3]) {"""
    """ my ($name, $number, $argument) = @$_; $! = 0;"""
    """ print syscall($number, $argument) == -1"""
    """ ? "$name errno=" . ($! + 0) : "$name allowed", "\\n" }'"""
)


def test_the_container_of_a_command_node_run_follows_the_default_seccomp_profile_for_the_other_system_calls(  # noqa: E501
    project: Path, home: Path
) -> None:
    write_user_configuration(home, "podman")

    node_run_process = run_command_in_container(
        load_user_configuration(project),
        [],
        UMASK_AND_SYSFS_PROBE,
        project,
        project / RUN_STATE_DIR,
    )
    process_without_seccomp_option = subprocess.run(
        [
            *("podman", "run", "--rm", "--pull", "never", "--network", "none", PODMAN_IMAGE),
            *shlex.split(UMASK_AND_SYSFS_PROBE),
        ],
        capture_output=True,
        text=True,
    )

    for completed_process in (node_run_process, process_without_seccomp_option):
        assert completed_process.returncode == 0, completed_process.stderr
        assert completed_process.stdout == "umask allowed\nsysfs errno=1\n"
        assert completed_process.stderr == ""


@pytest.fixture
def podman_volume_directory(podman_image_store: None) -> Iterator[Path]:
    """Create a podman volume with a random name, yield its mount point, and remove the volume."""
    volume_name = f"workgraph-test-{secrets.token_hex(8)}"
    subprocess.run(["podman", "volume", "create", volume_name], check=True, capture_output=True)
    completed_process = subprocess.run(
        ["podman", "volume", "inspect", "--format", "{{.Mountpoint}}", volume_name],
        check=True,
        capture_output=True,
        text=True,
    )
    yield Path(completed_process.stdout.strip())
    subprocess.run(
        ["podman", "volume", "rm", "--force", volume_name], check=True, capture_output=True
    )


@pytest.mark.parametrize(
    ("nested_command", "expected_output"),
    [
        pytest.param("echo nested-container-ran", "nested-container-ran\n", id="echo"),
        pytest.param(KEYCTL_PROBE, "refused errno=38\n", id="keyctl"),
    ],
)
def test_a_command_node_run_with_the_nested_podman_access_starts_a_nested_container_without_keyctl(
    project: Path,
    home: Path,
    podman_volume_directory: Path,
    nested_command: str,
    expected_output: str,
) -> None:
    image_inspection = subprocess.run(
        [
            *("podman", "image", "inspect", "--format", "{{.GraphDriver.Data.UpperDir}}"),
            PODMAN_IMAGE,
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    # The upper directory of the image is `<image store>/overlay/<layer>/diff`.
    image_store = Path(image_inspection.stdout.strip()).parents[2]
    write_user_configuration(
        home,
        "podman",
        {
            "mounts": {
                "usr": {"source": "/usr", "mode": "ro"},
                "dev-tun": {"source": "/dev/net/tun", "mode": "rw"},
                "etc-containers": {"source": "/etc/containers", "mode": "ro"},
                "host-image-store": {
                    "source": str(image_store),
                    "destination": "/var/lib/host-containers-storage",
                    "mode": "ro",
                },
                "nested-podman-config": {
                    "source": str(NESTED_PODMAN_DIRECTORY),
                    "destination": "~/.config/containers",
                    "mode": "ro",
                },
            },
            "containers": {"nested": {"unmask_proc": True}},
            "groups": {
                "podman": [
                    "nested",
                    "dev-tun",
                    "etc-containers",
                    "host-image-store",
                    "nested-podman-config",
                ]
            },
        },
    )

    # The storage of the nested container lies in the home directory of the node run, in the volume.
    completed_process = run_command_in_container(
        load_user_configuration(project),
        ["usr", "podman"],
        f"podman run --rm --pull never --network none {PODMAN_IMAGE} {nested_command}",
        project,
        podman_volume_directory / "run-state",
    )

    assert completed_process.returncode == 0, completed_process.stderr
    assert completed_process.stdout == expected_output

"""Tests for the start check of a podman run, called through `check_node_access` without a run."""

import os
import subprocess
import sys
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest

from tests.helpers import (
    commit_index,
    init_repository,
    write_script,
    write_user_configuration,
    write_workflow,
)
from workgraph.sandboxing import SandboxingError, check_node_access
from workgraph.user_configuration import Mount, UserConfiguration, load_user_configuration
from workgraph.workflow import WorkflowDefinition, load_workflow

WORKFLOW_NAME = "sandboxed"
CACHE_ACCESS: dict[str, object] = {"nodes.check.access": ["cache"]}


def write_then_load_workflow(
    project: Path, name: str, overrides: dict[str, object] | None = None
) -> WorkflowDefinition:
    """Write the workflow file of tests/configs with the overrides under the project and load it."""
    write_workflow(project, name, overrides, WORKFLOW_NAME)
    return load_workflow(WORKFLOW_NAME)


def build_mount(source: Path, destination: str | None = None) -> Mount:
    """Build a read-only mount; the destination defaults to the source."""
    return Mount(str(source), destination or str(source), read_only=True)


def build_user_configuration(mounts: dict[str, Mount]) -> UserConfiguration:
    """Build a user configuration with sandboxing "podman" and the mounts."""
    return UserConfiguration(
        harness_commands={"claude": ["claude"], "codex": ["codex"], "pi": ["pi"]},
        sandboxing="podman",
        podman_image="docker.io/library/debian:bookworm-slim",
        podman_selinux="confined",
        mounts=mounts,
    )


def test_a_symbolic_link_to_a_missing_target_is_a_missing_source(
    project: Path, tmp_path: Path
) -> None:
    dangling_link = tmp_path / "dangling-link"
    dangling_link.symlink_to(tmp_path / "missing-target")
    workflow = write_then_load_workflow(project, "command_with_access", CACHE_ACCESS)
    user_configuration = build_user_configuration({"cache": build_mount(dangling_link)})
    with pytest.raises(SandboxingError) as error:
        check_node_access(
            WORKFLOW_NAME,
            workflow,
            user_configuration,
            os.path.realpath(project),
            str(project / ".workgraph" / "run"),
        )
    assert str(error.value) == (
        f"{WORKFLOW_NAME}: node 'check': mount 'cache': source {dangling_link} is missing"
    )


def test_destinations_with_one_normalized_path_clash_and_the_message_names_the_first_mount_first(
    project: Path, tmp_path: Path, home: Path
) -> None:
    alpha_source = tmp_path / "alpha-source"
    alpha_source.mkdir()
    beta_source = tmp_path / "beta-source"
    beta_source.mkdir()
    shared_destination = tmp_path / "container" / "data"
    write_user_configuration(
        home,
        "podman",
        {
            "mounts": {
                "alpha": {
                    "source": str(alpha_source),
                    "mode": "ro",
                    "destination": str(shared_destination),
                },
                "beta": {
                    "source": str(beta_source),
                    "mode": "ro",
                    "destination": f"{tmp_path}/container/other/../data",
                },
            }
        },
    )
    user_configuration = load_user_configuration()
    workflow = write_then_load_workflow(
        project, "command_with_access", {"nodes.check.access": ["beta", "alpha"]}
    )
    with pytest.raises(SandboxingError) as error:
        check_node_access(
            WORKFLOW_NAME,
            workflow,
            user_configuration,
            os.path.realpath(project),
            str(project / ".workgraph" / "run"),
        )
    assert str(error.value) == (
        f"{WORKFLOW_NAME}: node 'check': mounts 'beta' and 'alpha' "
        f"have the same destination {shared_destination}"
    )


@pytest.mark.parametrize(
    "path_inside_run_record_directory",
    ["", "node-run.store"],
    ids=["the-run-record-directory", "a-path-inside-it"],
)
def test_a_destination_at_or_inside_the_run_record_directory_is_provided_by_workgraph(
    project: Path, tmp_path: Path, path_inside_run_record_directory: str
) -> None:
    cache_source = tmp_path / "cache-source"
    cache_source.mkdir()
    run_record_directory = project / ".workgraph" / "run"
    destination = run_record_directory / path_inside_run_record_directory
    user_configuration = build_user_configuration(
        {"cache": build_mount(cache_source, destination=str(destination))}
    )
    workflow = write_then_load_workflow(project, "command_with_access", CACHE_ACCESS)
    with pytest.raises(SandboxingError) as error:
        check_node_access(
            WORKFLOW_NAME,
            workflow,
            user_configuration,
            os.path.realpath(project),
            str(run_record_directory),
        )
    assert str(error.value) == (
        f"{WORKFLOW_NAME}: node 'check': mount 'cache': "
        f"destination {destination} is provided by workgraph"
    )


@pytest.mark.parametrize(
    "build_destination",
    [
        lambda project: sys.prefix,
        lambda project: sys.base_prefix,
        lambda project: sys.base_exec_prefix,
        lambda project: str(project / ".workgraph" / "scripts" / "probe.py"),
    ],
    ids=["sys-prefix", "sys-base-prefix", "sys-base-exec-prefix", "the-script-path"],
)
def test_the_interpreter_and_script_paths_are_provided_by_workgraph_for_a_script_node(
    project: Path, tmp_path: Path, build_destination: Callable[[Path], str]
) -> None:
    cache_source = tmp_path / "cache-source"
    cache_source.mkdir()
    write_script(project, "probe", "print('probe')\n")
    destination = build_destination(project)
    user_configuration = build_user_configuration(
        {"cache": build_mount(cache_source, destination=destination)}
    )
    workflow = write_then_load_workflow(project, "script_with_access")
    with pytest.raises(SandboxingError) as error:
        check_node_access(
            WORKFLOW_NAME,
            workflow,
            user_configuration,
            os.path.realpath(project),
            str(project / ".workgraph" / "run"),
        )
    assert str(error.value) == (
        f"{WORKFLOW_NAME}: node 'check': mount 'cache': "
        f"destination {destination} is provided by workgraph"
    )


@pytest.mark.parametrize(
    "interpreter_path", [sys.prefix, sys.base_prefix], ids=["sys-prefix", "sys-base-prefix"]
)
def test_the_interpreter_paths_pass_for_a_command_node(
    project: Path, tmp_path: Path, interpreter_path: str
) -> None:
    cache_source = tmp_path / "cache-source"
    cache_source.mkdir()
    user_configuration = build_user_configuration(
        {"cache": build_mount(cache_source, destination=interpreter_path)}
    )
    workflow = write_then_load_workflow(project, "command_with_access", CACHE_ACCESS)
    start_check_mounts = check_node_access(
        WORKFLOW_NAME,
        workflow,
        user_configuration,
        os.path.realpath(project),
        str(project / ".workgraph" / "run"),
    )
    assert start_check_mounts.resolved_mounts == {
        "cache": Mount(str(cache_source), interpreter_path, read_only=True)
    }
    assert start_check_mounts.skipped_mounts == {}


@pytest.mark.parametrize(
    "build_destination",
    [lambda project, home: home, lambda project, home: project],
    ids=["the-host-home-path", "the-target-directory"],
)
def test_the_home_path_and_the_target_directory_pass(
    project: Path, home: Path, tmp_path: Path, build_destination: Callable[[Path, Path], Path]
) -> None:
    cache_source = tmp_path / "cache-source"
    cache_source.mkdir()
    destination = str(build_destination(project, home))
    user_configuration = build_user_configuration(
        {"cache": build_mount(cache_source, destination=destination)}
    )
    workflow = write_then_load_workflow(project, "command_with_access", CACHE_ACCESS)
    start_check_mounts = check_node_access(
        WORKFLOW_NAME,
        workflow,
        user_configuration,
        os.path.realpath(project),
        str(project / ".workgraph" / "run"),
    )
    assert start_check_mounts.resolved_mounts == {
        "cache": Mount(str(cache_source), destination, read_only=True)
    }
    assert start_check_mounts.skipped_mounts == {}


def test_a_name_listed_twice_counts_once(project: Path, tmp_path: Path) -> None:
    cache_source = tmp_path / "cache-source"
    cache_source.mkdir()
    user_configuration = build_user_configuration({"cache": build_mount(cache_source)})
    workflow = write_then_load_workflow(
        project, "command_with_access", {"nodes.check.access": ["cache", "cache"]}
    )
    start_check_mounts = check_node_access(
        WORKFLOW_NAME,
        workflow,
        user_configuration,
        os.path.realpath(project),
        str(project / ".workgraph" / "run"),
    )
    assert start_check_mounts.resolved_mounts == {
        "cache": Mount(str(cache_source), str(cache_source), read_only=True)
    }
    assert start_check_mounts.skipped_mounts == {}


def test_groups_expand_in_place_and_a_name_reached_twice_counts_once(
    project: Path, tmp_path: Path
) -> None:
    one_source = tmp_path / "one-source"
    one_source.mkdir()
    two_source = tmp_path / "two-source"
    two_source.mkdir()
    one_mount = build_mount(one_source)
    two_mount = build_mount(two_source)
    spare_mount = Mount(
        str(tmp_path / "spare-missing"),
        str(tmp_path / "spare-missing"),
        read_only=True,
        optional=True,
    )
    groups = {"inner": ["two"], "pair": ["inner", "one"], "spares": ["spare"]}
    user_configuration = replace(
        build_user_configuration({"one": one_mount, "two": two_mount, "spare": spare_mount}),
        groups=groups,
    )
    workflow = write_then_load_workflow(
        project,
        "command_with_access",
        {"nodes.check.access": ["pair", "one", "spares", "pair"]},
    )

    start_check_mounts = check_node_access(
        WORKFLOW_NAME,
        workflow,
        user_configuration,
        os.path.realpath(project),
        str(project / ".workgraph" / "run"),
    )

    assert list(start_check_mounts.resolved_mounts) == ["two", "one"]
    assert start_check_mounts.resolved_mounts == {"two": two_mount, "one": one_mount}
    assert list(start_check_mounts.skipped_mounts) == ["spare"]
    assert start_check_mounts.skipped_mounts == {"spare": spare_mount}


@pytest.mark.parametrize(
    ("workflow_file_name", "overrides", "failing_node"),
    [
        ("start_declared_second_with_access", {}, "first"),
        (
            "fan_of_one_with_access",
            {"nodes.checks.access": None, "nodes.lint.access": ["lint-cache"]},
            "lint",
        ),
    ],
    ids=["the-first-node-in-file-order-is-not-the-start-node", "a-fanned-out-node"],
)
def test_the_first_node_in_file_order_fails_and_a_fanned_out_node_is_checked(
    project: Path,
    tmp_path: Path,
    workflow_file_name: str,
    overrides: dict[str, object],
    failing_node: str,
) -> None:
    missing_sources = {
        mount_name: tmp_path / f"{mount_name}-missing-source"
        for mount_name in ("first-cache", "second-cache", "lint-cache")
    }
    user_configuration = build_user_configuration(
        {mount_name: build_mount(source) for mount_name, source in missing_sources.items()}
    )
    workflow = write_then_load_workflow(project, workflow_file_name, overrides)
    with pytest.raises(SandboxingError) as error:
        check_node_access(
            WORKFLOW_NAME,
            workflow,
            user_configuration,
            os.path.realpath(project),
            str(project / ".workgraph" / "run"),
        )
    failing_mount = f"{failing_node}-cache"
    assert str(error.value) == (
        f"{WORKFLOW_NAME}: node '{failing_node}': mount '{failing_mount}': "
        f"source {missing_sources[failing_mount]} is missing"
    )


def test_the_access_of_an_agent_node_is_not_resolved(project: Path, tmp_path: Path) -> None:
    cache_source = tmp_path / "cache-source"
    cache_source.mkdir()
    user_configuration = build_user_configuration({"cache": build_mount(cache_source)})
    workflow = write_then_load_workflow(project, "agent_then_command_with_access")
    start_check_mounts = check_node_access(
        WORKFLOW_NAME,
        workflow,
        user_configuration,
        os.path.realpath(project),
        str(project / ".workgraph" / "run"),
    )
    assert start_check_mounts.resolved_mounts == {
        "cache": Mount(str(cache_source), str(cache_source), read_only=True)
    }
    assert start_check_mounts.skipped_mounts == {}


def test_a_node_without_access_takes_the_defaults_access(project: Path, tmp_path: Path) -> None:
    missing_source = tmp_path / "cache-missing-source"
    user_configuration = build_user_configuration({"cache": build_mount(missing_source)})
    workflow = write_then_load_workflow(project, "defaults_access", {"nodes.check.access": None})
    with pytest.raises(SandboxingError) as error:
        check_node_access(
            WORKFLOW_NAME,
            workflow,
            user_configuration,
            os.path.realpath(project),
            str(project / ".workgraph" / "run"),
        )
    assert str(error.value) == (
        f"{WORKFLOW_NAME}: node 'check': mount 'cache': source {missing_source} is missing"
    )


def test_a_node_with_an_empty_access_does_not_take_the_defaults_access(
    project: Path, tmp_path: Path
) -> None:
    missing_source = tmp_path / "cache-missing-source"
    user_configuration = build_user_configuration({"cache": build_mount(missing_source)})
    workflow = write_then_load_workflow(project, "defaults_access")
    start_check_mounts = check_node_access(
        WORKFLOW_NAME,
        workflow,
        user_configuration,
        os.path.realpath(project),
        str(project / ".workgraph" / "run"),
    )
    assert start_check_mounts.resolved_mounts == {}
    assert start_check_mounts.skipped_mounts == {}


@pytest.mark.parametrize(
    ("target_directory_name", "working_tree_name"),
    [("project", "project"), ("project/sub", "project"), ("linked", "linked")],
    ids=["top-level", "subdirectory", "linked-worktree"],
)
def test_the_run_git_sources_resolve_to_the_run_working_tree_and_the_run_git_directory(
    project: Path, tmp_path: Path, target_directory_name: str, working_tree_name: str
) -> None:
    init_repository(project)
    commit_index(project, "init")
    (project / "sub").mkdir()
    subprocess.run(
        ["git", "worktree", "add", "-q", str(tmp_path / "linked")], check=True, cwd=project
    )
    user_configuration = build_user_configuration(
        {
            "tree": Mount("@tree", "@tree", read_only=True),
            "git": Mount("@git", "@git", read_only=False),
        }
    )
    workflow = write_then_load_workflow(
        project, "command_with_access", {"nodes.check.access": ["tree", "git"]}
    )

    start_check_mounts = check_node_access(
        WORKFLOW_NAME,
        workflow,
        user_configuration,
        os.path.realpath(tmp_path / target_directory_name),
        str(project / ".workgraph" / "run"),
    )

    run_working_tree = os.path.realpath(tmp_path / working_tree_name)
    run_git_directory = os.path.realpath(project / ".git")
    assert start_check_mounts.resolved_mounts == {
        "tree": Mount(run_working_tree, run_working_tree, read_only=True),
        "git": Mount(run_git_directory, run_git_directory, read_only=False),
    }
    assert start_check_mounts.skipped_mounts == {}


def set_up_no_repository(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Return a directory that no git working tree contains, whatever lies above tmp_path."""
    target_directory = tmp_path / "outside"
    target_directory.mkdir()
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", os.path.realpath(tmp_path))
    return target_directory


def set_up_empty_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Return a repository and leave git out of PATH."""
    target_directory = tmp_path / "repository"
    target_directory.mkdir()
    init_repository(target_directory)
    empty_directory = tmp_path / "empty"
    empty_directory.mkdir()
    monkeypatch.setenv("PATH", str(empty_directory))
    return target_directory


@pytest.mark.parametrize("source", ["@tree", "@git"])
@pytest.mark.parametrize(
    "set_up",
    [set_up_no_repository, set_up_empty_path],
    ids=["no-repository", "empty-path"],
)
def test_a_run_git_source_outside_a_git_working_tree_or_without_git_is_missing(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    source: str,
    set_up: Callable[[Path, pytest.MonkeyPatch], Path],
) -> None:
    user_configuration = build_user_configuration(
        {"run-source": Mount(source, source, read_only=True)}
    )
    workflow = write_then_load_workflow(
        project, "command_with_access", {"nodes.check.access": ["run-source"]}
    )
    target_directory = set_up(tmp_path, monkeypatch)

    with pytest.raises(SandboxingError) as error:
        check_node_access(
            WORKFLOW_NAME,
            workflow,
            user_configuration,
            os.path.realpath(target_directory),
            str(project / ".workgraph" / "run"),
        )

    assert str(error.value) == (
        f"{WORKFLOW_NAME}: node 'check': mount 'run-source': source {source}: "
        f"{os.path.realpath(target_directory)} is in no git working tree"
    )


def test_optional_mounts_with_a_missing_source_are_skipped_once_in_the_order_the_check_meets_them(
    project: Path, tmp_path: Path
) -> None:
    data_source = tmp_path / "data-source"
    data_source.mkdir()
    data_mount = build_mount(data_source)
    skipped_mounts = {
        mount_name: Mount(
            str(tmp_path / f"{mount_name}-missing"),
            str(tmp_path / f"{mount_name}-missing"),
            read_only=True,
            optional=True,
        )
        for mount_name in ("alpha", "beta")
    }
    user_configuration = build_user_configuration({"data": data_mount, **skipped_mounts})
    workflow = write_then_load_workflow(
        project,
        "chain",
        {
            "nodes.first.access": ["alpha", "data", "beta"],
            "nodes.second.access": ["beta", "data", "alpha"],
        },
    )

    start_check_mounts = check_node_access(
        WORKFLOW_NAME,
        workflow,
        user_configuration,
        os.path.realpath(project),
        str(project / ".workgraph" / "run"),
    )

    assert list(start_check_mounts.skipped_mounts.items()) == list(skipped_mounts.items())
    assert start_check_mounts.resolved_mounts == {"data": data_mount}


def test_a_skipped_mount_is_ignored_by_the_same_destination_rule(
    project: Path, tmp_path: Path
) -> None:
    data_source = tmp_path / "data-source"
    data_source.mkdir()
    data_mount = build_mount(data_source)
    skipped_mount = Mount(
        str(tmp_path / "optional-missing"), str(data_source), read_only=True, optional=True
    )
    user_configuration = build_user_configuration({"optional": skipped_mount, "data": data_mount})
    workflow = write_then_load_workflow(
        project, "command_with_access", {"nodes.check.access": ["optional", "data"]}
    )

    start_check_mounts = check_node_access(
        WORKFLOW_NAME,
        workflow,
        user_configuration,
        os.path.realpath(project),
        str(project / ".workgraph" / "run"),
    )

    assert start_check_mounts.resolved_mounts == {"data": data_mount}
    assert start_check_mounts.skipped_mounts == {"optional": skipped_mount}


@pytest.mark.parametrize(
    "access_names",
    [["inner", "middle", "outer"], ["inner", "outer", "middle"]],
    ids=["the-read-only-mount-is-first", "the-read-write-mount-is-first"],
)
def test_a_missing_mount_point_names_the_first_containing_mount_in_access_order(
    project: Path, tmp_path: Path, access_names: list[str]
) -> None:
    outer_source = tmp_path / "outer-source"
    (outer_source / "middle").mkdir(parents=True)
    middle_source = tmp_path / "middle-source"
    middle_source.mkdir()
    inner_source = tmp_path / "inner-source"
    inner_source.mkdir()
    outer_destination = tmp_path / "outer-destination"
    user_configuration = build_user_configuration(
        {
            "outer": Mount(str(outer_source), str(outer_destination), read_only=False),
            "middle": Mount(str(middle_source), str(outer_destination / "middle"), read_only=True),
            "inner": Mount(
                str(inner_source), str(outer_destination / "middle" / "missing"), read_only=True
            ),
        }
    )
    workflow = write_then_load_workflow(
        project, "command_with_access", {"nodes.check.access": access_names}
    )
    expected_missing_mount_points = {
        "middle": f"{middle_source}/missing does not exist inside read-only mount 'middle'",
        "outer": f"{outer_source}/middle/missing does not exist inside read-write mount 'outer'",
    }

    with pytest.raises(SandboxingError) as error:
        check_node_access(
            WORKFLOW_NAME,
            workflow,
            user_configuration,
            os.path.realpath(project),
            str(project / ".workgraph" / "run"),
        )

    assert str(error.value) == (
        f"{WORKFLOW_NAME}: node 'check': mount 'inner': mount point "
        f"{expected_missing_mount_points[access_names[1]]}"
    )


def test_the_mount_point_rule_ignores_a_skipped_mount(project: Path, tmp_path: Path) -> None:
    inner_source = tmp_path / "inner-source"
    inner_source.mkdir()
    outer_destination = tmp_path / "outer-destination"
    inner_mount = build_mount(inner_source, str(outer_destination / "missing"))
    outer_mount = Mount(
        str(tmp_path / "outer-missing"), str(outer_destination), read_only=False, optional=True
    )
    user_configuration = build_user_configuration({"inner": inner_mount, "outer": outer_mount})
    workflow = write_then_load_workflow(
        project, "command_with_access", {"nodes.check.access": ["inner", "outer"]}
    )

    start_check_mounts = check_node_access(
        WORKFLOW_NAME,
        workflow,
        user_configuration,
        os.path.realpath(project),
        str(project / ".workgraph" / "run"),
    )

    assert start_check_mounts.resolved_mounts == {"inner": inner_mount}
    assert start_check_mounts.skipped_mounts == {"outer": outer_mount}


def test_the_mount_point_rule_follows_no_symbolic_link(project: Path, tmp_path: Path) -> None:
    link_target = tmp_path / "real"
    link_target.mkdir()
    link = tmp_path / "link"
    link.symlink_to(link_target)
    outer_source = tmp_path / "outer-source"
    outer_source.mkdir()
    inner_source = tmp_path / "inner-source"
    inner_source.mkdir()
    outer_mount = build_mount(outer_source, str(link))
    inner_mount = build_mount(inner_source, str(link_target / "missing"))
    user_configuration = build_user_configuration({"outer": outer_mount, "inner": inner_mount})
    workflow = write_then_load_workflow(
        project, "command_with_access", {"nodes.check.access": ["outer", "inner"]}
    )

    start_check_mounts = check_node_access(
        WORKFLOW_NAME,
        workflow,
        user_configuration,
        os.path.realpath(project),
        str(project / ".workgraph" / "run"),
    )

    assert start_check_mounts.resolved_mounts == {"outer": outer_mount, "inner": inner_mount}
    assert start_check_mounts.skipped_mounts == {}

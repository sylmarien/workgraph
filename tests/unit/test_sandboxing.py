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
from workgraph.sandboxing import SandboxingError, check_node_access, list_home_variables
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


@pytest.mark.parametrize(
    ("first_destination", "first_is_skipped_optional", "expected_message"),
    [
        (
            "/srv/a",
            False,
            f"{WORKFLOW_NAME}: node 'check': mounts 'a' and 'b' are both the claude home",
        ),
        (
            "/srv/b",
            False,
            f"{WORKFLOW_NAME}: node 'check': mounts 'a' and 'b' have the same destination /srv/b",
        ),
        ("/srv/a", True, None),
    ],
    ids=["two-claude-homes", "same-destination-first", "skipped-optional-home"],
)
def test_a_second_home_mount_of_one_harness_fails_after_the_four_rules_of_its_access_name(
    project: Path,
    tmp_path: Path,
    first_destination: str,
    first_is_skipped_optional: bool,
    expected_message: str | None,
) -> None:
    first_source = tmp_path / "a-source"
    second_source = tmp_path / "b-source"
    second_source.mkdir()
    if not first_is_skipped_optional:
        first_source.mkdir()
    first_mount = Mount(
        str(first_source),
        first_destination,
        read_only=False,
        optional=first_is_skipped_optional,
        home="claude",
    )
    second_mount = Mount(str(second_source), "/srv/b", read_only=False, home="claude")
    user_configuration = build_user_configuration({"a": first_mount, "b": second_mount})
    workflow = write_then_load_workflow(
        project, "command_with_access", {"nodes.check.access": ["a", "b"]}
    )

    if expected_message is None:
        start_check_mounts = check_node_access(
            WORKFLOW_NAME,
            workflow,
            user_configuration,
            os.path.realpath(project),
            str(project / ".workgraph" / "run"),
        )
        assert start_check_mounts.resolved_mounts == {"b": second_mount}
        assert start_check_mounts.skipped_mounts == {"a": first_mount}
        return
    with pytest.raises(SandboxingError) as error:
        check_node_access(
            WORKFLOW_NAME,
            workflow,
            user_configuration,
            os.path.realpath(project),
            str(project / ".workgraph" / "run"),
        )
    assert str(error.value) == expected_message


@pytest.mark.parametrize(
    ("listed_mount_home", "listed_mount_is_missing_and_optional", "claude_command"),
    [
        ("codex", False, ["claude"]),
        (None, False, ["claude"]),
        ("claude", True, ["claude"]),
        (None, False, ["no-such-claude"]),
    ],
    ids=[
        "codex-home-only",
        "no-home-mount",
        "optional-claude-home-with-a-missing-source",
        "missing-executable-too",
    ],
)
def test_an_agent_node_without_a_home_mount_of_its_harness_fails(
    project: Path,
    tmp_path: Path,
    listed_mount_home: str | None,
    listed_mount_is_missing_and_optional: bool,
    claude_command: list[str],
) -> None:
    listed_source = tmp_path / "listed-source"
    if not listed_mount_is_missing_and_optional:
        listed_source.mkdir()
    listed_mount = Mount(
        str(listed_source),
        str(listed_source),
        read_only=False,
        optional=listed_mount_is_missing_and_optional,
        home=listed_mount_home,
    )
    user_configuration = build_user_configuration({"listed": listed_mount})
    user_configuration = replace(
        user_configuration,
        harness_commands={**user_configuration.harness_commands, "claude": claude_command},
    )
    workflow = write_then_load_workflow(project, "agents", {"defaults.access": ["listed"]})

    with pytest.raises(SandboxingError) as error:
        check_node_access(
            WORKFLOW_NAME,
            workflow,
            user_configuration,
            os.path.realpath(project),
            str(project / ".workgraph" / "run"),
        )

    assert str(error.value) == f"{WORKFLOW_NAME}: node 'plan': harness claude has no home mount"


def build_name_that_no_path_directory_holds(tmp_path: Path) -> str:
    return "no-such-claude"


def build_path_to_a_missing_file(tmp_path: Path) -> str:
    return str(tmp_path / "missing-claude")


def build_path_to_a_file_without_the_execute_bit(tmp_path: Path) -> str:
    plain_file = tmp_path / "plain-claude"
    plain_file.write_text("#!/bin/sh\n")
    plain_file.chmod(0o644)
    return str(plain_file)


def build_path_to_a_directory(tmp_path: Path) -> str:
    directory = tmp_path / "claude-directory"
    directory.mkdir()
    return str(directory)


@pytest.mark.parametrize(
    "build_executable",
    [
        build_name_that_no_path_directory_holds,
        build_path_to_a_missing_file,
        build_path_to_a_file_without_the_execute_bit,
        build_path_to_a_directory,
    ],
    ids=["name-no-path-directory-holds", "missing-file", "no-execute-bit", "directory"],
)
def test_a_harness_executable_that_resolves_to_no_executable_file_fails(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    build_executable: Callable[[Path], str],
) -> None:
    empty_path_directory = tmp_path / "empty-path-directory"
    empty_path_directory.mkdir()
    monkeypatch.setenv("PATH", str(empty_path_directory))
    claude_home_source = tmp_path / "claude-home"
    claude_home_source.mkdir()
    claude_home_mount = Mount(
        str(claude_home_source), str(claude_home_source), read_only=False, home="claude"
    )
    executable = build_executable(tmp_path)
    user_configuration = build_user_configuration({"claude-home": claude_home_mount})
    user_configuration = replace(
        user_configuration,
        harness_commands={**user_configuration.harness_commands, "claude": [executable]},
    )
    workflow = write_then_load_workflow(project, "agents", {"defaults.access": ["claude-home"]})

    with pytest.raises(SandboxingError) as error:
        check_node_access(
            WORKFLOW_NAME,
            workflow,
            user_configuration,
            os.path.realpath(project),
            str(project / ".workgraph" / "run"),
        )

    assert str(error.value) == (
        f"{WORKFLOW_NAME}: node 'plan': harness claude executable {executable} is missing"
    )


def test_a_relative_harness_executable_resolves_against_the_target_directory(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target_directory = Path(os.path.realpath(project))
    (target_directory / "bin").mkdir()
    executable = target_directory / "bin" / "claude"
    executable.write_text("#!/bin/sh\n")
    executable.chmod(0o755)
    claude_home_source = tmp_path / "claude-home"
    claude_home_source.mkdir()
    claude_home_mount = Mount(
        str(claude_home_source), str(claude_home_source), read_only=False, home="claude"
    )
    target_directory_mount = build_mount(target_directory)
    user_configuration = build_user_configuration(
        {"claude-home": claude_home_mount, "target": target_directory_mount}
    )
    user_configuration = replace(
        user_configuration,
        harness_commands={**user_configuration.harness_commands, "claude": ["bin/claude"]},
    )
    workflow = write_then_load_workflow(
        project, "agents", {"defaults.access": ["claude-home", "target"]}
    )
    other_directory = tmp_path / "other-directory"
    other_directory.mkdir()
    monkeypatch.chdir(other_directory)

    start_check_mounts = check_node_access(
        WORKFLOW_NAME,
        workflow,
        user_configuration,
        str(target_directory),
        str(project / ".workgraph" / "run"),
    )

    assert start_check_mounts.resolved_mounts == {
        "claude-home": claude_home_mount,
        "target": target_directory_mount,
    }
    assert start_check_mounts.skipped_mounts == {}
    assert start_check_mounts.resolved_harness_commands == {"claude": [str(executable)]}


def set_up_symbolic_link_on_path(
    directory: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[list[str], Mount]:
    """Put a link to the executable on PATH; return the command "claude" and a mount of the link directory."""
    (directory / "bin").mkdir()
    (directory / "bin" / "claude").symlink_to(directory / "install" / "claude")
    monkeypatch.setenv("PATH", str(directory / "bin"))
    return ["claude"], build_mount(directory / "bin")


def set_up_destination_behind_a_symbolic_link(
    directory: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[list[str], Mount]:
    """Return the absolute command and a mount of its directory at a destination that links to it."""
    (directory / "link").symlink_to(directory / "install")
    return [str(directory / "install" / "claude")], build_mount(
        directory / "install", str(directory / "link")
    )


@pytest.mark.parametrize(
    "set_up",
    [set_up_symbolic_link_on_path, set_up_destination_behind_a_symbolic_link],
    ids=["symbolic-link-on-path", "destination-behind-a-symbolic-link"],
)
def test_a_harness_executable_whose_real_path_is_in_no_mount_fails(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    set_up: Callable[[Path, pytest.MonkeyPatch], tuple[list[str], Mount]],
) -> None:
    directory = Path(os.path.realpath(tmp_path)) / "harness"
    (directory / "install").mkdir(parents=True)
    executable = directory / "install" / "claude"
    executable.write_text("#!/bin/sh\n")
    executable.chmod(0o755)
    claude_command, executable_mount = set_up(directory, monkeypatch)
    claude_home_source = tmp_path / "claude-home"
    claude_home_source.mkdir()
    claude_home_mount = Mount(
        str(claude_home_source), str(claude_home_source), read_only=False, home="claude"
    )
    user_configuration = build_user_configuration(
        {"claude-home": claude_home_mount, "executable": executable_mount}
    )
    user_configuration = replace(
        user_configuration,
        harness_commands={**user_configuration.harness_commands, "claude": claude_command},
    )
    workflow = write_then_load_workflow(
        project, "agents", {"defaults.access": ["claude-home", "executable"]}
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
        f"{WORKFLOW_NAME}: node 'plan': harness claude executable {executable} is in no mount"
    )


def test_an_agent_node_access_resolves_and_its_harness_command_starts_with_the_real_path(
    project: Path, tmp_path: Path
) -> None:
    directory = Path(os.path.realpath(tmp_path)) / "harness"
    (directory / "install").mkdir(parents=True)
    (directory / "bin").mkdir()
    real_executable = directory / "install" / "claude"
    real_executable.write_text("#!/bin/sh\n")
    real_executable.chmod(0o755)
    executable_link = directory / "bin" / "claude"
    executable_link.symlink_to(real_executable)
    claude_home_source = tmp_path / "claude-home"
    claude_home_source.mkdir()
    cache_source = tmp_path / "cache-source"
    cache_source.mkdir()
    claude_home_mount = Mount(
        str(claude_home_source), str(claude_home_source), read_only=False, home="claude"
    )
    harness_bin_mount = build_mount(directory / "install")
    cache_mount = build_mount(cache_source)
    user_configuration = build_user_configuration(
        {"claude-home": claude_home_mount, "harness-bin": harness_bin_mount, "cache": cache_mount}
    )
    user_configuration = replace(
        user_configuration,
        harness_commands={
            **user_configuration.harness_commands,
            "claude": [str(executable_link), "leading-argument"],
        },
    )
    workflow = write_then_load_workflow(
        project,
        "agent_then_command_with_access",
        {"nodes.plan.access": ["claude-home", "harness-bin"]},
    )

    start_check_result = check_node_access(
        WORKFLOW_NAME,
        workflow,
        user_configuration,
        os.path.realpath(project),
        str(project / ".workgraph" / "run"),
    )

    assert list(start_check_result.resolved_mounts.items()) == [
        ("claude-home", claude_home_mount),
        ("harness-bin", harness_bin_mount),
        ("cache", cache_mount),
    ]
    assert start_check_result.skipped_mounts == {}
    assert start_check_result.resolved_harness_commands == {
        "claude": [str(real_executable), "leading-argument"]
    }


def test_a_fanned_out_agent_node_is_checked_and_the_map_node_is_skipped(project: Path) -> None:
    user_configuration = build_user_configuration({})
    workflow = write_then_load_workflow(project, "fan_agents")

    with pytest.raises(SandboxingError) as error:
        check_node_access(
            WORKFLOW_NAME,
            workflow,
            user_configuration,
            os.path.realpath(project),
            str(project / ".workgraph" / "run"),
        )

    assert str(error.value) == f"{WORKFLOW_NAME}: node 'lint': harness claude has no home mount"


def test_a_second_agent_node_of_one_harness_is_checked_against_its_own_mounts(
    project: Path, tmp_path: Path
) -> None:
    install_directory = Path(os.path.realpath(tmp_path)) / "harness" / "install"
    install_directory.mkdir(parents=True)
    executable = install_directory / "claude"
    executable.write_text("#!/bin/sh\n")
    executable.chmod(0o755)
    claude_home_source = tmp_path / "claude-home"
    claude_home_source.mkdir()
    claude_home_mount = Mount(
        str(claude_home_source), str(claude_home_source), read_only=False, home="claude"
    )
    user_configuration = build_user_configuration(
        {"claude-home": claude_home_mount, "install": build_mount(install_directory)}
    )
    user_configuration = replace(
        user_configuration,
        harness_commands={**user_configuration.harness_commands, "claude": [str(executable)]},
    )
    workflow = write_then_load_workflow(
        project,
        "fan_agents",
        {
            "nodes.lint": {
                "agent": "linter",
                "outcomes": ["pass", "fail"],
                "access": ["claude-home", "install"],
            },
            "nodes.review": {
                "agent": "reviewer",
                "outcomes": ["pass", "fail"],
                "access": ["claude-home"],
            },
        },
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
        f"{WORKFLOW_NAME}: node 'review': harness claude executable {executable} is in no mount"
    )


@pytest.mark.parametrize(
    ("destinations_and_homes", "groups", "access", "expected_variables"),
    [
        (
            {"claude-home": ("/srv/claude-home", "claude")},
            {},
            ["claude-home"],
            {"CLAUDE_CONFIG_DIR": "/srv/claude-home"},
        ),
        ({"claude-home": ("<home>/.claude", "claude")}, {}, ["claude-home"], {}),
        (
            {"codex-home": ("<home>/codex-home", "codex")},
            {},
            ["codex-home"],
            {"CODEX_HOME": "<home>/codex-home"},
        ),
        ({"pi-home": ("<home>/.pi/agent", "pi")}, {}, ["pi-home"], {}),
        (
            {"claude-home": ("<home>/.codex", "claude")},
            {},
            ["claude-home"],
            {"CLAUDE_CONFIG_DIR": "<home>/.codex"},
        ),
        (
            {
                "claude-home": ("/srv/claude-home", "claude"),
                "codex-home": ("/srv/codex-home", "codex"),
            },
            {"homes": ["claude-home", "codex-home"]},
            ["homes"],
            {"CLAUDE_CONFIG_DIR": "/srv/claude-home", "CODEX_HOME": "/srv/codex-home"},
        ),
        ({"data": ("/srv/data", None)}, {}, ["data"], {}),
        ({}, {}, ["claude-home"], {}),
        ({"claude-home": ("/srv/claude-home", "claude")}, {}, [], {}),
    ],
    ids=[
        "claude-home-outside-the-default-home",
        "claude-home-at-the-default-home",
        "codex-home-below-the-home-directory",
        "pi-home-at-the-default-home",
        "claude-home-at-the-default-home-of-codex",
        "home-mounts-of-two-harnesses-through-a-group",
        "mount-without-home",
        "skipped-mount-absent-from-the-resolved-mounts",
        "home-mount-outside-the-access",
    ],
)
def test_list_home_variables_sets_the_home_variable_of_each_home_mount_unless_it_is_at_the_default_home(
    tmp_path: Path,
    home: Path,
    destinations_and_homes: dict[str, tuple[str, str | None]],
    groups: dict[str, list[str]],
    access: list[str],
    expected_variables: dict[str, str],
) -> None:
    user_configuration = replace(
        build_user_configuration(
            {
                name: Mount(
                    str(tmp_path / name),
                    destination.replace("<home>", str(home)),
                    read_only=False,
                    home=harness,
                )
                for name, (destination, harness) in destinations_and_homes.items()
            }
        ),
        groups=groups,
    )

    home_variables = list_home_variables(user_configuration, access)

    assert home_variables == {
        name: value.replace("<home>", str(home)) for name, value in expected_variables.items()
    }

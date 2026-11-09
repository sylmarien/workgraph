"""Tests for the start check of a podman run, called through `check_node_access` without a run."""

import re
import sys
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from pathlib import Path

import pytest

from tests.helpers import write_script, write_user_configuration, write_workflow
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
            WORKFLOW_NAME, workflow, user_configuration, str(project / ".workgraph" / "run")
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
            WORKFLOW_NAME, workflow, user_configuration, str(project / ".workgraph" / "run")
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
        check_node_access(WORKFLOW_NAME, workflow, user_configuration, str(run_record_directory))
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
            WORKFLOW_NAME, workflow, user_configuration, str(project / ".workgraph" / "run")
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
    check_node_access(
        WORKFLOW_NAME, workflow, user_configuration, str(project / ".workgraph" / "run")
    )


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
    user_configuration = build_user_configuration(
        {"cache": build_mount(cache_source, destination=str(build_destination(project, home)))}
    )
    workflow = write_then_load_workflow(project, "command_with_access", CACHE_ACCESS)
    check_node_access(
        WORKFLOW_NAME, workflow, user_configuration, str(project / ".workgraph" / "run")
    )


def test_a_name_listed_twice_counts_once(project: Path, tmp_path: Path) -> None:
    cache_source = tmp_path / "cache-source"
    cache_source.mkdir()
    user_configuration = build_user_configuration({"cache": build_mount(cache_source)})
    workflow = write_then_load_workflow(
        project, "command_with_access", {"nodes.check.access": ["cache", "cache"]}
    )
    check_node_access(
        WORKFLOW_NAME, workflow, user_configuration, str(project / ".workgraph" / "run")
    )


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
            WORKFLOW_NAME, workflow, user_configuration, str(project / ".workgraph" / "run")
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
    check_node_access(
        WORKFLOW_NAME, workflow, user_configuration, str(project / ".workgraph" / "run")
    )


@pytest.mark.parametrize(
    ("overrides", "build_expectation"),
    [
        (
            {"nodes.check.access": None},
            lambda message: pytest.raises(SandboxingError, match=rf"\A{re.escape(message)}\Z"),
        ),
        ({}, lambda message: nullcontext()),
    ],
    ids=["no-access-on-the-node", "an-empty-access-on-the-node"],
)
def test_a_node_without_access_takes_the_defaults_access(
    project: Path,
    tmp_path: Path,
    overrides: dict[str, object],
    build_expectation: Callable[[str], AbstractContextManager[object]],
) -> None:
    missing_source = tmp_path / "cache-missing-source"
    user_configuration = build_user_configuration({"cache": build_mount(missing_source)})
    workflow = write_then_load_workflow(project, "defaults_access", overrides)
    missing_source_message = (
        f"{WORKFLOW_NAME}: node 'check': mount 'cache': source {missing_source} is missing"
    )
    with build_expectation(missing_source_message):
        check_node_access(
            WORKFLOW_NAME, workflow, user_configuration, str(project / ".workgraph" / "run")
        )

"""Sandboxing with podman: the start check of a run and the container of a node run."""

import os
import shutil
import subprocess
import sys
from contextlib import suppress
from dataclasses import dataclass, replace
from pathlib import Path
from typing import NamedTuple, cast

from workgraph.git import read_git_output, read_run_git_directory
from workgraph.harness import find_harness
from workgraph.user_configuration import Mount, UserConfiguration
from workgraph.workflow import (
    NodeDefinition,
    WorkflowDefinition,
    find_node_kind,
    resolve_access,
    resolve_agent_settings,
)

NODE_RUN_FILE_VARIABLES = ("WORKGRAPH_STORE", "WORKGRAPH_HANDOFF", "WORKGRAPH_INSTRUCTION")


class SandboxingError(Exception):
    """The start check or the podman check failed; run and resume refuse to start."""


@dataclass(frozen=True)
class ContainerMount:
    """A mount of the container: a bind mount of the source, or an empty tmpfs when the source is None."""

    source: str | None
    destination: str
    read_only: bool


class RunGitSource(NamedTuple):
    """The path that "@tree" or "@git" resolves to, or the description of its missing source."""

    path: str | None
    missing_source_description: str | None


class StartCheckResult(NamedTuple):
    """The mounts and the harness commands of the start check.

    The mounts are keyed by catalog name. The skipped mounts are the optional mounts with a
    missing source, as the user configuration file built them, in the order the check first meets
    them. The resolved harness commands are keyed by the harness that an agent node uses. Each
    holds the real path of the executable, then the leading arguments of the harness command.
    """

    resolved_mounts: dict[str, Mount]
    skipped_mounts: dict[str, Mount]
    resolved_harness_commands: dict[str, list[str]]


def check_podman_on_path() -> None:
    """Raise SandboxingError unless podman resolves through PATH."""
    if shutil.which("podman") is None:
        raise SandboxingError('sandboxing "podman" needs podman on PATH')


def _run_podman_quietly(*podman_arguments: str) -> int:
    """Run podman with the arguments, with no stdin and no output, and return its exit code."""
    return subprocess.run(
        ["podman", *podman_arguments],
        check=False,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    ).returncode


def remove_container(container_name: str) -> None:
    """Force-remove the container with no grace period; a failed removal is no error."""
    with suppress(OSError):
        _run_podman_quietly("rm", "-f", "-t0", container_name)


def run_start_check(
    workflow_name: str,
    workflow: WorkflowDefinition,
    user_configuration: UserConfiguration,
    target_directory: str,
    run_record_directory: str,
) -> StartCheckResult:
    """Raise SandboxingError unless the podman image exists and the access of every node can mount.

    It returns the resolved mounts, the skipped mounts, and the resolved harness commands.
    """
    image = cast(str, user_configuration.podman_image)
    if _run_podman_quietly("image", "exists", image) != 0:
        raise SandboxingError(f"image {image} is not present; pull it with podman pull {image}")
    return check_node_access(
        workflow_name, workflow, user_configuration, target_directory, run_record_directory
    )


def check_node_access(
    workflow_name: str,
    workflow: WorkflowDefinition,
    user_configuration: UserConfiguration,
    target_directory: str,
    run_record_directory: str,
) -> StartCheckResult:
    """Raise SandboxingError unless the access of every agent node, command node, and script node can mount.

    It expands the groups of each access, visits the nodes in file order and the names of each
    expanded access in list order. It returns the resolved mounts and the skipped mounts of those
    nodes, and the resolved harness command of each harness that an agent node uses.
    """
    run_git_sources = _resolve_run_git_sources(target_directory)
    resolved_mounts: dict[str, Mount] = {}
    skipped_mounts: dict[str, Mount] = {}
    resolved_harness_commands: dict[str, list[str]] = {}
    for node_name, node_definition in workflow["nodes"].items():
        node_kind = find_node_kind(node_definition)
        if node_kind in ("agent", "command"):
            message_prefix = f"{workflow_name}: node '{node_name}': "
            access_names = _expand_groups(
                resolve_access(node_definition, workflow["defaults"]), user_configuration.groups
            )
            node_mounts = _check_node_mounts(
                message_prefix,
                access_names,
                user_configuration.mounts,
                run_git_sources,
                _get_script_node_paths(node_definition),
                run_record_directory,
            )
            if node_kind == "agent":
                harness_name = resolve_agent_settings(node_definition, workflow["defaults"])[
                    "harness"
                ]
                _check_agent_node_harness(
                    message_prefix,
                    harness_name,
                    node_mounts,
                    user_configuration.harness_commands[harness_name],
                    target_directory,
                    resolved_harness_commands,
                )
            resolved_mounts.update(node_mounts)
            for access_name in access_names:
                if access_name not in node_mounts:
                    skipped_mounts.setdefault(access_name, user_configuration.mounts[access_name])
    return StartCheckResult(resolved_mounts, skipped_mounts, resolved_harness_commands)


def _check_agent_node_harness(
    message_prefix: str,
    harness_name: str,
    node_mounts: dict[str, Mount],
    harness_command: list[str],
    target_directory: str,
    resolved_harness_commands: dict[str, list[str]],
) -> None:
    """Raise SandboxingError unless the mounts of an agent node hold a home mount of its harness and its executable.

    It resolves the executable of each harness once and keeps the resolved harness command in
    resolved_harness_commands.
    """
    if all(mount.home != harness_name for mount in node_mounts.values()):
        raise SandboxingError(f"{message_prefix}harness {harness_name} has no home mount")
    if harness_name not in resolved_harness_commands:
        executable, *leading_arguments = harness_command
        resolved_executable = shutil.which(
            os.path.join(target_directory, executable) if "/" in executable else executable
        )
        if resolved_executable is None:
            raise SandboxingError(
                f"{message_prefix}harness {harness_name} executable {executable} is missing"
            )
        resolved_harness_commands[harness_name] = [
            os.path.realpath(resolved_executable),
            *leading_arguments,
        ]
    real_path = resolved_harness_commands[harness_name][0]
    if not any(_is_at_or_inside(real_path, mount.destination) for mount in node_mounts.values()):
        raise SandboxingError(
            f"{message_prefix}harness {harness_name} executable {real_path} is in no mount"
        )


def _expand_groups(access_names: list[str], groups: dict[str, list[str]]) -> list[str]:
    """Replace each group with its members in list order and keep each name once, at its first place.

    It expands a nested group the same way and assumes groups that passed the file check.
    """
    expanded_names = [
        expanded_name
        for access_name in access_names
        for expanded_name in (
            _expand_groups(groups[access_name], groups) if access_name in groups else [access_name]
        )
    ]
    return list(dict.fromkeys(expanded_names))


def _resolve_run_git_sources(target_directory: str) -> dict[str, RunGitSource]:
    """Map "@tree" to the run working tree and "@git" to the run git directory."""
    directory = Path(target_directory)
    run_git_paths = {
        "@tree": read_git_output(directory, "rev-parse", "--show-toplevel"),
        "@git": read_run_git_directory(directory),
    }
    return {
        source: RunGitSource(None, f"source {source}: {target_directory} is in no git working tree")
        if run_git_path is None
        else RunGitSource(os.path.normpath(run_git_path), None)
        for source, run_git_path in run_git_paths.items()
    }


def _check_node_mounts(
    message_prefix: str,
    access_names: list[str],
    mounts: dict[str, Mount],
    run_git_sources: dict[str, RunGitSource],
    script_node_paths: set[str],
    run_record_directory: str,
) -> dict[str, Mount]:
    """Raise SandboxingError unless every access name of a node names a mount that can mount.

    It returns the resolved mounts of the access in access order, without the skipped mounts.
    """
    access_name_by_destination: dict[str, str] = {}
    access_name_by_home: dict[str, str] = {}
    checked_mounts: dict[str, Mount] = {}
    for access_name in access_names:
        mount = mounts.get(access_name)
        if mount is None:
            raise SandboxingError(
                f"{message_prefix}access name '{access_name}' is not in the catalog"
            )
        missing_source_description = None
        if mount.source in run_git_sources:
            run_git_path, missing_source_description = run_git_sources[mount.source]
            if run_git_path is not None:
                mount = replace(mount, source=run_git_path, destination=run_git_path)
        if missing_source_description is None and not os.path.exists(mount.source):
            missing_source_description = f"source {mount.source} is missing"
        if missing_source_description is not None:
            if not mount.optional:
                raise SandboxingError(
                    f"{message_prefix}mount '{access_name}': {missing_source_description}"
                )
            continue
        destination = mount.destination
        if destination in access_name_by_destination:
            raise SandboxingError(
                f"{message_prefix}mounts '{access_name_by_destination[destination]}' "
                f"and '{access_name}' have the same destination {destination}"
            )
        access_name_by_destination[destination] = access_name
        if destination in script_node_paths or _is_at_or_inside(destination, run_record_directory):
            raise SandboxingError(
                f"{message_prefix}mount '{access_name}': "
                f"destination {destination} is provided by workgraph"
            )
        if mount.home is not None:
            if mount.home in access_name_by_home:
                raise SandboxingError(
                    f"{message_prefix}mounts '{access_name_by_home[mount.home]}' "
                    f"and '{access_name}' are both the {mount.home} home"
                )
            access_name_by_home[mount.home] = access_name
        checked_mounts[access_name] = mount
    _check_mount_points(message_prefix, checked_mounts)
    return checked_mounts


def _check_mount_points(message_prefix: str, node_mounts: dict[str, Mount]) -> None:
    """Raise SandboxingError when the host lacks the mount point of a mount inside another mount.

    It tests each mount against the mounts whose destination contains its destination, in access
    order, at the path under the source of the containing mount.
    """
    for inner_name, inner_mount in node_mounts.items():
        for outer_name, outer_mount in node_mounts.items():
            if inner_mount.destination != outer_mount.destination and _is_at_or_inside(
                inner_mount.destination, outer_mount.destination
            ):
                host_path = os.path.join(
                    outer_mount.source,
                    os.path.relpath(inner_mount.destination, outer_mount.destination),
                )
                if not os.path.exists(host_path):
                    access_mode = "read-only" if outer_mount.read_only else "read-write"
                    raise SandboxingError(
                        f"{message_prefix}mount '{inner_name}': mount point {host_path} "
                        f"does not exist inside {access_mode} mount '{outer_name}'"
                    )


def _get_script_node_paths(node_definition: NodeDefinition) -> set[str]:
    """Return the interpreter and script paths that workgraph mounts for a script node."""
    if "script_path" not in node_definition:
        return set()
    return {
        os.path.normpath(path)
        for path in (*_get_interpreter_paths(), node_definition["script_path"])
    }


def _get_interpreter_paths() -> list[str]:
    """Return each distinct path of the interpreter that runs workgraph."""
    return list(dict.fromkeys((sys.prefix, sys.base_prefix, sys.base_exec_prefix)))


def _is_at_or_inside(path: str, directory: str) -> bool:
    return os.path.commonpath([path, directory]) == directory


def _list_node_run_file_variables(env: dict[str, str]) -> list[str]:
    """Return the names of NODE_RUN_FILE_VARIABLES that env holds."""
    return [name for name in NODE_RUN_FILE_VARIABLES if name in env]


def _list_access_mounts(user_configuration: UserConfiguration, access: list[str]) -> list[Mount]:
    """Return the mounts of the expanded access in order, without an expanded name that has no mount.

    An expanded name that the user configuration has no mount for is a skipped mount.
    """
    return [
        mount
        for name in _expand_groups(access, user_configuration.groups)
        if (mount := user_configuration.mounts.get(name)) is not None
    ]


def list_home_variables(user_configuration: UserConfiguration, access: list[str]) -> dict[str, str]:
    """Map the home variable of each home mount of the access to its destination.

    It leaves out a home mount at the default harness home of its harness.
    """
    home_variables: dict[str, str] = {}
    for mount in _list_access_mounts(user_configuration, access):
        if mount.home is not None:
            harness = find_harness(mount.home)
            if mount.destination != os.path.normpath(os.path.expanduser(harness.DEFAULT_HOME)):
                home_variables[harness.HOME_VARIABLE] = mount.destination
    return home_variables


def find_home_mount_source(
    user_configuration: UserConfiguration, access: list[str], harness_name: str
) -> Path:
    """Return the source of the first mount of the expanded access that is the home mount of the harness.

    It assumes an access that passed the start check, so the access holds that home mount.
    """
    return Path(
        next(
            mount.source
            for mount in _list_access_mounts(user_configuration, access)
            if mount.home == harness_name
        )
    )


def list_container_mounts(
    user_configuration: UserConfiguration,
    access: list[str],
    env: dict[str, str],
    script_path: str | None,
    outcome_schema_path: str | None,
    target_directory: str,
    home_directory: Path,
) -> list[ContainerMount]:
    """Return the mounts of the access, the home directory, the read-only paths, then the empty tmpfs.

    It expands the groups of the access and mounts the expanded names in order. It leaves out an
    expanded name that the user configuration has no mount for, a skipped mount.
    The home directory is read-write at the host home path unless a mount of the access has that
    destination. The read-only paths are the paths that the node run file variables of env name,
    the interpreter paths and the script path of a script node, then the outcome schema path. The
    tmpfs is at the target directory unless a mount of the access has it or an ancestor as
    destination, or it is the host home path.
    """
    access_container_mounts = [
        ContainerMount(mount.source, mount.destination, mount.read_only)
        for mount in _list_access_mounts(user_configuration, access)
    ]
    access_destinations = [
        container_mount.destination for container_mount in access_container_mounts
    ]
    host_home_path = os.path.expanduser("~")
    normalized_host_home_path = os.path.normpath(host_home_path)
    home_container_mounts = (
        []
        if normalized_host_home_path in access_destinations
        else [ContainerMount(str(home_directory), host_home_path, False)]
    )
    read_only_paths = [env[name] for name in _list_node_run_file_variables(env)]
    if script_path is not None:
        read_only_paths += [*_get_interpreter_paths(), script_path]
    if outcome_schema_path is not None:
        read_only_paths.append(outcome_schema_path)
    target_directory_is_host_home_path = target_directory == normalized_host_home_path
    target_directory_is_mounted = any(
        _is_at_or_inside(target_directory, destination) for destination in access_destinations
    )
    tmpfs_container_mounts = (
        []
        if target_directory_is_host_home_path or target_directory_is_mounted
        else [ContainerMount(None, target_directory, False)]
    )
    return [
        *access_container_mounts,
        *home_container_mounts,
        *(ContainerMount(path, path, True) for path in read_only_paths),
        *tmpfs_container_mounts,
    ]


def create_home_directory(home_directory: Path, container_mounts: list[ContainerMount]) -> None:
    """Create the home directory when a mount has it as source, and in it the mount points under the host home path."""
    home_source = str(home_directory)
    if not any(container_mount.source == home_source for container_mount in container_mounts):
        return
    home_directory.mkdir()
    host_home_path = os.path.expanduser("~")
    for container_mount in container_mounts:
        destination = container_mount.destination
        if destination != host_home_path and _is_at_or_inside(destination, host_home_path):
            mount_point = home_directory / os.path.relpath(destination, host_home_path)
            if container_mount.source is not None and os.path.isfile(container_mount.source):
                mount_point.parent.mkdir(parents=True, exist_ok=True)
                mount_point.touch()
            else:
                mount_point.mkdir(parents=True, exist_ok=True)


def build_podman_argv(
    container_name: str,
    node_run_name: str,
    user_configuration: UserConfiguration,
    target_directory: str,
    container_mounts: list[ContainerMount],
    env: dict[str, str],
    home_variables: dict[str, str],
    command_argv: list[str],
    *,
    interactive: bool,
) -> list[str]:
    """Return the podman run command that runs command_argv in a container with the mounts.

    An interactive container passes the stdin of the podman process to command_argv.
    """
    return [
        "podman",
        "run",
        "--rm",
        "--init",
        *(["--interactive"] if interactive else []),
        "--userns=keep-id",
        "--pull",
        "never",
        "--name",
        container_name,
        "--label",
        f"workgraph.directory={target_directory}",
        "--label",
        f"workgraph.node-run={node_run_name}",
        *(
            ["--security-opt", "label=disable"]
            if user_configuration.podman_selinux == "disabled"
            else []
        ),
        "--network",
        "none",
        "--workdir",
        target_directory,
        *(
            argument
            for container_mount in container_mounts
            for argument in ("--mount", _format_mount_option(container_mount))
        ),
        *(
            argument
            for name in ("HOME", "PATH", *home_variables, *_list_node_run_file_variables(env))
            for argument in ("--env", name)
        ),
        cast(str, user_configuration.podman_image),
        *command_argv,
    ]


def _format_mount_option(container_mount: ContainerMount) -> str:
    # shortcut: a path with a comma breaks the --mount value, quote the fields when a user needs one
    if container_mount.source is None:
        return f"type=tmpfs,destination={container_mount.destination},U=true"
    read_only = ",ro=true" if container_mount.read_only else ""
    return (
        f"type=bind,source={container_mount.source},"
        f"destination={container_mount.destination}{read_only}"
    )

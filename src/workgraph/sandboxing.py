"""Sandboxing with podman: the start check of a run and the container of a command node run."""

import os
import shutil
import subprocess
import sys
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from workgraph.user_configuration import Mount, UserConfiguration
from workgraph.workflow import NodeDefinition, WorkflowDefinition, find_node_kind, resolve_access

NODE_RUN_FILE_VARIABLES = ("WORKGRAPH_STORE", "WORKGRAPH_HANDOFF", "WORKGRAPH_INSTRUCTION")


class SandboxingError(Exception):
    """The start check or the podman check failed; run and resume refuse to start."""


@dataclass(frozen=True)
class ContainerMount:
    """A mount of the container: a bind mount of the source, or an empty tmpfs when the source is None."""

    source: str | None
    destination: str
    read_only: bool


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
    run_record_directory: str,
) -> None:
    """Raise SandboxingError unless the podman image exists and the access of every node can mount."""
    image = cast(str, user_configuration.podman_image)
    if _run_podman_quietly("image", "exists", image) != 0:
        raise SandboxingError(f"image {image} is not present; pull it with podman pull {image}")
    check_node_access(workflow_name, workflow, user_configuration, run_record_directory)


def check_node_access(
    workflow_name: str,
    workflow: WorkflowDefinition,
    user_configuration: UserConfiguration,
    run_record_directory: str,
) -> None:
    """Raise SandboxingError unless the access of every command node and script node can mount.

    It visits the nodes in file order and the names of each access in list order.
    """
    for node_name, node_definition in workflow["nodes"].items():
        if find_node_kind(node_definition) == "command":
            _check_node_mounts(
                f"{workflow_name}: node '{node_name}': ",
                resolve_access(node_definition, workflow["defaults"]),
                user_configuration.mounts,
                _get_script_node_paths(node_definition),
                run_record_directory,
            )


def _check_node_mounts(
    message_prefix: str,
    access_names: list[str],
    mounts: dict[str, Mount],
    script_node_paths: set[str],
    run_record_directory: str,
) -> None:
    """Raise SandboxingError unless every access name of a node names a mount that can mount."""
    access_name_by_destination: dict[str, str] = {}
    for access_name in access_names:
        mount = mounts.get(access_name)
        if mount is None:
            raise SandboxingError(
                f"{message_prefix}access name '{access_name}' is not in the catalog"
            )
        if not os.path.exists(mount.source):
            raise SandboxingError(
                f"{message_prefix}mount '{access_name}': source {mount.source} is missing"
            )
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


def list_container_mounts(
    user_configuration: UserConfiguration,
    access: list[str],
    env: dict[str, str],
    script_path: str | None,
    target_directory: str,
    home_directory: Path,
) -> list[ContainerMount]:
    """Return the mounts of the access, the home directory, the read-only paths, then the empty tmpfs.

    The home directory is read-write at the host home path unless a mount of the access has that
    destination. The tmpfs is at the target directory unless a mount of the access has it or an
    ancestor as destination, or it is the host home path.
    """
    access_container_mounts = [
        ContainerMount(mount.source, mount.destination, mount.read_only)
        for mount in (user_configuration.mounts[name] for name in access)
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
    command_argv: list[str],
) -> list[str]:
    """Return the podman run command that runs command_argv in a container with the mounts."""
    return [
        "podman",
        "run",
        "--rm",
        "--init",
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
            for name in ("HOME", "PATH", *_list_node_run_file_variables(env))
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

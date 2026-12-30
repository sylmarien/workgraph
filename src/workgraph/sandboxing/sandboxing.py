"""Sandboxing with podman: the start check of a run and the container of a node run."""

import errno
import glob
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Iterable
from contextlib import suppress
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, NamedTuple, cast

from workgraph.git import read_git_output, read_run_git_directory
from workgraph.harness.harness import find_harness, resolve_default_home
from workgraph.sandboxing.proxy import list_pinned_ports
from workgraph.user_configuration import (
    Mount,
    NetworkRule,
    ResolvedVariableEntry,
    UserConfiguration,
    VariableEntry,
)
from workgraph.validation import is_run_mount_source
from workgraph.workflow import (
    NodeDefinition,
    WorkflowDefinition,
    find_node_kind,
    resolve_access,
    resolve_agent_settings,
)

NODE_RUN_FILE_VARIABLES = ("WORKGRAPH_STORE", "WORKGRAPH_HANDOFF", "WORKGRAPH_INSTRUCTION")
_MAX_ENV_FILE_LINE_BYTES = 65535
_NETWORK_HOOK_PATH = Path(__file__).with_name("network_hook.py")


class SandboxingError(Exception):
    """The start check, the podman check, or the step before a spawn in a container failed.

    run and resume refuse to start after a failed check. The node run ends with a spawn failure
    after a failed step before its spawn.
    """


@dataclass(frozen=True)
class _ContainerMount:
    """A mount of the container: a bind mount of the source, or an empty tmpfs when the source is None."""

    source: str | None
    destination: str
    read_only: bool


class _PreparedEntry(NamedTuple):
    """An entry of a prepared mount: its path relative to the source, and its copy."""

    path: str
    copy: bool


@dataclass(frozen=True)
class PreparedDirectory:
    """The prepared directory of a prepared mount: its path, its entries, and the directories workgraph creates.

    The entries and the created directories are sorted by path. A file source is the single
    entry ".".
    """

    path: str
    entries: tuple[_PreparedEntry, ...]
    created_directories: tuple[str, ...]

    def has_file_source(self) -> bool:
        """Return whether the source of the prepared mount is a file."""
        return [entry.path for entry in self.entries] == ["."]

    def holds_path(self, relative_path: str) -> bool:
        """Return whether the path is a created directory, or is at or inside an entry."""
        return relative_path in self.created_directories or any(
            _is_at_or_inside(relative_path, entry.path) for entry in self.entries
        )


class _ReadOnlyPathComponent(NamedTuple):
    """An ancestor of a read-only path or the read-only path itself: its host path and its destination."""

    read_only_path: str
    host_path: str
    destination: str
    is_ancestor: bool


class SkippedVariable(NamedTuple):
    """A variable that an optional variable entry skips: the entry, the variable, and its host variable."""

    entry: str
    variable: str
    source: str


class LeftoverContainer(NamedTuple):
    """A container that a killed run left: its name and the node run in its label, or None."""

    name: str
    node_run: str | None


class _StartCheckResult(NamedTuple):
    """The mounts, the harness commands, the variable entries, and the seccomp profile of the start check.

    The mounts are keyed by catalog name. The skipped mounts are the optional mounts with a
    missing source, as the configuration files built them, in the order the check first meets
    them. The resolved harness commands are keyed by the harness that an agent node uses. Each
    holds the real path of the executable, then the leading arguments of the harness command. The
    resolved variables are keyed by catalog name. The seccomp profile is the JSON text of the
    profile of the containers of the node runs.
    """

    resolved_mounts: dict[str, Mount]
    skipped_mounts: dict[str, Mount]
    resolved_harness_commands: dict[str, list[str]]
    resolved_variables: dict[str, ResolvedVariableEntry]
    skipped_variables: list[SkippedVariable]
    seccomp_profile: str


def check_podman_on_path() -> None:
    """Raise SandboxingError unless podman resolves through PATH."""
    if shutil.which("podman") is None:
        raise SandboxingError('sandboxing "podman" needs podman on PATH')


def _run_podman(
    *podman_arguments: str, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[bytes]:
    """Run podman in env with the arguments, with no stdin, and capture its stdout.

    env defaults to workgraph's environment. It discards the stderr of podman. podman runs in a new
    session, so a signal to the process group of workgraph does not reach it.
    """
    return subprocess.run(
        ["podman", *podman_arguments],
        check=False,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def _run_checked_podman(failure: str, *podman_arguments: str) -> bytes:
    """Run podman with the arguments and return its stdout.

    Raise SandboxingError `<failure>: podman <first argument> exited with code <code>` when podman
    exits non-zero.
    """
    completed_process = _run_podman(*podman_arguments)
    if completed_process.returncode != 0:
        raise SandboxingError(
            f"{failure}: podman {podman_arguments[0]} exited with code {completed_process.returncode}"
        )
    return completed_process.stdout


def remove_container(container_name: str, env: dict[str, str] | None) -> None:
    """Force-remove the container with podman in env and no grace period; a failed removal is no error.

    env is the environment of the podman run process, so the removal reaches the same podman and store.
    """
    with suppress(OSError):
        _run_podman("rm", "-f", "-t0", container_name, env=env)


def remove_leftover_containers(target_directory: str) -> list[LeftoverContainer]:
    """Force-remove the containers labelled with the target directory and return them in removal order.

    Raise SandboxingError when podman ps exits non-zero, and at the first podman rm that exits
    non-zero, which removes no further container.
    """
    listing = _run_checked_podman(
        "cannot list leftover containers",
        "ps",
        "--all",
        "--filter",
        f"label=workgraph.directory={target_directory}",
        "--format",
        "json",
    )
    leftover_containers = [
        LeftoverContainer(entry["Names"][0], entry["Labels"].get("workgraph.node-run"))
        for entry in json.loads(listing)
    ]
    for leftover_container in leftover_containers:
        _run_checked_podman(
            f"cannot remove leftover container {leftover_container.name}",
            "rm",
            "-f",
            "-t0",
            leftover_container.name,
        )
    return leftover_containers


def run_start_check(
    workflow_name: str,
    workflow: WorkflowDefinition,
    user_configuration: UserConfiguration,
    target_directory: str,
    run_state_directory: str,
) -> _StartCheckResult:
    """Raise SandboxingError unless the image exists, the profile builds, and every access can mount.

    It returns the resolved mounts, the skipped mounts, the resolved harness commands, the resolved
    variable entries, the skipped variables, and the seccomp profile of the node runs.
    target_directory is a real path, and run_state_directory is .workgraph/run-state below the
    absolute path of the target directory.
    """
    image = cast(str, user_configuration.podman_image)
    if _run_podman("image", "exists", image).returncode != 0:
        raise SandboxingError(f"image {image} is not present; pull it with podman pull {image}")
    return _check_node_access(
        workflow_name,
        workflow,
        user_configuration,
        target_directory,
        run_state_directory,
        _build_seccomp_profile(),
    )


def _find_default_seccomp_profile_path() -> str:
    """Return the path of the default seccomp profile that `podman info` names."""
    podman_info_output = _run_checked_podman(
        "cannot find the default seccomp profile",
        "info",
        "--format",
        "{{.Host.Security.SECCOMPProfilePath}}",
    )
    profile_path = os.fsdecode(podman_info_output.removesuffix(b"\n"))
    if profile_path in ("", "unconfined"):
        raise SandboxingError(
            "podman has no default seccomp profile file; "
            "set seccomp_profile in containers.conf to a profile file"
        )
    return profile_path


def _build_seccomp_profile() -> str:
    """Return the default seccomp profile of podman with one rule that refuses keyctl with ENOSYS."""
    profile_path = _find_default_seccomp_profile_path()
    unreadable_message = f"cannot read the default seccomp profile {profile_path}: "
    try:
        profile = json.loads(Path(profile_path).read_bytes())
    except OSError as error:
        raise SandboxingError(f"{unreadable_message}{error.strerror}") from error
    except ValueError:
        profile = None
    if not isinstance(profile, dict):
        raise SandboxingError(f"{unreadable_message}not a JSON object")
    profile["syscalls"] = [
        *_remove_keyctl_from_rules(profile.get("syscalls", [])),
        {"names": ["keyctl"], "action": "SCMP_ACT_ERRNO", "errnoRet": errno.ENOSYS},
    ]
    return json.dumps(profile)


def _remove_keyctl_from_rules(syscall_rules: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return the rules without keyctl, and without a rule that names no other system call."""
    kept_rules = []
    for rule in syscall_rules:
        if rule.get("name") == "keyctl":
            continue
        if "keyctl" in rule.get("names", []):
            other_names = [name for name in rule["names"] if name != "keyctl"]
            if not other_names:
                continue
            rule = {**rule, "names": other_names}
        kept_rules.append(rule)
    return kept_rules


def _check_node_access(
    workflow_name: str,
    workflow: WorkflowDefinition,
    user_configuration: UserConfiguration,
    target_directory: str,
    run_state_directory: str,
    seccomp_profile: str,
) -> _StartCheckResult:
    """Raise SandboxingError unless the access of every agent node, command node, and script node can mount.

    It expands the groups of each access, visits the nodes in file order and the names of each
    expanded access in list order. It returns the resolved mounts and the skipped mounts of those
    nodes, the resolved harness command of each harness that an agent node uses, and the resolved
    variable entries of those nodes. The result also holds the seccomp profile.
    """
    run_git_paths = _read_run_git_paths(target_directory)
    resolved_mounts: dict[str, Mount] = {}
    skipped_mounts: dict[str, Mount] = {}
    resolved_harness_commands: dict[str, list[str]] = {}
    resolved_variables: dict[str, ResolvedVariableEntry] = {}
    skipped_variables: list[SkippedVariable] = []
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
                user_configuration,
                run_git_paths,
                target_directory,
                _get_script_node_paths(node_definition),
                run_state_directory,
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
            _check_node_variables(
                message_prefix,
                access_names,
                user_configuration.variables,
                resolved_variables,
                skipped_variables,
            )
            resolved_mounts.update(node_mounts)
            for access_name in access_names:
                mount = user_configuration.mounts.get(access_name)
                if mount is not None and access_name not in node_mounts:
                    skipped_mounts.setdefault(access_name, mount)
    return _StartCheckResult(
        resolved_mounts,
        skipped_mounts,
        resolved_harness_commands,
        resolved_variables,
        skipped_variables,
        seccomp_profile,
    )


def _check_node_variables(
    message_prefix: str,
    access_names: list[str],
    variables: dict[str, VariableEntry],
    resolved_variables: dict[str, ResolvedVariableEntry],
    skipped_variables: list[SkippedVariable],
) -> None:
    """Raise SandboxingError for a variable that two variable entries of an access set, and for a missing host variable.

    It also raises it for a resolved value that holds a line break, and for a variable line
    `<variable>=<value>` longer than _MAX_ENV_FILE_LINE_BYTES bytes, which are the two tests of rule 3
    of the variable rules.
    It keeps each variable entry of the access in resolved_variables, with each host variable
    replaced by its value. An optional entry skips a missing host variable, and the check appends
    it to skipped_variables once.
    """
    entry_name_by_variable: dict[str, str] = {}
    for access_name in access_names:
        entry = variables.get(access_name)
        if entry is None:
            continue
        resolved_values: dict[str, str] = {}
        for variable, value in entry.variables.items():
            if variable in entry_name_by_variable:
                raise SandboxingError(
                    f"{message_prefix}variable {variable} is set by "
                    f"'{entry_name_by_variable[variable]}' and '{access_name}'"
                )
            entry_name_by_variable[variable] = access_name
            if isinstance(value, str):
                resolved_value = value
            elif value.name in os.environ:
                resolved_value = os.environ[value.name]
            elif not entry.optional:
                raise SandboxingError(f"{message_prefix}host variable {value.name} is not set")
            else:
                skipped_variable = SkippedVariable(access_name, variable, value.name)
                if skipped_variable not in skipped_variables:
                    skipped_variables.append(skipped_variable)
                continue
            if "\n" in resolved_value or "\r" in resolved_value:
                raise SandboxingError(
                    f"{message_prefix}variable {variable} of '{access_name}' holds a line break"
                )
            if len(os.fsencode(f"{variable}={resolved_value}")) > _MAX_ENV_FILE_LINE_BYTES:
                raise SandboxingError(
                    f"{message_prefix}variable {variable} of '{access_name}' "
                    f"is longer than {_MAX_ENV_FILE_LINE_BYTES} bytes"
                )
            resolved_values[variable] = resolved_value
        resolved_variables[access_name] = ResolvedVariableEntry(resolved_values)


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


def _read_run_git_paths(target_directory: str) -> dict[str, str | Path | None]:
    """Map "@tree" to the run working tree and "@git" to the run git directory, or None on failure."""
    directory = Path(target_directory)
    return {
        "@tree": read_git_output(directory, "rev-parse", "--show-toplevel"),
        "@git": read_run_git_directory(directory),
    }


def _resolve_run_git_path(source: str, run_git_paths: dict[str, str | Path | None]) -> str | None:
    """Return the normalized path of "@tree", "@git", or "@tree/<path>", or None without its git path."""
    run_git_source, _, relative_path = source.partition("/")
    run_git_path = run_git_paths[run_git_source]
    if run_git_path is None:
        return None
    return os.path.normpath(os.path.join(run_git_path, relative_path.lstrip("/")))


def resolve_run_mount_source(source: str, target_directory: str) -> str | None:
    """Return the path that a run mount source names in the target directory, or a path source unchanged.

    It returns None when a run mount source has no git working tree or no git to resolve with.
    """
    if not is_run_mount_source(source):
        return source
    return _resolve_run_git_path(source, _read_run_git_paths(target_directory))


def _check_node_mounts(
    message_prefix: str,
    access_names: list[str],
    user_configuration: UserConfiguration,
    run_git_paths: dict[str, str | Path | None],
    target_directory: str,
    script_node_paths: set[str],
    run_state_directory: str,
) -> dict[str, Mount]:
    """Raise SandboxingError unless every access name of a node names a catalog entry other than a group.

    Each mount must be able to mount. It returns the resolved mounts of the access in access
    order, without the skipped mounts.
    """
    run_state_directories = (
        run_state_directory,
        os.path.join(target_directory, *Path(run_state_directory).parts[-2:]),
    )
    access_name_by_destination: dict[str, str] = {}
    access_name_by_home: dict[str, str] = {}
    checked_mounts: dict[str, Mount] = {}
    for access_name in access_names:
        if (
            access_name in user_configuration.networks
            or access_name in user_configuration.variables
            or access_name in user_configuration.containers
        ):
            continue
        mount = user_configuration.mounts.get(access_name)
        if mount is None:
            raise SandboxingError(
                f"{message_prefix}access name '{access_name}' is not in the catalog"
            )
        missing_source_description = None
        if is_run_mount_source(mount.source):
            resolved_source = _resolve_run_git_path(mount.source, run_git_paths)
            if resolved_source is None:
                missing_source_description = (
                    f"source {mount.source}: {target_directory} is in no git working tree"
                )
            else:
                mount = replace(mount, source=resolved_source, destination=resolved_source)
        if missing_source_description is None and not os.path.exists(mount.source):
            missing_source_description = f"source {mount.source} is missing"
        if missing_source_description is not None:
            if not mount.optional:
                raise SandboxingError(
                    f"{message_prefix}mount '{access_name}': {missing_source_description}"
                )
            continue
        if mount.read_only_paths and not os.path.isdir(mount.source):
            raise SandboxingError(
                f"{message_prefix}mount '{access_name}': "
                f"readonly needs a directory source; {mount.source} is a file; "
                'for a file, use mode = "ro"'
            )
        if any(value is not None for value in (mount.include, mount.exclude, mount.copy)):
            if (mount.include is not None or mount.exclude is not None) and not os.path.isdir(
                mount.source
            ):
                raise SandboxingError(
                    f"{message_prefix}mount '{access_name}': "
                    f"include and exclude need a directory source; {mount.source} is a file"
                )
            missing_pattern = _find_missing_include_pattern(mount)
            if missing_pattern is not None:
                raise SandboxingError(
                    f"{message_prefix}mount '{access_name}': "
                    f"include entry {missing_pattern} is missing in {mount.source}"
                )
            mount = replace(
                mount,
                prepared_directory=_get_prepared_directory(
                    mount, os.path.join(run_state_directory, "mounts", access_name)
                ),
            )
        destination = mount.destination
        if destination in access_name_by_destination:
            raise SandboxingError(
                f"{message_prefix}mounts '{access_name_by_destination[destination]}' "
                f"and '{access_name}' have the same destination {destination}"
            )
        access_name_by_destination[destination] = access_name
        if destination in script_node_paths or any(
            _is_at_or_inside(destination, directory) for directory in run_state_directories
        ):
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


def _find_missing_include_pattern(mount: Mount) -> str | None:
    """Return the first include pattern without a wildcard whose path is missing under the source."""
    return next(
        (
            pattern
            for pattern, _ in _list_include_items(mount)
            if not any(character in pattern for character in "*?[")
            and not os.path.exists(os.path.join(mount.source, pattern))
        ),
        None,
    )


def _list_include_items(mount: Mount) -> list[tuple[str, bool]]:
    """Return the pattern and the copy of each include item, or of the single item "*" without include."""
    mount_copy = bool(mount.copy)
    return [
        (item, mount_copy) if isinstance(item, str) else item for item in mount.include or ("*",)
    ]


def _get_prepared_directory(mount: Mount, prepared_directory_path: str) -> PreparedDirectory:
    """Return the prepared directory of a prepared mount: the matches of its include items outside its excluded paths.

    A mount without include uses the single item "*". An included directory that holds an excluded
    path is a created directory, and each child of it that is not excluded is an entry. Each parent
    directory of an entry is a created directory. The copy of an entry is the copy of the last
    include item that matches it, else the copy of the directory it expands from. A file source is
    the single entry ".".
    """
    mount_copy = bool(mount.copy)
    if not os.path.isdir(mount.source):
        return PreparedDirectory(prepared_directory_path, (_PreparedEntry(".", mount_copy),), ())
    matches_and_copies = [
        (_match_patterns(mount.source, [pattern]), copy)
        for pattern, copy in _list_include_items(mount)
    ]
    excluded_paths = _match_patterns(mount.source, mount.exclude or ())

    def is_includable(path: str) -> bool:
        return os.path.exists(os.path.join(mount.source, path)) and not any(
            _is_at_or_inside(path, excluded_path) for excluded_path in excluded_paths
        )

    def find_copy(path: str, directory_copy: bool) -> bool:
        return next(
            (copy for matches, copy in reversed(matches_and_copies) if path in matches),
            directory_copy,
        )

    included_paths = [
        path
        for path in set().union(*(matches for matches, _ in matches_and_copies))
        if is_includable(path)
    ]
    pending_paths = [
        (path, mount_copy)
        for path in included_paths
        if not any(path != outer and _is_at_or_inside(path, outer) for outer in included_paths)
    ]
    entry_copies: dict[str, bool] = {}
    created_directories: set[str] = set()
    while pending_paths:
        path, directory_copy = pending_paths.pop()
        copy = find_copy(path, directory_copy)
        host_path = os.path.join(mount.source, path)
        if os.path.isdir(host_path) and any(
            _is_at_or_inside(excluded_path, path) for excluded_path in excluded_paths
        ):
            created_directories.add(path)
            pending_paths += [
                (child_path, copy)
                for child_name in os.listdir(host_path)
                if is_includable(child_path := os.path.join(path, child_name))
            ]
        else:
            entry_copies[path] = copy
    created_directories.update(
        str(parent) for path in entry_copies for parent in Path(path).parents if parent != Path(".")
    )
    return PreparedDirectory(
        prepared_directory_path,
        tuple(_PreparedEntry(path, copy) for path, copy in sorted(entry_copies.items())),
        tuple(sorted(created_directories)),
    )


def build_prepared_mounts(mounts: dict[str, Mount]) -> None:
    """Build the prepared directory of each prepared mount in order and skip every other mount.

    It creates the prepared directory and the created directories. Each bound entry gets a mount
    point, a directory or an empty file. Each copied entry is a copy of the source path. It keeps
    every path that the prepared directory already holds. A file source is copied to the prepared
    directory path, or builds nothing when it is bound. The first OSError raises SandboxingError
    that names the mount, the path of the failed step, and the strerror of the error.
    """
    for name, mount in mounts.items():
        prepared_directory = mount.prepared_directory
        if prepared_directory is None:
            continue
        step_path = prepared_directory.path
        try:
            if prepared_directory.has_file_source():
                if prepared_directory.entries[0].copy and not os.path.lexists(
                    prepared_directory.path
                ):
                    os.makedirs(os.path.dirname(prepared_directory.path), exist_ok=True)
                    shutil.copy2(mount.source, prepared_directory.path)
                continue
            os.makedirs(prepared_directory.path, exist_ok=True)
            for directory in prepared_directory.created_directories:
                step_path = os.path.join(prepared_directory.path, directory)
                os.makedirs(step_path, exist_ok=True)
            for entry, copy in prepared_directory.entries:
                source_path = os.path.join(mount.source, entry)
                step_path = os.path.join(prepared_directory.path, entry)
                if os.path.lexists(step_path):
                    continue
                if not copy:
                    if os.path.isdir(source_path):
                        os.mkdir(step_path)
                    else:
                        Path(step_path).touch()
                elif os.path.isdir(source_path):
                    shutil.copytree(source_path, step_path, ignore=_list_dangling_links)
                else:
                    shutil.copy2(source_path, step_path)
        except OSError as error:
            reason = (
                _read_copytree_strerror(error)
                if isinstance(error, shutil.Error)
                else error.strerror
            )
            raise SandboxingError(f"mount '{name}': cannot build {step_path}: {reason}") from error


def _read_copytree_strerror(error: shutil.Error) -> str:
    """Return the strerror of the first failed path of a shutil.copytree error."""
    # shortcut: shutil.Error keeps only the text of each OSError; upgrade when it keeps the objects.
    text = re.sub(r"^\[Errno \d+\] ", "", error.args[0][0][2])
    return re.sub(r": ['\"].*['\"]$", "", text)


def _list_dangling_links(directory: str, names: list[str]) -> list[str]:
    """Return the names in the directory that are symbolic links to a missing target."""
    return [
        name
        for name in names
        if os.path.islink(path := os.path.join(directory, name)) and not os.path.exists(path)
    ]


def _match_patterns(source: str, patterns: Iterable[str]) -> set[str]:
    """Return the normalized paths under the source that the patterns match."""
    return {
        os.path.normpath(match)
        for pattern in patterns
        for match in glob.glob(pattern, root_dir=source, recursive=True, include_hidden=True)
    }


def _check_mount_points(message_prefix: str, node_mounts: dict[str, Mount]) -> None:
    """Raise SandboxingError when the host lacks the mount point of a mount inside another mount.

    It tests each mount against the mounts whose destination contains its destination, in access
    order, at the path under the source of the containing mount. The prepared directory of a
    containing prepared mount must also hold the path.
    """
    for inner_name, inner_mount in node_mounts.items():
        for outer_name, outer_mount in node_mounts.items():
            if inner_mount.destination != outer_mount.destination and _is_at_or_inside(
                inner_mount.destination, outer_mount.destination
            ):
                relative_path = os.path.relpath(inner_mount.destination, outer_mount.destination)
                host_path = os.path.join(outer_mount.source, relative_path)
                if not os.path.exists(host_path) or (
                    outer_mount.prepared_directory is not None
                    and not outer_mount.prepared_directory.holds_path(relative_path)
                ):
                    access_mode = "read-only" if outer_mount.read_only else "read-write"
                    raise SandboxingError(
                        f"{message_prefix}mount '{inner_name}': mount point {host_path} "
                        f"does not exist inside {access_mode} mount '{outer_name}'"
                    )


def _get_script_node_paths(node_definition: NodeDefinition) -> set[str]:
    """Return the path that workgraph mounts for a script node, the script file."""
    if "script_path" not in node_definition:
        return set()
    return {os.path.normpath(node_definition["script_path"])}


def _is_at_or_inside(path: str, directory: str) -> bool:
    return os.path.commonpath([path, directory]) == directory


def _list_node_run_file_variables(env: dict[str, str]) -> list[str]:
    """Return the names of NODE_RUN_FILE_VARIABLES that env holds."""
    return [name for name in NODE_RUN_FILE_VARIABLES if name in env]


def _list_access_entries[Entry](
    user_configuration: UserConfiguration, access: list[str], catalog_table: dict[str, Entry]
) -> list[Entry]:
    """Return the entries of the expanded access in order, without an expanded name the table lacks."""
    return [
        entry
        for name in _expand_groups(access, user_configuration.groups)
        if (entry := catalog_table.get(name)) is not None
    ]


def merge_network_rules(user_configuration: UserConfiguration, access: list[str]) -> NetworkRule:
    """Return the union of the network rules of the expanded access, open when one of them is open."""
    network_rules = _list_access_entries(user_configuration, access, user_configuration.networks)
    return NetworkRule(
        frozenset(host for network_rule in network_rules for host in network_rule.hosts),
        frozenset(port for network_rule in network_rules for port in network_rule.loopback_ports),
        any(network_rule.open for network_rule in network_rules),
        frozenset(host for network_rule in network_rules for host in network_rule.blocked_hosts),
    )


def is_proc_unmasked(user_configuration: UserConfiguration, access: list[str]) -> bool:
    """Return whether a container setting of the expanded access unmasks /proc."""
    return any(
        container_setting.unmask_proc
        for container_setting in _list_access_entries(
            user_configuration, access, user_configuration.containers
        )
    )


def list_proxy_variables(proxy_port: int, harness_name: str | None) -> dict[str, str]:
    """Return the proxy variables of a node run behind the proxy at the proxy port."""
    proxy_url = f"http://127.0.0.1:{proxy_port}"
    no_proxy = "localhost,127.0.0.1,::1"
    proxy_variables = {
        "HTTPS_PROXY": proxy_url,
        "https_proxy": proxy_url,
        "NO_PROXY": no_proxy,
        "no_proxy": no_proxy,
    }
    if harness_name == "claude":
        proxy_variables["CLAUDE_CODE_PROXY_RESOLVES_HOSTS"] = "1"
    return proxy_variables


def list_home_variables(user_configuration: UserConfiguration, access: list[str]) -> dict[str, str]:
    """Map the home variable of each home mount of the access to its destination.

    It leaves out a home mount at the default harness home of its harness.
    It leaves out a home mount of a harness that no variable names the home of.
    """
    home_variables: dict[str, str] = {}
    for mount in _list_access_entries(user_configuration, access, user_configuration.mounts):
        if mount.home is not None:
            harness = find_harness(mount.home)
            if harness.HOME_VARIABLE is not None and mount.destination != resolve_default_home(
                harness
            ):
                home_variables[harness.HOME_VARIABLE] = mount.destination
    return home_variables


def list_entry_variables(
    user_configuration: UserConfiguration, access: list[str]
) -> dict[str, str]:
    """Map each variable of the resolved variable entries of the expanded access to its value."""
    return {
        variable: value
        for entry in _list_access_entries(
            user_configuration, access, user_configuration.resolved_variables
        )
        for variable, value in entry.variables.items()
    }


def create_env_file(entry_variables: dict[str, str]) -> int | None:
    """Write a line `<variable>=<value>` per variable of entry_variables to a memfd and return its descriptor.

    It returns None and creates no memfd when entry_variables is empty.
    """
    if not entry_variables:
        return None
    return _create_memfd_file(
        "workgraph-env-file",
        b"".join(
            os.fsencode(f"{variable}={value}\n") for variable, value in entry_variables.items()
        ),
    )


def create_seccomp_profile_file(seccomp_profile: str) -> int:
    """Write the seccomp profile to a memfd and return its descriptor."""
    return _create_memfd_file("workgraph-seccomp-profile", seccomp_profile.encode())


def _create_memfd_file(name: str, content: bytes) -> int:
    """Write the content to a new memfd with the name and return its descriptor."""
    descriptor = os.memfd_create(name)
    os.write(descriptor, content)
    return descriptor


def find_home_mount_source(
    user_configuration: UserConfiguration, access: list[str], harness_name: str
) -> Path | None:
    """Return the source of the first mount of the expanded access that is the home mount of the harness.

    It returns None when the access holds no home mount of the harness.
    """
    return next(
        (
            Path(mount.source)
            for mount in _list_access_entries(user_configuration, access, user_configuration.mounts)
            if mount.home == harness_name
        ),
        None,
    )


def list_container_mounts(
    user_configuration: UserConfiguration,
    access: list[str],
    env: dict[str, str],
    script_path: str | None,
    harness_written_paths: list[str],
    target_directory: str,
    home_directory: Path,
    harness_written_paths_read_only: bool = True,
) -> list[_ContainerMount]:
    """Return the mounts of the access, the home directory, the provided files, then the empty tmpfs.

    It expands the groups of the access and mounts the expanded names in order. A prepared mount
    mounts its prepared directory, then each of its bound entries in the order of its entries.
    A bound mount with read-only paths mounts itself, then each component of its read-only paths:
    an ancestor read-write and a read-only path read-only. It leaves out a component at or inside
    another mount of the access inside its mount, and a component at the destination of a mount
    that workgraph provides.
    It leaves out an expanded name that the configuration files have no mount for, a skipped mount.
    The home directory is read-write at the host home path unless a mount of the access has that
    destination. The provided files are the paths that the node run file variables of env name
    and the script path of a script node, all read-only, then the harness written paths, in the
    mode that harness_written_paths_read_only gives.
    The tmpfs is at the target directory unless a mount of the access has it or an ancestor as
    destination, or it is the host home path.
    """
    access_mounts = _list_access_entries(user_configuration, access, user_configuration.mounts)
    access_destinations = [mount.destination for mount in access_mounts]
    host_home_path = os.path.expanduser("~")
    normalized_host_home_path = os.path.normpath(host_home_path)
    home_container_mounts = (
        []
        if normalized_host_home_path in access_destinations
        else [_ContainerMount(str(home_directory), host_home_path, False)]
    )
    provided_read_only_file_paths = [env[name] for name in _list_node_run_file_variables(env)]
    if script_path is not None:
        provided_read_only_file_paths.append(script_path)
    provided_destinations = [
        os.path.normpath(container_mount.destination) for container_mount in home_container_mounts
    ] + [
        os.path.normpath(path) for path in [*provided_read_only_file_paths, *harness_written_paths]
    ]
    access_container_mounts = [
        container_mount
        for mount in access_mounts
        for container_mount in _list_mount_container_mounts(
            mount, access_destinations, provided_destinations
        )
    ]
    target_directory_is_host_home_path = target_directory == normalized_host_home_path
    target_directory_is_mounted = any(
        _is_at_or_inside(target_directory, destination) for destination in access_destinations
    )
    tmpfs_container_mounts = (
        []
        if target_directory_is_host_home_path or target_directory_is_mounted
        else [_ContainerMount(None, target_directory, False)]
    )
    return [
        *access_container_mounts,
        *home_container_mounts,
        *(_ContainerMount(path, path, True) for path in provided_read_only_file_paths),
        *(
            _ContainerMount(path, path, harness_written_paths_read_only)
            for path in harness_written_paths
        ),
        *tmpfs_container_mounts,
    ]


def _list_read_only_path_components(
    mount: Mount, access_destinations: list[str]
) -> list[_ReadOnlyPathComponent]:
    """Return the ancestors then the path of each read-only path of the mount, in list order.

    An ancestor of several read-only paths appears once, at its first place. It leaves out a
    component at or inside a destination of access_destinations that lies inside the destination
    of the mount.
    """
    inner_destinations = [
        destination
        for destination in access_destinations
        if destination != mount.destination and _is_at_or_inside(destination, mount.destination)
    ]
    components: dict[str, _ReadOnlyPathComponent] = {}
    for read_only_path in mount.read_only_paths:
        path_components = read_only_path.split("/")
        for component_count in range(1, len(path_components) + 1):
            relative_path = "/".join(path_components[:component_count])
            component_destination = os.path.join(mount.destination, relative_path)
            if relative_path not in components and not any(
                _is_at_or_inside(component_destination, destination)
                for destination in inner_destinations
            ):
                components[relative_path] = _ReadOnlyPathComponent(
                    read_only_path,
                    os.path.join(mount.source, relative_path),
                    component_destination,
                    component_count < len(path_components),
                )
    return list(components.values())


def _list_mount_container_mounts(
    mount: Mount, access_destinations: list[str], provided_destinations: list[str]
) -> list[_ContainerMount]:
    """Return the container mounts of a mount: itself, or the prepared directory then the bound entries.

    A bound mount with read-only paths adds a mount per component of its read-only paths, without
    a component whose destination is in provided_destinations. A bound file source is the single
    entry "." and mounts as a bound mount. It leaves out a bound entry whose destination is the
    destination of a mount of the access.
    """
    prepared_directory = mount.prepared_directory
    if prepared_directory is None or (
        prepared_directory.has_file_source() and not prepared_directory.entries[0].copy
    ):
        return [
            _ContainerMount(mount.source, mount.destination, mount.read_only),
            *(
                _ContainerMount(
                    component.host_path, component.destination, not component.is_ancestor
                )
                for component in _list_read_only_path_components(mount, access_destinations)
                if component.destination not in provided_destinations
            ),
        ]
    return [
        _ContainerMount(prepared_directory.path, mount.destination, mount.read_only),
        *(
            _ContainerMount(os.path.join(mount.source, entry), entry_destination, mount.read_only)
            for entry, copy in prepared_directory.entries
            if not copy
            and (entry_destination := os.path.join(mount.destination, entry))
            not in access_destinations
        ),
    ]


def create_read_only_path_mount_points(
    user_configuration: UserConfiguration, access: list[str]
) -> None:
    """Create each missing component of the read-only paths of the kept mounts of the expanded access.

    It visits the mounts in access order and the components of each mount in the order of the
    container mounts, without a component that another mount of the access holds. It creates a
    missing component as an empty directory. Raises SandboxingError at a component that is a
    symbolic link or that it cannot create.
    """
    kept_mounts = {
        name: mount
        for name in _expand_groups(access, user_configuration.groups)
        if (mount := user_configuration.mounts.get(name)) is not None
    }
    access_destinations = [mount.destination for mount in kept_mounts.values()]
    for name, mount in kept_mounts.items():
        for component in _list_read_only_path_components(mount, access_destinations):
            message_prefix = f"mount '{name}': read-only path {component.read_only_path}: "
            if os.path.islink(component.host_path):
                raise SandboxingError(f"{message_prefix}{component.host_path} is a symbolic link")
            if not os.path.exists(component.host_path):
                try:
                    os.mkdir(component.host_path)
                except OSError as error:
                    raise SandboxingError(
                        f"{message_prefix}cannot create {component.host_path}: {error.strerror}"
                    ) from error


def create_home_directory(home_directory: Path, container_mounts: list[_ContainerMount]) -> None:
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
    container_mounts: list[_ContainerMount],
    env: dict[str, str],
    home_variables: dict[str, str],
    command_argv: list[str],
    *,
    interactive: bool,
    network_rule: NetworkRule,
    proxy_port: int | None,
    proxy_variables: dict[str, str],
    harness_variables: dict[str, str],
    entry_variables: dict[str, str],
    env_file_descriptor: int | None,
    unmask_proc: bool,
    hooks_directory: str | None,
    pinned_addresses: dict[str, str],
    seccomp_profile_descriptor: int,
) -> list[str]:
    """Return the podman run command that runs command_argv in a container with the mounts.

    The command passes the global option --hooks-dir <hooks_directory> before run unless
    hooks_directory is None.
    It passes --add-host <host>:<address> for each host of pinned_addresses, in ascending host
    order, after --http-proxy=false.
    It then passes --add-host <host>:0.0.0.0 and --add-host <host>::: for each blocked host of
    network_rule, in ascending host order.
    An interactive container passes the stdin of the podman process to command_argv.
    The proxy port and the loopback ports of network_rule forward the loopback ports of the
    container to the same ports of the host.
    An open network_rule gives the container the pasta network with the internet and no --splice-only.
    The command passes --env for HOME, PATH, the home variables, the proxy variables, the harness
    variables, and the node run file variables of env, in this order.
    The command passes no --env for a variable of entry_variables, and omits --env PATH when
    entry_variables holds PATH. It passes --env-file /dev/fd/<env_file_descriptor>, which holds
    the entry variables, after the --env options unless env_file_descriptor is None.
    unmask_proc removes the masks and the read-only paths of /proc, so the container can run
    containers of its own.
    It passes --security-opt seccomp=/dev/fd/<seccomp_profile_descriptor>, which holds the seccomp
    profile, before the other security options.
    """
    return [
        "podman",
        *([] if hooks_directory is None else ["--hooks-dir", hooks_directory]),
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
        "--security-opt",
        f"seccomp=/dev/fd/{seccomp_profile_descriptor}",
        *(
            ["--security-opt", "label=disable"]
            if user_configuration.podman_selinux == "disabled"
            else []
        ),
        *(["--security-opt", "unmask=/proc/*"] if unmask_proc else []),
        "--network",
        _format_container_network(network_rule, proxy_port),
        "--http-proxy=false",
        *_list_option_arguments(
            "--add-host",
            (f"{host}:{address}" for host, address in sorted(pinned_addresses.items())),
        ),
        *_list_option_arguments(
            "--add-host",
            (
                f"{host}:{unspecified_address}"
                for host in sorted(network_rule.blocked_hosts)
                for unspecified_address in ("0.0.0.0", "::")
            ),
        ),
        "--workdir",
        target_directory,
        *_list_option_arguments("--mount", map(_format_mount_option, container_mounts)),
        *_list_option_arguments(
            "--env",
            (
                "HOME",
                *([] if "PATH" in entry_variables else ["PATH"]),
                *home_variables,
                *proxy_variables,
                *harness_variables,
                *_list_node_run_file_variables(env),
            ),
        ),
        *([] if env_file_descriptor is None else ["--env-file", f"/dev/fd/{env_file_descriptor}"]),
        cast(str, user_configuration.podman_image),
        *command_argv,
    ]


def _list_option_arguments(option: str, values: Iterable[str]) -> list[str]:
    """Return the arguments that pass the option once for each value."""
    return [argument for value in values for argument in (option, value)]


def _format_container_network(network_rule: NetworkRule, proxy_port: int | None) -> str:
    forwarded_ports = [
        *([] if proxy_port is None else [proxy_port]),
        *(port for port in sorted(network_rule.loopback_ports) if port != proxy_port),
    ]
    if not forwarded_ports and not network_rule.open:
        return "none"
    options = [
        *([] if network_rule.open else ["--splice-only"]),
        *(f"-T,{port}" for port in forwarded_ports),
    ]
    return f"pasta:{','.join(options)}" if options else "pasta"


def write_network_hook_file(
    hook_directory: Path,
    descriptor_socket_path: Path,
    ip_path: str,
    pinned_pairs: frozenset[tuple[str, int]],
) -> None:
    """Write network.json in hook_directory, the podman hook file that runs the network hook.

    The network hook gets the distinct ports of pinned_pairs.
    """
    hook_argv = [
        sys.executable,
        "-I",
        str(_NETWORK_HOOK_PATH),
        str(descriptor_socket_path),
        ip_path,
        *(str(port) for port in list_pinned_ports(pinned_pairs)),
    ]
    (hook_directory / "network.json").write_text(
        json.dumps(
            {
                "version": "1.0.0",
                "hook": {"path": sys.executable, "args": hook_argv},
                "when": {"always": True},
                "stages": ["createRuntime"],
            }
        )
    )


def _quote_mount_field(field: str) -> str:
    if "," in field or '"' in field:
        return '"' + field.replace('"', '""') + '"'
    return field


def _format_mount_option(container_mount: _ContainerMount) -> str:
    destination = f"destination={container_mount.destination}"
    if container_mount.source is None:
        fields = ["type=tmpfs", destination, "U=true"]
    else:
        fields = ["type=bind", f"source={container_mount.source}", destination]
        if container_mount.read_only:
            fields.append("ro=true")
    return ",".join(_quote_mount_field(field) for field in fields)

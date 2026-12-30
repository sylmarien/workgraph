"""The configuration files of the target, invocation, and home levels: the settings of a run."""

import contextlib
import os
import tomllib
from collections import ChainMap
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from workgraph.harness.harness import HARNESS_NAMES, find_harness, resolve_default_home
from workgraph.validation import (
    ASCII_NAME_SHAPE,
    BLOCKED_HOSTS_SHAPE,
    EXCLUDE_SHAPE,
    GROUP_SHAPE,
    HOME_SHAPE,
    HOSTS_SHAPE,
    INCLUDE_SHAPE,
    LOOPBACK_PORTS_SHAPE,
    MOUNT_MODE_SHAPE,
    MOUNT_PATH_SHAPE,
    MOUNT_SOURCE_SHAPE,
    NON_EMPTY_TABLE_SHAPE,
    OPEN_SHAPE,
    READ_ONLY_PATHS_SHAPE,
    SANDBOXING_SHAPE,
    SELINUX_SHAPE,
    STRING_OR_STRING_LIST_SHAPE,
    VARIABLE_NAME_SHAPE,
    VARIABLE_VALUE_SHAPE,
    is_ascii_name,
    is_run_mount_source,
    is_variable_name,
    parse_host_entry,
    validate_table,
)
from workgraph.workflow import list_levels

if TYPE_CHECKING:
    from workgraph.sandboxing.sandboxing import PreparedDirectory

_CATALOG_TABLE_NAMES = ("mounts", "networks", "variables", "containers", "groups")
_TOP_LEVEL_KEYS = (
    "prepare",
    "harnesses",
    "sandboxing",
    "podman",
    "run_records_directory",
    *_CATALOG_TABLE_NAMES,
)
_DEFAULT_RUN_RECORDS_DIRECTORY = "~/.workgraph/run-records"
# The default harness command of a harness whose executable does not have the harness name.
_DEFAULT_HARNESS_COMMANDS: dict[str, str] = {"antigravity": "agy"}
_MergedTable = dict[str, tuple[int, Any]]
_PODMAN_SHAPES = {"image": "a non-empty string", "selinux": SELINUX_SHAPE}
_MOUNT_SHAPES = {
    "source": MOUNT_SOURCE_SHAPE,
    "mode": MOUNT_MODE_SHAPE,
    "destination": MOUNT_PATH_SHAPE,
    "optional": "a boolean",
    "home": HOME_SHAPE,
    "include": INCLUDE_SHAPE,
    "exclude": EXCLUDE_SHAPE,
    "copy": "a boolean",
    "readonly": READ_ONLY_PATHS_SHAPE,
}
_NETWORK_RULE_SHAPES = {
    "hosts": HOSTS_SHAPE,
    "loopback_ports": LOOPBACK_PORTS_SHAPE,
    "open": OPEN_SHAPE,
    "blocked_hosts": BLOCKED_HOSTS_SHAPE,
}
_VARIABLE_ENTRY_SHAPES = {"set": NON_EMPTY_TABLE_SHAPE, "optional": "a boolean"}
_RESERVED_VARIABLE_NAMES = (
    "HOME",
    "CLAUDE_CONFIG_DIR",
    "CODEX_HOME",
    "PI_CODING_AGENT_DIR",
    "HTTPS_PROXY",
    "https_proxy",
    "NO_PROXY",
    "no_proxy",
    "CLAUDE_CODE_PROXY_RESOLVES_HOSTS",
    "WORKGRAPH_STORE",
    "WORKGRAPH_HANDOFF",
    "WORKGRAPH_INSTRUCTION",
)


class UserConfigurationError(Exception):
    """A configuration file or the merged configuration is invalid.

    run, resume, and remove-run-records refuse to start.
    """


@dataclass(frozen=True)
class Mount:
    """A mount of the catalog, with the source and the destination after ~ expansion.

    A mount with include, exclude, or copy not None is a prepared mount. The start check sets
    prepared_directory on each kept prepared mount.
    """

    source: str
    destination: str
    read_only: bool
    optional: bool = False
    home: str | None = None
    include: tuple[str | tuple[str, bool], ...] | None = None
    exclude: tuple[str, ...] | None = None
    copy: bool | None = None
    prepared_directory: "PreparedDirectory | None" = None
    read_only_paths: tuple[str, ...] = ()


@dataclass(frozen=True)
class NetworkRule:
    """A network rule of the catalog: host entries, loopback ports, open, and blocked hosts.

    A host entry is a lowercase host and a port. A blocked host is a lowercase name.
    """

    hosts: frozenset[tuple[str, int]]
    loopback_ports: frozenset[int] = frozenset()
    open: bool = False
    blocked_hosts: frozenset[str] = frozenset()


@dataclass(frozen=True)
class _HostVariable:
    """The host variable that the source of a variable entry names."""

    name: str


@dataclass(frozen=True)
class VariableEntry:
    """A variable entry of the catalog: the variables to set, each a literal or a host variable."""

    variables: dict[str, str | _HostVariable]
    optional: bool = False


@dataclass(frozen=True)
class ResolvedVariableEntry:
    """A variable entry after the start check: each kept variable with its value."""

    variables: dict[str, str]


@dataclass(frozen=True)
class _ContainerSetting:
    """A container setting of the catalog: an option of the podman run command of a node run."""

    unmask_proc: bool


@dataclass(frozen=True)
class UserConfiguration:
    """The settings of the merged configuration files.

    The settings are the harness commands, sandboxing mode, podman settings, run records
    directory, and catalog entries. The start check fills the resolved variable entries and the
    seccomp profile.
    """

    harness_commands: dict[str, list[str]]
    sandboxing: str
    podman_image: str | None
    podman_selinux: str
    mounts: dict[str, Mount]
    run_records_directory: str = field(
        default_factory=lambda: os.path.expanduser(_DEFAULT_RUN_RECORDS_DIRECTORY)
    )
    groups: dict[str, list[str]] = field(default_factory=dict)
    networks: dict[str, NetworkRule] = field(default_factory=dict)
    variables: dict[str, VariableEntry] = field(default_factory=dict)
    containers: dict[str, _ContainerSetting] = field(default_factory=dict)
    resolved_variables: dict[str, ResolvedVariableEntry] = field(default_factory=dict)
    seccomp_profile: str | None = None


def _check_catalog_name_shape(message_prefix: str, name: str) -> None:
    """Raise UserConfigurationError unless the name has the shape of every catalog name."""
    if not is_ascii_name(name):
        raise UserConfigurationError(
            f"{message_prefix}catalog name '{name}' must be {ASCII_NAME_SHAPE}"
        )


def _resolve_destination(configured_mount: dict[str, Any]) -> str:
    """Return the destination of a valid mount table with ~ expanded; the source when it has none."""
    destination: str = configured_mount.get("destination", configured_mount["source"])
    return os.path.normpath(os.path.expanduser(destination))


def _validate_mount(message_prefix: str, name: str, configured_mount: dict[str, Any]) -> None:
    """Raise UserConfigurationError unless the name and the table of a mount are valid."""
    _check_catalog_name_shape(message_prefix, name)
    if not isinstance(configured_mount, dict):
        raise UserConfigurationError(f"{message_prefix}'mounts.{name}' must be a table")
    validate_table(
        message_prefix,
        configured_mount,
        _MOUNT_SHAPES,
        f"mounts.{name}.",
        error_type=UserConfigurationError,
    )
    for required_key in ("source", "mode"):
        if required_key not in configured_mount:
            raise UserConfigurationError(
                f"{message_prefix}'mounts.{name}.{required_key}' is required"
            )
    source = configured_mount["source"]
    if is_run_mount_source(source) and "destination" in configured_mount:
        raise UserConfigurationError(
            f"{message_prefix}'mounts.{name}.destination' is not allowed"
            f" when 'mounts.{name}.source' is \"{source}\""
        )
    if "home" in configured_mount:
        if configured_mount["mode"] == "ro":
            raise UserConfigurationError(
                f"{message_prefix}'mounts.{name}.home' is not allowed"
                f" when 'mounts.{name}.mode' is \"ro\""
            )
        harness = find_harness(configured_mount["home"])
        if harness.HOME_VARIABLE is None and _resolve_destination(
            configured_mount
        ) != resolve_default_home(harness):
            raise UserConfigurationError(
                f"{message_prefix}'mounts.{name}.destination' must be \"{harness.DEFAULT_HOME}\""
                f" when 'mounts.{name}.home' is \"{configured_mount['home']}\""
            )
    if "readonly" in configured_mount:
        _validate_read_only_paths(message_prefix, name, configured_mount)


def _validate_read_only_paths(
    message_prefix: str, name: str, configured_mount: dict[str, Any]
) -> None:
    """Raise UserConfigurationError unless a mount with readonly is a read-write mount with a directory source."""
    refusal_prefix = f"{message_prefix}'mounts.{name}.readonly'"
    if configured_mount["mode"] == "ro":
        raise UserConfigurationError(
            f"{refusal_prefix} is not allowed when 'mounts.{name}.mode' is \"ro\""
        )
    for prepared_key in ("include", "exclude", "copy"):
        if prepared_key in configured_mount:
            raise UserConfigurationError(
                f"{refusal_prefix} is not allowed when 'mounts.{name}.{prepared_key}' is set"
            )
    source = os.path.expanduser(configured_mount["source"])
    if not is_run_mount_source(source) and os.path.exists(source) and not os.path.isdir(source):
        raise UserConfigurationError(
            f"{refusal_prefix} needs a directory source; {source} is a file; "
            'for a file, use mode = "ro"'
        )


def _convert_mount(configured_mount: dict[str, Any]) -> Mount:
    """Return the mount of a valid table, with ~ expanded in the source and the destination."""
    source = os.path.expanduser(configured_mount["source"])
    configured_include = configured_mount.get("include")
    configured_exclude = configured_mount.get("exclude")
    return Mount(
        source=source,
        destination=_resolve_destination(configured_mount),
        read_only=configured_mount["mode"] == "ro",
        optional=configured_mount.get("optional", False),
        home=configured_mount.get("home"),
        include=None
        if configured_include is None
        else tuple(
            item if isinstance(item, str) else (item["pattern"], item["copy"])
            for item in configured_include
        ),
        exclude=None if configured_exclude is None else tuple(configured_exclude),
        copy=configured_mount.get("copy"),
        read_only_paths=_list_outermost_read_only_paths(configured_mount.get("readonly", [])),
    )


def _list_outermost_read_only_paths(configured_paths: list[str]) -> tuple[str, ...]:
    """Return the paths in list order, each once, without a path inside another path of the list."""
    return tuple(
        path
        for path in dict.fromkeys(configured_paths)
        if not any(path.startswith(f"{other_path}/") for other_path in configured_paths)
    )


def _check_catalog_name_is_not_in(
    configuration_paths: list[Path],
    name: str,
    level_index: int,
    other_table: _MergedTable,
    other_table_name: str,
    table_name: str,
) -> None:
    """Raise UserConfigurationError when the other merged table also defines the name.

    The message names the file of the stronger of the two entries.
    """
    if name in other_table:
        named_path = configuration_paths[min(level_index, other_table[name][0])]
        raise UserConfigurationError(
            f"{named_path}: catalog name '{name}' is defined in"
            f" '{other_table_name}' and '{table_name}'"
        )


def _convert_network_rule(configured_rule: dict[str, Any]) -> NetworkRule:
    """Return the network rule of a valid table."""
    return NetworkRule(
        frozenset(filter(None, map(parse_host_entry, configured_rule.get("hosts", [])))),
        frozenset(configured_rule.get("loopback_ports", ())),
        "open" in configured_rule,
        frozenset(map(str.lower, configured_rule.get("blocked_hosts", []))),
    )


def _validate_network_rule(message_prefix: str, name: str, configured_rule: dict[str, Any]) -> None:
    """Raise UserConfigurationError unless the name and the table of a network rule are valid."""
    _check_catalog_name_shape(message_prefix, name)
    if not isinstance(configured_rule, dict):
        raise UserConfigurationError(f"{message_prefix}'networks.{name}' must be a table")
    validate_table(
        message_prefix,
        configured_rule,
        _NETWORK_RULE_SHAPES,
        f"networks.{name}.",
        error_type=UserConfigurationError,
    )
    if not configured_rule:
        raise UserConfigurationError(
            f"{message_prefix}'networks.{name}' must hold 'hosts', 'loopback_ports', or 'open'"
        )
    if "open" in configured_rule and "hosts" in configured_rule:
        raise UserConfigurationError(
            f"{message_prefix}'networks.{name}.open' is not allowed"
            f" when 'networks.{name}.hosts' is set"
        )
    if "blocked_hosts" in configured_rule and "open" not in configured_rule:
        raise UserConfigurationError(
            f"{message_prefix}'networks.{name}.blocked_hosts' is not allowed"
            f" when 'networks.{name}.open' is not set"
        )
    if any(
        host in ("localhost", "127.0.0.1")
        for host, _port in _convert_network_rule(configured_rule).hosts
    ):
        raise UserConfigurationError(
            f"{message_prefix}'networks.{name}.hosts' must not list localhost or 127.0.0.1"
        )


def _convert_variable_entry(configured_entry: dict[str, Any]) -> VariableEntry:
    """Return the variable entry of a valid table."""
    return VariableEntry(
        variables={
            variable: _HostVariable(value["source"]) if isinstance(value, dict) else value
            for variable, value in configured_entry["set"].items()
        },
        optional=configured_entry.get("optional", False),
    )


def _validate_variable_entry(message_prefix: str, name: str, configured_entry: Any) -> None:
    """Raise UserConfigurationError unless the name and the table of a variable entry are valid."""
    _check_catalog_name_shape(message_prefix, name)
    if not isinstance(configured_entry, dict):
        raise UserConfigurationError(f"{message_prefix}'variables.{name}' must be a table")
    validate_table(
        message_prefix,
        configured_entry,
        _VARIABLE_ENTRY_SHAPES,
        f"variables.{name}.",
        error_type=UserConfigurationError,
    )
    if "set" not in configured_entry:
        raise UserConfigurationError(f"{message_prefix}'variables.{name}.set' is required")
    for variable, value in configured_entry["set"].items():
        if not is_variable_name(variable):
            raise UserConfigurationError(
                f"{message_prefix}variable name '{variable}' in 'variables.{name}.set'"
                f" must be {VARIABLE_NAME_SHAPE}"
            )
        if variable in _RESERVED_VARIABLE_NAMES:
            raise UserConfigurationError(
                f"{message_prefix}variable name '{variable}' in 'variables.{name}.set'"
                " is reserved by workgraph"
            )
        validate_table(
            message_prefix,
            {variable: value},
            {variable: VARIABLE_VALUE_SHAPE},
            f"variables.{name}.set.",
            error_type=UserConfigurationError,
        )


def _convert_container_setting(configured_setting: dict[str, Any]) -> _ContainerSetting:
    """Return the container setting of a valid table."""
    return _ContainerSetting(configured_setting["unmask_proc"])


def _validate_container_setting(message_prefix: str, name: str, configured_setting: Any) -> None:
    """Raise UserConfigurationError unless the name and the table of a container setting are valid."""
    _check_catalog_name_shape(message_prefix, name)
    if not isinstance(configured_setting, dict):
        raise UserConfigurationError(f"{message_prefix}'containers.{name}' must be a table")
    validate_table(
        message_prefix,
        configured_setting,
        {"unmask_proc": "a boolean"},
        f"containers.{name}.",
        error_type=UserConfigurationError,
    )
    if "unmask_proc" not in configured_setting:
        raise UserConfigurationError(f"{message_prefix}'containers.{name}.unmask_proc' is required")


def _find_group_cycle(groups: dict[str, list[str]]) -> list[str] | None:
    """Return the path of the first cycle of a depth-first walk in file order, or None."""
    finished: set[str] = set()

    def walk(path: list[str]) -> list[str] | None:
        for member in groups[path[-1]]:
            if member in path:
                return [*path[path.index(member) :], member]
            if member in groups and member not in finished:
                cycle = walk([*path, member])
                if cycle:
                    return cycle
        finished.add(path[-1])
        return None

    for name in groups:
        cycle = walk([name])
        if cycle:
            return cycle
    return None


def _validate_groups(message_prefix: str, configured_groups: dict[str, Any]) -> None:
    """Raise UserConfigurationError unless each group has a valid name and shape."""
    for name, members in configured_groups.items():
        _check_catalog_name_shape(message_prefix, name)
        validate_table(
            message_prefix,
            {name: members},
            {name: GROUP_SHAPE},
            "groups.",
            error_type=UserConfigurationError,
        )


def _check_group_members(
    configuration_path: Path, name: str, members: list[str], merged_tables: dict[str, _MergedTable]
) -> None:
    """Raise UserConfigurationError when a group lists a name that no merged table defines."""
    for member in members:
        if not any(member in table for table in merged_tables.values()):
            raise UserConfigurationError(
                f"{configuration_path}: group '{name}' lists '{member}',"
                " which is not in the catalog"
            )


def _check_merged_tables(
    configuration_paths: list[Path], merged_tables: dict[str, _MergedTable]
) -> None:
    """Raise UserConfigurationError when two merged tables define a name or a group lists an undefined name.

    The check runs table by table, and a group's name space precedes its members.
    """
    earlier_tables: dict[str, _MergedTable] = {}
    for table_name, table in merged_tables.items():
        for name, (level_index, entry) in table.items():
            for earlier_table_name, earlier_table in earlier_tables.items():
                _check_catalog_name_is_not_in(
                    configuration_paths,
                    name,
                    level_index,
                    earlier_table,
                    earlier_table_name,
                    table_name,
                )
            if table_name == "groups":
                _check_group_members(configuration_paths[level_index], name, entry, merged_tables)
        earlier_tables[table_name] = table


def _check_group_cycle(configuration_paths: list[Path], merged_groups: _MergedTable) -> None:
    """Raise UserConfigurationError when the merged groups form a cycle.

    The message names the file of the first group of the cycle.
    """
    cycle = _find_group_cycle(_convert_entries(merged_groups, list))
    if cycle:
        raise UserConfigurationError(
            f"{configuration_paths[merged_groups[cycle[0]][0]]}: groups form a cycle:"
            f" {' → '.join(cycle)}"
        )


def _list_configuration_paths(target_directory: Path) -> list[Path]:
    """Return the configuration file of each level, strongest first."""
    return [
        level_directory / "config.toml" for _label, level_directory in list_levels(target_directory)
    ]


def _expand_executable(configured_command: str | list[str]) -> list[str]:
    """Return the command as a list with a leading ~ of the executable expanded.

    The executable stays unexpanded when its user name holds a NUL character.
    """
    executable, *leading_arguments = (
        [configured_command] if isinstance(configured_command, str) else configured_command
    )
    with contextlib.suppress(ValueError):
        executable = os.path.expanduser(executable)
    return [executable, *leading_arguments]


def _check_prepare_level(path: Path, configuration: dict[str, Any]) -> None:
    """Raise UserConfigurationError when a file other than the home one sets prepare."""
    home_level_directory = Path.home() / ".workgraph"
    if "prepare" in configuration and path.parent.resolve() != home_level_directory.resolve():
        raise UserConfigurationError(
            f"{path}: 'prepare' is allowed only in ~/.workgraph/config.toml"
        )


def _parse_configuration_file(path: Path) -> dict[str, Any]:
    """Return the table of a TOML file, or {} when it is missing.

    Raises UserConfigurationError when it cannot read or parse the file.
    """
    try:
        with path.open("rb") as file:
            return tomllib.load(file)
    except FileNotFoundError:
        return {}
    except OSError as error:
        raise UserConfigurationError(f"{path}: {error.strerror}") from error
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as error:
        raise UserConfigurationError(f"{path}: invalid TOML: {error}") from error


def _read_configuration_file(path: Path) -> dict[str, Any]:
    """Return the table of a configuration file, or {} when it is missing.

    Raises UserConfigurationError on the first error of the file.
    """
    configuration = _parse_configuration_file(path)
    message_prefix = f"{path}: "
    validate_table(
        message_prefix,
        configuration,
        dict.fromkeys(_TOP_LEVEL_KEYS, "any value"),
        error_type=UserConfigurationError,
    )
    _check_prepare_level(path, configuration)
    validate_table(
        message_prefix,
        configuration,
        {
            **dict.fromkeys(_TOP_LEVEL_KEYS, "a table"),
            "prepare": STRING_OR_STRING_LIST_SHAPE,
            "sandboxing": SANDBOXING_SHAPE,
            "run_records_directory": MOUNT_PATH_SHAPE,
        },
        error_type=UserConfigurationError,
    )
    validate_table(
        message_prefix,
        configuration.get("harnesses", {}),
        dict.fromkeys(HARNESS_NAMES, STRING_OR_STRING_LIST_SHAPE),
        "harnesses.",
        error_type=UserConfigurationError,
    )
    validate_table(
        message_prefix,
        configuration.get("podman", {}),
        _PODMAN_SHAPES,
        "podman.",
        error_type=UserConfigurationError,
    )
    for name, configured_mount in configuration.get("mounts", {}).items():
        _validate_mount(message_prefix, name, configured_mount)
    for name, configured_rule in configuration.get("networks", {}).items():
        _validate_network_rule(message_prefix, name, configured_rule)
    for name, configured_entry in configuration.get("variables", {}).items():
        _validate_variable_entry(message_prefix, name, configured_entry)
    for name, configured_setting in configuration.get("containers", {}).items():
        _validate_container_setting(message_prefix, name, configured_setting)
    _validate_groups(message_prefix, configuration.get("groups", {}))
    return configuration


def _merge_keys(configurations: list[dict[str, Any]], table_name: str) -> ChainMap[str, Any]:
    """Return the keys of the table, each taking the value of the strongest configuration."""
    return ChainMap(*(configuration.get(table_name, {}) for configuration in configurations))


def _merge_tables(configurations: list[dict[str, Any]], table_name: str) -> _MergedTable:
    """Return each entry of the table with the level index of its file, the strongest file first."""
    merged: _MergedTable = {}
    for level_index, configuration in enumerate(configurations):
        for name, entry in configuration.get(table_name, {}).items():
            merged.setdefault(name, (level_index, entry))
    return merged


def _convert_entries[Converted](
    merged_table: _MergedTable, convert_entry: Callable[[Any], Converted]
) -> dict[str, Converted]:
    """Return the entries of the merged table, converted and without the level index."""
    return {name: convert_entry(entry) for name, (_level_index, entry) in merged_table.items()}


def read_prepare_command(target_directory: Path) -> list[str] | None:
    """Return the prepare command of the home configuration file, or None without the key.

    Raises UserConfigurationError on the first file that it cannot read or parse, that may not set
    prepare, or whose prepare has another shape, strongest level first.
    """
    prepare_command = None
    for path in _list_configuration_paths(target_directory):
        configuration = _parse_configuration_file(path)
        _check_prepare_level(path, configuration)
        if "prepare" in configuration:
            validate_table(
                f"{path}: ",
                {"prepare": configuration["prepare"]},
                {"prepare": STRING_OR_STRING_LIST_SHAPE},
                error_type=UserConfigurationError,
            )
            prepare_command = _expand_executable(configuration["prepare"])
    return prepare_command


def load_user_configuration(target_directory: Path) -> UserConfiguration:
    """Read config.toml of the target, invocation, and home levels and return the merged configuration.

    A missing file sets no key. Raises UserConfigurationError on the first error of the files,
    strongest level first, or else on the first error of the merged result.
    """
    configuration_paths = _list_configuration_paths(target_directory)
    configurations = [_read_configuration_file(path) for path in configuration_paths]
    merged_tables = {
        table_name: _merge_tables(configurations, table_name) for table_name in _CATALOG_TABLE_NAMES
    }
    _check_merged_tables(configuration_paths, merged_tables)
    _check_group_cycle(configuration_paths, merged_tables["groups"])
    sandboxing_path, sandboxing = next(
        (
            (path, configuration["sandboxing"])
            for path, configuration in zip(configuration_paths, configurations, strict=True)
            if "sandboxing" in configuration
        ),
        (None, "none"),
    )
    configured_podman = _merge_keys(configurations, "podman")
    if sandboxing == "podman" and "image" not in configured_podman:
        raise UserConfigurationError(
            f"{sandboxing_path}: 'podman.image' is required when 'sandboxing' is \"podman\""
        )
    configured_commands = _merge_keys(configurations, "harnesses")
    harness_commands = {
        name: _expand_executable(
            configured_commands.get(name, _DEFAULT_HARNESS_COMMANDS.get(name, name))
        )
        for name in HARNESS_NAMES
    }
    return UserConfiguration(
        harness_commands=harness_commands,
        sandboxing=sandboxing,
        podman_image=configured_podman.get("image"),
        podman_selinux=configured_podman.get("selinux", "confined"),
        mounts=_convert_entries(merged_tables["mounts"], _convert_mount),
        run_records_directory=os.path.expanduser(
            ChainMap(*configurations).get("run_records_directory", _DEFAULT_RUN_RECORDS_DIRECTORY)
        ),
        groups=_convert_entries(merged_tables["groups"], list),
        networks=_convert_entries(merged_tables["networks"], _convert_network_rule),
        variables=_convert_entries(merged_tables["variables"], _convert_variable_entry),
        containers=_convert_entries(merged_tables["containers"], _convert_container_setting),
    )

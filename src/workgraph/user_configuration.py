"""The user configuration file: the settings of a user for every run."""

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from workgraph.harness import HARNESS_NAMES
from workgraph.validation import (
    ASCII_NAME_SHAPE,
    EXCLUDE_SHAPE,
    GROUP_SHAPE,
    HARNESS_COMMAND_SHAPE,
    HOME_SHAPE,
    HOSTS_SHAPE,
    INCLUDE_SHAPE,
    LOOPBACK_PORTS_SHAPE,
    MOUNT_MODE_SHAPE,
    MOUNT_PATH_SHAPE,
    MOUNT_SOURCE_SHAPE,
    NON_EMPTY_TABLE_SHAPE,
    OPEN_SHAPE,
    RUN_MOUNT_SOURCES,
    SANDBOXING_SHAPE,
    SELINUX_SHAPE,
    VARIABLE_NAME_SHAPE,
    VARIABLE_VALUE_SHAPE,
    is_ascii_name,
    is_variable_name,
    parse_host_entry,
    validate_table,
)

if TYPE_CHECKING:
    from workgraph.sandboxing import PreparedDirectory

TOP_LEVEL_KEYS = (
    "harnesses",
    "sandboxing",
    "podman",
    "mounts",
    "networks",
    "variables",
    "containers",
    "groups",
)
PODMAN_SHAPES = {"image": "a non-empty string", "selinux": SELINUX_SHAPE}
MOUNT_SHAPES = {
    "source": MOUNT_SOURCE_SHAPE,
    "mode": MOUNT_MODE_SHAPE,
    "destination": MOUNT_PATH_SHAPE,
    "optional": "a boolean",
    "home": HOME_SHAPE,
    "include": INCLUDE_SHAPE,
    "exclude": EXCLUDE_SHAPE,
    "copy": "a boolean",
}
VARIABLE_ENTRY_SHAPES = {"set": NON_EMPTY_TABLE_SHAPE, "optional": "a boolean"}
RESERVED_VARIABLE_NAMES = (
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
    """The user configuration file is invalid; run and resume refuse to start."""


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


@dataclass(frozen=True)
class NetworkRule:
    """A network rule of the catalog: host entries as lowercase host and port, loopback ports, and open."""

    hosts: frozenset[tuple[str, int]]
    loopback_ports: frozenset[int] = frozenset()
    open: bool = False


@dataclass(frozen=True)
class HostVariable:
    """The host variable that the source of a variable entry names."""

    name: str


@dataclass(frozen=True)
class VariableEntry:
    """A variable entry of the catalog: the variables to set, each a literal or a host variable."""

    variables: dict[str, str | HostVariable]
    optional: bool = False


@dataclass(frozen=True)
class ResolvedVariableEntry:
    """A variable entry after the start check: each kept variable with its value."""

    variables: dict[str, str]


@dataclass(frozen=True)
class ContainerSetting:
    """A container setting of the catalog: an option of the podman run command of a node run."""

    unmask_proc: bool


@dataclass(frozen=True)
class UserConfiguration:
    """The harness commands, sandboxing mode, podman settings, and catalog entries of the user configuration file.

    The start check fills the resolved variable entries.
    """

    harness_commands: dict[str, list[str]]
    sandboxing: str
    podman_image: str | None
    podman_selinux: str
    mounts: dict[str, Mount]
    groups: dict[str, list[str]] = field(default_factory=dict)
    networks: dict[str, NetworkRule] = field(default_factory=dict)
    variables: dict[str, VariableEntry] = field(default_factory=dict)
    containers: dict[str, ContainerSetting] = field(default_factory=dict)
    resolved_variables: dict[str, ResolvedVariableEntry] = field(default_factory=dict)


def _check_catalog_name_shape(message_prefix: str, name: str) -> None:
    """Raise UserConfigurationError unless the name has the shape of every catalog name."""
    if not is_ascii_name(name):
        raise UserConfigurationError(
            f"{message_prefix}catalog name '{name}' must be {ASCII_NAME_SHAPE}"
        )


def _validate_mount(message_prefix: str, name: str, configured_mount: dict[str, Any]) -> None:
    """Raise UserConfigurationError unless the name and the table of a mount are valid."""
    _check_catalog_name_shape(message_prefix, name)
    if not isinstance(configured_mount, dict):
        raise UserConfigurationError(f"{message_prefix}'mounts.{name}' must be a table")
    validate_table(
        message_prefix,
        configured_mount,
        MOUNT_SHAPES,
        f"mounts.{name}.",
        error_type=UserConfigurationError,
    )
    for required_key in ("source", "mode"):
        if required_key not in configured_mount:
            raise UserConfigurationError(
                f"{message_prefix}'mounts.{name}.{required_key}' is required"
            )
    source = configured_mount["source"]
    if source in RUN_MOUNT_SOURCES and "destination" in configured_mount:
        raise UserConfigurationError(
            f"{message_prefix}'mounts.{name}.destination' is not allowed"
            f" when 'mounts.{name}.source' is \"{source}\""
        )
    if "home" in configured_mount and configured_mount["mode"] == "ro":
        raise UserConfigurationError(
            f"{message_prefix}'mounts.{name}.home' is not allowed"
            f" when 'mounts.{name}.mode' is \"ro\""
        )


def _check_catalog_name_is_not_in(
    message_prefix: str,
    name: str,
    other_table: dict[str, Any],
    other_table_name: str,
    table_name: str,
) -> None:
    """Raise UserConfigurationError when the other table of the catalog also defines the name."""
    if name in other_table:
        raise UserConfigurationError(
            f"{message_prefix}catalog name '{name}' is defined in"
            f" '{other_table_name}' and '{table_name}'"
        )


def _read_network_rule(
    message_prefix: str, name: str, configured_rule: dict[str, Any], mounts: dict[str, Mount]
) -> NetworkRule:
    """Return the network rule of a table, or raise UserConfigurationError if it is invalid."""
    _check_catalog_name_shape(message_prefix, name)
    if not isinstance(configured_rule, dict):
        raise UserConfigurationError(f"{message_prefix}'networks.{name}' must be a table")
    validate_table(
        message_prefix,
        configured_rule,
        {"hosts": HOSTS_SHAPE, "loopback_ports": LOOPBACK_PORTS_SHAPE, "open": OPEN_SHAPE},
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
    hosts = frozenset(filter(None, map(parse_host_entry, configured_rule.get("hosts", []))))
    if any(host in ("localhost", "127.0.0.1") for host, _port in hosts):
        raise UserConfigurationError(
            f"{message_prefix}'networks.{name}.hosts' must not list localhost or 127.0.0.1"
        )
    _check_catalog_name_is_not_in(message_prefix, name, mounts, "mounts", "networks")
    return NetworkRule(
        hosts, frozenset(configured_rule.get("loopback_ports", ())), "open" in configured_rule
    )


def _read_variable_entry(
    message_prefix: str,
    name: str,
    configured_entry: Any,
    mounts: dict[str, Mount],
    networks: dict[str, NetworkRule],
) -> VariableEntry:
    """Return the variable entry of a table, or raise UserConfigurationError if it is invalid."""
    _check_catalog_name_shape(message_prefix, name)
    if not isinstance(configured_entry, dict):
        raise UserConfigurationError(f"{message_prefix}'variables.{name}' must be a table")
    validate_table(
        message_prefix,
        configured_entry,
        VARIABLE_ENTRY_SHAPES,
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
        if variable in RESERVED_VARIABLE_NAMES:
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
    _check_catalog_name_is_not_in(message_prefix, name, mounts, "mounts", "variables")
    _check_catalog_name_is_not_in(message_prefix, name, networks, "networks", "variables")
    return VariableEntry(
        variables={
            variable: HostVariable(value["source"]) if isinstance(value, dict) else value
            for variable, value in configured_entry["set"].items()
        },
        optional=configured_entry.get("optional", False),
    )


def _read_container_setting(
    message_prefix: str,
    name: str,
    configured_setting: Any,
    mounts: dict[str, Mount],
    networks: dict[str, NetworkRule],
    variables: dict[str, VariableEntry],
) -> ContainerSetting:
    """Return the container setting of a table, or raise UserConfigurationError if it is invalid."""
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
    _check_catalog_name_is_not_in(message_prefix, name, mounts, "mounts", "containers")
    _check_catalog_name_is_not_in(message_prefix, name, networks, "networks", "containers")
    _check_catalog_name_is_not_in(message_prefix, name, variables, "variables", "containers")
    return ContainerSetting(configured_setting["unmask_proc"])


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


def _validate_groups(
    message_prefix: str,
    configured_groups: dict[str, Any],
    mounts: dict[str, Mount],
    networks: dict[str, NetworkRule],
    variables: dict[str, VariableEntry],
    containers: dict[str, ContainerSetting],
) -> None:
    """Raise UserConfigurationError unless the groups are valid and form no cycle."""
    for name, members in configured_groups.items():
        _check_catalog_name_shape(message_prefix, name)
        validate_table(
            message_prefix,
            {name: members},
            {name: GROUP_SHAPE},
            "groups.",
            error_type=UserConfigurationError,
        )
        _check_catalog_name_is_not_in(message_prefix, name, mounts, "mounts", "groups")
        _check_catalog_name_is_not_in(message_prefix, name, networks, "networks", "groups")
        _check_catalog_name_is_not_in(message_prefix, name, variables, "variables", "groups")
        _check_catalog_name_is_not_in(message_prefix, name, containers, "containers", "groups")
        for member in members:
            if not any(
                member in table
                for table in (mounts, networks, variables, containers, configured_groups)
            ):
                raise UserConfigurationError(
                    f"{message_prefix}group '{name}' lists '{member}', which is not in the catalog"
                )
    cycle = _find_group_cycle(configured_groups)
    if cycle:
        raise UserConfigurationError(f"{message_prefix}groups form a cycle: {' → '.join(cycle)}")


def load_user_configuration() -> UserConfiguration:
    """Read ~/.workgraph/config.toml and return the user configuration.

    Raises UserConfigurationError on the first error of the file.
    """
    path = Path.home() / ".workgraph" / "config.toml"
    try:
        with path.open("rb") as file:
            configuration = tomllib.load(file)
    except FileNotFoundError:
        configuration = {}
    except OSError as error:
        raise UserConfigurationError(f"{path}: {error.strerror}") from error
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as error:
        raise UserConfigurationError(f"{path}: invalid TOML: {error}") from error
    message_prefix = f"{path}: "
    validate_table(
        message_prefix,
        configuration,
        dict.fromkeys(TOP_LEVEL_KEYS, "any value"),
        error_type=UserConfigurationError,
    )
    validate_table(
        message_prefix,
        configuration,
        {**dict.fromkeys(TOP_LEVEL_KEYS, "a table"), "sandboxing": SANDBOXING_SHAPE},
        error_type=UserConfigurationError,
    )
    configured_commands = configuration.get("harnesses", {})
    validate_table(
        message_prefix,
        configured_commands,
        dict.fromkeys(HARNESS_NAMES, HARNESS_COMMAND_SHAPE),
        "harnesses.",
        error_type=UserConfigurationError,
    )
    harness_commands = {}
    for name in HARNESS_NAMES:
        configured_command = configured_commands.get(name, name)
        executable, *leading_arguments = (
            [configured_command] if isinstance(configured_command, str) else configured_command
        )
        harness_commands[name] = [os.path.expanduser(executable), *leading_arguments]
    configured_podman = configuration.get("podman", {})
    validate_table(
        message_prefix,
        configured_podman,
        PODMAN_SHAPES,
        "podman.",
        error_type=UserConfigurationError,
    )
    mounts = {}
    for name, configured_mount in configuration.get("mounts", {}).items():
        _validate_mount(message_prefix, name, configured_mount)
        source = os.path.expanduser(configured_mount["source"])
        destination = os.path.expanduser(configured_mount.get("destination", source))
        configured_include = configured_mount.get("include")
        configured_exclude = configured_mount.get("exclude")
        mounts[name] = Mount(
            source=source,
            destination=os.path.normpath(destination),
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
        )
    networks = {
        name: _read_network_rule(message_prefix, name, configured_rule, mounts)
        for name, configured_rule in configuration.get("networks", {}).items()
    }
    variables = {
        name: _read_variable_entry(message_prefix, name, configured_entry, mounts, networks)
        for name, configured_entry in configuration.get("variables", {}).items()
    }
    containers = {
        name: _read_container_setting(
            message_prefix, name, configured_setting, mounts, networks, variables
        )
        for name, configured_setting in configuration.get("containers", {}).items()
    }
    groups = configuration.get("groups", {})
    _validate_groups(message_prefix, groups, mounts, networks, variables, containers)
    sandboxing = configuration.get("sandboxing", "none")
    if sandboxing == "podman" and "image" not in configured_podman:
        raise UserConfigurationError(
            f"{message_prefix}'podman.image' is required when 'sandboxing' is \"podman\""
        )
    return UserConfiguration(
        harness_commands=harness_commands,
        sandboxing=sandboxing,
        podman_image=configured_podman.get("image"),
        podman_selinux=configured_podman.get("selinux", "confined"),
        mounts=mounts,
        groups=groups,
        networks=networks,
        variables=variables,
        containers=containers,
    )

"""The shapes of the values of the workflow file and the configuration files, and their check."""

import re
from collections.abc import Callable
from typing import Any, TypeGuard, cast

from workgraph.harness.harness import HARNESS_NAMES

NAME_LIST_SHAPE = "a non-empty list of distinct non-empty strings"
OUTCOME_LIST_SHAPE = "a non-empty list of non-empty strings and tables"
TONE_SHAPE = '"success", "attention", "failure", or "neutral"'
EXIT_SHAPE = 'an integer from 0 to 255, a non-empty list of integers from 0 to 255, or "catchall"'
HANDOFF_MODE_SHAPE = '"output", "stdout", "stderr", "forward", or "none"'
STRING_OR_STRING_LIST_SHAPE = "a non-empty string or a non-empty list of non-empty strings"
_ASCII_NAME_PATTERN = re.compile(r"[A-Za-z0-9_-]+")
_ASCII_NAME_CHARACTERS = "ASCII letters, digits, '_', and '-'"
ASCII_NAME_SHAPE = f"a non-empty string of {_ASCII_NAME_CHARACTERS}"
SLOT_LIST_SHAPE = f"a non-empty list of distinct non-empty strings of {_ASCII_NAME_CHARACTERS}"
ACCESS_SHAPE = f"a list of non-empty strings of {_ASCII_NAME_CHARACTERS}"
GROUP_SHAPE = f"a non-empty list of non-empty strings of {_ASCII_NAME_CHARACTERS}"
SANDBOXING_SHAPE = '"podman" or "none"'
SELINUX_SHAPE = '"confined" or "disabled"'
MOUNT_MODE_SHAPE = '"ro" or "rw"'
HOME_SHAPE = ", ".join(f'"{name}"' for name in HARNESS_NAMES[:-1]) + f', or "{HARNESS_NAMES[-1]}"'
MOUNT_PATH_SHAPE = "an absolute path, ~, or a path that starts with ~/"
_RUN_MOUNT_SOURCES = ("@tree", "@git")
MOUNT_SOURCE_SHAPE = (
    'an absolute path, ~, a path that starts with ~/, "@tree", '
    'a path that starts with @tree/, or "@git"'
)
EXCLUDE_SHAPE = "a non-empty list of relative globs with no empty, '.', or '..' component"
INCLUDE_SHAPE = (
    f"{EXCLUDE_SHAPE} and of {{ pattern, copy }} tables that hold such a glob and a boolean"
)
READ_ONLY_PATHS_SHAPE = (
    "a non-empty list of relative paths with no NUL character and no empty, '.', or '..' component"
)
_HOST_PATTERN = re.compile(r"[A-Za-z0-9.-]+")
_HOST_ENTRY_PATTERN = re.compile(rf"(?P<host>{_HOST_PATTERN.pattern})(?::(?P<port>[0-9]{{1,5}}))?")
_HOST_CHARACTERS = "ASCII letters, digits, '.', and '-'"
HOSTS_SHAPE = (
    "a non-empty list of host or host:port strings,"
    f" with host of {_HOST_CHARACTERS}, and port from 1 to 65535"
)
BLOCKED_HOSTS_SHAPE = f"a non-empty list of non-empty strings of {_HOST_CHARACTERS}"
LOOPBACK_PORTS_SHAPE = "a non-empty list of integers from 1 to 65535"
OPEN_SHAPE = "true"
_VARIABLE_NAME_PATTERN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
VARIABLE_NAME_SHAPE = (
    "a non-empty string of ASCII letters, digits, and '_' that does not start with a digit"
)
VARIABLE_VALUE_SHAPE = f"a string without a NUL character or a {{ source }} table whose source is {VARIABLE_NAME_SHAPE}"
NON_EMPTY_TABLE_SHAPE = "a non-empty table"
TRANSITION_SHAPE = "a target string or a non-empty list of transition entries"


def _is_non_empty_string(value: object) -> bool:
    return isinstance(value, str) and value != ""


def _is_non_empty_string_list(value: object) -> TypeGuard[list[str]]:
    return isinstance(value, list) and len(value) > 0 and all(map(_is_non_empty_string, value))


def _is_string_list(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _is_name_list(value: object) -> bool:
    return _is_non_empty_string_list(value) and len(set(value)) == len(value)


def _is_outcome_list(value: object) -> bool:
    return (
        isinstance(value, list)
        and len(value) > 0
        and all(isinstance(item, dict) or _is_non_empty_string(item) for item in value)
    )


def _is_exit_code(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 255


def _is_exit(value: object) -> bool:
    if isinstance(value, list):
        return len(value) > 0 and all(map(_is_exit_code, value))
    return value == "catchall" or _is_exit_code(value)


def _is_string_or_string_list(value: object) -> bool:
    return _is_non_empty_string(value) or _is_non_empty_string_list(value)


def is_ascii_name(value: object) -> bool:
    """Return whether the value is a non-empty string of ASCII letters, digits, '_', and '-'."""
    return isinstance(value, str) and _ASCII_NAME_PATTERN.fullmatch(value) is not None


def is_variable_name(value: object) -> bool:
    """Return whether the value is a non-empty string of ASCII letters, digits, and '_' with no leading digit."""
    return isinstance(value, str) and _VARIABLE_NAME_PATTERN.fullmatch(value) is not None


def _is_variable_value(value: object) -> bool:
    if isinstance(value, dict):
        return set(value) == {"source"} and is_variable_name(value["source"])
    # subprocess.Popen rejects an environment value that holds a NUL character.
    return isinstance(value, str) and "\0" not in value


def _is_non_empty_table(value: object) -> bool:
    return isinstance(value, dict) and len(value) > 0


def _is_transition(value: object) -> bool:
    if isinstance(value, list):
        return len(value) > 0 and all(isinstance(item, dict) for item in value)
    return isinstance(value, str)


def _is_slot_list(value: object) -> bool:
    return _is_name_list(value) and all(is_ascii_name(item) for item in cast(list[str], value))


def _is_access_list(value: object) -> bool:
    return isinstance(value, list) and all(is_ascii_name(item) for item in value)


def _is_group_list(value: object) -> bool:
    return _is_access_list(value) and bool(value)


def _is_mount_path(value: object) -> bool:
    return isinstance(value, str) and (value == "~" or value.startswith(("/", "~/")))


def is_run_mount_source(source: object) -> bool:
    """Return whether the source of a mount is "@tree", "@git", or a path that starts with @tree/."""
    return source in _RUN_MOUNT_SOURCES or (isinstance(source, str) and source.startswith("@tree/"))


def _has_only_named_components(value: object) -> bool:
    return isinstance(value, str) and all(
        component not in ("", ".", "..") for component in value.split("/")
    )


def _is_include_item(value: object) -> bool:
    if isinstance(value, dict):
        return (
            set(value) == {"pattern", "copy"}
            and _has_only_named_components(value["pattern"])
            and isinstance(value["copy"], bool)
        )
    return _has_only_named_components(value)


def _is_include_list(value: object) -> bool:
    return isinstance(value, list) and len(value) > 0 and all(map(_is_include_item, value))


def _is_exclude_list(value: object) -> bool:
    return (
        isinstance(value, list) and len(value) > 0 and all(map(_has_only_named_components, value))
    )


def _is_read_only_path_list(value: object) -> bool:
    return (
        isinstance(value, list)
        and len(value) > 0
        and all(_has_only_named_components(item) and "\0" not in item for item in value)
    )


def _is_port_number(port: int) -> bool:
    return 1 <= port <= 65535


def parse_host_entry(value: object) -> tuple[str, int] | None:
    """Return the lowercase host and the port of a host entry, 443 by default, or None if invalid."""
    match = _HOST_ENTRY_PATTERN.fullmatch(value) if isinstance(value, str) else None
    if match is None:
        return None
    port = int(match["port"] or 443)
    return (match["host"].lower(), port) if _is_port_number(port) else None


def _is_hosts_list(value: object) -> bool:
    return isinstance(value, list) and len(value) > 0 and all(map(parse_host_entry, value))


def _is_blocked_host_list(value: object) -> bool:
    return _is_non_empty_string_list(value) and all(map(_HOST_PATTERN.fullmatch, value))


def _is_positive_integer(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 1


def _is_loopback_port_list(value: object) -> bool:
    return (
        isinstance(value, list)
        and len(value) > 0
        and all(_is_positive_integer(port) and _is_port_number(port) for port in value)
    )


_SHAPE_CHECKS: dict[str, Callable[[object], bool]] = {
    "a string": lambda value: isinstance(value, str),
    "a non-empty string": _is_non_empty_string,
    "a non-empty question": _is_non_empty_string,
    "a table": lambda value: isinstance(value, dict),
    "a list of strings": _is_string_list,
    NAME_LIST_SHAPE: _is_name_list,
    OUTCOME_LIST_SHAPE: _is_outcome_list,
    TONE_SHAPE: lambda value: value in ("success", "attention", "failure", "neutral"),
    EXIT_SHAPE: _is_exit,
    HANDOFF_MODE_SHAPE: lambda value: value in ("output", "stdout", "stderr", "forward", "none"),
    STRING_OR_STRING_LIST_SHAPE: _is_string_or_string_list,
    ASCII_NAME_SHAPE: is_ascii_name,
    SLOT_LIST_SHAPE: _is_slot_list,
    ACCESS_SHAPE: _is_access_list,
    GROUP_SHAPE: _is_group_list,
    HOSTS_SHAPE: _is_hosts_list,
    BLOCKED_HOSTS_SHAPE: _is_blocked_host_list,
    LOOPBACK_PORTS_SHAPE: _is_loopback_port_list,
    OPEN_SHAPE: lambda value: value is True,
    VARIABLE_NAME_SHAPE: is_variable_name,
    VARIABLE_VALUE_SHAPE: _is_variable_value,
    NON_EMPTY_TABLE_SHAPE: _is_non_empty_table,
    TRANSITION_SHAPE: _is_transition,
    SANDBOXING_SHAPE: lambda value: value in ("podman", "none"),
    SELINUX_SHAPE: lambda value: value in ("confined", "disabled"),
    MOUNT_MODE_SHAPE: lambda value: value in ("ro", "rw"),
    HOME_SHAPE: lambda value: value in HARNESS_NAMES,
    MOUNT_PATH_SHAPE: _is_mount_path,
    MOUNT_SOURCE_SHAPE: lambda value: _is_mount_path(value) or is_run_mount_source(value),
    INCLUDE_SHAPE: _is_include_list,
    EXCLUDE_SHAPE: _is_exclude_list,
    READ_ONLY_PATHS_SHAPE: _is_read_only_path_list,
    "a boolean": lambda value: isinstance(value, bool),
    "an integer of at least 1": _is_positive_integer,
    "any value": lambda value: True,
}


def validate_table(
    message_prefix: str,
    table: dict[str, Any],
    field_shapes: dict[str, str],
    path_prefix: str = "",
    *,
    error_type: type[Exception],
) -> None:
    """Raise error_type unless the table holds only the fields of field_shapes, each of its shape."""
    for key, value in table.items():
        if key not in field_shapes:
            raise error_type(f"{message_prefix}unknown key '{path_prefix}{key}'")
        if not _SHAPE_CHECKS[field_shapes[key]](value):
            raise error_type(f"{message_prefix}'{path_prefix}{key}' must be {field_shapes[key]}")

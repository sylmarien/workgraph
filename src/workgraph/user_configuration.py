"""The user configuration file: the settings of a user for every run."""

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from workgraph.harness import HARNESS_NAMES
from workgraph.validation import (
    ASCII_NAME_SHAPE,
    HARNESS_COMMAND_SHAPE,
    MOUNT_MODE_SHAPE,
    MOUNT_PATH_SHAPE,
    MOUNT_SOURCE_SHAPE,
    RUN_MOUNT_SOURCES,
    SANDBOXING_SHAPE,
    SELINUX_SHAPE,
    is_ascii_name,
    validate_table,
)

TOP_LEVEL_KEYS = ("harnesses", "sandboxing", "podman", "mounts")
PODMAN_SHAPES = {"image": "a non-empty string", "selinux": SELINUX_SHAPE}
MOUNT_SHAPES = {
    "source": MOUNT_SOURCE_SHAPE,
    "mode": MOUNT_MODE_SHAPE,
    "destination": MOUNT_PATH_SHAPE,
    "optional": "a boolean",
}


class UserConfigurationError(Exception):
    """The user configuration file is invalid; run and resume refuse to start."""


@dataclass(frozen=True)
class Mount:
    """A bound mount of the catalog, with the source and the destination after ~ expansion."""

    source: str
    destination: str
    read_only: bool
    optional: bool = False


@dataclass(frozen=True)
class UserConfiguration:
    """The harness commands, the sandboxing mode, the podman settings, and the mounts of a user."""

    harness_commands: dict[str, list[str]]
    sandboxing: str
    podman_image: str | None
    podman_selinux: str
    mounts: dict[str, Mount]


def _validate_mount(message_prefix: str, name: str, configured_mount: dict[str, Any]) -> None:
    """Raise UserConfigurationError unless the name and the table of a mount are valid."""
    if not is_ascii_name(name):
        raise UserConfigurationError(
            f"{message_prefix}catalog name '{name}' must be {ASCII_NAME_SHAPE}"
        )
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
        mounts[name] = Mount(
            source=source,
            destination=os.path.normpath(destination),
            read_only=configured_mount["mode"] == "ro",
            optional=configured_mount.get("optional", False),
        )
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
    )

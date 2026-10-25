"""The user configuration file: the settings of a user for every run."""

import os
import tomllib
from pathlib import Path

from workgraph.harness import HARNESS_NAMES
from workgraph.workflow import HARNESS_COMMAND_SHAPE, validate_table


class UserConfigurationError(Exception):
    """The user configuration file is invalid; run and resume refuse to start."""


def load_harness_commands() -> dict[str, list[str]]:
    """Read ~/.workgraph/config.toml and return the harness command of every harness.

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
        message_prefix, configuration, {"harnesses": "any value"}, error_type=UserConfigurationError
    )
    validate_table(
        message_prefix, configuration, {"harnesses": "a table"}, error_type=UserConfigurationError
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
    return harness_commands

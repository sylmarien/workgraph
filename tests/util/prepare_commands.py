"""Helpers that install a prepare command and log its calls."""

import shlex
from collections.abc import Sequence
from pathlib import Path

from tests.util.processes import write_executable
from tests.util.workflow_files import write_user_configuration


def install_prepare_command(
    home: Path,
    script_commands: str,
    leading_arguments: Sequence[str] = (),
    overrides: dict[str, object] | None = None,
) -> Path:
    """Write the prepare command and the home configuration file that names it; return its path.

    The command is a shell script that runs the shell commands. The overrides follow the rules of
    write_workflow and apply after the key prepare.
    """
    script_path = home / "bin" / "prepare"
    script_path.parent.mkdir(exist_ok=True)
    write_executable(script_path, f"#!/bin/sh\n{script_commands}\n")
    configured_command = (
        [str(script_path), *leading_arguments] if leading_arguments else str(script_path)
    )
    write_user_configuration(home, "prepare", {"prepare": configured_command, **(overrides or {})})
    return script_path


def build_log_command(log_file: Path) -> str:
    """Return the command that appends each argument and the output of `pwd -P` to the log file."""
    return f'printf \'%s\\n\' "$@" "$(pwd -P)" >> {shlex.quote(str(log_file))}'

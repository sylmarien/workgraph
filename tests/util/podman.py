"""Helpers of the tests that run podman."""

import json
import os
import secrets
import shlex
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import tomlkit

from tests.util.harness_output import find_flag_value
from tests.util.processes import write_executable

# The stderr line of catatonit, the init process of a container, for a path that does not exist.
CATATONIT_EXEC_FAILURE_LINE = "ERROR (catatonit:2): failed to exec pid1: No such file or directory"


PODMAN_IMAGE = "docker.io/library/debian:bookworm-slim"


# The destination does not exist on the host, so a command that runs there cannot reach a mount.
READ_WRITE_DESTINATION = "/workgraph-probe-rw"


# The `/usr` mount gives the container its shell, and the tree mount holds a fake harness on PATH.
AGENT_CONTAINER_ACCESS = ["usr", "tree", "harness-home"]


# A variable entry that sets a literal and a variable renamed from the host variable `WG_HOST_SOURCE`.
VARIABLE_ENTRY_WITH_A_LITERAL_AND_A_RENAMED_HOST_VARIABLE: dict[str, object] = {
    "probe-variables": {
        "set": {
            "WG_LITERAL": "literal value",
            "WG_RENAMED": {"source": "WG_HOST_SOURCE"},
        }
    }
}


def set_up_agent_container_mounts(
    harness_name: str, harness_home: Path
) -> dict[str, dict[str, str]]:
    """Create the harness home and return the `[mounts]` table that gives an agent node its container."""
    harness_home.mkdir(parents=True, exist_ok=True)
    return {
        "usr": {"source": "/usr", "mode": "ro"},
        "tree": {"source": "@tree", "mode": "rw"},
        "harness-home": {"source": str(harness_home), "mode": "rw", "home": harness_name},
    }


def build_podman_only_path(tmp_path: Path) -> str:
    """Create a directory that holds only a `podman` script and return it as a PATH value.

    The script runs the real podman with the PATH of the test process.
    """
    podman_path = shutil.which("podman")
    assert podman_path is not None
    podman_only_directory = tmp_path / "podman-only-path"
    podman_only_directory.mkdir()
    write_executable(
        podman_only_directory / "podman",
        f'#!/bin/sh\nPATH={shlex.quote(os.environ["PATH"])} exec {shlex.quote(podman_path)} "$@"\n',
    )
    return str(podman_only_directory)


def write_logging_podman_wrapper(directory: Path, podman_path: str, log_file: Path) -> None:
    """Write a `podman` wrapper in the directory that logs its arguments to the file, then runs podman."""
    directory.mkdir()
    podman_wrapper = directory / "podman"
    podman_wrapper.write_text(
        f'#!/bin/sh\nprintf \'%s\\n\' "$*" >> {log_file}\nexec {podman_path} "$@"\n'
    )
    podman_wrapper.chmod(0o755)


def install_logging_podman_wrapper(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Put a logging `podman` wrapper first on PATH and return the log file of its calls.

    The directory of the wrapper is `tmp_path / "podman-wrapper"`.
    """
    podman_path = shutil.which("podman")
    assert podman_path is not None
    podman_log = tmp_path / "podman.log"
    wrapper_directory = tmp_path / "podman-wrapper"
    write_logging_podman_wrapper(wrapper_directory, podman_path, podman_log)
    monkeypatch.setenv("PATH", f"{wrapper_directory}{os.pathsep}{os.environ['PATH']}")
    return podman_log


def find_logged_hooks_directory(podman_log: Path) -> Path:
    """Return the value after `--hooks-dir` in the logged podman call that holds it."""
    [spawn_arguments] = [
        podman_call.split()
        for podman_call in podman_log.read_text().splitlines()
        if "--hooks-dir" in podman_call.split()
    ]
    return Path(find_flag_value(spawn_arguments, "--hooks-dir"))


def list_run_containers(directory: Path) -> list[str]:
    """List the names of the containers that the runs in the directory created, stopped ones too."""
    completed_process = subprocess.run(
        [
            "podman",
            "ps",
            "-a",
            "--filter",
            f"label=workgraph.directory={os.path.realpath(directory)}",
            "--format",
            "{{.Names}}",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return completed_process.stdout.split()


def inspect_run_container(directory: Path) -> dict[str, Any]:
    """Return the `podman inspect` record of the one container of the directory's runs."""
    (container_name,) = list_run_containers(directory)
    completed_process = subprocess.run(
        ["podman", "inspect", container_name],
        check=True,
        capture_output=True,
        text=True,
    )
    inspections: list[dict[str, Any]] = json.loads(completed_process.stdout)
    (inspection,) = inspections
    return inspection


def start_labelled_container(directory_label: str, *, node_run_name: str | None = None) -> str:
    """Start a container with the directory label and the node run label when given, and return its name."""
    container_name = f"leftover-{secrets.token_hex(8)}"
    node_run_label_argv = (
        [] if node_run_name is None else ["--label", f"workgraph.node-run={node_run_name}"]
    )
    subprocess.run(
        [
            "podman",
            "run",
            "--detach",
            "--rm",
            "--name",
            container_name,
            "--label",
            f"workgraph.directory={directory_label}",
            *node_run_label_argv,
            PODMAN_IMAGE,
            "sleep",
            "60",
        ],
        check=True,
        capture_output=True,
    )
    return container_name


def is_container_running(container_name: str) -> bool:
    """Return whether the container exists and runs."""
    completed_process = subprocess.run(
        ["podman", "container", "inspect", "--format", "{{.State.Running}}", container_name],
        capture_output=True,
        text=True,
    )
    return completed_process.returncode == 0 and completed_process.stdout.strip() == "true"


def _install_podman_stand_in(
    directory: Path,
    monkeypatch: pytest.MonkeyPatch,
    subcommand: str,
    subcommand_commands: str,
) -> None:
    """Put a podman on PATH that runs the shell commands for the subcommand and the real podman otherwise."""
    podman_path = shutil.which("podman")
    assert podman_path is not None
    directory.mkdir()
    write_executable(
        directory / "podman",
        "#!/bin/sh\n"
        f'if [ "$1" = {shlex.quote(subcommand)} ]; then {subcommand_commands}; fi\n'
        f'exec {shlex.quote(podman_path)} "$@"\n',
    )
    monkeypatch.setenv("PATH", f"{directory}{os.pathsep}{os.environ['PATH']}")


def install_failing_podman(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failing_subcommand: str
) -> None:
    """Put a podman on PATH that exits 125 for the subcommand and runs the real podman otherwise."""
    _install_podman_stand_in(
        tmp_path / "failing-podman", monkeypatch, failing_subcommand, "exit 125"
    )


def install_podman_with_info_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, info_output: str
) -> None:
    """Put a podman on PATH that prints the text for the subcommand info and runs the real podman otherwise."""
    _install_podman_stand_in(
        tmp_path / "info-podman",
        monkeypatch,
        "info",
        f"printf '%s\\n' {shlex.quote(info_output)}; exit 0",
    )


def install_podman_that_records_its_process_group(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, recorded_subcommand: str
) -> Path:
    """Put a podman on PATH that records its process group for the subcommand, then runs the real one.

    Return the file that receives the process group ID.
    """
    process_group_file = tmp_path / "podman-process-group"
    _install_podman_stand_in(
        tmp_path / "process-group-podman",
        monkeypatch,
        recorded_subcommand,
        f"cut -d ' ' -f 5 /proc/$$/stat > {shlex.quote(str(process_group_file))}",
    )
    return process_group_file


def install_podman_that_interrupts_the_process_group_of_its_parent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, interrupting_subcommand: str
) -> None:
    """Put a podman on PATH that sends SIGINT to a process group for the subcommand, then runs podman.

    The ID of the group is the PID of the parent, so the parent must lead its process group.
    """
    _install_podman_stand_in(
        tmp_path / "interrupting-podman",
        monkeypatch,
        interrupting_subcommand,
        'kill -INT "-$PPID"',
    )


def set_default_seccomp_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, profile_path: Path
) -> None:
    """Make `podman info` name the path as the default seccomp profile of podman."""
    containers_configuration = tmp_path / "seccomp-containers.conf"
    containers_configuration.write_text(
        tomlkit.dumps({"containers": {"seccomp_profile": str(profile_path)}})
    )
    monkeypatch.setenv("CONTAINERS_CONF_OVERRIDE", str(containers_configuration))


def list_memfd_descriptors() -> set[str]:
    """List the open descriptors of the test process that hold a memfd."""
    descriptors = set()
    for descriptor in os.listdir("/proc/self/fd"):
        try:
            link = os.readlink(f"/proc/self/fd/{descriptor}")
        except FileNotFoundError:
            continue
        if link.startswith("/memfd:"):
            descriptors.add(descriptor)
    return descriptors


def parse_environment(env_output: str) -> dict[str, str]:
    """Parse the `NAME=value` lines of an environment listing."""
    return dict(line.split("=", 1) for line in env_output.splitlines())

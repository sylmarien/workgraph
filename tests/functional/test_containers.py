"""Tests of the container of a podman run: the mounts, the environment, and the files of a node run."""

import contextlib
import json
import os
import re
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from tests.helpers import (
    AGENT_CONTAINER_ACCESS,
    CATATONIT_EXEC_FAILURE_LINE,
    CONTAINER_NAME_SUBSTITUTION,
    FIXTURES_DIR,
    PODMAN_IMAGE,
    add_linked_worktree,
    build_claude_session_event,
    build_codex_response,
    build_codex_usage,
    build_outcome_response,
    build_pi_response,
    commit_index,
    find_event,
    find_flag_value,
    find_logged_hooks_directory,
    find_run_record,
    init_repository,
    install_logging_podman_wrapper,
    install_script,
    list_env_file_memfd_descriptors,
    list_run_containers,
    list_run_records,
    mask_durations,
    queue_agent_responses,
    queue_responses,
    read_container_name,
    read_node_run_file,
    read_project_journal,
    read_project_state,
    read_run_state_and_run_records_bytes,
    read_spawn_argv,
    read_spawn_prompts,
    set_up_agent_container_mounts,
    stage_paths,
    write_script,
    write_user_configuration,
    write_workflow,
)
from workgraph.cli import main
from workgraph.run import RUN_STATE_DIR

pytestmark = pytest.mark.usefixtures("podman_image_store")

WORKFLOW_NAME = "contained"
# The destination does not exist on the host, so a command that runs there cannot reach a mount.
READ_ONLY_DESTINATION = "/workgraph-probe-ro"
READ_WRITE_DESTINATION = "/workgraph-probe-rw"
INTERPRETER_SHEBANG_LINE = f"#!{sys.executable}\n"
# The image holds no Python, so a Python script reaches the interpreter of the test process through these mounts.
INTERPRETER_MOUNTS: dict[str, dict[str, str]] = {
    f"interpreter-{index}": {"source": path, "mode": "ro", "destination": path}
    for index, path in enumerate(dict.fromkeys([sys.prefix, sys.base_prefix, sys.base_exec_prefix]))
}
INTERPRETER_ACCESS: list[str] = list(INTERPRETER_MOUNTS)
RUN_STATE_DESTINATION = "/workgraph-run-state"
MISSING_COMMAND = "workgraph-no-such-cmd"
# The commit succeeds only where the git directory is writable, and the touch fails where the
# working tree is read-only.
RUN_GIT_COMMIT_AND_TOUCH_COMMAND = (
    "sh -c 'git -c user.name=probe -c user.email=probe@example.com commit --allow-empty -m probe"
    " && touch README'"
)
# The harness runs only where the test runs, with the environment of workgraph.
HOST_ONLY_HARNESS_SCRIPT = (
    f'test "{CONTAINER_NAME_SUBSTITUTION}" = "$WG_TEST_CONTAINER_NAME"'
    ' && test "$WG_PROBE" = secret && exec claude "$@"'
)
# One line per fact, so the stdout file of the script node run shows each of them.
PRINT_DELIVERY_SCRIPT = """\
#!/bin/sh
printf '%s\\n' "$(cat "$WORKGRAPH_STORE/brief")"
printf '%s\\n' "$(cat "$WORKGRAPH_HANDOFF")"
printf '%s\\n' "$0"
if [ -e /run/.containerenv ]; then echo True; else echo False; fi
"""
# One line for the proxy URL, then one line with the status code the proxy gives each target.
CONNECT_PROBE_SCRIPT = """\
import os
import socket
from urllib.parse import urlsplit

proxy_url = urlsplit(os.environ["HTTPS_PROXY"])
print(os.environ["HTTPS_PROXY"])
for target in ["alpha.invalid:443", "beta.invalid:443", "beta.invalid:443"]:
    with socket.create_connection((proxy_url.hostname, proxy_url.port), timeout=10) as connection:
        connection.sendall(f"CONNECT {target} HTTP/1.1\\r\\n\\r\\n".encode())
        status_line = connection.makefile("rb").readline().decode()
    print(target, status_line.split()[1])
"""
skip_behind_a_proxy = pytest.mark.skipif(
    "HTTPS_PROXY" in os.environ, reason="the test process reaches the internet only through a proxy"
)
# The helper prepends the line `TARGETS = [(host, port), ...]`. The output holds one line for the
# proxy variables, one line for the proxy listener when `HTTPS_PROXY` is set, one line per target,
# and one line for a name lookup.
NETWORK_PROBE_SCRIPT = """\
import os
import socket
from urllib.parse import urlsplit

proxy_variable_names = ["HTTPS_PROXY", "https_proxy", "NO_PROXY", "no_proxy"]
print("proxy variables:" + "".join(f" {name}" for name in sorted(proxy_variable_names) if name in os.environ))
if "HTTPS_PROXY" in os.environ:
    proxy_url = urlsplit(os.environ["HTTPS_PROXY"])
    try:
        socket.create_connection((proxy_url.hostname, proxy_url.port), timeout=10).close()
        print("proxy listener connected")
    except OSError as error:
        print(f"proxy listener {error.strerror}")
for host, port in TARGETS:
    try:
        socket.create_connection((host, port), timeout=10).close()
        print(f"{host}:{port} connected")
    except OSError as error:
        print(f"{host}:{port} {error.strerror}")
try:
    socket.getaddrinfo("example.com", 443)
    print("resolved")
except socket.gaierror:
    print("gaierror")
"""
# The helper prepends the lines `NAMES = [name, ...]` and `TARGETS = [(host, port), ...]`. The output
# holds one line per name with its address or `gaierror`, then one line per target with the bytes
# that its server sent first or `closed`.
DIRECT_CONNECTION_PROBE_SCRIPT = """\
import socket

for name in NAMES:
    try:
        print(name, socket.getaddrinfo(name, None, socket.AF_INET)[0][4][0])
    except socket.gaierror:
        print(name, "gaierror")
for host, port in TARGETS:
    with socket.create_connection((host, port), timeout=10) as connection:
        server_bytes = connection.recv(1024)
        if server_bytes:
            connection.sendall(b"ping")
    print(f"{host}:{port}", server_bytes.decode() or "closed")
"""
# A server of a test gives up after this time, so a connection that never arrives cannot block it.
SERVER_TIMEOUT_SECONDS = 20
VARIABLE_ENTRY_WITH_A_LITERAL_AND_A_RENAMED_HOST_VARIABLE: dict[str, object] = {
    "probe-variables": {
        "set": {
            "WG_LITERAL": "literal value",
            "WG_RENAMED": {"source": "WG_HOST_SOURCE"},
        }
    }
}
COMMAND_NODE_ENVIRONMENT_NAMES_WITH_A_LITERAL_AND_A_RENAMED_VARIABLE = frozenset(
    {"HOME", "PATH", "container", "HOSTNAME", "WG_LITERAL", "WG_RENAMED"}
)


def write_command_workflow(project: Path, command: str, access: list[str]) -> None:
    """Write a workflow of one command node `check` with the command and the access."""
    write_workflow(
        project,
        "command_with_access",
        {"nodes.check.command": command, "nodes.check.access": access},
        WORKFLOW_NAME,
    )


def assert_check_passes(
    capsys: pytest.CaptureFixture[str],
    directory: Path,
    cli_arguments: tuple[str, ...] = ("run", WORKFLOW_NAME, "input"),
    node_run_name: str = "check#1",
) -> str:
    """Run workgraph, assert that the node run of `check` passes to END with no stderr, and return its stdout."""
    assert main(list(cli_arguments)) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: pass\nEND · spent Ns\n"
    assert captured.err == ""
    assert read_node_run_file(node_run_name, "stderr", directory) == ""
    end_event = find_event(directory, node_run_name, "end")
    assert end_event["outcome"] == "pass"
    assert end_event["handoff"] is None
    return read_node_run_file(node_run_name, "stdout", directory)


def assert_spawn_failure(project: Path, capsys: pytest.CaptureFixture[str], message: str) -> None:
    """Run workgraph, and assert that the node run of `check` ends with the spawn failure message."""
    assert main(["run", WORKFLOW_NAME, "input"]) == 2
    assert_spawn_failure_was_reported(project, capsys, message)


def assert_spawn_failure_was_reported(
    project: Path, capsys: pytest.CaptureFixture[str], message: str
) -> None:
    """Assert the output, the journal, and the state of a run that ended with the spawn failure message."""
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: failure\nfailure at check · spent Ns\n"
    assert captured.err == f"{message}\n"
    end_event = find_event(project, "check#1", "end")
    assert end_event["failure"] == message
    assert end_event["target"] is None
    assert end_event["handoff"] is None
    assert read_project_state(project)["stopped"] == "failure"
    assert not (project / RUN_STATE_DIR / "check#1.home").exists()


def assert_spawn_failure_with_no_container(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    message: str,
) -> None:
    """Assert the spawn failure message, and that no `podman run` of the node run of `check` ran."""
    podman_log = install_logging_podman_wrapper(tmp_path, monkeypatch)

    assert_spawn_failure(project, capsys, message)

    podman_calls = podman_log.read_text().splitlines()
    # The call of the start check shows that the run reaches podman through the wrapper.
    assert f"image exists {PODMAN_IMAGE}" in podman_calls
    assert [call for call in podman_calls if "workgraph.node-run=check#1" in call] == []


def assert_catatonit_spawn_failure(
    project: Path, capsys: pytest.CaptureFixture[str], reason: str
) -> None:
    """Assert the spawn failure of the reason, and that the stderr file starts with the catatonit line."""
    assert_spawn_failure(project, capsys, f"node 'check': spawn failure: {reason}")
    first_stderr_line = read_node_run_file("check#1", "stderr", project).splitlines()[0]
    assert re.fullmatch(
        rf"ERROR \(catatonit:\d+\): failed to exec pid1: {re.escape(reason)}", first_stderr_line
    )


def resolve_hosts_in_workgraph(
    monkeypatch: pytest.MonkeyPatch, host_addresses: dict[str, str]
) -> None:
    """Make each host of `host_addresses` resolve to its address in the `workgraph run` process."""
    look_up_address = socket.getaddrinfo

    def look_up_named_host_address(host: Any, *arguments: Any, **options: Any) -> Any:
        return look_up_address(host_addresses.get(host, host), *arguments, **options)

    monkeypatch.setattr(socket, "getaddrinfo", look_up_named_host_address)


def run_probe_script(
    project: Path,
    home: Path,
    capsys: pytest.CaptureFixture[str],
    networks: dict[str, object],
    access: list[str],
    probe_script: str,
) -> list[str]:
    """Run the Python script as the node `check` with the network rules and access, and return its lines."""
    write_user_configuration(home, "podman", {"networks": networks, "mounts": INTERPRETER_MOUNTS})
    write_workflow(
        project,
        "script_with_access",
        {"nodes.check.access": [*access, *INTERPRETER_ACCESS]},
        WORKFLOW_NAME,
    )
    write_script(project, "probe.py", INTERPRETER_SHEBANG_LINE + probe_script)
    return assert_check_passes(capsys, project).splitlines()


def run_network_probe(
    project: Path,
    home: Path,
    capsys: pytest.CaptureFixture[str],
    networks: dict[str, object],
    access: list[str],
    targets: list[tuple[str, int]],
) -> list[str]:
    """Run the script node `check` with the network rules and access, and return the probe lines."""
    probe_script = f"TARGETS = {targets!r}\n{NETWORK_PROBE_SCRIPT}"
    return run_probe_script(project, home, capsys, networks, access, probe_script)


def run_direct_connection_probe(
    project: Path,
    home: Path,
    capsys: pytest.CaptureFixture[str],
    networks: dict[str, object],
    access: list[str],
    names: list[str],
    targets: list[tuple[str, int]],
) -> list[str]:
    """Run the script node `check` that looks up the names and connects to the targets, and return its lines."""
    probe_script = f"NAMES = {names!r}\nTARGETS = {targets!r}\n{DIRECT_CONNECTION_PROBE_SCRIPT}"
    return run_probe_script(project, home, capsys, networks, access, probe_script)


def find_non_loopback_address() -> str:
    """Return the local address of a UDP socket connected to the documentation address 192.0.2.1.

    Skip the test on a machine with no route to this address.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp_socket:
        try:
            udp_socket.connect(("192.0.2.1", 9))
        except OSError:
            pytest.skip("the test machine has no non-loopback address")
        return str(udp_socket.getsockname()[0])


def send_pong_and_read_answer(server: socket.socket) -> bytes:
    """Accept one connection of the server, send `pong`, and return the 4 bytes of the answer."""
    connection, _ = server.accept()
    with connection:
        connection.settimeout(SERVER_TIMEOUT_SECONDS)
        connection.sendall(b"pong")
        return connection.makefile("rb").read(4)


def parse_environment(env_output: str) -> dict[str, str]:
    """Parse the `NAME=value` lines of an environment listing."""
    return dict(line.split("=", 1) for line in env_output.splitlines())


def run_env_command_and_read_container_environment(
    project: Path,
    home: Path,
    capsys: pytest.CaptureFixture[str],
    networks: dict[str, object],
    access: list[str],
    variables: dict[str, object] | None = None,
    groups: dict[str, list[str]] | None = None,
) -> dict[str, str]:
    """Run a command node `env` with the access and return its environment.

    The user configuration file holds the network rules, the variable entries, and the groups.
    """
    write_user_configuration(
        home,
        "podman",
        {"networks": networks, "variables": variables or {}, "groups": groups or {}},
    )
    write_command_workflow(project, "env", access)
    return parse_environment(assert_check_passes(capsys, project))


def run_fan_and_read_stdout(project: Path, capsys: pytest.CaptureFixture[str]) -> dict[str, str]:
    """Run the `fan` workflow, assert that both node runs pass with no stderr, and return the stdout of each."""
    assert main(["run", "fan", "input"]) == 0
    captured = capsys.readouterr()
    lines = mask_durations(captured.out).splitlines()
    assert sorted(lines[:2]) == ["checks/lint: pass", "checks/typecheck: pass"]
    assert lines[2:] == ["checks: pass", "END · spent Ns"]
    assert captured.err == ""
    stdout_of_node_runs = {}
    for node_run_name in ("lint#1", "typecheck#1"):
        assert find_event(project, node_run_name, "end")["outcome"] == "pass"
        assert read_node_run_file(node_run_name, "stderr", project) == ""
        stdout_of_node_runs[node_run_name] = read_node_run_file(node_run_name, "stdout", project)
    return stdout_of_node_runs


def run_claude_agent_and_read_container_environment(
    project: Path,
    home: Path,
    capsys: pytest.CaptureFixture[str],
    mounts: dict[str, dict[str, str]],
    networks: dict[str, object],
    access: list[str],
    variables: dict[str, object] | None = None,
) -> dict[str, str]:
    """Run the `agents` workflow with the mounts, the network rules, the variable entries, and the access.

    Assert that the Claude agent node `plan` ends at END, and return the environment of its container.
    """
    # The script exits 1 on the host, which has no `/run/.containerenv`. It reads the initial
    # environment of its shell, since `env` also shows the `PWD` that the shell exports.
    harness_script = (
        "test -e /run/.containerenv || exit 1; "
        "tr '\\0' '\\n' < /proc/$$/environ > env.txt; "
        'exec claude "$@"'
    )
    write_user_configuration(
        home,
        "podman_harnesses",
        {
            "harnesses": {"claude": ["sh", "-c", harness_script, "sh"]},
            "mounts": mounts,
            "networks": networks,
            "variables": variables or {},
        },
    )
    write_workflow(project, "agents", {"defaults.access": access})
    queue_responses(project, build_outcome_response("done"))
    assert main(["run", "agents", "issue #9"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "plan: done\nEND · spent Ns\n"
    assert captured.err == ""
    assert read_node_run_file("plan#1", "stderr") == ""
    end_event = find_event(project, "plan#1", "end")
    assert end_event["outcome"] == "done"
    assert end_event["target"] == "END"
    assert end_event["handoff"] is None
    assert read_spawn_prompts(project) == ["issue #9"]
    return parse_environment((project / "env.txt").read_text())


def build_mount(source: Path, mode: str, destination: str) -> dict[str, str]:
    """Build the table of one mount of the user configuration file."""
    return {"source": str(source), "mode": mode, "destination": destination}


def test_a_write_to_a_read_only_mount_fails_the_node_run(
    project: Path, home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    command = f"touch {READ_ONLY_DESTINATION}/probe"
    write_user_configuration(
        home,
        "podman",
        {"mounts": {"data": build_mount(source, "ro", READ_ONLY_DESTINATION)}},
    )
    write_command_workflow(project, command, ["data"])
    assert main(["run", WORKFLOW_NAME, "input"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: fail\nEND · spent Ns\n"
    assert captured.err == ""
    assert read_node_run_file("check#1", "stdout") == ""
    stderr_text = read_node_run_file("check#1", "stderr").removesuffix("\n")
    assert "Read-only file system" in stderr_text
    end_event = find_event(project, "check#1", "end")
    assert end_event["outcome"] == "fail"
    assert end_event["handoff"] == (
        f"{command}\n"
        "exit 1\n"
        f"{find_run_record(project) / 'check#1.stdout'}\n"
        f"{find_run_record(project) / 'check#1.stderr'}\n"
        "\n"
        "stderr:\n"
        f"{stderr_text}"
    )
    assert not (source / "probe").exists()


def test_a_write_to_a_read_write_mount_reaches_the_source(
    project: Path, home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    write_user_configuration(
        home,
        "podman",
        {"mounts": {"data": build_mount(source, "rw", READ_WRITE_DESTINATION)}},
    )
    write_command_workflow(project, f"touch {READ_WRITE_DESTINATION}/probe", ["data"])
    assert assert_check_passes(capsys, project) == ""
    assert (source / "probe").is_file()
    assert os.stat(source / "probe").st_uid == os.getuid()


def test_a_mount_whose_source_and_destination_hold_a_comma_and_a_double_quote_gives_the_node_run_its_files(
    project: Path, home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / 'q"uo,te'
    source.mkdir()
    (source / "file").write_text("probe")
    write_user_configuration(
        home,
        "podman",
        {"mounts": {"data": build_mount(source, "ro", '/pro,be"x')}},
    )
    write_command_workflow(project, "cat '/pro,be\"x/file'", ["data"])
    assert assert_check_passes(capsys, project) == "probe"


def test_a_command_node_run_in_a_container_leaves_its_output_in_the_run_record(
    project: Path, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_user_configuration(home, "podman")
    write_command_workflow(
        project, "sh -c 'echo container stdout line; echo container stderr line >&2'", []
    )
    assert main(["run", WORKFLOW_NAME, "input"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: pass\nEND · spent Ns\n"
    assert captured.err == ""
    [run_record] = list_run_records()
    assert run_record.parent == home / ".workgraph" / "run-records" / "default"
    assert find_run_record(project) == run_record
    assert (run_record / "check#1.stdout").read_text() == "container stdout line\n"
    assert (run_record / "check#1.stderr").read_text() == "container stderr line\n"
    assert find_event(project, "check#1", "end")["outcome"] == "pass"
    run_state_directory = project / RUN_STATE_DIR
    assert (run_state_directory / "state.json").is_file()
    run_state_entry_names = [path.name for path in run_state_directory.rglob("*")]
    assert [name for name in run_state_entry_names if name.endswith((".stdout", ".stderr"))] == []
    assert "journal.jsonl" not in run_state_entry_names


def commit_readme(repository: Path) -> None:
    """Commit a tracked `README` in the repository."""
    (repository / "README").write_text("readme\n")
    stage_paths(repository, "README")
    commit_index(repository, "init")


def set_up_linked_worktree(project: Path, tmp_path: Path) -> None:
    """Make the project a linked worktree of a repository under tmp_path."""
    repository = tmp_path / "repository"
    repository.mkdir()
    init_repository(repository)
    commit_readme(repository)
    add_linked_worktree(repository, project)


def set_up_main_working_tree(project: Path, tmp_path: Path) -> None:
    """Make the project the main working tree of a repository."""
    init_repository(project)
    commit_readme(project)


@pytest.mark.parametrize(
    ("set_up_repository", "access"),
    [
        (set_up_linked_worktree, ["usr", "tree", "git"]),
        (set_up_main_working_tree, ["usr", "git", "tree"]),
    ],
    ids=["linked-worktree", "main-working-tree"],
)
def test_a_read_only_run_working_tree_and_a_read_write_run_git_directory_allow_a_commit_and_refuse_an_edit(
    project: Path,
    home: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    set_up_repository: Callable[[Path, Path], None],
    access: list[str],
) -> None:
    set_up_repository(project, tmp_path)
    readme_modification_time = os.stat(project / "README").st_mtime_ns
    # The image has no git, so the read-only `/usr` of the host gives the container its git.
    write_user_configuration(
        home,
        "podman",
        {
            "mounts": {
                "usr": {"source": "/usr", "mode": "ro"},
                "tree": {"source": "@tree", "mode": "ro"},
                "git": {"source": "@git", "mode": "rw"},
            }
        },
    )
    write_command_workflow(project, RUN_GIT_COMMIT_AND_TOUCH_COMMAND, access)
    assert main(["run", WORKFLOW_NAME, "input"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: fail\nEND · spent Ns\n"
    assert captured.err == ""
    # The commit prints its summary on stdout, and the touch fails on stderr.
    stdout_text = read_node_run_file("check#1", "stdout").removesuffix("\n")
    assert re.fullmatch(r"\[\S+ [0-9a-f]+\] probe", stdout_text)
    stderr_text = read_node_run_file("check#1", "stderr").removesuffix("\n")
    assert "Read-only file system" in stderr_text
    end_event = find_event(project, "check#1", "end")
    assert end_event["outcome"] == "fail"
    assert end_event["handoff"] == (
        f"{RUN_GIT_COMMIT_AND_TOUCH_COMMAND}\n"
        "exit 1\n"
        f"{find_run_record(project) / 'check#1.stdout'}\n"
        f"{find_run_record(project) / 'check#1.stderr'}\n"
        "\n"
        "stdout:\n"
        f"{stdout_text}\n"
        "\n"
        "stderr:\n"
        f"{stderr_text}"
    )
    last_commit_summary = subprocess.run(
        ["git", "log", "-1", "--format=%s"], check=True, cwd=project, capture_output=True, text=True
    )
    assert last_commit_summary.stdout == "probe\n"
    assert os.stat(project / "README").st_mtime_ns == readme_modification_time


def test_an_optional_run_working_tree_outside_a_git_working_tree_is_skipped_with_a_journal_event(
    project: Path,
    home: Path,
    capsys: pytest.CaptureFixture[str],
    frozen_clock: None,
) -> None:
    write_user_configuration(
        home,
        "podman",
        {"mounts": {"tree": {"source": "@tree", "mode": "rw", "optional": True}}},
    )
    write_command_workflow(project, "sh -c 'pwd; ls -A'", ["tree"])
    # The container gets no run working tree, so it holds the empty tmpfs at the target directory.
    assert assert_check_passes(capsys, project) == f"{os.path.realpath(project)}\n"
    journal = read_project_journal(project)
    assert [event["event"] for event in journal[:3]] == ["run", "mount_skipped", "start"]
    assert [event["event"] for event in journal].count("mount_skipped") == 1
    skipped_event = journal[1]
    assert set(skipped_event) == {"event", "time", "mount", "source"}
    assert skipped_event["mount"] == "tree"
    assert skipped_event["source"] == "@tree"
    assert main(["show-journal"]) == 0
    assert mask_durations(capsys.readouterr().out) == (
        '2026-08-31T12:02:00+02:00  run: contained "input"\n'
        "2026-08-31T12:02:00+02:00  mount 'tree' skipped: @tree is missing\n"
        "2026-08-31T12:02:00+02:00  check#1: started\n"
        "2026-08-31T12:02:00+02:00  check#1: pass → END  Ns\n"
        "2026-08-31T12:02:00+02:00  END · spent Ns\n"
    )


def test_an_optional_mount_with_a_missing_source_is_skipped_once_for_two_command_nodes(
    project: Path,
    home: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    frozen_clock: None,
) -> None:
    missing_source = tmp_path / "missing"
    write_user_configuration(
        home,
        "podman",
        {
            "mounts": {
                "absent": {
                    **build_mount(missing_source, "ro", READ_ONLY_DESTINATION),
                    "optional": True,
                }
            }
        },
    )
    write_workflow(
        project,
        "chain",
        {
            "nodes.first.command": "true",
            "nodes.first.access": ["absent"],
            "nodes.second.command": "true",
            "nodes.second.access": ["absent"],
        },
        WORKFLOW_NAME,
    )
    assert main(["run", WORKFLOW_NAME, "input"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "first: pass\nsecond: pass\nEND · spent Ns\n"
    assert captured.err == ""
    assert find_event(project, "first#1", "end")["outcome"] == "pass"
    assert find_event(project, "second#1", "end")["outcome"] == "pass"
    skipped_events = [
        event for event in read_project_journal(project) if event["event"] == "mount_skipped"
    ]
    assert len(skipped_events) == 1
    assert set(skipped_events[0]) == {"event", "time", "mount", "source"}
    assert skipped_events[0]["mount"] == "absent"
    assert skipped_events[0]["source"] == str(missing_source)
    assert main(["show-journal"]) == 0
    assert mask_durations(capsys.readouterr().out) == (
        '2026-08-31T12:02:00+02:00  run: contained "input"\n'
        f"2026-08-31T12:02:00+02:00  mount 'absent' skipped: {missing_source} is missing\n"
        "2026-08-31T12:02:00+02:00  first#1: started\n"
        "2026-08-31T12:02:00+02:00  first#1: pass → second  Ns\n"
        "2026-08-31T12:02:00+02:00  second#1: started\n"
        "2026-08-31T12:02:00+02:00  second#1: pass → END  Ns\n"
        "2026-08-31T12:02:00+02:00  END · spent Ns\n"
    )


def test_an_optional_entry_with_a_missing_source_is_skipped_once_for_two_command_nodes(
    project: Path,
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("WG_MISSING", raising=False)
    write_user_configuration(
        home,
        "podman",
        {
            "variables": {
                "token": {
                    "optional": True,
                    "set": {"WG_TOKEN": {"source": "WG_MISSING"}, "WG_MODE": "read"},
                }
            }
        },
    )
    write_workflow(
        project,
        "chain",
        {
            "nodes.first.command": "true",
            "nodes.first.access": ["token"],
            "nodes.second.command": "true",
            "nodes.second.access": ["token"],
        },
        WORKFLOW_NAME,
    )
    assert main(["run", WORKFLOW_NAME, "input"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "first: pass\nsecond: pass\nEND · spent Ns\n"
    assert captured.err == ""
    assert find_event(project, "first#1", "end")["outcome"] == "pass"
    assert find_event(project, "second#1", "end")["outcome"] == "pass"
    journal = read_project_journal(project)
    assert [event["event"] for event in journal[:3]] == ["run", "variable_skipped", "start"]
    assert [event["event"] for event in journal].count("variable_skipped") == 1
    skipped_event = journal[1]
    assert set(skipped_event) == {"event", "time", "entry", "variable", "source"}
    assert skipped_event["entry"] == "token"
    assert skipped_event["variable"] == "WG_TOKEN"
    assert skipped_event["source"] == "WG_MISSING"


def test_a_resume_writes_the_mount_skipped_event_after_its_resume_event(
    project: Path, home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    missing_source = tmp_path / "missing"
    write_command_workflow(project, MISSING_COMMAND, ["absent"])
    assert main(["run", WORKFLOW_NAME, "input"]) == 2
    capsys.readouterr()
    write_command_workflow(project, "true", ["absent"])
    write_user_configuration(
        home,
        "podman",
        {
            "mounts": {
                "absent": {
                    **build_mount(missing_source, "ro", READ_ONLY_DESTINATION),
                    "optional": True,
                }
            }
        },
    )
    assert assert_check_passes(capsys, project, ("resume",), "check#2") == ""
    journal = read_project_journal(project)
    event_names = [event["event"] for event in journal]
    assert event_names.count("mount_skipped") == 1
    skipped_event = journal[event_names.index("resume") + 1]
    assert set(skipped_event) == {"event", "time", "mount", "source"}
    assert skipped_event["event"] == "mount_skipped"
    assert skipped_event["mount"] == "absent"
    assert skipped_event["source"] == str(missing_source)


def test_a_resume_writes_the_variable_skipped_event_after_its_resume_event(
    project: Path,
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("WG_MISSING", raising=False)
    write_command_workflow(project, MISSING_COMMAND, ["token"])
    assert main(["run", WORKFLOW_NAME, "input"]) == 2
    capsys.readouterr()
    write_command_workflow(project, "true", ["token"])
    write_user_configuration(
        home,
        "podman",
        {
            "variables": {
                "token": {
                    "optional": True,
                    "set": {"WG_TOKEN": {"source": "WG_MISSING"}, "WG_MODE": "read"},
                }
            }
        },
    )
    assert assert_check_passes(capsys, project, ("resume",), "check#2") == ""
    journal = read_project_journal(project)
    event_names = [event["event"] for event in journal]
    assert event_names.count("variable_skipped") == 1
    resume_index = event_names.index("resume")
    assert event_names[resume_index:] == ["resume", "variable_skipped", "start", "end", "stop"]
    skipped_event = journal[resume_index + 1]
    assert set(skipped_event) == {"event", "time", "entry", "variable", "source"}
    assert skipped_event["entry"] == "token"
    assert skipped_event["variable"] == "WG_TOKEN"
    assert skipped_event["source"] == "WG_MISSING"


def test_nested_mounts_of_the_run_working_tree_leave_no_host_path_of_another_uid(
    project: Path, home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    set_up_main_working_tree(project, tmp_path)
    (project / "sub").mkdir()
    sub_source = tmp_path / "sub-source"
    sub_source.mkdir()
    real_project = os.path.realpath(project)
    write_user_configuration(
        home,
        "podman",
        {
            "mounts": {
                "tree": {"source": "@tree", "mode": "rw"},
                "git": {"source": "@git", "mode": "ro"},
                "sub": build_mount(sub_source, "ro", os.path.join(real_project, "sub")),
            }
        },
    )
    write_command_workflow(project, "true", ["tree", "git", "sub"])
    assert assert_check_passes(capsys, project) == ""
    # A mount point that podman creates on the host gets a subordinate uid.
    foreign_paths = subprocess.run(
        ["find", real_project, "!", "-uid", str(os.getuid())], capture_output=True, text=True
    )
    assert foreign_paths.returncode == 0
    assert foreign_paths.stdout == ""


def test_a_command_node_run_receives_the_mounts_of_nested_groups(
    project: Path, home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    notes_source = tmp_path / "notes"
    notes_source.mkdir()
    (notes_source / "notes.txt").write_text("from the notes mount\n")
    cache_source = tmp_path / "cache"
    cache_source.mkdir()
    (cache_source / "cache.txt").write_text("from the cache mount\n")
    write_user_configuration(
        home,
        "podman",
        {
            "mounts": {
                "notes": build_mount(notes_source, "ro", "/srv/notes"),
                "cache": build_mount(cache_source, "ro", "/srv/cache"),
            },
            "groups": {"inner": ["cache"], "base": ["notes", "inner"]},
        },
    )
    write_command_workflow(project, "cat /srv/notes/notes.txt /srv/cache/cache.txt", ["base"])
    assert assert_check_passes(capsys, project) == "from the notes mount\nfrom the cache mount\n"


def test_a_mount_reached_twice_through_groups_mounts_once(
    project: Path, home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sources = {name: tmp_path / name for name in ("one", "two")}
    for source in sources.values():
        source.mkdir()
    write_user_configuration(
        home,
        "podman",
        {
            "mounts": {
                name: build_mount(source, "ro", f"/workgraph-probe-{name}")
                for name, source in sources.items()
            },
            "groups": {"pair": ["one", "two"], "second": ["two"]},
        },
    )
    write_command_workflow(project, "true", ["pair", "second", "one"])
    assert assert_check_passes(capsys, project) == ""
    assert "mount_skipped" not in [event["event"] for event in read_project_journal(project)]


def test_an_optional_mount_reached_through_two_groups_is_skipped_once(
    project: Path, home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    missing_source = tmp_path / "missing"
    write_user_configuration(
        home,
        "podman",
        {
            "mounts": {
                "spare": {
                    **build_mount(missing_source, "ro", READ_ONLY_DESTINATION),
                    "optional": True,
                }
            },
            "groups": {"first": ["spare"], "second": ["spare"]},
        },
    )
    write_command_workflow(project, "true", ["first", "second"])
    assert assert_check_passes(capsys, project) == ""
    skipped_events = [
        event for event in read_project_journal(project) if event["event"] == "mount_skipped"
    ]
    assert len(skipped_events) == 1
    assert set(skipped_events[0]) == {"event", "time", "mount", "source"}
    assert skipped_events[0]["mount"] == "spare"
    assert skipped_events[0]["source"] == str(missing_source)


def test_a_prepared_mount_builds_its_prepared_directory_in_the_run_state_directory(
    project: Path, home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "source"
    (source / "projects").mkdir(parents=True)
    (source / "notes.txt").write_text("notes content")
    write_user_configuration(
        home,
        "podman",
        {
            "mounts": {
                "data": {
                    **build_mount(source, "rw", READ_WRITE_DESTINATION),
                    "include": ["projects", {"pattern": "notes.txt", "copy": True}],
                }
            }
        },
    )
    write_command_workflow(
        project,
        f"sh -c 'ls -A {READ_WRITE_DESTINATION}; touch {READ_WRITE_DESTINATION}/probe'",
        ["data"],
    )
    assert assert_check_passes(capsys, project) == "notes.txt\nprojects\n"
    prepared_directory = project / ".workgraph" / "run-state" / "mounts" / "data"
    assert sorted(path.name for path in prepared_directory.iterdir()) == [
        "notes.txt",
        "probe",
        "projects",
    ]
    assert (prepared_directory / "notes.txt").read_text() == "notes content"
    assert not (prepared_directory / "notes.txt").is_symlink()
    assert (prepared_directory / "projects").is_dir()
    assert (prepared_directory / "probe").is_file()
    assert not (source / "probe").exists()
    assert not (project / ".workgraph" / "run" / "mounts").exists()


def test_a_resume_after_a_run_under_sandboxing_none_builds_the_prepared_directory(
    project: Path, home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "source"
    (source / "projects").mkdir(parents=True)
    (source / "projects" / "session.txt").write_text("session content")
    (source / "notes.txt").write_text("notes content")
    write_command_workflow(project, MISSING_COMMAND, ["data"])
    assert main(["run", WORKFLOW_NAME, "input"]) == 2
    capsys.readouterr()
    assert not (project / RUN_STATE_DIR / "mounts").exists()
    write_command_workflow(project, "true", ["data"])
    write_user_configuration(
        home,
        "podman",
        {
            "mounts": {
                "data": {
                    **build_mount(source, "ro", READ_ONLY_DESTINATION),
                    "include": ["projects", {"pattern": "notes.txt", "copy": True}],
                }
            }
        },
    )
    assert assert_check_passes(capsys, project, ("resume",), "check#2") == ""
    prepared_directory = project / RUN_STATE_DIR / "mounts" / "data"
    assert sorted(path.name for path in prepared_directory.iterdir()) == ["notes.txt", "projects"]
    assert (prepared_directory / "projects").is_dir()
    assert list((prepared_directory / "projects").iterdir()) == []
    copied_file = prepared_directory / "notes.txt"
    assert copied_file.is_file()
    assert not copied_file.is_symlink()
    assert copied_file.read_text() == "notes content"
    assert [event["event"] for event in read_project_journal(project)].count("resume") == 1


def test_a_run_removes_a_copied_directory_without_the_owner_write_bit(
    project: Path, home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "source"
    (source / "tools").mkdir(parents=True)
    (source / "tools" / "file.txt").write_text("tool content")
    write_user_configuration(
        home,
        "podman",
        {
            "mounts": {
                "data": {
                    **build_mount(source, "ro", READ_ONLY_DESTINATION),
                    "include": [{"pattern": "tools", "copy": True}],
                }
            }
        },
    )
    write_command_workflow(project, "true", ["data"])
    prepared_directory = project / RUN_STATE_DIR / "mounts" / "data"
    copied_directory = prepared_directory / "tools"
    (source / "tools").chmod(0o555)
    try:
        assert assert_check_passes(capsys, project) == ""
        assert stat.S_IMODE(copied_directory.stat().st_mode) == 0o555
        assert (copied_directory / "file.txt").read_text() == "tool content"
        first_run_event_names = [event["event"] for event in read_project_journal(project)]
        (prepared_directory / "leftover").write_text("first run")
        assert assert_check_passes(capsys, project) == ""
        assert not (prepared_directory / "leftover").exists()
        assert stat.S_IMODE(copied_directory.stat().st_mode) == 0o555
        assert (copied_directory / "file.txt").read_text() == "tool content"
    finally:
        (source / "tools").chmod(0o755)
        with contextlib.suppress(FileNotFoundError):
            copied_directory.chmod(0o755)
    event_names = [event["event"] for event in read_project_journal(project)]
    assert event_names.count("run") == 1
    assert event_names == first_run_event_names


def test_a_copied_entry_that_cannot_be_read_refuses_the_run(
    project: Path, home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    secret_file = source / "secret"
    secret_file.write_text("secret content")
    write_user_configuration(
        home,
        "podman",
        {
            "mounts": {
                "data": {
                    **build_mount(source, "rw", READ_WRITE_DESTINATION),
                    "include": [{"pattern": "secret", "copy": True}],
                }
            }
        },
    )
    write_command_workflow(project, "true", ["data"])
    secret_file.chmod(0o000)
    try:
        assert main(["run", WORKFLOW_NAME, "input"]) == 1
    finally:
        secret_file.chmod(0o600)
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        f"mount 'data': cannot build {os.path.realpath(project)}/{RUN_STATE_DIR}/mounts/data/secret:"
        " Permission denied\n"
    )
    [run_record] = list_run_records()
    assert [path.name for path in run_record.iterdir()] == ["workflow.toml"]
    assert list((project / RUN_STATE_DIR).glob("check#1.*")) == []
    assert list_run_containers(project) == []


def set_up_prepared_claude_home(source: Path) -> dict[str, object]:
    """Fill the source with the entries of a Claude home and return a prepared mount that excludes its configuration."""
    for directory_name in ("hooks", "skills", "plugins", "projects"):
        (source / directory_name).mkdir(parents=True)
    for file_name in ("CLAUDE.md", "settings.json", ".credentials.json"):
        (source / file_name).write_text(file_name)
    return {
        "source": str(source),
        "mode": "rw",
        "home": "claude",
        "exclude": ["CLAUDE.md", "settings.json", "hooks", "skills", "plugins"],
    }


def test_a_prepared_home_mount_shows_the_entries_that_exclude_leaves_and_a_write_to_a_bound_entry_reaches_the_source(
    project: Path, home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "claude-home"
    prepared_mount = {
        **set_up_prepared_claude_home(source),
        "destination": READ_WRITE_DESTINATION,
    }
    write_user_configuration(home, "podman", {"mounts": {"claude-home": prepared_mount}})
    # The command has no shell, so the `sh` runs the two commands.
    write_command_workflow(
        project,
        f"sh -c 'ls -A {READ_WRITE_DESTINATION}; touch {READ_WRITE_DESTINATION}/projects/probe'",
        ["claude-home"],
    )
    assert assert_check_passes(capsys, project) == ".credentials.json\nprojects\n"
    assert (source / "projects" / "probe").is_file()


def test_a_top_level_write_to_a_prepared_mount_stays_in_the_prepared_directory(
    project: Path, home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "claude-home"
    prepared_mount = {
        **set_up_prepared_claude_home(source),
        "destination": READ_WRITE_DESTINATION,
    }
    write_user_configuration(home, "podman", {"mounts": {"claude-home": prepared_mount}})
    write_command_workflow(
        project, f"touch {READ_WRITE_DESTINATION}/top-level-probe", ["claude-home"]
    )
    assert assert_check_passes(capsys, project) == ""
    assert not (source / "top-level-probe").exists()
    assert (project / RUN_STATE_DIR / "mounts" / "claude-home" / "top-level-probe").is_file()


def test_an_excluded_path_inside_a_directory_is_absent_and_its_siblings_are_bound(
    project: Path, home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "claude-home"
    prepared_mount = {
        **set_up_prepared_claude_home(source),
        "destination": READ_WRITE_DESTINATION,
        "exclude": ["projects/secret"],
    }
    (source / "projects" / "other").mkdir()
    (source / "projects" / "secret").mkdir()
    write_user_configuration(home, "podman", {"mounts": {"claude-home": prepared_mount}})
    write_command_workflow(
        project,
        f"sh -c 'ls -A {READ_WRITE_DESTINATION}/projects;"
        f" touch {READ_WRITE_DESTINATION}/projects/other/probe'",
        ["claude-home"],
    )
    assert assert_check_passes(capsys, project) == "other\n"
    assert (source / "projects" / "other" / "probe").is_file()
    assert (source / "projects" / "secret").is_dir()


def test_a_copied_entry_keeps_its_execute_bit_and_a_write_to_it_leaves_the_source_unchanged(
    project: Path, home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    tool = source / "tool"
    tool.write_text("#!/bin/sh\necho from-tool\n")
    tool.chmod(0o755)
    prepared_mount = {
        **build_mount(source, "rw", READ_WRITE_DESTINATION),
        "include": [{"pattern": "tool", "copy": True}],
    }
    write_user_configuration(home, "podman", {"mounts": {"data": prepared_mount}})
    write_command_workflow(
        project,
        f"sh -c '{READ_WRITE_DESTINATION}/tool; echo changed > {READ_WRITE_DESTINATION}/tool'",
        ["data"],
    )
    assert assert_check_passes(capsys, project) == "from-tool\n"
    assert tool.read_text() == "#!/bin/sh\necho from-tool\n"
    assert stat.S_IMODE(tool.stat().st_mode) == 0o755


def test_copy_alone_copies_every_entry_of_a_directory_source(
    project: Path, home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "source"
    (source / "sub").mkdir(parents=True)
    (source / "a.txt").write_text("a content")
    (source / ".hidden").write_text("hidden content")
    (source / "sub" / "file.txt").write_text("sub content")
    prepared_mount = {**build_mount(source, "rw", READ_WRITE_DESTINATION), "copy": True}
    write_user_configuration(home, "podman", {"mounts": {"data": prepared_mount}})
    write_command_workflow(
        project,
        f"sh -c 'ls -A {READ_WRITE_DESTINATION}; echo changed > {READ_WRITE_DESTINATION}/a.txt'",
        ["data"],
    )
    assert assert_check_passes(capsys, project) == ".hidden\na.txt\nsub\n"
    assert (source / "a.txt").read_text() == "a content"
    assert (source / ".hidden").read_text() == "hidden content"
    assert (source / "sub" / "file.txt").read_text() == "sub content"


def test_copy_on_a_file_source_copies_the_file_to_the_destination(
    project: Path, home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "source.txt"
    source.write_text("file content\n")
    prepared_mount = {**build_mount(source, "rw", READ_WRITE_DESTINATION), "copy": True}
    write_user_configuration(home, "podman", {"mounts": {"data": prepared_mount}})
    write_command_workflow(
        project,
        f"sh -c 'cat {READ_WRITE_DESTINATION}; echo changed > {READ_WRITE_DESTINATION}'",
        ["data"],
    )
    assert assert_check_passes(capsys, project) == "file content\n"
    assert source.read_text() == "file content\n"


def test_a_file_in_the_prepared_directory_survives_a_resume_and_run_discard_drops_it(
    project: Path, home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "a").write_text("a content")
    prepared_mount = {
        **build_mount(source, "rw", READ_WRITE_DESTINATION),
        "include": ["a"],
    }
    write_user_configuration(home, "podman", {"mounts": {"data": prepared_mount}})
    note = f"{READ_WRITE_DESTINATION}/note"
    write_workflow(
        project,
        "gated",
        {
            "nodes.check": {
                "command": f"sh -c 'if [ -e {note} ]; then echo kept; fi; touch {note}'",
                "access": ["data"],
                "transitions": {"pass": "approve", "fail": "END"},
            }
        },
        WORKFLOW_NAME,
    )
    parked_output = "approve: parked\nparked at approve: Ship it? · spent Ns\nNo review material.\n"
    note_in_prepared_directory = project / RUN_STATE_DIR / "mounts" / "data" / "note"
    assert main(["run", WORKFLOW_NAME, "input"]) == 4
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: pass\n" + parked_output
    assert captured.err == ""
    assert read_node_run_file("check#1", "stdout", project) == ""
    assert note_in_prepared_directory.is_file()
    assert not (source / "note").exists()
    assert main(["resume", "--decision", "reject", "--feedback", "again"]) == 4
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == (
        "approve: reject\ncheck: pass\napprove: parked\nparked at approve: Ship it? · spent Ns\n"
        'Review material from approve:\n{"received": null, "feedback": "again"}\n'
    )
    assert captured.err == ""
    assert read_node_run_file("check#1", "stdout", project) == ""
    assert read_node_run_file("check#2", "stdout", project) == "kept\n"
    assert main(["run", "--discard", WORKFLOW_NAME, "input"]) == 4
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: pass\n" + parked_output
    assert captured.err == ""
    assert read_node_run_file("check#1", "stdout", project) == ""
    assert not (find_run_record(project) / "check#2.stdout").exists()


def test_a_mount_at_the_destination_of_a_bound_entry_replaces_the_entry(
    project: Path, home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "claude-home"
    prepared_mount = {
        **set_up_prepared_claude_home(source),
        "destination": READ_WRITE_DESTINATION,
    }
    (source / "projects" / "own.txt").write_text("own content")
    other_source = tmp_path / "other-source"
    other_source.mkdir()
    (other_source / "marker").write_text("from-other\n")
    entry_destination = f"{READ_WRITE_DESTINATION}/projects"
    write_user_configuration(
        home,
        "podman",
        {
            "mounts": {
                "claude-home": prepared_mount,
                "other": build_mount(other_source, "ro", entry_destination),
            }
        },
    )
    write_command_workflow(
        project,
        f"sh -c 'cat {entry_destination}/marker; ls -A {entry_destination}'",
        ["claude-home", "other"],
    )
    assert assert_check_passes(capsys, project) == "from-other\nmarker\n"
    assert (source / "projects" / "own.txt").read_text() == "own content"
    assert sorted(path.name for path in other_source.iterdir()) == ["marker"]


def test_a_symbolic_link_to_a_missing_target_is_absent_from_the_container(
    project: Path, home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "source"
    (source / "tools").mkdir(parents=True)
    (source / "tools" / "real.txt").write_text("real content")
    (source / "broken").symlink_to(tmp_path / "missing-target")
    (source / "tools" / "dangling").symlink_to("missing-target")
    prepared_mount = {**build_mount(source, "rw", READ_WRITE_DESTINATION), "copy": True}
    write_user_configuration(home, "podman", {"mounts": {"data": prepared_mount}})
    write_command_workflow(
        project,
        f"sh -c 'ls -A {READ_WRITE_DESTINATION}; ls -A {READ_WRITE_DESTINATION}/tools'",
        ["data"],
    )
    assert assert_check_passes(capsys, project) == "tools\nreal.txt\n"


def test_a_command_node_run_sees_only_home_path_and_the_image_variables(
    project: Path,
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("WG_PROBE", "secret")
    container_environment = run_env_command_and_read_container_environment(
        project, home, capsys, {}, []
    )
    assert set(container_environment) == {"HOME", "PATH", "container", "HOSTNAME"}
    assert container_environment["HOME"] == os.environ["HOME"]
    assert container_environment["PATH"] == os.environ["PATH"]


def test_a_command_node_run_with_a_network_rule_receives_the_proxy_variables(
    project: Path,
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("WG_PROBE", "secret")
    container_environment = run_env_command_and_read_container_environment(
        project, home, capsys, {"web": {"hosts": ["example.com"]}}, ["web"]
    )
    assert set(container_environment) == {
        "HOME",
        "PATH",
        "container",
        "HOSTNAME",
        "HTTPS_PROXY",
        "https_proxy",
        "NO_PROXY",
        "no_proxy",
    }
    assert container_environment["HOME"] == os.environ["HOME"]
    assert container_environment["PATH"] == os.environ["PATH"]
    assert re.fullmatch(r"http://127\.0\.0\.1:\d+", container_environment["HTTPS_PROXY"])
    assert container_environment["https_proxy"] == container_environment["HTTPS_PROXY"]
    assert container_environment["NO_PROXY"] == "localhost,127.0.0.1,::1"
    assert container_environment["no_proxy"] == container_environment["NO_PROXY"]


def test_a_command_node_run_receives_a_literal_and_a_renamed_host_variable(
    project: Path,
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("WG_HOST_SOURCE", "host source value")
    container_environment = run_env_command_and_read_container_environment(
        project,
        home,
        capsys,
        {},
        ["probe-variables"],
        VARIABLE_ENTRY_WITH_A_LITERAL_AND_A_RENAMED_HOST_VARIABLE,
    )
    assert (
        set(container_environment)
        == COMMAND_NODE_ENVIRONMENT_NAMES_WITH_A_LITERAL_AND_A_RENAMED_VARIABLE
    )
    assert container_environment["HOME"] == os.environ["HOME"]
    assert container_environment["PATH"] == os.environ["PATH"]
    assert container_environment["WG_LITERAL"] == "literal value"
    assert container_environment["WG_RENAMED"] == "host source value"


def test_a_command_node_run_receives_the_variables_of_an_entry_that_a_group_lists(
    project: Path,
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("WG_HOST_SOURCE", "host source value")
    container_environment = run_env_command_and_read_container_environment(
        project,
        home,
        capsys,
        {},
        ["probe-group"],
        VARIABLE_ENTRY_WITH_A_LITERAL_AND_A_RENAMED_HOST_VARIABLE,
        {"probe-group": ["probe-variables"]},
    )
    assert (
        set(container_environment)
        == COMMAND_NODE_ENVIRONMENT_NAMES_WITH_A_LITERAL_AND_A_RENAMED_VARIABLE
    )
    assert container_environment["HOME"] == os.environ["HOME"]
    assert container_environment["PATH"] == os.environ["PATH"]
    assert container_environment["WG_LITERAL"] == "literal value"
    assert container_environment["WG_RENAMED"] == "host source value"


def test_no_variable_value_reaches_the_run_record(
    project: Path,
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    literal_marker = "literal-marker-9f3a"
    host_marker = "host-marker-4c7e"
    monkeypatch.setenv("WG_HOST_SOURCE", host_marker)
    write_user_configuration(
        home,
        "podman",
        {
            "variables": {
                "probe-variables": {
                    "set": {
                        "WG_LITERAL": literal_marker,
                        "WG_RENAMED": {"source": "WG_HOST_SOURCE"},
                    }
                }
            }
        },
    )
    write_command_workflow(
        project, """sh -c 'test -n "$WG_LITERAL" && test -n "$WG_RENAMED"'""", ["probe-variables"]
    )
    assert assert_check_passes(capsys, project) == ""
    record_bytes = read_run_state_and_run_records_bytes(project)
    assert any(Path(entry_name).name == "journal.jsonl" for entry_name in record_bytes)
    for file_name, content in record_bytes.items():
        for marker in (literal_marker, host_marker):
            assert content is None or marker.encode() not in content, f"{file_name} holds {marker}"


def test_an_entry_that_sets_containers_conf_reaches_the_container_and_not_podman(
    project: Path,
    home: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    missing_configuration_file = str(tmp_path / "missing.conf")
    container_environment = run_env_command_and_read_container_environment(
        project,
        home,
        capsys,
        {},
        ["probe-conf"],
        {"probe-conf": {"set": {"CONTAINERS_CONF": missing_configuration_file}}},
    )
    assert set(container_environment) == {
        "HOME",
        "PATH",
        "container",
        "HOSTNAME",
        "CONTAINERS_CONF",
    }
    assert container_environment["HOME"] == os.environ["HOME"]
    assert container_environment["PATH"] == os.environ["PATH"]
    assert container_environment["CONTAINERS_CONF"] == missing_configuration_file


def test_an_entry_that_sets_path_replaces_the_container_path_and_not_the_path_of_podman(
    project: Path,
    home: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_user_configuration(
        home,
        "podman",
        {
            "networks": {"alpha": {"hosts": ["alpha.invalid"]}},
            "variables": {"probe-path": {"set": {"PATH": "/marker/bin"}}},
        },
    )
    write_command_workflow(project, "/usr/bin/env", ["alpha", "probe-path"])
    container_environment = parse_environment(assert_check_passes(capsys, project))
    assert set(container_environment) == {
        "HOME",
        "PATH",
        "container",
        "HOSTNAME",
        "HTTPS_PROXY",
        "https_proxy",
        "NO_PROXY",
        "no_proxy",
    }
    assert container_environment["HOME"] == os.environ["HOME"]
    assert container_environment["PATH"] == "/marker/bin"


def test_an_entry_value_reaches_the_container_verbatim_and_workgraph_closes_the_env_file(
    project: Path,
    home: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    verbatim_value = ' lead=#"quoted" trail '
    container_environment = run_env_command_and_read_container_environment(
        project,
        home,
        capsys,
        {},
        ["probe-verbatim"],
        {"probe-verbatim": {"set": {"WG_VERBATIM": verbatim_value}}},
    )
    assert set(container_environment) == {"HOME", "PATH", "container", "HOSTNAME", "WG_VERBATIM"}
    assert container_environment["HOME"] == os.environ["HOME"]
    assert container_environment["PATH"] == os.environ["PATH"]
    assert container_environment["WG_VERBATIM"] == verbatim_value
    assert list_env_file_memfd_descriptors() == set()


def test_an_optional_entry_gives_the_node_run_its_other_variables_and_not_the_skipped_one(
    project: Path,
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("WG_HOST_PRESENT", "host present value")
    monkeypatch.delenv("WG_MISSING", raising=False)
    container_environment = run_env_command_and_read_container_environment(
        project,
        home,
        capsys,
        {},
        ["probe-variables"],
        {
            "probe-variables": {
                "optional": True,
                "set": {
                    "WG_LITERAL": "literal value",
                    "WG_PRESENT": {"source": "WG_HOST_PRESENT"},
                    "WG_ABSENT": {"source": "WG_MISSING"},
                },
            }
        },
    )
    assert set(container_environment) == {
        "HOME",
        "PATH",
        "container",
        "HOSTNAME",
        "WG_LITERAL",
        "WG_PRESENT",
    }
    assert container_environment["HOME"] == os.environ["HOME"]
    assert container_environment["PATH"] == os.environ["PATH"]
    assert container_environment["WG_LITERAL"] == "literal value"
    assert container_environment["WG_PRESENT"] == "host present value"


def test_a_host_variable_set_to_the_empty_string_reaches_the_container_as_an_empty_variable(
    project: Path,
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("WG_HOST_EMPTY", "")
    container_environment = run_env_command_and_read_container_environment(
        project,
        home,
        capsys,
        {},
        ["probe-variables"],
        {
            "probe-variables": {
                "set": {
                    "WG_LITERAL": "literal value",
                    "WG_RENAMED": {"source": "WG_HOST_EMPTY"},
                }
            }
        },
    )
    assert (
        set(container_environment)
        == COMMAND_NODE_ENVIRONMENT_NAMES_WITH_A_LITERAL_AND_A_RENAMED_VARIABLE
    )
    assert container_environment["HOME"] == os.environ["HOME"]
    assert container_environment["PATH"] == os.environ["PATH"]
    assert container_environment["WG_LITERAL"] == "literal value"
    assert container_environment["WG_RENAMED"] == ""


def test_a_denied_connect_gets_403_once_in_the_journal_and_the_listener_closes_with_the_spawn(
    project: Path,
    home: Path,
    capsys: pytest.CaptureFixture[str],
    frozen_clock: None,
) -> None:
    write_user_configuration(
        home,
        "podman",
        {"networks": {"alpha": {"hosts": ["alpha.invalid"]}}, "mounts": INTERPRETER_MOUNTS},
    )
    write_workflow(
        project,
        "script_with_access",
        {"nodes.check.access": ["alpha", *INTERPRETER_ACCESS]},
        WORKFLOW_NAME,
    )
    write_script(project, "probe.py", INTERPRETER_SHEBANG_LINE + CONNECT_PROBE_SCRIPT)
    proxy_line, *status_lines = assert_check_passes(capsys, project).splitlines()
    proxy_match = re.fullmatch(r"http://127\.0\.0\.1:(\d+)", proxy_line)
    assert proxy_match is not None
    assert status_lines == [
        "alpha.invalid:443 502",
        "beta.invalid:443 403",
        "beta.invalid:443 403",
    ]
    denied_events = [
        event for event in read_project_journal(project) if event["event"] == "network_denied"
    ]
    assert len(denied_events) == 1
    assert set(denied_events[0]) == {"event", "time", "node", "host", "port"}
    assert denied_events[0]["node"] == "check#1"
    assert denied_events[0]["host"] == "beta.invalid"
    assert denied_events[0]["port"] == 443
    assert main(["show-journal"]) == 0
    assert mask_durations(capsys.readouterr().out) == (
        '2026-08-31T12:02:00+02:00  run: contained "input"\n'
        "2026-08-31T12:02:00+02:00  check#1: started\n"
        "2026-08-31T12:02:00+02:00  node 'check': network denied beta.invalid:443\n"
        "2026-08-31T12:02:00+02:00  check#1: pass → END  Ns\n"
        "2026-08-31T12:02:00+02:00  END · spent Ns\n"
    )
    with pytest.raises(ConnectionRefusedError):
        socket.create_connection(("127.0.0.1", int(proxy_match.group(1))), timeout=5)


def test_two_fanned_out_node_runs_get_their_own_listener_and_allowlist(
    project: Path,
    home: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_user_configuration(
        home,
        "podman",
        {
            "networks": {
                "alpha": {"hosts": ["alpha.invalid"]},
                "beta": {"hosts": ["beta.invalid"]},
            },
            "mounts": INTERPRETER_MOUNTS,
        },
    )
    write_workflow(
        project,
        "fan",
        {
            "nodes.lint": {"script": "probe.py", "access": ["alpha", *INTERPRETER_ACCESS]},
            "nodes.typecheck": {"script": "probe.py", "access": ["beta", *INTERPRETER_ACCESS]},
        },
    )
    write_script(project, "probe.py", INTERPRETER_SHEBANG_LINE + CONNECT_PROBE_SCRIPT)
    stdout_of_node_runs = run_fan_and_read_stdout(project, capsys)
    lint_proxy_line, *lint_status_lines = stdout_of_node_runs["lint#1"].splitlines()
    typecheck_proxy_line, *typecheck_status_lines = stdout_of_node_runs["typecheck#1"].splitlines()
    assert re.fullmatch(r"http://127\.0\.0\.1:\d+", lint_proxy_line)
    assert re.fullmatch(r"http://127\.0\.0\.1:\d+", typecheck_proxy_line)
    assert lint_proxy_line != typecheck_proxy_line
    assert lint_status_lines == [
        "alpha.invalid:443 502",
        "beta.invalid:443 403",
        "beta.invalid:443 403",
    ]
    assert typecheck_status_lines == [
        "alpha.invalid:443 403",
        "beta.invalid:443 502",
        "beta.invalid:443 502",
    ]
    denied_targets = sorted(
        (event["node"], event["host"], event["port"])
        for event in read_project_journal(project)
        if event["event"] == "network_denied"
    )
    assert denied_targets == [
        ("lint#1", "beta.invalid", 443),
        ("typecheck#1", "alpha.invalid", 443),
    ]


def test_a_node_run_container_gets_no_proxy_variable_of_the_host_environment(
    project: Path,
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    proxy_variable_names = {
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "http_proxy",
        "https_proxy",
        "NO_PROXY",
        "no_proxy",
    }
    for name in proxy_variable_names:
        value = "host.example" if name.lower() == "no_proxy" else "http://host-proxy.example:3128"
        monkeypatch.setenv(name, value)
    write_user_configuration(home, "podman", {"networks": {"web": {"hosts": ["example.com"]}}})
    write_workflow(
        project,
        "fan",
        {
            "nodes.lint": {"command": "env", "access": []},
            "nodes.typecheck": {"command": "env", "access": ["web"]},
        },
    )
    stdout_of_node_runs = run_fan_and_read_stdout(project, capsys)
    assert proxy_variable_names & set(parse_environment(stdout_of_node_runs["lint#1"])) == set()
    typecheck_environment = parse_environment(stdout_of_node_runs["typecheck#1"])
    assert "HTTP_PROXY" not in typecheck_environment
    assert "http_proxy" not in typecheck_environment
    assert re.fullmatch(r"http://127\.0\.0\.1:\d+", typecheck_environment["HTTPS_PROXY"])
    assert typecheck_environment["https_proxy"] == typecheck_environment["HTTPS_PROXY"]
    assert typecheck_environment["NO_PROXY"] == "localhost,127.0.0.1,::1"
    assert typecheck_environment["no_proxy"] == "localhost,127.0.0.1,::1"


def test_a_direct_connection_to_a_host_entry_by_name_reaches_the_server_at_its_pinned_address(
    project: Path,
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    podman_log = install_logging_podman_wrapper(tmp_path, monkeypatch)
    pinned_address = find_non_loopback_address()
    resolve_hosts_in_workgraph(monkeypatch, {"pinned.invalid": pinned_address})

    with (
        ThreadPoolExecutor(max_workers=1) as server_thread,
        socket.create_server((pinned_address, 0)) as server,
    ):
        server.settimeout(SERVER_TIMEOUT_SECONDS)
        server_port = server.getsockname()[1]
        server_exchange = server_thread.submit(send_pong_and_read_answer, server)
        try:
            lines = run_direct_connection_probe(
                project,
                home,
                capsys,
                {"web": {"hosts": [f"pinned.invalid:{server_port}"]}},
                ["web"],
                ["pinned.invalid", "unlisted.invalid"],
                [("pinned.invalid", server_port)],
            )
        finally:
            # The shutdown ends a blocked `accept`, so a failed test does not wait for its timeout.
            server.shutdown(socket.SHUT_RDWR)

    assert lines == [
        f"pinned.invalid {pinned_address}",
        "unlisted.invalid gaierror",
        f"pinned.invalid:{server_port} pong",
    ]
    assert server_exchange.result() == b"ping"
    assert [
        event for event in read_project_journal(project) if event["event"] == "network_denied"
    ] == []
    [spawn_arguments] = [
        podman_call.split()
        for podman_call in podman_log.read_text().splitlines()
        if podman_call.startswith("--hooks-dir ")
    ]
    assert spawn_arguments.count("--add-host") == 1
    assert find_flag_value(spawn_arguments, "--add-host") == f"pinned.invalid:{pinned_address}"
    hooks_directory = find_logged_hooks_directory(podman_log)
    assert hooks_directory.name.startswith("workgraph-hooks-")
    assert not hooks_directory.exists()


def test_two_direct_connections_to_another_address_on_a_pinned_port_are_closed_with_one_network_denied_event(
    project: Path,
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    frozen_clock: None,
) -> None:
    resolve_hosts_in_workgraph(monkeypatch, {"pinned.invalid": "192.0.2.10"})

    lines = run_direct_connection_probe(
        project,
        home,
        capsys,
        {"web": {"hosts": ["pinned.invalid:587"]}},
        ["web"],
        [],
        [("192.0.2.20", 587), ("192.0.2.20", 587)],
    )

    assert lines == ["192.0.2.20:587 closed", "192.0.2.20:587 closed"]
    [denied_event] = [
        event for event in read_project_journal(project) if event["event"] == "network_denied"
    ]
    assert set(denied_event) == {"event", "time", "node", "host", "port"}
    assert denied_event["node"] == "check#1"
    assert denied_event["host"] == "192.0.2.20"
    assert denied_event["port"] == 587
    assert main(["show-journal"]) == 0
    assert mask_durations(capsys.readouterr().out) == (
        '2026-08-31T12:02:00+02:00  run: contained "input"\n'
        "2026-08-31T12:02:00+02:00  check#1: started\n"
        "2026-08-31T12:02:00+02:00  node 'check': network denied 192.0.2.20:587\n"
        "2026-08-31T12:02:00+02:00  check#1: pass → END  Ns\n"
        "2026-08-31T12:02:00+02:00  END · spent Ns\n"
    )


def test_a_direct_connection_to_a_pinned_pair_without_a_server_is_closed_and_writes_no_event(
    project: Path,
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    pinned_address = find_non_loopback_address()
    resolve_hosts_in_workgraph(monkeypatch, {"pinned.invalid": pinned_address})

    # The socket does not listen, so its port stays taken and refuses every connection.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as bound_socket:
        bound_socket.bind((pinned_address, 0))
        port_without_a_server = bound_socket.getsockname()[1]
        lines = run_direct_connection_probe(
            project,
            home,
            capsys,
            {"web": {"hosts": [f"pinned.invalid:{port_without_a_server}"]}},
            ["web"],
            [],
            [("pinned.invalid", port_without_a_server)],
        )

    assert lines == [f"pinned.invalid:{port_without_a_server} closed"]
    assert [
        event for event in read_project_journal(project) if event["event"] == "network_denied"
    ] == []


def test_a_direct_connection_to_a_port_with_no_listener_is_refused_and_a_name_lookup_fails_and_neither_writes_an_event(
    project: Path,
    home: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    lines = run_network_probe(
        project,
        home,
        capsys,
        {"alpha": {"hosts": ["alpha.invalid"]}},
        ["alpha"],
        [("1.1.1.1", 443)],
    )
    assert lines == [
        "proxy variables: HTTPS_PROXY NO_PROXY https_proxy no_proxy",
        "proxy listener connected",
        "1.1.1.1:443 Connection refused",
        "gaierror",
    ]
    assert [
        event for event in read_project_journal(project) if event["event"] == "network_denied"
    ] == []


def test_a_node_run_with_loopback_ports_reaches_only_those_host_loopback_ports_and_has_no_proxy_variable_and_no_dns(
    project: Path,
    home: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with (
        socket.create_server(("127.0.0.1", 0)) as forwarded_listener,
        socket.create_server(("127.0.0.1", 0)) as unforwarded_listener,
    ):
        forwarded_port = forwarded_listener.getsockname()[1]
        unforwarded_port = unforwarded_listener.getsockname()[1]
        lines = run_network_probe(
            project,
            home,
            capsys,
            {"local": {"loopback_ports": [forwarded_port]}},
            ["local"],
            [("127.0.0.1", forwarded_port), ("127.0.0.1", unforwarded_port)],
        )
    assert lines == [
        "proxy variables:",
        f"127.0.0.1:{forwarded_port} connected",
        f"127.0.0.1:{unforwarded_port} Connection refused",
        "gaierror",
    ]


def test_a_node_run_with_hosts_and_loopback_ports_receives_the_proxy_variables_and_reaches_the_host_loopback_port(
    project: Path,
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    resolve_hosts_in_workgraph(monkeypatch, {"example.com": "192.0.2.10"})
    with socket.create_server(("127.0.0.1", 0)) as forwarded_listener:
        forwarded_port = forwarded_listener.getsockname()[1]
        lines = run_network_probe(
            project,
            home,
            capsys,
            {
                "web": {"hosts": ["example.com"]},
                "local": {"loopback_ports": [forwarded_port]},
            },
            ["web", "local"],
            [("127.0.0.1", forwarded_port)],
        )
    assert lines == [
        "proxy variables: HTTPS_PROXY NO_PROXY https_proxy no_proxy",
        "proxy listener connected",
        f"127.0.0.1:{forwarded_port} connected",
        "resolved",
    ]


@skip_behind_a_proxy
def test_a_node_run_with_an_open_rule_reaches_the_internet_directly_and_has_no_proxy_variable(
    project: Path,
    home: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    lines = run_network_probe(
        project,
        home,
        capsys,
        {"internet": {"open": True}},
        ["internet"],
        [("example.com", 443)],
    )
    assert lines == [
        "proxy variables:",
        "example.com:443 connected",
        "resolved",
    ]


@skip_behind_a_proxy
def test_a_node_run_with_an_open_rule_and_loopback_ports_reaches_the_host_loopback_port_and_the_internet(
    project: Path,
    home: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with socket.create_server(("127.0.0.1", 0)) as forwarded_listener:
        forwarded_port = forwarded_listener.getsockname()[1]
        lines = run_network_probe(
            project,
            home,
            capsys,
            {
                "internet": {"open": True},
                "local": {"loopback_ports": [forwarded_port]},
            },
            ["internet", "local"],
            [("127.0.0.1", forwarded_port), ("example.com", 443)],
        )
    assert lines == [
        "proxy variables:",
        f"127.0.0.1:{forwarded_port} connected",
        "example.com:443 connected",
        "resolved",
    ]


@skip_behind_a_proxy
def test_an_open_rule_and_a_rule_with_hosts_give_no_proxy_variable_and_no_network_denied_event(
    project: Path,
    home: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    lines = run_network_probe(
        project,
        home,
        capsys,
        {
            "internet": {"open": True},
            "web": {"hosts": ["example.com"]},
        },
        ["internet", "web"],
        [],
    )
    assert lines == [
        "proxy variables:",
        "resolved",
    ]
    assert [
        event for event in read_project_journal(project) if event["event"] == "network_denied"
    ] == []


def test_a_spawn_failure_of_a_node_run_with_a_network_rule_closes_its_listener(
    project: Path, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # The mount of the run records directory lets the first node run reach the run record.
    run_records_directory = os.path.realpath(home / ".workgraph" / "run-records")
    os.makedirs(run_records_directory)
    write_user_configuration(
        home,
        "podman",
        {
            "mounts": {
                "run-records": build_mount(Path(run_records_directory), "rw", run_records_directory)
            },
            "networks": {"web": {"hosts": ["example.com"]}},
        },
    )
    # The first node run makes the stdout path of the second a directory, so the spawn of the
    # second fails after its listener starts.
    write_workflow(
        project,
        "chain",
        {
            "nodes.first.command": (
                f"sh -c 'mkdir \"$(echo {run_records_directory}/default/*)\"/second#1.stdout'"
            ),
            "nodes.first.access": ["run-records"],
            "nodes.second.access": ["web"],
        },
    )
    assert main(["run", "chain", "input"]) == 2
    captured = capsys.readouterr()
    assert (
        mask_durations(captured.out)
        == "first: pass\nsecond: failure\nfailure at second · spent Ns\n"
    )
    assert captured.err == (
        "node 'second': spawn failure:"
        f" [Errno 21] Is a directory: '{find_run_record() / 'second#1.stdout'}'\n"
    )
    served_listener_names = [
        thread.name for thread in threading.enumerate() if thread.name.startswith("connect-proxy-")
    ]
    assert served_listener_names == []


def test_a_node_run_with_hosts_without_ip_on_path_is_a_spawn_failure(
    project: Path,
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    find_executable = shutil.which

    def find_every_executable_but_ip(executable_name: str) -> str | None:
        return None if executable_name == "ip" else find_executable(executable_name)

    monkeypatch.setattr(shutil, "which", find_every_executable_but_ip)
    write_user_configuration(home, "podman", {"networks": {"web": {"hosts": ["pinned.invalid"]}}})
    write_command_workflow(project, "true", ["web"])
    assert_spawn_failure_with_no_container(
        project,
        tmp_path,
        monkeypatch,
        capsys,
        "node 'check': spawn failure: a node run with hosts needs ip on PATH",
    )


def test_a_host_entry_port_equal_to_a_loopback_port_is_a_spawn_failure_that_names_the_lowest_port(
    project: Path,
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    network_with_two_conflicting_ports = {
        "hosts": ["pinned.invalid:8080", "pinned.invalid:9090"],
        "loopback_ports": [9090, 8080],
    }
    write_user_configuration(
        home, "podman", {"networks": {"web": network_with_two_conflicting_ports}}
    )
    write_command_workflow(project, "true", ["web"])
    assert_spawn_failure_with_no_container(
        project,
        tmp_path,
        monkeypatch,
        capsys,
        "node 'check': spawn failure: host entry port 8080 is a loopback port of the node run",
    )
    served_listener_names = [
        thread.name for thread in threading.enumerate() if thread.name.startswith("connect-proxy-")
    ]
    assert served_listener_names == []


def test_a_host_entry_port_equal_to_the_proxy_port_is_a_spawn_failure(
    project: Path,
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # The test binds the proxy listener, so the host entry can name the proxy port before the run.
    with socket.create_server(("127.0.0.1", 0)) as proxy_listener:
        proxy_port = proxy_listener.getsockname()[1]

        def return_the_bound_listener(address: tuple[str, int]) -> socket.socket:
            assert address == ("127.0.0.1", 0)
            return proxy_listener

        monkeypatch.setattr(socket, "create_server", return_the_bound_listener)
        write_user_configuration(
            home, "podman", {"networks": {"web": {"hosts": [f"pinned.invalid:{proxy_port}"]}}}
        )
        write_command_workflow(project, "true", ["web"])
        assert_spawn_failure_with_no_container(
            project,
            tmp_path,
            monkeypatch,
            capsys,
            f"node 'check': spawn failure: host entry port {proxy_port} is the proxy port",
        )
        # The `with` block still holds the listener, so only the run can have closed it.
        with pytest.raises(ConnectionRefusedError):
            socket.create_connection(("127.0.0.1", proxy_port), timeout=5)


def test_a_network_hook_that_exits_non_zero_is_a_spawn_failure_and_the_command_does_not_run(
    project: Path,
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    podman_log = install_logging_podman_wrapper(tmp_path, monkeypatch)
    # The network hook runs this `ip` and then exits with a non-zero code.
    failing_ip = tmp_path / "podman-wrapper" / "ip"
    failing_ip.write_text("#!/bin/sh\nexit 1\n")
    failing_ip.chmod(0o755)
    write_user_configuration(home, "podman", {"networks": {"web": {"hosts": ["pinned.invalid"]}}})
    write_command_workflow(project, "sh -c 'echo ran'", ["web"])

    assert main(["run", WORKFLOW_NAME, "input"]) == 2

    first_stderr_line = read_node_run_file("check#1", "stderr", project).splitlines()[0]
    assert first_stderr_line.startswith("Error: ")
    reason = first_stderr_line.removeprefix("Error: ")
    # The OCI runtime writes this text, and the executable of the network hook is `sys.executable`.
    assert f"error executing hook `{sys.executable}` (exit code: 1)" in reason
    assert_spawn_failure_was_reported(project, capsys, f"node 'check': spawn failure: {reason}")
    assert read_node_run_file("check#1", "stdout", project) == ""
    assert not find_logged_hooks_directory(podman_log).exists()


@pytest.mark.parametrize(
    ("networks", "access"),
    [
        ({}, []),
        ({"local": {"loopback_ports": [8080]}}, ["local"]),
        ({"internet": {"open": True}}, ["internet"]),
        (
            {"internet": {"open": True}, "web": {"hosts": ["pinned.invalid"]}},
            ["internet", "web"],
        ),
    ],
    ids=["no-network-rule", "loopback-ports-only", "open-rule", "open-rule-with-hosts"],
)
def test_a_node_run_without_hosts_passes_no_hooks_directory_and_no_add_host_and_creates_no_hook_directory(
    project: Path,
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    networks: dict[str, object],
    access: list[str],
) -> None:
    podman_log = install_logging_podman_wrapper(tmp_path, monkeypatch)
    # The host of the open rule with hosts resolves, so a pinned address of it would be possible.
    resolve_hosts_in_workgraph(monkeypatch, {"pinned.invalid": "192.0.2.10"})
    make_temporary_directory = tempfile.mkdtemp
    temporary_directory_names: list[str] = []

    def record_temporary_directory(*arguments: Any, **options: Any) -> str:
        temporary_directory: str = make_temporary_directory(*arguments, **options)
        temporary_directory_names.append(Path(temporary_directory).name)
        return temporary_directory

    monkeypatch.setattr(tempfile, "mkdtemp", record_temporary_directory)
    write_user_configuration(home, "podman", {"networks": networks})
    write_command_workflow(project, "true", access)

    assert assert_check_passes(capsys, project) == ""

    [spawn_arguments] = [
        podman_call.split()
        for podman_call in podman_log.read_text().splitlines()
        if "workgraph.node-run=check#1" in podman_call
    ]
    assert spawn_arguments[0] == "run"
    assert [
        argument
        for argument in spawn_arguments
        if argument.startswith(("--hooks-dir", "--add-host"))
    ] == []
    assert [name for name in temporary_directory_names if name.startswith("workgraph-hooks-")] == []


def test_a_command_node_run_sees_the_home_variable_of_its_home_mount(
    project: Path,
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("WG_PROBE", "secret")
    pi_home = tmp_path / "pi-home"
    pi_home.mkdir()
    write_user_configuration(
        home,
        "podman",
        {"mounts": {"pi-home": {**build_mount(pi_home, "rw", str(pi_home)), "home": "pi"}}},
    )
    write_command_workflow(project, "env", ["pi-home"])
    container_environment = dict(
        line.split("=", 1) for line in assert_check_passes(capsys, project).splitlines()
    )
    assert sorted(container_environment) == sorted(
        ["HOME", "PATH", "PI_CODING_AGENT_DIR", "container", "HOSTNAME"]
    )
    assert container_environment["PI_CODING_AGENT_DIR"] == str(pi_home)
    assert container_environment["HOME"] == os.environ["HOME"]
    assert container_environment["PATH"] == os.environ["PATH"]


def test_the_podman_run_argv_of_a_script_node_run_ends_with_the_image_and_the_script_path(
    project: Path,
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    podman_log = install_logging_podman_wrapper(tmp_path, monkeypatch)
    write_user_configuration(home, "podman")
    write_workflow(
        project,
        "script_with_access",
        {"nodes.check.script": "check.sh", "nodes.check.access": []},
        WORKFLOW_NAME,
    )
    write_script(project, "check.sh", '#!/bin/sh\nprintf \'%s\\n\' "$0" "$#"\n')
    script_path = project / ".workgraph" / "scripts" / "check.sh"

    assert assert_check_passes(capsys, project) == f"{script_path}\n0\n"

    run_calls = [
        podman_call
        for podman_call in podman_log.read_text().splitlines()
        if podman_call.startswith("run ")
    ]
    assert len(run_calls) == 1
    assert run_calls[0].endswith(f" {PODMAN_IMAGE} {script_path}")


def test_a_script_node_run_reads_its_slot_and_handoff_in_the_container(
    project: Path,
    home: Path,
    tmp_path: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    init_repository(project)
    write_user_configuration(
        home,
        "podman",
        {"mounts": set_up_agent_container_mounts("claude", tmp_path / "claude-home")},
    )
    write_workflow(
        project,
        "store",
        {
            "defaults.access": AGENT_CONTAINER_ACCESS,
            "nodes.check": {
                "script": "print_delivery.sh",
                "read": ["brief"],
                "access": [],
                "transitions": {"pass": "END", "fail": "END"},
            },
        },
    )
    write_script(project, "print_delivery.sh", PRINT_DELIVERY_SCRIPT)
    queue_agent_responses(project, "designer", build_outcome_response("done", "Brief."))
    queue_agent_responses(project, "planner", build_outcome_response("done"))
    queue_agent_responses(project, "builder", build_outcome_response("done", "Built."))
    assert main(["run", "store", "issue #9"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == (
        "design: done\nplan: done\nbuild: done\ncheck: pass\nEND · spent Ns\n"
    )
    assert captured.err == ""
    assert read_node_run_file("check#1", "stderr") == ""
    script_path = project / ".workgraph" / "scripts" / "print_delivery.sh"
    assert read_node_run_file("check#1", "stdout") == f"Brief.\nBuilt.\n{script_path}\nTrue\n"
    end_event = find_event(project, "check#1", "end")
    assert end_event["outcome"] == "pass"
    assert end_event["handoff"] is None


def test_a_command_node_run_after_a_resume_reads_the_instruction(
    project: Path,
    home: Path,
    tmp_path: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    init_repository(project)
    write_user_configuration(
        home,
        "podman",
        {"mounts": set_up_agent_container_mounts("claude", tmp_path / "claude-home")},
    )
    write_workflow(
        project,
        "gated_reset",
        {
            "defaults.access": AGENT_CONTAINER_ACCESS,
            # The `test` makes the command pass only in a container.
            "nodes.reset.command": "sh -c 'test -e /run/.containerenv && cat \"$WORKGRAPH_INSTRUCTION\"'",
            "nodes.snapshot.command": "true",
        },
    )
    assert main(["run", "gated_reset", "issue #9"]) == 4
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == (
        "check: pass\napprove: parked\nparked at approve: Reset? · spent Ns\nNo review material.\n"
    )
    assert captured.err == ""
    queue_agent_responses(project, "designer", build_outcome_response("done"))
    assert main(["resume", "--decision", "accept", "--instruction", "I"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == (
        "approve: accept\nreset: pass\ndesign: done\nsnapshot: pass\nEND · spent Ns\n"
    )
    assert captured.err == ""
    assert read_node_run_file("reset#1", "stdout") == "I"
    assert read_node_run_file("reset#1", "stderr") == ""
    assert read_node_run_file("reset#1", "instruction") == "I"
    end_event = find_event(project, "reset#1", "end")
    assert end_event["outcome"] == "pass"
    assert end_event["handoff"] is None
    assert read_node_run_file("design#1", "prompt") == "issue #9\n\nInstruction from the human:\nI"


@pytest.mark.parametrize(
    ("access", "expected_outcome"),
    [
        (["nested-group"], "pass"),
        (["masked"], "fail"),
        ([], "fail"),
    ],
    ids=["unmask-proc-through-a-group", "unmask-proc-false", "no-container-setting"],
)
def test_only_a_container_setting_that_unmasks_proc_lets_a_command_node_run_mount_a_new_proc(
    project: Path,
    home: Path,
    capsys: pytest.CaptureFixture[str],
    access: list[str],
    expected_outcome: str,
) -> None:
    write_user_configuration(
        home,
        "podman",
        {
            "containers": {"nested": {"unmask_proc": True}, "masked": {"unmask_proc": False}},
            "groups": {"nested-group": ["nested"]},
        },
    )
    write_workflow(
        project,
        "command_with_access",
        {
            "nodes.check.command": "unshare --user --map-root-user --pid --fork --mount-proc true",
            "nodes.check.access": access,
        },
        "accessing",
    )
    assert main(["run", "accessing", "input"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == f"check: {expected_outcome}\nEND · spent Ns\n"
    assert captured.err == ""


def test_a_command_node_run_without_access_sees_an_empty_target_directory(
    project: Path, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_user_configuration(home, "podman")
    write_command_workflow(project, "sh -c 'pwd; ls -A'", [])
    # The host target directory holds `.workgraph`, which the container must not show.
    assert assert_check_passes(capsys, project) == f"{os.path.realpath(project)}\n"


def test_a_mount_point_under_the_home_path_belongs_to_the_user_and_the_home_directory_is_deleted(
    project: Path, home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    write_user_configuration(
        home,
        "podman",
        {"mounts": {"probe": build_mount(source, "ro", "~/.config/workgraph-probe")}},
    )
    # Podman creates a missing parent of a mount point as root, so the user owning `~/.config` shows
    # that workgraph made it. The command has no shell, so the `sh` expands `~` with `HOME`.
    write_command_workflow(project, "sh -c 'stat -c %u ~/.config'", ["probe"])
    assert assert_check_passes(capsys, project) == f"{os.getuid()}\n"
    assert not (project / RUN_STATE_DIR / "check#1.home").exists()


def test_a_file_mount_under_the_home_path_shows_the_file(
    project: Path, home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "probe.txt"
    source.write_text("mounted text\n")
    write_user_configuration(
        home,
        "podman",
        {"mounts": {"probe": build_mount(source, "ro", "~/.config/probe.txt")}},
    )
    # The command has no shell, so the `sh` expands `~` with `HOME`.
    write_command_workflow(project, "sh -c 'cat ~/.config/probe.txt'", ["probe"])
    assert assert_check_passes(capsys, project) == "mounted text\n"
    assert not (project / RUN_STATE_DIR / "check#1.home").exists()


def test_a_mount_at_the_home_path_replaces_the_home_directory(
    project: Path, home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    # The run-state mount lets the command list the run state directory while the node run runs.
    (project / RUN_STATE_DIR).mkdir(parents=True)
    write_user_configuration(
        home,
        "podman",
        {
            "mounts": {
                "home": build_mount(source, "rw", "~"),
                "run-state": build_mount(project / RUN_STATE_DIR, "ro", RUN_STATE_DESTINATION),
            }
        },
    )
    # The command has no shell, so the `sh` expands `~` with `HOME`.
    write_command_workflow(
        project, f"sh -c 'touch ~/probe; ls {RUN_STATE_DESTINATION}'", ["home", "run-state"]
    )
    # The run state directory holds the state and no home directory.
    assert assert_check_passes(capsys, project) == "state.json\n"
    assert (source / "probe").is_file()
    assert os.stat(source / "probe").st_uid == os.getuid()
    assert not (project / RUN_STATE_DIR / "check#1.home").exists()


def test_a_mount_at_the_target_directory_replaces_the_tmpfs(
    project: Path, home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "marker.txt").write_text("marker\n")
    write_user_configuration(
        home,
        "podman",
        {"mounts": {"target": build_mount(source, "ro", os.path.realpath(project))}},
    )
    write_command_workflow(project, "ls", ["target"])
    # The host target directory holds only `.workgraph`, which `ls` hides.
    assert assert_check_passes(capsys, project) == "marker.txt\n"
    assert sorted(path.name for path in source.iterdir()) == ["marker.txt"]


def test_a_target_directory_at_the_home_path_gets_no_tmpfs(
    project: Path, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_user_configuration(home, "podman")
    write_command_workflow(home, "sh -c 'pwd; ls -A'", [])
    cli_arguments = ("--directory", str(home), "run", WORKFLOW_NAME, "input")
    # The host home path holds `.workgraph`, which the empty home directory of the node run hides.
    assert assert_check_passes(capsys, home, cli_arguments) == f"{os.path.realpath(home)}\n"
    assert not (home / RUN_STATE_DIR / "check#1.home").exists()


def test_a_command_that_shlex_cannot_split_is_a_spawn_failure(
    project: Path, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_user_configuration(home, "podman")
    # The quote is never closed, so `shlex.split` cannot split the command.
    write_command_workflow(project, "sh -c 'x", [])
    assert_spawn_failure(project, capsys, "node 'check': spawn failure: No closing quotation")


@pytest.mark.parametrize(
    ("command", "reason"),
    [
        (MISSING_COMMAND, "No such file or directory"),
        ("/etc/debian_version", "Permission denied"),
    ],
    ids=["missing-path", "no-executable-bit"],
)
def test_a_command_that_the_container_cannot_start_is_a_spawn_failure(
    project: Path, home: Path, capsys: pytest.CaptureFixture[str], command: str, reason: str
) -> None:
    write_user_configuration(home, "podman")
    write_command_workflow(project, command, [])
    assert_catatonit_spawn_failure(project, capsys, reason)


def test_a_script_whose_shebang_interpreter_the_container_lacks_is_a_spawn_failure(
    project: Path, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_user_configuration(home, "podman")
    write_workflow(
        project,
        "script_with_access",
        {"nodes.check.script": "check.sh", "nodes.check.access": []},
        WORKFLOW_NAME,
    )
    write_script(project, "check.sh", "#!/workgraph-no-such-interpreter\n")
    assert_catatonit_spawn_failure(project, capsys, "No such file or directory")


def test_a_podman_error_before_the_command_starts_is_a_spawn_failure(
    project: Path, home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    # podman cannot mount a directory over a file of the image.
    write_user_configuration(
        home, "podman", {"mounts": {"data": build_mount(source, "ro", "/etc/debian_version")}}
    )
    write_command_workflow(project, "true", ["data"])
    assert main(["run", WORKFLOW_NAME, "input"]) == 2
    first_stderr_line = read_node_run_file("check#1", "stderr", project).splitlines()[0]
    assert first_stderr_line.startswith("Error: ")
    message = f"node 'check': spawn failure: {first_stderr_line.removeprefix('Error: ')}"
    assert capsys.readouterr().err == f"{message}\n"
    assert find_event(project, "check#1", "end")["failure"] == message


@pytest.mark.parametrize("exit_code", [125, 126, 127])
def test_a_command_in_a_container_that_writes_a_podman_error_line_and_exits_as_podman_is_a_spawn_failure(
    project: Path, home: Path, capsys: pytest.CaptureFixture[str], exit_code: int
) -> None:
    write_user_configuration(home, "podman")
    write_command_workflow(project, f"sh -c 'echo \"Error: probe\" >&2; exit {exit_code}'", [])
    assert_spawn_failure(project, capsys, "node 'check': spawn failure: probe")


@pytest.mark.parametrize(
    ("stderr_lines", "exit_code"),
    [
        ([CATATONIT_EXEC_FAILURE_LINE], 2),
        (["Error: probe"], 2),
        (["sh: 1: probe: not found"], 127),
        (["ERROR (catatonit:2): failed to fork: Resource temporarily unavailable"], 1),
        # The first line holds the marker of an exec failure without the catatonit prefix.
        (["probe: failed to exec pid1: Permission denied", CATATONIT_EXEC_FAILURE_LINE], 1),
    ],
    ids=[
        "catatonit-line-exit-code-2",
        "podman-error-line-exit-code-2",
        "exit-code-127-without-podman-error-line",
        "first-line-without-marker",
        "catatonit-line-second",
    ],
)
def test_a_command_in_a_container_that_matches_a_start_failure_rule_only_in_part_fails_the_node_run(
    project: Path,
    home: Path,
    capsys: pytest.CaptureFixture[str],
    stderr_lines: list[str],
    exit_code: int,
) -> None:
    echo_commands = "".join(f'echo "{line}" >&2; ' for line in stderr_lines)
    command = f"sh -c '{echo_commands}exit {exit_code}'"
    write_user_configuration(home, "podman")
    write_command_workflow(project, command, [])
    assert main(["run", WORKFLOW_NAME, "input"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: fail\nEND · spent Ns\n"
    assert captured.err == ""
    end_event = find_event(project, "check#1", "end")
    assert end_event["outcome"] == "fail"
    assert end_event["handoff"] == (
        f"{command}\n"
        f"exit {exit_code}\n"
        f"{find_run_record(project) / 'check#1.stdout'}\n"
        f"{find_run_record(project) / 'check#1.stderr'}\n"
        "\n"
        "stderr:\n" + "\n".join(stderr_lines)
    )


@pytest.mark.parametrize(
    ("harness", "home_variable", "done_response"),
    [
        ("claude", "CLAUDE_CONFIG_DIR", build_outcome_response("done")),
        ("pi", "PI_CODING_AGENT_DIR", build_pi_response("done")),
    ],
    ids=["claude", "pi"],
)
def test_an_agent_node_runs_in_a_container_on_its_home_mount(
    project: Path,
    home: Path,
    tmp_path: Path,
    fake_claude: None,
    fake_pi: None,
    capsys: pytest.CaptureFixture[str],
    harness: str,
    home_variable: str,
    done_response: str,
) -> None:
    init_repository(project)
    harness_home = tmp_path / f"{harness}-home"
    # The script exits 1 on the host, which has no `/run/.containerenv`.
    harness_script = (
        "test -e /run/.containerenv || exit 1; "
        "env > env.txt; "
        f'echo probe > "${home_variable}/probe"; '
        f'exec {harness} "$@"'
    )
    write_user_configuration(
        home,
        "podman_harnesses",
        {
            "harnesses": {harness: ["sh", "-c", harness_script, "sh"]},
            "mounts": set_up_agent_container_mounts(harness, harness_home),
        },
    )
    write_workflow(
        project, "agents", {"defaults.harness": harness, "defaults.access": AGENT_CONTAINER_ACCESS}
    )
    queue_responses(project, done_response)
    assert main(["run", "agents", "issue #9"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "plan: done\nEND · spent Ns\n"
    assert captured.err == ""
    assert read_node_run_file("plan#1", "stderr") == ""
    end_event = find_event(project, "plan#1", "end")
    assert end_event["outcome"] == "done"
    assert end_event["target"] == "END"
    assert end_event["handoff"] is None
    assert read_spawn_prompts(project, harness) == ["issue #9"]
    container_environment = dict(
        line.split("=", 1) for line in (project / "env.txt").read_text().splitlines()
    )
    assert container_environment[home_variable] == str(harness_home)
    assert (harness_home / "probe").read_text() == "probe\n"


@pytest.mark.parametrize(
    "has_home_variable",
    [True, False],
    ids=["home-mount-at-a-chosen-path", "home-mount-at-the-default-harness-home"],
)
def test_an_agent_node_container_receives_only_home_path_and_the_home_variable(
    project: Path,
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    has_home_variable: bool,
) -> None:
    monkeypatch.setenv("WG_PROBE", "secret")
    monkeypatch.setenv("WORKGRAPH_STORE", str(tmp_path))
    init_repository(project)
    harness_home = tmp_path / "claude-home"
    mounts = set_up_agent_container_mounts("claude", harness_home)
    # The container mounts a destination at `~/.claude` under its home path.
    destination = str(harness_home) if has_home_variable else "~/.claude"
    mounts["harness-home"]["destination"] = destination
    container_environment = run_claude_agent_and_read_container_environment(
        project, home, capsys, mounts, {}, AGENT_CONTAINER_ACCESS
    )
    expected_names = ["HOME", "PATH", "container", "HOSTNAME"]
    if has_home_variable:
        expected_names.append("CLAUDE_CONFIG_DIR")
        assert container_environment["CLAUDE_CONFIG_DIR"] == str(harness_home)
    assert sorted(container_environment) == sorted(expected_names)
    assert container_environment["HOME"] == os.environ["HOME"]
    assert container_environment["PATH"] == os.environ["PATH"]


def test_a_claude_agent_node_run_with_a_network_rule_receives_the_proxy_variables_and_claude_code_proxy_resolves_hosts(  # noqa: E501
    project: Path,
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("WG_PROBE", "secret")
    monkeypatch.setenv("WORKGRAPH_STORE", str(tmp_path))
    init_repository(project)
    harness_home = tmp_path / "claude-home"
    container_environment = run_claude_agent_and_read_container_environment(
        project,
        home,
        capsys,
        set_up_agent_container_mounts("claude", harness_home),
        {"web": {"hosts": ["example.com"]}},
        [*AGENT_CONTAINER_ACCESS, "web"],
    )
    assert set(container_environment) == {
        "HOME",
        "PATH",
        "container",
        "HOSTNAME",
        "CLAUDE_CONFIG_DIR",
        "HTTPS_PROXY",
        "https_proxy",
        "NO_PROXY",
        "no_proxy",
        "CLAUDE_CODE_PROXY_RESOLVES_HOSTS",
    }
    assert container_environment["HOME"] == os.environ["HOME"]
    assert container_environment["PATH"] == os.environ["PATH"]
    assert container_environment["CLAUDE_CONFIG_DIR"] == str(harness_home)
    assert re.fullmatch(r"http://127\.0\.0\.1:\d+", container_environment["HTTPS_PROXY"])
    assert container_environment["https_proxy"] == container_environment["HTTPS_PROXY"]
    assert container_environment["NO_PROXY"] == "localhost,127.0.0.1,::1"
    assert container_environment["no_proxy"] == container_environment["NO_PROXY"]
    assert container_environment["CLAUDE_CODE_PROXY_RESOLVES_HOSTS"] == "1"


def test_a_claude_agent_node_container_receives_the_variables_of_its_entries(
    project: Path,
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("WG_PROBE", "secret")
    monkeypatch.setenv("WORKGRAPH_STORE", str(tmp_path))
    monkeypatch.setenv("WG_HOST_SOURCE", "host source value")
    init_repository(project)
    harness_home = tmp_path / "claude-home"
    container_environment = run_claude_agent_and_read_container_environment(
        project,
        home,
        capsys,
        set_up_agent_container_mounts("claude", harness_home),
        {},
        [*AGENT_CONTAINER_ACCESS, "probe-variables"],
        VARIABLE_ENTRY_WITH_A_LITERAL_AND_A_RENAMED_HOST_VARIABLE,
    )
    assert set(container_environment) == {
        "HOME",
        "PATH",
        "container",
        "HOSTNAME",
        "CLAUDE_CONFIG_DIR",
        "WG_LITERAL",
        "WG_RENAMED",
    }
    assert container_environment["HOME"] == os.environ["HOME"]
    assert container_environment["PATH"] == os.environ["PATH"]
    assert container_environment["CLAUDE_CONFIG_DIR"] == str(harness_home)
    assert container_environment["WG_LITERAL"] == "literal value"
    assert container_environment["WG_RENAMED"] == "host source value"


def test_the_next_node_run_resumes_its_session_in_a_new_container_on_the_same_home_mount(
    project: Path,
    home: Path,
    tmp_path: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    init_repository(project)
    harness_home = tmp_path / "claude-home"
    # Each spawn records its container and the container that wrote the probe file before it.
    harness_script = (
        f'echo "{CONTAINER_NAME_SUBSTITUTION},'
        '$(cat "$CLAUDE_CONFIG_DIR/probe" 2>/dev/null)" >> seen.txt; '
        f'echo "{CONTAINER_NAME_SUBSTITUTION}" > "$CLAUDE_CONFIG_DIR/probe"; '
        'exec claude "$@"'
    )
    write_user_configuration(
        home,
        "podman_harnesses",
        {
            "harnesses": {"claude": ["sh", "-c", harness_script, "sh"]},
            "mounts": set_up_agent_container_mounts("claude", harness_home),
        },
    )
    write_workflow(project, "rework", {"defaults.access": AGENT_CONTAINER_ACCESS})
    queue_responses(
        project, build_outcome_response("rework", session="plan-1"), build_outcome_response("done")
    )
    assert main(["run", "rework", "issue #9"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "plan: rework\nplan: done\nEND · spent Ns\n"
    assert captured.err == ""
    first_end_event = find_event(project, "plan#1", "end")
    assert first_end_event["outcome"] == "rework"
    assert first_end_event["target"] == "plan"
    second_end_event = find_event(project, "plan#2", "end")
    assert second_end_event["outcome"] == "done"
    assert second_end_event["target"] == "END"
    assert "fallback" not in [event["event"] for event in read_project_journal(project)]
    for node_run_name in ("plan#1", "plan#2"):
        assert read_node_run_file(node_run_name, "stderr") == ""
    first_argv, second_argv = read_spawn_argv(project)
    assert "--resume" not in first_argv
    assert find_flag_value(second_argv, "--resume") == "plan-1"
    (first_container_name, first_probe), (second_container_name, second_probe) = (
        line.split(",") for line in (project / "seen.txt").read_text().splitlines()
    )
    assert first_container_name != ""
    assert second_container_name != first_container_name
    assert first_probe == ""
    assert second_probe == first_container_name
    assert (harness_home / "probe").read_text() == f"{second_container_name}\n"


def test_a_fallback_spawns_in_its_own_container_and_no_container_remains(
    project: Path,
    home: Path,
    tmp_path: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    init_repository(project)
    # Each spawn records its container name, whether it finds the podman container file, and
    # the value of the variable of an entry.
    harness_script = (
        f'echo "{CONTAINER_NAME_SUBSTITUTION},'
        '$(test -e /run/.containerenv && echo container),$WG_LITERAL" >> seen.txt; '
        'exec claude "$@"'
    )
    write_user_configuration(
        home,
        "podman_harnesses",
        {
            "harnesses": {"claude": ["sh", "-c", harness_script, "sh"]},
            "mounts": set_up_agent_container_mounts("claude", tmp_path / "claude-home"),
            "variables": {"probe-literal": {"set": {"WG_LITERAL": "literal value"}}},
        },
    )
    write_workflow(
        project, "rework", {"defaults.access": [*AGENT_CONTAINER_ACCESS, "probe-literal"]}
    )
    queue_responses(
        project,
        build_outcome_response("rework", session="plan-1"),
        "EXIT1",
        build_outcome_response("done"),
    )
    assert main(["run", "rework", "issue #9"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "plan: rework\nplan: done\nEND · spent Ns\n"
    assert captured.err == ""
    first_end_event = find_event(project, "plan#1", "end")
    assert first_end_event["outcome"] == "rework"
    assert first_end_event["target"] == "plan"
    second_end_event = find_event(project, "plan#2", "end")
    assert second_end_event["outcome"] == "done"
    assert second_end_event["target"] == "END"
    assert second_end_event["handoff"] is None
    fallback_event = find_event(project, "plan#2", "fallback")
    assert fallback_event["error"] == "node 'plan': agent exited with code 1"
    assert [event["event"] for event in read_project_journal(project)].count("fallback") == 1
    first_argv, resumed_argv, fresh_argv = read_spawn_argv(project)
    assert "--resume" not in first_argv
    assert find_flag_value(resumed_argv, "--resume") == "plan-1"
    assert "--resume" not in fresh_argv
    for stream in ("stderr", "resume.stderr"):
        assert read_node_run_file("plan#2", stream) == ""
    container_names, container_markers, literal_values = zip(
        *(line.split(",") for line in (project / "seen.txt").read_text().splitlines()),
        strict=True,
    )
    assert container_markers == ("container", "container", "container")
    assert literal_values == ("literal value", "literal value", "literal value")
    assert len(set(container_names)) == 3
    assert list_run_containers(project) == []
    assert list((project / RUN_STATE_DIR).glob("*.home")) == []


def test_fanned_out_agent_node_runs_run_in_their_own_containers(
    project: Path,
    home: Path,
    tmp_path: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    init_repository(project)
    # Each spawn records its container.
    harness_script = f'echo "{CONTAINER_NAME_SUBSTITUTION}" >> seen.txt; exec claude "$@"'
    write_user_configuration(
        home,
        "podman_harnesses",
        {
            "harnesses": {"claude": ["sh", "-c", harness_script, "sh"]},
            "mounts": set_up_agent_container_mounts("claude", tmp_path / "claude-home"),
        },
    )
    write_workflow(project, "fan_agents", {"defaults.access": AGENT_CONTAINER_ACCESS})
    queue_agent_responses(project, "linter", build_outcome_response("pass"))
    queue_agent_responses(project, "reviewer", build_outcome_response("pass"))
    queue_agent_responses(project, "summarizer", build_outcome_response("done"))
    assert main(["run", "fan_agents", "issue #9"]) == 0
    captured = capsys.readouterr()
    lines = mask_durations(captured.out).splitlines()
    assert sorted(lines[:3]) == ["checks/lint: pass", "checks/review: pass", "checks/smoke: pass"]
    assert lines[3:] == ["checks: pass", "summarize: done", "END · spent Ns"]
    assert captured.err == ""
    for node_run_name, outcome in (
        ("lint#1", "pass"),
        ("review#1", "pass"),
        ("smoke#1", "pass"),
        ("summarize#1", "done"),
    ):
        assert find_event(project, node_run_name, "end")["outcome"] == outcome
        assert read_node_run_file(node_run_name, "stderr") == ""
    agent_names = [find_flag_value(argv, "--agent") for argv in read_spawn_argv(project)]
    assert sorted(agent_names) == ["linter", "reviewer", "summarizer"]
    containers_of_spawns = (project / "seen.txt").read_text().splitlines()
    assert len(containers_of_spawns) == 3
    assert len(set(containers_of_spawns)) == 3


def test_a_codex_agent_node_runs_in_a_container_on_its_home_mount_and_prices_by_its_login(
    project: Path,
    home: Path,
    tmp_path: Path,
    fake_codex: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    init_repository(project)
    codex_home = tmp_path / "codex-home"
    mounts = set_up_agent_container_mounts("codex", codex_home)
    # The home has no `.codex/auth.json`, so only the home mount source tells the login mode.
    (codex_home / "auth.json").write_text(json.dumps({"auth_mode": "chatgpt"}))
    # The script copies the schema file and then tries to append to it.
    harness_script = (
        "env > env.txt; "
        'for argument in "$@"; do '
        'if [ "$previous" = --output-schema ]; then schema="$argument"; fi; '
        'previous="$argument"; done; '
        'cat "$schema" > schema.txt; '
        '{ echo x >> "$schema"; } 2>/dev/null; '
        "echo $? > write-status.txt; "
        'exec codex "$@"'
    )
    write_user_configuration(
        home,
        "podman_harnesses",
        {"harnesses": {"codex": ["sh", "-c", harness_script, "sh"]}, "mounts": mounts},
    )
    write_workflow(
        project,
        "agents",
        {
            "defaults.harness": "codex",
            "defaults.model": "gpt-5.6-sol",
            "defaults.access": AGENT_CONTAINER_ACCESS,
        },
    )
    # The usage holds one cache write token per thousand input tokens, which a ChatGPT login does not pay.
    usage_event = build_codex_usage(
        input_tokens=3000,
        cached_input_tokens=1000,
        cache_write_input_tokens=1000,
        output_tokens=1000,
    )
    queue_responses(project, f"{build_codex_response('done')}\t{usage_event}")
    assert main(["run", "agents", "issue #9"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "plan: done\nEND · spent Ns · $0.02\n"
    assert captured.err == ""
    assert read_node_run_file("plan#1", "stderr") == ""
    end_event = find_event(project, "plan#1", "end")
    assert end_event["outcome"] == "done"
    assert end_event["target"] == "END"
    assert end_event["handoff"] is None
    # (3000 - 1000 - 1000) * 4.00 + 1000 * 0.40 + 1000 * 20.00 USD per million tokens.
    assert end_event["cost"] == pytest.approx(0.0244)
    assert read_spawn_prompts(project, "codex") == ["issue #9"]
    container_environment = dict(
        line.split("=", 1) for line in (project / "env.txt").read_text().splitlines()
    )
    assert container_environment["CODEX_HOME"] == str(codex_home)
    schema_text = (project / "schema.txt").read_text()
    assert schema_text == read_node_run_file("plan#1", "schema.json", project)
    assert json.loads(schema_text)["properties"]["outcome"] == {"enum": ["done"]}
    assert int((project / "write-status.txt").read_text()) != 0


def test_a_harness_executable_behind_a_symbolic_link_runs_by_its_real_path(
    project: Path,
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    init_repository(project)
    harness_directory = Path(os.path.realpath(tmp_path)) / "harness"
    install_script(
        FIXTURES_DIR / "harness" / "fake_harness.sh",
        harness_directory / "install" / "real" / "claude",
    )
    # The installed executable records the path the container runs it by.
    executable = harness_directory / "install" / "claude"
    executable.write_text(
        f'#!/bin/sh\necho "$0" > executable.txt\nexec {executable.parent / "real" / "claude"} "$@"\n'
    )
    executable.chmod(0o755)
    (harness_directory / "bin").mkdir()
    (harness_directory / "bin" / "claude").symlink_to(harness_directory / "install" / "claude")
    monkeypatch.setenv("PATH", f"{harness_directory / 'bin'}{os.pathsep}{os.environ['PATH']}")
    # The container holds the real path of the harness executable and no link directory, so the
    # name `claude` does not resolve in it.
    mounts = set_up_agent_container_mounts("claude", harness_directory / "claude-home")
    mounts["install"] = build_mount(
        harness_directory / "install", "ro", str(harness_directory / "install")
    )
    write_user_configuration(home, "podman", {"mounts": mounts})
    write_workflow(project, "agents", {"defaults.access": ["tree", "harness-home", "install"]})
    queue_responses(project, build_outcome_response("done"))
    assert main(["run", "agents", "issue #9"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "plan: done\nEND · spent Ns\n"
    assert captured.err == ""
    assert read_node_run_file("plan#1", "stderr") == ""
    end_event = find_event(project, "plan#1", "end")
    assert end_event["outcome"] == "done"
    assert end_event["target"] == "END"
    assert end_event["handoff"] is None
    assert read_spawn_prompts(project) == ["issue #9"]
    assert (project / "executable.txt").read_text() == f"{executable}\n"


def test_a_resume_under_podman_falls_back_when_the_home_mount_holds_no_session(
    project: Path,
    home: Path,
    tmp_path: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    init_repository(project)
    session = "plan-1"
    write_workflow(project, "agents")
    queue_responses(project, build_claude_session_event(session) + "\tEXIT2")
    # The home has no user configuration file, so sandboxing is "none" and the spawn runs on the host.
    assert main(["run", "agents", "issue #9"]) == 2
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "plan: failure\nfailure at plan · spent Ns\n"
    assert captured.err == "node 'plan': agent exited with code 2\n"
    assert read_project_state()["sessions"] == {"plan": session}
    # The script exits 1 for a resumed spawn when the home mount holds no file for the session.
    harness_script = (
        'echo "$*" >> argv.txt; '
        f'case " $* " in *" --resume "*) test -e "$CLAUDE_CONFIG_DIR/{session}" || exit 1;; esac; '
        "if test -e /run/.containerenv; then echo container; else echo host; fi >> container.txt; "
        'exec claude "$@"'
    )
    write_user_configuration(
        home,
        "podman_harnesses",
        {
            "harnesses": {"claude": ["sh", "-c", harness_script, "sh"]},
            "mounts": set_up_agent_container_mounts("claude", tmp_path / "claude-home"),
        },
    )
    write_workflow(project, "agents", {"defaults.access": AGENT_CONTAINER_ACCESS})
    queue_responses(project, build_outcome_response("done"))
    assert main(["resume"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "plan: done\nEND · spent Ns\n"
    assert captured.err == ""
    end_event = find_event(project, "plan#2", "end")
    assert end_event["outcome"] == "done"
    assert end_event["target"] == "END"
    assert end_event["handoff"] is None
    fallback_event = find_event(project, "plan#2", "fallback")
    assert fallback_event["error"] == "node 'plan': agent exited with code 1"
    assert [event["event"] for event in read_project_journal(project)].count("fallback") == 1
    for stream in ("stderr", "resume.stderr"):
        assert read_node_run_file("plan#2", stream) == ""
    resumed_line, fresh_line = (project / "argv.txt").read_text().splitlines()
    assert find_flag_value(resumed_line.split(), "--resume") == session
    assert "--resume" not in fresh_line.split()
    assert (project / "container.txt").read_text() == "container\n"


def test_an_agent_node_spawns_on_the_host_with_sandboxing_none(
    project: Path,
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("WG_PROBE", "secret")
    monkeypatch.setenv("WG_TEST_CONTAINER_NAME", read_container_name())
    write_user_configuration(
        home,
        "podman_harnesses",
        {
            "sandboxing": "none",
            "harnesses.claude": ["sh", "-c", HOST_ONLY_HARNESS_SCRIPT, "sh"],
        },
    )
    write_workflow(project, "agents")
    queue_responses(project, build_outcome_response("done"))
    assert main(["run", "agents", "issue #9"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "plan: done\nEND · spent Ns\n"
    assert captured.err == ""
    assert read_node_run_file("plan#1", "stderr") == ""
    end_event = find_event(project, "plan#1", "end")
    assert end_event["outcome"] == "done"
    assert end_event["target"] == "END"
    assert end_event["handoff"] is None
    assert read_spawn_prompts(project) == ["issue #9"]

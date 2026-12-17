"""Unit tests of the tmux spawn holder, its pane creation, and its errors."""

import os
import shlex
import shutil
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from tests.util.processes import poll_until, write_shell_script
from tests.util.tmux import (
    install_logging_tmux_wrapper,
    install_tmux_script,
    list_tmux_panes,
    list_tmux_sessions,
    list_tmux_windows,
    read_logged_tmux_calls,
    run_tmux,
)
from workgraph.spawn_holder import TmuxError, TmuxPaneClosedError, TmuxSpawnHolder


def make_holder(tmp_path: Path, process_id: int = 4242) -> TmuxSpawnHolder:
    """Create the target directory project and a holder for it."""
    target = tmp_path / "project"
    target.mkdir(exist_ok=True)
    return TmuxSpawnHolder(directory=target, process_id=process_id)


def test_start_refuses_a_tmux_older_than_3_3(
    private_tmux_server: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_tmux_path = shutil.which("tmux")
    assert real_tmux_path is not None
    log_path = tmp_path / "tmux.log"
    install_tmux_script(
        monkeypatch,
        tmp_path / "bin",
        "#!/bin/sh\n"
        f"printf '%s\\n' \"$1\" >> {shlex.quote(str(log_path))}\n"
        'if [ "$1" = -V ]; then echo "tmux 3.2a"; exit 0; fi\n'
        f'exec {shlex.quote(real_tmux_path)} "$@"\n',
    )
    holder = make_holder(tmp_path)
    stdout_path = tmp_path / "plan#1.stdout"
    stderr_path = tmp_path / "plan#1.stderr"

    with pytest.raises(TmuxError) as error:
        holder.start(
            "plan#1",
            "plan#1",
            ["sleep", "30"],
            {},
            None,
            stdout_path,
            stderr_path,
        )

    assert str(error.value) == "tmux 3.3 or newer is required"
    assert log_path.read_text().splitlines() == ["-V"]
    assert list_tmux_sessions() == []


def test_start_reports_the_operating_system_error_when_tmux_is_missing(
    private_tmux_server: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty_bin_directory = tmp_path / "empty-bin"
    empty_bin_directory.mkdir()
    monkeypatch.setenv("PATH", str(empty_bin_directory))
    holder = make_holder(tmp_path)

    with pytest.raises(TmuxError) as error:
        holder.start(
            "plan#1",
            "plan#1",
            ["sleep", "30"],
            {},
            None,
            tmp_path / "plan#1.stdout",
            tmp_path / "plan#1.stderr",
        )

    assert str(error.value) == "[Errno 2] No such file or directory: 'tmux'"


def test_start_creates_the_session_window_and_pane_and_runs_the_argv_in_the_target_directory_with_the_prompt_and_streams(  # noqa: E501
    private_tmux_server: None, tmp_path: Path
) -> None:
    holder = make_holder(tmp_path)
    target = tmp_path / "project"
    prompt_text = "the prompt text\n"
    prompt_path = tmp_path / "plan#1.prompt"
    prompt_path.write_text(prompt_text)
    stdout_path = tmp_path / "plan#1.stdout"
    stderr_path = tmp_path / "plan#1.stderr"
    record_directory = tmp_path / "records"
    record_directory.mkdir()
    cwd_path = record_directory / "cwd"
    stdin_path = record_directory / "stdin"
    process_path = record_directory / "process"
    ready_path = record_directory / "ready"
    release_path = record_directory / "release"
    argv = [
        str(
            write_shell_script(
                tmp_path / "argv.sh",
                [
                    f"printf '%s' \"$PWD\" > {shlex.quote(str(cwd_path))}",
                    f"cat > {shlex.quote(str(stdin_path))}",
                    f"printf '%s %s' \"$$\" \"$(ps -o pgid= -p $$ | tr -d ' ')\""
                    f" > {shlex.quote(str(process_path))}",
                    "printf 'out\\n'",
                    "printf 'err\\n' >&2",
                    f"touch {shlex.quote(str(ready_path))}",
                    f"while [ ! -f {shlex.quote(str(release_path))} ]; do sleep 0.01; done",
                ],
            )
        )
    ]

    pane = holder.start(
        "plan#1",
        "plan#1",
        argv,
        {},
        prompt_path,
        stdout_path,
        stderr_path,
    )

    assert pane.returncode is None
    poll_until(ready_path.exists)
    assert list_tmux_sessions() == ["workgraph"]
    windows = list_tmux_windows("workgraph")
    assert [(window["window_name"]) for window in windows] == ["project-4242"]
    panes = list_tmux_panes("workgraph")
    assert len(panes) == 1
    pane_record = panes[0]
    assert pane_record["pane_dead"] == "0"
    assert pane_record["pane_title"] == "plan#1"
    assert pane_record["pane_current_path"] == os.path.realpath(target)
    pane_process = pane_record["pane_pid"]
    process_parts = process_path.read_text().split()
    assert process_parts[0] == pane_process
    assert process_parts[1] == pane_process
    assert cwd_path.read_text() == os.path.realpath(target)
    assert stdin_path.read_text() == prompt_text
    assert stdout_path.read_text() == "out\n"
    assert stderr_path.read_text() == "err\n"
    assert run_tmux("capture-pane", "-p", "-t", pane_record["pane_id"]).stdout.strip() == ""
    release_path.touch()
    poll_until(
        lambda: (panes := list_tmux_panes("workgraph")) != [] and panes[0]["pane_dead"] == "1"
    )


def test_start_passes_the_pane_command_and_sets_remain_on_exit_on_the_pane_in_the_creation_command_list(
    private_tmux_server: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_tmux_path = shutil.which("tmux")
    assert real_tmux_path is not None
    log_path = tmp_path / "tmux.log"
    bin_directory = tmp_path / "bin"
    install_logging_tmux_wrapper(bin_directory, log_path, real_tmux_path)
    monkeypatch.setenv("PATH", f"{bin_directory}{os.pathsep}{os.environ['PATH']}")
    holder = make_holder(tmp_path)
    stdout_path = tmp_path / "plan#1.stdout"
    stderr_path = tmp_path / "plan#1.stderr"
    argv = ["printf", "%s\\n", "one", "two three"]

    holder.start(
        "plan#1",
        "plan#1",
        argv,
        {"FIRST": "one", "SECOND": "two three"},
        None,
        stdout_path,
        stderr_path,
    )

    calls = read_logged_tmux_calls(log_path)
    creation_call = next(
        call for call in calls if call and call[0] in ("new-session", "new-window", "split-window")
    )
    assert creation_call[0] == "new-session"
    assert creation_call[creation_call.index("-c") + 1] == os.path.realpath(tmp_path / "project")
    environment_options = [
        creation_call[index + 1] for index, argument in enumerate(creation_call) if argument == "-e"
    ]
    assert environment_options == ["FIRST=one", "SECOND=two three"]
    shell_command_index = creation_call.index("sh")
    expected_command = f'exec "$@" < /dev/null > {stdout_path} 2> {stderr_path}'
    assert creation_call[shell_command_index : shell_command_index + 5] == [
        "sh",
        "-c",
        expected_command,
        "sh",
        "printf",
    ]
    delimiter_index = creation_call.index(";")
    assert creation_call[shell_command_index + 4 : delimiter_index] == argv
    assert creation_call[delimiter_index + 1 : delimiter_index + 3] == [
        "set-option",
        "-p",
    ]
    assert "remain-on-exit" in creation_call[delimiter_index + 1 :]
    remain_index = creation_call.index("remain-on-exit")
    assert creation_call[remain_index + 1] == "on"
    assert creation_call[0:delimiter_index].count("set-option") == 0
    assert run_tmux("show-options", "-gv", "remain-on-exit").stdout.strip() == "off"
    window_id = list_tmux_windows("workgraph")[0]["window_id"]
    assert (
        run_tmux("show-options", "-w", "-A", "-v", "-t", window_id, "remain-on-exit").stdout.strip()
        == "off"
    )


def test_start_uses_an_existing_server_environment_and_passes_the_spawn_variables_with_the_e_option(
    private_tmux_server: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_tmux("new-session", "-d", "-s", "other", "--", "sleep", "30")
    run_tmux("set-environment", "-g", "SERVER_ONLY", "from-server")
    monkeypatch.setenv("WORKGRAPH_ONLY", "from-workgraph")
    holder = make_holder(tmp_path)
    environment_path = tmp_path / "environment"
    argv = [
        str(
            write_shell_script(
                tmp_path / "argv.sh",
                [
                    f'printf \'%s|%s|%s\' "${{SERVER_ONLY-unset}}" "${{WORKGRAPH_ONLY-unset}}"'
                    f' "${{COPILOT_TASK_WAIT_TIMEOUT_SECONDS-unset}}"'
                    f" > {shlex.quote(str(environment_path))}"
                ],
            )
        )
    ]

    holder.start(
        "plan#1",
        "plan#1",
        argv,
        {"COPILOT_TASK_WAIT_TIMEOUT_SECONDS": "900"},
        None,
        tmp_path / "plan#1.stdout",
        tmp_path / "plan#1.stderr",
    )

    poll_until(environment_path.exists)
    assert environment_path.read_text() == "from-server|unset|900"


def test_start_starts_the_tmux_server_with_the_environment_of_workgraph(
    private_tmux_server: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert list_tmux_sessions() == []
    monkeypatch.setenv("WORKGRAPH_STARTED_VALUE", "from-workgraph")
    holder = make_holder(tmp_path)
    environment_path = tmp_path / "environment"
    argv = [
        str(
            write_shell_script(
                tmp_path / "argv.sh",
                [
                    f"printf '%s' \"${{WORKGRAPH_STARTED_VALUE-unset}}\""
                    f" > {shlex.quote(str(environment_path))}"
                ],
            )
        )
    ]

    holder.start(
        "plan#1",
        "plan#1",
        argv,
        {},
        None,
        tmp_path / "plan#1.stdout",
        tmp_path / "plan#1.stderr",
    )

    poll_until(environment_path.exists)
    assert environment_path.read_text() == "from-workgraph"


def test_start_uses_the_server_that_tmux_names_when_tmux_is_set(
    private_tmux_server: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    socket_path = tmp_path / "custom.sock"
    completed_process = run_tmux(
        "-S", str(socket_path), "new-session", "-d", "-s", "custom", "--", "sleep", "30"
    )
    assert completed_process.returncode == 0
    server_pid = run_tmux("-S", str(socket_path), "display-message", "-p", "#{pid}").stdout.strip()
    monkeypatch.setenv("TMUX", f"{socket_path},{server_pid},0")
    holder = make_holder(tmp_path)

    holder.start(
        "plan#1",
        "plan#1",
        ["sleep", "30"],
        {},
        None,
        tmp_path / "plan#1.stdout",
        tmp_path / "plan#1.stderr",
    )

    custom_panes = run_tmux(
        "-S", str(socket_path), "list-panes", "-s", "-t", "=workgraph", "-F", "#{pane_id}"
    )
    assert custom_panes.returncode == 0
    assert len(custom_panes.stdout.splitlines()) == 1
    monkeypatch.delenv("TMUX")
    assert list_tmux_sessions() == []
    monkeypatch.setenv("TMUX", f"{socket_path},{server_pid},0")


def test_start_reuses_the_existing_session_and_leaves_its_other_window_unchanged(
    private_tmux_server: None, tmp_path: Path
) -> None:
    run_tmux("new-session", "-d", "-s", "workgraph", "-n", "other", "--", "sleep", "30")
    other_window_before = list_tmux_windows("workgraph")
    other_pane_before = list_tmux_panes("workgraph")
    holder = make_holder(tmp_path)

    holder.start(
        "plan#1",
        "plan#1",
        ["sleep", "30"],
        {},
        None,
        tmp_path / "plan#1.stdout",
        tmp_path / "plan#1.stderr",
    )

    windows = list_tmux_windows("workgraph")
    assert sorted(window["window_name"] for window in windows) == ["other", "project-4242"]
    assert [window for window in windows if window["window_name"] == "other"] == other_window_before
    panes = list_tmux_panes("workgraph")
    assert [pane for pane in panes if pane["window_name"] == "other"] == other_pane_before


def test_start_treats_a_duplicate_session_error_as_success_and_creates_its_window(
    private_tmux_server: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_tmux("new-session", "-d", "-s", "workgraph", "-n", "other", "--", "sleep", "30")
    real_tmux_path = shutil.which("tmux")
    assert real_tmux_path is not None
    log_path = tmp_path / "tmux.log"
    install_tmux_script(
        monkeypatch,
        tmp_path / "bin",
        "#!/bin/sh\n"
        f"printf '%s\\n' \"$1\" >> {shlex.quote(str(log_path))}\n"
        'if [ "$1" = has-session ]; then exit 1; fi\n'
        f'exec {shlex.quote(real_tmux_path)} "$@"\n',
    )
    holder = make_holder(tmp_path)

    holder.start(
        "plan#1",
        "plan#1",
        ["sleep", "30"],
        {},
        None,
        tmp_path / "plan#1.stdout",
        tmp_path / "plan#1.stderr",
    )

    assert sorted(window["window_name"] for window in list_tmux_windows("workgraph")) == [
        "other",
        "project-4242",
    ]
    logged_commands = log_path.read_text().splitlines()
    assert "has-session" in logged_commands
    assert "new-session" in logged_commands
    assert "new-window" in logged_commands


def test_start_retries_the_window_creation_when_the_session_disappears_and_succeeds(
    private_tmux_server: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_tmux("new-session", "-d", "-s", "workgraph", "-n", "other", "--", "sleep", "30")
    real_tmux_path = shutil.which("tmux")
    assert real_tmux_path is not None
    log_path = tmp_path / "tmux.log"
    marker_path = tmp_path / "marker"
    monkeypatch.setattr("workgraph.spawn_holder._WINDOW_CREATION_RETRY_DELAY_SECONDS", 0)
    install_tmux_script(
        monkeypatch,
        tmp_path / "bin",
        "#!/bin/sh\n"
        f"printf '%s\\n' \"$1\" >> {shlex.quote(str(log_path))}\n"
        'if [ "$1" = new-window ] && [ ! -f ' + shlex.quote(str(marker_path)) + " ]; then\n"
        f"  touch {shlex.quote(str(marker_path))}\n"
        f"  {shlex.quote(real_tmux_path)} kill-session -t '=workgraph' 2>/dev/null || true\n"
        "fi\n"
        f'exec {shlex.quote(real_tmux_path)} "$@"\n',
    )
    holder = make_holder(tmp_path)

    holder.start(
        "plan#1",
        "plan#1",
        ["sleep", "30"],
        {},
        None,
        tmp_path / "plan#1.stdout",
        tmp_path / "plan#1.stderr",
    )

    window_creation_attempts = [
        command
        for command in log_path.read_text().splitlines()
        if command in ("new-window", "new-session")
    ]
    assert window_creation_attempts == ["new-window", "new-session"]
    assert list_tmux_sessions() == ["workgraph"]
    assert [window["window_name"] for window in list_tmux_windows("workgraph")] == ["project-4242"]


def test_start_fails_after_five_window_creation_attempts(
    private_tmux_server: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_tmux_path = shutil.which("tmux")
    assert real_tmux_path is not None
    log_path = tmp_path / "tmux.log"
    monkeypatch.setattr("workgraph.spawn_holder._WINDOW_CREATION_RETRY_DELAY_SECONDS", 0)
    install_tmux_script(
        monkeypatch,
        tmp_path / "bin",
        "#!/bin/sh\n"
        'if [ "$1" = has-session ]; then exit 1; fi\n'
        'if [ "$1" = new-session ]; then\n'
        f"  printf '%s\\n' \"$1\" >> {shlex.quote(str(log_path))}\n"
        '  echo "window creation failed"\n'
        "  exit 1\n"
        "fi\n"
        f'exec {shlex.quote(real_tmux_path)} "$@"\n',
    )
    holder = make_holder(tmp_path)

    with pytest.raises(TmuxError) as error:
        holder.start(
            "plan#1",
            "plan#1",
            ["sleep", "30"],
            {},
            None,
            tmp_path / "plan#1.stdout",
            tmp_path / "plan#1.stderr",
        )

    assert str(error.value) == "window creation failed"
    assert log_path.read_text().splitlines() == ["new-session"] * 5
    assert list_tmux_sessions() == []
    assert list_tmux_panes("workgraph") == []


def test_two_concurrent_holders_with_the_same_target_directory_name_create_different_windows_named_by_process_id(
    private_tmux_server: None, tmp_path: Path
) -> None:
    target = tmp_path / "project"
    target.mkdir()
    holders = [
        (process_id, TmuxSpawnHolder(directory=target, process_id=process_id))
        for process_id in (101, 202)
    ]
    barrier = threading.Barrier(len(holders))

    def start_holder(process_id: int, holder: TmuxSpawnHolder) -> None:
        barrier.wait()
        holder.start(
            "plan#1",
            "plan#1",
            ["sleep", "30"],
            {},
            None,
            tmp_path / f"{process_id}.stdout",
            tmp_path / f"{process_id}.stderr",
        )

    with ThreadPoolExecutor(max_workers=len(holders)) as executor:
        futures = [
            executor.submit(start_holder, process_id, holder) for process_id, holder in holders
        ]
        for future in futures:
            future.result()

    assert sorted(window["window_name"] for window in list_tmux_windows("workgraph")) == [
        "project-101",
        "project-202",
    ]
    assert len(list_tmux_panes("workgraph")) == 2


def test_start_creates_overflow_windows_on_a_split_with_no_space_and_applies_the_tiled_layout(
    private_tmux_server: None, tmp_path: Path
) -> None:
    holder = make_holder(tmp_path)

    for pane_index in range(1, 4):
        holder.start(
            f"plan#{pane_index}",
            f"plan#{pane_index}",
            ["sleep", "30"],
            {},
            None,
            tmp_path / f"plan#{pane_index}.stdout",
            tmp_path / f"plan#{pane_index}.stderr",
        )
        if pane_index > 1:
            [window] = list_tmux_windows("workgraph")
            layout_after_start = window["window_layout"]
            run_tmux("select-layout", "-t", window["window_id"], "tiled")
            assert layout_after_start == list_tmux_windows("workgraph")[0]["window_layout"]

    [window] = list_tmux_windows("workgraph")
    run_tmux("resize-window", "-t", window["window_id"], "-x", "1", "-y", "1")
    for pane_index in range(4, 6):
        holder.start(
            f"plan#{pane_index}",
            f"plan#{pane_index}",
            ["sleep", "30"],
            {},
            None,
            tmp_path / f"plan#{pane_index}.stdout",
            tmp_path / f"plan#{pane_index}.stderr",
        )

    assert sorted(window["window_name"] for window in list_tmux_windows("workgraph")) == [
        "project-4242",
        "project-4242-1",
        "project-4242-2",
    ]
    pane_windows = {
        pane["pane_title"]: pane["window_name"] for pane in list_tmux_panes("workgraph")
    }
    assert pane_windows == {
        "plan#1": "project-4242",
        "plan#2": "project-4242",
        "plan#3": "project-4242",
        "plan#4": "project-4242-1",
        "plan#5": "project-4242-2",
    }


def test_start_refuses_a_tmux_version_command_that_fails(
    private_tmux_server: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_tmux_script(
        monkeypatch,
        tmp_path / "bin",
        '#!/bin/sh\nif [ "$1" = -V ]; then echo "cannot read version" >&2; exit 1; fi\nexit 1\n',
    )
    holder = make_holder(tmp_path)

    with pytest.raises(TmuxError) as error:
        holder.start(
            "plan#1",
            "plan#1",
            ["sleep", "30"],
            {},
            None,
            tmp_path / "plan#1.stdout",
            tmp_path / "plan#1.stderr",
        )

    assert str(error.value) == "cannot read version"


def test_start_closes_the_pane_it_created_when_the_creation_command_reports_a_failure(
    private_tmux_server: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_tmux_path = shutil.which("tmux")
    assert real_tmux_path is not None
    log_path = tmp_path / "tmux.log"
    monkeypatch.setattr("workgraph.spawn_holder._WINDOW_CREATION_RETRY_DELAY_SECONDS", 0)
    install_tmux_script(
        monkeypatch,
        tmp_path / "bin",
        "#!/bin/sh\n"
        'if [ "$1" = new-session ]; then\n'
        f"  printf '%s\\n' \"$1\" >> {shlex.quote(str(log_path))}\n"
        f'  {shlex.quote(real_tmux_path)} "$@"\n'
        '  echo "creation failed" >&2\n'
        "  exit 1\n"
        "fi\n"
        f'exec {shlex.quote(real_tmux_path)} "$@"\n',
    )
    holder = make_holder(tmp_path)

    with pytest.raises(TmuxError) as error:
        holder.start(
            "plan#1",
            "plan#1",
            ["sleep", "30"],
            {},
            None,
            tmp_path / "plan#1.stdout",
            tmp_path / "plan#1.stderr",
        )

    assert str(error.value) == "creation failed"
    assert log_path.read_text().splitlines() == ["new-session"] * 5
    assert list_tmux_sessions() == []


def test_start_raises_the_tmux_error_when_a_split_fails_other_than_for_lack_of_space(
    private_tmux_server: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    holder = make_holder(tmp_path)
    holder.start(
        "plan#1",
        "plan#1",
        ["sleep", "30"],
        {},
        None,
        tmp_path / "plan#1.stdout",
        tmp_path / "plan#1.stderr",
    )
    real_tmux_path = shutil.which("tmux")
    assert real_tmux_path is not None
    install_tmux_script(
        monkeypatch,
        tmp_path / "bin",
        "#!/bin/sh\n"
        'if [ "$1" = split-window ]; then echo "split refused" >&2; exit 1; fi\n'
        f'exec {shlex.quote(real_tmux_path)} "$@"\n',
    )

    with pytest.raises(TmuxError) as error:
        holder.start(
            "plan#2",
            "plan#2",
            ["sleep", "30"],
            {},
            None,
            tmp_path / "plan#2.stdout",
            tmp_path / "plan#2.stderr",
        )

    assert str(error.value) == "split refused"
    assert len(list_tmux_panes("workgraph")) == 1


def test_wait_returns_the_exit_code_of_a_process_that_exits_right_away_with_code_7_and_closes_its_pane_window_and_session(  # noqa: E501
    private_tmux_server: None, tmp_path: Path
) -> None:
    holder = make_holder(tmp_path)

    pane = holder.start(
        "plan#1",
        "plan#1",
        ["sh", "-c", "exit 7"],
        {},
        None,
        tmp_path / "plan#1.stdout",
        tmp_path / "plan#1.stderr",
    )

    assert pane.wait(timeout=5) == 7
    assert pane.returncode == 7
    assert list_tmux_panes("workgraph") == []
    assert list_tmux_windows("workgraph") == []
    assert list_tmux_sessions() == []


def test_wait_returns_the_negative_signal_number_of_a_process_that_a_signal_kills(
    private_tmux_server: None, tmp_path: Path
) -> None:
    holder = make_holder(tmp_path)

    pane = holder.start(
        "plan#1",
        "plan#1",
        ["sh", "-c", "kill -TERM $$"],
        {},
        None,
        tmp_path / "plan#1.stdout",
        tmp_path / "plan#1.stderr",
    )

    assert pane.wait() == -15
    assert pane.returncode == -15


def test_wait_raises_a_closed_pane_error_when_the_pane_disappears_before_the_status_read(
    private_tmux_server: None, tmp_path: Path
) -> None:
    holder = make_holder(tmp_path)
    pane = holder.start(
        "plan#1",
        "plan#1",
        ["sleep", "30"],
        {},
        None,
        tmp_path / "plan#1.stdout",
        tmp_path / "plan#1.stderr",
    )
    pane_id = list_tmux_panes("workgraph")[0]["pane_id"]
    run_tmux("kill-pane", "-t", pane_id)

    with pytest.raises(TmuxPaneClosedError) as error:
        pane.wait()

    assert str(error.value) == "tmux pane closed"


def test_wait_raises_timeout_expired_without_closing_the_pane_when_the_timeout_ends(
    private_tmux_server: None, tmp_path: Path
) -> None:
    holder = make_holder(tmp_path)
    pane = holder.start(
        "plan#1",
        "plan#1",
        ["sleep", "30"],
        {},
        None,
        tmp_path / "plan#1.stdout",
        tmp_path / "plan#1.stderr",
    )

    with pytest.raises(subprocess.TimeoutExpired):
        pane.wait(timeout=0.05)

    panes = list_tmux_panes("workgraph")
    assert len(panes) == 1
    assert panes[0]["pane_dead"] == "0"


def test_wait_raises_tmux_error_and_closes_the_pane_when_the_status_read_fails(
    private_tmux_server: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_tmux_path = shutil.which("tmux")
    assert real_tmux_path is not None
    install_tmux_script(
        monkeypatch,
        tmp_path / "bin",
        "#!/bin/sh\n"
        'if [ "$1" = display-message ]; then echo "status read failed" >&2; exit 1; fi\n'
        f'exec {shlex.quote(real_tmux_path)} "$@"\n',
    )
    holder = make_holder(tmp_path)
    pane = holder.start(
        "plan#1",
        "plan#1",
        ["sleep", "30"],
        {},
        None,
        tmp_path / "plan#1.stdout",
        tmp_path / "plan#1.stderr",
    )

    with pytest.raises(TmuxError) as error:
        pane.wait()

    assert str(error.value) == "status read failed"
    assert list_tmux_panes("workgraph") == []


def test_wait_raises_a_closed_pane_error_when_the_pane_disappears_while_the_server_stays(
    private_tmux_server: None, tmp_path: Path
) -> None:
    run_tmux("new-session", "-d", "-s", "other", "--", "sleep", "30")
    holder = make_holder(tmp_path)
    pane = holder.start(
        "plan#1",
        "plan#1",
        ["sleep", "30"],
        {},
        None,
        tmp_path / "plan#1.stdout",
        tmp_path / "plan#1.stderr",
    )
    pane_id = list_tmux_panes("workgraph")[0]["pane_id"]
    run_tmux("kill-pane", "-t", pane_id)

    with pytest.raises(TmuxPaneClosedError) as error:
        pane.wait()

    assert str(error.value) == "tmux pane closed"


def write_child_and_ready_script(
    script_path: Path, child_pid_path: Path, ready_path: Path, trap_line: str
) -> list[str]:
    """Write a script that starts a setsid sleep child, records its pid, and waits for a signal."""
    return [
        str(
            write_shell_script(
                script_path,
                [
                    trap_line,
                    "setsid sleep 60 >/dev/null 2>&1 &",
                    f"echo $! > {shlex.quote(str(child_pid_path))}",
                    f"touch {shlex.quote(str(ready_path))}",
                    "sleep 60",
                ],
            )
        )
    ]


def read_child_pid(child_pid_path: Path, child_pids_to_kill: list[int]) -> int:
    """Wait for the child pid file and record the child pid for teardown."""
    poll_until(child_pid_path.exists)
    child_pid = int(child_pid_path.read_text().strip())
    child_pids_to_kill.append(child_pid)
    return child_pid


def test_cancel_kills_the_process_group_and_every_descendant_of_the_pane_process_and_closes_the_pane(
    private_tmux_server: None, tmp_path: Path, child_pids_to_kill: list[int]
) -> None:
    holder = make_holder(tmp_path)
    child_pid_path = tmp_path / "child.pid"
    ready_path = tmp_path / "ready"
    argv = [
        str(
            write_shell_script(
                tmp_path / "argv.sh",
                [
                    "setsid sleep 60 >/dev/null 2>&1 &",
                    f"echo $! > {shlex.quote(str(child_pid_path))}",
                    f"touch {shlex.quote(str(ready_path))}",
                    "sleep 60",
                ],
            )
        )
    ]
    pane = holder.start(
        "plan#1",
        "plan#1",
        argv,
        {},
        None,
        tmp_path / "plan#1.stdout",
        tmp_path / "plan#1.stderr",
    )
    poll_until(ready_path.exists)
    child_pid = read_child_pid(child_pid_path, child_pids_to_kill)

    pane.cancel()

    poll_until(lambda: not Path(f"/proc/{child_pid}").exists())
    assert pane.returncode == -9
    assert list_tmux_panes("workgraph") == []
    assert list_tmux_sessions() == []


def test_cancel_ignores_a_process_and_pane_that_are_already_gone(
    private_tmux_server: None, tmp_path: Path
) -> None:
    holder = make_holder(tmp_path)
    pane = holder.start(
        "plan#1",
        "plan#1",
        ["sleep", "30"],
        {},
        None,
        tmp_path / "plan#1.stdout",
        tmp_path / "plan#1.stderr",
    )
    pane_id = list_tmux_panes("workgraph")[0]["pane_id"]
    run_tmux("kill-pane", "-t", pane_id)

    pane.cancel()

    assert list_tmux_panes("workgraph") == []


def test_cancel_at_hard_limit_sends_sigint_to_the_process_group_and_closes_the_pane_when_the_process_exits_on_it(
    private_tmux_server: None, tmp_path: Path
) -> None:
    holder = make_holder(tmp_path)
    ready_path = tmp_path / "ready"
    marker_path = tmp_path / "marker"
    argv = [
        str(
            write_shell_script(
                tmp_path / "argv.sh",
                [
                    f"trap 'echo interrupted > {shlex.quote(str(marker_path))}; exit 0' INT",
                    f"touch {shlex.quote(str(ready_path))}",
                    "sleep 60",
                ],
            )
        )
    ]
    pane = holder.start(
        "plan#1",
        "plan#1",
        argv,
        {},
        None,
        tmp_path / "plan#1.stdout",
        tmp_path / "plan#1.stderr",
    )
    poll_until(ready_path.exists)

    pane.cancel_at_hard_limit()

    assert marker_path.read_text() == "interrupted\n"
    assert pane.returncode == 0
    assert list_tmux_panes("workgraph") == []


def test_cancel_at_hard_limit_sigkills_the_process_group_and_every_descendant_after_the_wait(
    private_tmux_server: None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    child_pids_to_kill: list[int],
) -> None:
    monkeypatch.setattr("workgraph.spawn_holder._HARD_LIMIT_SIGINT_WAIT_SECONDS", 0.1)
    holder = make_holder(tmp_path)
    child_pid_path = tmp_path / "child.pid"
    ready_path = tmp_path / "ready"
    argv = write_child_and_ready_script(
        tmp_path / "argv.sh", child_pid_path, ready_path, "trap '' INT"
    )
    pane = holder.start(
        "plan#1",
        "plan#1",
        argv,
        {},
        None,
        tmp_path / "plan#1.stdout",
        tmp_path / "plan#1.stderr",
    )
    poll_until(ready_path.exists)
    child_pid = read_child_pid(child_pid_path, child_pids_to_kill)

    pane.cancel_at_hard_limit()

    poll_until(lambda: not Path(f"/proc/{child_pid}").exists())
    assert pane.returncode == -9
    assert list_tmux_panes("workgraph") == []


def test_cancel_at_hard_limit_kills_a_descendant_that_outlives_a_process_that_exits_on_sigint(
    private_tmux_server: None, tmp_path: Path, child_pids_to_kill: list[int]
) -> None:
    holder = make_holder(tmp_path)
    child_pid_path = tmp_path / "child.pid"
    ready_path = tmp_path / "ready"
    argv = write_child_and_ready_script(
        tmp_path / "argv.sh", child_pid_path, ready_path, "trap 'exit 0' INT"
    )
    pane = holder.start(
        "plan#1",
        "plan#1",
        argv,
        {},
        None,
        tmp_path / "plan#1.stdout",
        tmp_path / "plan#1.stderr",
    )
    poll_until(ready_path.exists)
    child_pid = read_child_pid(child_pid_path, child_pids_to_kill)

    pane.cancel_at_hard_limit()

    poll_until(lambda: not Path(f"/proc/{child_pid}").exists())
    assert pane.returncode == 0
    assert list_tmux_panes("workgraph") == []


def test_ending_the_started_pane_closes_the_run_window_and_keeps_the_other_window_and_session(
    private_tmux_server: None, tmp_path: Path
) -> None:
    run_tmux("new-session", "-d", "-s", "workgraph", "-n", "other", "--", "sleep", "30")
    other_window_before = list_tmux_windows("workgraph")
    other_pane_before = list_tmux_panes("workgraph")
    holder = make_holder(tmp_path)
    pane = holder.start(
        "plan#1",
        "plan#1",
        ["sh", "-c", "exit 0"],
        {},
        None,
        tmp_path / "plan#1.stdout",
        tmp_path / "plan#1.stderr",
    )

    assert pane.wait() == 0

    assert list_tmux_windows("workgraph") == other_window_before
    assert list_tmux_panes("workgraph") == other_pane_before
    assert list_tmux_sessions() == ["workgraph"]


def test_start_creates_a_new_base_window_when_the_current_window_has_closed_while_the_session_stays(
    private_tmux_server: None, tmp_path: Path
) -> None:
    run_tmux("new-session", "-d", "-s", "workgraph", "-n", "other", "--", "sleep", "30")
    holder = make_holder(tmp_path)
    first_pane = holder.start(
        "plan#1",
        "plan#1",
        ["sh", "-c", "exit 0"],
        {},
        None,
        tmp_path / "plan#1.stdout",
        tmp_path / "plan#1.stderr",
    )
    assert first_pane.wait() == 0
    assert [window["window_name"] for window in list_tmux_windows("workgraph")] == ["other"]

    holder.start(
        "plan#2",
        "plan#2",
        ["sleep", "30"],
        {},
        None,
        tmp_path / "plan#2.stdout",
        tmp_path / "plan#2.stderr",
    )

    assert sorted(window["window_name"] for window in list_tmux_windows("workgraph")) == [
        "other",
        "project-4242",
    ]
    new_panes = [
        pane for pane in list_tmux_panes("workgraph") if pane["window_name"] == "project-4242"
    ]
    assert len(new_panes) == 1
    assert new_panes[0]["pane_title"] == "plan#2"
    assert list_tmux_sessions() == ["workgraph"]


@pytest.mark.parametrize(
    "reason", ["can't find pane: %1", "no such pane: %1"], ids=["find-pane", "no-such-pane"]
)
def test_wait_raises_a_closed_pane_error_when_tmux_reports_the_pane_missing(
    private_tmux_server: None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    reason: str,
) -> None:
    real_tmux_path = shutil.which("tmux")
    assert real_tmux_path is not None
    install_tmux_script(
        monkeypatch,
        tmp_path / "bin",
        "#!/bin/sh\n"
        'if [ "$1" = display-message ]; then '
        f"echo {shlex.quote(reason)} >&2; exit 1; fi\n"
        f'exec {shlex.quote(real_tmux_path)} "$@"\n',
    )
    holder = make_holder(tmp_path)
    pane = holder.start(
        "plan#1",
        "plan#1",
        ["sleep", "30"],
        {},
        None,
        tmp_path / "plan#1.stdout",
        tmp_path / "plan#1.stderr",
    )

    with pytest.raises(TmuxPaneClosedError) as error:
        pane.wait()

    assert str(error.value) == "tmux pane closed"


def test_start_raises_a_tmux_error_and_closes_the_pane_when_the_pane_tty_cannot_be_opened(
    private_tmux_server: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_tmux_path = shutil.which("tmux")
    assert real_tmux_path is not None
    install_tmux_script(
        monkeypatch,
        tmp_path / "bin",
        "#!/bin/sh\n"
        'if [ "$1" = new-session ]; then\n'
        f'  output=$({shlex.quote(real_tmux_path)} "$@")\n'
        "  rc=$?\n"
        "  set -- $output\n"
        '  printf \'%s %s /dev/workgraph-no-such-tty %s\\n\' "$1" "$2" "$4"\n'
        "  exit $rc\n"
        "fi\n"
        f'exec {shlex.quote(real_tmux_path)} "$@"\n',
    )
    holder = make_holder(tmp_path)

    with pytest.raises(TmuxError) as error:
        holder.start(
            "plan#1",
            "plan#1",
            ["sleep", "30"],
            {},
            None,
            tmp_path / "plan#1.stdout",
            tmp_path / "plan#1.stderr",
        )

    assert str(error.value) == "[Errno 2] No such file or directory: '/dev/workgraph-no-such-tty'"
    assert list_tmux_panes("workgraph") == []
    assert list_tmux_sessions() == []

"""Tests for the spawn holder of the user configuration file: where an agent node spawn runs."""

import json
import os
import re
import signal
import subprocess
import sys
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from pathlib import Path

import pytest

from tests.helpers import (
    AGENT_CONTAINER_ACCESS,
    build_claude_session_event,
    build_outcome_response,
    find_event,
    find_flag_value,
    init_repository,
    list_workgraph_panes,
    mask_durations,
    queue_agent_responses,
    queue_responses,
    queue_tmux_answers,
    read_project_journal,
    read_project_output,
    read_project_state,
    read_spawn_argv,
    read_spawn_prompts,
    run_claude_agent_and_read_container_environment,
    run_private_tmux,
    set_up_agent_container_mounts,
    wait_until,
    wait_until_process_group_ends,
    write_agent,
    write_user_configuration,
    write_workflow,
)
from workgraph.cli import main
from workgraph.run import JOURNAL_FILE, RUN_DIR


@pytest.mark.parametrize(
    "overrides",
    [{"spawn_holder": None}, {"spawn_holder": "none"}],
    ids=["no spawn_holder key", "spawn_holder none"],
)
def test_no_spawn_holder_and_none_run_no_tmux(
    project: Path,
    home: Path,
    fake_claude: None,
    tmux_wrapper: None,
    capsys: pytest.CaptureFixture[str],
    overrides: dict[str, object],
) -> None:
    write_user_configuration(home, "every_key", overrides)
    write_workflow(project, "review")
    done_response = build_outcome_response("done", handoff="Looks right.")
    queue_responses(project, done_response)
    assert main(["run", "review", "issue #9"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "review: done\nEND · spent Ns\n"
    assert captured.err == ""
    assert read_project_state()["node"] == "END"
    end_event = find_event(project, "review#1", "end")
    assert (end_event["outcome"], end_event["handoff"], end_event["target"]) == (
        "done",
        "Looks right.",
        "END",
    )
    assert read_spawn_prompts(project) == ["issue #9"]
    assert read_project_output("review#1", "stdout") == f"{done_response}\n"
    assert not (project / "tmux-calls.txt").exists()
    assert not (project / RUN_DIR / "review#1.launch").exists()


def test_a_spawn_runs_in_a_blank_pane_of_the_window_of_the_run(
    project: Path, home: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_user_configuration(home, "every_key", {"spawn_holder": "tmux"})
    write_workflow(project, "review")
    done_response = build_outcome_response("done", handoff="Looks right.")
    queue_responses(project, "\t".join(["STDERRharness warning", "AWAITrelease", done_response]))
    real_project = project.resolve()
    expected_panes = f"{real_project.name}-{os.getpid()} review#1 {real_project}\n"
    run_ended = threading.Event()

    def harness_waits_in_the_pane_of_the_run() -> bool:
        stderr_path = project / RUN_DIR / "review#1.stderr"
        return (
            stderr_path.exists()
            and stderr_path.read_text() == "harness warning\n"
            and expected_panes
            == list_workgraph_panes("#{window_name} #{pane_title} #{pane_current_path}")
        )

    def capture_the_pane_while_the_harness_waits() -> str:
        try:
            # The event ends the wait when the run ends before the pane shows.
            wait_until(lambda: run_ended.is_set() or harness_waits_in_the_pane_of_the_run())
            pane_id = list_workgraph_panes("#{pane_id}").strip()
            return run_private_tmux("capture-pane", "-p", "-t", pane_id).stdout
        finally:
            (project / "release").touch()

    with ThreadPoolExecutor(max_workers=1) as executor:
        pane_capture = executor.submit(capture_the_pane_while_the_harness_waits)
        try:
            exit_code = main(["run", "review", "issue #9"])
        finally:
            run_ended.set()
    assert exit_code == 0
    assert pane_capture.result().strip() == ""
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "review: done\nEND · spent Ns\n"
    assert captured.err == ""
    assert read_project_state()["node"] == "END"
    end_event = find_event(project, "review#1", "end")
    assert (end_event["outcome"], end_event["handoff"], end_event["target"]) == (
        "done",
        "Looks right.",
        "END",
    )
    assert read_spawn_prompts(project) == ["issue #9"]
    assert read_project_output("review#1", "stdout") == f"{done_response}\n"
    assert read_project_output("review#1", "stderr") == "harness warning\n"
    assert run_private_tmux("has-session", "-t", "=workgraph", check=False).returncode == 1
    assert not (project / RUN_DIR / "review#1.launch").exists()


@pytest.mark.parametrize(
    ("response", "expected_failure"),
    [
        ("EXIT3", "node 'review': agent exited with code 3"),
        ("SIGKILL", "node 'review': agent exited with code -9"),
    ],
    ids=["exit code 3", "killed by SIGKILL"],
)
def test_the_exit_code_of_the_pane_process_fails_the_node_run(
    project: Path,
    home: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    response: str,
    expected_failure: str,
) -> None:
    write_user_configuration(home, "every_key", {"spawn_holder": "tmux"})
    write_workflow(project, "review")
    queue_responses(project, response)
    assert main(["run", "review", "issue #9"]) == 2
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "review: failure\nfailure at review · spent Ns\n"
    assert captured.err == f"{expected_failure}\n"
    assert read_project_state()["stopped"] == "failure"
    assert find_event(project, "review#1", "end")["failure"] == expected_failure
    assert run_private_tmux("has-session", "-t", "=workgraph", check=False).returncode == 1
    assert not (project / RUN_DIR / "review#1.launch").exists()


def test_a_run_creates_its_window_in_the_existing_workgraph_session(
    project: Path, home: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_user_configuration(home, "every_key", {"spawn_holder": "tmux"})
    write_workflow(project, "review")
    queue_responses(project, "\t".join(["AWAITrelease", build_outcome_response("done")]))
    run_private_tmux("new-session", "-d", "-s", "workgraph", "-n", "keep")
    keep_pane_ids_before_run = run_private_tmux(
        "list-panes", "-t", "=workgraph:keep", "-F", "#{pane_id}"
    ).stdout
    run_ended = threading.Event()

    def list_window_names_of_the_session() -> list[str]:
        window_names = run_private_tmux(
            "list-windows", "-t", "=workgraph", "-F", "#{window_name}", check=False
        )
        return sorted(window_names.stdout.splitlines())

    def list_the_windows_while_the_harness_waits() -> list[str]:
        try:
            # The event ends the wait when the run ends before the harness starts.
            wait_until(lambda: run_ended.is_set() or (project / "claude-calls.txt").exists())
            return list_window_names_of_the_session()
        finally:
            (project / "release").touch()

    with ThreadPoolExecutor(max_workers=1) as executor:
        window_listing = executor.submit(list_the_windows_while_the_harness_waits)
        try:
            exit_code = main(["run", "review", "issue #9"])
        finally:
            run_ended.set()
    assert exit_code == 0
    assert window_listing.result() == sorted(["keep", f"{project.resolve().name}-{os.getpid()}"])
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "review: done\nEND · spent Ns\n"
    assert captured.err == ""
    assert read_project_state()["node"] == "END"
    assert list_window_names_of_the_session() == ["keep"]
    keep_pane_ids_after_run = run_private_tmux(
        "list-panes", "-t", "=workgraph:keep", "-F", "#{pane_id}"
    ).stdout
    assert keep_pane_ids_after_run == keep_pane_ids_before_run


def test_parallel_runs_get_one_window_each(project: Path, home: Path, fake_claude: None) -> None:
    write_user_configuration(home, "every_key", {"spawn_holder": "tmux"})
    release_path = project / "release"
    done_response = build_outcome_response("done", handoff="Looks right.")
    work_directories = [project / "one" / "work", project / "two" / "work"]
    for work_directory in work_directories:
        work_directory.mkdir(parents=True)
        write_workflow(work_directory, "review")
        queue_responses(work_directory, "\t".join([f"AWAIT{release_path}", done_response]))
    run_command = [
        sys.executable,
        "-c",
        "import sys; from workgraph.cli import main; sys.exit(main(sys.argv[1:]))",
        "run",
        "review",
        "issue #9",
    ]
    run_processes: list[subprocess.Popen[str]] = []
    try:
        for work_directory in work_directories:
            run_processes.append(
                subprocess.Popen(
                    run_command,
                    cwd=work_directory,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
            )

        def both_harnesses_started_or_a_run_ended() -> bool:
            return any(run_process.poll() is not None for run_process in run_processes) or all(
                (work_directory / "claude-calls.txt").exists()
                for work_directory in work_directories
            )

        wait_until(both_harnesses_started_or_a_run_ended)
        window_names = run_private_tmux(
            "list-windows", "-t", "=workgraph", "-F", "#{window_name}", check=False
        ).stdout.splitlines()
        release_path.touch()
        run_outputs = [run_process.communicate() for run_process in run_processes]
    finally:
        release_path.touch()
        for run_process in run_processes:
            run_process.kill()
            run_process.wait()
    for run_process, (run_stdout, run_stderr) in zip(run_processes, run_outputs, strict=True):
        assert run_process.returncode == 0
        assert mask_durations(run_stdout) == "review: done\nEND · spent Ns\n"
        assert run_stderr == ""
    for work_directory in work_directories:
        assert read_project_state(work_directory)["node"] == "END"
        end_event = find_event(work_directory, "review#1", "end")
        assert (end_event["outcome"], end_event["handoff"], end_event["target"]) == (
            "done",
            "Looks right.",
            "END",
        )
        assert read_project_output("review#1", "stdout", work_directory) == f"{done_response}\n"
        assert not (work_directory / RUN_DIR / "review#1.launch").exists()
    assert sorted(window_names) == sorted(
        f"work-{run_process.pid}" for run_process in run_processes
    )
    assert run_private_tmux("has-session", "-t", "=workgraph", check=False).returncode == 1


def test_a_duplicate_session_error_creates_the_window_in_that_session(
    project: Path,
    home: Path,
    fake_claude: None,
    tmux_wrapper: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_user_configuration(home, "every_key", {"spawn_holder": "tmux"})
    write_workflow(project, "review")
    done_response = build_outcome_response("done", handoff="Looks right.")
    queue_responses(project, done_response)
    queue_tmux_answers(
        project,
        "new-session",
        '"$REAL_TMUX" new-session -d -s workgraph -n keep; '
        "echo 'duplicate session: workgraph' >&2; exit 1",
    )
    assert main(["run", "review", "issue #9"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "review: done\nEND · spent Ns\n"
    assert captured.err == ""
    assert read_project_state()["node"] == "END"
    end_event = find_event(project, "review#1", "end")
    assert (end_event["outcome"], end_event["handoff"], end_event["target"]) == (
        "done",
        "Looks right.",
        "END",
    )
    assert read_project_output("review#1", "stdout") == f"{done_response}\n"
    tmux_subcommands = [
        tmux_call.split(" ")[0]
        for tmux_call in (project / "tmux-calls.txt").read_text().splitlines()
    ]
    pane_creating_subcommands = [
        subcommand
        for subcommand in tmux_subcommands
        if subcommand in {"new-session", "new-window", "split-window"}
    ]
    assert pane_creating_subcommands == ["new-session", "new-window"]
    window_names = run_private_tmux("list-windows", "-t", "=workgraph", "-F", "#{window_name}")
    assert window_names.stdout == "keep\n"
    assert not (project / RUN_DIR / "review#1.launch").exists()


def test_a_session_that_closes_before_the_window_creation_is_retried(
    project: Path,
    home: Path,
    fake_claude: None,
    tmux_wrapper: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_user_configuration(home, "every_key", {"spawn_holder": "tmux"})
    write_workflow(project, "review")
    done_response = build_outcome_response("done", handoff="Looks right.")
    queue_responses(project, done_response)
    run_private_tmux("new-session", "-d", "-s", "workgraph", "-n", "keep")
    queue_tmux_answers(project, "new-window", 'echo "can\'t find session: workgraph" >&2; exit 1')
    assert main(["run", "review", "issue #9"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "review: done\nEND · spent Ns\n"
    assert captured.err == ""
    assert read_project_state()["node"] == "END"
    end_event = find_event(project, "review#1", "end")
    assert (end_event["outcome"], end_event["handoff"], end_event["target"]) == (
        "done",
        "Looks right.",
        "END",
    )
    assert read_project_output("review#1", "stdout") == f"{done_response}\n"
    tmux_calls = (project / "tmux-calls.txt").read_text().splitlines()
    window_creating_calls = [
        tmux_call for tmux_call in tmux_calls if tmux_call.split(" ")[0] == "new-window"
    ]
    assert len(window_creating_calls) == 2
    window_names = run_private_tmux("list-windows", "-t", "=workgraph", "-F", "#{window_name}")
    assert window_names.stdout == "keep\n"
    assert not (project / RUN_DIR / "review#1.launch").exists()


def test_the_window_creation_fails_after_five_attempts(
    project: Path,
    home: Path,
    fake_claude: None,
    tmux_wrapper: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_user_configuration(home, "every_key", {"spawn_holder": "tmux"})
    write_workflow(project, "review")
    run_private_tmux("new-session", "-d", "-s", "workgraph", "-n", "keep")
    queue_tmux_answers(
        project, "new-window", *['echo "can\'t find session: workgraph" >&2; exit 1'] * 6
    )
    assert main(["run", "review", "issue #9"]) == 2
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "review: failure\nfailure at review · spent Ns\n"
    assert captured.err == "node 'review': spawn failure: can't find session: workgraph\n"
    assert read_project_state()["stopped"] == "failure"
    tmux_calls = (project / "tmux-calls.txt").read_text().splitlines()
    window_creating_calls = [
        tmux_call for tmux_call in tmux_calls if tmux_call.split(" ")[0] == "new-window"
    ]
    assert len(window_creating_calls) == 5
    window_names = run_private_tmux("list-windows", "-t", "=workgraph", "-F", "#{window_name}")
    assert window_names.stdout == "keep\n"
    assert not (project / "claude-calls.txt").exists()
    assert not (project / RUN_DIR / "review#1.launch").exists()


def test_a_resumed_spawn_and_its_fallback_get_their_pane_titles(
    project: Path, home: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_user_configuration(home, "every_key", {"spawn_holder": "tmux"})
    write_workflow(project, "review")
    resumed_session_event = build_claude_session_event("review-1")
    done_response = build_outcome_response("done")
    queue_responses(
        project,
        build_outcome_response("rework", handoff="Again.", session="review-1"),
        "\t".join([resumed_session_event, "AWAITresume.release", "EXIT1"]),
        "\t".join(["AWAITfresh.release", done_response]),
    )
    run_ended = threading.Event()

    def list_pane_titles_of_second_review() -> list[str]:
        pane_titles = list_workgraph_panes("#{pane_title}").splitlines()
        return [pane_title for pane_title in pane_titles if pane_title.startswith("review#2")]

    def observe_the_pane_titles_of_both_spawns() -> tuple[list[str], list[str]]:
        try:
            # The event ends each wait when the run ends before the pane shows.
            wait_until(lambda: run_ended.is_set() or bool(list_pane_titles_of_second_review()))
            resumed_spawn_titles = list_pane_titles_of_second_review()
            (project / "resume.release").touch()
            # The fallback moves the resumed output aside after it closed the pane of the resumed spawn.
            wait_until(
                lambda: (
                    run_ended.is_set()
                    or (
                        (project / RUN_DIR / "review#2.resume.stdout").exists()
                        and bool(list_pane_titles_of_second_review())
                    )
                )
            )
            return resumed_spawn_titles, list_pane_titles_of_second_review()
        finally:
            (project / "resume.release").touch()
            (project / "fresh.release").touch()

    with ThreadPoolExecutor(max_workers=1) as executor:
        pane_titles = executor.submit(observe_the_pane_titles_of_both_spawns)
        try:
            exit_code = main(["run", "review", "issue #9"])
        finally:
            run_ended.set()
    assert exit_code == 0
    assert pane_titles.result() == (["review#2.resume"], ["review#2"])
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "review: rework\nreview: done\nEND · spent Ns\n"
    assert captured.err == ""
    assert read_project_state()["node"] == "END"
    assert find_event(project, "review#2", "fallback")["error"] == (
        "node 'review': agent exited with code 1"
    )
    resumed_argv, fresh_argv = read_spawn_argv(project)[1:]
    assert find_flag_value(resumed_argv, "--resume") == "review-1"
    assert "--resume" not in fresh_argv
    assert read_spawn_prompts(project)[1:] == [
        "Handoff from review:\nAgain.",
        "issue #9\n\nHandoff from review:\nAgain.",
    ]
    assert read_project_output("review#2", "resume.stdout") == f"{resumed_session_event}\n"
    assert read_project_output("review#2", "stdout") == f"{done_response}\n"
    assert run_private_tmux("has-session", "-t", "=workgraph", check=False).returncode == 1
    assert not (project / RUN_DIR / "review#2.launch").exists()


def test_a_missing_tmux_fails_the_node_run(
    project: Path,
    home: Path,
    fake_claude: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_user_configuration(home, "every_key", {"spawn_holder": "tmux"})
    write_workflow(project, "review")
    monkeypatch.setenv("PATH", str(project / "bin"))
    assert main(["run", "review", "issue #9"]) == 2
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "review: failure\nfailure at review · spent Ns\n"
    assert captured.err == (
        "node 'review': spawn failure: [Errno 2] No such file or directory: 'tmux'\n"
    )
    assert read_project_state()["stopped"] == "failure"
    assert not (project / "claude-calls.txt").exists()
    assert not (project / RUN_DIR / "review#1.launch").exists()


def test_a_failed_tmux_command_fails_the_node_run_with_its_last_stderr_line(
    project: Path,
    home: Path,
    fake_claude: None,
    tmux_wrapper: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_user_configuration(home, "every_key", {"spawn_holder": "tmux"})
    write_workflow(project, "review")
    queue_tmux_answers(project, "new-session", r"printf 'first line\nlast line\n' >&2; exit 1")
    assert main(["run", "review", "issue #9"]) == 2
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "review: failure\nfailure at review · spent Ns\n"
    assert captured.err == "node 'review': spawn failure: last line\n"
    assert read_project_state()["stopped"] == "failure"
    tmux_calls = (project / "tmux-calls.txt").read_text().splitlines()
    assert any(tmux_call.startswith("new-session ") for tmux_call in tmux_calls)
    assert not (project / "claude-calls.txt").exists()
    assert not (project / RUN_DIR / "review#1.launch").exists()


def test_a_pane_whose_title_cannot_be_set_is_closed_with_its_process_group(
    project: Path,
    home: Path,
    fake_claude: None,
    tmux_wrapper: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_user_configuration(home, "every_key", {"spawn_holder": "tmux"})
    write_workflow(project, "review")
    queue_responses(project, "\t".join(["IGNORESIGNALS", "PID", "AWAITnever"]))
    pane_pid_path = project / "pane-pid.txt"
    queue_tmux_answers(
        project,
        "select-pane",
        'until [ -e "$TMUX_WRAPPER_DIRECTORY/claude-pid.txt" ]; do sleep 0.01; done; '
        "\"$REAL_TMUX\" list-panes -s -t =workgraph -F '#{pane_pid}' "
        '> "$TMUX_WRAPPER_DIRECTORY/pane-pid.txt"; echo boom >&2; exit 1',
    )
    try:
        assert main(["run", "review", "issue #9"]) == 2
        assert run_private_tmux("has-session", "-t", "=workgraph", check=False).returncode == 1
        wait_until_process_group_ends(int(pane_pid_path.read_text()))
        captured = capsys.readouterr()
        assert mask_durations(captured.out) == "review: failure\nfailure at review · spent Ns\n"
        assert captured.err == "node 'review': spawn failure: boom\n"
        assert read_project_state()["stopped"] == "failure"
        assert not (project / RUN_DIR / "review#1.launch").exists()
    finally:
        if pane_pid_path.exists():
            with suppress(ProcessLookupError):
                os.killpg(int(pane_pid_path.read_text()), signal.SIGKILL)


def test_a_pane_closed_from_outside_fails_the_node_run(
    project: Path, home: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_user_configuration(home, "every_key", {"spawn_holder": "tmux"})
    write_workflow(project, "review")
    queue_responses(project, "\t".join(["AWAITrelease", build_outcome_response("done")]))
    run_ended = threading.Event()

    def harness_waits_in_a_pane() -> bool:
        return (project / "claude-calls.txt").exists() and bool(
            list_workgraph_panes("#{pane_id}").strip()
        )

    def close_the_pane_while_the_harness_waits() -> None:
        try:
            # The event ends the wait when the run ends before the pane shows.
            wait_until(lambda: run_ended.is_set() or harness_waits_in_a_pane())
            run_private_tmux("kill-pane", "-t", list_workgraph_panes("#{pane_id}").strip())
        finally:
            (project / "release").touch()

    with ThreadPoolExecutor(max_workers=1) as executor:
        pane_closing = executor.submit(close_the_pane_while_the_harness_waits)
        try:
            exit_code = main(["run", "review", "issue #9"])
        finally:
            run_ended.set()
    pane_closing.result()
    assert exit_code == 2
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "review: failure\nfailure at review · spent Ns\n"
    assert captured.err == "node 'review': spawn failure: tmux pane closed\n"
    assert read_project_state()["stopped"] == "failure"
    assert find_event(project, "review#1", "end")["failure"] == (
        "node 'review': spawn failure: tmux pane closed"
    )
    assert not (project / RUN_DIR / "review#1.launch").exists()


def test_a_command_node_stays_a_child_process_of_the_run(
    project: Path,
    home: Path,
    fake_claude: None,
    tmux_wrapper: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_user_configuration(home, "every_key", {"spawn_holder": "tmux"})
    write_workflow(
        project,
        "agent_then_command",
        {"nodes.snapshot.command": "sh -c 'echo $PPID > command-parent.txt'"},
    )
    queue_responses(project, build_outcome_response("done"))
    assert main(["run", "agent_then_command", "issue #9"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "review: done\nsnapshot: pass\nEND · spent Ns\n"
    assert captured.err == ""
    assert read_project_state()["node"] == "END"
    assert int((project / "command-parent.txt").read_text()) == os.getpid()
    pane_creating_calls = [
        tmux_call
        for tmux_call in (project / "tmux-calls.txt").read_text().splitlines()
        if tmux_call.split(" ")[0] in {"new-session", "new-window", "split-window"}
    ]
    assert len(pane_creating_calls) == 1


@pytest.mark.usefixtures("podman_image_store")
def test_a_spawn_in_a_container_runs_in_a_pane_with_the_variables_of_the_container(
    project: Path,
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fake_claude: None,
    tmux_wrapper: None,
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
        {"spawn_holder": "tmux"},
    )
    pane_creating_calls = [
        tmux_call
        for tmux_call in (project / "tmux-calls.txt").read_text().splitlines()
        if tmux_call.split(" ")[0] in {"new-session", "new-window", "split-window"}
    ]
    assert len(pane_creating_calls) == 1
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
    assert run_private_tmux("has-session", "-t", "=workgraph", check=False).returncode == 1
    assert not (project / RUN_DIR / "plan#1.launch").exists()


def test_a_spawn_in_a_pane_gets_the_environment_of_the_tmux_server(
    project: Path,
    home: Path,
    fake_claude: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_user_configuration(home, "every_key", {"spawn_holder": "tmux"})
    write_workflow(project, "review")
    queue_responses(project, "\t".join(["ENVIRONMENT", build_outcome_response("done")]))
    monkeypatch.setenv("WG_PROBE", "server")
    run_private_tmux("new-session", "-d", "-s", "keep")
    monkeypatch.setenv("WG_PROBE", "workgraph")
    monkeypatch.setenv("WG_ONLY", "1")
    assert main(["run", "review", "issue #9"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "review: done\nEND · spent Ns\n"
    assert captured.err == ""
    assert read_project_state()["node"] == "END"
    environment_lines = (project / "claude-environment.txt").read_text().splitlines()
    probe_lines = [line for line in environment_lines if line.startswith("WG_PROBE=")]
    assert probe_lines == ["WG_PROBE=server"]
    assert [line for line in environment_lines if line.startswith("WG_ONLY=")] == []


def test_the_run_uses_the_default_tmux_server_when_tmux_names_another_server(
    project: Path,
    home: Path,
    fake_claude: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_user_configuration(home, "every_key", {"spawn_holder": "tmux"})
    write_workflow(project, "review")
    queue_responses(project, "\t".join(["AWAITrelease", build_outcome_response("done")]))
    other_socket = Path(os.environ["TMUX_TMPDIR"]) / "other"
    other_server = ("-S", str(other_socket))
    run_private_tmux(*other_server, "new-session", "-d", "-s", "elsewhere")
    run_ended = threading.Event()

    def harness_started() -> bool:
        return (project / "claude-calls.txt").exists()

    def check_the_session_of_each_server_while_the_harness_waits() -> tuple[int, int]:
        try:
            # The event ends the wait when the run ends before the harness starts.
            wait_until(lambda: run_ended.is_set() or harness_started())
            default_server = run_private_tmux("has-session", "-t", "=workgraph", check=False)
            other = run_private_tmux(*other_server, "has-session", "-t", "=workgraph", check=False)
            return default_server.returncode, other.returncode
        finally:
            (project / "release").touch()

    try:
        other_server_pid = run_private_tmux(*other_server, "display-message", "-p", "#{pid}")
        monkeypatch.setenv("TMUX", f"{other_socket},{other_server_pid.stdout.strip()},0")
        with ThreadPoolExecutor(max_workers=1) as executor:
            session_checks = executor.submit(
                check_the_session_of_each_server_while_the_harness_waits
            )
            try:
                exit_code = main(["run", "review", "issue #9"])
            finally:
                run_ended.set()
        default_server_exit_code, other_server_exit_code = session_checks.result()
        assert default_server_exit_code == 0
        assert other_server_exit_code == 1
        assert exit_code == 0
        captured = capsys.readouterr()
        assert mask_durations(captured.out) == "review: done\nEND · spent Ns\n"
        assert captured.err == ""
        assert read_project_state()["node"] == "END"
        session_names = run_private_tmux(*other_server, "list-sessions", "-F", "#{session_name}")
        assert session_names.stdout == "elsewhere\n"
    finally:
        run_private_tmux(*other_server, "kill-server", check=False)


def test_an_agent_definition_longer_than_the_tmux_command_limit_runs(
    project: Path, home: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_user_configuration(home, "every_key", {"spawn_holder": "tmux"})
    write_workflow(project, "review")
    long_definition = "x" * 20_000
    write_agent(project, "reviewer", long_definition)
    queue_responses(project, build_outcome_response("done"))
    assert main(["run", "review", "issue #9"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "review: done\nEND · spent Ns\n"
    assert captured.err == ""
    assert read_project_state()["node"] == "END"
    [argv] = read_spawn_argv(project)
    agents = json.loads(find_flag_value(argv, "--agents"))
    assert agents["reviewer"]["prompt"] == long_definition


def test_a_missing_harness_executable_in_a_pane_exits_127(
    project: Path, home: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_user_configuration(
        home, "every_key", {"spawn_holder": "tmux", "harnesses.claude": "no-such-claude"}
    )
    write_workflow(project, "review")
    assert main(["run", "review", "issue #9"]) == 2
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "review: failure\nfailure at review · spent Ns\n"
    expected_failure = "node 'review': agent exited with code 127"
    assert captured.err == f"{expected_failure}\n"
    assert read_project_state()["stopped"] == "failure"
    assert find_event(project, "review#1", "end")["failure"] == expected_failure
    shell_message = read_project_output("review#1", "stderr")
    assert "no-such-claude" in shell_message
    assert "not found" in shell_message
    assert not (project / "claude-calls.txt").exists()
    assert run_private_tmux("has-session", "-t", "=workgraph", check=False).returncode == 1
    assert not (project / RUN_DIR / "review#1.launch").exists()


PASS_RESPONSE = build_outcome_response("pass")


def run_review_fan_while_both_harnesses_wait[Observation](
    project: Path, observe: Callable[[], Observation]
) -> tuple[int, Observation]:
    """Run review_fan and return the exit code and what observe returned while both harnesses wait."""
    queue_agent_responses(project, "reviewer", f"AWAITrelease\t{PASS_RESPONSE}")
    queue_agent_responses(project, "linter", f"AWAITrelease\t{PASS_RESPONSE}")
    run_ended = threading.Event()

    def both_harnesses_wait_in_titled_panes() -> bool:
        return (
            (project / "claude-calls.txt").exists()
            and len(read_spawn_argv(project)) == 2
            and sorted(list_workgraph_panes("#{pane_title}").splitlines()) == ["lint#1", "review#1"]
        )

    def a_node_run_failed() -> bool:
        return (project / JOURNAL_FILE).exists() and any(
            "failure" in journal_event
            for journal_event in read_project_journal(project)
            if journal_event["event"] == "end"
        )

    def observe_while_both_harnesses_wait() -> Observation:
        try:
            # A failed node run ends the wait, since the other harness then waits alone.
            wait_until(
                lambda: (
                    run_ended.is_set()
                    or a_node_run_failed()
                    or both_harnesses_wait_in_titled_panes()
                )
            )
            return observe()
        finally:
            (project / "release").touch()

    with ThreadPoolExecutor(max_workers=1) as executor:
        observation = executor.submit(observe_while_both_harnesses_wait)
        try:
            exit_code = main(["run", "review_fan", "issue #9"])
        finally:
            run_ended.set()
    return exit_code, observation.result()


def assert_the_fan_ended_with_both_outcomes(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Assert that the run of review_fan printed both outcomes, ended at END, and closed its session."""
    captured = capsys.readouterr()
    output_lines = mask_durations(captured.out).splitlines()
    assert sorted(output_lines[:2]) == ["checks/lint: pass", "checks/review: pass"]
    assert output_lines[2:] == ["checks: pass", "END · spent Ns"]
    assert captured.err == ""
    assert read_project_state()["node"] == "END"
    assert read_project_output("review#1", "stdout") == f"{PASS_RESPONSE}\n"
    assert read_project_output("lint#1", "stdout") == f"{PASS_RESPONSE}\n"
    assert run_private_tmux("has-session", "-t", "=workgraph", check=False).returncode == 1
    assert not (project / RUN_DIR / "review#1.launch").exists()
    assert not (project / RUN_DIR / "lint#1.launch").exists()


def test_fanned_out_spawns_run_as_panes_of_one_window(
    project: Path, home: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_user_configuration(home, "every_key", {"spawn_holder": "tmux"})
    write_workflow(project, "review_fan")

    def list_window_ids_and_pane_titles() -> list[list[str]]:
        pane_lines = list_workgraph_panes("#{window_id} #{pane_title}").splitlines()
        return [pane_line.split(" ", 1) for pane_line in pane_lines]

    exit_code, panes = run_review_fan_while_both_harnesses_wait(
        project, list_window_ids_and_pane_titles
    )
    assert exit_code == 0
    assert len({window_id for window_id, _ in panes}) == 1
    assert sorted(pane_title for _, pane_title in panes) == ["lint#1", "review#1"]
    assert_the_fan_ended_with_both_outcomes(project, capsys)


def test_a_split_without_space_opens_a_numbered_window(
    project: Path,
    home: Path,
    fake_claude: None,
    tmux_wrapper: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_user_configuration(home, "every_key", {"spawn_holder": "tmux"})
    write_workflow(project, "review_fan")
    queue_tmux_answers(project, "split-window", "echo 'no space for new pane' >&2; exit 1")

    def list_window_names() -> list[str]:
        return run_private_tmux(
            "list-windows", "-t", "=workgraph", "-F", "#{window_name}", check=False
        ).stdout.splitlines()

    exit_code, window_names = run_review_fan_while_both_harnesses_wait(project, list_window_names)
    window_name = f"{project.resolve().name}-{os.getpid()}"
    assert exit_code == 0
    assert sorted(window_names) == [window_name, f"{window_name}-2"]
    assert_the_fan_ended_with_both_outcomes(project, capsys)


@pytest.mark.parametrize(
    "signal_number", [signal.SIGINT, signal.SIGTERM], ids=["sigint", "sigterm"]
)
def test_an_interrupt_cancels_the_spawn_in_a_pane(
    project: Path,
    home: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    signal_number: int,
) -> None:
    write_user_configuration(home, "every_key", {"spawn_holder": "tmux"})
    write_workflow(project, "review")
    queue_responses(project, "AWAITnever")
    run_ended = threading.Event()
    pane_pids: list[int] = []

    def read_the_pane_pid_while_the_harness_waits() -> bool:
        if not (project / "claude-calls.txt").exists():
            return False
        pane_pids.extend(int(pane_pid) for pane_pid in list_workgraph_panes("#{pane_pid}").split())
        return bool(pane_pids)

    def interrupt_the_run_once_the_harness_waits() -> None:
        # The event ends the wait when the run ends before the pane shows.
        wait_until(lambda: run_ended.is_set() or read_the_pane_pid_while_the_harness_waits())
        if not run_ended.is_set():
            os.kill(os.getpid(), signal_number)

    # The run replaces these handlers with the ones that turn the signals into an interrupt.
    original_handlers = {
        handled_signal: signal.getsignal(handled_signal)
        for handled_signal in (signal.SIGTERM, signal.SIGHUP)
    }
    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            interruption = executor.submit(interrupt_the_run_once_the_harness_waits)
            try:
                exit_code = main(["run", "review", "issue #9"])
            finally:
                run_ended.set()
            interruption.result()
        assert exit_code == 130
        assert len(pane_pids) == 1
        wait_until_process_group_ends(pane_pids[0])
        captured = capsys.readouterr()
        assert mask_durations(captured.out) == "interrupted at review · spent Ns\n"
        assert captured.err == ""
        journal = read_project_journal()
        stop_event = journal[-1]
        assert (stop_event["event"], stop_event["reason"], stop_event["node"]) == (
            "stop",
            "interrupted",
            "review",
        )
        assert [journal_event for journal_event in journal if journal_event["event"] == "end"] == []
        assert read_project_state()["stopped"] == "interrupted"
        assert run_private_tmux("has-session", "-t", "=workgraph", check=False).returncode == 1
        assert not (project / RUN_DIR / "review#1.launch").exists()
    finally:
        for handled_signal, original_handler in original_handlers.items():
            signal.signal(handled_signal, original_handler)
        for pane_pid in pane_pids:
            with suppress(ProcessLookupError):
                os.killpg(pane_pid, signal.SIGKILL)


def test_an_interrupt_cancels_every_fanned_out_spawn_in_a_pane(
    project: Path, home: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_user_configuration(home, "every_key", {"spawn_holder": "tmux"})
    write_workflow(project, "review_fan")
    queue_agent_responses(project, "reviewer", "AWAITnever")
    queue_agent_responses(project, "linter", "AWAITnever")
    run_ended = threading.Event()
    pane_pids: list[int] = []

    def both_harnesses_started() -> bool:
        return (project / "claude-calls.txt").exists() and len(read_spawn_argv(project)) == 2

    def interrupt_the_run_once_both_harnesses_wait() -> None:
        # The event ends the wait when the run ends before both harnesses start.
        wait_until(lambda: run_ended.is_set() or both_harnesses_started())
        pane_pids.extend(int(pane_pid) for pane_pid in list_workgraph_panes("#{pane_pid}").split())
        if not run_ended.is_set():
            os.kill(os.getpid(), signal.SIGINT)

    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            interruption = executor.submit(interrupt_the_run_once_both_harnesses_wait)
            try:
                exit_code = main(["run", "review_fan", "issue #9"])
            finally:
                run_ended.set()
            interruption.result()
        assert exit_code == 130
        assert len(pane_pids) == 2
        for pane_pid in pane_pids:
            wait_until_process_group_ends(pane_pid)
        captured = capsys.readouterr()
        assert mask_durations(captured.out) == "interrupted at checks · spent Ns\n"
        assert captured.err == ""
        journal = read_project_journal()
        stop_event = journal[-1]
        assert (stop_event["event"], stop_event["reason"], stop_event["node"]) == (
            "stop",
            "interrupted",
            "checks",
        )
        fanned_out_end_events = [
            journal_event
            for journal_event in journal
            if journal_event["event"] == "end" and journal_event["node"] in {"review#1", "lint#1"}
        ]
        assert fanned_out_end_events == []
        assert read_project_state()["stopped"] == "interrupted"
        assert run_private_tmux("has-session", "-t", "=workgraph", check=False).returncode == 1
        assert list((project / RUN_DIR).glob("*.launch")) == []
    finally:
        for pane_pid in pane_pids:
            with suppress(ProcessLookupError):
                os.killpg(pane_pid, signal.SIGKILL)


def test_the_hard_limit_cancels_the_spawn_in_a_pane(
    project: Path, home: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_user_configuration(home, "every_key", {"spawn_holder": "tmux"})
    write_workflow(project, "review_hard_limit")
    queue_responses(project, "\t".join(["PID", "SLEEP10"]))
    harness_pid_path = project / "claude-pid.txt"
    try:
        exit_code = main(["run", "review_hard_limit", "issue #9"])
        assert exit_code == 2
        wait_until_process_group_ends(int(harness_pid_path.read_text()))
        captured = capsys.readouterr()
        assert mask_durations(captured.out) == "review: failure\nfailure at review · spent Ns\n"
        expected_failure = "node 'review': hard time limit of 1 s reached"
        assert captured.err == f"{expected_failure}\n"
        assert read_project_state()["stopped"] == "failure"
        assert find_event(project, "review#1", "end")["failure"] == expected_failure
        assert run_private_tmux("has-session", "-t", "=workgraph", check=False).returncode == 1
        assert not (project / RUN_DIR / "review#1.launch").exists()
    finally:
        if harness_pid_path.exists():
            with suppress(ProcessLookupError):
                os.killpg(int(harness_pid_path.read_text()), signal.SIGKILL)

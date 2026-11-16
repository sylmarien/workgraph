"""Tests for the spawn holder: where the spawn of an agent node runs."""

import json
import os
import signal
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from pathlib import Path

import pytest

from tests.helpers import (
    build_claude_session_event,
    build_outcome_response,
    find_event,
    find_flag_value,
    mask_durations,
    queue_agent_responses,
    queue_responses,
    queue_tmux_answers,
    read_project_journal,
    read_project_output,
    read_project_state,
    read_spawn_argv,
    read_spawn_prompts,
    run_private_tmux,
    wait_until,
    wait_until_process_group_ends,
    write_agent,
    write_user_configuration,
    write_workflow,
)
from workgraph.cli import main
from workgraph.run import JOURNAL_FILE, RUN_DIR

PANE_LISTING_FORMAT = "#{window_name} #{pane_title} #{pane_current_path}"
PANE_CREATION_SUBCOMMANDS = {"new-session", "new-window", "split-window"}
RUN_ENTRY_POINT = "import sys; from workgraph.cli import main; sys.exit(main(sys.argv[1:]))"
# A pane has the host name as its title until workgraph sets it.
PANE_TITLE_STATE_FORMAT = "#{?#{==:#{pane_title},#{host}},untitled,titled}"


def list_workgraph_panes(pane_format: str) -> str:
    """Return the tmux listing of every pane of the session workgraph in the format."""
    list_panes = run_private_tmux(
        "list-panes", "-s", "-t", "=workgraph", "-F", pane_format, check=False
    )
    return list_panes.stdout


def observe_pane(project: Path) -> tuple[str, str]:
    """Return the pane listing and the pane capture while the fake harness waits, then release it."""
    release_path = project / "release"
    try:
        wait_until(lambda: (project / "claude-calls.txt").exists() or release_path.exists())
        wait_until(lambda: "untitled" not in list_workgraph_panes(PANE_TITLE_STATE_FORMAT))
        pane_listing = list_workgraph_panes(PANE_LISTING_FORMAT)
        pane_id = list_workgraph_panes("#{pane_id}").strip()
        capture_pane = run_private_tmux("capture-pane", "-p", "-t", pane_id, check=False)
    finally:
        release_path.touch()
    return pane_listing, capture_pane.stdout


@pytest.mark.parametrize(
    "spawn_holder_overrides",
    [{"spawn_holder": None}, {"spawn_holder": "none"}],
    ids=["no-key", "none"],
)
def test_no_spawn_holder_and_none_run_no_tmux(
    project: Path,
    home: Path,
    fake_claude: None,
    tmux_wrapper: None,
    capsys: pytest.CaptureFixture[str],
    spawn_holder_overrides: dict[str, object],
) -> None:
    write_user_configuration(home, "every_key", spawn_holder_overrides)
    write_workflow(project, "review")
    done_response = build_outcome_response("done", "Looks good.")
    queue_responses(project, done_response)
    assert main(["run", "review", "issue #9"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "review: done\nEND · spent Ns\n"
    assert captured.err == ""
    end_event = find_event(project, "review#1", "end")
    assert (end_event["outcome"], end_event["target"], end_event["handoff"]) == (
        "done",
        "END",
        "Looks good.",
    )
    assert read_project_state(project)["node"] == "END"
    assert read_spawn_prompts(project) == ["issue #9"]
    assert read_project_output("review#1", "stdout", project) == f"{done_response}\n"
    assert not (project / "tmux-calls.txt").exists()


def test_a_spawn_runs_in_a_blank_pane_of_the_window_of_the_run(
    project: Path,
    home: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_user_configuration(home, "every_key", {"spawn_holder": "tmux"})
    write_workflow(project, "review")
    done_response = build_outcome_response("done", "Looks good.")
    queue_responses(project, "\t".join(["STDERRharness warning", "AWAITrelease", done_response]))
    with ThreadPoolExecutor(max_workers=1) as executor:
        observation = executor.submit(observe_pane, project)
        try:
            exit_code = main(["run", "review", "issue #9"])
        finally:
            (project / "release").touch()
    pane_listing, pane_capture = observation.result()
    real_project = project.resolve()
    assert pane_listing == f"{real_project.name}-{os.getpid()} review#1 {real_project}\n"
    assert set(pane_capture.splitlines()) == {""}
    assert exit_code == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "review: done\nEND · spent Ns\n"
    assert captured.err == ""
    end_event = find_event(project, "review#1", "end")
    assert (end_event["outcome"], end_event["target"], end_event["handoff"]) == (
        "done",
        "END",
        "Looks good.",
    )
    assert read_project_state(project)["node"] == "END"
    assert read_spawn_prompts(project) == ["issue #9"]
    assert read_project_output("review#1", "prompt", project) == "issue #9"
    assert read_project_output("review#1", "stdout", project) == f"{done_response}\n"
    assert read_project_output("review#1", "stderr", project) == "harness warning\n"
    assert run_private_tmux("has-session", "-t", "=workgraph", check=False).returncode == 1
    assert not (project / RUN_DIR / "review#1.launch").exists()


@pytest.mark.parametrize(
    ("response_field", "exit_code_text"),
    [("EXIT3", "3"), ("SIGKILL", "-9")],
    ids=["exit-code", "signal"],
)
def test_the_exit_code_of_the_pane_process_fails_the_node_run(
    project: Path,
    home: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    response_field: str,
    exit_code_text: str,
) -> None:
    write_user_configuration(home, "every_key", {"spawn_holder": "tmux"})
    write_workflow(project, "review")
    queue_responses(project, response_field)
    assert main(["run", "review", "issue #9"]) == 2
    captured = capsys.readouterr()
    message = f"node 'review': agent exited with code {exit_code_text}"
    assert mask_durations(captured.out) == "review: failure\nfailure at review · spent Ns\n"
    assert captured.err == f"{message}\n"
    end_event = find_event(project, "review#1", "end")
    assert (end_event["failure"], end_event["target"]) == (message, None)
    state = read_project_state(project)
    assert (state["stopped"], state["visits"]) == ("failure", {"review": 1})
    assert run_private_tmux("has-session", "-t", "=workgraph", check=False).returncode == 1
    assert not (project / RUN_DIR / "review#1.launch").exists()


def list_workgraph_window_names() -> list[str]:
    """Return the names of the windows of the session workgraph in window order."""
    list_windows = run_private_tmux(
        "list-windows", "-t", "=workgraph", "-F", "#{window_name}", check=False
    )
    return list_windows.stdout.splitlines()


def observe_window_names(project: Path) -> list[str]:
    """Return the window names while the fake harness waits, then release it."""
    release_path = project / "release"
    try:
        wait_until(lambda: (project / "claude-calls.txt").exists() or release_path.exists())
        window_names = list_workgraph_window_names()
    finally:
        release_path.touch()
    return window_names


def test_a_run_creates_its_window_in_the_existing_workgraph_session(
    project: Path,
    home: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_user_configuration(home, "every_key", {"spawn_holder": "tmux"})
    write_workflow(project, "review")
    done_response = build_outcome_response("done", "Looks good.")
    queue_responses(project, "\t".join(["AWAITrelease", done_response]))
    run_private_tmux("new-session", "-d", "-s", "workgraph", "-n", "keep")
    keep_pane_id_before_run = run_private_tmux(
        "list-panes", "-t", "=workgraph:keep", "-F", "#{pane_id}"
    ).stdout
    with ThreadPoolExecutor(max_workers=1) as executor:
        observation = executor.submit(observe_window_names, project)
        try:
            exit_code = main(["run", "review", "issue #9"])
        finally:
            (project / "release").touch()
    real_project = project.resolve()
    assert exit_code == 0
    assert observation.result() == ["keep", f"{real_project.name}-{os.getpid()}"]
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "review: done\nEND · spent Ns\n"
    assert captured.err == ""
    end_event = find_event(project, "review#1", "end")
    assert (end_event["outcome"], end_event["target"], end_event["handoff"]) == (
        "done",
        "END",
        "Looks good.",
    )
    assert read_project_state(project)["node"] == "END"
    assert read_project_output("review#1", "stdout", project) == f"{done_response}\n"
    assert list_workgraph_window_names() == ["keep"]
    keep_pane_id_after_run = run_private_tmux(
        "list-panes", "-t", "=workgraph:keep", "-F", "#{pane_id}"
    ).stdout
    assert keep_pane_id_after_run == keep_pane_id_before_run
    assert not (project / RUN_DIR / "review#1.launch").exists()


def count_started_spawns(project: Path) -> int:
    """Return the number of fake-harness spawns that wrote their call record."""
    return len(read_spawn_argv(project)) if (project / "claude-calls.txt").exists() else 0


def release_harness_spawns(project: Path) -> None:
    """Release the resumed spawn and the fresh spawn of the fake harness."""
    (project / "resume.release").touch()
    (project / "fresh.release").touch()


def read_pane_titles_of_spawn(project: Path, spawn_number: int) -> list[str]:
    """Return the pane titles once the numbered spawn runs and its pane has its title."""
    wait_until(
        lambda: (
            count_started_spawns(project) >= spawn_number or (project / "fresh.release").exists()
        )
    )
    wait_until(lambda: "untitled" not in list_workgraph_panes(PANE_TITLE_STATE_FORMAT))
    return list_workgraph_panes("#{pane_title}").splitlines()


def observe_resumed_spawn_and_fallback(project: Path) -> tuple[list[str], list[str]]:
    """Return the pane titles while the resumed spawn waits and while the fresh spawn waits."""
    try:
        resumed_titles = read_pane_titles_of_spawn(project, 2)
        (project / "resume.release").touch()
        fresh_titles = read_pane_titles_of_spawn(project, 3)
    finally:
        release_harness_spawns(project)
    return resumed_titles, fresh_titles


def test_a_resumed_spawn_and_its_fallback_get_their_pane_titles(
    project: Path,
    home: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_user_configuration(home, "every_key", {"spawn_holder": "tmux"})
    write_workflow(project, "review")
    session_event = build_claude_session_event("review-1")
    done_response = build_outcome_response("done", "Looks good.")
    queue_responses(
        project,
        build_outcome_response("rework", session="review-1"),
        "\t".join([session_event, "AWAITresume.release", "EXIT1"]),
        "\t".join(["AWAITfresh.release", done_response]),
    )
    with ThreadPoolExecutor(max_workers=1) as executor:
        observation = executor.submit(observe_resumed_spawn_and_fallback, project)
        try:
            exit_code = main(["run", "review", "issue #9"])
        finally:
            release_harness_spawns(project)
    resumed_titles, fresh_titles = observation.result()
    assert resumed_titles == ["review#2.resume"]
    assert fresh_titles == ["review#2"]
    assert exit_code == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "review: rework\nreview: done\nEND · spent Ns\n"
    assert captured.err == ""
    fallback_event = find_event(project, "review#2", "fallback")
    assert fallback_event["error"] == "node 'review': agent exited with code 1"
    end_event = find_event(project, "review#2", "end")
    assert (end_event["outcome"], end_event["target"], end_event["handoff"]) == (
        "done",
        "END",
        "Looks good.",
    )
    assert read_project_state(project)["node"] == "END"
    assert read_project_output("review#2.resume", "stdout", project) == f"{session_event}\n"
    assert read_project_output("review#2", "stdout", project) == f"{done_response}\n"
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
    # The directory of the fake claude holds no tmux.
    monkeypatch.setenv("PATH", str(project / "bin"))
    assert main(["run", "review", "issue #9"]) == 2
    captured = capsys.readouterr()
    message = "node 'review': spawn failure: [Errno 2] No such file or directory: 'tmux'"
    assert mask_durations(captured.out) == "review: failure\nfailure at review · spent Ns\n"
    assert captured.err == f"{message}\n"
    end_event = find_event(project, "review#1", "end")
    assert (end_event["failure"], end_event["target"]) == (message, None)
    state = read_project_state(project)
    assert (state["stopped"], state["visits"]) == ("failure", {"review": 1})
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
    queue_tmux_answers(project, "new-session", "printf 'first line\\nlast line\\n' >&2; exit 1")
    assert main(["run", "review", "issue #9"]) == 2
    captured = capsys.readouterr()
    message = "node 'review': spawn failure: last line"
    assert mask_durations(captured.out) == "review: failure\nfailure at review · spent Ns\n"
    assert captured.err == f"{message}\n"
    end_event = find_event(project, "review#1", "end")
    assert (end_event["failure"], end_event["target"]) == (message, None)
    state = read_project_state(project)
    assert (state["stopped"], state["visits"]) == ("failure", {"review": 1})
    assert not (project / "claude-calls.txt").exists()
    assert not (project / RUN_DIR / "review#1.launch").exists()


def kill_pane_while_harness_waits(project: Path) -> None:
    """Kill the pane of the run from outside while the fake harness waits, then release it."""
    release_path = project / "release"
    try:
        wait_until(lambda: (project / "claude-calls.txt").exists() or release_path.exists())
        wait_until(lambda: "untitled" not in list_workgraph_panes(PANE_TITLE_STATE_FORMAT))
        run_private_tmux("kill-pane", "-t", list_workgraph_panes("#{pane_id}").strip())
    finally:
        release_path.touch()


def test_a_pane_closed_from_outside_fails_the_node_run(
    project: Path,
    home: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_user_configuration(home, "every_key", {"spawn_holder": "tmux"})
    write_workflow(project, "review")
    done_response = build_outcome_response("done", "Looks good.")
    queue_responses(project, "\t".join(["AWAITrelease", done_response]))
    with ThreadPoolExecutor(max_workers=1) as executor:
        observation = executor.submit(kill_pane_while_harness_waits, project)
        try:
            exit_code = main(["run", "review", "issue #9"])
        finally:
            (project / "release").touch()
    assert exit_code == 2
    observation.result()
    captured = capsys.readouterr()
    message = "node 'review': spawn failure: tmux pane closed"
    assert mask_durations(captured.out) == "review: failure\nfailure at review · spent Ns\n"
    assert captured.err == f"{message}\n"
    end_event = find_event(project, "review#1", "end")
    assert (end_event["failure"], end_event["target"]) == (message, None)
    state = read_project_state(project)
    assert (state["stopped"], state["visits"]) == ("failure", {"review": 1})
    assert not (project / RUN_DIR / "review#1.launch").exists()


def read_harness_environment(project: Path) -> dict[str, str]:
    """Return the environment variables that the fake harness wrote, by name."""
    environment_lines = (project / "claude-environment.txt").read_text().splitlines()
    return dict(line.split("=", 1) for line in environment_lines if "=" in line)


def test_a_spawn_in_a_pane_gets_the_environment_of_the_tmux_server(
    project: Path,
    home: Path,
    fake_claude: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_user_configuration(home, "every_key", {"spawn_holder": "tmux"})
    write_workflow(project, "review")
    done_response = build_outcome_response("done", "Looks good.")
    queue_responses(project, "\t".join(["ENVIRONMENT", done_response]))
    monkeypatch.setenv("WG_PROBE", "server")
    run_private_tmux("new-session", "-d", "-s", "keep")
    monkeypatch.setenv("WG_PROBE", "workgraph")
    monkeypatch.setenv("WG_ONLY", "1")
    assert main(["run", "review", "issue #9"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "review: done\nEND · spent Ns\n"
    assert captured.err == ""
    end_event = find_event(project, "review#1", "end")
    assert (end_event["outcome"], end_event["target"], end_event["handoff"]) == (
        "done",
        "END",
        "Looks good.",
    )
    assert read_project_state(project)["node"] == "END"
    assert read_project_output("review#1", "stdout", project) == f"{done_response}\n"
    harness_environment = read_harness_environment(project)
    assert harness_environment["WG_PROBE"] == "server"
    assert "WG_ONLY" not in harness_environment
    assert run_private_tmux("has-session", "-t", "=workgraph", check=False).returncode == 1
    assert not (project / RUN_DIR / "review#1.launch").exists()


def observe_session_on_each_server(project: Path, other_socket_path: Path) -> tuple[int, int]:
    """Return the has-session exit codes of the default server and the other server, then release."""
    release_path = project / "release"
    try:
        wait_until(lambda: (project / "claude-calls.txt").exists() or release_path.exists())
        default_server_exit_code = run_private_tmux(
            "has-session", "-t", "=workgraph", check=False
        ).returncode
        other_server_exit_code = run_private_tmux(
            "-S", str(other_socket_path), "has-session", "-t", "=workgraph", check=False
        ).returncode
    finally:
        release_path.touch()
    return default_server_exit_code, other_server_exit_code


def test_the_run_uses_the_default_tmux_server_when_tmux_names_another_server(
    project: Path,
    home: Path,
    fake_claude: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_user_configuration(home, "every_key", {"spawn_holder": "tmux"})
    write_workflow(project, "review")
    done_response = build_outcome_response("done", "Looks good.")
    queue_responses(project, "\t".join(["AWAITrelease", done_response]))
    other_socket_path = Path(os.environ["TMUX_TMPDIR"]) / "other"
    run_private_tmux("-S", str(other_socket_path), "new-session", "-d", "-s", "other")
    try:
        other_server_pid = run_private_tmux(
            "-S", str(other_socket_path), "display-message", "-p", "#{pid}"
        ).stdout.strip()
        monkeypatch.setenv("TMUX", f"{other_socket_path},{other_server_pid},0")
        with ThreadPoolExecutor(max_workers=1) as executor:
            observation = executor.submit(
                observe_session_on_each_server, project, other_socket_path
            )
            try:
                exit_code = main(["run", "review", "issue #9"])
            finally:
                (project / "release").touch()
    finally:
        run_private_tmux("-S", str(other_socket_path), "kill-server", check=False)
    assert observation.result() == (0, 1)
    assert exit_code == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "review: done\nEND · spent Ns\n"
    assert captured.err == ""
    end_event = find_event(project, "review#1", "end")
    assert (end_event["outcome"], end_event["target"], end_event["handoff"]) == (
        "done",
        "END",
        "Looks good.",
    )
    assert read_project_state(project)["node"] == "END"
    assert read_project_output("review#1", "stdout", project) == f"{done_response}\n"
    assert run_private_tmux("has-session", "-t", "=workgraph", check=False).returncode == 1


def observe_pane_titles(project: Path) -> list[str]:
    """Return the pane titles while the fake harness waits, then release it."""
    release_path = project / "release"
    try:
        wait_until(lambda: (project / "claude-calls.txt").exists() or release_path.exists())
        wait_until(lambda: "untitled" not in list_workgraph_panes(PANE_TITLE_STATE_FORMAT))
        pane_titles = list_workgraph_panes("#{pane_title}").splitlines()
    finally:
        release_path.touch()
    return pane_titles


def test_an_agent_definition_longer_than_the_tmux_command_limit_runs(
    project: Path,
    home: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_user_configuration(home, "every_key", {"spawn_holder": "tmux"})
    write_workflow(project, "review")
    # 1 250 lines of 16 bytes: 20 000 bytes, above the tmux limit of about 16 KB per command.
    definition_text = "Check the diff.\n" * 1_250
    write_agent(project, "reviewer", definition_text)
    done_response = build_outcome_response("done", "Looks good.")
    queue_responses(project, "\t".join(["AWAITrelease", done_response]))
    with ThreadPoolExecutor(max_workers=1) as executor:
        observation = executor.submit(observe_pane_titles, project)
        try:
            exit_code = main(["run", "review", "issue #9"])
        finally:
            (project / "release").touch()
    assert observation.result() == ["review#1"]
    assert exit_code == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "review: done\nEND · spent Ns\n"
    assert captured.err == ""
    end_event = find_event(project, "review#1", "end")
    assert (end_event["outcome"], end_event["target"], end_event["handoff"]) == (
        "done",
        "END",
        "Looks good.",
    )
    assert read_project_state(project)["node"] == "END"
    (spawn_argv,) = read_spawn_argv(project)
    agents = json.loads(find_flag_value(spawn_argv, "--agents"))
    assert agents["reviewer"]["prompt"] == definition_text
    assert read_project_output("review#1", "stdout", project) == f"{done_response}\n"
    assert run_private_tmux("has-session", "-t", "=workgraph", check=False).returncode == 1
    assert not (project / RUN_DIR / "review#1.launch").exists()


def test_a_missing_harness_executable_in_a_pane_exits_127(
    project: Path,
    home: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_user_configuration(
        home, "every_key", {"spawn_holder": "tmux", "harnesses.claude": "no-such-claude"}
    )
    write_workflow(project, "review")
    assert main(["run", "review", "issue #9"]) == 2
    captured = capsys.readouterr()
    message = "node 'review': agent exited with code 127"
    assert mask_durations(captured.out) == "review: failure\nfailure at review · spent Ns\n"
    assert captured.err == f"{message}\n"
    end_event = find_event(project, "review#1", "end")
    assert (end_event["failure"], end_event["target"]) == (message, None)
    state = read_project_state(project)
    assert (state["stopped"], state["visits"]) == ("failure", {"review": 1})
    assert not (project / "claude-calls.txt").exists()
    assert read_project_output("review#1", "stdout", project) == ""
    # /bin/sh writes the message and names the executable.
    assert "no-such-claude: not found" in read_project_output("review#1", "stderr", project)
    assert run_private_tmux("has-session", "-t", "=workgraph", check=False).returncode == 1
    assert not (project / RUN_DIR / "review#1.launch").exists()


def read_pane_creation_calls(project: Path) -> list[str]:
    """Return the recorded tmux calls that create a session, a window, or a pane."""
    calls_path = project / "tmux-calls.txt"
    recorded_calls = calls_path.read_text().splitlines() if calls_path.exists() else []
    return [call for call in recorded_calls if call.partition(" ")[0] in PANE_CREATION_SUBCOMMANDS]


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
    queue_responses(project, build_outcome_response("done", "Looks good."))
    assert main(["run", "agent_then_command", "issue #9"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "review: done\nsnapshot: pass\nEND · spent Ns\n"
    assert captured.err == ""
    review_end_event = find_event(project, "review#1", "end")
    assert (review_end_event["outcome"], review_end_event["target"]) == ("done", "snapshot")
    snapshot_end_event = find_event(project, "snapshot#1", "end")
    assert (snapshot_end_event["outcome"], snapshot_end_event["target"]) == ("pass", "END")
    assert read_project_state(project)["node"] == "END"
    assert (project / "command-parent.txt").read_text() == f"{os.getpid()}\n"
    pane_creation_calls = read_pane_creation_calls(project)
    # The session does not exist yet, so the pane of the agent node comes from `new-session`.
    assert [call.partition(" ")[0] for call in pane_creation_calls] == ["new-session"]
    assert Path(pane_creation_calls[0].rpartition(" ")[2]).name == "review#1.launch"
    assert run_private_tmux("has-session", "-t", "=workgraph", check=False).returncode == 1


def are_both_panes_titled() -> bool:
    """Return whether the session workgraph holds exactly two panes that have their titles."""
    return list_workgraph_panes(PANE_TITLE_STATE_FORMAT).splitlines() == ["titled", "titled"]


def observe_window_ids_and_titles(project: Path) -> list[tuple[str, str]]:
    """Return the window ID and the title of each pane while both fake harnesses wait, then release."""
    release_path = project / "release"
    try:
        wait_until(lambda: count_started_spawns(project) >= 2 or release_path.exists())
        wait_until(lambda: are_both_panes_titled() or release_path.exists())
        pane_listing = list_workgraph_panes("#{window_id} #{pane_title}")
    finally:
        release_path.touch()
    return [
        (window_id, pane_title)
        for window_id, _, pane_title in (line.partition(" ") for line in pane_listing.splitlines())
    ]


def test_fanned_out_spawns_run_as_panes_of_one_window(
    project: Path,
    home: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_user_configuration(home, "every_key", {"spawn_holder": "tmux"})
    write_workflow(project, "review_fan")
    review_response = build_outcome_response("pass", "Review ok.")
    lint_response = build_outcome_response("pass", "Lint ok.")
    queue_agent_responses(project, "reviewer", "\t".join(["AWAITrelease", review_response]))
    queue_agent_responses(project, "linter", "\t".join(["AWAITrelease", lint_response]))
    with ThreadPoolExecutor(max_workers=1) as executor:
        observation = executor.submit(observe_window_ids_and_titles, project)
        try:
            exit_code = main(["run", "review_fan", "issue #9"])
        finally:
            (project / "release").touch()
    window_ids_and_titles = observation.result()
    assert len({window_id for window_id, _ in window_ids_and_titles}) == 1
    assert sorted(pane_title for _, pane_title in window_ids_and_titles) == ["lint#1", "review#1"]
    assert exit_code == 0
    captured = capsys.readouterr()
    lines = mask_durations(captured.out).splitlines()
    assert sorted(lines[:2]) == ["checks/lint: pass", "checks/review: pass"]
    assert lines[2:] == ["checks: pass", "END · spent Ns"]
    assert captured.err == ""
    for node_name, handoff in (("review", "Review ok."), ("lint", "Lint ok.")):
        node_end_event = find_event(project, f"{node_name}#1", "end")
        assert (node_end_event["outcome"], node_end_event["handoff"], node_end_event["map"]) == (
            "pass",
            handoff,
            "checks",
        )
    assert read_project_output("review#1", "stdout", project) == f"{review_response}\n"
    assert read_project_output("lint#1", "stdout", project) == f"{lint_response}\n"
    checks_end_event = find_event(project, "checks#1", "end")
    assert (checks_end_event["outcome"], checks_end_event["target"]) == ("pass", "END")
    state = read_project_state(project)
    assert (state["node"], state["visits"], state["node_runs"]) == (
        "END",
        {"checks": 1},
        {"checks": 1, "review": 1, "lint": 1},
    )
    assert run_private_tmux("has-session", "-t", "=workgraph", check=False).returncode == 1
    assert not (project / RUN_DIR / "review#1.launch").exists()
    assert not (project / RUN_DIR / "lint#1.launch").exists()


def has_a_node_run_failed(project: Path) -> bool:
    """Return whether the journal holds an end event with a failure."""
    return (project / JOURNAL_FILE).exists() and any(
        event.get("failure") for event in read_project_journal(project)
    )


def observe_window_names_of_both_panes(project: Path) -> list[str]:
    """Return the window names while both fake harnesses wait in titled panes, then release.

    A failed node run ends the wait, because its sibling harness waits for the release.
    """
    release_path = project / "release"

    def is_wait_over() -> bool:
        return release_path.exists() or has_a_node_run_failed(project)

    try:
        wait_until(lambda: count_started_spawns(project) >= 2 or is_wait_over())
        wait_until(lambda: are_both_panes_titled() or is_wait_over())
        window_names = list_workgraph_window_names()
    finally:
        release_path.touch()
    return window_names


def test_a_split_without_space_opens_a_numbered_window(
    project: Path,
    home: Path,
    fake_claude: None,
    tmux_wrapper: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_user_configuration(home, "every_key", {"spawn_holder": "tmux"})
    write_workflow(project, "review_fan")
    review_response = build_outcome_response("pass", "Review ok.")
    lint_response = build_outcome_response("pass", "Lint ok.")
    queue_agent_responses(project, "reviewer", "\t".join(["AWAITrelease", review_response]))
    queue_agent_responses(project, "linter", "\t".join(["AWAITrelease", lint_response]))
    queue_tmux_answers(project, "split-window", "echo 'no space for new pane' >&2; exit 1")
    with ThreadPoolExecutor(max_workers=1) as executor:
        observation = executor.submit(observe_window_names_of_both_panes, project)
        try:
            exit_code = main(["run", "review_fan", "issue #9"])
        finally:
            (project / "release").touch()
    real_project = project.resolve()
    window_name = f"{real_project.name}-{os.getpid()}"
    assert sorted(observation.result()) == [window_name, f"{window_name}-2"]
    assert exit_code == 0
    captured = capsys.readouterr()
    lines = mask_durations(captured.out).splitlines()
    assert sorted(lines[:2]) == ["checks/lint: pass", "checks/review: pass"]
    assert lines[2:] == ["checks: pass", "END · spent Ns"]
    assert captured.err == ""
    for node_name, handoff in (("review", "Review ok."), ("lint", "Lint ok.")):
        node_end_event = find_event(project, f"{node_name}#1", "end")
        assert (node_end_event["outcome"], node_end_event["handoff"], node_end_event["map"]) == (
            "pass",
            handoff,
            "checks",
        )
    assert read_project_output("review#1", "stdout", project) == f"{review_response}\n"
    assert read_project_output("lint#1", "stdout", project) == f"{lint_response}\n"
    checks_end_event = find_event(project, "checks#1", "end")
    assert (checks_end_event["outcome"], checks_end_event["target"]) == ("pass", "END")
    state = read_project_state(project)
    assert (state["node"], state["visits"], state["node_runs"]) == (
        "END",
        {"checks": 1},
        {"checks": 1, "review": 1, "lint": 1},
    )
    assert run_private_tmux("has-session", "-t", "=workgraph", check=False).returncode == 1
    assert not (project / RUN_DIR / "review#1.launch").exists()
    assert not (project / RUN_DIR / "lint#1.launch").exists()


def start_run_process(target_directory: Path) -> subprocess.Popen[str]:
    """Start `workgraph run review` in its own process, with the target directory as its cwd."""
    return subprocess.Popen(
        [sys.executable, "-c", RUN_ENTRY_POINT, "run", "review", "issue #9"],
        cwd=target_directory,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def observe_window_names_of_run_processes(
    run_processes: list[subprocess.Popen[str]], target_directories: list[Path]
) -> list[str]:
    """Return the window names while both fake harnesses wait, then release them.

    A run process that ends early ends the wait, because the other harness waits for the release.
    """

    def is_a_run_process_over() -> bool:
        return any(run_process.poll() is not None for run_process in run_processes)

    def have_both_harnesses_started() -> bool:
        return all(
            (target_directory / "claude-calls.txt").exists()
            for target_directory in target_directories
        )

    try:
        wait_until(lambda: have_both_harnesses_started() or is_a_run_process_over())
        wait_until(lambda: "untitled" not in list_workgraph_panes(PANE_TITLE_STATE_FORMAT))
        window_names = list_workgraph_window_names()
    finally:
        for target_directory in target_directories:
            (target_directory / "release").touch()
    return window_names


def test_parallel_runs_get_one_window_each(
    project: Path,
    home: Path,
    fake_claude: None,
) -> None:
    write_user_configuration(home, "every_key", {"spawn_holder": "tmux"})
    # The real paths of both target directories end in the same name.
    target_directories = [project / "one" / "work", project / "two" / "work"]
    done_response = build_outcome_response("done", "Looks good.")
    for target_directory in target_directories:
        write_workflow(target_directory, "review")
        queue_responses(target_directory, "\t".join(["AWAITrelease", done_response]))
    run_processes = [start_run_process(target_directory) for target_directory in target_directories]
    try:
        window_names = observe_window_names_of_run_processes(run_processes, target_directories)
        run_outputs = [run_process.communicate() for run_process in run_processes]
    finally:
        for run_process in run_processes:
            run_process.kill()
            run_process.wait()
    assert [standard_error for _, standard_error in run_outputs] == ["", ""]
    assert [run_process.returncode for run_process in run_processes] == [0, 0]
    assert sorted(window_names) == sorted(
        f"work-{run_process.pid}" for run_process in run_processes
    )
    for target_directory, (standard_output, _) in zip(target_directories, run_outputs, strict=True):
        assert mask_durations(standard_output) == "review: done\nEND · spent Ns\n"
        end_event = find_event(target_directory, "review#1", "end")
        assert (end_event["outcome"], end_event["target"], end_event["handoff"]) == (
            "done",
            "END",
            "Looks good.",
        )
        assert read_project_state(target_directory)["node"] == "END"
        assert read_spawn_prompts(target_directory) == ["issue #9"]
        assert read_project_output("review#1", "stdout", target_directory) == f"{done_response}\n"
        assert not (target_directory / RUN_DIR / "review#1.launch").exists()
    assert run_private_tmux("has-session", "-t", "=workgraph", check=False).returncode == 1


def read_window_pane_ids() -> dict[str, str]:
    """Return the pane ID of each window of the session workgraph, by window name."""
    pane_lines = list_workgraph_panes("#{window_name} #{pane_id}").splitlines()
    return dict(line.split(" ", 1) for line in pane_lines)


def observe_window_pane_ids(project: Path) -> dict[str, str]:
    """Return the pane ID of each window while the fake harness waits, then release it."""
    release_path = project / "release"
    try:
        wait_until(lambda: (project / "claude-calls.txt").exists() or release_path.exists())
        pane_ids_by_window = read_window_pane_ids()
    finally:
        release_path.touch()
    return pane_ids_by_window


def test_a_duplicate_session_error_creates_the_window_in_that_session(
    project: Path,
    home: Path,
    fake_claude: None,
    tmux_wrapper: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_user_configuration(home, "every_key", {"spawn_holder": "tmux"})
    write_workflow(project, "review")
    done_response = build_outcome_response("done", "Looks good.")
    queue_responses(project, "\t".join(["AWAITrelease", done_response]))
    # The answer plays another process that creates the session first.
    queue_tmux_answers(
        project,
        "new-session",
        "\"$REAL_TMUX\" new-session -d -s workgraph -n keep; echo 'duplicate session: workgraph' >&2; exit 1",
    )
    with ThreadPoolExecutor(max_workers=1) as executor:
        observation = executor.submit(observe_window_pane_ids, project)
        try:
            exit_code = main(["run", "review", "issue #9"])
        finally:
            (project / "release").touch()
    window_name = f"{project.resolve().name}-{os.getpid()}"
    pane_ids_while_running = observation.result()
    assert set(pane_ids_while_running) == {"keep", window_name}
    assert exit_code == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "review: done\nEND · spent Ns\n"
    assert captured.err == ""
    end_event = find_event(project, "review#1", "end")
    assert (end_event["outcome"], end_event["target"], end_event["handoff"]) == (
        "done",
        "END",
        "Looks good.",
    )
    assert read_project_state(project)["node"] == "END"
    assert read_project_output("review#1", "stdout", project) == f"{done_response}\n"
    pane_creation_calls = read_pane_creation_calls(project)
    assert [call.partition(" ")[0] for call in pane_creation_calls] == ["new-session", "new-window"]
    assert run_private_tmux("has-session", "-t", "=workgraph", check=False).returncode == 0
    assert read_window_pane_ids() == {"keep": pane_ids_while_running["keep"]}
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
    done_response = build_outcome_response("done", "Looks good.")
    queue_responses(project, done_response)
    run_private_tmux("new-session", "-d", "-s", "workgraph", "-n", "keep")
    # The answer plays a session that closed between the check and the window creation.
    queue_tmux_answers(project, "new-window", 'echo "can\'t find session: workgraph" >&2; exit 1')
    assert main(["run", "review", "issue #9"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "review: done\nEND · spent Ns\n"
    assert captured.err == ""
    end_event = find_event(project, "review#1", "end")
    assert (end_event["outcome"], end_event["target"], end_event["handoff"]) == (
        "done",
        "END",
        "Looks good.",
    )
    assert read_project_state(project)["node"] == "END"
    assert read_project_output("review#1", "stdout", project) == f"{done_response}\n"
    pane_creation_calls = read_pane_creation_calls(project)
    assert [call.partition(" ")[0] for call in pane_creation_calls] == ["new-window", "new-window"]
    assert list_workgraph_window_names() == ["keep"]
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
    # The sixth answer stays unused: the sixth attempt would reach the real tmux.
    session_closed_answer = 'echo "can\'t find session: workgraph" >&2; exit 1'
    queue_tmux_answers(project, "new-window", *[session_closed_answer] * 6)
    assert main(["run", "review", "issue #9"]) == 2
    captured = capsys.readouterr()
    message = "node 'review': spawn failure: can't find session: workgraph"
    assert mask_durations(captured.out) == "review: failure\nfailure at review · spent Ns\n"
    assert captured.err == f"{message}\n"
    end_event = find_event(project, "review#1", "end")
    assert (end_event["failure"], end_event["target"]) == (message, None)
    state = read_project_state(project)
    assert (state["stopped"], state["visits"]) == ("failure", {"review": 1})
    pane_creation_calls = read_pane_creation_calls(project)
    assert [call.partition(" ")[0] for call in pane_creation_calls] == ["new-window"] * 5
    assert (project / "tmux-answers-new-window").read_text().splitlines() == [session_closed_answer]
    assert not (project / "claude-calls.txt").exists()
    assert list_workgraph_window_names() == ["keep"]
    assert not (project / RUN_DIR / "review#1.launch").exists()


def interrupt_the_run_once_the_pane_runs(project: Path, signal_number: int) -> int | None:
    """Send the signal to this process once the fake harness runs in a titled pane.

    Return the process ID of the pane, or None when the run ends first. A failure releases the
    fake harness.
    """
    release_path = project / "release"
    try:
        wait_until(lambda: (project / "claude-calls.txt").exists() or release_path.exists())
        wait_until(
            lambda: (
                "untitled" not in list_workgraph_panes(PANE_TITLE_STATE_FORMAT)
                or release_path.exists()
            )
        )
        if release_path.exists():
            return None
        pane_process_id = int(list_workgraph_panes("#{pane_pid}"))
    except Exception:
        release_path.touch()
        raise
    os.kill(os.getpid(), signal_number)
    return pane_process_id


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
    # No one creates `release` until the test ends, so only the interrupt ends the harness.
    queue_responses(project, "\t".join(["AWAITrelease", build_outcome_response("done")]))
    with ThreadPoolExecutor(max_workers=1) as executor:
        observation = executor.submit(interrupt_the_run_once_the_pane_runs, project, signal_number)
        try:
            exit_code = main(["run", "review", "issue #9"])
            pane_process_id = observation.result()
            assert pane_process_id is not None
            assert exit_code == 130
            captured = capsys.readouterr()
            assert mask_durations(captured.out) == "interrupted at review · spent Ns\n"
            assert captured.err == ""
            stop_event = read_project_journal(project)[-1]
            assert (stop_event["event"], stop_event["reason"], stop_event["node"]) == (
                "stop",
                "interrupted",
                "review",
            )
            assert read_project_state(project)["stopped"] == "interrupted"
            wait_until_process_group_ends(pane_process_id)
            assert run_private_tmux("has-session", "-t", "=workgraph", check=False).returncode == 1
            assert not (project / RUN_DIR / "review#1.launch").exists()
        finally:
            (project / "release").touch()
            surviving_pane_process_id = observation.result()
            if surviving_pane_process_id is not None:
                with suppress(ProcessLookupError):
                    os.killpg(surviving_pane_process_id, signal.SIGKILL)


def read_pane_process_id_while_the_harness_sleeps(project: Path) -> int | None:
    """Return the process ID of the pane once the pane exists, or None when the run ends first.

    The test creates `release` when the run ends.
    """
    release_path = project / "release"
    pane_listing = ""

    def read_pane_listing() -> bool:
        nonlocal pane_listing
        pane_listing = list_workgraph_panes("#{pane_pid}")
        return pane_listing.strip() != "" or release_path.exists()

    wait_until(read_pane_listing)
    return int(pane_listing) if pane_listing.strip() else None


def test_the_hard_limit_cancels_the_spawn_in_a_pane(
    project: Path,
    home: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_user_configuration(home, "every_key", {"spawn_holder": "tmux"})
    write_workflow(project, "review_hard_limit")
    queue_responses(project, "SLEEP10")
    with ThreadPoolExecutor(max_workers=1) as executor:
        observation = executor.submit(read_pane_process_id_while_the_harness_sleeps, project)
        try:
            exit_code = main(["run", "review_hard_limit", "issue #9"])
            (project / "release").touch()
            pane_process_id = observation.result()
            assert pane_process_id is not None
            assert exit_code == 2
            captured = capsys.readouterr()
            message = "node 'review': hard time limit of 1 s reached"
            assert mask_durations(captured.out) == "review: failure\nfailure at review · spent Ns\n"
            assert captured.err == f"{message}\n"
            end_event = find_event(project, "review#1", "end")
            assert (end_event["failure"], end_event["target"]) == (message, None)
            state = read_project_state(project)
            assert (state["stopped"], state["visits"]) == ("failure", {"review": 1})
            wait_until_process_group_ends(pane_process_id)
            assert run_private_tmux("has-session", "-t", "=workgraph", check=False).returncode == 1
            assert not (project / RUN_DIR / "review#1.launch").exists()
        finally:
            (project / "release").touch()
            surviving_pane_process_id = observation.result()
            if surviving_pane_process_id is not None:
                with suppress(ProcessLookupError):
                    os.killpg(surviving_pane_process_id, signal.SIGKILL)


def interrupt_the_run_once_both_panes_run(project: Path) -> list[int]:
    """Send SIGINT to this process once both fake harnesses run in titled panes.

    Return the process IDs of both panes, or an empty list when the run ends first. A failure
    releases the fake harnesses.
    """
    release_path = project / "release"
    try:
        wait_until(lambda: count_started_spawns(project) >= 2 or release_path.exists())
        wait_until(lambda: are_both_panes_titled() or release_path.exists())
        if release_path.exists():
            return []
        pane_process_ids = [int(line) for line in list_workgraph_panes("#{pane_pid}").splitlines()]
    except Exception:
        release_path.touch()
        raise
    os.kill(os.getpid(), signal.SIGINT)
    return pane_process_ids


def test_an_interrupt_cancels_every_fanned_out_spawn_in_a_pane(
    project: Path,
    home: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_user_configuration(home, "every_key", {"spawn_holder": "tmux"})
    write_workflow(project, "review_fan")
    # No one creates `release` until the test ends, so only the interrupt ends the harnesses.
    queue_agent_responses(
        project, "reviewer", "\t".join(["AWAITrelease", build_outcome_response("pass")])
    )
    queue_agent_responses(
        project, "linter", "\t".join(["AWAITrelease", build_outcome_response("pass")])
    )
    with ThreadPoolExecutor(max_workers=1) as executor:
        observation = executor.submit(interrupt_the_run_once_both_panes_run, project)
        try:
            exit_code = main(["run", "review_fan", "issue #9"])
            pane_process_ids = observation.result()
            assert len(pane_process_ids) == 2
            assert exit_code == 130
            captured = capsys.readouterr()
            assert mask_durations(captured.out) == "interrupted at checks · spent Ns\n"
            assert captured.err == ""
            journal = read_project_journal(project)
            stop_event = journal[-1]
            assert (stop_event["event"], stop_event["reason"], stop_event["node"]) == (
                "stop",
                "interrupted",
                "checks",
            )
            assert not [
                event
                for event in journal
                if event["event"] == "end" and event["node"] in {"review#1", "lint#1"}
            ]
            assert read_project_state(project)["stopped"] == "interrupted"
            for pane_process_id in pane_process_ids:
                wait_until_process_group_ends(pane_process_id)
            assert run_private_tmux("has-session", "-t", "=workgraph", check=False).returncode == 1
            assert not list((project / RUN_DIR).glob("*.launch"))
        finally:
            (project / "release").touch()
            for surviving_pane_process_id in observation.result():
                with suppress(ProcessLookupError):
                    os.killpg(surviving_pane_process_id, signal.SIGKILL)

"""Tests for routing a run: handoffs, the run lock, the state file, status, and the stop line."""

import fcntl
import json
import os
import re
import signal
import subprocess
import sys
import time
from collections.abc import Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from tests.helpers import (
    ANY_SPENT_SECONDS,
    CATATONIT_EXEC_FAILURE_LINE,
    EMPTY_STATE_ERROR,
    FROZEN_NOW,
    LOCK_FILE,
    PLANNER_DEFINITION,
    STATE_FILE,
    AtLeastSeconds,
    RunLockHolder,
    build_codex_response,
    build_outcome_response,
    create_run_record,
    find_event,
    find_flag_value,
    find_run_record,
    list_run_records,
    mask_durations,
    queue_responses,
    read_node_run_file,
    read_project_journal,
    read_project_state,
    read_run_state_and_run_records_bytes,
    read_spawn_argv,
    read_spawn_prompts,
    write_agent,
    write_record,
    write_script,
    write_state,
    write_workflow,
)
from workgraph import run
from workgraph.cli import main
from workgraph.run import (
    is_in_progress,
)


def test_loop_of_shell_commands_runs_to_end(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "loop")
    assert main(["run", "loop", "issue #5"]) == 0
    assert mask_durations(capsys.readouterr().out) == "check: fail\ncheck: pass\nEND · spent Ns\n"
    [run_record] = list_run_records()
    assert read_project_state() == {
        "workflow": "loop",
        "run_record": str(run_record),
        "input": "issue #5",
        "node": "END",
        "visits": {"check": 2},
        "node_runs": {"check": 2},
        "spent_time": ANY_SPENT_SECONDS,
        "spent_cost": 0,
    }
    assert not is_in_progress(project)


@pytest.mark.parametrize("command", ["workgraph-no-such-cmd", "sh -c 'unterminated"])
def test_non_spawnable_command_stops_the_run(
    project: Path, capsys: pytest.CaptureFixture[str], command: str
) -> None:
    write_workflow(project, "broken", {"nodes.check.command": command})
    assert main(["run", "broken", "input"]) == 2
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: failure\nfailure at check · spent Ns\n"
    assert "node 'check': spawn failure" in captured.err
    assert read_project_state()["visits"] == {"check": 1}
    assert read_project_state()["stopped"] == "failure"
    assert not is_in_progress(project)


@pytest.mark.parametrize(
    "argv", [["run", "broken", "input"], ["run", "--discard", "broken", "input"], ["resume"]]
)
@pytest.mark.parametrize(
    ("record_workflow", "record_exit_code"), [("broken", 2), ("gated", 4)], ids=["failed", "parked"]
)
def test_a_second_run_in_the_same_directory_is_rejected(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    hold_run_lock: RunLockHolder,
    argv: list[str],
    record_workflow: str,
    record_exit_code: int,
) -> None:
    for workflow_name in {"broken", record_workflow}:
        write_workflow(project, workflow_name)
    assert main(["run", record_workflow, "input"]) == record_exit_code
    capsys.readouterr()
    record_bytes = read_run_state_and_run_records_bytes()
    hold_run_lock(project)
    monkeypatch.setattr(run, "_LOCK_RETRY_TIMEOUT_SECONDS", 0)
    assert main(argv) == 1
    assert capsys.readouterr() == ("", "a run is already in progress in .\n")
    assert is_in_progress(project)
    assert read_run_state_and_run_records_bytes() == record_bytes


@pytest.fixture
def first_resume(project: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Future[int]]:
    """Resume a run parked at the first gate on a worker thread, once its node holds the lock."""
    # main installs signal handlers, and Python allows that on the main thread only.
    monkeypatch.setattr(signal, "signal", lambda _signal_number, _handler: None)
    write_workflow(project, "two_gates")
    assert main(["run", "two_gates", "input"]) == 4
    with ThreadPoolExecutor(max_workers=1) as executor:
        resume_future = executor.submit(main, ["resume", "--decision", "accept"])
        try:
            while not (project / "marker").exists():
                time.sleep(0.01)
            yield resume_future
        finally:
            (project / "release").touch()


def test_a_resume_while_another_resume_runs_is_rejected(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    first_resume: Future[int],
) -> None:
    capsys.readouterr()
    monkeypatch.setattr(run, "_LOCK_RETRY_TIMEOUT_SECONDS", 0)
    assert main(["resume", "--decision", "accept"]) == 1
    assert capsys.readouterr().err == "a run is already in progress in .\n"
    (project / "release").touch()
    assert first_resume.result() == 4
    assert (project / "marker").read_text().count("\n") == 1
    assert [event["event"] for event in read_project_journal()].count("resume") == 1


def test_a_resume_that_waits_for_the_lock_acts_on_the_state_the_other_resume_left(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    first_resume: Future[int],
) -> None:
    capsys.readouterr()
    monkeypatch.setattr(run, "_LOCK_RETRY_TIMEOUT_SECONDS", 10)
    with ThreadPoolExecutor(max_workers=1) as executor:
        second_resume = executor.submit(main, ["resume", "--decision", "accept"])
        (project / "release").touch()
        assert first_resume.result() == 4
        assert second_resume.result() == 0
    assert "second: accept\n" in capsys.readouterr().out
    assert (project / "marker").read_text().count("\n") == 1
    stops = [
        (event["reason"], event["node"])
        for event in read_project_journal()
        if event["event"] == "stop"
    ]
    assert stops == [("gate", "first"), ("gate", "second"), ("end", "second")]
    assert [event["event"] for event in read_project_journal()].count("resume") == 2
    assert read_project_state()["node"] == "END"


def test_a_run_is_in_progress_while_a_lock_is_held(
    project: Path, hold_run_lock: RunLockHolder
) -> None:
    release_run_lock = hold_run_lock(project)
    assert is_in_progress(project)
    release_run_lock()
    assert not is_in_progress(project)


def test_the_lock_sample_creates_no_lock_file(project: Path) -> None:
    assert not is_in_progress(project)
    assert not (project / LOCK_FILE).exists()


def test_two_lock_samples_do_not_conflict(project: Path) -> None:
    LOCK_FILE.parent.mkdir()
    LOCK_FILE.touch()
    with LOCK_FILE.open() as sampling_lock_file:
        fcntl.flock(sampling_lock_file, fcntl.LOCK_SH | fcntl.LOCK_NB)
        assert not is_in_progress(project)


def test_a_run_starts_with_an_unlocked_lock_file_and_leaves_it(project: Path) -> None:
    write_workflow(project, "minimal")
    LOCK_FILE.touch()
    assert main(["run", "minimal", "input"]) == 0
    assert LOCK_FILE.exists()
    assert not is_in_progress(project)


def test_a_run_starts_when_the_lock_is_released_within_the_retry_time(
    project: Path, monkeypatch: pytest.MonkeyPatch, hold_run_lock: RunLockHolder
) -> None:
    write_workflow(project, "minimal")
    release_run_lock = hold_run_lock(project)
    monkeypatch.setattr(time, "sleep", lambda _seconds: release_run_lock())
    assert main(["run", "minimal", "input"]) == 0


def test_state_is_written_before_each_node_run(project: Path) -> None:
    write_workflow(project, "chain")
    assert main(["run", "chain", "input"]) == 0
    snapshot = json.loads((project / "snapshot.json").read_text())
    [run_record] = list_run_records()
    assert snapshot == {
        "workflow": "chain",
        "run_record": str(run_record),
        "input": "input",
        "node": "second",
        "visits": {"first": 1, "second": 1},
        "node_runs": {"first": 1, "second": 1},
        "spent_time": ANY_SPENT_SECONDS,
        "spent_cost": 0,
    }
    assert read_project_state()["visits"] == {"first": 1, "second": 1}


def test_two_agent_loop_runs_to_end(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "pair")
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(
        project,
        build_outcome_response("done"),
        build_outcome_response("rework"),
        build_outcome_response("done"),
        build_outcome_response("done"),
    )
    assert main(["run", "pair", "issue #9"]) == 0
    assert (
        mask_durations(capsys.readouterr().out)
        == "plan: done\nbuild: rework\nplan: done\nbuild: done\nEND · spent Ns\n"
    )
    [run_record] = list_run_records()
    assert read_project_state() == {
        "workflow": "pair",
        "run_record": str(run_record),
        "input": "issue #9",
        "node": "END",
        "visits": {"plan": 2, "build": 2},
        "node_runs": {"plan": 2, "build": 2},
        "spent_time": ANY_SPENT_SECONDS,
        "spent_cost": 0,
    }
    build_argv = read_spawn_argv(project)[1]
    assert json.loads(find_flag_value(build_argv, "--agents")) == {
        "builder": {"description": "builder", "prompt": "You are the builder."}
    }
    assert "--allowedTools" not in build_argv
    assert not is_in_progress(project)


def test_handoff_appears_labelled_in_successor_prompt(project: Path, fake_claude: None) -> None:
    write_workflow(project, "pair")
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(
        project,
        build_outcome_response("done", handoff="Split the work in two."),
        build_outcome_response("rework"),
        build_outcome_response("done"),
        build_outcome_response("done"),
    )
    assert main(["run", "pair", "issue #9"]) == 0
    assert read_spawn_prompts(project) == [
        "issue #9",
        "issue #9\n\nHandoff from plan:\nSplit the work in two.",
        "issue #9",
        "issue #9",
    ]
    assert "handoff" not in read_project_state()


def test_handoff_reported_at_end_is_discarded(project: Path, fake_claude: None) -> None:
    write_workflow(project, "agents")
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, build_outcome_response("done", handoff="Nobody follows."))
    assert main(["run", "agents", "issue #9"]) == 0
    assert "handoff" not in read_project_state()


def test_command_before_end_discards_the_handoff(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "agent_then_command")
    queue_responses(project, build_outcome_response("done", handoff="Ship it."))
    assert main(["run", "agent_then_command", "issue #9"]) == 0
    assert (
        mask_durations(capsys.readouterr().out) == "review: done\nsnapshot: pass\nEND · spent Ns\n"
    )
    snapshot = json.loads((project / "snapshot.json").read_text())
    assert snapshot["handoff"] == ["review", "Ship it."]
    assert "handoff" not in read_project_state()


def test_command_forwards_the_handoff_it_received(project: Path, fake_claude: None) -> None:
    write_workflow(project, "sandwich")
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(
        project,
        build_outcome_response("done", handoff="Split the work in two."),
        build_outcome_response("done"),
    )
    assert main(["run", "sandwich", "issue #9"]) == 0
    assert read_spawn_prompts(project) == [
        "issue #9",
        "issue #9\n\nHandoff from plan:\nSplit the work in two.",
    ]
    assert "handoff" not in read_project_state()


def test_handoff_forwarded_by_a_command_is_delivered_on_resume(
    project: Path, fake_claude: None
) -> None:
    write_workflow(project, "sandwich")
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(
        project, build_outcome_response("done", handoff="Split the work in two."), "EXIT2"
    )
    assert main(["run", "sandwich", "issue #9"]) == 2
    assert read_project_state()["handoff"] == ["plan", "Split the work in two."]
    queue_responses(project, build_outcome_response("done"))
    assert main(["resume"]) == 0
    assert read_spawn_prompts(project) == [
        "issue #9",
        "issue #9\n\nHandoff from plan:\nSplit the work in two.",
        "issue #9\n\nHandoff from plan:\nSplit the work in two.",
    ]


def test_a_failed_command_delivers_its_handoff_to_the_agent_it_routes_to(
    project: Path, fake_claude: None
) -> None:
    write_workflow(project, "sandwich", {"nodes.test.command": "sh -c 'exit 3'"})
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, build_outcome_response("done"), build_outcome_response("done"))
    assert main(["run", "sandwich", "issue #9"]) == 0
    assert read_spawn_prompts(project) == [
        "issue #9",
        "issue #9\n\nHandoff from test:\n"
        "sh -c 'exit 3'\n"
        "exit 3\n"
        f"{find_run_record(project) / 'test#1.stdout'}\n"
        f"{find_run_record(project) / 'test#1.stderr'}",
    ]
    assert "handoff" not in read_project_state()


def test_a_failed_command_delivers_the_last_lines_of_each_node_run_output(
    project: Path, fake_claude: None
) -> None:
    write_workflow(
        project, "sandwich", {"nodes.test.command": "sh -c 'echo out; echo err >&2; exit 3'"}
    )
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, build_outcome_response("done"), build_outcome_response("done"))
    assert main(["run", "sandwich", "issue #9"]) == 0
    assert read_spawn_prompts(project) == [
        "issue #9",
        "issue #9\n\nHandoff from test:\n"
        "sh -c 'echo out; echo err >&2; exit 3'\n"
        "exit 3\n"
        f"{find_run_record(project) / 'test#1.stdout'}\n"
        f"{find_run_record(project) / 'test#1.stderr'}\n"
        "\n"
        "stdout:\n"
        "out\n"
        "\n"
        "stderr:\n"
        "err",
    ]


def test_a_failed_command_reports_the_last_100_lines_and_no_section_for_an_empty_node_run_output(
    project: Path,
) -> None:
    write_workflow(project, "minimal", {"nodes.check.command": "sh -c 'seq 1 150; exit 1'"})
    assert main(["run", "minimal", "input"]) == 0
    last_100_lines = "\n".join(str(number) for number in range(51, 151))
    assert find_event(project, "check#1", "end")["handoff"] == (
        "sh -c 'seq 1 150; exit 1'\n"
        "exit 1\n"
        f"{find_run_record(project) / 'check#1.stdout'}\n"
        f"{find_run_record(project) / 'check#1.stderr'}\n"
        "\n"
        "stdout:\n"
        f"{last_100_lines}"
    )


def test_a_failed_command_reads_bytes_that_are_not_utf8_as_the_replacement_character(
    project: Path,
) -> None:
    write_workflow(
        project, "minimal", {"nodes.check.command": "sh -c 'printf \"a\\377b\"; exit 1'"}
    )
    assert main(["run", "minimal", "input"]) == 0
    assert find_event(project, "check#1", "end")["handoff"] == (
        "sh -c 'printf \"a\\377b\"; exit 1'\n"
        "exit 1\n"
        f"{find_run_record(project) / 'check#1.stdout'}\n"
        f"{find_run_record(project) / 'check#1.stderr'}\n"
        "\n"
        "stdout:\n"
        "a\ufffdb"
    )


def test_a_command_on_the_host_that_writes_the_catatonit_line_and_exits_1_fails_the_node_run(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    command = f"sh -c 'echo \"{CATATONIT_EXEC_FAILURE_LINE}\" >&2; exit 1'"
    write_workflow(project, "minimal", {"nodes.check.command": command})
    assert main(["run", "minimal", "input"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: fail\nEND · spent Ns\n"
    assert captured.err == ""
    end_event = find_event(project, "check#1", "end")
    assert end_event["outcome"] == "fail"
    assert end_event["handoff"] == (
        f"{command}\n"
        "exit 1\n"
        f"{find_run_record(project) / 'check#1.stdout'}\n"
        f"{find_run_record(project) / 'check#1.stderr'}\n"
        "\n"
        "stderr:\n"
        f"{CATATONIT_EXEC_FAILURE_LINE}"
    )


def test_the_handoff_of_a_failed_command_is_delivered_on_resume(
    project: Path, fake_claude: None
) -> None:
    write_workflow(project, "sandwich", {"nodes.test.command": "sh -c 'exit 3'"})
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, build_outcome_response("done"), "EXIT2")
    assert main(["run", "sandwich", "issue #9"]) == 2
    handoff_text = (
        "sh -c 'exit 3'\n"
        "exit 3\n"
        f"{find_run_record(project) / 'test#1.stdout'}\n"
        f"{find_run_record(project) / 'test#1.stderr'}"
    )
    assert read_project_state()["handoff"] == ["test", handoff_text]
    queue_responses(project, build_outcome_response("done"))
    assert main(["resume"]) == 0
    handoff_prompt = f"issue #9\n\nHandoff from test:\n{handoff_text}"
    assert read_spawn_prompts(project) == ["issue #9", handoff_prompt, handoff_prompt]


def test_resume_after_a_failure_completes_the_run(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "broken", {"nodes.check.command": "./fixit"})
    assert main(["run", "broken", "issue #5"]) == 2
    fixit = project / "fixit"
    fixit.write_text("#!/bin/sh\nexit 0\n")
    fixit.chmod(0o755)
    assert main(["resume"]) == 0
    assert mask_durations(capsys.readouterr().out) == (
        "check: failure\nfailure at check · spent Ns\ncheck: pass\nEND · spent Ns\n"
    )
    [run_record] = list_run_records()
    assert read_project_state() == {
        "workflow": "broken",
        "run_record": str(run_record),
        "input": "issue #5",
        "node": "END",
        "visits": {"check": 1},
        "node_runs": {"check": 2},
        "spent_time": ANY_SPENT_SECONDS,
        "spent_cost": 0,
    }
    assert not is_in_progress(project)


def test_resume_after_end_exits_with_an_error(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "loop")
    assert main(["run", "loop", "input"]) == 0
    capsys.readouterr()
    assert main(["resume"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "reached END" in captured.err


def test_resume_without_a_stopped_run_exits_with_an_error(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["resume"]) == 1
    assert "nothing to resume" in capsys.readouterr().err


def test_undelivered_handoff_is_delivered_on_resume(project: Path, fake_claude: None) -> None:
    write_workflow(project, "pair")
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(
        project, build_outcome_response("done", handoff="Split the work in two."), "EXIT2"
    )
    assert main(["run", "pair", "issue #9"]) == 2
    queue_responses(project, build_outcome_response("done"))
    assert main(["resume"]) == 0
    assert read_spawn_prompts(project) == [
        "issue #9",
        "issue #9\n\nHandoff from plan:\nSplit the work in two.",
        "issue #9\n\nHandoff from plan:\nSplit the work in two.",
    ]
    assert read_project_state()["visits"] == {"plan": 1, "build": 1}


@pytest.fixture
def target_directory(project: Path) -> Path:
    """Create a target directory next to the project dir."""
    directory = project.parent / "target"
    directory.mkdir()
    return directory


def test_directory_executes_and_stores_state_in_the_target(
    project: Path, target_directory: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project,
        "loop",
        {"nodes.check.command": "sh -c 'test -f flag && touch marker || { touch flag; exit 1; }'"},
    )
    assert main(["--directory", str(target_directory), "run", "loop", "input"]) == 0
    assert mask_durations(capsys.readouterr().out) == "check: fail\ncheck: pass\nEND · spent Ns\n"
    assert (target_directory / "marker").exists()
    assert not (project / "marker").exists()
    assert read_project_state(target_directory)["node"] == "END"
    assert not (project / STATE_FILE).exists()
    assert not is_in_progress(target_directory)


def test_directory_agents_resolve_from_invocation_and_run_in_the_target(
    project: Path, target_directory: Path, fake_claude: None
) -> None:
    write_workflow(project, "agents")
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(target_directory, build_outcome_response("done"))
    assert main(["--directory", str(target_directory), "run", "agents", "input"]) == 0
    [argv] = read_spawn_argv(target_directory)
    assert "You are the planner." in find_flag_value(argv, "--agents")


def test_directory_takes_the_workflow_the_agent_definition_and_the_script_from_the_target_level(
    project: Path,
    home: Path,
    target_directory: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    levels: list[tuple[str, Path, dict[str, object] | None]] = [
        ("target", target_directory, None),
        ("invocation", project, {"defaults.model": "sonnet"}),
        ("home", home, {"defaults.model": "haiku"}),
    ]
    for level, base_directory, overrides in levels:
        write_workflow(base_directory, "agent_then_script", overrides, workflow_name="demo")
        write_agent(base_directory, "planner", f"You are the planner of the {level} level.")
        write_script(
            base_directory,
            "report.py",
            f"#!/usr/bin/env python3\nprint('report of the {level} level')\n",
        )
    queue_responses(target_directory, build_outcome_response("done"))
    assert main(["--directory", str(target_directory), "run", "demo", "input"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "plan: done\nreport: pass\nEND · spent Ns\n"
    assert captured.err == ""
    [argv] = read_spawn_argv(target_directory)
    assert find_flag_value(argv, "--model") == "opus"
    assert json.loads(find_flag_value(argv, "--agents")) == {
        "planner": {"description": "planner", "prompt": "You are the planner of the target level."}
    }
    assert (
        read_node_run_file("report#1", "stdout", target_directory) == "report of the target level\n"
    )
    [run_record] = list_run_records()
    assert read_project_state(target_directory) == {
        "workflow": "demo",
        "run_record": str(run_record),
        "input": "input",
        "node": "END",
        "visits": {"plan": 1, "report": 1},
        "node_runs": {"plan": 1, "report": 1},
        "spent_time": ANY_SPENT_SECONDS,
        "spent_cost": 0,
    }


def test_status_viz_and_resume_resolve_from_the_target_level_in_another_directory(
    project: Path,
    target_directory: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    write_workflow(target_directory, "gated_agents", workflow_name="demo")
    queue_responses(
        target_directory, build_outcome_response("done"), build_outcome_response("done")
    )
    outside = project.parent / "outside"
    outside.mkdir()
    monkeypatch.chdir(outside)
    assert main(["--directory", str(target_directory), "run", "demo", "input"]) == 4
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == (
        "plan: done\napprove: parked\nparked at approve: Ship the plan? · spent Ns\n"
        "No review material.\n"
    )
    assert captured.err == ""
    assert main(["--directory", str(target_directory), "status"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == (
        "parked at approve: Ship the plan? · spent Ns\nNo review material.\nspent time: N s\n"
    )
    assert captured.err == ""
    assert main(["--directory", str(target_directory), "viz", "--mermaid", "demo"]) == 0
    captured = capsys.readouterr()
    assert captured.out == (
        "flowchart TD\n"
        "    plan([plan])\n"
        "    plan -->|done| approve\n"
        "    plan -->|LIMIT| approve\n"
        "    approve{{approve}}\n"
        "    approve -->|accept| build\n"
        "    approve -->|reject| plan\n"
        "    build -->|done| END\n"
        "    build -->|rework| plan\n"
    )
    assert captured.err == ""
    assert main(["--directory", str(target_directory), "resume", "--decision", "accept"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "approve: accept\nbuild: done\nEND · spent Ns\n"
    assert captured.err == ""
    [run_record] = list_run_records()
    assert read_project_state(target_directory) == {
        "workflow": "demo",
        "run_record": str(run_record),
        "input": "input",
        "node": "END",
        "visits": {"plan": 1},
        "node_runs": {"plan": 1, "build": 1},
        "spent_time": ANY_SPENT_SECONDS,
        "spent_cost": 0,
    }


def test_directory_resume_reads_target_state_and_invocation_workflow(
    project: Path, target_directory: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "broken", {"nodes.check.command": "./fixit"})
    assert main(["--directory", str(target_directory), "run", "broken", "input"]) == 2
    fixit = target_directory / "fixit"
    fixit.write_text("#!/bin/sh\nexit 0\n")
    fixit.chmod(0o755)
    capsys.readouterr()
    assert main(["--directory", str(target_directory), "resume"]) == 0
    assert mask_durations(capsys.readouterr().out) == "check: pass\nEND · spent Ns\n"
    assert read_project_state(target_directory)["node"] == "END"


def test_unknown_workflow_returns_one(project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["run", "ghost", "input"]) == 1
    assert "workflow 'ghost' not found" in capsys.readouterr().err


@pytest.mark.parametrize("command", ["status", "resume"])
def test_a_malformed_run_state_exits_with_an_error(
    project: Path, capsys: pytest.CaptureFixture[str], command: str
) -> None:
    STATE_FILE.parent.mkdir(parents=True)
    STATE_FILE.write_text("")
    assert main([command]) == 1
    assert capsys.readouterr() == ("", EMPTY_STATE_ERROR)


@pytest.mark.parametrize(
    "arguments",
    [["status"], ["show-journal"], ["resume"], ["run", "loop", "issue #5"]],
    ids=["status", "show-journal", "resume", "run"],
)
def test_a_state_without_a_run_record_is_a_malformed_run_state(
    project: Path, capsys: pytest.CaptureFixture[str], arguments: list[str]
) -> None:
    write_workflow(project, "loop")
    write_state(project, workflow="loop", node="check")
    entries_before = read_run_state_and_run_records_bytes()
    assert main(arguments) == 1
    assert capsys.readouterr() == (
        "",
        "malformed run state at .workgraph/run-state/state.json:"
        ' expected a JSON object with string "workflow", "node", and "run_record"\n',
    )
    assert read_run_state_and_run_records_bytes() == entries_before


def test_status_without_a_run_exits_with_an_error(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["status"]) == 1
    assert capsys.readouterr().err == "no run in .\n"


@pytest.mark.parametrize(
    ("events", "expected_line"),
    [
        pytest.param(
            [
                {"event": "start", "ago": 60, "node": "verify#1", "kind": "map"},
                {"event": "start", "ago": 7, "node": "lint#1", "kind": "command", "map": "verify"},
            ],
            "running verify/lint#1 7s… · spent 1m05s\n",
            id="ends-on-start",
        ),
        pytest.param(
            [
                {"event": "start", "ago": 60, "node": "verify#1", "kind": "map"},
                {"event": "start", "ago": 60, "node": "lint#1", "kind": "command", "map": "verify"},
                {"event": "start", "ago": 50, "node": "test#1", "kind": "command", "map": "verify"},
                {"event": "end", "ago": 2, "node": "lint#1", "map": "verify"},
            ],
            "running verify/test#1 50s… · spent 1m05s\n",
            id="ends-on-a-fanned-out-end",
        ),
        pytest.param(
            [
                {"event": "start", "ago": 20, "node": "verify#1", "kind": "map"},
                {"event": "end", "ago": 10, "node": "verify#1"},
                {"event": "limit", "ago": 10, "node": "verify", "target": "END"},
            ],
            "running verify#1 20s… · spent 1m05s\n",
            id="ends-on-limit",
        ),
        pytest.param(
            [
                {"event": "start", "ago": 20, "node": "verify#1", "kind": "map"},
                {"event": "end", "ago": 10, "node": "verify#1"},
                {
                    "event": "stop",
                    "ago": 10,
                    "reason": "failure",
                    "node": "verify",
                    "spent_time": 65,
                    "spent_cost": 0,
                    "message": "verify failed",
                },
                {"event": "resume", "ago": 3},
            ],
            "running verify 3s… · spent 1m05s\n",
            id="ends-on-resume",
        ),
    ],
)
def test_status_reports_the_run_in_progress_from_the_last_start(
    project: Path,
    frozen_clock: None,
    capsys: pytest.CaptureFixture[str],
    events: list[dict[str, Any]],
    expected_line: str,
    hold_run_lock: RunLockHolder,
) -> None:
    # Each event's `ago` is its age in seconds, resolved against the frozen clock.
    run_event = {"event": "run", "ago": 60, "workflow": "fan", "input": "i", "start": "verify"}
    events = [run_event, *events]
    for event in events:
        event["time"] = (FROZEN_NOW - timedelta(seconds=event.pop("ago"))).isoformat(
            timespec="seconds"
        )
    write_record(project, events, {"verify"})
    write_state(project, workflow="fan", input="i", node="verify", spent_time=65)
    with (find_run_record() / "journal.jsonl").open("a") as journal_file:
        journal_file.write('{"event": "sta')
    hold_run_lock(project)
    assert main(["status"]) == 0
    assert capsys.readouterr().out == expected_line


def test_status_reports_a_run_that_reached_end(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "loop")
    assert main(["run", "loop", "input"]) == 0
    capsys.readouterr()
    assert main(["status"]) == 0
    assert mask_durations(capsys.readouterr().out) == "END · spent Ns\n"


@pytest.mark.parametrize(
    ("name", "overrides", "expected_line"),
    [
        (
            "broken",
            None,
            "failure at check · spent Ns\nnode 'check': spawn failure:"
            " [Errno 2] No such file or directory: 'workgraph-no-such-cmd'\nspent time: N s\n",
        ),
        (
            "spin",
            {"nodes.spin.transitions.LIMIT": None},
            "escalation at spin · spent Ns\nnode 'spin' reached its visit limit of 2"
            " and has no LIMIT transition\nspent time: N s\n",
        ),
        (
            "gated",
            None,
            "parked at approve: Ship it? · spent Ns\nNo review material.\nspent time: N s\n",
        ),
    ],
)
def test_status_reports_the_stop_reason(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    name: str,
    overrides: dict[str, object] | None,
    expected_line: str,
) -> None:
    write_workflow(project, name, overrides)
    main(["run", name, "input"])
    capsys.readouterr()
    assert main(["status"]) == 0
    assert mask_durations(capsys.readouterr().out) == expected_line


def test_status_shows_the_review_material_of_a_parked_run(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "gated_agents")
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, build_outcome_response("done", handoff="Split the work in two."))
    assert main(["run", "gated_agents", "issue #9"]) == 4
    capsys.readouterr()
    assert main(["status"]) == 0
    assert mask_durations(capsys.readouterr().out) == (
        "parked at approve: Ship the plan? · spent Ns\n"
        "Review material from plan:\nSplit the work in two.\nspent time: N s\n"
    )


def test_status_reports_an_interrupted_run(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # No held lock and no stop event: the process died between events.
    write_workflow(project, "loop")
    LOCK_FILE.touch()
    run_record = create_run_record()
    STATE_FILE.parent.mkdir()
    STATE_FILE.write_text(
        json.dumps(
            {
                "workflow": "loop",
                "input": "i",
                "node": "check",
                "spent_time": 3725,
                "spent_cost": 0.5,
                "run_record": str(run_record),
            }
        )
    )
    (run_record / "journal.jsonl").write_text(
        '{"event": "run", "time": "2026-08-30T10:00:00+00:00", "start": "check"}\n'
    )
    assert main(["status"]) == 0
    assert capsys.readouterr().out == (
        "interrupted at check · spent 1h02m · $0.50\nspent time: 3725 s\n"
    )


def test_status_reports_an_interrupted_run_without_a_journal(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "loop")
    run_record = create_run_record()
    STATE_FILE.parent.mkdir()
    STATE_FILE.write_text(
        json.dumps(
            {"workflow": "loop", "input": "i", "node": "check", "run_record": str(run_record)}
        )
    )
    assert main(["status"]) == 0
    assert capsys.readouterr().out == "interrupted at check · spent 0s\nspent time: 0 s\n"


def test_interrupt_ends_on_the_interrupted_line(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "minimal", {"nodes.check.command": "sh -c 'kill -INT $PPID; sleep 10'"})
    assert main(["run", "minimal", "input"]) == 130
    assert mask_durations(capsys.readouterr().out) == "interrupted at check · spent Ns\n"
    assert not is_in_progress(project)


def test_sigterm_interrupts_the_run_and_releases_the_lock(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project, "minimal", {"nodes.check.command": "sh -c 'kill -TERM $PPID; sleep 10'"}
    )
    assert main(["run", "minimal", "input"]) == 130
    assert mask_durations(capsys.readouterr().out) == "interrupted at check · spent Ns\n"
    assert not is_in_progress(project)


def run_until_the_node_run_interrupts_itself_after_a_second(project: Path) -> None:
    write_workflow(
        project,
        "minimal",
        {"nodes.check.command": "sh -c 'sleep 1; kill -INT $PPID; sleep 60'"},
    )
    assert main(["run", "minimal", "input"]) == 130


def test_a_handled_interrupt_records_a_stop_that_adds_the_cut_node_run_to_the_spent_time(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run_until_the_node_run_interrupts_itself_after_a_second(project)
    assert re.fullmatch(r"interrupted at check · spent [1-9]\d*s\n", capsys.readouterr().out)
    [run_record] = list_run_records()
    assert read_project_state() == {
        "workflow": "minimal",
        "run_record": str(run_record),
        "input": "input",
        "node": "check",
        "visits": {"check": 1},
        "node_runs": {"check": 1},
        "spent_time": AtLeastSeconds(1),
        "spent_cost": 0,
        "stopped": "interrupted",
    }
    stop_event = read_project_journal()[-1]
    assert stop_event["spent_time"] == read_project_state()["spent_time"]
    del stop_event["time"]
    assert stop_event == {
        "event": "stop",
        "reason": "interrupted",
        "node": "check",
        "spent_time": AtLeastSeconds(1),
        "spent_cost": 0,
        "message": "node 'check': interrupted",
    }
    assert not is_in_progress(project)


def test_show_journal_ends_on_the_stop_line_the_run_printed_for_an_interrupt(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run_until_the_node_run_interrupts_itself_after_a_second(project)
    [printed_stop_line] = capsys.readouterr().out.splitlines()
    assert main(["show-journal"]) == 0
    last_line = capsys.readouterr().out.splitlines()[-1]
    time_column, _, stop_line = last_line.partition("  ")
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d", time_column)
    assert stop_line == printed_stop_line


def test_status_reports_a_handled_interrupt_with_the_spent_time(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run_until_the_node_run_interrupts_itself_after_a_second(project)
    capsys.readouterr()
    assert main(["status"]) == 0
    assert re.fullmatch(
        r"interrupted at check · spent [1-9]\d*s\nspent time: [1-9]\d* s\n",
        capsys.readouterr().out,
    )


def test_show_journal_ends_a_handled_interrupt_on_the_first_line_of_status(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run_until_the_node_run_interrupts_itself_after_a_second(project)
    capsys.readouterr()
    assert main(["status"]) == 0
    status_line = capsys.readouterr().out.splitlines()[0]
    assert main(["show-journal"]) == 0
    last_line = capsys.readouterr().out.splitlines()[-1]
    assert re.fullmatch(
        rf"\d{{4}}-\d\d-\d\dT\d\d:\d\d:\d\d\+02:00  {re.escape(status_line)}", last_line
    )


def test_status_reports_the_first_node_run_of_a_run_in_progress(
    project: Path,
) -> None:
    write_workflow(project, "minimal", {"nodes.check.command": "workgraph status"})
    assert main(["run", "minimal", "input"]) == 0
    stdout = read_node_run_file("check#1", "stdout")
    assert mask_durations(stdout) == "running check#1 Ns… · spent Ns\n"


def test_status_reports_a_run_in_progress_before_its_first_node_run(
    project: Path, capsys: pytest.CaptureFixture[str], hold_run_lock: RunLockHolder
) -> None:
    run_record = create_run_record()
    STATE_FILE.parent.mkdir(parents=True)
    STATE_FILE.write_text(
        json.dumps(
            {"workflow": "loop", "input": "i", "node": "check", "run_record": str(run_record)}
        )
    )
    started = (datetime.now(UTC) - timedelta(seconds=3)).isoformat(timespec="seconds")
    (run_record / "journal.jsonl").write_text(
        json.dumps({"event": "run", "time": started, "start": "check"}) + "\n"
    )
    hold_run_lock(project)
    assert main(["status"]) == 0
    assert mask_durations(capsys.readouterr().out) == "running check Ns… · spent Ns\n"


def test_status_after_a_resume_drops_the_previous_stop(project: Path) -> None:
    write_workflow(project, "gated_probe")
    assert main(["run", "gated_probe", "input"]) == 4
    assert main(["resume", "--decision", "reject", "--feedback", "no"]) == 0
    stdout = read_node_run_file("probe#1", "stdout")
    assert mask_durations(stdout) == "running probe#1 Ns… · spent Ns\n"


def test_status_reads_the_stop_from_the_journal(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # A stop in the state without a stop event in the journal is an interruption.
    write_workflow(project, "loop")
    run_record = create_run_record()
    STATE_FILE.parent.mkdir()
    state = {
        "workflow": "loop",
        "input": "i",
        "node": "check",
        "stopped": "failure",
        "run_record": str(run_record),
    }
    STATE_FILE.write_text(json.dumps(state))
    (run_record / "journal.jsonl").write_text(
        '{"event": "run", "time": "2026-08-30T10:00:00+00:00", "start": "check"}\n'
    )
    assert main(["status"]) == 0
    assert capsys.readouterr().out == "interrupted at check · spent 0s\nspent time: 0 s\n"


def test_status_needs_no_workflow_for_a_run_at_end(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "loop")
    assert main(["run", "loop", "input"]) == 0
    (project / ".workgraph" / "workflows" / "loop.toml").unlink()
    capsys.readouterr()
    assert main(["status"]) == 0
    assert mask_durations(capsys.readouterr().out) == "END · spent Ns\n"


def test_status_honors_the_directory_flag(
    project: Path, target_directory: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "gated")
    assert main(["--directory", str(target_directory), "run", "gated", "input"]) == 4
    capsys.readouterr()
    assert main(["status"]) == 1
    assert main(["--directory", str(target_directory), "status"]) == 0
    assert capsys.readouterr().out.startswith("parked at approve: Ship it?")


def test_stop_line_is_styled_on_a_terminal(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    write_workflow(project, "loop")
    assert main(["run", "loop", "input"]) == 0
    capsys.readouterr()
    monkeypatch.setenv("FORCE_COLOR", "1")
    assert main(["status"]) == 0
    assert capsys.readouterr().out.startswith("\x1b[32mEND\x1b[0m")


def test_no_color_prints_the_stop_line_plain_on_a_terminal(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    write_workflow(project, "loop")
    assert main(["run", "loop", "input"]) == 0
    capsys.readouterr()
    monkeypatch.setenv("FORCE_COLOR", "1")
    monkeypatch.setenv("NO_COLOR", "1")
    assert main(["status"]) == 0
    assert mask_durations(capsys.readouterr().out) == "END · spent Ns\n"


@pytest.mark.parametrize(
    ("name", "overrides", "exit_code", "expected_output"),
    [
        ("broken", None, 2, "check: failure\nfailure at check · spent Ns\n"),
        (
            "spin",
            {"nodes.spin.transitions.LIMIT": None},
            3,
            "spin: pass\nspin: pass\nescalation at spin · spent Ns\n",
        ),
        (
            "gated",
            None,
            4,
            "check: pass\napprove: parked\nparked at approve: Ship it? · spent Ns\n"
            "No review material.\n",
        ),
        ("soft", None, 5, "wait: pass\nwait: budget\nbudget at wait · spent Ns\n"),
    ],
)
def test_every_stop_ends_on_the_stop_line(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    name: str,
    overrides: dict[str, object] | None,
    exit_code: int,
    expected_output: str,
) -> None:
    write_workflow(project, name, overrides)
    assert main(["run", name, "input"]) == exit_code
    assert mask_durations(capsys.readouterr().out) == expected_output


def test_codex_run_delivers_the_input_and_the_handoff(
    project: Path, fake_codex: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "pair", {"defaults.harness": "codex"})
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(
        project,
        build_codex_response("done", handoff="Split the work in two."),
        build_codex_response("rework"),
        build_codex_response("done"),
        build_codex_response("done"),
    )
    assert main(["run", "pair", "issue #9"]) == 0
    assert (
        mask_durations(capsys.readouterr().out)
        == "plan: done\nbuild: rework\nplan: done\nbuild: done\nEND · spent Ns\n"
    )
    assert read_spawn_prompts(project, "codex") == [
        "issue #9",
        "issue #9\n\nHandoff from plan:\nSplit the work in two.",
        "issue #9",
        "issue #9",
    ]
    assert "handoff" not in read_project_state()


def test_the_lock_is_released_when_the_run_process_dies_while_its_node_process_runs(
    project: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    write_workflow(project, "minimal")
    write_workflow(
        project,
        "minimal",
        {"nodes.check.command": "sh -c 'echo $$ > node.pid; exec sleep 10'"},
        workflow_name="hang",
    )
    monkeypatch.setattr(run, "_LOCK_RETRY_TIMEOUT_SECONDS", 0)
    node_pid_file = project / "node.pid"
    node_pid = None
    run_process = subprocess.Popen(
        [str(Path(sys.executable).with_name("workgraph")), "run", "hang", "input"],
        cwd=project,
        stdout=subprocess.DEVNULL,
    )
    try:
        while not (node_pid_file.exists() and node_pid_file.read_text().endswith("\n")):
            time.sleep(0.01)
        node_pid = int(node_pid_file.read_text())
        assert is_in_progress(project)
        assert main(["run", "minimal", "input"]) == 1
        assert capsys.readouterr().err == "a run is already in progress in .\n"
        run_process.kill()
        run_process.wait()
        os.killpg(node_pid, 0)
        assert not is_in_progress(project)
        assert main(["run", "--discard", "minimal", "input"]) == 0
    finally:
        run_process.kill()
        run_process.wait()
        if node_pid is not None:
            os.killpg(node_pid, signal.SIGKILL)

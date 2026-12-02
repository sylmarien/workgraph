"""Tests for a run across CLI calls: a malformed run state, the target level, a handled interrupt,
and the lock of a killed run process."""

import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.helpers import (
    ANY_SPENT_SECONDS,
    build_outcome_response,
    list_run_records,
    mask_durations,
    queue_responses,
    read_project_state,
    read_run_state_and_run_records_bytes,
    write_state,
    write_workflow,
)
from workgraph import run
from workgraph.cli import main
from workgraph.run import (
    is_in_progress,
)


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


def run_until_the_node_run_interrupts_itself_after_a_second(project: Path) -> None:
    write_workflow(
        project,
        "minimal",
        {"nodes.check.command": "sh -c 'sleep 1; kill -INT $PPID; sleep 60'"},
    )
    assert main(["run", "minimal", "input"]) == 130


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

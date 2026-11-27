"""Tests of script nodes: command nodes that run a script from the definition directories."""

import json
import shlex
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.helpers import (
    FIXTURES_DIR,
    build_outcome_response,
    find_event,
    find_run_record,
    mask_durations,
    queue_agent_responses,
    write_script,
    write_workflow,
)
from workgraph.cli import main
from workgraph.run import RUN_STATE_DIR

RECORD_SCRIPT_TEXT = (FIXTURES_DIR / "scripts" / "record_script_run.py").read_text()


LOOP_OUTPUT = ["check: fail", "check: pass", "END · spent Ns"]


def set_up_script_loop(project: Path) -> Path:
    """Write the loop workflow with a script node that fails on its first run; return the script."""
    write_workflow(
        project,
        "loop",
        {"nodes.check": {"script": "record", "transitions": {"pass": "END", "fail": "check"}}},
    )
    write_script(project, "record", RECORD_SCRIPT_TEXT)
    return project / ".workgraph" / "scripts" / "record.py"


def read_script_run(directory: Path) -> dict[str, Any]:
    """Return what the script recorded in the directory."""
    return json.loads((directory / "script-run.json").read_text())  # type: ignore[no-any-return]


def test_a_node_with_a_command_and_a_script_refuses_the_run(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project,
        "minimal",
        {
            "nodes.check": {
                "command": "true",
                "script": "record",
                "transitions": {"pass": "END", "fail": "END"},
            }
        },
    )
    assert main(["run", "minimal", "input"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        "minimal: node 'check': 'script': a node cannot declare both 'command' and 'script'\n"
    )
    assert not RUN_STATE_DIR.exists()


def test_a_script_node_runs_the_resolved_file_with_the_interpreter_of_workgraph(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    script_path = set_up_script_loop(project)
    assert main(["run", "loop", "input"]) == 0
    assert mask_durations(capsys.readouterr().out).splitlines() == LOOP_OUTPUT
    script_run = read_script_run(project)
    assert script_run["argv"] == [str(script_path)]
    assert Path(script_run["executable"]).samefile(sys.executable)


def test_a_script_resolves_from_the_invocation_directory_and_runs_in_the_target_directory(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    script_path = set_up_script_loop(project)
    (project / "target").mkdir()
    assert main(["--directory", "target", "run", "loop", "input"]) == 0
    assert mask_durations(capsys.readouterr().out).splitlines() == LOOP_OUTPUT
    assert not (project / "script-run.json").exists()
    assert read_script_run(project / "target")["argv"] == [str(script_path)]


def test_a_script_node_finds_the_slots_and_the_handoff_in_files(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project,
        "store",
        {
            "nodes.check": {
                "script": "record",
                "read": ["brief"],
                "transitions": {"pass": "END", "fail": "END"},
            }
        },
    )
    write_script(project, "record", RECORD_SCRIPT_TEXT)
    queue_agent_responses(project, "designer", build_outcome_response("done", "Brief."))
    queue_agent_responses(project, "planner", build_outcome_response("done"))
    queue_agent_responses(project, "builder", build_outcome_response("done", "Built."))
    assert main(["run", "store", "issue #9"]) == 0
    assert mask_durations(capsys.readouterr().out).splitlines() == [
        "design: done",
        "plan: done",
        "build: done",
        "check: fail",
        "END · spent Ns",
    ]
    script_run = read_script_run(project)
    assert script_run["store"] == {"brief": "Brief."}
    assert script_run["handoff"] == "Built."


def test_a_failed_script_delivers_the_command_handoff_to_its_fail_target(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    script_path = set_up_script_loop(project)
    assert main(["run", "loop", "input"]) == 0
    assert mask_durations(capsys.readouterr().out).splitlines() == LOOP_OUTPUT
    assert find_event(project, "check#2", "start")["handoff"] == {
        "source": "check",
        "text": (
            f"{shlex.join([sys.executable, str(script_path)])}\n"
            "exit 1\n"
            f"{find_run_record(project) / 'check#1.stdout'}\n"
            f"{find_run_record(project) / 'check#1.stderr'}"
        ),
    }


def test_a_script_deleted_after_the_load_fails_the_node_run(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project,
        "loop",
        {"nodes.check": {"script": "vanish", "transitions": {"pass": "check", "fail": "END"}}},
    )
    write_script(
        project,
        "vanish",
        "from pathlib import Path\n\nPath(__file__).unlink()\n",
    )
    assert main(["run", "loop", "input"]) == 0
    assert mask_durations(capsys.readouterr().out).splitlines() == [
        "check: pass",
        "check: fail",
        "END · spent Ns",
    ]


def test_the_start_event_of_a_script_node_run_records_the_script(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    script_path = set_up_script_loop(project)
    assert main(["run", "loop", "input"]) == 0
    assert mask_durations(capsys.readouterr().out).splitlines() == LOOP_OUTPUT
    start_event = find_event(project, "check#1", "start")
    del start_event["time"]
    assert start_event == {
        "event": "start",
        "node": "check#1",
        "kind": "command",
        "handoff": None,
        "script": str(script_path),
    }

"""Tests of script nodes: command nodes that run a script from the definition directories."""

import json
import shlex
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

RECORD_SCRIPT_TEXT = (FIXTURES_DIR / "scripts" / "record_script_run.py").read_text()


LOOP_OUTPUT = ["check: fail", "check: pass", "END · spent Ns"]


# A shell script that fails on its first run and records its argv and stdin in script-run.txt on
# its second run.
CHECK_SHELL_SCRIPT_TEXT = """#!/bin/sh
if [ ! -f flag ]; then
    touch flag
    exit 1
fi
{
    echo "$0"
    echo "$#"
    if read -r input_line; then
        echo "stdin: $input_line"
    else
        echo "stdin: end of file"
    fi
} > script-run.txt
"""


def set_up_script_loop(
    project: Path, script_name: str = "record.py", script_text: str = RECORD_SCRIPT_TEXT
) -> Path:
    """Write the loop workflow with a script node that fails on its first run; return the script."""
    write_workflow(
        project,
        "loop",
        {"nodes.check": {"script": script_name, "transitions": {"pass": "END", "fail": "check"}}},
    )
    write_script(project, script_name, script_text)
    return project / ".workgraph" / "scripts" / script_name


def read_script_run(directory: Path) -> dict[str, Any]:
    """Return what the script recorded in the directory."""
    return json.loads((directory / "script-run.json").read_text())  # type: ignore[no-any-return]


def test_a_shell_script_runs_with_its_path_as_the_whole_argv_in_the_target_directory_with_no_stdin(
    project: Path, stdin_holding_a_line: None, capsys: pytest.CaptureFixture[str]
) -> None:
    script_path = set_up_script_loop(project, "check.sh", CHECK_SHELL_SCRIPT_TEXT)
    (project / "target").mkdir()
    assert main(["--directory", "target", "run", "loop", "input"]) == 0
    assert mask_durations(capsys.readouterr().out).splitlines() == LOOP_OUTPUT
    assert (project / "target" / "script-run.txt").read_text().splitlines() == [
        str(script_path),
        "0",
        "stdin: end of file",
    ]


def test_a_python_script_runs_through_its_shebang_with_its_path_as_the_whole_argv(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    script_path = set_up_script_loop(project)
    assert main(["run", "loop", "input"]) == 0
    assert mask_durations(capsys.readouterr().out).splitlines() == LOOP_OUTPUT
    assert read_script_run(project)["argv"] == [str(script_path)]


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
                "script": "record.py",
                "read": ["brief"],
                "transitions": {"pass": "END", "fail": "END"},
            }
        },
    )
    write_script(project, "record.py", RECORD_SCRIPT_TEXT)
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
            f"{shlex.join([str(script_path)])}\n"
            "exit 1\n"
            f"{find_run_record(project) / 'check#1.stdout'}\n"
            f"{find_run_record(project) / 'check#1.stderr'}"
        ),
    }


def test_a_script_deleted_after_the_load_stops_the_run_with_a_spawn_failure(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project,
        "loop",
        {"nodes.check": {"script": "vanish.py", "transitions": {"pass": "check", "fail": "END"}}},
    )
    write_script(
        project,
        "vanish.py",
        "#!/usr/bin/env python3\nfrom pathlib import Path\n\nPath(__file__).unlink()\n",
    )
    script_path = project / ".workgraph" / "scripts" / "vanish.py"
    assert main(["run", "loop", "input"]) == 2
    captured = capsys.readouterr()
    assert mask_durations(captured.out).splitlines() == [
        "check: pass",
        "check: failure",
        "failure at check · spent Ns",
    ]
    assert captured.err == (
        f"node 'check': spawn failure: [Errno 2] No such file or directory: '{script_path}'\n"
    )


@pytest.mark.parametrize(
    ("script_text", "spawn_error"),
    [
        pytest.param(
            "#!/workgraph-no-such-interpreter\n",
            "[Errno 2] No such file or directory: '{script_path}'",
            id="missing-interpreter",
        ),
        pytest.param(
            "echo no shebang\n",
            "[Errno 8] Exec format error: '{script_path}'",
            id="no-shebang",
        ),
    ],
)
def test_a_script_that_cannot_start_stops_the_run_with_a_spawn_failure(
    project: Path, capsys: pytest.CaptureFixture[str], script_text: str, spawn_error: str
) -> None:
    write_workflow(
        project,
        "minimal",
        {"nodes.check": {"script": "check.sh", "transitions": {"pass": "END", "fail": "END"}}},
    )
    write_script(project, "check.sh", script_text)
    script_path = project / ".workgraph" / "scripts" / "check.sh"
    assert main(["run", "minimal", "input"]) == 2
    captured = capsys.readouterr()
    assert mask_durations(captured.out).splitlines() == [
        "check: failure",
        "failure at check · spent Ns",
    ]
    assert captured.err == (
        f"node 'check': spawn failure: {spawn_error.format(script_path=script_path)}\n"
    )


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

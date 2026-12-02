"""Tests for the run record: the journal, the node run output files, and the state file."""

import json
import shutil
from pathlib import Path

import pytest

from tests.helpers import (
    COMMAND_END_FIELDS,
    FIXTURES_DIR,
    PLANNER_DEFINITION,
    build_outcome_response,
    build_stop_event,
    find_run_record,
    install_script,
    queue_agent_responses,
    read_journal_events,
    read_node_run_file,
    read_project_journal,
    read_project_state,
    set_up_cost_run,
    write_agent,
    write_executable,
    write_state,
    write_workflow,
)
from workgraph.cli import main


def list_run_record_files() -> list[str]:
    """List the run record that the state names."""
    return sorted(path.name for path in find_run_record().iterdir())


def test_decisions_and_grants_are_fields_of_the_resume_event(
    project: Path, fake_claude: None
) -> None:
    write_workflow(project, "gated_fan")
    for agent_name in ("tester", "reviewer"):
        queue_agent_responses(
            project, agent_name, build_outcome_response("pass"), build_outcome_response("pass")
        )
    assert main(["run", "gated_fan", "issue #9"]) == 4
    assert main(["resume", "--decision", "reject", "--feedback", "Again."]) == 4
    events = read_journal_events()
    assert events[10:12] == [
        {"event": "resume", "decision": "reject", "feedback": "Again."},
        {
            "event": "start",
            "node": "checks#2",
            "kind": "map",
            "handoff": {
                "source": "approve",
                "text": json.dumps(
                    {"received": "lint: pass\n\ntest: pass\n\nreview: pass", "feedback": "Again."}
                ),
            },
        },
    ]
    assert events[-1] == build_stop_event("gate", "approve", question="Ship it?")
    assert {"lint#1.stdout", "lint#2.stdout"} <= set(list_run_record_files())
    assert main(["resume", "--decision", "accept"]) == 0
    assert read_journal_events()[-2:] == [
        {"event": "resume", "decision": "accept", "feedback": None},
        build_stop_event("end", "approve"),
    ]
    set_up_cost_run(project, 1.5, 0.5)
    assert main(["run", "cost", "input"]) == 5
    assert read_journal_events()[-1] == build_stop_event(
        "budget", "build", 1.5, message="node 'build': cost limit of 1 USD reached"
    )
    assert main(["resume", "--add-cost", "1"]) == 0
    assert read_journal_events()[-4] == {"event": "resume", "add_cost": 1.0}


@pytest.mark.parametrize(("time_grant", "add_time"), [("1s", 1.0), ("1d", 86400.0)])
def test_time_grants_are_fields_of_the_resume_event(
    project: Path, time_grant: str, add_time: float
) -> None:
    write_workflow(project, "soft")
    assert main(["run", "soft", "input"]) == 5
    assert read_journal_events()[-1] == build_stop_event(
        "budget", "wait", message="node 'wait': soft time limit of 0.1 s reached"
    )
    assert main(["resume", "--add-time", time_grant]) == 0
    assert read_journal_events()[4] == {"event": "resume", "add_time": add_time}


def test_failure_journals_the_end_and_resume_appends(project: Path) -> None:
    write_workflow(project, "broken", {"nodes.check.command": "./fixit"})
    assert main(["run", "broken", "input"]) == 2
    message = "node 'check': spawn failure: [Errno 2] No such file or directory: './fixit'"
    assert read_journal_events()[2:] == [
        {
            "event": "end",
            "node": "check#1",
            "failure": message,
            "target": None,
            **COMMAND_END_FIELDS,
        },
        build_stop_event("failure", "check", message=message),
    ]
    write_executable(project / "fixit", "#!/bin/sh\nexit 0\n")
    assert main(["resume"]) == 0
    assert read_journal_events()[4:] == [
        {"event": "resume"},
        {"event": "start", "node": "check#2", "kind": "command", "handoff": None},
        {
            "event": "end",
            "node": "check#2",
            "outcome": "pass",
            "target": "END",
            **COMMAND_END_FIELDS,
        },
        build_stop_event("end", "check"),
    ]
    assert {"check#1.stdout", "check#2.stdout"} <= set(list_run_record_files())


def test_show_node_reads_the_stopped_node_of_a_failed_run(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "agents")
    write_agent(project, "planner", PLANNER_DEFINITION)
    install_script(FIXTURES_DIR / "scripts" / "claude_failing.sh", project / "bin" / "claude")
    assert main(["run", "agents", "input"]) == 2
    capsys.readouterr()
    assert main(["show-node", "plan"]) == 0
    output = capsys.readouterr().out
    assert "\n── stderr ──\nboom\n" in output
    assert "\n── outcome ──\nfailure: node 'plan': " in output


@pytest.mark.parametrize(
    "command",
    [
        ["show-node", "check"],
        ["show-node", "--follow", "check"],
        ["show-journal"],
        ["show-journal", "--follow"],
        ["show-journal", "--graph"],
    ],
)
def test_a_record_without_the_start_node_is_refused_by_the_show_commands_but_resumes(
    project: Path, capsys: pytest.CaptureFixture[str], command: list[str]
) -> None:
    write_workflow(project, "gated")
    assert main(["run", "gated", "input"]) == 4
    journal_events = read_project_journal()
    del journal_events[0]["start"]
    (find_run_record() / "journal.jsonl").write_text(
        "".join(json.dumps(event) + "\n" for event in journal_events)
    )
    capsys.readouterr()
    assert main(command) == 1
    assert capsys.readouterr() == ("", "the run record in . predates the current format\n")
    assert main(["resume", "--decision", "accept"]) == 0


def test_the_show_commands_need_no_workflow_file(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "loop")
    assert main(["run", "loop", "input"]) == 0
    commands = [["show-node", "check#1"], ["show-journal"], ["show-journal", "--graph"]]
    outputs = []
    for command in commands:
        capsys.readouterr()
        assert main(command) == 0
        outputs.append(capsys.readouterr().out)
    (project / ".workgraph" / "workflows" / "loop.toml").unlink()
    for command, output in zip(commands, outputs, strict=True):
        assert main(command) == 0
        assert capsys.readouterr().out == output


@pytest.mark.parametrize(
    "command",
    [
        ["status"],
        ["show-node", "check"],
        ["show-journal"],
        ["show-journal", "--with-nodes"],
        ["show-journal", "--graph"],
        ["show-node", "check", "--follow"],
        ["show-journal", "--follow"],
    ],
    ids=[
        "status",
        "show-node",
        "show-journal",
        "show-journal-with-nodes",
        "show-journal-graph",
        "show-node-follow",
        "show-journal-follow",
    ],
)
def test_the_observe_commands_print_the_same_output_after_the_run_record_moves(
    project: Path,
    tmp_path: Path,
    frozen_clock: None,
    capsys: pytest.CaptureFixture[str],
    command: list[str],
) -> None:
    write_workflow(project, "gated", {"nodes.check.command": "sh -c 'echo out; echo err >&2'"})
    assert main(["run", "gated", "input"]) == 4
    capsys.readouterr()
    assert main(command) == 0
    output_before_move = capsys.readouterr()
    assert output_before_move.out != ""
    run_record = find_run_record()
    moved_run_record = tmp_path / "moved" / run_record.name
    moved_run_record.parent.mkdir()
    shutil.move(run_record, moved_run_record)
    write_state(project, **{**read_project_state(), "run_record": str(moved_run_record)})
    assert main(command) == 0
    assert capsys.readouterr() == output_before_move


def test_resume_after_an_interruption_starts_the_next_node_run(project: Path) -> None:
    write_workflow(
        project, "minimal", {"nodes.check.command": "sh -c 'echo first; kill -INT $PPID; sleep 10'"}
    )
    assert main(["run", "minimal", "input"]) == 130
    write_workflow(project, "minimal", {"nodes.check.command": "echo second"})
    assert main(["resume"]) == 0
    start_events = [event for event in read_journal_events() if event["event"] == "start"]
    assert [event["node"] for event in start_events] == ["check#1", "check#2"]
    assert read_node_run_file("check#1", "stdout") == "first\n"
    assert read_node_run_file("check#2", "stdout") == "second\n"
    assert read_project_state()["visits"] == {"check": 1}


def test_resume_after_an_interruption_in_a_fan_out_starts_the_next_node_runs(
    project: Path,
) -> None:
    write_workflow(
        project, "fan_of_one", {"nodes.lint.command": "sh -c 'kill -INT $PPID; sleep 0.3'"}
    )
    assert main(["run", "fan_of_one", "input"]) == 130
    write_workflow(project, "fan_of_one")
    assert main(["resume"]) == 0
    start_events = [event for event in read_journal_events() if event["event"] == "start"]
    assert [event["node"] for event in start_events] == ["checks#1", "lint#1", "checks#2", "lint#2"]

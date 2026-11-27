"""Tests for the run record: the journal, the node run output files, and the state file."""

import json
import os
import re
import shutil
from pathlib import Path

import pytest

from tests.helpers import (
    ANY_SPENT_SECONDS,
    EMPTY_STATE_ERROR,
    FALLBACK_RESPONSES,
    FIXTURES_DIR,
    PLANNER_DEFINITION,
    add_origin,
    build_codex_response,
    build_outcome_response,
    find_event,
    find_flag_value,
    find_run_record,
    init_repository,
    install_script,
    list_run_records,
    mask_durations,
    queue_agent_responses,
    queue_responses,
    read_directory_bytes,
    read_node_run_file,
    read_project_journal,
    read_project_state,
    read_repository_head,
    read_run_state_and_run_records_bytes,
    read_spawn_argv,
    read_spawn_prompts,
    set_up_cost_run,
    write_agent,
    write_rework_project,
    write_state,
    write_user_configuration,
    write_workflow,
)
from workgraph.cli import main
from workgraph.run import RUN_STATE_DIR

INTERRUPTING_COMMAND = "sh -c 'kill -INT $PPID; sleep 10'"
AGENT_START_FIELDS = {"kind": "agent", "harness": "claude"}
STOPPED_RUN_ERROR = "a run is stopped at {node}; resume it, or pass --discard to start a new run\n"
TIME_PATTERN = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00")
COMMAND_END_FIELDS = {
    "handoff": None,
    "map": None,
    "cost": 0,
    "spent_time": ANY_SPENT_SECONDS,
    "spent_cost": 0,
}


def build_stop_event(
    reason: str, node: str, spent_cost: float = 0, **fields: object
) -> dict[str, object]:
    """Build the stop event a run writes: the spent time is any number of seconds."""
    return {
        "event": "stop",
        "reason": reason,
        "node": node,
        "spent_time": ANY_SPENT_SECONDS,
        "spent_cost": spent_cost,
        **fields,
    }


def read_journal_events(directory: Path = Path()) -> list[dict[str, object]]:
    """Read the journal events of the directory; check and drop each time stamp."""
    events = read_project_journal(directory)
    for event in events:
        assert TIME_PATTERN.fullmatch(str(event.pop("time")))
    return events


def list_run_record_files() -> list[str]:
    """List the run record that the state names."""
    return sorted(path.name for path in find_run_record().iterdir())


def list_run_state_files() -> list[str]:
    """List the run state directory."""
    return sorted(path.name for path in RUN_STATE_DIR.iterdir())


def test_run_journals_every_node_run_and_the_stop(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "loop")
    assert main(["run", "loop", "issue #5"]) == 0
    assert mask_durations(capsys.readouterr().out) == "check: fail\ncheck: pass\nEND · spent Ns\n"
    run_record = find_run_record()
    handoff_text = (
        "sh -c 'test -f flag || { touch flag; exit 1; }'\n"
        "exit 1\n"
        f"{run_record / 'check#1.stdout'}\n"
        f"{run_record / 'check#1.stderr'}"
    )
    assert read_journal_events() == [
        {
            "event": "run",
            "workflow": "loop",
            "input": "issue #5",
            "start": "check",
            "directory": str(project),
        },
        {"event": "start", "node": "check#1", "kind": "command", "handoff": None},
        {
            "event": "end",
            "node": "check#1",
            "outcome": "fail",
            "target": "check",
            **{**COMMAND_END_FIELDS, "handoff": handoff_text},
        },
        {
            "event": "start",
            "node": "check#2",
            "kind": "command",
            "handoff": {"source": "check", "text": handoff_text},
        },
        {
            "event": "end",
            "node": "check#2",
            "outcome": "pass",
            "target": "END",
            **COMMAND_END_FIELDS,
        },
        build_stop_event("end", "check"),
    ]
    assert read_project_state()["node_runs"] == {"check": 2}


@pytest.mark.parametrize(
    ("workflow", "overrides", "exit_code", "reason", "spent_cost"),
    [
        ("loop", None, 0, "end", 0),
        ("gated", None, 4, "gate", 0),
        ("broken", None, 2, "failure", 0),
        ("spin", {"nodes.spin.transitions.LIMIT": None}, 3, "escalation", 0),
        ("soft", None, 5, "budget", 0),
        ("cost", None, 5, "budget", 1.5),
    ],
)
def test_a_stop_event_carries_the_spent_amounts_and_the_message_the_run_state_holds(
    project: Path,
    fake_claude: None,
    workflow: str,
    overrides: dict[str, object] | None,
    exit_code: int,
    reason: str,
    spent_cost: float,
) -> None:
    write_workflow(project, workflow, overrides)
    if workflow == "cost":
        queue_responses(
            project, build_outcome_response("done", None, 1.5), build_outcome_response("done")
        )
    assert main(["run", workflow, "input"]) == exit_code
    stop_event = read_project_journal()[-1]
    state = read_project_state()
    assert stop_event["reason"] == reason
    assert stop_event["spent_cost"] == state["spent_cost"] == spent_cost
    assert stop_event["spent_time"] == state["spent_time"]
    assert stop_event.get("message") == state.get("reason")


def test_a_run_leaves_its_journal_output_prompt_and_workflow_copy_in_the_run_record(
    project: Path, home: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project,
        "agent_then_command",
        {"nodes.snapshot.command": "sh -c 'echo out; echo err >&2'"},
    )
    agent_response = build_outcome_response("done")
    queue_responses(project, f"{agent_response}\tSTDERRwarning")
    assert main(["run", "agent_then_command", "issue #9"]) == 0
    output = capsys.readouterr()
    assert (mask_durations(output.out), output.err) == (
        "review: done\nsnapshot: pass\nEND · spent Ns\n",
        "",
    )
    [run_record] = (home / ".workgraph" / "run-records" / "default").iterdir()
    assert list_run_records() == [run_record]
    assert read_project_state()["run_record"] == str(run_record)
    assert sorted(path.name for path in run_record.iterdir()) == [
        "journal.jsonl",
        "review#1.prompt",
        "review#1.stderr",
        "review#1.stdout",
        "snapshot#1.stderr",
        "snapshot#1.stdout",
        "workflow.toml",
    ]
    journal_lines = (run_record / "journal.jsonl").read_text().splitlines()
    assert [(event["event"], event.get("node")) for event in map(json.loads, journal_lines)] == [
        ("run", None),
        ("start", "review#1"),
        ("end", "review#1"),
        ("start", "snapshot#1"),
        ("end", "snapshot#1"),
        ("stop", "snapshot"),
    ]
    assert (run_record / "review#1.stdout").read_text() == agent_response + "\n"
    assert (run_record / "review#1.stderr").read_text() == "warning\n"
    assert read_spawn_prompts(project) == [(run_record / "review#1.prompt").read_text()]
    assert (run_record / "snapshot#1.stdout").read_text() == "out\n"
    assert (run_record / "snapshot#1.stderr").read_text() == "err\n"
    workflow_file = project / ".workgraph" / "workflows" / "agent_then_command.toml"
    assert (run_record / "workflow.toml").read_bytes() == workflow_file.read_bytes()
    assert [
        path
        for path in project.rglob("*")
        if path.name in ("journal.jsonl", "workflow.toml")
        or path.suffix in (".stdout", ".stderr", ".prompt")
    ] == []
    assert not (project / ".workgraph" / "run").exists()


def test_the_run_record_is_complete_after_the_target_directory_is_removed(
    project: Path, tmp_path: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    target_directory = tmp_path / "target"
    target_directory.mkdir()
    write_workflow(
        target_directory,
        "agent_then_command",
        {"nodes.snapshot.command": "sh -c 'echo out; echo err >&2; kill -INT $PPID; sleep 10'"},
    )
    agent_response = build_outcome_response("done")
    queue_responses(target_directory, f"{agent_response}\tSTDERRwarning")
    workflow_file = target_directory / ".workgraph" / "workflows" / "agent_then_command.toml"
    workflow_bytes = workflow_file.read_bytes()
    assert (
        main(["--directory", str(target_directory), "run", "agent_then_command", "issue #9"]) == 130
    )
    output = capsys.readouterr()
    assert (mask_durations(output.out), output.err) == (
        "review: done\ninterrupted at snapshot · spent Ns\n",
        "",
    )
    [spawn_prompt] = read_spawn_prompts(target_directory)
    shutil.rmtree(target_directory)
    [run_record] = list_run_records()
    assert sorted(path.name for path in run_record.iterdir()) == [
        "journal.jsonl",
        "review#1.prompt",
        "review#1.stderr",
        "review#1.stdout",
        "snapshot#1.stderr",
        "snapshot#1.stdout",
        "workflow.toml",
    ]
    journal_events = [
        json.loads(line) for line in (run_record / "journal.jsonl").read_text().splitlines()
    ]
    assert [(event["event"], event.get("node")) for event in journal_events] == [
        ("run", None),
        ("start", "review#1"),
        ("end", "review#1"),
        ("start", "snapshot#1"),
        ("stop", "snapshot"),
    ]
    assert journal_events[-1]["reason"] == "interrupted"
    assert (run_record / "review#1.stdout").read_text() == agent_response + "\n"
    assert (run_record / "review#1.stderr").read_text() == "warning\n"
    assert (run_record / "review#1.prompt").read_text() == spawn_prompt
    assert (run_record / "snapshot#1.stdout").read_text() == "out\n"
    assert (run_record / "snapshot#1.stderr").read_text() == "err\n"
    assert (run_record / "workflow.toml").read_bytes() == workflow_bytes


def test_run_names_the_run_record_folder_with_the_utc_start_time_the_workflow_and_four_hex_characters(  # noqa: E501
    project: Path, home: Path, frozen_clock: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "loop")
    assert main(["run", "loop", "input"]) == 0
    output = capsys.readouterr()
    assert (mask_durations(output.out), output.err) == (
        "check: fail\ncheck: pass\nEND · spent Ns\n",
        "",
    )
    [run_record] = list_run_records()
    assert run_record.parent == home / ".workgraph" / "run-records" / "default"
    assert re.fullmatch(r"20260831T100200Z-loop-[0-9a-f]{4}", run_record.name)
    assert read_project_state()["run_record"] == str(run_record)


def test_a_workflow_name_with_a_slash_names_its_run_record_folder_with_an_underscore(
    project: Path, home: Path, frozen_clock: None, capsys: pytest.CaptureFixture[str]
) -> None:
    (project / ".workgraph" / "workflows" / "sub").mkdir(parents=True)
    write_workflow(project, "loop", workflow_name="sub/flow")
    assert main(["run", "sub/flow", "input"]) == 0
    output = capsys.readouterr()
    assert (mask_durations(output.out), output.err) == (
        "check: fail\ncheck: pass\nEND · spent Ns\n",
        "",
    )
    [run_record] = list_run_records()
    assert run_record.parent == home / ".workgraph" / "run-records" / "default"
    assert re.fullmatch(r"20260831T100200Z-sub_flow-[0-9a-f]{4}", run_record.name)
    state = read_project_state()
    assert (state["workflow"], state["run_record"]) == ("sub/flow", str(run_record))
    assert read_project_journal()[0]["workflow"] == "sub/flow"


def test_a_run_in_a_clone_records_the_repository_name_in_its_run_record_folder_and_run_event(
    project: Path, home: Path, frozen_clock: None, capsys: pytest.CaptureFixture[str]
) -> None:
    init_repository(project)
    add_origin(project, "https://example.com/owner/workgraph.git")
    write_workflow(project, "loop")
    assert main(["run", "loop", "input"]) == 0
    output = capsys.readouterr()
    assert (mask_durations(output.out), output.err) == (
        "check: fail\ncheck: pass\nEND · spent Ns\n",
        "",
    )
    run_records_directory = home / ".workgraph" / "run-records"
    [run_record] = list_run_records()
    assert run_record.parent == run_records_directory / "workgraph"
    assert re.fullmatch(r"20260831T100200Z-loop-[0-9a-f]{4}", run_record.name)
    assert not (run_records_directory / "default").exists()
    assert read_project_state()["run_record"] == str(run_record)
    assert read_journal_events()[0] == {
        "event": "run",
        "workflow": "loop",
        "input": "input",
        "start": "check",
        "directory": str(project),
        "repository": "workgraph",
    }


def test_the_run_event_carries_the_normalized_directory_and_resolves_no_symbolic_link(
    project: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    target_directory = tmp_path / "target"
    target_directory.mkdir()
    write_workflow(target_directory, "loop")
    (project / "link").symlink_to(target_directory)
    assert main(["--directory", "link/.", "run", "loop", "input"]) == 0
    output = capsys.readouterr()
    assert (mask_durations(output.out), output.err) == (
        "check: fail\ncheck: pass\nEND · spent Ns\n",
        "",
    )
    assert read_journal_events(target_directory)[0] == {
        "event": "run",
        "workflow": "loop",
        "input": "input",
        "start": "check",
        "directory": f"{os.getcwd()}/link",
    }


def test_command_node_runs_leave_both_output_files(
    project: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "minimal", {"nodes.check.command": "sh -c 'echo out; echo err >&2'"})
    assert main(["run", "minimal", "input"]) == 0
    captured = capfd.readouterr()
    assert (mask_durations(captured.out), captured.err) == ("check: pass\nEND · spent Ns\n", "")
    assert read_node_run_file("check#1", "stdout") == "out\n"
    assert read_node_run_file("check#1", "stderr") == "err\n"


def test_the_handoff_of_a_failed_command_node_run_names_the_output_files_of_the_run_record(
    project: Path, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # The second node run prints the files that the two path lines of its handoff name.
    command = (
        "sh -c 'test -f flag || { touch flag; echo out; echo err >&2; exit 1; }; "
        'sed -n 3,4p "$WORKGRAPH_HANDOFF" | while read -r path; do cat "$path"; done\''
    )
    write_workflow(project, "loop", {"nodes.check.command": command})
    assert main(["run", "loop", "input"]) == 0
    output = capsys.readouterr()
    assert (mask_durations(output.out), output.err) == (
        "check: fail\ncheck: pass\nEND · spent Ns\n",
        "",
    )
    [run_record] = list_run_records()
    assert run_record.parent == home / ".workgraph" / "run-records" / "default"
    assert find_run_record() == run_record
    handoff_text = (
        f"{command}\n"
        "exit 1\n"
        f"{run_record}/check#1.stdout\n"
        f"{run_record}/check#1.stderr\n"
        "\n"
        "stdout:\n"
        "out\n"
        "\n"
        "stderr:\n"
        "err"
    )
    assert read_node_run_file("check#2", "handoff") == handoff_text
    assert find_event(project, "check#1", "end")["handoff"] == handoff_text
    assert find_event(project, "check#2", "start")["handoff"] == {
        "source": "check",
        "text": handoff_text,
    }
    assert (run_record / "check#1.stdout").read_text() == "out\n"
    assert (run_record / "check#1.stderr").read_text() == "err\n"
    assert (run_record / "check#2.stdout").read_text() == "out\nerr\n"
    assert (run_record / "check#2.stderr").read_text() == ""


def test_agent_node_runs_keep_the_raw_stream_json(
    project: Path, fake_claude: None, capfd: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "agents")
    write_agent(project, "planner", PLANNER_DEFINITION)
    lines = [
        '{"type": "system"}',
        '{"type": "assistant"}',
        build_outcome_response("done", "Plan.", 0.5),
        '{"type": "system", "subtype": "task_summary"}',
        "not json",
    ]
    script = "".join(f"echo '{line}'\n" for line in lines) + "echo warning >&2\n"
    (project / "bin" / "claude").write_text(
        f"#!/bin/sh\nprintf '%s\\0' \"$@\" '===' >> claude-calls.txt\n{script}"
    )
    assert main(["run", "agents", "issue #9"]) == 0
    captured = capfd.readouterr()
    assert (mask_durations(captured.out), captured.err) == (
        "plan: done\nEND · spent Ns · $0.50\n",
        "",
    )
    assert read_node_run_file("plan#1", "stdout") == "\n".join(lines) + "\n"
    assert read_node_run_file("plan#1", "stderr") == "warning\n"
    [argv] = read_spawn_argv(project)
    assert find_flag_value(argv, "--output-format") == "stream-json"
    assert "--verbose" in argv
    assert read_journal_events()[2] == {
        "event": "end",
        "node": "plan#1",
        "outcome": "done",
        "handoff": "Plan.",
        "target": "END",
        "map": None,
        "cost": 0.5,
        "spent_time": ANY_SPENT_SECONDS,
        "spent_cost": 0.5,
    }


def test_start_events_record_the_harness_the_node_run_resolves(
    project: Path, fake_claude: None, fake_codex: None
) -> None:
    write_workflow(project, "mixed_harnesses")
    queue_responses(project, build_outcome_response("done"), build_codex_response("done"))
    assert main(["run", "mixed_harnesses", "input"]) == 0
    harnesses = {
        event["node"]: event["harness"]
        for event in read_journal_events()
        if event["event"] == "start"
    }
    assert harnesses == {"plan#1": "claude", "build#1": "codex"}


def test_node_runs_read_no_stdin(project: Path, stdin_holding_a_line: None) -> None:
    # ponytail: /proc is Linux-only; the test suite already assumes a POSIX sh.
    write_workflow(project, "minimal", {"nodes.check.command": "sh -c 'readlink /proc/$$/fd/0'"})
    assert main(["run", "minimal", "input"]) == 0
    assert read_node_run_file("check#1", "stdout") == "/dev/null\n"


def test_fanned_out_ends_carry_map_and_no_spent_amounts_and_a_gate_parks(
    project: Path, fake_claude: None
) -> None:
    write_workflow(project, "gated_fan")
    queue_agent_responses(project, "tester", build_outcome_response("pass", "Tests green.", 0.75))
    queue_agent_responses(
        project, "reviewer", json.dumps({"type": "result", "is_error": True, "total_cost_usd": 0.5})
    )
    assert main(["run", "gated_fan", "issue #9"]) == 4
    events = read_journal_events()
    assert events[:2] == [
        {
            "event": "run",
            "workflow": "gated_fan",
            "input": "issue #9",
            "start": "checks",
            "directory": str(project),
        },
        {"event": "start", "node": "checks#1", "kind": "map", "handoff": None},
    ]
    fanned_out_fields = {"handoff": None, "target": None, "map": "checks"}
    assert sorted(
        events[2:8], key=lambda event: (str(event["node"]), event["event"] != "start")
    ) == [
        {"event": "start", "node": "lint#1", "kind": "command", "handoff": None, "map": "checks"},
        {"event": "end", "node": "lint#1", "outcome": "pass", "cost": 0, **fanned_out_fields},
        {
            "event": "start",
            "node": "review#1",
            "handoff": None,
            "map": "checks",
            **AGENT_START_FIELDS,
        },
        {
            "event": "end",
            "node": "review#1",
            "failure": "node 'review': agent reported an error",
            "cost": 0.5,
            **fanned_out_fields,
        },
        {
            "event": "start",
            "node": "test#1",
            "handoff": None,
            "map": "checks",
            **AGENT_START_FIELDS,
        },
        {
            "event": "end",
            "node": "test#1",
            "outcome": "pass",
            "cost": 0.75,
            **{**fanned_out_fields, "handoff": "Tests green."},
        },
    ]
    assert events[8:] == [
        {
            "event": "end",
            "node": "checks#1",
            "outcome": "fail",
            "handoff": (
                "lint: pass\n\ntest: pass\nTests green.\n\n"
                "review: failure\nnode 'review': agent reported an error"
            ),
            "target": "approve",
            "map": None,
            "cost": 1.25,
            "spent_time": ANY_SPENT_SECONDS,
            "spent_cost": 1.25,
        },
        build_stop_event("gate", "approve", 1.25, question="Ship it?"),
    ]
    assert list_run_record_files() == [
        "journal.jsonl",
        "lint#1.stderr",
        "lint#1.stdout",
        "review#1.prompt",
        "review#1.stderr",
        "review#1.stdout",
        "test#1.prompt",
        "test#1.stderr",
        "test#1.stdout",
        "workflow.toml",
    ]
    assert list_run_state_files() == ["state.json"]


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


def test_limit_diversion_journals_a_limit_event(project: Path) -> None:
    write_workflow(project, "spin")
    assert main(["run", "spin", "input"]) == 0
    assert read_journal_events()[5:] == [
        {"event": "limit", "node": "spin", "target": "END"},
        build_stop_event("end", "spin"),
    ]


def test_escalation_is_named_in_the_journal_and_the_state(
    project: Path,
) -> None:
    write_workflow(project, "spin", {"nodes.spin.transitions.LIMIT": None})
    assert main(["run", "spin", "input"]) == 3
    assert read_journal_events()[-1] == build_stop_event(
        "escalation",
        "spin",
        message="node 'spin' reached its visit limit of 2 and has no LIMIT transition",
    )
    assert read_project_state()["stopped"] == "escalation"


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
    fixit = project / "fixit"
    fixit.write_text("#!/bin/sh\nexit 0\n")
    fixit.chmod(0o755)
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


def write_previous_record(project: Path, record_kind: str) -> None:
    """Leave the run record of one kind: parked, failed, interrupted, or malformed."""
    match record_kind:
        case "parked":
            write_workflow(project, "gated")
            assert main(["run", "gated", "input"]) == 4
        case "failed":
            write_workflow(project, "broken")
            assert main(["run", "broken", "input"]) == 2
        case "interrupted":
            write_workflow(project, "minimal", {"nodes.check.command": INTERRUPTING_COMMAND})
            assert main(["run", "minimal", "input"]) == 130
        case "malformed":
            RUN_STATE_DIR.mkdir(parents=True)
            (RUN_STATE_DIR / "state.json").write_text("")
        case _:
            raise ValueError(record_kind)


@pytest.mark.parametrize(
    ("record_kind", "expected_error", "run_record_count"),
    [
        ("parked", STOPPED_RUN_ERROR.format(node="approve"), 1),
        ("failed", STOPPED_RUN_ERROR.format(node="check"), 1),
        ("interrupted", STOPPED_RUN_ERROR.format(node="check"), 1),
        ("malformed", EMPTY_STATE_ERROR, 0),
    ],
)
def test_run_refuses_a_stopped_or_malformed_state_and_creates_no_run_record(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    record_kind: str,
    expected_error: str,
    run_record_count: int,
) -> None:
    write_previous_record(project, record_kind)
    write_workflow(project, "loop")
    capsys.readouterr()
    run_records = list_run_records()
    assert len(run_records) == run_record_count
    record_bytes = read_run_state_and_run_records_bytes()
    assert main(["run", "loop", "input"]) == 1
    assert capsys.readouterr() == ("", expected_error)
    assert list_run_records() == run_records
    assert read_run_state_and_run_records_bytes() == record_bytes


LOOP_RUN_RECORD_FILES = [
    "check#1.stderr",
    "check#1.stdout",
    "check#2.stderr",
    "check#2.stdout",
    "journal.jsonl",
    "workflow.toml",
]


@pytest.mark.parametrize("record_kind", ["failed", "parked", "interrupted"])
def test_run_discard_creates_a_second_run_record_and_keeps_the_first(
    project: Path, capsys: pytest.CaptureFixture[str], record_kind: str
) -> None:
    write_previous_record(project, record_kind)
    write_workflow(project, "loop")
    capsys.readouterr()
    first_run_record = find_run_record()
    first_run_record_bytes = read_directory_bytes(first_run_record)
    assert "journal.jsonl" in first_run_record_bytes
    assert main(["run", "--discard", "loop", "input"]) == 0
    output = capsys.readouterr()
    assert (mask_durations(output.out), output.err) == (
        "check: fail\ncheck: pass\nEND · spent Ns\n",
        "",
    )
    second_run_record = find_run_record()
    assert second_run_record != first_run_record
    assert list_run_records() == sorted([first_run_record, second_run_record])
    assert read_directory_bytes(first_run_record) == first_run_record_bytes
    state = read_project_state()
    assert (state["workflow"], state["node"], state["run_record"]) == (
        "loop",
        "END",
        str(second_run_record),
    )
    assert list_run_record_files() == LOOP_RUN_RECORD_FILES
    assert read_journal_events()[0] == {
        "event": "run",
        "workflow": "loop",
        "input": "input",
        "start": "check",
        "directory": str(project),
    }
    assert list_run_state_files() == ["check#2.handoff", "state.json"]


def test_run_discard_wipes_a_malformed_state_and_starts_the_run(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_previous_record(project, "malformed")
    write_workflow(project, "loop")
    assert main(["run", "--discard", "loop", "input"]) == 0
    output = capsys.readouterr()
    assert (mask_durations(output.out), output.err) == (
        "check: fail\ncheck: pass\nEND · spent Ns\n",
        "",
    )
    [run_record] = list_run_records()
    assert read_project_state()["run_record"] == str(run_record)
    assert list_run_record_files() == LOOP_RUN_RECORD_FILES
    assert read_journal_events()[0] == {
        "event": "run",
        "workflow": "loop",
        "input": "input",
        "start": "check",
        "directory": str(project),
    }
    assert list_run_state_files() == ["check#2.handoff", "state.json"]


def test_a_second_run_creates_a_second_run_record_and_keeps_the_first(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "minimal")
    write_workflow(project, "loop")
    assert main(["run", "minimal", "first"]) == 0
    capsys.readouterr()
    first_run_record = find_run_record()
    first_run_record_bytes = read_directory_bytes(first_run_record)
    assert sorted(first_run_record_bytes) == [
        "check#1.stderr",
        "check#1.stdout",
        "journal.jsonl",
        "workflow.toml",
    ]
    assert main(["run", "loop", "second"]) == 0
    output = capsys.readouterr()
    assert (mask_durations(output.out), output.err) == (
        "check: fail\ncheck: pass\nEND · spent Ns\n",
        "",
    )
    second_run_record = find_run_record()
    assert second_run_record != first_run_record
    assert list_run_records() == sorted([first_run_record, second_run_record])
    assert read_directory_bytes(first_run_record) == first_run_record_bytes
    assert read_project_state()["workflow"] == "loop"
    assert read_journal_events()[0] == {
        "event": "run",
        "workflow": "loop",
        "input": "second",
        "start": "check",
        "directory": str(project),
    }


def test_run_refuses_a_run_records_directory_below_a_regular_file(
    project: Path,
    home: Path,
    tmp_path: Path,
    frozen_clock: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_workflow(project, "loop")
    assert main(["run", "loop", "first"]) == 0
    capsys.readouterr()
    regular_file = tmp_path / "file"
    regular_file.write_text("")
    run_records_directory = regular_file / "records"
    write_user_configuration(
        home, "every_key", {"run_records_directory": str(run_records_directory)}
    )
    run_state_bytes = read_directory_bytes(RUN_STATE_DIR)
    assert main(["run", "loop", "second"]) == 1
    output = capsys.readouterr()
    assert output.out == ""
    run_record_prefix = f"{run_records_directory}/default/20260831T100200Z-loop-"
    assert re.fullmatch(
        f"cannot create the run record {re.escape(run_record_prefix)}[0-9a-f]{{4}}: "
        "Not a directory\n",
        output.err,
    )
    assert read_directory_bytes(RUN_STATE_DIR) == run_state_bytes


def test_run_refuses_an_existing_run_record_folder(
    project: Path,
    home: Path,
    frozen_clock: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr("secrets.token_hex", lambda nbytes: "abcd")
    write_workflow(project, "loop")
    existing_folder = home / ".workgraph" / "run-records" / "default" / "20260831T100200Z-loop-abcd"
    existing_folder.mkdir(parents=True)
    assert main(["run", "loop", "input"]) == 1
    assert capsys.readouterr() == (
        "",
        f"cannot create the run record {existing_folder}: File exists\n",
    )
    assert list(existing_folder.iterdir()) == []
    assert list_run_records() == [existing_folder]
    assert not RUN_STATE_DIR.exists()


def test_run_leaves_a_directory_named_run_of_the_target_directory_unchanged(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    old_state_file = project / ".workgraph" / "run" / "state.json"
    old_journal_file = project / ".workgraph" / "run" / "journal.jsonl"
    old_state_file.parent.mkdir(parents=True)
    old_state_bytes = json.dumps(
        {"workflow": "loop", "node": "check", "run_record": str(project / "old-record")}
    ).encode()
    old_journal_bytes = (
        b'{"event": "run", "workflow": "loop", "input": "old", "start": "check"}\n'
        b'{"event": "start", "node": "check#1", "kind": "command", "handoff": null}\n'
    )
    old_state_file.write_bytes(old_state_bytes)
    old_journal_file.write_bytes(old_journal_bytes)
    write_workflow(project, "loop")
    assert main(["run", "loop", "input"]) == 0
    output = capsys.readouterr()
    assert (mask_durations(output.out), output.err) == (
        "check: fail\ncheck: pass\nEND · spent Ns\n",
        "",
    )
    assert old_state_file.read_bytes() == old_state_bytes
    assert old_journal_file.read_bytes() == old_journal_bytes


def test_a_run_wipes_the_codex_schema_file_of_a_run_that_reached_end(
    project: Path, fake_codex: None, capsys: pytest.CaptureFixture[str]
) -> None:
    schema_file = RUN_STATE_DIR / "plan#1.schema.json"
    write_workflow(project, "agents", {"defaults.harness": "codex"})
    write_agent(project, "planner", PLANNER_DEFINITION)
    write_workflow(project, "minimal")
    queue_responses(project, build_codex_response("done"))
    assert main(["run", "agents", "issue #9"]) == 0
    assert mask_durations(capsys.readouterr().out) == "plan: done\nEND · spent Ns\n"
    assert schema_file.exists()
    assert main(["run", "minimal", "input"]) == 0
    assert mask_durations(capsys.readouterr().out) == "check: pass\nEND · spent Ns\n"
    assert not schema_file.exists()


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


def test_a_fallback_journals_its_event_and_moves_the_resume_output_aside(
    project: Path, fake_claude: None
) -> None:
    write_rework_project(project)
    queue_responses(project, *FALLBACK_RESPONSES)
    assert main(["run", "rework", "issue #9"]) == 0
    events = read_journal_events()
    assert events[1] == {"event": "start", "node": "plan#1", "handoff": None, **AGENT_START_FIELDS}
    assert events[2]["session"] == "plan-1"
    assert events[3:] == [
        {
            "event": "start",
            "node": "plan#2",
            **AGENT_START_FIELDS,
            "handoff": {"source": "plan", "text": "Again."},
            "session": "plan-1",
        },
        {"event": "fallback", "node": "plan#2", "error": "node 'plan': agent exited with code 1"},
        {
            "event": "end",
            "node": "plan#2",
            "outcome": "done",
            "handoff": None,
            "target": "END",
            "map": None,
            "cost": 0.75,
            "session": "plan-2",
            "spent_time": ANY_SPENT_SECONDS,
            "spent_cost": 0.95,
        },
        build_stop_event("end", "plan", 0.95),
    ]
    resume_stdout = read_node_run_file("plan#2", "resume.stdout")
    assert json.loads(resume_stdout)["session_id"] == "plan-1"
    assert read_node_run_file("plan#2", "resume.stderr") == ""
    assert json.loads(read_node_run_file("plan#2", "stdout"))["session_id"] == "plan-2"
    assert read_node_run_file("plan#2", "stderr") == ""
    assert "plan#1.resume.stdout" not in list_run_record_files()


HEAD_PATTERN = re.compile("[0-9a-f]{40}")


def test_command_node_runs_record_the_head_at_start_and_end(git_project: Path) -> None:
    commit_command = "git -c user.name=workgraph -c user.email=workgraph@example.com"
    write_workflow(
        git_project,
        "minimal",
        {"nodes.check.command": f"{commit_command} commit -q --allow-empty -m next"},
    )
    start_head = read_repository_head(git_project)
    assert main(["run", "minimal", "input"]) == 0
    end_head = read_repository_head(git_project)
    assert start_head != end_head
    assert HEAD_PATTERN.fullmatch(start_head)
    assert HEAD_PATTERN.fullmatch(end_head)
    assert read_journal_events()[1:3] == [
        {
            "event": "start",
            "node": "check#1",
            "kind": "command",
            "handoff": None,
            "head": start_head,
        },
        {
            "event": "end",
            "node": "check#1",
            "outcome": "pass",
            "target": "END",
            **COMMAND_END_FIELDS,
            "head": end_head,
        },
    ]


def test_agent_node_runs_record_the_head_at_start_and_end(git_project: Path) -> None:
    write_workflow(git_project, "agents")
    write_agent(git_project, "planner", PLANNER_DEFINITION)
    queue_responses(git_project, build_outcome_response("done"))
    assert main(["run", "agents", "input"]) == 0
    head = read_repository_head(git_project)
    start_event, end_event = read_journal_events()[1:3]
    assert start_event["head"] == head
    assert end_event["head"] == head


def test_fanned_out_node_runs_record_the_head_and_map_node_runs_do_not(
    git_project: Path,
) -> None:
    write_workflow(git_project, "fan")
    assert main(["run", "fan", "input"]) == 0
    head = read_repository_head(git_project)
    node_run_events = [event for event in read_journal_events() if "node" in event]
    heads = {
        (event["node"], event["event"]): event.get("head")
        for event in node_run_events
        if event["event"] in ("start", "end")
    }
    assert heads == {
        ("checks#1", "start"): None,
        ("checks#1", "end"): None,
        ("lint#1", "start"): head,
        ("lint#1", "end"): head,
        ("typecheck#1", "start"): head,
        ("typecheck#1", "end"): head,
    }


def test_a_failure_end_records_the_head(git_project: Path) -> None:
    write_workflow(git_project, "broken", {"nodes.check.command": "./fixit"})
    assert main(["run", "broken", "input"]) == 2
    end_event = read_journal_events()[2]
    assert "failure" in end_event
    assert end_event["head"] == read_repository_head(git_project)

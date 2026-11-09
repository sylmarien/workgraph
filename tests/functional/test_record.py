"""Tests for the run record: the journal, the node run output files, and the state file."""

import json
import re
from pathlib import Path

import pytest

from tests.helpers import (
    ANY_SPENT_SECONDS,
    EMPTY_STATE_ERROR,
    FALLBACK_RESPONSES,
    FIXTURES_DIR,
    PLANNER_DEFINITION,
    build_codex_response,
    build_outcome_response,
    find_flag_value,
    install_script,
    mask_durations,
    queue_agent_responses,
    queue_responses,
    read_project_journal,
    read_project_output,
    read_project_state,
    read_record_bytes,
    read_repository_head,
    read_spawn_argv,
    set_up_cost_run,
    write_agent,
    write_rework_project,
    write_workflow,
)
from workgraph.cli import main
from workgraph.run import JOURNAL_FILE, RUN_DIR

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


def read_journal_events() -> list[dict[str, object]]:
    """Read the journal events; check and drop each time stamp."""
    events = read_project_journal()
    for event in events:
        assert TIME_PATTERN.fullmatch(str(event.pop("time")))
    return events


def list_record_files() -> list[str]:
    """List the run directory."""
    return sorted(path.name for path in RUN_DIR.iterdir())


def test_run_journals_every_node_run_and_the_stop(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "loop")
    assert main(["run", "loop", "issue #5"]) == 0
    assert mask_durations(capsys.readouterr().out) == "check: fail\ncheck: pass\nEND · spent Ns\n"
    handoff_text = (
        "sh -c 'test -f flag || { touch flag; exit 1; }'\n"
        "exit 1\n"
        f"{project / RUN_DIR / 'check#1.stdout'}\n"
        f"{project / RUN_DIR / 'check#1.stderr'}"
    )
    assert read_journal_events() == [
        {"event": "run", "workflow": "loop", "input": "issue #5", "start": "check"},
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


def test_command_node_runs_leave_both_output_files(
    project: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "minimal", {"nodes.check.command": "sh -c 'echo out; echo err >&2'"})
    assert main(["run", "minimal", "input"]) == 0
    captured = capfd.readouterr()
    assert (mask_durations(captured.out), captured.err) == ("check: pass\nEND · spent Ns\n", "")
    assert read_project_output("check#1", "stdout") == "out\n"
    assert read_project_output("check#1", "stderr") == "err\n"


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
    assert read_project_output("plan#1", "stdout") == "\n".join(lines) + "\n"
    assert read_project_output("plan#1", "stderr") == "warning\n"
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


def test_node_runs_read_no_stdin(project: Path) -> None:
    # ponytail: /proc is Linux-only; the test suite already assumes a POSIX sh.
    write_workflow(project, "minimal", {"nodes.check.command": "sh -c 'readlink /proc/$$/fd/0'"})
    assert main(["run", "minimal", "input"]) == 0
    assert read_project_output("check#1", "stdout") == "/dev/null\n"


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
        {"event": "run", "workflow": "gated_fan", "input": "issue #9", "start": "checks"},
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
    assert list_record_files() == [
        "journal.jsonl",
        "lint#1.stderr",
        "lint#1.stdout",
        "review#1.prompt",
        "review#1.stderr",
        "review#1.stdout",
        "state.json",
        "test#1.prompt",
        "test#1.stderr",
        "test#1.stdout",
    ]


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
    assert {"lint#1.stdout", "lint#2.stdout"} <= set(list_record_files())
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


def test_time_grants_are_fields_of_the_resume_event(project: Path) -> None:
    write_workflow(project, "soft")
    assert main(["run", "soft", "input"]) == 5
    assert read_journal_events()[-1] == build_stop_event(
        "budget", "wait", message="node 'wait': soft time limit of 0.1 s reached"
    )
    assert main(["resume", "--add-time", "1s"]) == 0
    assert read_journal_events()[4] == {"event": "resume", "add_time": 1.0}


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
    assert {"check#1.stdout", "check#2.stdout"} <= set(list_record_files())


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
            RUN_DIR.mkdir(parents=True)
            (RUN_DIR / "state.json").write_text("")
        case _:
            raise ValueError(record_kind)


@pytest.mark.parametrize(
    ("record_kind", "expected_error"),
    [
        ("parked", STOPPED_RUN_ERROR.format(node="approve")),
        ("failed", STOPPED_RUN_ERROR.format(node="check")),
        ("interrupted", STOPPED_RUN_ERROR.format(node="check")),
        ("malformed", EMPTY_STATE_ERROR),
    ],
)
def test_run_refuses_to_wipe_a_stopped_or_malformed_record(
    project: Path, capsys: pytest.CaptureFixture[str], record_kind: str, expected_error: str
) -> None:
    write_previous_record(project, record_kind)
    write_workflow(project, "loop")
    capsys.readouterr()
    record_bytes = read_record_bytes()
    assert main(["run", "loop", "input"]) == 1
    assert capsys.readouterr() == ("", expected_error)
    assert read_record_bytes() == record_bytes


@pytest.mark.parametrize("record_kind", ["failed", "parked", "malformed"])
def test_discard_wipes_a_stopped_or_malformed_record(project: Path, record_kind: str) -> None:
    write_previous_record(project, record_kind)
    write_workflow(project, "loop")
    assert main(["run", "--discard", "loop", "input"]) == 0
    assert read_journal_events()[0] == {
        "event": "run",
        "workflow": "loop",
        "input": "input",
        "start": "check",
    }
    assert list_record_files() == [
        "check#1.stderr",
        "check#1.stdout",
        "check#2.handoff",
        "check#2.stderr",
        "check#2.stdout",
        "journal.jsonl",
        "state.json",
    ]


def test_a_run_wipes_the_record_of_a_run_that_reached_end(project: Path) -> None:
    write_workflow(project, "minimal")
    write_workflow(project, "loop")
    assert main(["run", "minimal", "input"]) == 0
    assert main(["run", "loop", "input"]) == 0
    assert read_journal_events()[0] == {
        "event": "run",
        "workflow": "loop",
        "input": "input",
        "start": "check",
    }


def test_a_run_wipes_the_codex_schema_file_of_a_run_that_reached_end(
    project: Path, fake_codex: None, capsys: pytest.CaptureFixture[str]
) -> None:
    schema_file = RUN_DIR / "plan#1.schema.json"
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
    JOURNAL_FILE.write_text("".join(json.dumps(event) + "\n" for event in journal_events))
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


def test_resume_after_an_interruption_starts_the_next_node_run(project: Path) -> None:
    write_workflow(
        project, "minimal", {"nodes.check.command": "sh -c 'echo first; kill -INT $PPID; sleep 10'"}
    )
    assert main(["run", "minimal", "input"]) == 130
    write_workflow(project, "minimal", {"nodes.check.command": "echo second"})
    assert main(["resume"]) == 0
    start_events = [event for event in read_journal_events() if event["event"] == "start"]
    assert [event["node"] for event in start_events] == ["check#1", "check#2"]
    assert read_project_output("check#1", "stdout") == "first\n"
    assert read_project_output("check#2", "stdout") == "second\n"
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
    resume_stdout = read_project_output("plan#2", "resume.stdout")
    assert json.loads(resume_stdout)["session_id"] == "plan-1"
    assert read_project_output("plan#2", "resume.stderr") == ""
    assert json.loads(read_project_output("plan#2", "stdout"))["session_id"] == "plan-2"
    assert read_project_output("plan#2", "stderr") == ""
    assert "plan#1.resume.stdout" not in list_record_files()


HEAD_PATTERN = re.compile("[0-9a-f]{40}")


def test_command_node_runs_record_the_head_at_start_and_end(bundled_project: Path) -> None:
    commit_command = "git -c user.name=workgraph -c user.email=workgraph@example.com"
    write_workflow(
        bundled_project,
        "minimal",
        {"nodes.check.command": f"{commit_command} commit -q --allow-empty -m next"},
    )
    start_head = read_repository_head(bundled_project)
    assert main(["run", "minimal", "input"]) == 0
    end_head = read_repository_head(bundled_project)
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


def test_agent_node_runs_record_the_head_at_start_and_end(bundled_project: Path) -> None:
    write_workflow(bundled_project, "agents")
    write_agent(bundled_project, "planner", PLANNER_DEFINITION)
    queue_responses(bundled_project, build_outcome_response("done"))
    assert main(["run", "agents", "input"]) == 0
    head = read_repository_head(bundled_project)
    start_event, end_event = read_journal_events()[1:3]
    assert start_event["head"] == head
    assert end_event["head"] == head


def test_fanned_out_node_runs_record_the_head_and_map_node_runs_do_not(
    bundled_project: Path,
) -> None:
    write_workflow(bundled_project, "fan")
    assert main(["run", "fan", "input"]) == 0
    head = read_repository_head(bundled_project)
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


def test_a_failure_end_records_the_head(bundled_project: Path) -> None:
    write_workflow(bundled_project, "broken", {"nodes.check.command": "./fixit"})
    assert main(["run", "broken", "input"]) == 2
    end_event = read_journal_events()[2]
    assert "failure" in end_event
    assert end_event["head"] == read_repository_head(bundled_project)

"""Unit tests of resume, agent sessions, the fallback, and the instruction of a run."""

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from tests.util.git_repositories import add_origin, init_repository
from tests.util.harness_output import (
    FALLBACK_RESPONSES,
    OUTCOME_REQUEST_MESSAGE,
    build_claude_session_event,
    build_copilot_error_response,
    build_copilot_response,
    build_outcome_response,
    find_flag_value,
    queue_agent_responses,
    queue_responses,
    read_spawn_argv,
    read_spawn_prompts,
)
from tests.util.journal_events import (
    append_events,
    build_end_event,
    build_event,
    build_start_event,
    write_cut_node_run,
    write_previous_run,
    write_record,
    write_state,
    write_workflow_copy,
)
from tests.util.paths import RUN_STATE_DIR, STATE_FILE
from tests.util.processes import mask_durations, read_masked_output
from tests.util.run_records import (
    ANY_SPENT_SECONDS,
    AtLeastSeconds,
    build_stop_event,
    find_event,
    find_run_record,
    list_run_records,
    read_directory_bytes,
    read_journal_events,
    read_node_run_file,
    read_project_journal,
    read_project_journal_events,
    read_project_state,
    read_run_state_and_run_records_bytes,
)
from tests.util.workflow_files import (
    write_and_load_workflow,
    write_user_configuration,
    write_workflow,
)
from workgraph.harness.harness import NodeFailure
from workgraph.run import (
    BudgetStop,
    DecisionError,
    NothingToResume,
    Park,
    RecordError,
    resume_run,
    run_workflow,
)
from workgraph.workflow import WorkflowError


@pytest.fixture
def written_run_record(home: Path) -> Path:
    """Return the path of the run record that write_previous_run writes."""
    return home / ".workgraph" / "run-records" / "default" / "20260831T100000Z-observed-0000"


def read_resumed_sessions(project: Path) -> list[str | None]:
    """Return the agent session that each fake claude spawn resumes, or None for a fresh spawn."""
    return [
        find_flag_value(argv, "--resume") if "--resume" in argv else None
        for argv in read_spawn_argv(project)
    ]


def build_copilot_session_response(session: str, nano_aiu: int, content: str) -> str:
    """Build a fake Copilot spawn of the session that checkpoints the nano AI units and says the content."""
    events: list[dict[str, Any]] = [
        {"type": "session.usage_checkpoint", "data": {"totalNanoAiu": nano_aiu}},
        {"type": "assistant.message", "data": {"content": content}},
        {"type": "result", "sessionId": session, "exitCode": 0},
    ]
    return "\t".join(map(json.dumps, events))


def write_cut_review_run(project: Path) -> None:
    """Write the run of agent_then_command interrupted in a cut review#1 with an empty stdout."""
    write_workflow(
        project,
        "agent_then_command",
        {"nodes.snapshot.command": "sh -c 'echo shipped; echo warned >&2'"},
    )
    write_previous_run(
        project, "agent_then_command", "review", "interrupted", node_runs={"review": 1}
    )
    write_cut_node_run(project, "review#1", b"")
    (find_run_record(project) / "review#1.prompt").write_text("input")


# The event and node fields of the events that the resume of write_cut_review_run appends.
APPENDED_REVIEW_EVENTS: list[tuple[str, str | None]] = [
    ("resume", None),
    ("start", "review#2"),
    ("end", "review#2"),
    ("start", "snapshot#1"),
    ("end", "snapshot#1"),
    ("stop", "snapshot"),
]


def assert_rejected_fan_out_parks_after_checks(masked_stdout: str) -> None:
    """Assert the stdout of a reject at approve whose fan-out of lint and review parks again."""
    stdout_lines = masked_stdout.splitlines()
    assert stdout_lines[0] == "approve: reject"
    assert sorted(stdout_lines[1:3]) == ["checks/lint: pass", "checks/review: pass"]
    assert stdout_lines[3:] == [
        "checks: pass",
        "approve: parked",
        "parked at approve: Ship it? · spent Ns",
        "decisions: accept, reject (--feedback)",
        "Review material from checks:",
        "lint: pass",
        "",
        "review: pass",
    ]


PLAN_1_SESSION_EVENT_STDOUT: bytes = build_claude_session_event("plan-1").encode() + b"\n"


def write_ended_run(
    project: Path, workflow_name: str, start_node_name: str, **state_fields: Any
) -> None:
    """Write the run record and the state of a run of the workflow that reached END."""
    write_record(
        project,
        [build_event("run", 0, workflow=workflow_name, input="input", start=start_node_name)],
        set(),
    )
    write_state(
        project,
        workflow=workflow_name,
        input="input",
        node="END",
        visits={start_node_name: 1},
        **state_fields,
    )


def write_cut_agents_run(
    project: Path, stdout: bytes | None = PLAN_1_SESSION_EVENT_STDOUT, **state_fields: Any
) -> None:
    """Write the run of agents interrupted in a cut plan#1 with the stdout."""
    write_workflow(project, "agents")
    write_previous_run(
        project, "agents", "plan", "interrupted", node_runs={"plan": 1}, **state_fields
    )
    write_cut_node_run(project, "plan#1", stdout)


def write_cut_rework_run(
    project: Path, stdout: bytes | None, session: str | int = "plan-1", **state_fields: Any
) -> None:
    """Write the run of rework interrupted in a cut plan#2 that resumed the session, with the stdout."""
    write_workflow(project, "rework")
    write_previous_run(
        project,
        "rework",
        "plan",
        "interrupted",
        node_runs={"plan": 2},
        spent_cost=0.5,
        session_costs={"plan": 0.5},
        **state_fields,
    )
    write_cut_node_run(project, "plan#2", stdout, session=session)


def write_lint_only_fan_agents_workflow(project: Path) -> None:
    """Write gated_fan_agents with lint as the only mapped node and no review node."""
    write_workflow(
        project, "gated_fan_agents", {"nodes.checks.map": ["lint"], "nodes.review": None}
    )


def test_a_resume_appends_to_the_run_record_that_the_state_names(
    project: Path,
    fake_claude: None,
    written_run_record: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_cut_review_run(project)
    agent_response = build_outcome_response("done")
    queue_responses(project, agent_response)
    stopped_record_bytes = read_directory_bytes(written_run_record)
    resume_run(project)
    assert mask_durations(capsys.readouterr().out) == (
        "review: done\nsnapshot: pass\nEND · spent Ns\n"
    )
    assert read_resumed_sessions(project) == [None]
    assert list_run_records() == [written_run_record]
    assert read_project_state(project)["node"] == "END"
    resumed_record_bytes = read_directory_bytes(written_run_record)
    stopped_journal_bytes = stopped_record_bytes["journal.jsonl"]
    resumed_journal_bytes = resumed_record_bytes["journal.jsonl"]
    assert stopped_journal_bytes is not None
    assert resumed_journal_bytes is not None
    assert resumed_journal_bytes.startswith(stopped_journal_bytes)
    appended_events = [
        json.loads(line)
        for line in resumed_journal_bytes.removeprefix(stopped_journal_bytes).splitlines()
    ]
    assert [
        (event["event"], event.get("node")) for event in appended_events
    ] == APPENDED_REVIEW_EVENTS
    assert appended_events[-1]["reason"] == "end"
    assert sorted(resumed_record_bytes) == [
        "journal.jsonl",
        "plan#1.stdout",
        "review#1.prompt",
        "review#1.stdout",
        "review#2.prompt",
        "review#2.stderr",
        "review#2.stdout",
        "snapshot#1.stderr",
        "snapshot#1.stdout",
        "workflow.toml",
    ]
    for file_name, file_bytes in stopped_record_bytes.items():
        if file_name != "journal.jsonl":
            assert resumed_record_bytes[file_name] == file_bytes
    assert resumed_record_bytes["review#2.prompt"] == b"input"
    assert resumed_record_bytes["review#2.stdout"] == f"{agent_response}\n".encode()
    assert resumed_record_bytes["snapshot#1.stdout"] == b"shipped\n"
    assert resumed_record_bytes["snapshot#1.stderr"] == b"warned\n"
    assert [
        path.name
        for path in (project / RUN_STATE_DIR).iterdir()
        if path.name == "journal.jsonl" or path.name.endswith((".stdout", ".stderr", ".prompt"))
    ] == []


@pytest.mark.parametrize(
    "remove_workflow_file", [False, True], ids=["workflow-file-present", "workflow-file-missing"]
)
def test_resume_refuses_a_missing_run_record(
    project: Path,
    written_run_record: Path,
    capsys: pytest.CaptureFixture[str],
    remove_workflow_file: bool,
) -> None:
    write_workflow(project, "agents")
    write_previous_run(project, "agents", "plan", "interrupted")
    shutil.rmtree(written_run_record)
    if remove_workflow_file:
        (project / ".workgraph" / "workflows" / "agents.toml").unlink()
    stopped_state_bytes = (project / STATE_FILE).read_bytes()
    stopped_run_state_bytes = read_directory_bytes(project / RUN_STATE_DIR)
    with pytest.raises(NothingToResume) as raised:
        resume_run(project)
    assert str(raised.value) == f"no run record at {written_run_record}; nothing to resume"
    assert capsys.readouterr().out == ""
    assert (project / STATE_FILE).read_bytes() == stopped_state_bytes
    assert read_directory_bytes(project / RUN_STATE_DIR) == stopped_run_state_bytes
    assert list_run_records() == []


def test_a_resume_keeps_its_run_record_after_a_change_of_the_run_records_directory_and_of_the_origin_url(
    project: Path,
    home: Path,
    tmp_path: Path,
    fake_claude: None,
    written_run_record: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    init_repository(project)
    add_origin(project, "https://example.com/owner/renamed.git")
    write_user_configuration(
        home, "every_key", {"run_records_directory": str(tmp_path / "second-records")}
    )
    write_cut_review_run(project)
    (tmp_path / "first-records" / "workgraph").mkdir(parents=True)
    moved_run_record = tmp_path / "first-records" / "workgraph" / "20260831T100000Z-observed-0000"
    shutil.move(written_run_record, moved_run_record)
    shutil.rmtree(home / ".workgraph" / "run-records")
    write_state(project, **{**read_project_state(project), "run_record": str(moved_run_record)})
    queue_responses(project, build_outcome_response("done"))
    resume_run(project)
    assert mask_durations(capsys.readouterr().out) == (
        "review: done\nsnapshot: pass\nEND · spent Ns\n"
    )
    assert list_run_records(tmp_path / "first-records") == [moved_run_record]
    journal_lines = (moved_run_record / "journal.jsonl").read_text().splitlines()
    assert [
        (event["event"], event.get("node")) for event in map(json.loads, journal_lines[-6:])
    ] == APPENDED_REVIEW_EVENTS
    assert not (tmp_path / "second-records").exists()
    assert not (home / ".workgraph" / "run-records").exists()
    state = read_project_state(project)
    assert (state["node"], state["run_record"]) == ("END", str(moved_run_record))


def test_resume_refuses_a_run_state_that_an_escalation_stopped(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "broken_after_test")
    write_previous_run(project, "broken_after_test", "broken", "escalation")
    bytes_before = read_run_state_and_run_records_bytes(project)
    with pytest.raises(RecordError) as error_info:
        resume_run(project)
    assert str(error_info.value) == (
        f"the run state at {project}/.workgraph/run-state/state.json predates the current format;"
        " start a new run with workgraph run --discard"
    )
    assert read_run_state_and_run_records_bytes(project) == bytes_before
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "")


def test_resume_replaces_the_copy_of_the_workflow_file(
    project: Path, written_run_record: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow_file = project / ".workgraph" / "workflows" / "minimal.toml"
    write_workflow(project, "minimal", {"nodes.check.command": "echo stopped"})
    write_previous_run(project, "minimal", "check", "failure")
    (written_run_record / "workflow.toml").write_bytes(workflow_file.read_bytes())
    write_workflow(project, "minimal", {"nodes.check.command": "echo resumed"})
    resumed_workflow_bytes = workflow_file.read_bytes()
    resume_run(project)
    assert mask_durations(capsys.readouterr().out) == "check: pass\nEND · spent Ns\n"
    assert (written_run_record / "workflow.toml").read_bytes() == resumed_workflow_bytes
    assert (written_run_record / "check#1.stdout").read_bytes() == b"resumed\n"


def test_a_resume_drops_the_stop_before_the_first_node_run(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project, "minimal", {"nodes.check.command": f"cp {STATE_FILE} state-during-check.json"}
    )
    write_previous_run(project, "minimal", "check", "failure")
    resume_run(project)
    assert mask_durations(capsys.readouterr().out) == "check: pass\nEND · spent Ns\n"
    state_during_check = json.loads((project / "state-during-check.json").read_text())
    assert "stopped" not in state_during_check
    assert "reason" not in state_during_check


def test_a_refused_resume_keeps_the_copy_of_the_workflow_file(
    project: Path, written_run_record: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow_file = project / ".workgraph" / "workflows" / "gated.toml"
    write_workflow(project, "gated")
    write_previous_run(project, "gated", "approve", "gate")
    (written_run_record / "workflow.toml").write_bytes(workflow_file.read_bytes())
    write_workflow(project, "gated", {"nodes.approve.gate": "Ship it now?"})
    parked_record_bytes = read_directory_bytes(written_run_record)
    parked_state_bytes = (project / STATE_FILE).read_bytes()
    with pytest.raises(DecisionError) as raised:
        resume_run(project)
    assert str(raised.value) == (
        "the run is parked at gate 'approve'; pass --decision accept, reject"
    )
    assert capsys.readouterr().out == ""
    assert read_directory_bytes(written_run_record) == parked_record_bytes
    assert (project / STATE_FILE).read_bytes() == parked_state_bytes


def test_resume_refuses_an_undeclared_node_of_the_run_state_before_the_path_placeholders_and_the_decision(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run_record = write_previous_run(project, "gated", "approve", "gate")
    write_workflow_copy(run_record, "gated")
    write_workflow(
        project,
        "argument_lists",
        {"defaults.claude.arguments": ["{run_git_directory}"]},
        workflow_name="gated",
    )
    bytes_before = read_run_state_and_run_records_bytes(project)
    with pytest.raises(WorkflowError) as raised:
        resume_run(project, decision="drpo")
    assert str(raised.value) == (
        "gated: the workflow declares no node 'approve', which the stopped run needs;"
        " restore the node in the workflow file"
    )
    assert read_run_state_and_run_records_bytes(project) == bytes_before
    assert capsys.readouterr() == ("", "")


def test_resume_refuses_a_run_that_reached_end(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "minimal")
    write_ended_run(project, "minimal", "check")
    with pytest.raises(NothingToResume) as raised:
        resume_run(project)
    assert str(raised.value) == "the run reached END; nothing to resume"
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize(
    ("state_fields", "resume_arguments", "event_instruction"),
    [({}, {"instruction": "I"}, "I"), ({"instruction": "I"}, {}, None)],
    ids=["with-instruction", "without-instruction"],
)
def test_the_resume_event_carries_the_instruction_only_when_the_resume_has_one(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    state_fields: dict[str, str],
    resume_arguments: dict[str, Any],
    event_instruction: str | None,
) -> None:
    write_workflow(project, "broken")
    write_previous_run(project, "broken", "check", "failure", **state_fields)
    with pytest.raises(NodeFailure) as raised:
        resume_run(project, **resume_arguments)
    assert str(raised.value) == (
        "node 'check': spawn failure: [Errno 2] No such file or directory: 'workgraph-no-such-cmd'"
    )
    assert mask_durations(capsys.readouterr().out) == (
        "check: failure\nfailure at check · spent Ns\n"
    )
    assert read_project_state(project)["instruction"] == "I"
    [resume_event] = read_project_journal_events(project, "resume")
    assert resume_event.get("instruction") == event_instruction


def test_an_instruction_with_a_decision_whose_transition_targets_end_is_refused(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "gated")
    write_previous_run(project, "gated", "approve", "gate")
    parked_bytes = read_run_state_and_run_records_bytes(project)
    with pytest.raises(DecisionError) as raised:
        resume_run(project, decision="accept", instruction="I")
    assert str(raised.value) == (
        "the accept transition of gate 'approve' targets END; drop --instruction"
    )
    assert capsys.readouterr().out == ""
    assert read_run_state_and_run_records_bytes(project) == parked_bytes


@pytest.mark.parametrize(
    ("resume_arguments", "message"),
    [
        (
            {"decision": "accept", "feedback": "F", "instruction": "I"},
            "--decision accept does not take --feedback",
        ),
        ({"decision": "reject", "instruction": "I"}, "--decision reject requires --feedback"),
    ],
    ids=["accept-with-feedback", "reject-without-feedback"],
)
def test_the_feedback_errors_hold_with_an_instruction(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    resume_arguments: dict[str, Any],
    message: str,
) -> None:
    write_workflow(project, "gated")
    write_previous_run(project, "gated", "approve", "gate")
    parked_bytes = read_run_state_and_run_records_bytes(project)
    with pytest.raises(DecisionError) as raised:
        resume_run(project, **resume_arguments)
    assert str(raised.value) == message
    assert capsys.readouterr().out == ""
    assert read_run_state_and_run_records_bytes(project) == parked_bytes


def test_accept_with_an_instruction_ends_the_prompt_of_the_target_with_the_instruction(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "gated_agents")
    write_previous_run(
        project, "gated_agents", "approve", "gate", handoff=["plan", "Split the work in two."]
    )
    queue_responses(project, build_outcome_response("done"))
    resume_run(project, decision="accept", instruction="Apply ruling R.")
    assert mask_durations(capsys.readouterr().out) == (
        "approve: accept\nbuild: done\nEND · spent Ns\n"
    )
    assert read_node_run_file("build#1", "prompt", project) == (
        "input\n\n"
        "Handoff from plan:\nSplit the work in two.\n\n"
        "Instruction from the human:\nApply ruling R."
    )
    [resume_event] = read_project_journal_events(project, "resume")
    assert resume_event["decision"] == "accept"
    assert resume_event["feedback"] is None


def test_reject_with_an_instruction_ends_the_prompt_after_the_feedback_handoff(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "gated_agents")
    write_previous_run(
        project, "gated_agents", "approve", "gate", handoff=["plan", "Split the work in two."]
    )
    queue_responses(project, build_outcome_response("done"))
    with pytest.raises(Park):
        resume_run(project, decision="reject", feedback="F", instruction="I")
    assert mask_durations(capsys.readouterr().out) == (
        "approve: reject\nplan: done\napprove: parked\n"
        "parked at approve: Ship the plan? · spent Ns\ndecisions: accept, reject (--feedback)\nNo review material.\n"
    )
    assert read_node_run_file("plan#1", "prompt", project) == (
        "input\n\n"
        'Handoff from approve:\n{"received": "Split the work in two.", "feedback": "F"}\n\n'
        "Instruction from the human:\nI"
    )
    [resume_event] = read_project_journal_events(project, "resume")
    assert resume_event["decision"] == "reject"
    assert resume_event["feedback"] == "F"


@pytest.mark.parametrize(
    ("decision_options", "node_name", "handoff_block"),
    [
        pytest.param(
            {"decision": "accept"},
            "build",
            "Handoff from plan:\nSplit the work in two.",
            id="accept",
        ),
        pytest.param(
            {"decision": "reject", "feedback": "F"},
            "plan",
            'Handoff from approve:\n{"received": "Split the work in two.", "feedback": "F"}',
            id="reject",
        ),
    ],
)
def test_a_decision_without_an_instruction_ends_the_prompt_with_the_stored_instruction(
    project: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    decision_options: dict[str, Any],
    node_name: str,
    handoff_block: str,
) -> None:
    write_workflow(project, "gated_agents", {"nodes.plan.transitions.done": "END"})
    write_previous_run(
        project,
        "gated_agents",
        "approve",
        "gate",
        handoff=["plan", "Split the work in two."],
        instruction="Apply ruling R.",
    )
    queue_responses(project, build_outcome_response("done"))
    resume_run(project, **decision_options)
    assert mask_durations(capsys.readouterr().out) == (
        f"approve: {decision_options['decision']}\n{node_name}: done\nEND · spent Ns\n"
    )
    assert read_node_run_file(f"{node_name}#1", "prompt", project) == (
        f"input\n\n{handoff_block}\n\nInstruction from the human:\nApply ruling R."
    )
    [resume_event] = read_project_journal_events(project, "resume")
    assert "instruction" not in resume_event
    assert "instruction" not in read_project_state(project)


def test_a_resume_after_a_failure_ends_the_prompt_with_the_instruction(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "agents")
    write_previous_run(project, "agents", "plan", "failure", sessions={"plan": "plan-1"})
    queue_responses(project, build_outcome_response("done", session="plan-1"))
    resume_run(project, instruction="I")
    assert mask_durations(capsys.readouterr().out) == "plan: done\nEND · spent Ns\n"
    assert read_resumed_sessions(project) == ["plan-1"]
    assert read_spawn_prompts(project) == [
        "The run re-entered plan with no handoff.\n\nInstruction from the human:\nI"
    ]


def test_a_resume_after_an_interrupt_ends_the_prompt_with_the_instruction(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "rework")
    write_previous_run(
        project,
        "rework",
        "plan",
        "interrupted",
        sessions={"plan": "plan-1"},
        handoff=["plan", "Again."],
    )
    queue_responses(project, build_outcome_response("done", session="plan-1"))
    resume_run(project, instruction="I")
    assert mask_durations(capsys.readouterr().out) == "plan: done\nEND · spent Ns\n"
    assert read_spawn_prompts(project) == [
        "Handoff from plan:\nAgain.\n\nInstruction from the human:\nI"
    ]


def test_a_resume_with_an_add_on_the_soft_limit_after_a_budget_stop_ends_the_prompt_with_the_instruction(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "soft_handoff")
    write_previous_run(
        project,
        "soft_handoff",
        "build",
        "budget",
        spent_time=0.2,
        handoff=["plan", "Split the work in two."],
    )
    queue_responses(project, build_outcome_response("done"))
    resume_run(project, value_changes=[("add", "budget.time_soft", "1")], instruction="I")
    assert mask_durations(capsys.readouterr().out) == "build: done\nEND · spent Ns\n"
    assert read_node_run_file("build#1", "prompt", project) == (
        "input\n\nHandoff from plan:\nSplit the work in two.\n\nInstruction from the human:\nI"
    )
    [resume_event] = read_project_journal_events(project, "resume")
    assert (resume_event["changed_values"], resume_event["instruction"]) == (
        {"budget.time_soft": 1.1},
        "I",
    )


def test_the_fallback_of_a_resumed_spawn_ends_its_prompt_with_the_instruction(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "agents")
    write_previous_run(project, "agents", "plan", "failure", sessions={"plan": "plan-1"})
    queue_responses(project, "EXIT1", build_outcome_response("done"))
    resume_run(project, instruction="I")
    assert mask_durations(capsys.readouterr().out) == "plan: done\nEND · spent Ns\n"
    assert read_resumed_sessions(project) == ["plan-1", None]
    assert read_spawn_prompts(project) == [
        "The run re-entered plan with no handoff.\n\nInstruction from the human:\nI",
        "input\n\nInstruction from the human:\nI",
    ]
    assert read_node_run_file("plan#1", "prompt", project) == (
        "input\n\nInstruction from the human:\nI"
    )
    assert len(read_project_journal_events(project, "fallback")) == 1


def test_a_command_node_run_that_a_resume_enters_reads_the_instruction_from_its_file_and_passes_it_to_the_next_node_run(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project, "gated_reset", {"nodes.reset.command": "sh -c 'cat \"$WORKGRAPH_INSTRUCTION\"'"}
    )
    write_previous_run(project, "gated_reset", "approve", "gate")
    queue_responses(project, build_outcome_response("done"))
    resume_run(project, decision="accept", instruction="I")
    assert mask_durations(capsys.readouterr().out) == (
        "approve: accept\nreset: pass\ndesign: done\nsnapshot: pass\nEND · spent Ns\n"
    )
    assert read_node_run_file("reset#1", "stdout", project) == "I"
    assert read_node_run_file("reset#1", "instruction", project) == "I"
    assert read_node_run_file("design#1", "prompt", project) == (
        "input\n\nInstruction from the human:\nI"
    )
    assert "instruction" not in json.loads((project / "snapshot.json").read_text())
    assert not (project / RUN_STATE_DIR / "snapshot#1.instruction").exists()
    assert "instruction" not in read_project_state(project)


def test_a_command_node_runs_without_the_instruction_variable_when_the_run_state_holds_none(
    project: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WORKGRAPH_INSTRUCTION", "/tmp/x")
    run_workflow(
        "minimal",
        write_and_load_workflow(
            project,
            "minimal",
            {"nodes.check.command": "sh -c 'test -z \"${WORKGRAPH_INSTRUCTION+set}\"'"},
        ),
        "input",
        project,
    )
    assert mask_durations(capsys.readouterr().out) == "check: pass\nEND · spent Ns\n"
    assert not (project / RUN_STATE_DIR / "check#1.instruction").exists()


def test_a_map_node_delivers_the_instruction_to_every_fanned_out_node_run_and_drops_it_after_the_transition(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project, "gated_mixed_fan", {"nodes.lint.command": "sh -c 'cat \"$WORKGRAPH_INSTRUCTION\"'"}
    )
    write_previous_run(
        project, "gated_mixed_fan", "approve", "gate", handoff=["checks", "Both pass."]
    )
    queue_agent_responses(project, "reviewer", build_outcome_response("pass"))
    with pytest.raises(Park):
        resume_run(project, decision="reject", feedback="F", instruction="I")
    assert_rejected_fan_out_parks_after_checks(mask_durations(capsys.readouterr().out))
    assert read_node_run_file("review#1", "prompt", project) == (
        "input\n\n"
        'Handoff from approve:\n{"received": "Both pass.", "feedback": "F"}\n\n'
        "Instruction from the human:\nI"
    )
    assert read_node_run_file("lint#1", "stdout", project) == "I"
    assert read_node_run_file("lint#1", "instruction", project) == "I"
    assert "instruction" not in read_project_state(project)


@pytest.mark.parametrize(
    ("resume_arguments", "prompt"),
    [
        ({}, "input\n\nInstruction from the human:\nI"),
        ({"instruction": "J"}, "input\n\nInstruction from the human:\nJ"),
    ],
    ids=["kept", "replaced"],
)
def test_a_failure_keeps_the_instruction_until_a_resume_replaces_it(
    project: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    resume_arguments: dict[str, Any],
    prompt: str,
) -> None:
    write_workflow(project, "agents")
    write_previous_run(project, "agents", "plan", "failure", instruction="I")
    queue_responses(project, build_outcome_response("done"))
    resume_run(project, **resume_arguments)
    assert mask_durations(capsys.readouterr().out) == "plan: done\nEND · spent Ns\n"
    assert read_node_run_file("plan#1", "prompt", project) == prompt
    assert "instruction" not in read_project_state(project)


@pytest.mark.parametrize(
    ("overrides", "progress_output", "expected_handoff_block"),
    [
        pytest.param(
            {"nodes.reset.command": "false", "nodes.reset.transitions.fail": "design"},
            "approve: accept\nreset: fail\ndesign: done\nsnapshot: pass\nEND · spent Ns\n",
            "\n\nHandoff from reset:\nfalse\nexit 1 -> fail\n"
            "{run_record}/reset#1.stdout\n{run_record}/reset#1.stderr",
            id="fail-entry-with-the-output-handoff",
        ),
        pytest.param(
            {
                "nodes.reset.outcomes": [
                    {"name": "pass", "exit": 0, "handoff": "none"},
                    {"name": "fail", "exit": "catchall"},
                ]
            },
            "approve: accept\nreset: pass\ndesign: done\nsnapshot: pass\nEND · spent Ns\n",
            "",
            id="pass-entry-with-the-none-handoff",
        ),
    ],
)
def test_a_command_node_run_whose_outcome_entry_does_not_forward_drops_the_instruction(
    project: Path,
    fake_claude: None,
    written_run_record: Path,
    capsys: pytest.CaptureFixture[str],
    overrides: dict[str, object],
    progress_output: str,
    expected_handoff_block: str,
) -> None:
    write_workflow(project, "gated_reset", overrides)
    write_previous_run(project, "gated_reset", "approve", "gate")
    queue_responses(project, build_outcome_response("done"))
    resume_run(project, decision="accept", instruction="I")
    assert mask_durations(capsys.readouterr().out) == progress_output
    assert read_node_run_file(
        "design#1", "prompt", project
    ) == "input" + expected_handoff_block.format(run_record=written_run_record)
    assert "instruction" not in read_project_state(project)


def test_a_command_node_run_that_ends_with_pass_into_end_drops_the_instruction(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "gated_probe", {"nodes.probe.command": "true"})
    write_previous_run(project, "gated_probe", "approve", "gate")
    resume_run(project, decision="reject", feedback="F", instruction="I")
    assert mask_durations(capsys.readouterr().out) == (
        "approve: reject\nprobe: pass\nEND · spent Ns\n"
    )
    assert read_node_run_file("probe#1", "instruction", project) == "I"
    assert "instruction" not in read_project_state(project)


def test_a_re_entered_agent_node_resumes_its_latest_agent_session(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    queue_responses(
        project,
        build_outcome_response("done", session="plan-1"),
        build_outcome_response("rework", handoff="Redo the plan.", session="build-1"),
        build_outcome_response("done", session="plan-2"),
        build_outcome_response("done", session="build-2"),
    )
    run_workflow("pair", write_and_load_workflow(project, "pair"), "input", project)
    assert mask_durations(capsys.readouterr().out) == (
        "plan: done\nbuild: rework\nplan: done\nbuild: done\nEND · spent Ns\n"
    )
    assert read_resumed_sessions(project) == [None, None, "plan-1", "build-1"]
    assert read_spawn_prompts(project) == [
        "input",
        "input",
        "Handoff from build:\nRedo the plan.",
        "The run re-entered build with no handoff.",
    ]
    assert find_event(project, "plan#2", "start")["session"] == "plan-1"
    assert find_event(project, "build#2", "start")["session"] == "build-1"
    assert [event["session"] for event in read_project_journal_events(project, "end")] == [
        "plan-1",
        "build-1",
        "plan-2",
        "build-2",
    ]
    state = read_project_state(project)
    assert state["sessions"] == {"plan": "plan-2", "build": "build-2"}
    assert state["session_costs"] == {"plan": 0.0, "build": 0.0}


@pytest.mark.parametrize(
    ("second_session", "stop_line", "spent_cost"),
    [("plan-1", "END · spent Ns · $0.75", 0.75), ("plan-2", "END · spent Ns · $1.25", 1.25)],
    ids=["plan-1", "plan-2"],
)
def test_a_resumed_agent_session_counts_only_its_new_cost(
    project: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    second_session: str,
    stop_line: str,
    spent_cost: float,
) -> None:
    queue_responses(
        project,
        build_outcome_response("rework", cost=0.5, session="plan-1"),
        build_outcome_response("done", cost=0.75, session=second_session),
    )
    run_workflow("rework", write_and_load_workflow(project, "rework"), "input", project)
    assert mask_durations(capsys.readouterr().out) == (f"plan: rework\nplan: done\n{stop_line}\n")
    state = read_project_state(project)
    assert state["spent_cost"] == spent_cost
    assert state["session_costs"] == {"plan": 0.75}


def test_a_failed_resume_falls_back_to_one_fresh_spawn(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    queue_responses(project, *FALLBACK_RESPONSES)
    run_workflow("rework", write_and_load_workflow(project, "rework"), "input", project)
    assert mask_durations(capsys.readouterr().out) == (
        "plan: rework\nplan: done\nEND · spent Ns · $0.95\n"
    )
    assert read_resumed_sessions(project) == [None, "plan-1", None]
    assert read_spawn_prompts(project) == [
        "input",
        "Handoff from plan:\nAgain.",
        "input\n\nHandoff from plan:\nAgain.",
    ]
    assert read_node_run_file("plan#2", "prompt", project) == "input\n\nHandoff from plan:\nAgain."
    assert [
        (event["node"], event["error"])
        for event in read_project_journal_events(project, "fallback")
    ] == [("plan#2", "node 'plan': agent exited with code 1")]
    resumed_spawn_stdout = read_node_run_file("plan#2", "resume.stdout", project)
    [resumed_spawn_line] = resumed_spawn_stdout.splitlines()
    assert resumed_spawn_stdout == f"{resumed_spawn_line}\n"
    assert json.loads(resumed_spawn_line) == {
        "type": "result",
        "is_error": False,
        "structured_output": {"outcome": "done"},
        "total_cost_usd": 0.45,
        "session_id": "plan-1",
    }
    assert read_node_run_file("plan#2", "resume.stderr", project) == ""
    state = read_project_state(project)
    assert state["visits"] == {"plan": 2}
    assert state["sessions"] == {"plan": "plan-2"}
    assert state["spent_cost"] == 0.95
    assert state["session_costs"] == {"plan": 0.5}
    assert state["spent_time"] == AtLeastSeconds(0.4)


def test_a_failed_fallback_counts_both_spawns_and_stores_the_fresh_agent_session(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    queue_responses(
        project,
        *FALLBACK_RESPONSES[:2],
        "\t".join([build_outcome_response("done", cost=0.3, session="plan-2"), "EXIT2"]),
    )
    with pytest.raises(NodeFailure) as raised:
        run_workflow("rework", write_and_load_workflow(project, "rework"), "input", project)
    assert str(raised.value) == "node 'plan': agent exited with code 2"
    assert mask_durations(capsys.readouterr().out) == (
        "plan: rework\nplan: failure\nfailure at plan · spent Ns · $0.75\n"
    )
    assert find_event(project, "plan#2", "end")["cost"] == pytest.approx(0.55)
    state = read_project_state(project)
    assert state["spent_cost"] == pytest.approx(0.75)
    assert state["session_costs"] == {"plan": pytest.approx(0.3)}
    assert state["sessions"] == {"plan": "plan-2"}


def test_a_failed_fresh_spawn_after_a_fallback_stops_the_run(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    queue_responses(
        project,
        build_outcome_response("rework", handoff="Again.", session="plan-1"),
        "EXIT1",
        "EXIT2",
    )
    with pytest.raises(NodeFailure) as raised:
        run_workflow("rework", write_and_load_workflow(project, "rework"), "input", project)
    assert str(raised.value) == "node 'plan': agent exited with code 2"
    assert mask_durations(capsys.readouterr().out) == (
        "plan: rework\nplan: failure\nfailure at plan · spent Ns\n"
    )
    assert read_resumed_sessions(project) == [None, "plan-1", None]
    assert [event["event"] for event in read_project_journal(project)[3:]] == [
        "start",
        "fallback",
        "end",
        "stop",
    ]
    assert "session" not in find_event(project, "plan#2", "end")
    assert read_project_state(project).get("sessions", {}) == {}


def test_the_fallback_event_omits_the_agent_error_message_that_the_failure_of_the_fresh_spawn_carries(
    project: Path, fake_copilot: None, capsys: pytest.CaptureFixture[str]
) -> None:
    error_response = build_copilot_error_response(
        "400 The response was filtered due to the prompt triggering the content management policy."
    )
    queue_responses(
        project, build_copilot_response("rework", "Again."), error_response, error_response
    )
    failure_message = (
        "node 'plan': agent exited with code 1: 400 The response was filtered due to the prompt"
        " triggering the content management policy."
    )
    workflow = write_and_load_workflow(project, "rework", {"defaults.harness": "copilot"})
    with pytest.raises(NodeFailure) as raised:
        run_workflow("rework", workflow, "input", project)
    assert str(raised.value) == failure_message
    assert read_masked_output(capsys) == (
        "plan: rework\nplan: failure\nfailure at plan · spent Ns\n",
        "",
    )
    assert [
        [argument for argument in argv if argument.startswith("--resume")]
        for argv in read_spawn_argv(project, "copilot")
    ] == [[], ["--resume=copilot-session-1"], []]
    assert read_journal_events(project)[4:] == [
        {"event": "fallback", "node": "plan#2", "error": "node 'plan': agent exited with code 1"},
        {
            "event": "end",
            "node": "plan#2",
            "failure": failure_message,
            "handoff": None,
            "target": None,
            "map": None,
            "cost": 0,
            "session": "copilot-session-1",
            "spent_time": ANY_SPENT_SECONDS,
            "spent_cost": 0,
        },
        build_stop_event("failure", "plan", message=failure_message),
    ]
    state = read_project_state(project)
    assert state["stopped"] == "failure"
    assert state["reason"] == failure_message
    assert state["visits"] == {"plan": 1}
    assert state["sessions"] == {"plan": "copilot-session-1"}


def test_a_failed_node_run_stores_the_agent_session_its_stdout_names(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    queue_responses(project, "\t".join([build_claude_session_event("plan-1"), "EXIT2"]))
    with pytest.raises(NodeFailure) as raised:
        run_workflow("agents", write_and_load_workflow(project, "agents"), "input", project)
    assert str(raised.value) == "node 'plan': agent exited with code 2"
    assert mask_durations(capsys.readouterr().out) == "plan: failure\nfailure at plan · spent Ns\n"
    assert find_event(project, "plan#1", "end")["session"] == "plan-1"
    assert read_project_state(project)["sessions"] == {"plan": "plan-1"}


def test_run_stores_the_previous_session_cost_plus_the_cost_of_a_resumed_spawn_with_an_error_result(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    queue_responses(
        project,
        build_outcome_response("rework", cost=0.5, session="plan-1"),
        '{"type": "result", "is_error": true, "total_cost_usd": 0.7, "session_id": "plan-1"}',
    )
    with pytest.raises(NodeFailure) as raised:
        run_workflow("rework", write_and_load_workflow(project, "rework"), "input", project)
    assert str(raised.value) == "node 'plan': agent reported an error"
    assert mask_durations(capsys.readouterr().out) == (
        "plan: rework\nplan: failure\nfailure at plan · spent Ns · $0.70\n"
    )
    state = read_project_state(project)
    assert state["spent_cost"] == pytest.approx(0.7)
    assert state["session_costs"] == {"plan": pytest.approx(0.7)}
    assert state["sessions"] == {"plan": "plan-1"}


def test_an_interrupted_node_run_stores_the_agent_session_its_stdout_names(
    project: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    queue_responses(project, "\t".join([build_claude_session_event("plan-1"), "INTERRUPT"]))
    with pytest.raises(KeyboardInterrupt):
        run_workflow("agents", write_and_load_workflow(project, "agents"), "input", project)
    assert mask_durations(capsys.readouterr().out) == "interrupted at plan · spent Ns\n"
    state = read_project_state(project)
    assert state["stopped"] == "interrupted"
    assert state["sessions"] == {"plan": "plan-1"}
    assert state["session_costs"] == {"plan": 0.0}


def test_a_fresh_node_run_cut_before_its_stdout_names_an_agent_session_stores_none(
    project: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    queue_responses(project, "INTERRUPT")
    with pytest.raises(KeyboardInterrupt):
        run_workflow("agents", write_and_load_workflow(project, "agents"), "input", project)
    assert mask_durations(capsys.readouterr().out) == "interrupted at plan · spent Ns\n"
    assert read_project_state(project).get("sessions", {}) == {}


def test_a_node_run_cut_before_its_stdout_names_an_agent_session_stores_the_resumed_one(
    project: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    queue_responses(
        project,
        build_outcome_response("rework", handoff="Again.", session="plan-1"),
        "INTERRUPT",
    )
    with pytest.raises(KeyboardInterrupt):
        run_workflow("rework", write_and_load_workflow(project, "rework"), "input", project)
    assert mask_durations(capsys.readouterr().out) == (
        "plan: rework\ninterrupted at plan · spent Ns\n"
    )
    state = read_project_state(project)
    assert state["stopped"] == "interrupted"
    assert state["handoff"] == ["plan", "Again."]
    assert state["sessions"] == {"plan": "plan-1"}


@pytest.mark.parametrize(
    ("interrupted_session", "stored_session_cost"),
    [("plan-1", 0.5), ("plan-2", 0)],
    ids=["plan-1", "plan-2"],
)
def test_an_interruption_keeps_the_session_cost_only_of_the_resumed_agent_session(
    project: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    interrupted_session: str,
    stored_session_cost: float,
) -> None:
    queue_responses(
        project,
        build_outcome_response("rework", cost=0.5, session="plan-1"),
        "\t".join([build_claude_session_event(interrupted_session), "INTERRUPT"]),
    )
    with pytest.raises(KeyboardInterrupt):
        run_workflow("rework", write_and_load_workflow(project, "rework"), "input", project)
    assert mask_durations(capsys.readouterr().out) == (
        "plan: rework\ninterrupted at plan · spent Ns · $0.50\n"
    )
    state = read_project_state(project)
    assert state["spent_cost"] == 0.5
    assert state["sessions"] == {"plan": interrupted_session}
    assert state["session_costs"] == {"plan": stored_session_cost}


def test_an_interruption_during_an_outcome_request_stores_the_session_it_resumed(
    project: Path,
    fake_copilot: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    workflow = write_and_load_workflow(project, "agents", {"defaults.harness": "copilot"})
    # A usage checkpoint of 50 billion nano AI units is $0.50, and one of 80 billion is $0.80.
    no_outcome_events: list[dict[str, Any]] = [
        {"type": "session.usage_checkpoint", "data": {"totalNanoAiu": 50_000_000_000}},
        {"type": "assistant.message", "data": {"content": "Still working."}},
        {"type": "result", "sessionId": "c1", "exitCode": 0},
    ]
    done_events: list[dict[str, Any]] = [
        {"type": "session.usage_checkpoint", "data": {"totalNanoAiu": 80_000_000_000}},
        {"type": "assistant.message", "data": {"content": '{"outcome": "done"}'}},
        {"type": "result", "sessionId": "c1", "exitCode": 0},
    ]
    queue_responses(
        project,
        "\t".join(map(json.dumps, no_outcome_events)),
        "INTERRUPT",
        "\t".join(map(json.dumps, done_events)),
    )
    with pytest.raises(KeyboardInterrupt):
        run_workflow("agents", workflow, "input", project)
    assert mask_durations(capsys.readouterr().out) == "interrupted at plan · spent Ns\n"
    assert read_journal_events(project)[2:] == [
        {
            "event": "outcome_request",
            "node": "plan#1",
            "error": "node 'plan': agent reported no outcome from ['done']",
            "session": "c1",
        },
        build_stop_event("interrupted", "plan", message="node 'plan': interrupted"),
    ]
    state = read_project_state(project)
    assert state["stopped"] == "interrupted"
    assert state["sessions"] == {"plan": "c1"}
    assert state["session_costs"] == {"plan": 0.5}
    resume_run(project)
    assert mask_durations(capsys.readouterr().out) == "plan: done\nEND · spent Ns · $0.30\n"
    _, outcome_request_argv, resumed_argv = read_spawn_argv(project, "copilot")
    assert outcome_request_argv[-1] == resumed_argv[-1] == "--resume=c1"
    assert read_spawn_prompts(project, "copilot")[2] == "The run re-entered plan with no handoff."
    assert find_event(project, "plan#2", "start")["session"] == "c1"
    assert find_event(project, "plan#2", "end")["session"] == "c1"
    assert read_project_journal_events(project, "fallback") == []
    state = read_project_state(project)
    assert state["spent_cost"] == pytest.approx(0.3)
    assert state["sessions"] == {"plan": "c1"}
    assert state["session_costs"] == {"plan": 0.8}


def test_an_interruption_during_an_outcome_request_after_a_fallback_stores_the_fresh_agent_session(
    project: Path,
    fake_copilot: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    workflow = write_and_load_workflow(project, "rework", {"defaults.harness": "copilot"})
    # A usage checkpoint of 50 billion nano AI units is $0.50.
    rework_response = build_copilot_session_response(
        "s1", 50_000_000_000, '{"outcome": "rework", "handoff": "Again."}'
    )
    no_outcome_response = build_copilot_session_response("s2", 70_000_000_000, "Still working.")
    # A Copilot event that names no session.
    unnamed_session_event = {"type": "assistant.message", "data": {"content": "Checking."}}
    queue_responses(
        project,
        rework_response,
        "EXIT1",
        no_outcome_response,
        f"{json.dumps(unnamed_session_event)}\tINTERRUPT",
        build_copilot_session_response("s2", 90_000_000_000, '{"outcome": "done"}'),
    )
    with pytest.raises(KeyboardInterrupt):
        run_workflow("rework", workflow, "input", project)
    assert read_masked_output(capsys) == (
        "plan: rework\ninterrupted at plan · spent Ns · $0.50\n",
        "",
    )
    assert read_journal_events(project)[3:] == [
        {
            "event": "start",
            "node": "plan#2",
            "kind": "agent",
            "harness": "copilot",
            "handoff": {"source": "plan", "text": "Again."},
            "session": "s1",
        },
        {"event": "fallback", "node": "plan#2", "error": "node 'plan': agent exited with code 1"},
        {
            "event": "outcome_request",
            "node": "plan#2",
            "error": "node 'plan': agent reported no outcome from ['done', 'rework']",
            "session": "s2",
        },
        build_stop_event("interrupted", "plan", 0.5, message="node 'plan': interrupted"),
    ]
    assert sorted(path.name for path in find_run_record(project).glob("plan#2.*")) == [
        "plan#2.no-outcome.prompt",
        "plan#2.no-outcome.stderr",
        "plan#2.no-outcome.stdout",
        "plan#2.prompt",
        "plan#2.resume.stderr",
        "plan#2.resume.stdout",
        "plan#2.stderr",
        "plan#2.stdout",
    ]
    assert read_node_run_file("plan#2", "resume.stdout", project) == ""
    assert read_node_run_file("plan#2", "no-outcome.prompt", project) == (
        "input\n\nHandoff from plan:\nAgain."
    )
    assert [
        json.loads(line)
        for line in read_node_run_file("plan#2", "no-outcome.stdout", project).splitlines()
    ] == [json.loads(line) for line in no_outcome_response.split("\t")]
    assert read_node_run_file("plan#2", "prompt", project) == OUTCOME_REQUEST_MESSAGE
    assert json.loads(read_node_run_file("plan#2", "stdout", project)) == unnamed_session_event
    state = read_project_state(project)
    assert (state["stopped"], state["node"]) == ("interrupted", "plan")
    assert state["handoff"] == ["plan", "Again."]
    assert state["visits"] == {"plan": 1}
    assert state["spent_cost"] == 0.5
    assert state["sessions"] == {"plan": "s2"}
    assert state["session_costs"] == {"plan": 0.7}
    resume_run(project)
    assert read_masked_output(capsys) == ("plan: done\nEND · spent Ns · $0.70\n", "")
    assert [
        [argument for argument in argv if argument.startswith("--resume")]
        for argv in read_spawn_argv(project, "copilot")
    ] == [[], ["--resume=s1"], [], ["--resume=s2"], ["--resume=s2"]]
    assert read_spawn_prompts(project, "copilot") == [
        "input",
        "Handoff from plan:\nAgain.",
        "input\n\nHandoff from plan:\nAgain.",
        OUTCOME_REQUEST_MESSAGE,
        "Handoff from plan:\nAgain.",
    ]
    assert find_event(project, "plan#3", "start")["session"] == "s2"
    end_event = find_event(project, "plan#3", "end")
    assert (end_event["outcome"], end_event["session"]) == ("done", "s2")
    # The session s2 holds $0.70 before plan#3, and the spawn of plan#3 reports $0.90.
    assert end_event["cost"] == pytest.approx(0.2)
    assert len(read_project_journal_events(project, "fallback")) == 1
    state = read_project_state(project)
    assert state["node"] == "END"
    assert state["visits"] == {"plan": 2}
    assert state["spent_cost"] == pytest.approx(0.7)
    assert state["sessions"] == {"plan": "s2"}
    assert state["session_costs"] == {"plan": 0.9}


def test_a_second_run_starts_its_first_node_run_fresh(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_ended_run(project, "agents", "plan", sessions={"plan": "plan-1"})
    queue_responses(project, build_outcome_response("done"))
    run_workflow("agents", write_and_load_workflow(project, "agents"), "input", project)
    assert mask_durations(capsys.readouterr().out) == "plan: done\nEND · spent Ns\n"
    assert read_resumed_sessions(project) == [None]
    assert read_spawn_prompts(project) == ["input"]


@pytest.mark.parametrize(
    ("state_fields", "prompt"),
    [
        ({}, "The run re-entered plan with no handoff."),
        ({"handoff": ["plan", "Again."]}, "Handoff from plan:\nAgain."),
    ],
    ids=["no-handoff", "handoff"],
)
def test_a_resume_resumes_the_stored_agent_session(
    project: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    state_fields: dict[str, Any],
    prompt: str,
) -> None:
    write_workflow(project, "rework")
    write_previous_run(
        project, "rework", "plan", "interrupted", sessions={"plan": "plan-1"}, **state_fields
    )
    queue_responses(project, build_outcome_response("done", session="plan-1"))
    resume_run(project)
    assert mask_durations(capsys.readouterr().out) == "plan: done\nEND · spent Ns\n"
    assert read_resumed_sessions(project) == ["plan-1"]
    assert read_spawn_prompts(project) == [prompt]
    assert find_event(project, "plan#1", "start")["session"] == "plan-1"
    assert read_project_journal_events(project, "fallback") == []


@pytest.mark.parametrize(
    ("stored_session_cost", "stop_line", "spent_cost"),
    [(0.5, "END · spent Ns · $0.75", 0.75), (0, "END · spent Ns · $1.25", 1.25)],
    ids=["0.5", "0"],
)
def test_a_resume_counts_the_cost_of_the_resumed_spawn_above_the_stored_session_cost(
    project: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    stored_session_cost: float,
    stop_line: str,
    spent_cost: float,
) -> None:
    write_workflow(project, "rework")
    write_previous_run(
        project,
        "rework",
        "plan",
        "interrupted",
        sessions={"plan": "plan-1"},
        spent_cost=0.5,
        session_costs={"plan": stored_session_cost},
    )
    queue_responses(project, build_outcome_response("done", cost=0.75, session="plan-1"))
    resume_run(project)
    assert mask_durations(capsys.readouterr().out) == f"plan: done\n{stop_line}\n"
    state = read_project_state(project)
    assert state["spent_cost"] == spent_cost
    assert state["session_costs"] == {"plan": 0.75}


def test_fanned_out_agent_nodes_resume_their_own_agent_sessions(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "gated_fan_agents")
    write_previous_run(
        project,
        "gated_fan_agents",
        "approve",
        "gate",
        sessions={"lint": "lint-1", "review": "review-1"},
    )
    queue_agent_responses(project, "linter", build_outcome_response("pass", session="lint-2"))
    queue_agent_responses(project, "reviewer", build_outcome_response("pass", session="review-2"))
    with pytest.raises(Park):
        resume_run(project, decision="reject", feedback="Again.")
    assert_rejected_fan_out_parks_after_checks(mask_durations(capsys.readouterr().out))
    assert {
        find_flag_value(argv, "--agent"): find_flag_value(argv, "--resume")
        for argv in read_spawn_argv(project)
    } == {"linter": "lint-1", "reviewer": "review-1"}
    assert read_spawn_prompts(project) == [
        'Handoff from approve:\n{"received": null, "feedback": "Again."}',
        'Handoff from approve:\n{"received": null, "feedback": "Again."}',
    ]
    assert read_project_state(project)["sessions"] == {"lint": "lint-2", "review": "review-2"}


def test_a_resumed_spawn_killed_at_the_hard_time_limit_gives_the_budget_stop(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "rework_hard_limit")
    write_previous_run(
        project,
        "rework_hard_limit",
        "plan",
        "interrupted",
        sessions={"plan": "plan-1"},
        handoff=["plan", "Again."],
    )
    queue_responses(project, "SLEEP10")
    with pytest.raises(BudgetStop) as raised:
        resume_run(project)
    assert str(raised.value) == "node 'plan': budget.time_hard of 0.3 s reached"
    assert mask_durations(capsys.readouterr().out) == (
        "plan: failure\nplan: budget\nbudget at plan · spent Ns\n"
    )
    assert read_resumed_sessions(project) == ["plan-1"]
    assert read_project_journal_events(project, "fallback") == []
    assert find_event(project, "plan#1", "end")["session"] == "plan-1"
    assert read_project_state(project)["sessions"] == {"plan": "plan-1"}


def test_a_cut_node_run_is_resumed_from_the_agent_session_its_stdout_names(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_cut_agents_run(project)
    queue_responses(project, build_outcome_response("done"))
    resume_run(project)
    assert mask_durations(capsys.readouterr().out) == "plan: done\nEND · spent Ns\n"
    assert read_resumed_sessions(project) == ["plan-1"]
    assert read_spawn_prompts(project) == ["The run re-entered plan with no handoff."]
    assert find_event(project, "plan#2", "start")["session"] == "plan-1"
    assert read_project_journal_events(project, "fallback") == []
    assert read_project_state(project)["session_costs"] == {"plan": 0.0}


def test_a_stored_agent_session_wins_over_the_one_the_stdout_names(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_cut_agents_run(project, sessions={"plan": "plan-0"})
    queue_responses(project, build_outcome_response("done"))
    resume_run(project)
    assert mask_durations(capsys.readouterr().out) == "plan: done\nEND · spent Ns\n"
    assert read_resumed_sessions(project) == ["plan-0"]


def test_an_ended_node_run_without_a_stored_agent_session_starts_fresh(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "agents")
    write_previous_run(project, "agents", "plan", "failure", node_runs={"plan": 1})
    write_cut_node_run(project, "plan#1", PLAN_1_SESSION_EVENT_STDOUT)
    append_events(
        project, build_end_event("plan#1", 3, failure="node 'plan': agent exited with code 2")
    )
    queue_responses(project, build_outcome_response("done"))
    resume_run(project)
    assert mask_durations(capsys.readouterr().out) == "plan: done\nEND · spent Ns\n"
    assert read_resumed_sessions(project) == [None]
    assert read_spawn_prompts(project) == ["input"]


@pytest.mark.parametrize(
    ("cut_session", "stop_line", "spent_cost"),
    [("plan-1", "END · spent Ns · $0.75", 0.75), ("plan-2", "END · spent Ns · $1.25", 1.25)],
    ids=["plan-1", "plan-2"],
)
def test_a_read_agent_session_keeps_the_session_cost_only_of_the_one_the_cut_node_run_resumed(
    project: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    cut_session: str,
    stop_line: str,
    spent_cost: float,
) -> None:
    write_cut_rework_run(project, build_claude_session_event(cut_session).encode() + b"\n")
    queue_responses(project, build_outcome_response("done", cost=0.75, session=cut_session))
    resume_run(project)
    assert mask_durations(capsys.readouterr().out) == f"plan: done\n{stop_line}\n"
    assert read_resumed_sessions(project) == [cut_session]
    assert read_project_state(project)["spent_cost"] == spent_cost


def test_the_agent_session_of_a_cut_first_node_run_starts_with_no_session_cost(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_cut_agents_run(project, session_costs={"plan": 0.5})
    queue_responses(project, build_outcome_response("done", cost=0.75, session="plan-1"))
    resume_run(project)
    assert mask_durations(capsys.readouterr().out) == "plan: done\nEND · spent Ns · $0.75\n"
    assert read_project_state(project)["spent_cost"] == 0.75
    assert read_resumed_sessions(project) == ["plan-1"]


@pytest.mark.parametrize(
    "keeps_start_event", [True, False], ids=["start-event-kept", "start-event-removed"]
)
def test_a_cut_node_run_without_a_stdout_file_starts_fresh(
    project: Path,
    fake_claude: None,
    written_run_record: Path,
    capsys: pytest.CaptureFixture[str],
    keeps_start_event: bool,
) -> None:
    if keeps_start_event:
        write_cut_agents_run(project, None)
    else:
        write_workflow(project, "agents")
        write_previous_run(project, "agents", "plan", "interrupted", node_runs={"plan": 1})
        (written_run_record / "plan#1.stdout").unlink()
    queue_responses(project, build_outcome_response("done"))
    resume_run(project)
    assert mask_durations(capsys.readouterr().out) == "plan: done\nEND · spent Ns\n"
    assert read_resumed_sessions(project) == [None]


def test_a_cut_node_run_whose_stdout_is_not_utf_8_starts_fresh(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_cut_agents_run(project, PLAN_1_SESSION_EVENT_STDOUT + b"\xff\n")
    queue_responses(project, build_outcome_response("done"))
    resume_run(project)
    assert mask_durations(capsys.readouterr().out) == "plan: done\nEND · spent Ns\n"
    assert read_resumed_sessions(project) == [None]


def test_a_cut_node_run_is_resumed_from_the_valid_lines_of_its_stdout(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_cut_agents_run(
        project, b"not json\n" + PLAN_1_SESSION_EVENT_STDOUT + b'{"type": "assistant", "mess'
    )
    queue_responses(project, build_outcome_response("done"))
    resume_run(project)
    assert mask_durations(capsys.readouterr().out) == "plan: done\nEND · spent Ns\n"
    assert read_resumed_sessions(project) == ["plan-1"]


def test_resume_falls_back_to_one_fresh_spawn_when_the_spawn_that_resumes_a_read_agent_session_exits_1(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_cut_agents_run(project)
    queue_responses(project, "EXIT1", build_outcome_response("done"))
    resume_run(project)
    assert mask_durations(capsys.readouterr().out) == "plan: done\nEND · spent Ns\n"
    assert read_resumed_sessions(project) == ["plan-1", None]
    assert read_spawn_prompts(project) == ["The run re-entered plan with no handoff.", "input"]
    assert len(read_project_journal_events(project, "fallback")) == 1


@pytest.mark.parametrize("journal_line", [b"not json", b"\xff"], ids=["not json", "not utf-8"])
def test_an_unreadable_journal_starts_the_node_run_fresh(
    project: Path,
    fake_claude: None,
    written_run_record: Path,
    capsys: pytest.CaptureFixture[str],
    journal_line: bytes,
) -> None:
    write_cut_agents_run(project)
    with (written_run_record / "journal.jsonl").open("ab") as journal_file:
        journal_file.write(journal_line + b"\n")
    queue_responses(project, build_outcome_response("done"))
    resume_run(project)
    assert mask_durations(capsys.readouterr().out) == "plan: done\nEND · spent Ns\n"
    assert read_resumed_sessions(project) == [None]


@pytest.mark.parametrize(
    "journal_line",
    ["7", '{"node": "plan#1"}', '{"node": "plan#1", "event": []}'],
    ids=["not an object", "no event kind", "event kind is a list"],
)
def test_a_resume_resumes_the_agent_session_past_a_journal_line_that_is_no_event(
    project: Path,
    fake_claude: None,
    written_run_record: Path,
    capsys: pytest.CaptureFixture[str],
    journal_line: str,
) -> None:
    write_cut_agents_run(project)
    with (written_run_record / "journal.jsonl").open("a") as journal_file:
        journal_file.write(journal_line + "\n")
    queue_responses(project, build_outcome_response("done"))
    resume_run(project)
    assert mask_durations(capsys.readouterr().out) == "plan: done\nEND · spent Ns\n"
    assert read_resumed_sessions(project) == ["plan-1"]


@pytest.mark.parametrize("stdout", [b"", None, b"\xff\n"], ids=["empty", "missing", "not utf-8"])
def test_a_cut_node_run_whose_stdout_names_no_agent_session_is_resumed_from_the_one_it_resumed(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str], stdout: bytes | None
) -> None:
    write_cut_rework_run(project, stdout, handoff=["plan", "Again."])
    queue_responses(project, build_outcome_response("done", cost=0.75, session="plan-1"))
    resume_run(project)
    assert mask_durations(capsys.readouterr().out) == "plan: done\nEND · spent Ns · $0.75\n"
    assert read_resumed_sessions(project) == ["plan-1"]
    assert read_spawn_prompts(project) == ["Handoff from plan:\nAgain."]
    assert read_project_state(project)["spent_cost"] == 0.75


@pytest.mark.parametrize("session", [7, ""], ids=["number", "empty"])
def test_a_cut_node_run_whose_start_event_session_is_not_a_non_empty_string_starts_fresh(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str], session: int | str
) -> None:
    write_cut_rework_run(project, b"", session=session, handoff=["plan", "Again."])
    queue_responses(project, build_outcome_response("done"))
    resume_run(project)
    assert mask_durations(capsys.readouterr().out) == "plan: done\nEND · spent Ns · $0.50\n"
    assert read_resumed_sessions(project) == [None]
    assert read_spawn_prompts(project) == ["input\n\nHandoff from plan:\nAgain."]


def test_a_cut_node_run_that_fell_back_and_names_no_agent_session_starts_fresh(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_cut_rework_run(project, b"", handoff=["plan", "Again."])
    append_events(
        project,
        build_event("fallback", 3, node="plan#2", error="node 'plan': agent exited with code 1"),
    )
    queue_responses(project, build_outcome_response("done"))
    resume_run(project)
    assert mask_durations(capsys.readouterr().out) == "plan: done\nEND · spent Ns · $0.50\n"
    assert read_resumed_sessions(project) == [None]
    assert read_spawn_prompts(project) == ["input\n\nHandoff from plan:\nAgain."]


def test_a_cut_node_run_is_resumed_from_the_agent_session_of_a_start_event_after_its_fallback(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_cut_rework_run(project, b"", handoff=["plan", "Again."])
    append_events(
        project,
        build_event("fallback", 3, node="plan#2", error="node 'plan': agent exited with code 1"),
        build_start_event("plan#2", 4, kind="agent", harness="claude", session="plan-9"),
    )
    queue_responses(project, build_outcome_response("done"))
    resume_run(project)
    assert mask_durations(capsys.readouterr().out) == "plan: done\nEND · spent Ns · $0.50\n"
    assert read_resumed_sessions(project) == ["plan-9"]


def test_a_cut_outcome_request_is_resumed_from_the_session_of_its_event(
    project: Path, fake_copilot: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "agents", {"defaults.harness": "copilot"})
    write_previous_run(project, "agents", "plan", node_runs={"plan": 1})
    append_events(
        project,
        build_start_event("plan#1", 2, kind="agent", harness="copilot"),
        build_event(
            "outcome_request",
            3,
            node="plan#1",
            error="node 'plan': agent reported no outcome from ['done']",
            session="c1",
        ),
    )
    (find_run_record(project) / "plan#1.stdout").write_bytes(b"")
    done_events: list[dict[str, Any]] = [
        {"type": "assistant.message", "data": {"content": '{"outcome": "done"}'}},
        {"type": "result", "sessionId": "c1", "exitCode": 0},
    ]
    queue_responses(project, "\t".join(map(json.dumps, done_events)))
    resume_run(project)
    assert mask_durations(capsys.readouterr().out) == "plan: done\nEND · spent Ns\n"
    [resumed_argv] = read_spawn_argv(project, "copilot")
    assert resumed_argv[-1] == "--resume=c1"
    assert read_spawn_prompts(project, "copilot") == ["The run re-entered plan with no handoff."]
    assert find_event(project, "plan#2", "start")["session"] == "c1"
    assert find_event(project, "plan#2", "end")["session"] == "c1"
    assert read_project_journal_events(project, "fallback") == []
    assert read_project_state(project)["sessions"] == {"plan": "c1"}


@pytest.mark.parametrize(
    ("stdout", "resumed_session"),
    [(b"", "plan-2"), (build_claude_session_event("plan-3").encode() + b"\n", "plan-3")],
    ids=["empty", "names-another-session"],
)
def test_a_cut_outcome_request_after_a_fallback_is_resumed_with_no_session_cost(
    project: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    stdout: bytes,
    resumed_session: str,
) -> None:
    write_cut_rework_run(project, stdout, handoff=["plan", "Again."])
    append_events(
        project,
        build_event("fallback", 3, node="plan#2", error="node 'plan': agent exited with code 1"),
        build_event(
            "outcome_request",
            4,
            node="plan#2",
            error="node 'plan': agent reported no outcome from ['done', 'rework']",
            session="plan-2",
        ),
    )
    queue_responses(project, build_outcome_response("done", cost=0.75, session=resumed_session))
    resume_run(project)
    assert mask_durations(capsys.readouterr().out) == "plan: done\nEND · spent Ns · $1.25\n"
    assert read_resumed_sessions(project) == [resumed_session]
    assert read_spawn_prompts(project) == ["Handoff from plan:\nAgain."]
    assert find_event(project, "plan#3", "start")["session"] == resumed_session
    end_event = find_event(project, "plan#3", "end")
    assert (end_event["session"], end_event["cost"]) == (resumed_session, 0.75)
    state = read_project_state(project)
    assert state["spent_cost"] == 1.25
    assert state["sessions"] == {"plan": resumed_session}
    assert state["session_costs"] == {"plan": 0.75}


def test_a_cut_fanned_out_agent_node_run_is_resumed_and_a_command_runs_as_before(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "gated_mixed_fan")
    write_previous_run(
        project, "gated_mixed_fan", "approve", "gate", node_runs={"lint": 1, "review": 1}
    )
    write_cut_node_run(project, "lint#1", b'{"session_id": "lint-1"}\n', kind="command")
    write_cut_node_run(project, "review#1", build_claude_session_event("review-1").encode() + b"\n")
    queue_responses(project, build_outcome_response("pass", session="review-1"))
    with pytest.raises(Park):
        resume_run(project, decision="reject", feedback="Again.")
    assert_rejected_fan_out_parks_after_checks(mask_durations(capsys.readouterr().out))
    assert read_resumed_sessions(project) == ["review-1"]
    assert find_event(project, "review#2", "start")["session"] == "review-1"
    assert "session" not in find_event(project, "lint#2", "start")
    assert read_node_run_file("lint#2", "stdout", project) == '{"session_id": "lint-1"}\n'


def test_an_interrupted_fan_out_stores_no_agent_session(
    project: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_lint_only_fan_agents_workflow(project)
    write_previous_run(project, "gated_fan_agents", "approve", "gate", sessions={"lint": "lint-1"})
    queue_agent_responses(project, "linter", "INTERRUPT")
    with pytest.raises(KeyboardInterrupt):
        resume_run(project, decision="reject", feedback="Again.")
    assert mask_durations(capsys.readouterr().out) == (
        "approve: reject\ninterrupted at checks · spent Ns\n"
    )
    assert find_event(project, "lint#1", "start")["session"] == "lint-1"
    assert [
        event["event"]
        for event in read_project_journal(project)
        if event.get("node") == "lint#1" and event["event"] in ("end", "fallback")
    ] == []
    assert read_project_state(project).get("sessions", {}) == {}


def test_a_cut_fanned_out_node_run_is_resumed_from_the_agent_session_it_resumed(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_lint_only_fan_agents_workflow(project)
    write_previous_run(
        project,
        "gated_fan_agents",
        "checks",
        "interrupted",
        node_runs={"checks": 2, "lint": 2},
    )
    write_cut_node_run(project, "lint#2", b"", session="lint-1")
    queue_agent_responses(project, "linter", build_outcome_response("pass", session="lint-1"))
    with pytest.raises(Park):
        resume_run(project)
    assert mask_durations(capsys.readouterr().out) == (
        "checks/lint: pass\nchecks: pass\napprove: parked\n"
        "parked at approve: Ship it? · spent Ns\n"
        "decisions: accept, reject (--feedback)\nReview material from checks:\nlint: pass\n"
    )
    assert read_resumed_sessions(project) == ["lint-1"]
    assert find_event(project, "lint#3", "start")["session"] == "lint-1"


@pytest.mark.parametrize("missing_key", ["budget", "variables", "visit_budgets"])
def test_resume_refuses_a_run_state_that_predates_the_current_format(
    project: Path, capsys: pytest.CaptureFixture[str], missing_key: str
) -> None:
    write_workflow(project, "broken_after_test")
    write_previous_run(project, "broken_after_test", "broken", "failure")
    state = read_project_state(project)
    del state[missing_key]
    (project / STATE_FILE).write_text(json.dumps(state))
    entries_before = read_run_state_and_run_records_bytes(project)
    with pytest.raises(RecordError) as error_info:
        resume_run(project)
    assert str(error_info.value) == (
        f"the run state at {project}/.workgraph/run-state/state.json predates the current format;"
        " start a new run with workgraph run --discard"
    )
    assert read_run_state_and_run_records_bytes(project) == entries_before
    assert capsys.readouterr() == ("", "")


def test_resume_refuses_an_undeclared_name_with_the_option_and_the_name_and_changes_nothing(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "broken_after_test")
    write_previous_run(project, "broken_after_test", "broken", "failure")
    entries_before = read_run_state_and_run_records_bytes(project)
    with pytest.raises(DecisionError) as error_info:
        resume_run(project, value_changes=[("add", "max_rounds", "1")])
    assert str(error_info.value) == (
        "--add max_rounds: the workflow declares no variable 'max_rounds'"
    )
    assert read_run_state_and_run_records_bytes(project) == entries_before
    assert capsys.readouterr() == ("", "")


def test_resume_refuses_a_name_that_the_options_name_twice(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "broken_after_test")
    write_previous_run(project, "broken_after_test", "broken", "failure")
    entries_before = read_run_state_and_run_records_bytes(project)
    with pytest.raises(DecisionError) as error_info:
        resume_run(
            project, value_changes=[("add", "budget.cost", "1"), ("sub", "budget.cost", "1")]
        )
    assert str(error_info.value) == "--sub budget.cost: the options name budget.cost twice"
    assert read_run_state_and_run_records_bytes(project) == entries_before
    assert capsys.readouterr() == ("", "")

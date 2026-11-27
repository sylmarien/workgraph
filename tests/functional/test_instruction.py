"""Tests for the instruction: the text a resume delivers to the node run it starts."""

import json
from pathlib import Path

import pytest

from tests.helpers import (
    build_claude_session_event,
    build_outcome_response,
    find_event,
    find_run_record,
    mask_durations,
    queue_agent_responses,
    queue_responses,
    read_node_run_file,
    read_project_journal,
    read_project_state,
    read_run_state_and_run_records_bytes,
    read_spawn_prompts,
    write_workflow,
)
from workgraph.cli import main

FAILED_CHECK_OUTPUT = "check: failure\nfailure at check · spent Ns\n"
FAILED_CHECK_ERROR = (
    "node 'check': spawn failure: [Errno 2] No such file or directory: 'workgraph-no-such-cmd'\n"
)


def test_resume_help_lists_the_instruction_option(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as excinfo:
        main(["resume", "--help"])
    assert excinfo.value.code == 0
    captured = capsys.readouterr()
    assert "--instruction" in captured.out
    assert captured.err == ""


def test_the_resume_event_carries_the_instruction_only_when_the_resume_has_one(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "broken")
    assert main(["run", "broken", "input"]) == 2
    capsys.readouterr()
    assert main(["resume", "--instruction", "I"]) == 2
    captured = capsys.readouterr()
    assert (mask_durations(captured.out), captured.err) == (FAILED_CHECK_OUTPUT, FAILED_CHECK_ERROR)
    assert read_project_state()["instruction"] == "I"
    assert main(["resume"]) == 2
    captured = capsys.readouterr()
    assert (mask_durations(captured.out), captured.err) == (FAILED_CHECK_OUTPUT, FAILED_CHECK_ERROR)
    assert read_project_state()["instruction"] == "I"
    resume_with_instruction, resume_without_instruction = (
        event for event in read_project_journal() if event["event"] == "resume"
    )
    assert resume_with_instruction["instruction"] == "I"
    assert "instruction" not in resume_without_instruction


def test_an_instruction_with_a_decision_whose_transition_targets_end_is_refused(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "gated")
    assert main(["run", "gated", "input"]) == 4
    capsys.readouterr()
    record_bytes = read_run_state_and_run_records_bytes()
    assert main(["resume", "--decision", "accept", "--instruction", "I"]) == 1
    assert capsys.readouterr() == (
        "",
        "the accept transition of gate 'approve' targets END; drop --instruction\n",
    )
    assert read_run_state_and_run_records_bytes() == record_bytes


@pytest.mark.parametrize(
    ("flags", "message"),
    [
        (
            ["--decision", "accept", "--feedback", "F", "--instruction", "I"],
            "--decision accept does not take --feedback",
        ),
        (
            ["--decision", "reject", "--instruction", "I"],
            "--decision reject requires --feedback",
        ),
    ],
)
def test_the_feedback_errors_hold_with_an_instruction(
    project: Path, capsys: pytest.CaptureFixture[str], flags: list[str], message: str
) -> None:
    write_workflow(project, "gated")
    assert main(["run", "gated", "input"]) == 4
    capsys.readouterr()
    record_bytes = read_run_state_and_run_records_bytes()
    assert main(["resume", *flags]) == 1
    assert capsys.readouterr() == ("", f"{message}\n")
    assert read_run_state_and_run_records_bytes() == record_bytes


def test_accept_with_an_instruction_ends_the_prompt_of_the_target_with_the_instruction(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "gated_agents")
    queue_responses(project, build_outcome_response("done", handoff="Split the work in two."))
    assert main(["run", "gated_agents", "issue #9"]) == 4
    capsys.readouterr()
    queue_responses(project, build_outcome_response("done"))
    assert main(["resume", "--decision", "accept", "--instruction", "Apply ruling R."]) == 0
    captured = capsys.readouterr()
    assert (mask_durations(captured.out), captured.err) == (
        "approve: accept\nbuild: done\nEND · spent Ns\n",
        "",
    )
    assert read_node_run_file("build#1", "prompt") == (
        "issue #9\n\n"
        "Handoff from plan:\nSplit the work in two.\n\n"
        "Instruction from the human:\nApply ruling R."
    )


def test_reject_with_an_instruction_ends_the_prompt_after_the_feedback_handoff(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "gated_agents")
    queue_responses(project, build_outcome_response("done", handoff="Split the work in two."))
    assert main(["run", "gated_agents", "issue #9"]) == 4
    capsys.readouterr()
    queue_responses(project, build_outcome_response("done"))
    assert main(["resume", "--decision", "reject", "--feedback", "F", "--instruction", "I"]) == 4
    captured = capsys.readouterr()
    assert (mask_durations(captured.out), captured.err) == (
        "approve: reject\nplan: done\n"
        "approve: parked\nparked at approve: Ship the plan? · spent Ns\nNo review material.\n",
        "",
    )
    run_input, handoff_block, instruction_block = read_node_run_file("plan#2", "prompt").split(
        "\n\n"
    )
    assert run_input == "issue #9"
    handoff_header, handoff_json = handoff_block.split("\n", 1)
    assert handoff_header == "Handoff from approve:"
    assert json.loads(handoff_json) == {"received": "Split the work in two.", "feedback": "F"}
    assert instruction_block == "Instruction from the human:\nI"


def test_a_resume_after_a_failure_ends_the_prompt_with_the_instruction(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "agents")
    queue_responses(project, build_claude_session_event("plan-1") + "\tEXIT2")
    assert main(["run", "agents", "issue #9"]) == 2
    capsys.readouterr()
    queue_responses(project, build_outcome_response("done", session="plan-1"))
    assert main(["resume", "--instruction", "I"]) == 0
    captured = capsys.readouterr()
    assert (mask_durations(captured.out), captured.err) == ("plan: done\nEND · spent Ns\n", "")
    assert read_node_run_file("plan#2", "prompt") == (
        "The run re-entered plan with no handoff.\n\nInstruction from the human:\nI"
    )


def test_a_resume_after_an_escalation_ends_the_prompt_with_the_instruction(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project,
        "rework",
        {
            "nodes.plan.outcomes": ["done", "rework", "stale"],
            "nodes.plan.transitions": {"done": "END", "rework": "plan", "stale": "ESCALATE"},
        },
    )
    queue_responses(
        project,
        build_outcome_response("rework", handoff="Again.", session="plan-1"),
        build_outcome_response("stale", session="plan-1"),
    )
    assert main(["run", "rework", "issue #9"]) == 3
    captured = capsys.readouterr()
    assert (mask_durations(captured.out), captured.err) == (
        "plan: rework\nplan: stale\nescalation at plan · spent Ns\n",
        "node 'plan': outcome 'stale' routes to ESCALATE\n",
    )
    queue_responses(project, build_outcome_response("done", session="plan-1"))
    assert main(["resume", "--instruction", "I"]) == 0
    captured = capsys.readouterr()
    assert (mask_durations(captured.out), captured.err) == ("plan: done\nEND · spent Ns\n", "")
    assert read_node_run_file("plan#3", "prompt") == (
        "Handoff from plan:\nAgain.\n\nInstruction from the human:\nI"
    )


def test_a_resume_after_an_interrupt_ends_the_prompt_with_the_instruction(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "rework")
    queue_responses(
        project,
        build_outcome_response("rework", handoff="Again.", session="plan-1"),
        "INTERRUPT",
    )
    assert main(["run", "rework", "issue #9"]) == 130
    captured = capsys.readouterr()
    assert (mask_durations(captured.out), captured.err) == (
        "plan: rework\ninterrupted at plan · spent Ns\n",
        "",
    )
    queue_responses(project, build_outcome_response("done", session="plan-1"))
    assert main(["resume", "--instruction", "I"]) == 0
    captured = capsys.readouterr()
    assert (mask_durations(captured.out), captured.err) == ("plan: done\nEND · spent Ns\n", "")
    assert read_node_run_file("plan#3", "prompt") == (
        "Handoff from plan:\nAgain.\n\nInstruction from the human:\nI"
    )


def test_a_resume_with_added_time_after_a_budget_stop_ends_the_prompt_with_the_instruction(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "soft_handoff")
    queue_responses(project, build_outcome_response("done", handoff="Split the work in two."))
    assert main(["run", "soft_handoff", "issue #9"]) == 5
    assert mask_durations(capsys.readouterr().out) == (
        "plan: done\nwait: pass\nbuild: budget\nbudget at build · spent Ns\n"
    )
    queue_responses(project, build_outcome_response("done"))
    assert main(["resume", "--add-time", "1s", "--instruction", "I"]) == 0
    captured = capsys.readouterr()
    assert (mask_durations(captured.out), captured.err) == ("build: done\nEND · spent Ns\n", "")
    assert read_node_run_file("build#1", "prompt") == (
        "issue #9\n\nHandoff from plan:\nSplit the work in two.\n\nInstruction from the human:\nI"
    )


def test_the_fallback_of_a_resumed_spawn_ends_its_prompt_with_the_instruction(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "agents")
    queue_responses(project, build_claude_session_event("plan-1") + "\tEXIT2")
    assert main(["run", "agents", "issue #9"]) == 2
    capsys.readouterr()
    queue_responses(project, "EXIT1", build_outcome_response("done"))
    assert main(["resume", "--instruction", "I"]) == 0
    captured = capsys.readouterr()
    assert (mask_durations(captured.out), captured.err) == ("plan: done\nEND · spent Ns\n", "")
    assert read_spawn_prompts(project) == [
        "issue #9",
        "The run re-entered plan with no handoff.\n\nInstruction from the human:\nI",
        "issue #9\n\nInstruction from the human:\nI",
    ]
    assert read_node_run_file("plan#2", "prompt") == "issue #9\n\nInstruction from the human:\nI"


def test_a_command_node_run_that_a_resume_enters_reads_the_instruction_from_its_file_and_passes_it_to_the_next_node_run(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project, "gated_reset", {"nodes.reset.command": "sh -c 'cat \"$WORKGRAPH_INSTRUCTION\"'"}
    )
    assert main(["run", "gated_reset", "issue #9"]) == 4
    capsys.readouterr()
    queue_responses(project, build_outcome_response("done"))
    assert main(["resume", "--decision", "accept", "--instruction", "I"]) == 0
    captured = capsys.readouterr()
    assert (mask_durations(captured.out), captured.err) == (
        "approve: accept\nreset: pass\ndesign: done\nsnapshot: pass\nEND · spent Ns\n",
        "",
    )
    assert read_node_run_file("reset#1", "stdout") == "I"
    assert read_node_run_file("reset#1", "instruction") == "I"
    assert read_node_run_file("design#1", "prompt") == "issue #9\n\nInstruction from the human:\nI"
    assert "instruction" not in json.loads((project / "snapshot.json").read_text())
    assert "snapshot#1.instruction" not in read_run_state_and_run_records_bytes()
    assert "instruction" not in read_project_state()


def test_a_command_node_runs_without_the_instruction_variable_when_the_run_state_holds_none(
    project: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WORKGRAPH_INSTRUCTION", "/tmp/x")
    write_workflow(
        project,
        "minimal",
        {"nodes.check.command": "sh -c 'test -z \"${WORKGRAPH_INSTRUCTION+set}\"'"},
    )
    assert main(["run", "minimal", "input"]) == 0
    captured = capsys.readouterr()
    assert (mask_durations(captured.out), captured.err) == ("check: pass\nEND · spent Ns\n", "")
    assert "check#1.instruction" not in read_run_state_and_run_records_bytes()


def test_a_map_node_delivers_the_instruction_to_every_fanned_out_node_run_and_drops_it_after_the_transition(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project, "gated_mixed_fan", {"nodes.lint.command": "sh -c 'cat \"$WORKGRAPH_INSTRUCTION\"'"}
    )
    queue_agent_responses(
        project, "reviewer", build_outcome_response("pass"), build_outcome_response("pass")
    )
    assert main(["run", "gated_mixed_fan", "issue #9"]) == 4
    capsys.readouterr()
    pending_handoff_text = find_event(project, "checks#1", "end")["handoff"]
    assert main(["resume", "--decision", "reject", "--feedback", "F", "--instruction", "I"]) == 4
    lines = mask_durations(capsys.readouterr().out).splitlines()
    assert lines[0] == "approve: reject"
    assert sorted(lines[1:3]) == ["checks/lint: pass", "checks/review: pass"]
    assert lines[3:] == [
        "checks: pass",
        "approve: parked",
        "parked at approve: Ship it? · spent Ns",
        "Review material from checks:",
        "lint: pass",
        "",
        "review: pass",
    ]
    run_input, handoff_and_instruction = read_node_run_file("review#2", "prompt").split("\n\n", 1)
    handoff_block, instruction_block = handoff_and_instruction.rsplit("\n\n", 1)
    assert run_input == "issue #9"
    handoff_header, handoff_json = handoff_block.split("\n", 1)
    assert handoff_header == "Handoff from approve:"
    assert json.loads(handoff_json) == {"received": pending_handoff_text, "feedback": "F"}
    assert instruction_block == "Instruction from the human:\nI"
    assert read_node_run_file("lint#2", "stdout") == "I"
    assert read_node_run_file("lint#2", "instruction") == "I"
    assert "instruction" not in read_project_state()


def test_a_failure_keeps_the_instruction_until_a_resume_replaces_it(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    failed_output = "plan: failure\nfailure at plan · spent Ns\n"
    failed_error = "node 'plan': agent exited with code 2\n"
    failed_fresh_spawn = build_claude_session_event("plan-1") + "\tEXIT2"
    write_workflow(project, "agents")
    queue_responses(project, failed_fresh_spawn)
    assert main(["run", "agents", "issue #9"]) == 2
    capsys.readouterr()
    queue_responses(project, "EXIT1", failed_fresh_spawn)
    assert main(["resume", "--instruction", "I"]) == 2
    captured = capsys.readouterr()
    assert (mask_durations(captured.out), captured.err) == (failed_output, failed_error)
    assert read_project_state()["instruction"] == "I"
    queue_responses(project, "EXIT1", failed_fresh_spawn)
    assert main(["resume"]) == 2
    captured = capsys.readouterr()
    assert (mask_durations(captured.out), captured.err) == (failed_output, failed_error)
    assert read_project_state()["instruction"] == "I"
    assert read_node_run_file("plan#3", "prompt") == "issue #9\n\nInstruction from the human:\nI"
    queue_responses(project, build_outcome_response("done", session="plan-1"))
    assert main(["resume", "--instruction", "J"]) == 0
    captured = capsys.readouterr()
    assert (mask_durations(captured.out), captured.err) == ("plan: done\nEND · spent Ns\n", "")
    assert read_node_run_file("plan#4", "prompt") == (
        "The run re-entered plan with no handoff.\n\nInstruction from the human:\nJ"
    )
    assert "instruction" not in read_project_state()


def test_a_command_node_run_that_ends_with_fail_drops_the_instruction(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project,
        "gated_reset",
        {"nodes.reset.command": "false", "nodes.reset.transitions.fail": "design"},
    )
    assert main(["run", "gated_reset", "issue #9"]) == 4
    capsys.readouterr()
    queue_responses(project, build_outcome_response("done"))
    assert main(["resume", "--decision", "accept", "--instruction", "I"]) == 0
    captured = capsys.readouterr()
    assert (mask_durations(captured.out), captured.err) == (
        "approve: accept\nreset: fail\ndesign: done\nsnapshot: pass\nEND · spent Ns\n",
        "",
    )
    failure_handoff_text = (
        "false\n"
        "exit 1\n"
        f"{find_run_record(project) / 'reset#1.stdout'}\n"
        f"{find_run_record(project) / 'reset#1.stderr'}"
    )
    assert read_node_run_file("design#1", "prompt") == (
        f"issue #9\n\nHandoff from reset:\n{failure_handoff_text}"
    )


def test_a_command_node_run_that_ends_with_pass_into_end_drops_the_instruction(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "gated_probe", {"nodes.probe.command": "true"})
    assert main(["run", "gated_probe", "input"]) == 4
    capsys.readouterr()
    assert main(["resume", "--decision", "reject", "--feedback", "F", "--instruction", "I"]) == 0
    captured = capsys.readouterr()
    assert (mask_durations(captured.out), captured.err) == (
        "approve: reject\nprobe: pass\nEND · spent Ns\n",
        "",
    )
    assert read_node_run_file("probe#1", "instruction") == "I"
    assert "instruction" not in read_project_state()

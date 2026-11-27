"""Tests for gates: parking, decisions, and the resume flags of a parked run."""

import json
from pathlib import Path

import pytest

from tests.helpers import (
    ANY_SPENT_SECONDS,
    PLANNER_DEFINITION,
    build_outcome_response,
    list_run_records,
    mask_durations,
    queue_agent_responses,
    queue_responses,
    read_project_state,
    read_spawn_argv,
    read_spawn_prompts,
    write_agent,
    write_workflow,
)
from workgraph.cli import main
from workgraph.run import (
    is_in_progress,
)

PARKED_OUTPUT = "approve: parked\nparked at approve: Ship it? · spent Ns\nNo review material.\n"


PARKED_PLAN_OUTPUT = (
    "approve: parked\nparked at approve: Ship the plan? · spent Ns\nNo review material.\n"
)


def test_run_parks_at_a_gate(project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write_workflow(project, "gated")
    assert main(["run", "gated", "issue #5"]) == 4
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: pass\n" + PARKED_OUTPUT
    assert captured.err == ""
    [run_record] = list_run_records()
    assert read_project_state() == {
        "workflow": "gated",
        "run_record": str(run_record),
        "input": "issue #5",
        "node": "approve",
        "visits": {"check": 1},
        "node_runs": {"check": 1},
        "stopped": "gate",
        "spent_time": ANY_SPENT_SECONDS,
        "spent_cost": 0,
    }
    assert not is_in_progress(project)


def test_accept_forwards_the_pending_handoff_unchanged(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "gated_agents")
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, build_outcome_response("done", handoff="Split the work in two."))
    assert main(["run", "gated_agents", "issue #9"]) == 4
    assert mask_durations(capsys.readouterr().out) == (
        "plan: done\napprove: parked\nparked at approve: Ship the plan? · spent Ns\n"
        "Review material from plan:\nSplit the work in two.\n"
    )
    queue_responses(project, build_outcome_response("done"))
    assert main(["resume", "--decision", "accept"]) == 0
    assert (
        mask_durations(capsys.readouterr().out) == "approve: accept\nbuild: done\nEND · spent Ns\n"
    )
    assert read_spawn_prompts(project) == [
        "issue #9",
        "issue #9\n\nHandoff from plan:\nSplit the work in two.",
    ]
    [run_record] = list_run_records()
    assert read_project_state() == {
        "workflow": "gated_agents",
        "run_record": str(run_record),
        "input": "issue #9",
        "node": "END",
        "visits": {"plan": 1},
        "node_runs": {"plan": 1, "build": 1},
        "spent_time": ANY_SPENT_SECONDS,
        "spent_cost": 0,
    }
    assert not is_in_progress(project)


def test_accept_enters_the_target_as_a_grace_entry(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "gated_loop")
    assert main(["run", "gated_loop", "input"]) == 4
    capsys.readouterr()
    assert main(["resume", "--decision", "accept"]) == 4
    assert (
        mask_durations(capsys.readouterr().out) == "approve: accept\ncheck: pass\n" + PARKED_OUTPUT
    )
    assert read_project_state()["visits"] == {"check": 1}


def test_reject_delivers_the_feedback_as_a_json_handoff_from_the_gate(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "gated_agents")
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, build_outcome_response("done", handoff="Split the work in two."))
    assert main(["run", "gated_agents", "issue #9"]) == 4
    capsys.readouterr()
    queue_responses(project, build_outcome_response("done"))
    assert main(["resume", "--decision", "reject", "--feedback", "Feedback:\nThree parts."]) == 4
    assert mask_durations(capsys.readouterr().out) == (
        "approve: reject\nplan: done\n" + PARKED_PLAN_OUTPUT
    )
    prompt = read_spawn_prompts(project)[1]
    prefix = "issue #9\n\nHandoff from approve:\n"
    assert prompt.startswith(prefix)
    assert json.loads(prompt.removeprefix(prefix)) == {
        "received": "Split the work in two.",
        "feedback": "Feedback:\nThree parts.",
    }
    assert read_project_state()["visits"] == {"plan": 1}


def test_reject_entry_does_not_count_toward_the_visit_limit(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "gated_agents", {"nodes.plan.limits.visits": 1})
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, build_outcome_response("done"), build_outcome_response("done"))
    assert main(["run", "gated_agents", "issue #9"]) == 4
    capsys.readouterr()
    assert main(["resume", "--decision", "reject", "--feedback", "Again."]) == 4
    assert mask_durations(capsys.readouterr().out) == (
        "approve: reject\nplan: done\n" + PARKED_PLAN_OUTPUT
    )
    assert len(read_spawn_argv(project)) == 2
    assert read_project_state()["visits"] == {"plan": 1}


def test_reject_without_review_material_sends_null(project: Path, fake_claude: None) -> None:
    write_workflow(project, "gated_agents")
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, build_outcome_response("done"), build_outcome_response("done"))
    assert main(["run", "gated_agents", "issue #9"]) == 4
    assert main(["resume", "--decision", "reject", "--feedback", "No."]) == 4
    prompt = read_spawn_prompts(project)[1]
    assert json.loads(prompt.removeprefix("issue #9\n\nHandoff from approve:\n")) == {
        "received": None,
        "feedback": "No.",
    }


def test_gate_as_limit_target_reviews_the_pending_handoff(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "gated_agents", {"nodes.plan.limits.visits": 1})
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_agent_responses(project, "planner", build_outcome_response("done"))
    queue_agent_responses(
        project, "builder", build_outcome_response("rework", handoff="Too vague.")
    )
    assert main(["run", "gated_agents", "issue #9"]) == 4
    capsys.readouterr()
    assert main(["resume", "--decision", "accept"]) == 4
    assert mask_durations(capsys.readouterr().out) == (
        "approve: accept\nbuild: rework\napprove: parked\n"
        "parked at approve: Ship the plan? · spent Ns\n"
        "Review material from build:\nToo vague.\n"
    )
    assert read_project_state()["handoff"] == ["build", "Too vague."]
    assert read_project_state()["stopped"] == "gate"


def test_accept_into_end_completes_the_run(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "gated")
    assert main(["run", "gated", "input"]) == 4
    capsys.readouterr()
    assert main(["resume", "--decision", "accept"]) == 0
    assert mask_durations(capsys.readouterr().out) == "approve: accept\nEND · spent Ns\n"
    [run_record] = list_run_records()
    assert read_project_state() == {
        "workflow": "gated",
        "run_record": str(run_record),
        "input": "input",
        "node": "END",
        "visits": {"check": 1},
        "node_runs": {"check": 1},
        "spent_time": ANY_SPENT_SECONDS,
        "spent_cost": 0,
    }


def test_reject_re_enters_the_target_as_a_grace_entry(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "gated")
    assert main(["run", "gated", "input"]) == 4
    capsys.readouterr()
    assert main(["resume", "--decision", "reject", "--feedback", "Not yet."]) == 4
    assert mask_durations(capsys.readouterr().out) == (
        "approve: reject\ncheck: pass\napprove: parked\nparked at approve: Ship it? · spent Ns\n"
        'Review material from approve:\n{"received": null, "feedback": "Not yet."}\n'
    )
    assert read_project_state()["visits"] == {"check": 1}


@pytest.mark.parametrize(
    ("name", "flags", "message"),
    [
        ("gated", [], "parked at gate 'approve'; pass --decision"),
        (
            "gated",
            ["--decision", "reject"],
            "--decision reject requires --feedback",
        ),
        (
            "gated",
            ["--decision", "reject", "--feedback", ""],
            "--decision reject requires --feedback",
        ),
        (
            "gated",
            ["--decision", "accept", "--feedback", "Fine."],
            "--decision accept does not take --feedback",
        ),
        (
            "broken",
            ["--decision", "accept"],
            "stopped at node 'check', not at a gate",
        ),
    ],
)
def test_resume_flags_that_do_not_fit_the_stopped_run_are_usage_errors(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    name: str,
    flags: list[str],
    message: str,
) -> None:
    write_workflow(project, name)
    main(["run", name, "input"])
    capsys.readouterr()
    assert main(["resume", *flags]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert message in captured.err
    assert read_project_state()["node"] != "END"

"""Tests of escalation through an outcome routed to ESCALATE."""

from pathlib import Path

import pytest

from tests.helpers import (
    build_outcome_response,
    find_event,
    find_flag_value,
    find_run_record,
    mask_durations,
    queue_agent_responses,
    read_project_journal,
    read_project_state,
    read_spawn_argv,
    write_workflow,
)
from workgraph.cli import main

STALE_PLAN: dict[str, object] = {
    "nodes.plan.outcomes": ["done", "stale"],
    "nodes.plan.transitions": {"done": "END", "stale": "ESCALATE"},
}
STALE_RESPONSE = build_outcome_response("stale", "Spec changed.")


def test_an_agent_outcome_routed_to_escalate_stops_the_run_with_its_handoff(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "agents", STALE_PLAN)
    queue_agent_responses(project, "planner", build_outcome_response("stale", "Spec changed."))
    assert main(["run", "agents", "issue #9"]) == 3
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "plan: stale\nescalation at plan · spent Ns\n"
    assert captured.err == "Spec changed.\n"
    state = read_project_state()
    assert state["stopped"] == "escalation"
    assert state["node"] == "plan"
    assert state["reason"] == "Spec changed."
    end_event = find_event(project, "plan#1", "end")
    assert end_event["target"] == "ESCALATE"
    assert end_event["handoff"] == "Spec changed."
    stop_event = read_project_journal(project)[-1]
    assert (stop_event["event"], stop_event["reason"], stop_event["node"]) == (
        "stop",
        "escalation",
        "plan",
    )


def test_an_agent_outcome_routed_to_escalate_without_a_handoff_stops_with_the_fallback_message(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "agents", STALE_PLAN)
    queue_agent_responses(project, "planner", build_outcome_response("stale"))
    assert main(["run", "agents", "issue #9"]) == 3
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "plan: stale\nescalation at plan · spent Ns\n"
    assert captured.err == "node 'plan': outcome 'stale' routes to ESCALATE\n"
    assert read_project_state()["reason"] == "node 'plan': outcome 'stale' routes to ESCALATE"


def test_a_command_outcome_routed_to_escalate_stops_with_the_fallback_message(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project,
        "minimal",
        {"nodes.check.command": "true", "nodes.check.transitions.pass": "ESCALATE"},
    )
    assert main(["run", "minimal", "issue #9"]) == 3
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: pass\nescalation at check · spent Ns\n"
    assert captured.err == "node 'check': outcome 'pass' routes to ESCALATE\n"
    assert read_project_state()["reason"] == "node 'check': outcome 'pass' routes to ESCALATE"


def test_a_failed_command_routed_to_escalate_stops_with_its_handoff(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project,
        "minimal",
        {"nodes.check.command": "false", "nodes.check.transitions.fail": "ESCALATE"},
    )
    assert main(["run", "minimal", "issue #9"]) == 3
    handoff_text = (
        "false\n"
        "exit 1\n"
        f"{find_run_record(project) / 'check#1.stdout'}\n"
        f"{find_run_record(project) / 'check#1.stderr'}"
    )
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: fail\nescalation at check · spent Ns\n"
    assert captured.err == f"{handoff_text}\n"
    assert read_project_state()["reason"] == handoff_text


@pytest.mark.parametrize(
    ("design_responses", "expected_output", "expected_store"),
    [
        (
            [
                build_outcome_response("again", "Brief 1."),
                build_outcome_response("stale", "Stale."),
            ],
            "design: again\ndesign: stale\nescalation at design · spent Ns\n",
            {"brief": "Brief 1."},
        ),
        (
            [build_outcome_response("stale", "Stale.")],
            "design: stale\nescalation at design · spent Ns\n",
            None,
        ),
    ],
)
def test_an_escalating_node_leaves_its_slot_unchanged(
    project: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    design_responses: list[str],
    expected_output: str,
    expected_store: dict[str, str] | None,
) -> None:
    write_workflow(
        project,
        "store",
        {
            "nodes.design.outcomes": ["done", "again", "stale"],
            "nodes.design.transitions": {"done": "plan", "again": "design", "stale": "ESCALATE"},
        },
    )
    queue_agent_responses(project, "designer", *design_responses)
    assert main(["run", "store", "issue #9"]) == 3
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == expected_output
    assert captured.err == "Stale.\n"
    assert read_project_state().get("store") == expected_store


def test_resume_after_an_escalation_re_enters_the_node_as_a_grace_entry(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project,
        "store",
        {
            "nodes.build.outcomes": ["done", "rework", "stale"],
            "nodes.build.transitions": {"done": "check", "rework": "build", "stale": "ESCALATE"},
        },
    )
    queue_agent_responses(project, "designer", build_outcome_response("done", "Brief."))
    queue_agent_responses(project, "planner", build_outcome_response("done", "Plan."))
    queue_agent_responses(
        project, "builder", build_outcome_response("stale", "Spec changed.", session="build-1")
    )
    assert main(["run", "store", "issue #9"]) == 3
    assert read_project_state()["handoff"] == ["plan", "Plan."]
    capsys.readouterr()
    queue_agent_responses(project, "builder", build_outcome_response("done", session="build-1"))
    assert main(["resume"]) == 0
    assert mask_durations(capsys.readouterr().out) == "build: done\ncheck: pass\nEND · spent Ns\n"
    assert read_project_state()["visits"] == {"design": 1, "plan": 1, "build": 1, "check": 1}
    first_start = find_event(project, "build#1", "start")
    second_start = find_event(project, "build#2", "start")
    assert first_start["handoff"] == second_start["handoff"] == {"source": "plan", "text": "Plan."}
    assert first_start["store"] == second_start["store"] == {"plan": "Plan.", "brief": "Brief."}
    assert second_start["session"] == "build-1"
    resumed_argv = [
        argv for argv in read_spawn_argv(project) if find_flag_value(argv, "--agent") == "builder"
    ][-1]
    assert find_flag_value(resumed_argv, "--resume") == "build-1"


def test_a_fanned_out_outcome_routed_to_escalate_stops_the_run_after_the_fan_out(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "escalating_fan")
    queue_agent_responses(project, "reviewer", STALE_RESPONSE)
    assert main(["run", "escalating_fan", "input"]) == 3
    captured = capsys.readouterr()
    lines = mask_durations(captured.out).splitlines()
    assert sorted(lines[:2]) == ["checks/lint: pass", "checks/review: stale"]
    assert lines[2:] == ["checks: escalation", "escalation at review · spent Ns"]
    assert captured.err == "Spec changed.\n"
    state = read_project_state()
    assert state["node"] == "checks"
    assert state["stopped"] == "escalation"
    assert state["reason"] == "Spec changed."
    assert "handoff" not in state
    review_end = find_event(project, "review#1", "end")
    assert (review_end["outcome"], review_end["handoff"], review_end["target"]) == (
        "stale",
        "Spec changed.",
        "ESCALATE",
    )
    lint_end = find_event(project, "lint#1", "end")
    assert (lint_end["outcome"], lint_end["target"]) == ("pass", None)
    checks_end = find_event(project, "checks#1", "end")
    assert checks_end["escalation"] == "review"
    assert "outcome" not in checks_end
    assert checks_end["target"] is None
    assert checks_end["handoff"] == "review: stale\nSpec changed.\n\nlint: pass"
    assert read_project_journal(project)[-1]["node"] == "review"


@pytest.mark.parametrize("map_order", [["review", "lint"], ["lint", "review"]])
def test_the_first_escalating_node_in_map_order_stops_the_run(
    project: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    map_order: list[str],
) -> None:
    write_workflow(
        project,
        "escalating_fan",
        {
            "nodes.checks.map": map_order,
            "nodes.lint": {
                "agent": "linter",
                "outcomes": ["pass", "stale"],
                "transitions": {"stale": "ESCALATE"},
            },
        },
    )
    queue_agent_responses(project, "reviewer", build_outcome_response("stale", "Review stale."))
    queue_agent_responses(project, "linter", build_outcome_response("stale", "Lint stale."))
    assert main(["run", "escalating_fan", "input"]) == 3
    captured = capsys.readouterr()
    lines = mask_durations(captured.out).splitlines()
    first_node = map_order[0]
    assert sorted(lines[:2]) == ["checks/lint: stale", "checks/review: stale"]
    assert lines[2:] == ["checks: escalation", f"escalation at {first_node} · spent Ns"]
    first_message = {"review": "Review stale.", "lint": "Lint stale."}[first_node]
    assert captured.err == f"{first_message}\n"
    state = read_project_state()
    assert (state["node"], state["stopped"], state["reason"]) == (
        "checks",
        "escalation",
        first_message,
    )
    assert read_project_journal(project)[-1]["node"] == first_node


def test_a_fanned_out_command_outcome_routed_to_escalate_stops_with_the_fallback_message(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project,
        "escalating_fan",
        {"nodes.lint": {"command": "true", "transitions": {"pass": "ESCALATE"}}},
    )
    queue_agent_responses(project, "reviewer", build_outcome_response("pass"))
    assert main(["run", "escalating_fan", "input"]) == 3
    captured = capsys.readouterr()
    lines = mask_durations(captured.out).splitlines()
    assert sorted(lines[:2]) == ["checks/lint: pass", "checks/review: pass"]
    assert lines[2:] == ["checks: escalation", "escalation at lint · spent Ns"]
    message = "node 'lint': outcome 'pass' routes to ESCALATE"
    assert captured.err == f"{message}\n"
    state = read_project_state()
    assert (state["node"], state["stopped"], state["reason"]) == ("checks", "escalation", message)
    assert read_project_journal(project)[-1]["node"] == "lint"


def test_a_failed_fanned_out_command_routed_to_escalate_stops_with_its_handoff(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project,
        "escalating_fan",
        {"nodes.lint": {"command": "false", "transitions": {"fail": "ESCALATE"}}},
    )
    queue_agent_responses(project, "reviewer", build_outcome_response("pass"))
    assert main(["run", "escalating_fan", "input"]) == 3
    handoff_text = (
        "false\n"
        "exit 1\n"
        f"{find_run_record(project) / 'lint#1.stdout'}\n"
        f"{find_run_record(project) / 'lint#1.stderr'}"
    )
    captured = capsys.readouterr()
    lines = mask_durations(captured.out).splitlines()
    assert sorted(lines[:2]) == ["checks/lint: fail", "checks/review: pass"]
    assert lines[2:] == ["checks: escalation", "escalation at lint · spent Ns"]
    assert captured.err == f"{handoff_text}\n"
    state = read_project_state()
    assert (state["node"], state["stopped"], state["reason"]) == (
        "checks",
        "escalation",
        handoff_text,
    )
    assert read_project_journal(project)[-1]["node"] == "lint"


def test_a_fanned_out_failure_never_escalates(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project,
        "fan",
        {
            "nodes.typecheck": {
                "command": "workgraph-no-such-cmd",
                "transitions": {"fail": "ESCALATE"},
            }
        },
    )
    assert main(["run", "fan", "input"]) == 0
    lines = mask_durations(capsys.readouterr().out).splitlines()
    assert sorted(lines[:2]) == ["checks/lint: pass", "checks/typecheck: fail"]
    assert lines[2:] == ["checks: fail", "END · spent Ns"]
    typecheck_end = find_event(project, "typecheck#1", "end")
    assert "failure" in typecheck_end
    assert typecheck_end["target"] is None


def write_store_fan_with_escalating_audit(project: Path) -> None:
    """Write store_fan with an audit node that can route stale to ESCALATE, and queue its responses."""
    write_workflow(
        project,
        "store_fan",
        {
            "nodes.audit": {
                "agent": "auditor",
                "outcomes": ["pass", "fail", "stale"],
                "store": "audit",
                "read": ["brief", "critique"],
                "transitions": {"stale": "ESCALATE"},
            }
        },
    )
    queue_agent_responses(project, "designer", build_outcome_response("done", "Brief."))
    queue_agent_responses(
        project,
        "critic",
        build_outcome_response("pass", "Critique 1."),
        build_outcome_response("pass", "Critique 2."),
    )
    queue_agent_responses(project, "auditor", STALE_RESPONSE, build_outcome_response("pass"))
    queue_agent_responses(project, "summarizer", build_outcome_response("done"))


def test_an_escalating_fanned_out_node_leaves_its_slot_and_a_sibling_writes_its_own(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_store_fan_with_escalating_audit(project)
    assert main(["run", "store_fan", "issue #9"]) == 3
    captured = capsys.readouterr()
    lines = mask_durations(captured.out).splitlines()
    assert lines[0] == "design: done"
    assert sorted(lines[1:4]) == [
        "review/audit: stale",
        "review/critique: pass",
        "review/probe: pass",
    ]
    assert lines[4:] == ["review: escalation", "escalation at audit · spent Ns"]
    assert captured.err == "Spec changed.\n"
    assert read_project_state()["store"] == {"brief": "Brief.", "critique": "Critique 1."}


def test_resume_after_a_fan_out_escalation_delivers_the_store_the_siblings_wrote(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_store_fan_with_escalating_audit(project)
    assert main(["run", "store_fan", "issue #9"]) == 3
    capsys.readouterr()
    assert main(["resume"]) == 0
    lines = mask_durations(capsys.readouterr().out).splitlines()
    assert sorted(lines[:3]) == [
        "review/audit: pass",
        "review/critique: pass",
        "review/probe: pass",
    ]
    assert lines[3:] == ["review: pass", "summarize: done", "END · spent Ns"]
    assert find_event(project, "audit#1", "start")["store"] == {"brief": "Brief."}
    assert find_event(project, "audit#2", "start")["store"] == {
        "brief": "Brief.",
        "critique": "Critique 1.",
    }


def test_resume_after_a_fan_out_escalation_re_enters_the_map_node(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "escalating_fan")
    queue_agent_responses(
        project,
        "reviewer",
        build_outcome_response("stale", "Spec changed.", session="review-1"),
        build_outcome_response("pass"),
    )
    assert main(["run", "escalating_fan", "input"]) == 3
    capsys.readouterr()
    assert main(["resume"]) == 0
    lines = mask_durations(capsys.readouterr().out).splitlines()
    assert sorted(lines[:2]) == ["checks/lint: pass", "checks/review: pass"]
    assert lines[2:] == ["checks: pass", "END · spent Ns"]
    assert read_project_state()["visits"] == {"checks": 1}
    started_node_runs = {
        event["node"] for event in read_project_journal(project) if event["event"] == "start"
    }
    assert {"checks#2", "review#2", "lint#2"} <= started_node_runs
    assert find_event(project, "review#2", "start")["session"] == "review-1"


def test_run_refuses_the_record_of_a_fan_out_escalation(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "escalating_fan")
    queue_agent_responses(project, "reviewer", STALE_RESPONSE)
    assert main(["run", "escalating_fan", "input"]) == 3
    capsys.readouterr()
    assert main(["run", "escalating_fan", "input"]) == 1
    assert capsys.readouterr().err == (
        "a run is stopped at checks; resume it, or pass --discard to start a new run\n"
    )


def test_status_after_a_fan_out_escalation_names_the_escalating_node(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "escalating_fan")
    queue_agent_responses(project, "reviewer", STALE_RESPONSE)
    assert main(["run", "escalating_fan", "input"]) == 3
    capsys.readouterr()
    assert main(["status"]) == 0
    assert mask_durations(capsys.readouterr().out) == (
        "escalation at review · spent Ns\nSpec changed.\nspent time: N s\n"
    )

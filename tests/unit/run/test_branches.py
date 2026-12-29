"""Unit tests of the branches of a map node."""

import json
import os
import shlex
import signal
import time
from collections.abc import Callable
from contextlib import nullcontext
from pathlib import Path
from typing import Any, cast

import pytest

from tests.util.harness_output import (
    build_claude_session_event,
    build_outcome_response,
    find_flag_value,
    queue_agent_responses,
    read_agent_prompts,
    read_spawn_argv,
)
from tests.util.journal_events import (
    build_branch_budget_event,
    build_branch_end_event,
    build_branch_entry,
    build_branch_start_event,
    build_end_event,
    build_event,
    build_start_event,
    write_previous_run,
)
from tests.util.paths import FIXTURES_DIR, RUN_STATE_DIR
from tests.util.processes import (
    build_interrupt_once_command,
    build_journal_wait,
    install_script,
    list_progress_lines,
    sort_fan_out_lines,
    wait_until_process_group_ends,
    write_executable,
)
from tests.util.run_records import (
    AtLeastSeconds,
    build_command_handoff,
    find_event,
    list_start_handoffs_after_the_resume,
    read_journal_events,
    read_node_run_file,
    read_project_journal,
    read_project_journal_events,
    read_project_state,
)
from tests.util.workflow_files import write_and_load_workflow
from workgraph.harness.harness import NodeFailure
from workgraph.run import (
    BudgetStop,
    Park,
    find_branch_ending_event,
    group_fan_out_events,
    read_first_node,
    resume_run,
    run_workflow,
)

COPY_STATE_AFTER_THE_END_OF_TEST_COMMAND = shlex.join(
    [
        "sh",
        "-c",
        build_journal_wait('"end".*"test#1"')
        + "; cp .workgraph/run-state/state.json state-copy.json",
    ]
)


INTERRUPT_ONCE_AFTER_THE_END_OF_REPORT_COMMAND = build_interrupt_once_command("report#1")
SLEEP_ONCE_COMMAND = "sh -c 'test -f slept || { touch slept; sleep 10; }'"
ADD_AN_HOUR_TO_THE_HARD_LIMIT = [("add", "budget.time_hard", "1h")]


def build_acceptance_handoff() -> dict[str, str]:
    """Return the handoff that the acceptance node of resumed_review passes on."""
    command_handoff = build_command_handoff("echo All criteria hold", 0, "done", "acceptance#1")
    return {"source": "acceptance", "text": f"{command_handoff}\n\nstdout:\nAll criteria hold"}


def build_passed_review_handoff() -> dict[str, str]:
    """Return the handoff of a review of resumed_review whose branches all gave pass."""
    spec_handoff = build_command_handoff("true", 0, "pass", "spec-review#1")
    return {
        "source": "review",
        "text": (
            f"spec-review: pass\n{spec_handoff}\n\nstandards-review: pass\n\n"
            "overengineering-review: pass\n\ntest-review: pass"
        ),
    }


def build_prepared_handoff() -> dict[str, str]:
    """Return the handoff that the prepare node of branched_checks passes on."""
    command_handoff = build_command_handoff("printf prepared", 0, "pass", "prepare#1")
    return {"source": "prepare", "text": f"{command_handoff}\n\nstdout:\nprepared"}


def build_storing_node(command: str, slot: str, targets: dict[str, str]) -> dict[str, object]:
    """Return a command node that hands off its stdout on exit 0 and writes it to the slot."""
    return {
        "command": command,
        "store": slot,
        "outcomes": [
            {"name": "pass", "exit": 0, "handoff": "stdout"},
            {"name": "fail", "exit": "catchall"},
        ],
        "transitions": targets,
    }


def test_a_transition_of_the_map_node_sets_the_visit_count_of_a_fanned_out_node_to_zero(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(
        project,
        "fan",
        {"nodes.checks.transitions.pass": [{"to": "END", "set": {"lint.visits": 0}}]},
    )
    run_workflow("fan", workflow, "input", project)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "checks/lint: pass",
        "checks/typecheck: pass",
        "checks: pass",
        "END · spent Ns",
    ]
    assert captured.err == ""
    assert find_event(project, "checks#1", "end")["changed_values"] == {"lint.visits": 0}
    assert read_project_state()["visits"] == {"checks": 1, "lint": 0, "typecheck": 1}


def test_resume_sets_the_visit_count_of_a_fanned_out_node_to_zero(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(project, "handoff_through_fan")
    queue_agent_responses(project, "planner", build_outcome_response("done"))
    queue_agent_responses(project, "builder", json.dumps({"type": "result", "is_error": True}))
    with pytest.raises(NodeFailure):
        run_workflow("handoff_through_fan", workflow, "input", project)
    assert read_project_state()["visits"] == {"plan": 1, "lint": 1, "checks": 1}
    capsys.readouterr()
    queue_agent_responses(project, "builder", build_outcome_response("done"))
    resume_run(project, value_changes=[("set", "lint.visits", "0")])
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == ["build: done", "END · spent Ns"]
    assert captured.err == ""
    [resume_event] = read_project_journal_events(Path(), "resume")
    assert resume_event["changed_values"] == {"lint.visits": 0}
    assert read_project_state()["visits"] == {"plan": 1, "lint": 0, "checks": 1, "build": 1}


@pytest.mark.parametrize(
    ("tester_response", "lines", "copied_values", "lint_and_test_visits", "test_entry"),
    [
        pytest.param(
            build_outcome_response("pass", cost=0.25, session="test-session"),
            ["checks/lint: pass", "checks/test: pass", "checks: pass"],
            (0.25, {"test": 1}, {"test": "test-session"}),
            {"lint": 1, "test": 1},
            {"outcome": "pass", "block": "test: pass"},
            id="a-node-run-with-an-outcome",
        ),
        pytest.param(
            json.dumps({"type": "result", "total_cost_usd": 0.25}) + "\tEXIT1",
            ["checks/lint: pass", "checks/test: failure", "checks: fail"],
            (0.25, {}, None),
            {"lint": 1},
            {"node": "test", "handoff": None, "dropped_instruction": False},
            id="a-failed-node-run",
        ),
    ],
)
def test_the_run_state_holds_the_cost_and_the_visit_of_an_ended_node_run_while_another_branch_runs(
    project: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    tester_response: str,
    lines: list[str],
    copied_values: tuple[float, dict[str, int], dict[str, str] | None],
    lint_and_test_visits: dict[str, int],
    test_entry: dict[str, object],
) -> None:
    workflow = write_and_load_workflow(
        project,
        "cost_map",
        {
            "nodes.checks.map": ["lint", "test"],
            "nodes.review": None,
            "nodes.lint.command": COPY_STATE_AFTER_THE_END_OF_TEST_COMMAND,
        },
    )
    queue_agent_responses(project, "tester", tester_response)
    run_workflow("cost_map", workflow, "input", project)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [*lines, "END · spent Ns · $0.25"]
    assert captured.err == ""
    copied_state = json.loads((project / "state-copy.json").read_text())
    assert (
        copied_state["spent_cost"],
        copied_state["visits"],
        copied_state.get("sessions"),
    ) == copied_values
    assert copied_state["fan_out"]["checks"]["branches"]["test"] == test_entry
    final_state = read_project_state()
    assert (final_state["spent_cost"], final_state["visits"]) == (
        0.25,
        {"checks": 1, **lint_and_test_visits},
    )
    assert find_event(project, "checks#1", "end")["cost"] == 0.25


@pytest.mark.parametrize(
    ("spec_reviews", "validate_command", "lines", "outcome", "block"),
    [
        pytest.param(
            [("stale", "Spec is stale.")],
            "true",
            ["review/spec-review: stale"],
            "stale",
            "spec-review: stale\nSpec is stale.",
            id="the-first-node-reports-stale",
        ),
        pytest.param(
            [("fail", "Found a gap.")],
            "true",
            ["review/spec-review: fail"],
            "fail",
            "spec-review: fail\nFound a gap.",
            id="the-first-node-reports-fail",
        ),
        pytest.param(
            [("pass", "Review ok.")],
            "true",
            ["review/spec-review/validate-spec-review: pass", "review/spec-review: pass"],
            "pass",
            "spec-review: pass\nReview ok.",
            id="the-check-passes",
        ),
        pytest.param(
            [("pass", "Review ok."), ("stale", "Still stale.")],
            "false",
            [
                "review/spec-review/validate-spec-review: fail",
                "review/spec-review: pass",
                "review/spec-review: stale",
            ],
            "stale",
            "spec-review: stale\nStill stale.",
            id="the-check-sends-the-review-back",
        ),
    ],
)
def test_a_branch_gives_the_outcome_of_its_last_node_run(
    project: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    spec_reviews: list[tuple[str, str]],
    validate_command: str,
    lines: list[str],
    outcome: str,
    block: str,
) -> None:
    workflow = write_and_load_workflow(
        project, "branched_review", {"nodes.validate-spec-review.command": validate_command}
    )
    queue_agent_responses(
        project, "spec-review", *(build_outcome_response(*review) for review in spec_reviews)
    )
    queue_agent_responses(project, "test-review", build_outcome_response("pass"))
    run_workflow("branched_review", workflow, "input", project)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        *lines,
        "review/test-review: pass",
        f"review: {outcome}",
        "END · spent Ns",
    ]
    assert captured.err == ""
    review_end = find_event(project, "review#1", "end")
    assert (review_end["outcome"], review_end["handoff"]) == (
        outcome,
        f"{block}\n\ntest-review: pass",
    )


def build_no_tier_blocks() -> list[str]:
    """Return the blocks of the two check nodes that exit 1 and report error."""
    security_handoff = build_command_handoff(
        "sh .workgraph/scripts/needs-tier.sh standard", 1, "error", "security-review#1"
    )
    architecture_handoff = build_command_handoff(
        "sh .workgraph/scripts/needs-tier.sh high", 1, "error", "architecture-review#1"
    )
    return [
        f"security-review: error\n{security_handoff}",
        f"architecture-review: error\n{architecture_handoff}",
    ]


def build_parked_lines(review_handoff: str) -> list[str]:
    """Return the lines of a park at ask-human that shows the handoff of review."""
    return [
        "ask-human: parked",
        "parked at ask-human from review: A Review could not run. Remove the cause that the"
        " handoff names, then resume. · spent Ns",
        "Review material from review:",
        *review_handoff.splitlines(),
    ]


@pytest.mark.parametrize(
    (
        "tier_command",
        "security_response",
        "outcome",
        "agents",
        "build_blocks",
        "branch_lines",
        "build_closing_lines",
        "stop",
    ),
    [
        pytest.param(
            "echo Risk tier of the run: low",
            None,
            "pass",
            ["spec-review"],
            lambda: ["security-review: skipped", "architecture-review: skipped"],
            [
                "review/architecture-review: skipped",
                "review/security-review: skipped",
                "review/spec-review: pass",
            ],
            lambda review_handoff: ["pr: pass", "END · spent Ns"],
            nullcontext(),
            id="low-tier",
        ),
        pytest.param(
            "echo Risk tier of the run: standard",
            build_outcome_response("fail", "Injection."),
            "fail",
            ["security-review", "spec-review"],
            lambda: ["security-review: fail\nInjection.", "architecture-review: skipped"],
            [
                "review/architecture-review: skipped",
                "review/security-review/security-review-agent: fail",
                "review/security-review: needed",
                "review/spec-review: pass",
            ],
            lambda review_handoff: ["implement: pass", "END · spent Ns"],
            nullcontext(),
            id="failing-security-review",
        ),
        pytest.param(
            "echo Risk tier of the run: standard",
            json.dumps({"type": "result"}) + "\tEXIT1",
            "broken",
            ["security-review", "spec-review"],
            lambda: [
                "security-review: FAILURE\nnode 'security-review-agent': agent exited with code 1",
                "architecture-review: skipped",
            ],
            [
                "review/architecture-review: skipped",
                "review/security-review/security-review-agent: failure",
                "review/security-review: needed",
                "review/spec-review: pass",
            ],
            build_parked_lines,
            pytest.raises(Park),
            id="failing-security-agent",
        ),
        pytest.param(
            "echo no tier",
            None,
            "error",
            ["spec-review"],
            build_no_tier_blocks,
            [
                "review/architecture-review: error",
                "review/security-review: error",
                "review/spec-review: pass",
            ],
            build_parked_lines,
            pytest.raises(Park),
            id="handoff-without-a-risk-tier",
        ),
    ],
)
def test_an_optional_review_runs_only_at_its_risk_tier(
    project: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    tier_command: str,
    security_response: str | None,
    outcome: str,
    agents: list[str],
    build_blocks: Callable[[], list[str]],
    branch_lines: list[str],
    build_closing_lines: Callable[[str], list[str]],
    stop: Any,
) -> None:
    workflow = write_and_load_workflow(
        project, "optional_review", {"nodes.risk-tier.command": tier_command}
    )
    install_script(
        FIXTURES_DIR / "scripts" / "needs_tier.sh",
        project / ".workgraph" / "scripts" / "needs-tier.sh",
    )
    queue_agent_responses(project, "spec-review", build_outcome_response("pass", "Looks good."))
    if security_response is not None:
        queue_agent_responses(project, "security-review", security_response)
    with stop:
        run_workflow("optional_review", workflow, "input", project)
    captured = capsys.readouterr()
    review_handoff = "\n\n".join(["spec-review: pass\nLooks good.", *build_blocks()])
    assert sort_fan_out_lines(captured.out, 1, 1 + len(branch_lines)) == [
        "risk-tier: done",
        *branch_lines,
        f"review: {outcome}",
        *build_closing_lines(review_handoff),
    ]
    assert captured.err == ""
    review_end = find_event(project, "review#1", "end")
    assert (review_end["outcome"], review_end["handoff"]) == (outcome, review_handoff)
    assert sorted(find_flag_value(argv, "--agent") for argv in read_spawn_argv(project)) == agents


def test_a_branch_goes_on_while_another_branch_goes_back_to_its_first_node_and_fails(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_executable(project / "lint-once", '#!/bin/sh\nrm "$0"\n')
    workflow = write_and_load_workflow(
        project,
        "branched_checks",
        {
            "nodes.lint.command": "./lint-once",
            "nodes.typecheck.command": "false",
            "nodes.smoke.command": shlex.join(["sh", "-c", build_journal_wait('"failure"')]),
        },
    )
    run_workflow("branched_checks", workflow, "input", project)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "prepare: pass",
        "checks/lint/typecheck: fail",
        "checks/lint: failure",
        "checks/lint: pass",
        "checks/smoke/report: pass",
        "checks/smoke: pass",
        "checks: fail",
        "END · spent Ns",
    ]
    assert captured.err == ""
    checks_end = find_event(project, "checks#1", "end")
    assert (checks_end["outcome"], checks_end["handoff"]) == (
        "fail",
        "lint: FAILURE\n"
        "node 'lint': spawn failure: [Errno 2] No such file or directory: './lint-once'\n\n"
        "smoke: pass",
    )
    state = read_project_state()
    assert state["visits"] == {
        "prepare": 1,
        "checks": 1,
        "lint": 1,
        "typecheck": 1,
        "smoke": 1,
        "report": 1,
    }
    assert state["node_runs"] == {
        "prepare": 1,
        "checks": 1,
        "lint": 2,
        "typecheck": 1,
        "smoke": 1,
        "report": 1,
    }


def test_a_failed_later_node_ends_its_branch_with_the_message_that_names_the_node(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(
        project,
        "branched_checks",
        {
            "nodes.lint": {
                "agent": "linter",
                "outcomes": ["pass"],
                "transitions": {"pass": "typecheck"},
            },
            "nodes.typecheck": {
                "agent": "checker",
                "outcomes": ["pass"],
                "transitions": {"pass": "END"},
            },
        },
    )
    queue_agent_responses(project, "linter", build_outcome_response("pass", cost=0.25))
    queue_agent_responses(
        project, "checker", json.dumps({"type": "result", "total_cost_usd": 0.5}) + "\tEXIT1"
    )
    run_workflow("branched_checks", workflow, "input", project)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "prepare: pass",
        "checks/lint/typecheck: failure",
        "checks/lint: pass",
        "checks/smoke/report: pass",
        "checks/smoke: pass",
        "checks: fail",
        "END · spent Ns · $0.75",
    ]
    assert captured.err == ""
    message = "node 'typecheck': agent exited with code 1"
    checks_end = find_event(project, "checks#1", "end")
    assert (checks_end["handoff"], checks_end["cost"]) == (
        f"lint: FAILURE\n{message}\n\nsmoke: pass",
        0.75,
    )
    typecheck_end = find_event(project, "typecheck#1", "end")
    assert (typecheck_end["failure"], typecheck_end["target"]) == (message, None)
    state = read_project_state()
    assert (state["spent_cost"], state["visits"]) == (
        0.75,
        {"prepare": 1, "checks": 1, "lint": 1, "smoke": 1, "report": 1},
    )


def test_the_block_of_a_branch_whose_node_runs_all_forward_is_its_first_line(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(project, "branched_checks")
    run_workflow("branched_checks", workflow, "input", project)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "prepare: pass",
        "checks/lint/typecheck: pass",
        "checks/lint: pass",
        "checks/smoke/report: pass",
        "checks/smoke: pass",
        "checks: pass",
        "END · spent Ns",
    ]
    assert captured.err == ""
    assert find_event(project, "checks#1", "end")["handoff"] == "lint: pass\n\nsmoke: pass"
    for node_run_name in ("lint#1", "typecheck#1", "smoke#1", "report#1"):
        assert find_event(project, node_run_name, "start")["handoff"] == build_prepared_handoff()


def test_workgraph_resumes_the_agent_session_and_journals_the_branch_fields_of_a_branch_that_loops(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    check_once = shlex.join(["sh", "-c", "test -f checked || { touch checked; exit 1; }"])
    workflow = write_and_load_workflow(
        project,
        "branched_review",
        {
            "nodes.validate-spec-review.command": check_once,
            "nodes.validate-spec-review.transitions.fail": [
                {"to": "spec-review", "set": {"validate-spec-review.visits": 0}}
            ],
        },
    )
    queue_agent_responses(
        project,
        "spec-review",
        build_outcome_response("pass", "First review.", cost=0.5, session="spec-session"),
        build_outcome_response("pass", "Second review.", cost=0.75, session="spec-session"),
    )
    queue_agent_responses(project, "test-review", build_outcome_response("pass", cost=0.125))
    run_workflow("branched_review", workflow, "input", project)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "review/spec-review/validate-spec-review: fail",
        "review/spec-review/validate-spec-review: pass",
        "review/spec-review: pass",
        "review/spec-review: pass",
        "review/test-review: pass",
        "review: pass",
        "END · spent Ns · $0.88",
    ]
    assert captured.err == ""
    check_handoff = build_command_handoff(check_once, 1, "fail", "validate-spec-review#1")
    assert read_agent_prompts(project, "spec-review") == [
        "input",
        f"Handoff from validate-spec-review:\n{check_handoff}",
    ]
    first_argv, second_argv = [
        argv
        for argv in read_spawn_argv(project)
        if find_flag_value(argv, "--agent") == "spec-review"
    ]
    assert "--resume" not in first_argv
    assert find_flag_value(second_argv, "--resume") == "spec-session"
    branch_fields = {"map": "review", "branch": "spec-review"}
    agent_start = {"event": "start", "kind": "agent", "harness": "claude", **branch_fields}
    command_start = {"event": "start", "kind": "command", **branch_fields}
    end = {"event": "end", **branch_fields}
    agent_end = {
        **end,
        "outcome": "pass",
        "tone": "neutral",
        "target": "validate-spec-review",
        "session": "spec-session",
    }
    assert [event for event in read_journal_events() if event.get("branch") == "spec-review"] == [
        {**agent_start, "node": "spec-review#1", "handoff": None},
        {**agent_end, "node": "spec-review#1", "handoff": "First review.", "cost": 0.5},
        {
            **command_start,
            "node": "validate-spec-review#1",
            "handoff": {"source": "spec-review", "text": "First review."},
        },
        {
            **end,
            "node": "validate-spec-review#1",
            "outcome": "fail",
            "tone": "failure",
            "handoff": check_handoff,
            "target": "spec-review",
            "cost": 0,
            "changed_values": {"validate-spec-review.visits": 0},
        },
        {
            **agent_start,
            "node": "spec-review#2",
            "handoff": {"source": "validate-spec-review", "text": check_handoff},
            "session": "spec-session",
        },
        {**agent_end, "node": "spec-review#2", "handoff": "Second review.", "cost": 0.25},
        {
            **command_start,
            "node": "validate-spec-review#2",
            "handoff": {"source": "spec-review", "text": "Second review."},
        },
        {
            **end,
            "node": "validate-spec-review#2",
            "outcome": "pass",
            "tone": "success",
            "handoff": None,
            "target": "END",
            "cost": 0,
        },
    ]
    assert find_event(project, "review#1", "end")["cost"] == 0.875
    state = read_project_state()
    assert state["spent_cost"] == 0.875
    assert state["visits"] == {
        "review": 1,
        "spec-review": 2,
        "validate-spec-review": 1,
        "test-review": 1,
    }


def test_a_condition_on_a_visit_count_ends_the_loop_of_a_branch_at_the_third_node_run(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(
        project,
        "branched_checks",
        {
            "nodes.typecheck.command": "false",
            "nodes.typecheck.transitions.fail": [
                {"when": "lint.visits < 3", "to": "lint"},
                {"to": "END"},
            ],
        },
    )
    run_workflow("branched_checks", workflow, "input", project)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "prepare: pass",
        *["checks/lint/typecheck: fail"] * 3,
        *["checks/lint: pass"] * 3,
        "checks/smoke/report: pass",
        "checks/smoke: pass",
        "checks: fail",
        "END · spent Ns",
    ]
    assert captured.err == ""
    typecheck_handoff = build_command_handoff("false", 1, "fail", "typecheck#3")
    assert find_event(project, "checks#1", "end")["handoff"] == (
        f"lint: fail\n{typecheck_handoff}\n\nsmoke: pass"
    )
    state = read_project_state()
    node_runs = {"prepare": 1, "checks": 1, "lint": 3, "typecheck": 3, "smoke": 1, "report": 1}
    assert (state["node_runs"], state["visits"]) == (node_runs, node_runs)


def test_a_condition_in_a_branch_reads_the_cost_of_a_node_run_that_ended_in_another_branch(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(
        project,
        "branched_checks",
        {
            "nodes.smoke": {
                "agent": "smoker",
                "outcomes": ["pass"],
                "transitions": {"pass": "report"},
            },
            "nodes.lint.command": shlex.join(["sh", "-c", build_journal_wait('"end".*"smoke#1"')]),
            "nodes.lint.transitions.pass": [
                {"when": "spent_cost >= 0.25", "to": "typecheck"},
                {"to": "END"},
            ],
        },
    )
    queue_agent_responses(project, "smoker", build_outcome_response("pass", cost=0.25))
    run_workflow("branched_checks", workflow, "input", project)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "prepare: pass",
        "checks/lint/typecheck: pass",
        "checks/lint: pass",
        "checks/smoke/report: pass",
        "checks/smoke: pass",
        "checks: pass",
        "END · spent Ns · $0.25",
    ]
    assert captured.err == ""


def test_a_condition_on_the_spent_time_ends_the_loop_of_a_branch(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(
        project,
        "branched_checks",
        {
            "nodes.lint.command": "sleep 0.2",
            "nodes.lint.transitions.fail": "typecheck",
            "nodes.lint.transitions.pass": [
                {"when": "spent_time < 1", "to": "lint"},
                {"to": "END"},
            ],
        },
    )
    run_workflow("branched_checks", workflow, "input", project)
    captured = capsys.readouterr()
    state = read_project_state()
    lint_node_runs = cast(dict[str, int], state["node_runs"])["lint"]
    assert lint_node_runs >= 2
    assert list_progress_lines(captured.out) == [
        "prepare: pass",
        *["checks/lint: pass"] * lint_node_runs,
        "checks/smoke/report: pass",
        "checks/smoke: pass",
        "checks: pass",
        "END · spent Ns",
    ]
    assert captured.err == ""
    assert state["spent_time"] == AtLeastSeconds(1)


def test_the_hard_limit_kills_the_second_node_run_of_a_branch_at_the_end_time_of_the_run(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(
        project,
        "branched_checks",
        {
            "budget.time_hard": 3,
            "nodes.lint.command": "sleep 1.5",
            "nodes.typecheck.command": shlex.join(["sh", "-c", "sleep 2; touch typechecked"]),
        },
    )
    with pytest.raises(BudgetStop) as raised_error:
        run_workflow("branched_checks", workflow, "input", project)
    assert str(raised_error.value) == "node 'checks': budget.time_hard of 3 s reached"
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "prepare: pass",
        "checks/lint/typecheck: failure",
        "checks/lint: pass",
        "checks/smoke/report: pass",
        "checks/smoke: pass",
        "checks: failure",
        "checks: budget",
        "budget at checks · spent Ns",
    ]
    assert captured.err == ""
    assert find_event(project, "typecheck#1", "end")["failure"] == (
        "node 'typecheck': budget.time_hard of 3 s reached"
    )
    assert not (project / "typechecked").exists()


def test_a_resume_after_an_interrupt_in_a_later_node_starts_only_that_node_with_the_handoff_that_it_had_received(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    interrupt_after_the_other_branches = build_interrupt_once_command(
        "standards-review#1", "overengineering-review#1", "test-review#1"
    )
    workflow = write_and_load_workflow(
        project,
        "resumed_review",
        {"nodes.validate-spec-review.command": interrupt_after_the_other_branches},
    )
    with pytest.raises(KeyboardInterrupt):
        run_workflow("resumed_review", workflow, "input", project)
    interrupted_output = capsys.readouterr()
    assert list_progress_lines(interrupted_output.out) == [
        "acceptance: done",
        "review/overengineering-review: pass",
        "review/spec-review: pass",
        "review/standards-review: pass",
        "review/test-review: pass",
        "interrupted at review · spent Ns",
    ]
    assert interrupted_output.err == ""
    resume_run(project)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "review/spec-review/validate-spec-review: pass",
        "review: pass",
        "pr: done",
        "END · spent Ns",
    ]
    assert captured.err == ""
    spec_handoff = build_command_handoff("true", 0, "pass", "spec-review#1")
    assert list_start_handoffs_after_the_resume(project) == {
        "review#2": build_acceptance_handoff(),
        "validate-spec-review#2": {"source": "spec-review", "text": spec_handoff},
        "pr#1": build_passed_review_handoff(),
    }


@pytest.mark.parametrize(
    ("overrides", "standards_line", "started_branches"),
    [
        pytest.param({}, "review/standards-review: pass", ["test-review"], id="killed-branch"),
        pytest.param(
            {"nodes.standards-review.command": "./run-standards-review"},
            "review/standards-review: failure",
            ["standards-review", "test-review"],
            id="killed-and-failed-branch",
        ),
    ],
)
def test_a_resume_after_a_hard_limit_kill_starts_only_the_branches_without_an_outcome(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    overrides: dict[str, object],
    standards_line: str,
    started_branches: list[str],
) -> None:
    workflow = write_and_load_workflow(
        project,
        "resumed_review",
        {"budget.time_hard": 2, "nodes.test-review.command": SLEEP_ONCE_COMMAND, **overrides},
    )
    with pytest.raises(BudgetStop) as raised_error:
        run_workflow("resumed_review", workflow, "input", project)
    assert str(raised_error.value) == "node 'review': budget.time_hard of 2 s reached"
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "acceptance: done",
        "review/overengineering-review: pass",
        "review/spec-review/validate-spec-review: pass",
        "review/spec-review: pass",
        standards_line,
        "review/test-review: failure",
        "review: failure",
        "review: budget",
        "budget at review · spent Ns",
    ]
    assert captured.err == ""
    write_executable(project / "run-standards-review", "#!/bin/sh\n")
    resume_run(project, value_changes=ADD_AN_HOUR_TO_THE_HARD_LIMIT)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        *(f"review/{branch}: pass" for branch in started_branches),
        "review: pass",
        "pr: done",
        "END · spent Ns",
    ]
    assert captured.err == ""
    acceptance_handoff = build_acceptance_handoff()
    assert list_start_handoffs_after_the_resume(project) == {
        "review#2": acceptance_handoff,
        **{f"{branch}#2": acceptance_handoff for branch in started_branches},
        "pr#1": build_passed_review_handoff(),
    }


def test_a_map_node_run_that_goes_on_composes_its_outcome_and_its_handoff_from_every_branch_in_map_order(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_and_load_workflow(project, "resumed_review", {"nodes.review.transitions.fail": "END"})
    received_handoff = ["acceptance", "All criteria hold"]
    write_previous_run(
        project,
        "resumed_review",
        "review",
        "failure",
        handoff=received_handoff,
        fan_out={
            "review": {
                "store": {},
                "branches": {
                    "test-review": {"outcome": "pass", "block": "test-review: pass\nKept tests."},
                    "standards-review": {
                        "outcome": "fail",
                        "block": "standards-review: fail\nKept standards.",
                    },
                    "spec-review": {
                        "node": "validate-spec-review",
                        "handoff": ["spec-review", "Report."],
                        "dropped_instruction": False,
                    },
                    "overengineering-review": {
                        "outcome": "pass",
                        "block": "overengineering-review: pass",
                    },
                },
            }
        },
    )
    resume_run(project)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "review/spec-review/validate-spec-review: pass",
        "review: fail",
        "END · spent Ns",
    ]
    assert captured.err == ""
    start_event = find_event(project, "review#1", "start")
    assert list(start_event["kept_branches"].items()) == [
        ("standards-review", "fail"),
        ("overengineering-review", "pass"),
        ("test-review", "pass"),
    ]
    review_end = find_event(project, "review#1", "end")
    assert (review_end["outcome"], review_end["handoff"]) == (
        "fail",
        "spec-review: pass\nReport.\n\n"
        "standards-review: fail\nKept standards.\n\n"
        "overengineering-review: pass\n\n"
        "test-review: pass\nKept tests.",
    )


def build_entry_at(node_name: str) -> dict[str, object]:
    """Return the entry of a branch that runs the node next with the handoff of acceptance."""
    return build_branch_entry(node_name, handoff=["acceptance", "All criteria hold"])


def test_a_map_node_run_that_goes_on_without_a_kept_branch_writes_empty_kept_branches(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_and_load_workflow(project, "resumed_review")
    entries = {
        first_node: build_entry_at(first_node)
        for first_node in (
            "test-review",
            "overengineering-review",
            "spec-review",
            "standards-review",
        )
    }
    write_previous_run(
        project,
        "resumed_review",
        "review",
        "failure",
        handoff=["acceptance", "All criteria hold"],
        fan_out={"review": {"store": {}, "branches": entries}},
    )
    resume_run(project)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "review/overengineering-review: pass",
        "review/spec-review/validate-spec-review: pass",
        "review/spec-review: pass",
        "review/standards-review: pass",
        "review/test-review: pass",
        "review: pass",
        "pr: done",
        "END · spent Ns",
    ]
    assert captured.err == ""
    assert find_event(project, "review#1", "start")["kept_branches"] == {}


def test_a_resume_drops_the_branches_that_left_map_and_starts_a_new_branch_at_its_first_node(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_and_load_workflow(
        project,
        "resumed_review",
        {
            "nodes.review.map": ["spec-review", "test-review"],
            "nodes.standards-review": None,
            "nodes.overengineering-review": None,
        },
    )
    write_previous_run(
        project,
        "resumed_review",
        "review",
        "failure",
        handoff=["acceptance", "All criteria hold"],
        fan_out={
            "review": {
                "store": {},
                "branches": {
                    "standards-review": {"outcome": "fail", "block": "standards-review: fail"},
                    "overengineering-review": build_entry_at("overengineering-review"),
                    "test-review": {"outcome": "pass", "block": "test-review: pass\nKept."},
                },
            }
        },
    )
    resume_run(project)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "review/spec-review/validate-spec-review: pass",
        "review/spec-review: pass",
        "review: pass",
        "pr: done",
        "END · spent Ns",
    ]
    assert captured.err == ""
    assert find_event(project, "review#1", "start")["kept_branches"] == {"test-review": "pass"}
    spec_handoff = build_command_handoff("true", 0, "pass", "spec-review#1")
    assert find_event(project, "review#1", "end")["handoff"] == (
        f"spec-review: pass\n{spec_handoff}\n\ntest-review: pass\nKept."
    )
    assert find_event(project, "spec-review#1", "start")["handoff"] == {
        "source": "acceptance",
        "text": "All criteria hold",
    }


@pytest.mark.parametrize(
    "lost_node",
    [
        pytest.param("ghost", id="undeclared-node"),
        pytest.param("test-review", id="node-of-another-branch"),
    ],
)
def test_a_resume_starts_a_branch_that_lost_the_node_of_its_entry_at_its_first_node(
    project: Path, capsys: pytest.CaptureFixture[str], lost_node: str
) -> None:
    write_and_load_workflow(project, "resumed_review")
    write_previous_run(
        project,
        "resumed_review",
        "review",
        "failure",
        handoff=["acceptance", "All criteria hold"],
        instruction="Use the cache.",
        fan_out={
            "review": {
                "store": {},
                "branches": {
                    "spec-review": {
                        "node": lost_node,
                        "handoff": ["spec-review", "Report."],
                        "dropped_instruction": True,
                    },
                    "standards-review": {"outcome": "pass", "block": "standards-review: pass"},
                    "overengineering-review": {
                        "outcome": "pass",
                        "block": "overengineering-review: pass",
                    },
                    "test-review": {"outcome": "pass", "block": "test-review: pass"},
                },
            }
        },
    )
    resume_run(project)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "review/spec-review/validate-spec-review: pass",
        "review/spec-review: pass",
        "review: pass",
        "pr: done",
        "END · spent Ns",
    ]
    assert captured.err == ""
    assert find_event(project, "spec-review#1", "start")["handoff"] == {
        "source": "acceptance",
        "text": "All criteria hold",
    }
    assert not (project / RUN_STATE_DIR / "spec-review#1.instruction").exists()


@pytest.mark.parametrize(
    ("outcome_entries", "outcome"),
    [
        pytest.param(
            [{"name": "restate", "any": "stale"}, {"name": "done"}],
            "restate",
            id="named-outcome",
        ),
        pytest.param(
            [{"name": "restate", "all": "pass"}, {"name": "done"}],
            "done",
            id="outcome-that-no-condition-names",
        ),
    ],
)
def test_the_outcome_entries_of_a_changed_workflow_file_read_the_kept_outcomes(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    outcome_entries: list[dict[str, str]],
    outcome: str,
) -> None:
    write_and_load_workflow(
        project,
        "resumed_review",
        {
            "nodes.review.outcomes": outcome_entries,
            "nodes.review.transitions": {"restate": "END", "done": "END"},
        },
    )
    first_nodes = ("spec-review", "standards-review", "overengineering-review", "test-review")
    entries = {name: {"outcome": "pass", "block": f"{name}: pass"} for name in first_nodes}
    entries["spec-review"] = {"outcome": "stale", "block": "spec-review: stale"}
    write_previous_run(
        project,
        "resumed_review",
        "review",
        "failure",
        fan_out={"review": {"store": {}, "branches": entries}},
    )
    resume_run(project)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [f"review: {outcome}", "END · spent Ns"]
    assert captured.err == ""
    assert find_event(project, "review#1", "end")["outcome"] == outcome


def test_the_block_of_a_branch_that_only_forwards_is_its_first_line_after_a_resume_in_its_second_node(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(
        project,
        "branched_checks",
        {"nodes.typecheck.command": INTERRUPT_ONCE_AFTER_THE_END_OF_REPORT_COMMAND},
    )
    with pytest.raises(KeyboardInterrupt):
        run_workflow("branched_checks", workflow, "input", project)
    interrupted_output = capsys.readouterr()
    assert list_progress_lines(interrupted_output.out) == [
        "prepare: pass",
        "checks/lint: pass",
        "checks/smoke/report: pass",
        "checks/smoke: pass",
        "interrupted at checks · spent Ns",
    ]
    assert interrupted_output.err == ""
    resume_run(project)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "checks/lint/typecheck: pass",
        "checks: pass",
        "END · spent Ns",
    ]
    assert captured.err == ""
    assert find_event(project, "checks#2", "end")["handoff"] == "lint: pass\n\nsmoke: pass"


def test_a_branch_that_is_cut_after_two_node_runs_leaves_its_loop_at_the_third_one(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    interrupt_the_third_run = shlex.join(
        [
            "sh",
            "-c",
            'printf x >> lint-runs; if [ "$(cat lint-runs)" = xxx ]; then '
            + build_journal_wait('"end".*"report#1"')
            + "; kill -INT $PPID; sleep 10; fi",
        ]
    )
    workflow = write_and_load_workflow(
        project,
        "branched_checks",
        {
            "nodes.lint.command": interrupt_the_third_run,
            "nodes.typecheck.command": "false",
            "nodes.typecheck.transitions.fail": [
                {"when": "lint.visits < 3", "to": "lint"},
                {"to": "END"},
            ],
        },
    )
    with pytest.raises(KeyboardInterrupt):
        run_workflow("branched_checks", workflow, "input", project)
    interrupted_output = capsys.readouterr()
    assert list_progress_lines(interrupted_output.out) == [
        "prepare: pass",
        *["checks/lint/typecheck: fail"] * 2,
        *["checks/lint: pass"] * 2,
        "checks/smoke/report: pass",
        "checks/smoke: pass",
        "interrupted at checks · spent Ns",
    ]
    assert interrupted_output.err == ""
    resume_run(project)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "checks/lint/typecheck: fail",
        "checks/lint: pass",
        "checks: fail",
        "END · spent Ns",
    ]
    assert captured.err == ""
    typecheck_handoff = build_command_handoff("false", 1, "fail", "typecheck#3")
    assert find_event(project, "checks#2", "end")["handoff"] == (
        f"lint: fail\n{typecheck_handoff}\n\nsmoke: pass"
    )
    state = read_project_state()
    assert state["visits"] == {
        "prepare": 1,
        "checks": 1,
        "lint": 3,
        "typecheck": 3,
        "smoke": 1,
        "report": 1,
    }


@pytest.mark.parametrize(
    ("overrides", "first_spawn_end", "stop", "stopped_lines", "value_changes"),
    [
        pytest.param(
            {},
            "INTERRUPT",
            pytest.raises(KeyboardInterrupt),
            [
                "checks/lint: pass",
                "checks/smoke/report: pass",
                "checks/smoke: pass",
                "interrupted at checks · spent Ns",
            ],
            [],
            id="cut",
        ),
        pytest.param(
            {"budget.time_hard": 2},
            "SLEEP10",
            pytest.raises(BudgetStop),
            [
                "checks/lint/typecheck: failure",
                "checks/lint: pass",
                "checks/smoke/report: pass",
                "checks/smoke: pass",
                "checks: failure",
                "checks: budget",
                "budget at checks · spent Ns",
            ],
            ADD_AN_HOUR_TO_THE_HARD_LIMIT,
            id="killed",
        ),
    ],
)
def test_a_later_agent_node_resumes_its_agent_session_when_the_fan_out_goes_on(
    project: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    overrides: dict[str, object],
    first_spawn_end: str,
    stop: Any,
    stopped_lines: list[str],
    value_changes: list[tuple[str, str, str]],
) -> None:
    workflow = write_and_load_workflow(
        project,
        "branched_checks",
        {
            "nodes.typecheck": {
                "agent": "checker",
                "outcomes": ["pass"],
                "transitions": {"pass": "END"},
            },
            **overrides,
        },
    )
    wait_for_report = "RUN" + build_journal_wait('"end".*"report#1"')
    queue_agent_responses(
        project,
        "checker",
        "\t".join([wait_for_report, build_claude_session_event("check-1"), first_spawn_end]),
        build_outcome_response("pass"),
    )
    with stop:
        run_workflow("branched_checks", workflow, "input", project)
    stopped_output = capsys.readouterr()
    assert list_progress_lines(stopped_output.out) == ["prepare: pass", *stopped_lines]
    assert stopped_output.err == ""
    resume_run(project, value_changes=value_changes)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "checks/lint/typecheck: pass",
        "checks: pass",
        "END · spent Ns",
    ]
    assert captured.err == ""
    assert list(list_start_handoffs_after_the_resume(project)) == ["checks#2", "typecheck#2"]
    assert find_event(project, "typecheck#2", "start")["session"] == "check-1"
    [_, resumed_argv] = read_spawn_argv(project)
    assert find_flag_value(resumed_argv, "--resume") == "check-1"


def test_a_resume_with_no_branch_left_to_run_ends_the_map_node_run_without_a_fanned_out_node_run(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_and_load_workflow(project, "branched_checks")
    write_previous_run(
        project,
        "branched_checks",
        "checks",
        "failure",
        handoff=["prepare", "prepared"],
        node_runs={"prepare": 1, "checks": 1},
        fan_out={
            "checks": {
                "store": {},
                "branches": {
                    "lint": {"outcome": "pass", "block": "lint: pass"},
                    "smoke": {"outcome": "fail", "block": "smoke: fail"},
                },
            }
        },
    )
    resume_run(project, instruction="Use the cache.")
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == ["checks: fail", "END · spent Ns"]
    assert captured.err == ""
    events = read_project_journal(project)
    assert [event["event"] for event in events[2:]] == ["resume", "start", "end", "stop"]
    assert find_event(project, "checks#2", "start")["kept_branches"] == {
        "lint": "pass",
        "smoke": "fail",
    }
    checks_end = find_event(project, "checks#2", "end")
    assert (checks_end["outcome"], checks_end["handoff"], checks_end["cost"]) == (
        "fail",
        "lint: pass\n\nsmoke: fail",
        0,
    )
    state = read_project_state()
    assert "instruction" not in state
    assert "fan_out" not in state


def test_the_spent_cost_of_a_fan_out_over_two_map_node_runs_counts_each_ended_node_run_once(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(
        project, "cost_map", {"budget": {"cost": 1.0, "time_hard": 2}}
    )
    queue_agent_responses(project, "tester", build_outcome_response("pass", cost=0.25))
    queue_agent_responses(
        project,
        "reviewer",
        json.dumps({"type": "result", "total_cost_usd": 0.125}) + "\tSLEEP10",
        build_outcome_response("pass", cost=0.5),
    )
    with pytest.raises(BudgetStop):
        run_workflow("cost_map", workflow, "input", project)
    stopped_output = capsys.readouterr()
    assert list_progress_lines(stopped_output.out) == [
        "checks/lint: pass",
        "checks/review: failure",
        "checks/test: pass",
        "checks: failure",
        "checks: budget",
        "budget at checks · spent Ns · $0.38",
    ]
    assert stopped_output.err == ""
    resume_run(project, value_changes=ADD_AN_HOUR_TO_THE_HARD_LIMIT)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "checks/review: pass",
        "checks: pass",
        "END · spent Ns · $0.88",
    ]
    assert captured.err == ""
    assert find_event(project, "checks#1", "end")["cost"] == 0.375
    assert find_event(project, "checks#2", "end")["cost"] == 0.5
    assert read_project_state()["spent_cost"] == 0.875


def test_a_resume_of_a_run_state_without_visit_counts_of_fanned_out_nodes_starts_every_branch_at_its_first_node(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_and_load_workflow(project, "branched_checks")
    write_previous_run(
        project,
        "branched_checks",
        "checks",
        stop_reason="failure",
        handoff=["prepare", "prepared"],
        visits={"prepare": 1},
        node_runs={"prepare": 1, "checks": 1, "lint": 1, "smoke": 1},
        spent_time=1.0,
        spent_cost=0.0,
    )
    resume_run(project)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "checks/lint/typecheck: pass",
        "checks/lint: pass",
        "checks/smoke/report: pass",
        "checks/smoke: pass",
        "checks: pass",
        "END · spent Ns",
    ]
    assert captured.err == ""
    assert "kept_branches" not in find_event(project, "checks#2", "start")
    prepared_handoff = {"source": "prepare", "text": "prepared"}
    assert list_start_handoffs_after_the_resume(project) == {
        "checks#2": prepared_handoff,
        "lint#2": prepared_handoff,
        "typecheck#1": prepared_handoff,
        "smoke#2": prepared_handoff,
        "report#1": prepared_handoff,
    }
    assert read_project_state()["visits"] == {
        "prepare": 1,
        "checks": 1,
        "lint": 1,
        "typecheck": 1,
        "smoke": 1,
        "report": 1,
    }


def test_each_branch_keeps_or_drops_the_instruction_on_its_own(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    fail_once = shlex.join(["sh", "-c", "test -f checked || { touch checked; exit 1; }"])
    write_and_load_workflow(
        project,
        "branched_checks",
        {
            "nodes.typecheck.command": fail_once,
            "nodes.typecheck.outcomes": [
                {"name": "pass", "exit": 0, "handoff": "forward"},
                {"name": "fail", "exit": "catchall", "handoff": "output"},
            ],
            "nodes.smoke.outcomes": [
                {"name": "pass", "exit": 0, "handoff": "output"},
                {"name": "fail", "exit": "catchall"},
            ],
            "nodes.report": {
                "agent": "reporter",
                "outcomes": ["pass"],
                "transitions": {"pass": "END"},
            },
        },
    )
    write_previous_run(
        project,
        "branched_checks",
        "checks",
        stop_reason="failure",
        handoff=["prepare", "prepared"],
        node_runs={"prepare": 1, "checks": 1, "lint": 1, "smoke": 1},
        sessions={"report": "report-session"},
        spent_time=1.0,
        spent_cost=0.0,
    )
    queue_agent_responses(project, "reporter", "EXIT1", build_outcome_response("pass"))
    resume_run(project, instruction="I")
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "checks/lint/typecheck: fail",
        "checks/lint/typecheck: pass",
        "checks/lint: pass",
        "checks/lint: pass",
        "checks/smoke/report: pass",
        "checks/smoke: pass",
        "checks: pass",
        "END · spent Ns",
    ]
    assert captured.err == ""
    for node_run_name in ("lint#2", "smoke#2", "typecheck#1"):
        assert read_node_run_file(node_run_name, "instruction", project) == "I"
    for node_run_name in ("lint#3", "typecheck#2"):
        assert not (project / RUN_STATE_DIR / f"{node_run_name}.instruction").exists()
    smoke_handoff = build_command_handoff("true", 0, "pass", "smoke#2")
    assert read_agent_prompts(project, "reporter") == [
        f"Handoff from smoke:\n{smoke_handoff}",
        f"input\n\nHandoff from smoke:\n{smoke_handoff}",
    ]
    assert "instruction" not in read_project_state()


@pytest.mark.parametrize(
    "prepare_stores_the_slot",
    [
        pytest.param(True, id="the-slot-holds-a-value-at-the-start"),
        pytest.param(False, id="the-slot-holds-no-value-at-the-start"),
    ],
)
def test_a_later_node_reads_the_slot_of_another_branch_as_it_stood_at_the_start_of_the_map_node_run(
    project: Path, capsys: pytest.CaptureFixture[str], prepare_stores_the_slot: bool
) -> None:
    prepare_store = {"store": "shared"} if prepare_stores_the_slot else {}
    forward_entries = [
        {"name": "pass", "exit": 0, "handoff": "forward"},
        {"name": "fail", "exit": "catchall"},
    ]
    stdout_entries = [
        {"name": "pass", "exit": 0, "handoff": "stdout"},
        {"name": "fail", "exit": "catchall"},
    ]
    workflow = write_and_load_workflow(
        project,
        "branched_checks",
        {
            "nodes.prepare": {
                "command": "printf prepared",
                "outcomes": stdout_entries,
                "transitions": {"pass": "checks", "fail": "checks"},
                **prepare_store,
            },
            "nodes.lint": {
                "command": shlex.join(["sh", "-c", build_journal_wait('"end".*"smoke#1"')]),
                "store": "own",
                "outcomes": forward_entries,
                "transitions": {"pass": "typecheck", "fail": "END"},
            },
            "nodes.typecheck": {
                "command": "true",
                "read": ["shared", "own"],
                "outcomes": forward_entries,
                "transitions": {"pass": "END", "fail": "END"},
            },
            "nodes.smoke": {
                "command": "printf smoked",
                "store": "shared",
                "outcomes": stdout_entries,
                "transitions": {"pass": "report", "fail": "END"},
            },
        },
    )
    run_workflow("branched_checks", workflow, "input", project)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "prepare: pass",
        "checks/lint/typecheck: pass",
        "checks/lint: pass",
        "checks/smoke/report: pass",
        "checks/smoke: pass",
        "checks: pass",
        "END · spent Ns",
    ]
    assert captured.err == ""
    prepared_text = build_prepared_handoff()["text"]
    smoke_handoff = build_command_handoff("printf smoked", 0, "pass", "smoke#1")
    delivered_at_start = {"shared": prepared_text} if prepare_stores_the_slot else {}
    assert find_event(project, "typecheck#1", "start")["store"] == {
        **delivered_at_start,
        "own": prepared_text,
    }
    assert read_project_state()["store"] == {
        "shared": f"{smoke_handoff}\n\nstdout:\nsmoked",
        "own": prepared_text,
    }


def test_the_hard_limit_keeps_a_branch_from_starting_its_next_node(
    project: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    replace_file = os.replace

    def sleep_at_the_save_of_the_visit_of_lint(source: str, destination: Path) -> None:
        if "lint" in json.loads(Path(source).read_text())["visits"]:
            time.sleep(1)
            monkeypatch.setattr(os, "replace", replace_file)
        replace_file(source, destination)

    workflow = write_and_load_workflow(
        project,
        "branched_checks",
        {
            "budget.time_hard": 1,
            "nodes.lint": {
                "agent": "linter",
                "outcomes": ["pass"],
                "transitions": {"pass": "typecheck"},
            },
        },
    )
    wait_for_report = "RUN" + build_journal_wait('"end".*"report#1"')
    queue_agent_responses(
        project,
        "linter",
        f"{wait_for_report}\t{build_outcome_response('pass', 'Linted.', cost=0.25)}",
    )
    monkeypatch.setattr(os, "replace", sleep_at_the_save_of_the_visit_of_lint)
    with pytest.raises(BudgetStop) as raised_error:
        run_workflow("branched_checks", workflow, "input", project)
    message = "node 'checks': budget.time_hard of 1 s reached"
    assert str(raised_error.value) == message
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "prepare: pass",
        "checks/lint: pass",
        "checks/smoke/report: pass",
        "checks/smoke: pass",
        "checks: failure",
        "checks: budget",
        "budget at checks · spent Ns · $0.25",
    ]
    assert captured.err == ""
    checks_end = find_event(project, "checks#1", "end")
    assert (checks_end["failure"], checks_end["cost"]) == (message, 0.25)
    assert "typecheck#1" not in [event.get("node") for event in read_project_journal(project)]
    assert "typecheck" not in cast(dict[str, int], read_project_state()["node_runs"])
    resume_run(project, value_changes=ADD_AN_HOUR_TO_THE_HARD_LIMIT)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "checks/lint/typecheck: pass",
        "checks: pass",
        "END · spent Ns · $0.25",
    ]
    assert captured.err == ""
    assert list_start_handoffs_after_the_resume(project) == {
        "checks#2": build_prepared_handoff(),
        "typecheck#1": {"source": "lint", "text": "Linted."},
    }


def test_a_branch_starts_its_next_node_past_the_hard_limit_while_the_run_state_holds_continue(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(
        project,
        "branched_checks",
        {
            "budget": {"time_hard": 0.5, "transitions": {"time_hard": "checks"}},
            "nodes.prepare.command": "sleep 10",
        },
    )
    run_workflow("branched_checks", workflow, "input", project)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "prepare: failure",
        "checks/lint/typecheck: pass",
        "checks/lint: pass",
        "checks/smoke/report: pass",
        "checks/smoke: pass",
        "checks: pass",
        "END · spent Ns",
    ]
    assert captured.err == ""
    [budget_event] = read_project_journal_events(Path(), "budget")
    assert (budget_event["budget"], budget_event["target"]) == ("budget.time_hard", "checks")


def test_an_interrupt_between_two_node_runs_of_a_branch_starts_no_later_node(
    project: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    replace_file = os.replace

    def interrupt_at_the_save_of_the_visit_of_lint(source: str, destination: Path) -> None:
        if "lint" in json.loads(Path(source).read_text())["visits"]:
            monkeypatch.setattr(os, "replace", replace_file)
            os.kill(os.getpid(), signal.SIGINT)
            wait_until_process_group_ends(int((project / "smoke.pid").read_text()))
        replace_file(source, destination)

    write_and_load_workflow(
        project,
        "branched_checks",
        {
            "nodes.lint": {
                "agent": "linter",
                "outcomes": ["pass"],
                "transitions": {"pass": "typecheck"},
            },
            "nodes.typecheck": {
                "agent": "checker",
                "outcomes": ["pass"],
                "transitions": {"pass": "END"},
            },
            "nodes.smoke.command": shlex.join(["sh", "-c", "echo $$ > smoke.pid; sleep 10"]),
        },
    )
    write_previous_run(
        project,
        "branched_checks",
        "checks",
        stop_reason="failure",
        handoff=["prepare", "prepared"],
        node_runs={"prepare": 1, "checks": 1, "lint": 1, "typecheck": 1, "smoke": 1},
        sessions={"typecheck": "typecheck-session"},
        spent_time=1.0,
        spent_cost=0.0,
    )
    wait_for_smoke = "RUNuntil test -s smoke.pid; do sleep 0.01; done"
    queue_agent_responses(
        project,
        "linter",
        f"{wait_for_smoke}\t{build_outcome_response('pass', cost=0.25)}",
    )
    monkeypatch.setattr(os, "replace", interrupt_at_the_save_of_the_visit_of_lint)
    with pytest.raises(KeyboardInterrupt):
        resume_run(project)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "checks/lint: pass",
        "interrupted at checks · spent Ns · $0.25",
    ]
    assert captured.err == ""
    events = read_project_journal(project)
    assert sorted(event["node"] for event in events if event["event"] == "start") == [
        "checks#2",
        "lint#2",
        "smoke#2",
    ]
    assert find_event(project, "lint#2", "end")["target"] == "typecheck"
    assert (events[-1]["event"], events[-1]["reason"]) == ("stop", "interrupted")
    state = read_project_state()
    assert (state["spent_cost"], state["visits"], state["sessions"]) == (
        0.25,
        {"checks": 1, "lint": 1},
        {"typecheck": "typecheck-session"},
    )
    assert cast(dict[str, int], state["node_runs"])["typecheck"] == 1


def test_the_run_state_holds_a_new_fan_out_before_the_first_fanned_out_node_run_starts(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    copy_state = (
        "cp .workgraph/run-state/state.json state-copy.part && mv state-copy.part state-copy.json"
    )
    wait_for_the_copy = "until test -f state-copy.json; do sleep 0.01; done"
    workflow = write_and_load_workflow(
        project,
        "branched_checks",
        {
            "nodes.prepare": build_storing_node(
                "printf prepared", "shared", {"pass": "checks", "fail": "checks"}
            ),
            "nodes.lint.command": shlex.join(["sh", "-c", copy_state]),
            "nodes.smoke.command": shlex.join(["sh", "-c", wait_for_the_copy]),
        },
    )
    run_workflow("branched_checks", workflow, "input", project)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "prepare: pass",
        "checks/lint/typecheck: pass",
        "checks/lint: pass",
        "checks/smoke/report: pass",
        "checks/smoke: pass",
        "checks: pass",
        "END · spent Ns",
    ]
    assert captured.err == ""
    prepared_text = build_prepared_handoff()["text"]
    received_handoff = ["prepare", prepared_text]
    assert json.loads((project / "state-copy.json").read_text())["fan_out"] == {
        "checks": {
            "store": {"shared": prepared_text},
            "branches": {
                "lint": {"node": "lint", "handoff": received_handoff, "dropped_instruction": False},
                "smoke": {
                    "node": "smoke",
                    "handoff": received_handoff,
                    "dropped_instruction": False,
                },
            },
        }
    }
    assert "fan_out" not in read_project_state()


def test_the_run_state_holds_the_next_node_of_a_cut_branch_and_the_result_of_an_ended_branch(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(
        project,
        "branched_checks",
        {
            "nodes.prepare": build_storing_node(
                "printf prepared", "shared", {"pass": "checks", "fail": "checks"}
            ),
            "nodes.lint": build_storing_node(
                "printf linted", "shared", {"pass": "typecheck", "fail": "END"}
            ),
            "nodes.typecheck.command": INTERRUPT_ONCE_AFTER_THE_END_OF_REPORT_COMMAND,
        },
    )
    with pytest.raises(KeyboardInterrupt):
        run_workflow("branched_checks", workflow, "input", project)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "prepare: pass",
        "checks/lint: pass",
        "checks/smoke/report: pass",
        "checks/smoke: pass",
        "interrupted at checks · spent Ns",
    ]
    assert captured.err == ""
    linted_handoff = build_command_handoff("printf linted", 0, "pass", "lint#1")
    linted_text = f"{linted_handoff}\n\nstdout:\nlinted"
    state = read_project_state()
    assert state["fan_out"] == {
        "checks": {
            "store": {"shared": build_prepared_handoff()["text"]},
            "branches": {
                "lint": {
                    "node": "typecheck",
                    "handoff": ["lint", linted_text],
                    "dropped_instruction": True,
                },
                "smoke": {"outcome": "pass", "block": "smoke: pass"},
            },
        }
    }
    assert state["store"] == {"shared": linted_text}


def read_instruction(project: Path, node_run_name: str) -> str | None:
    """Return the text of the instruction file of the node run, or None without a file."""
    instruction_file = project / RUN_STATE_DIR / f"{node_run_name}.instruction"
    return instruction_file.read_text() if instruction_file.exists() else None


@pytest.mark.parametrize(
    ("instruction", "lint_instruction", "report_instruction"),
    [
        pytest.param(None, "A", None, id="stored-instruction"),
        pytest.param("B", "B", "B", id="new-instruction"),
    ],
)
def test_a_resume_of_a_fan_out_delivers_the_instruction_by_branch(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    instruction: str | None,
    lint_instruction: str,
    report_instruction: str | None,
) -> None:
    interrupt_when_report_runs = (
        "test -f interrupted || { until test -f report-runs; do sleep 0.01; done;"
        " touch interrupted; kill -INT $PPID; sleep 10; }"
    )
    wait_in_report = "test -f interrupted || { touch report-runs; sleep 10; }"
    write_and_load_workflow(
        project,
        "branched_checks",
        {
            "nodes.lint.command": shlex.join(["sh", "-c", interrupt_when_report_runs]),
            "nodes.smoke.outcomes": [
                {"name": "pass", "exit": 0, "handoff": "none"},
                {"name": "fail", "exit": "catchall"},
            ],
            "nodes.report.command": shlex.join(["sh", "-c", wait_in_report]),
        },
    )
    write_previous_run(
        project,
        "branched_checks",
        "checks",
        stop_reason="failure",
        handoff=["prepare", "prepared"],
        node_runs={"prepare": 1, "checks": 1},
    )
    with pytest.raises(KeyboardInterrupt):
        resume_run(project, instruction="A")
    capsys.readouterr()
    assert (read_instruction(project, "smoke#1"), read_instruction(project, "lint#1")) == (
        "A",
        "A",
    )
    assert read_instruction(project, "report#1") is None
    resume_run(project, instruction=instruction)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "checks/lint/typecheck: pass",
        "checks/lint: pass",
        "checks/smoke/report: pass",
        "checks: pass",
        "END · spent Ns",
    ]
    assert captured.err == ""
    assert read_instruction(project, "lint#2") == lint_instruction
    assert read_instruction(project, "typecheck#1") == lint_instruction
    assert read_instruction(project, "report#2") == report_instruction
    state = read_project_state()
    assert "instruction" not in state
    assert "fan_out" not in state


@pytest.mark.parametrize(
    ("event", "first_node"),
    [
        pytest.param(
            build_end_event("validate-spec-review#1", 1, map="review", branch="spec-review"),
            "spec-review",
            id="with-branch",
        ),
        pytest.param(
            build_start_event("lint#2", 1, kind="command", map="checks"),
            "lint",
            id="without-branch",
        ),
    ],
)
def test_read_first_node_returns_the_branch_of_an_event_and_the_node_name_for_an_event_without_branch(
    event: dict[str, Any], first_node: str
) -> None:
    assert read_first_node(event) == first_node


_END_WITH_A_NEXT_NODE = build_branch_end_event(
    "spec-review#1", 1, outcome="pass", target="validate-spec-review"
)
_END_WITH_THE_TARGET_END = build_branch_end_event("spec-review#1", 1, outcome="pass", target="END")
_END_WITHOUT_A_TARGET = build_branch_end_event("spec-review#1", 1, outcome="pass")
_FAILED_END = build_branch_end_event("spec-review#1", 1, failure="boom")


@pytest.mark.parametrize(
    ("branch_events", "ending_event"),
    [
        pytest.param([], None, id="no-event"),
        pytest.param(
            [build_branch_start_event("spec-review#1", 0)],
            None,
            id="node-run-without-an-end",
        ),
        pytest.param([_END_WITH_A_NEXT_NODE], None, id="next-node"),
        pytest.param([_END_WITH_THE_TARGET_END], _END_WITH_THE_TARGET_END, id="end"),
        pytest.param([_END_WITHOUT_A_TARGET], _END_WITHOUT_A_TARGET, id="no-target"),
        pytest.param([_FAILED_END], _FAILED_END, id="failure"),
        pytest.param(
            [_END_WITH_A_NEXT_NODE, build_branch_budget_event("spec-review", 1, target=None)],
            build_branch_budget_event("spec-review", 1, target=None),
            id="budget-that-stops-the-branch",
        ),
        pytest.param(
            [_END_WITH_A_NEXT_NODE, build_branch_budget_event("spec-review", 1, target="END")],
            _END_WITH_A_NEXT_NODE,
            id="budget-transition-to-end",
        ),
        pytest.param(
            [
                _END_WITH_A_NEXT_NODE,
                build_branch_budget_event("spec-review", 1, target="spec-review"),
            ],
            None,
            id="budget-transition-to-a-node",
        ),
    ],
)
def test_find_branch_ending_event_returns_the_event_that_ended_the_branch(
    branch_events: list[dict[str, Any]], ending_event: dict[str, Any] | None
) -> None:
    assert find_branch_ending_event(branch_events) == ending_event


def build_review_end_event(node_run_name: str) -> dict[str, Any]:
    """Build the end event of a node run of a branch of review that ends the branch."""
    return build_branch_end_event(node_run_name, 1, outcome="pass", target="END")


@pytest.mark.parametrize(
    ("journal", "expected_branches"),
    [
        pytest.param(
            [
                build_start_event("review#1", 0, kind="map"),
                build_branch_start_event("spec-review#1", 0),
                build_start_event("test-review#1", 0, kind="command", map="review"),
                build_review_end_event("spec-review#1"),
                build_branch_budget_event("spec-review", 1, target="END"),
                build_end_event("test-review#1", 1, outcome="pass", target="END", map="review"),
                build_end_event("review#1", 1, outcome="pass", target="END"),
            ],
            [
                (
                    "spec-review",
                    [
                        ("start", "spec-review#1"),
                        ("end", "spec-review#1"),
                        ("budget", "spec-review"),
                    ],
                ),
                ("test-review", [("start", "test-review#1"), ("end", "test-review#1")]),
            ],
            id="two-branches",
        ),
        pytest.param(
            [
                build_start_event("review#1", 0, kind="map"),
                build_branch_start_event("test-review#1", 0),
                build_branch_start_event("spec-review#1", 0),
                build_review_end_event("spec-review#1"),
                build_event("resume", 1),
                build_start_event("review#2", 0, kind="map", kept_branches={"spec-review": "pass"}),
                build_branch_start_event("test-review#2", 0),
                build_review_end_event("test-review#2"),
            ],
            [
                (
                    "test-review",
                    [
                        ("start", "test-review#1"),
                        ("start", "test-review#2"),
                        ("end", "test-review#2"),
                    ],
                ),
                ("spec-review", [("start", "spec-review#1"), ("end", "spec-review#1")]),
            ],
            id="fan-out-over-two-map-node-runs",
        ),
        pytest.param(
            [
                build_start_event("review#1", 0, kind="map"),
                build_branch_start_event("spec-review#1", 0),
                build_review_end_event("spec-review#1"),
                build_end_event("review#1", 1, outcome="pass", target="review"),
                build_start_event("review#2", 0, kind="map"),
                build_branch_start_event("test-review#2", 0),
            ],
            [("test-review", [("start", "test-review#2")])],
            id="new-fan-out-after-an-ended-one",
        ),
        pytest.param(
            [
                build_start_event("review#2", 0, kind="map", kept_branches={}),
                build_branch_start_event("spec-review#2", 0),
                build_start_event("review#3", 0, kind="map", kept_branches={}),
                build_branch_start_event("test-review#3", 0),
            ],
            [
                ("spec-review", [("start", "spec-review#2")]),
                ("test-review", [("start", "test-review#3")]),
            ],
            id="kept-branches-on-each-start-event",
        ),
        pytest.param(
            [
                build_start_event("review#1", 0, kind="map"),
                build_branch_start_event("spec-review#1", 0),
                build_start_event("checks#1", 0, kind="map"),
                build_start_event("lint#1", 0, kind="command", map="checks", branch="lint"),
            ],
            [("spec-review", [("start", "spec-review#1")])],
            id="another-map-node",
        ),
        pytest.param([], [], id="empty-journal"),
    ],
)
def test_group_fan_out_events_returns_the_events_of_each_branch_of_the_last_fan_out(
    journal: list[dict[str, Any]], expected_branches: list[tuple[str, list[tuple[str, str]]]]
) -> None:
    branch_events = group_fan_out_events(journal, "review")

    assert [
        (first_node, [(event["event"], event["node"]) for event in events])
        for first_node, events in branch_events.items()
    ] == expected_branches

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
    build_outcome_response,
    find_flag_value,
    queue_agent_responses,
    read_agent_prompts,
    read_spawn_argv,
)
from tests.util.journal_events import write_previous_run
from tests.util.paths import FIXTURES_DIR, RUN_STATE_DIR
from tests.util.processes import (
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
    read_journal_events,
    read_node_run_file,
    read_project_journal,
    read_project_journal_events,
    read_project_state,
)
from tests.util.workflow_files import write_and_load_workflow
from workgraph.harness.harness import NodeFailure
from workgraph.run import BudgetStop, Park, resume_run, run_workflow

COPY_STATE_AFTER_THE_END_OF_TEST_COMMAND = shlex.join(
    [
        "sh",
        "-c",
        build_journal_wait('"end".*"test#1"')
        + "; cp .workgraph/run-state/state.json state-copy.json",
    ]
)
INTERRUPT_ONCE_AFTER_THE_END_OF_REPORT_COMMAND = shlex.join(
    [
        "sh",
        "-c",
        "test -f interrupted || { "
        + build_journal_wait('"end".*"report#1"')
        + "; touch interrupted; kill -INT $PPID; sleep 10; }",
    ]
)


def build_prepared_handoff() -> dict[str, str]:
    """Return the handoff that the prepare node of branched_checks passes on."""
    command_handoff = build_command_handoff("printf prepared", 0, "pass", "prepare#1")
    return {"source": "prepare", "text": f"{command_handoff}\n\nstdout:\nprepared"}


def list_start_handoffs_after_the_resume(project: Path) -> dict[str, object]:
    """Return the handoff of each start event that follows the resume event, by node run name."""
    events = read_project_journal(project)
    resume_index = next(index for index, event in enumerate(events) if event["event"] == "resume")
    return {
        event["node"]: event["handoff"]
        for event in events[resume_index:]
        if event["event"] == "start"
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
    ("tester_response", "lines", "copied_values", "lint_and_test_visits"),
    [
        pytest.param(
            build_outcome_response("pass", cost=0.25, session="test-session"),
            ["checks/lint: pass", "checks/test: pass", "checks: pass"],
            (0.25, {"test": 1}, {"test": "test-session"}),
            {"lint": 1, "test": 1},
            id="a-node-run-with-an-outcome",
        ),
        pytest.param(
            json.dumps({"type": "result", "total_cost_usd": 0.25}) + "\tEXIT1",
            ["checks/lint: pass", "checks/test: failure", "checks: fail"],
            (0.25, {}, None),
            {"lint": 1},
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


def test_a_resume_after_an_interrupt_in_a_later_node_runs_every_branch_from_its_first_node(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(
        project,
        "branched_checks",
        {
            "nodes.lint": {
                "agent": "linter",
                "outcomes": ["pass", "fail"],
                "transitions": {"pass": "typecheck", "fail": "END"},
            },
            "nodes.typecheck.command": INTERRUPT_ONCE_AFTER_THE_END_OF_REPORT_COMMAND,
        },
    )
    queue_agent_responses(
        project,
        "linter",
        build_outcome_response("pass", "First lint.", session="lint-session"),
        build_outcome_response("pass", "Second lint.", session="lint-session"),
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
    assert read_project_state()["visits"] == {"prepare": 1, "lint": 1, "smoke": 1, "report": 1}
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
    prepared_handoff = build_prepared_handoff()
    assert list_start_handoffs_after_the_resume(project) == {
        "checks#2": prepared_handoff,
        "lint#2": prepared_handoff,
        "typecheck#2": {"source": "lint", "text": "Second lint."},
        "smoke#2": prepared_handoff,
        "report#2": prepared_handoff,
    }
    assert find_event(project, "lint#2", "start")["session"] == "lint-session"
    first_argv, second_argv = read_spawn_argv(project)
    assert "--resume" not in first_argv
    assert find_flag_value(second_argv, "--resume") == "lint-session"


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
        project, "linter", f"{wait_for_report}\t{build_outcome_response('pass', cost=0.25)}"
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

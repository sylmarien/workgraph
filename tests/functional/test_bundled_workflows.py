"""Workflow sanity checks of the bundled workflows."""

import json
from itertools import groupby
from pathlib import Path

import pytest

from tests.helpers import (
    build_codex_response,
    build_outcome_response,
    find_flag_value,
    queue_agent_responses,
    queue_responses,
    queue_uv_exits,
    read_project_journal,
    read_spawn_argv,
)
from workgraph.cli import main

BUNDLED_WORKFLOW_NAMES = ("wg", "wg_codex", "wg-eco")
for_each_bundled_workflow = pytest.mark.parametrize("workflow_name", BUNDLED_WORKFLOW_NAMES)

# The nodes each bundled workflow runs on Codex; every other agent node runs on Claude Code.
CODEX_NODES: dict[str, frozenset[str]] = {
    "wg": frozenset(),
    "wg_codex": frozenset({"implement", "summary", "pr"}),
    "wg-eco": frozenset(),
}

RUN_INPUT = "issue #9"
ACCEPT_ARGV = ["resume", "--decision", "accept"]
REJECT_ARGV = ["resume", "--decision", "reject", "--feedback", "Rework."]


def build_node_response(
    workflow_name: str, node_name: str, outcome: str, handoff: str | None = None
) -> str:
    """Build the response of the node in the format of the harness it runs on in the workflow.

    No response names a session, so every spawn is fresh.
    """
    if node_name in CODEX_NODES[workflow_name]:
        return build_codex_response(outcome, handoff)
    return build_outcome_response(outcome, handoff)


def queue_review_responses(project: Path, *code_review_responses: str) -> None:
    """Queue the code review responses and as many passing overengineering reviews."""
    queue_agent_responses(project, "wg_code-review", *code_review_responses)
    queue_agent_responses(
        project,
        "wg_overengineering-review",
        *[build_outcome_response("pass")] * len(code_review_responses),
    )


def read_node_run_names(project: Path) -> list[str]:
    """Return the node run names in start order, the fanned-out ones of a map node run sorted.

    The fanned-out node runs start on their own threads, in any order.
    """
    start_events = [event for event in read_project_journal(project) if event["event"] == "start"]
    node_run_names: list[str] = []
    for is_fanned_out, events in groupby(start_events, key=lambda event: "map" in event):
        names = [event["node"] for event in events]
        node_run_names += sorted(names) if is_fanned_out else names
    return node_run_names


def read_last_stop(project: Path) -> tuple[str, str]:
    """Return the reason and the node of the stop event that ends the journal."""
    last_event = read_project_journal(project)[-1]
    assert last_event["event"] == "stop"
    return last_event["reason"], last_event["node"]


def read_prompts(project: Path) -> list[str]:
    """Return the prompt of each recorded Claude spawn, then of each recorded Codex spawn."""
    prompts = [find_flag_value(argv, "-p") for argv in read_spawn_argv(project)]
    if (project / "codex-calls.txt").exists():
        prompts += [argv[-1] for argv in read_spawn_argv(project, "codex")]
    return prompts


def build_prompt(source: str, handoff_text: str) -> str:
    """Build the prompt of a fresh spawn that receives the handoff from the source node."""
    return f"{RUN_INPUT}\n\nHandoff from {source}:\n{handoff_text}"


@for_each_bundled_workflow
def test_the_accepted_path_reaches_end(
    bundled_project: Path, workflow_name: str, capsys: pytest.CaptureFixture[str]
) -> None:
    queue_responses(
        bundled_project,
        build_node_response(workflow_name, "design", "done", "Brief."),
        build_node_response(workflow_name, "plan", "done", "Plan."),
        build_node_response(workflow_name, "implement", "done"),
        build_node_response(workflow_name, "pr", "done"),
    )
    queue_review_responses(bundled_project, build_outcome_response("pass"))
    assert main(["run", workflow_name, RUN_INPUT]) == 4
    captured = capsys.readouterr()
    assert captured.err == ""
    assert captured.out.splitlines() == [
        "design: done",
        "approve-design: parked",
        "parked at approve-design: Plan from this design? · spent 0s",
        "Review material from design:",
        "Brief.",
    ]
    assert main(ACCEPT_ARGV) == 4
    assert capsys.readouterr().out.splitlines() == [
        "approve-design: accept",
        "plan: done",
        "approve-plan: parked",
        "parked at approve-plan: Implement this plan? · spent 0s",
        "Review material from plan:",
        "Plan.",
    ]
    assert main(ACCEPT_ARGV) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[:3] == ["approve-plan: accept", "implement: done", "test: pass"]
    assert sorted(lines[3:5]) == [
        "review/code-review: pass",
        "review/overengineering-review: pass",
    ]
    assert lines[5:] == ["review: pass", "pr: done", "END · spent 0s"]
    assert read_node_run_names(bundled_project) == [
        "design#1",
        "plan#1",
        "implement#1",
        "test#1",
        "review#1",
        "code-review#1",
        "overengineering-review#1",
        "pr#1",
    ]
    assert read_last_stop(bundled_project) == ("end", "pr")


@for_each_bundled_workflow
def test_a_rejected_design_reruns_design_with_the_feedback(
    bundled_project: Path, workflow_name: str
) -> None:
    queue_responses(
        bundled_project,
        build_node_response(workflow_name, "design", "done", "Brief."),
        build_node_response(workflow_name, "design", "done", "Brief 2."),
        build_node_response(workflow_name, "plan", "done", "Plan."),
    )
    assert main(["run", workflow_name, RUN_INPUT]) == 4
    assert main(REJECT_ARGV) == 4
    assert main(ACCEPT_ARGV) == 4
    assert read_node_run_names(bundled_project) == ["design#1", "design#2", "plan#1"]
    assert read_last_stop(bundled_project) == ("gate", "approve-plan")
    assert build_prompt(
        "approve-design", json.dumps({"received": "Brief.", "feedback": "Rework."})
    ) in read_prompts(bundled_project)


@for_each_bundled_workflow
def test_a_rejected_plan_reruns_plan_with_the_feedback(
    bundled_project: Path, workflow_name: str
) -> None:
    queue_responses(
        bundled_project,
        build_node_response(workflow_name, "design", "done", "Brief."),
        build_node_response(workflow_name, "plan", "done", "Plan."),
        build_node_response(workflow_name, "plan", "done", "Plan 2."),
        build_node_response(workflow_name, "implement", "done"),
        build_node_response(workflow_name, "pr", "done"),
    )
    queue_review_responses(bundled_project, build_outcome_response("pass"))
    assert main(["run", workflow_name, RUN_INPUT]) == 4
    assert main(ACCEPT_ARGV) == 4
    assert main(REJECT_ARGV) == 4
    assert main(ACCEPT_ARGV) == 0
    assert read_node_run_names(bundled_project) == [
        "design#1",
        "plan#1",
        "plan#2",
        "implement#1",
        "test#1",
        "review#1",
        "code-review#1",
        "overengineering-review#1",
        "pr#1",
    ]
    assert read_last_stop(bundled_project) == ("end", "pr")
    assert build_prompt(
        "approve-plan", json.dumps({"received": "Plan.", "feedback": "Rework."})
    ) in read_prompts(bundled_project)


@for_each_bundled_workflow
def test_a_failed_test_reruns_implement_with_its_handoff(
    bundled_project: Path, workflow_name: str
) -> None:
    queue_uv_exits(bundled_project, 1)
    queue_responses(
        bundled_project,
        build_node_response(workflow_name, "design", "done"),
        build_node_response(workflow_name, "plan", "done"),
        build_node_response(workflow_name, "implement", "done", "Implemented."),
        build_node_response(workflow_name, "implement", "done"),
        build_node_response(workflow_name, "pr", "done"),
    )
    queue_review_responses(bundled_project, build_outcome_response("pass"))
    assert main(["run", workflow_name, RUN_INPUT]) == 4
    assert main(ACCEPT_ARGV) == 4
    assert main(ACCEPT_ARGV) == 0
    assert read_node_run_names(bundled_project) == [
        "design#1",
        "plan#1",
        "implement#1",
        "test#1",
        "implement#2",
        "test#2",
        "review#1",
        "code-review#1",
        "overengineering-review#1",
        "pr#1",
    ]
    assert read_last_stop(bundled_project) == ("end", "pr")
    # The failed command node forwards the handoff it received.
    assert build_prompt("implement", "Implemented.") in read_prompts(bundled_project)


@for_each_bundled_workflow
def test_a_test_failing_on_every_entry_escalates_on_the_sixth(
    bundled_project: Path, workflow_name: str
) -> None:
    queue_uv_exits(bundled_project, 1, 1, 1, 1, 1)
    queue_responses(
        bundled_project,
        build_node_response(workflow_name, "design", "done"),
        build_node_response(workflow_name, "plan", "done"),
        *[build_node_response(workflow_name, "implement", "done")] * 6,
    )
    assert main(["run", workflow_name, RUN_INPUT]) == 4
    assert main(ACCEPT_ARGV) == 4
    assert main(ACCEPT_ARGV) == 3
    assert read_node_run_names(bundled_project) == [
        "design#1",
        "plan#1",
        "implement#1",
        "test#1",
        "implement#2",
        "test#2",
        "implement#3",
        "test#3",
        "implement#4",
        "test#4",
        "implement#5",
        "test#5",
        "implement#6",
    ]
    assert read_last_stop(bundled_project) == ("escalation", "test")


@for_each_bundled_workflow
def test_a_failed_review_reruns_implement_with_the_findings(
    bundled_project: Path, workflow_name: str
) -> None:
    queue_responses(
        bundled_project,
        build_node_response(workflow_name, "design", "done"),
        build_node_response(workflow_name, "plan", "done"),
        *[build_node_response(workflow_name, "implement", "done")] * 2,
        build_node_response(workflow_name, "pr", "done"),
    )
    queue_review_responses(
        bundled_project,
        build_outcome_response("fail", handoff="Findings."),
        build_outcome_response("pass"),
    )
    assert main(["run", workflow_name, RUN_INPUT]) == 4
    assert main(ACCEPT_ARGV) == 4
    assert main(ACCEPT_ARGV) == 0
    assert read_node_run_names(bundled_project) == [
        "design#1",
        "plan#1",
        "implement#1",
        "test#1",
        "review#1",
        "code-review#1",
        "overengineering-review#1",
        "review-loop#1",
        "implement#2",
        "test#2",
        "review#2",
        "code-review#2",
        "overengineering-review#2",
        "pr#1",
    ]
    assert read_last_stop(bundled_project) == ("end", "pr")
    # The map node joins the handoffs of its fanned-out nodes, and review-loop forwards them.
    assert build_prompt(
        "review", "code-review: fail\nFindings.\n\noverengineering-review: pass"
    ) in read_prompts(bundled_project)


@for_each_bundled_workflow
def test_exhausted_review_attempts_divert_to_summary(
    bundled_project: Path, workflow_name: str
) -> None:
    queue_responses(
        bundled_project,
        build_node_response(workflow_name, "design", "done"),
        build_node_response(workflow_name, "plan", "done"),
        *[build_node_response(workflow_name, "implement", "done")] * 3,
        build_node_response(workflow_name, "summary", "done", "Summary."),
        build_node_response(workflow_name, "pr", "done"),
    )
    queue_review_responses(
        bundled_project,
        *[build_outcome_response("fail", handoff=f"Findings {attempt}.") for attempt in (1, 2, 3)],
    )
    assert main(["run", workflow_name, RUN_INPUT]) == 4
    assert main(ACCEPT_ARGV) == 4
    assert main(ACCEPT_ARGV) == 0
    assert read_node_run_names(bundled_project) == [
        "design#1",
        "plan#1",
        "implement#1",
        "test#1",
        "review#1",
        "code-review#1",
        "overengineering-review#1",
        "review-loop#1",
        "implement#2",
        "test#2",
        "review#2",
        "code-review#2",
        "overengineering-review#2",
        "review-loop#2",
        "implement#3",
        "test#3",
        "review#3",
        "code-review#3",
        "overengineering-review#3",
        "summary#1",
        "pr#1",
    ]
    limit_events = [
        event for event in read_project_journal(bundled_project) if event["event"] == "limit"
    ]
    assert [(event["node"], event["target"]) for event in limit_events] == [
        ("review-loop", "summary")
    ]
    assert read_last_stop(bundled_project) == ("end", "pr")
    prompts = read_prompts(bundled_project)
    assert (
        build_prompt("review", "code-review: fail\nFindings 3.\n\noverengineering-review: pass")
        in prompts
    )
    assert build_prompt("summary", "Summary.") in prompts

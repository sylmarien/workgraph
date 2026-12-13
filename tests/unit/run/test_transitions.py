"""Unit tests of the transition entries of a run."""

from pathlib import Path

import pytest

from tests.util.processes import mask_durations
from tests.util.run_records import find_event, list_run_records, read_project_state
from tests.util.workflow_files import write_and_load_workflow
from workgraph.run import Escalation, run_workflow


def read_review_targets(project: Path, review_count: int) -> list[str]:
    """Return the target of the end event of each node run of review, in order."""
    return [
        find_event(project, f"review#{visit_number}", "end")["target"]
        for visit_number in range(1, review_count + 1)
    ]


def test_an_outcome_routes_through_the_first_transition_entry_whose_condition_holds(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run_workflow("routed", write_and_load_workflow(project, "routed"), "input", project)
    assert mask_durations(capsys.readouterr().out) == (
        "implement: pass\nreview: fail\nimplement: pass\nreview: fail\nfix: pass\n"
        "implement: pass\nreview: fail\nEND · spent Ns\n"
    )
    assert [
        (event["outcome"], event["target"])
        for event in (find_event(project, f"review#{number}", "end") for number in (1, 2, 3))
    ] == [("fail", "implement"), ("fail", "fix"), ("fail", "END")]


def test_a_condition_compares_with_the_current_value_of_a_limit_and_of_a_variable(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(
        project,
        "routed",
        {
            "nodes.review.transitions.fail": [
                {
                    "when": "spent_cost < budget.cost and implement.visits < max_rounds",
                    "to": "implement",
                },
                {"to": "END"},
            ]
        },
    )
    run_workflow("routed", workflow, "input", project)
    assert mask_durations(capsys.readouterr().out) == (
        "implement: pass\nreview: fail\nimplement: pass\nreview: fail\n"
        "implement: pass\nreview: fail\nEND · spent Ns\n"
    )
    assert read_review_targets(project, 3) == ["implement", "implement", "END"]


@pytest.mark.parametrize(
    ("condition", "target", "output"),
    [
        ("spent_time > 0", "END", "implement: pass\nreview: fail\nEND · spent Ns\n"),
        ("spent_time < 0", "fix", "implement: pass\nreview: fail\nfix: pass\nEND · spent Ns\n"),
        ("spent_cost <= 0", "END", "implement: pass\nreview: fail\nEND · spent Ns\n"),
        ("spent_cost >= 1", "fix", "implement: pass\nreview: fail\nfix: pass\nEND · spent Ns\n"),
    ],
)
def test_a_comparison_reads_the_spent_time_and_the_spent_cost_with_each_operator(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    condition: str,
    target: str,
    output: str,
) -> None:
    workflow = write_and_load_workflow(
        project,
        "routed",
        {
            "nodes.fix.transitions.pass": "END",
            "nodes.review.transitions.fail": [{"when": condition, "to": "END"}, {"to": "fix"}],
        },
    )
    run_workflow("routed", workflow, "input", project)
    assert mask_durations(capsys.readouterr().out) == output
    assert read_review_targets(project, 1) == [target]


def test_a_transition_entry_changes_a_variable_and_the_end_event_carries_the_value_after_the_change(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(
        project,
        "routed",
        {
            "nodes.review.transitions.fail": [
                {
                    "when": "implement.visits < max_rounds",
                    "to": "implement",
                    "sub": {"max_rounds": 1},
                },
                {"to": "END"},
            ]
        },
    )
    run_workflow("routed", workflow, "input", project)
    assert mask_durations(capsys.readouterr().out) == (
        "implement: pass\nreview: fail\nimplement: pass\nreview: fail\nEND · spent Ns\n"
    )
    first_end_event = find_event(project, "review#1", "end")
    assert (first_end_event["target"], first_end_event["changed_values"]) == (
        "implement",
        {"max_rounds": 2},
    )
    second_end_event = find_event(project, "review#2", "end")
    assert second_end_event["target"] == "END"
    assert "changed_values" not in second_end_event
    assert read_project_state(project)["variables"] == {"max_rounds": 2}


def test_a_condition_reads_a_limit_that_the_transition_entry_then_raises(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(
        project,
        "routed",
        {
            "nodes.review.transitions.fail": [
                {"when": "spent_cost < budget.cost", "to": "END", "add": {"budget": {"cost": 1}}},
                {"to": "implement"},
            ]
        },
    )
    run_workflow("routed", workflow, "input", project)
    assert mask_durations(capsys.readouterr().out) == (
        "implement: pass\nreview: fail\nEND · spent Ns\n"
    )
    end_event = find_event(project, "review#1", "end")
    assert (end_event["target"], end_event["changed_values"]) == ("END", {"budget.cost": 6})
    assert read_project_state(project)["budget"] == {"cost": 6}


def test_the_reset_outcome_sets_the_visit_count_to_zero_before_the_transition_entry_reads_and_changes_it(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(
        project,
        "routed",
        {
            "nodes.review": {
                "command": "false",
                "limits": {"visits": 9, "reset": "fail"},
                "transitions": {
                    "pass": "END",
                    "fail": [
                        {
                            "when": "review.visits < 1",
                            "to": "END",
                            "add": {"review": {"visits": 4}},
                        },
                        {"to": "fix"},
                    ],
                },
            }
        },
    )
    run_workflow("routed", workflow, "input", project)
    assert mask_durations(capsys.readouterr().out) == (
        "implement: pass\nreview: fail\nEND · spent Ns\n"
    )
    end_event = find_event(project, "review#1", "end")
    assert (end_event["target"], end_event["changed_values"]) == ("END", {"review.visits": 4})
    assert read_project_state(project)["visits"] == {"implement": 1, "review": 4}


def test_a_transition_entry_to_escalate_applies_its_value_changes_and_stops_the_run(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(
        project,
        "routed",
        {
            "nodes.review.transitions.fail": [
                {"to": "ESCALATE", "add": {"max_rounds": 1}},
            ]
        },
    )
    with pytest.raises(Escalation) as escalation:
        run_workflow("routed", workflow, "input", project)
    [run_record] = list_run_records()
    assert str(escalation.value) == (
        f"false\nexit 1\n{run_record}/review#1.stdout\n{run_record}/review#1.stderr"
    )
    assert mask_durations(capsys.readouterr().out) == (
        "implement: pass\nreview: fail\nescalation at review · spent Ns\n"
    )
    assert find_event(project, "review#1", "end")["changed_values"] == {"max_rounds": 4}
    assert read_project_state(project)["variables"] == {"max_rounds": 4}


def test_a_transition_entry_that_raises_the_hard_limit_applies_to_the_next_node_run(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(project, "raised_hard_limit")
    run_workflow("raised_hard_limit", workflow, "input", project)
    assert mask_durations(capsys.readouterr().out) == "raise: pass\nwait: pass\nEND · spent Ns\n"
    assert read_project_state(project)["budget"] == {"time_hard": 10.3}

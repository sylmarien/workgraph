"""Unit tests of a resume that gives the outcome of an agent node."""

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from tests.util.git_repositories import init_repository
from tests.util.harness_output import (
    build_outcome_response,
    find_flag_value,
    queue_agent_responses,
    read_spawn_argv,
)
from tests.util.journal_events import write_cut_node_run, write_previous_run
from tests.util.podman import (
    AGENT_CONTAINER_ACCESS,
    install_failing_podman,
    set_up_agent_container_mounts,
)
from tests.util.processes import read_masked_output
from tests.util.run_records import (
    build_stop_event,
    find_event,
    read_journal_events,
    read_node_run_file,
    read_project_journal_events,
    read_project_state,
    read_run_state_and_run_records_bytes,
)
from tests.util.workflow_files import write_user_configuration, write_workflow
from workgraph.run import BudgetStop, DecisionError, Park, resume_run
from workgraph.sandboxing.sandboxing import SandboxingError

REPORT = "Implemented with the v2 API."


def write_stopped_implement(
    project: Path,
    stop_reason: str | None = "interrupted",
    overrides: dict[str, object] | None = None,
    state_fields: Mapping[str, object] | None = None,
) -> None:
    """Write the run of implement_review that stopped at implement, which holds one visit."""
    write_workflow(project, "implement_review", overrides)
    write_previous_run(
        project,
        "implement_review",
        "implement",
        stop_reason,
        **{"handoff": ["plan", "Build it."], "node_runs": {"implement": 2}, **(state_fields or {})},
    )


def queue_approval(project: Path) -> None:
    """Queue the response of the reviewer that ends the run."""
    queue_agent_responses(project, "reviewer", build_outcome_response("approve"))


def read_resume_event(project: Path) -> dict[str, object]:
    """Return the one resume event of the journal."""
    [resume_event] = read_project_journal_events(project, "resume")
    return resume_event


@pytest.mark.parametrize("report", [REPORT, ""], ids=["text", "empty-text"])
def test_resume_with_an_outcome_enters_the_target_with_the_handoff_and_starts_no_spawn_of_the_node(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str], report: str
) -> None:
    write_stopped_implement(project)
    write_cut_node_run(project, "implement#2", b"")
    queue_approval(project)
    resume_run(project, outcome="done", handoff=report)
    assert read_masked_output(capsys) == (
        "implement: done\nreview: approve\nEND · spent Ns\n",
        "",
    )
    assert len(read_spawn_argv(project)) == 1
    assert find_event(project, "review#1", "start")["handoff"] == {
        "source": "implement",
        "text": report,
    }
    appended_events = read_journal_events(project)[3:]
    assert appended_events[0] == {
        "event": "resume",
        "node": "implement",
        "outcome": "done",
        "tone": "success",
        "handoff": report,
        "target": "review",
    }
    assert [(event["event"], event.get("node")) for event in appended_events] == [
        ("resume", "implement"),
        ("start", "review#1"),
        ("end", "review#1"),
        ("stop", "review"),
    ]
    state = read_project_state(project)
    assert state["visits"] == {"implement": 2, "review": 1}
    assert state["store"] == {"summary": report}


def test_resume_with_an_outcome_and_no_handoff_delivers_no_handoff(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_stopped_implement(project, state_fields={"store": {"summary": "An earlier report."}})
    queue_approval(project)
    resume_run(project, outcome="done")
    assert read_masked_output(capsys) == (
        "implement: done\nreview: approve\nEND · spent Ns\n",
        "",
    )
    assert read_resume_event(project)["handoff"] is None
    assert find_event(project, "review#1", "start")["handoff"] is None
    assert read_project_state(project)["store"] == {"summary": "An earlier report."}


@pytest.mark.parametrize(
    ("stop_reason", "state_fields", "value_changes", "stop_line"),
    [
        pytest.param("failure", {}, [], "END · spent Ns", id="failure-without-an-agent-session"),
        pytest.param(
            "budget",
            {"reached_budget": "budget.cost", "budget": {"cost": 1}, "spent_cost": 1},
            [("add", "budget.cost", "1")],
            "END · spent Ns · $1.00",
            id="budget-stop-of-the-cost-limit",
        ),
        pytest.param(
            "budget",
            {"reached_budget": "implement.budget.visits", "visit_budgets": {"implement": 1}},
            [("set", "implement.visits", "0")],
            "END · spent Ns",
            id="budget-stop-of-the-visit-budget",
        ),
        pytest.param(None, {}, [], "END · spent Ns", id="cut-node-run-without-a-stop"),
    ],
)
def test_resume_with_an_outcome_starts_no_spawn_of_the_node_after_each_kind_of_stop(
    project: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    stop_reason: str | None,
    state_fields: dict[str, object],
    value_changes: list[tuple[str, str, str]],
    stop_line: str,
) -> None:
    write_stopped_implement(project, stop_reason, state_fields=state_fields)
    write_cut_node_run(project, "implement#2", b"")
    queue_approval(project)
    resume_run(project, outcome="done", value_changes=value_changes)
    assert read_masked_output(capsys) == (
        f"implement: done\nreview: approve\n{stop_line}\n",
        "",
    )
    assert len(read_spawn_argv(project)) == 1
    assert [event["node"] for event in read_project_journal_events(project, "start")] == [
        "implement#2",
        "review#1",
    ]


def test_resume_with_an_outcome_after_a_park_at_a_steer_node_counts_one_visit_of_the_steer_node_and_of_the_sender(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "implement_review")
    write_previous_run(
        project,
        "implement_review",
        "ask-human",
        "steer",
        steer={"sender": "implement", "handoff": ["plan", "Build it."]},
        handoff=["implement", "The database is down."],
        visits={"implement": 1},
        node_runs={"implement": 1},
    )
    queue_approval(project)
    resume_run(project, outcome="done", handoff=REPORT)
    assert read_masked_output(capsys) == (
        "implement: done\nreview: approve\nEND · spent Ns\n",
        "",
    )
    assert read_resume_event(project)["node"] == "implement"
    assert find_event(project, "review#1", "start")["handoff"] == {
        "source": "implement",
        "text": REPORT,
    }
    state = read_project_state(project)
    assert state["visits"] == {"implement": 2, "ask-human": 1, "review": 1}
    assert "steer" not in state


# The done transition whose first transition entry needs the second visit of implement.
TRANSITION_BY_VISITS: dict[str, object] = {
    "nodes.implement.transitions.done": [
        {"when": "implement.visits >= 2", "to": "review"},
        {"to": "END"},
    ]
}


@pytest.mark.parametrize(
    ("value_changes", "output", "visits"),
    [
        pytest.param(
            [],
            "implement: done\nreview: approve\nEND · spent Ns\n",
            {"implement": 2, "review": 1},
            id="counted-visit",
        ),
        pytest.param(
            [("set", "implement.visits", "0")],
            "implement: done\nEND · spent Ns\n",
            {"implement": 0},
            id="set-option",
        ),
    ],
)
def test_resume_with_an_outcome_chooses_the_transition_entry_by_the_counted_visit_and_the_options(
    project: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    value_changes: list[tuple[str, str, str]],
    output: str,
    visits: dict[str, int],
) -> None:
    write_stopped_implement(project, overrides=TRANSITION_BY_VISITS)
    queue_approval(project)
    resume_run(project, outcome="done", value_changes=value_changes)
    assert read_masked_output(capsys) == (output, "")
    assert read_project_state(project)["visits"] == visits


def test_resume_with_an_outcome_records_the_values_of_the_options_and_of_the_transition_entry(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_stopped_implement(
        project,
        "budget",
        {"nodes.implement.transitions.done": [{"to": "review", "add": {"budget.cost": 5}}]},
        {"reached_budget": "budget.cost", "budget": {"cost": 1}, "spent_cost": 3},
    )
    queue_approval(project)
    resume_run(project, outcome="done", value_changes=[("add", "rounds", "1")])
    assert read_masked_output(capsys) == (
        "implement: done\nreview: approve\nEND · spent Ns · $3.00\n",
        "",
    )
    assert read_resume_event(project)["changed_values"] == {"rounds": 4, "budget.cost": 6}
    assert find_event(project, "review#1", "start")["handoff"] is None


def test_resume_with_an_outcome_that_targets_continue_enters_the_continue_node_with_the_handoff_of_continue(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_stopped_implement(
        project,
        overrides={
            "budget": {"cost": 100, "transitions": {"cost": "implement"}},
            "nodes.implement.transitions.done": "CONTINUE",
            "nodes.plan.transitions.pass": "END",
            "nodes.review.transitions.changes": "END",
        },
        state_fields={"continue": {"node": "review", "handoff": ["plan", "Review this."]}},
    )
    queue_approval(project)
    resume_run(project, outcome="done", handoff=REPORT)
    assert read_masked_output(capsys) == (
        "implement: done\nreview: approve\nEND · spent Ns\n",
        "",
    )
    assert read_resume_event(project)["target"] == "review"
    assert find_event(project, "review#1", "start")["handoff"] == {
        "source": "plan",
        "text": "Review this.",
    }
    state = read_project_state(project)
    assert state["store"] == {"summary": REPORT}
    assert "continue" not in state


def test_resume_with_an_outcome_that_targets_a_steer_node_parks_there_with_the_node_as_the_sender(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    continued = {"node": "review", "handoff": None}
    write_stopped_implement(
        project,
        overrides={"nodes.implement.budget.visits": 2},
        state_fields={"store": {"summary": "An earlier report."}, "continue": continued},
    )
    with pytest.raises(Park):
        resume_run(project, outcome="blocked", handoff="The database is down.")
    assert read_masked_output(capsys) == (
        "implement: blocked\nask-human: parked\n"
        "parked at ask-human from implement: What next? · spent Ns\n"
        "Review material from implement:\nThe database is down.\n",
        "",
    )
    assert read_project_journal_events(project, "budget") == []
    state = read_project_state(project)
    assert state["steer"] == {"sender": "implement", "handoff": ["plan", "Build it."]}
    assert state["continue"] == continued
    assert state["store"] == {"summary": "An earlier report."}
    queue_agent_responses(project, "implementer", build_outcome_response("done"))
    queue_approval(project)
    resume_run(project, value_changes=[("add", "implement.budget.visits", "5")])
    assert read_masked_output(capsys) == (
        "implement: done\nreview: approve\nEND · spent Ns\n",
        "",
    )
    assert find_event(project, "implement#3", "start")["handoff"] == {
        "source": "plan",
        "text": "Build it.",
    }


@pytest.mark.parametrize(
    ("state_fields", "stop_line", "spent_cost"),
    [
        pytest.param(
            {"reached_budget": "budget.time_soft", "budget": {"time_soft": 10}, "spent_time": 10},
            "END · spent 10s",
            0,
            id="time-limit",
        ),
        pytest.param(
            {"reached_budget": "budget.cost", "budget": {"cost": 1}, "spent_cost": 1},
            "END · spent 0s · $1.00",
            1,
            id="cost-limit",
        ),
        pytest.param(
            {"reached_budget": "implement.budget.visits", "visit_budgets": {"implement": 1}},
            "END · spent 0s",
            0,
            id="visit-budget",
        ),
    ],
)
def test_resume_with_an_outcome_that_targets_end_ends_the_run_at_a_reached_budget(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    state_fields: dict[str, object],
    stop_line: str,
    spent_cost: float,
) -> None:
    write_stopped_implement(
        project, "budget", {"nodes.implement.transitions.done": "END"}, state_fields
    )
    resume_run(project, outcome="done", handoff=REPORT)
    assert capsys.readouterr() == (f"implement: done\n{stop_line}\n", "")
    state = read_project_state(project)
    assert state["node"] == "END"
    assert state["store"] == {"summary": REPORT}
    assert read_resume_event(project)["target"] == "END"
    assert read_journal_events(project)[-1] == build_stop_event(
        "end", "implement", spent_cost=spent_cost
    )


def test_resume_with_an_outcome_that_targets_a_gate_node_parks_there_with_the_handoff_as_review_material(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_stopped_implement(project, overrides={"nodes.implement.transitions.done": "approve"})
    with pytest.raises(Park):
        resume_run(project, outcome="done", handoff=REPORT)
    assert capsys.readouterr() == (
        "implement: done\napprove: parked\n"
        "parked at approve: Ship it? · spent 0s\ndecisions: accept, reject (--feedback)\n"
        f"Review material from implement:\n{REPORT}\n",
        "",
    )
    state = read_project_state(project)
    assert (state["node"], state["stopped"]) == ("approve", "gate")
    assert state["handoff"] == ["implement", REPORT]


@pytest.mark.parametrize(
    ("outcome", "state_fields", "message"),
    [
        pytest.param(
            "done",
            {"budget": {"time_soft": 10, "time_hard": 20}, "spent_time": 30},
            "the run is at or past its soft time limit of 10 s;"
            " pass --add budget.time_soft=<duration> to resume\n"
            "the run is at or past its hard time limit of 20 s;"
            " pass --add budget.time_hard=<duration> to resume",
            id="time-limits",
        ),
        pytest.param(
            "blocked",
            {"budget": {"cost": 1}, "spent_cost": 1},
            "the run is at or past its cost limit of 1 USD; pass --add budget.cost=<usd> to resume",
            id="cost-limit-with-a-steer-node-as-the-target",
        ),
        pytest.param(
            "done",
            {"reached_budget": "implement.budget.visits", "visit_budgets": {"implement": 2}},
            "the visit count of node 'implement' is at or past its visit budget of 2;"
            " pass --add implement.budget.visits=<count> or --set implement.visits=<count>"
            " to resume",
            id="visit-budget",
        ),
    ],
)
def test_resume_refuses_an_outcome_at_a_reached_budget_and_changes_nothing(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    outcome: str,
    state_fields: dict[str, object],
    message: str,
) -> None:
    write_stopped_implement(project, "budget", state_fields=state_fields)
    bytes_before = read_run_state_and_run_records_bytes(project)
    with pytest.raises(DecisionError) as error:
        resume_run(project, outcome=outcome, handoff=REPORT)
    assert str(error.value) == message
    assert read_run_state_and_run_records_bytes(project) == bytes_before
    assert capsys.readouterr() == ("", "")


def test_resume_with_an_outcome_that_reaches_the_visit_budget_takes_its_budget_transition(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_stopped_implement(
        project,
        overrides={
            "nodes.implement.budget": {"visits": 2, "transitions": {"visits": "approve"}},
        },
    )
    with pytest.raises(Park):
        resume_run(project, outcome="done", handoff=REPORT)
    assert capsys.readouterr() == (
        "implement: done\napprove: parked\n"
        "parked at approve: Ship it? · spent 0s\ndecisions: accept, reject (--feedback)\n"
        f"Review material from implement:\n{REPORT}\n",
        "",
    )
    resume_event, budget_event, stop_event = read_journal_events(project)[2:]
    assert (resume_event["event"], resume_event["target"]) == ("resume", "review")
    assert budget_event == {
        "event": "budget",
        "node": "implement",
        "budget": "implement.budget.visits",
        "target": "approve",
    }
    assert (stop_event["event"], stop_event["node"]) == ("stop", "approve")
    assert read_project_state(project)["continue"] == {
        "node": "review",
        "handoff": ["implement", REPORT],
    }


def test_resume_with_an_outcome_whose_budget_transition_targets_end_accepts_an_instruction(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_stopped_implement(
        project,
        overrides={"nodes.implement.budget": {"visits": 2, "transitions": {"visits": "END"}}},
    )
    resume_run(project, outcome="done", instruction="go on")
    assert capsys.readouterr() == ("implement: done\nEND · spent 0s\n", "")
    assert read_resume_event(project)["instruction"] == "go on"
    assert read_journal_events(project)[-1] == build_stop_event("end", "implement")


@pytest.mark.parametrize(
    ("budget_table", "state_fields"),
    [
        pytest.param({"visits": 2}, {}, id="no-budget-transition"),
        pytest.param(
            {"visits": 2, "transitions": {"visits": "approve"}},
            {"continue": {"node": "review", "handoff": None}},
            id="target-of-a-budget-transition",
        ),
    ],
)
def test_resume_with_an_outcome_that_reaches_the_visit_budget_gives_the_budget_stop(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    budget_table: dict[str, object],
    state_fields: dict[str, object],
) -> None:
    write_stopped_implement(
        project, overrides={"nodes.implement.budget": budget_table}, state_fields=state_fields
    )
    with pytest.raises(BudgetStop) as budget_stop:
        resume_run(project, outcome="done", handoff=REPORT)
    message = "node 'implement': implement.budget.visits of 2 reached"
    assert str(budget_stop.value) == message
    assert capsys.readouterr() == (
        "implement: done\nreview: budget\nbudget at review · spent 0s\n",
        "",
    )
    assert read_journal_events(project)[-1] == build_stop_event("budget", "review", message=message)
    assert read_project_journal_events(project, "budget") == []
    state = read_project_state(project)
    assert (state["node"], state["handoff"]) == ("review", ["implement", REPORT])
    assert state["store"] == {"summary": REPORT}
    assert state["visits"] == {"implement": 2}
    assert (state["stopped"], state["reason"]) == ("budget", message)
    assert state["reached_budget"] == "implement.budget.visits"
    assert "continue" not in state


@pytest.mark.parametrize(
    ("stop_reason", "state_fields", "cut_stdout"),
    [
        pytest.param(
            "interrupted", {"sessions": {"implement": "implement-2"}}, b"", id="stored-session"
        ),
        pytest.param(
            None,
            {},
            b'{"type": "system", "session_id": "implement-2"}\n',
            id="cut-node-run",
        ),
    ],
)
def test_a_node_run_after_a_resume_with_an_outcome_resumes_the_agent_session_of_the_node(
    project: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    stop_reason: str | None,
    state_fields: dict[str, object],
    cut_stdout: bytes,
) -> None:
    write_stopped_implement(project, stop_reason, state_fields=state_fields)
    write_cut_node_run(project, "implement#2", cut_stdout)
    queue_agent_responses(
        project,
        "reviewer",
        build_outcome_response("changes", "Add a test."),
        build_outcome_response("approve"),
    )
    queue_agent_responses(project, "implementer", build_outcome_response("done"))
    resume_run(project, outcome="done")
    assert read_masked_output(capsys) == (
        "implement: done\nreview: changes\nimplement: done\nreview: approve\nEND · spent Ns\n",
        "",
    )
    assert find_event(project, "implement#3", "start")["session"] == "implement-2"
    [_, implement_argv, _] = read_spawn_argv(project)
    assert find_flag_value(implement_argv, "--resume") == "implement-2"


@pytest.mark.parametrize(
    ("instruction", "prompt"),
    [
        pytest.param(None, f"input\n\nHandoff from implement:\n{REPORT}", id="no-instruction"),
        pytest.param(
            "Check the API.",
            f"input\n\nHandoff from implement:\n{REPORT}"
            "\n\nInstruction from the human:\nCheck the API.",
            id="new-instruction",
        ),
    ],
)
def test_resume_with_an_outcome_drops_the_stored_instruction_and_delivers_a_new_one(
    project: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    instruction: str | None,
    prompt: str,
) -> None:
    write_stopped_implement(project, state_fields={"instruction": "Use the v1 API."})
    queue_approval(project)
    resume_run(project, outcome="done", handoff=REPORT, instruction=instruction)
    assert read_masked_output(capsys) == (
        "implement: done\nreview: approve\nEND · spent Ns\n",
        "",
    )
    assert read_node_run_file("review#1", "prompt", project) == prompt
    assert read_resume_event(project).get("instruction") == instruction


@pytest.mark.parametrize(
    (
        "workflow_name",
        "overrides",
        "node_name",
        "stop_reason",
        "state_fields",
        "options",
        "message",
    ),
    [
        pytest.param(
            "gated",
            {},
            "approve",
            "gate",
            {},
            {"outcome": "done"},
            "the run is parked at gate 'approve'; drop --outcome",
            id="park-at-a-gate",
        ),
        pytest.param(
            "gated",
            {},
            "approve",
            "gate",
            {},
            {"outcome": "done", "decision": "accept"},
            "the run is parked at gate 'approve'; drop --outcome",
            id="decision-at-a-gate",
        ),
        pytest.param(
            "gated",
            {},
            "check",
            "interrupted",
            {},
            {"outcome": "pass", "decision": "accept"},
            "the run stopped at node 'check', not at a gate; drop --decision",
            id="decision-after-an-interrupt",
        ),
        pytest.param(
            "steer",
            {},
            "ask-human",
            "steer",
            {"steer": {"sender": "check", "handoff": None}},
            {"outcome": "pass", "feedback": "x"},
            "the run is parked at steer node 'ask-human'; drop --feedback",
            id="feedback-at-a-steer-node",
        ),
        pytest.param(
            "gated",
            {},
            "check",
            "interrupted",
            {},
            {"outcome": "pass"},
            "node 'check' is a command node; drop --outcome",
            id="command-node",
        ),
        pytest.param(
            "gated_fan_agents",
            {},
            "checks",
            "interrupted",
            {},
            {"outcome": "pass"},
            "node 'checks' is a map node; drop --outcome",
            id="map-node",
        ),
        pytest.param(
            "gated",
            {},
            "approve",
            "budget",
            {},
            {"outcome": "accept"},
            "node 'approve' is a gate node; drop --outcome",
            id="gate-node-after-a-budget-stop",
        ),
        pytest.param(
            "steer",
            {},
            "ask-human",
            None,
            {},
            {"outcome": "done"},
            "node 'ask-human' is a steer node; drop --outcome",
            id="steer-node-without-a-park",
        ),
        pytest.param(
            "steer_gate",
            {},
            "ask-human",
            "steer",
            {"steer": {"sender": "approve", "handoff": None}},
            {"outcome": "accept"},
            "node 'approve' is a gate node; drop --outcome",
            id="gate-node-as-the-sender",
        ),
        pytest.param(
            "implement_review",
            {},
            "implement",
            "interrupted",
            {},
            {"outcome": "finished", "value_changes": [("add", "nope", "1")]},
            "node 'implement' declares no outcome 'finished'; pass one of done, blocked",
            id="undeclared-outcome",
        ),
        pytest.param(
            "implement_review",
            {},
            "implement",
            "interrupted",
            {},
            {"outcome": ""},
            "node 'implement' declares no outcome ''; pass one of done, blocked",
            id="empty-outcome",
        ),
        pytest.param(
            "implement_review",
            {},
            "implement",
            "budget",
            {"budget": {"cost": 1}, "spent_cost": 1},
            {"outcome": "done", "value_changes": [("set", "nope", "1")]},
            "--set nope: the workflow declares no variable 'nope'",
            id="refused-value-change",
        ),
        pytest.param(
            "implement_review",
            {"nodes.implement.transitions.done": "END"},
            "implement",
            "interrupted",
            {},
            {"outcome": "done", "instruction": "go on"},
            "the done transition of node 'implement' targets END; drop --instruction",
            id="instruction-with-the-target-end",
        ),
    ],
)
def test_resume_refuses_an_outcome_that_does_not_fit_the_stopped_run_and_changes_nothing(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    workflow_name: str,
    overrides: dict[str, object],
    node_name: str,
    stop_reason: str | None,
    state_fields: dict[str, object],
    options: dict[str, Any],
    message: str,
) -> None:
    write_workflow(project, workflow_name, overrides)
    write_previous_run(project, workflow_name, node_name, stop_reason, **state_fields)
    bytes_before = read_run_state_and_run_records_bytes(project)
    with pytest.raises(DecisionError) as error:
        resume_run(project, **options)
    assert str(error.value) == message
    assert read_run_state_and_run_records_bytes(project) == bytes_before
    assert capsys.readouterr() == ("", "")


def test_resume_with_an_outcome_and_a_failed_start_check_changes_nothing(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    podman_image_store: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_stopped_implement(project)
    write_user_configuration(project, "podman")
    install_failing_podman(tmp_path, monkeypatch, "info")
    bytes_before = read_run_state_and_run_records_bytes(project)
    with pytest.raises(SandboxingError) as error:
        resume_run(project, outcome="done", handoff=REPORT)
    assert str(error.value) == (
        "cannot find the default seccomp profile: podman info exited with code 125"
    )
    assert read_run_state_and_run_records_bytes(project) == bytes_before
    assert capsys.readouterr() == ("", "")


def test_resume_with_an_outcome_in_podman_journals_the_skipped_mount_before_the_budget_event(
    project: Path,
    tmp_path: Path,
    fake_claude: None,
    podman_image_store: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    init_repository(project)
    missing_source = tmp_path / "missing"
    write_user_configuration(
        project,
        "podman",
        {
            "mounts": {
                **set_up_agent_container_mounts("claude", tmp_path / "claude-home"),
                "cache": {"source": str(missing_source), "mode": "ro", "optional": True},
            }
        },
    )
    write_stopped_implement(
        project,
        overrides={
            "defaults.access": [*AGENT_CONTAINER_ACCESS, "cache"],
            "nodes.implement.budget": {"visits": 2, "transitions": {"visits": "approve"}},
        },
    )
    with pytest.raises(Park):
        resume_run(project, outcome="done", handoff=REPORT)
    assert capsys.readouterr() == (
        "implement: done\napprove: parked\n"
        "parked at approve: Ship it? · spent 0s\ndecisions: accept, reject (--feedback)\n"
        f"Review material from implement:\n{REPORT}\n",
        "",
    )
    appended_events = read_journal_events(project)[2:]
    assert [event["event"] for event in appended_events] == [
        "resume",
        "mount_skipped",
        "budget",
        "stop",
    ]
    assert appended_events[1] == {
        "event": "mount_skipped",
        "mount": "cache",
        "source": str(missing_source),
    }

"""Tests that every harness accepts each outcome of the schema of its node and refuses an outcome
outside it."""

from collections.abc import Callable
from pathlib import Path

import pytest

from tests.helpers import (
    PLANNER_DEFINITION,
    build_amp_response,
    build_codex_response,
    build_copilot_response,
    build_outcome_response,
    build_pi_response,
    mask_durations,
    queue_responses,
    read_project_state,
    write_agent,
    write_workflow,
)
from workgraph.cli import main
from workgraph.run import is_in_progress

OUTCOMES = ["done", "again"]
# The response of each harness, built from the outcome the agent reports.
HARNESS_RESPONSES: list[tuple[str, Callable[[str], str]]] = [
    ("claude", build_outcome_response),
    ("codex", build_codex_response),
    ("pi", build_pi_response),
    ("copilot", build_copilot_response),
    ("amp", build_amp_response),
]
HARNESS_IDS = [harness for harness, _response in HARNESS_RESPONSES]


@pytest.fixture
def all_fake_harnesses(
    fake_claude: None, fake_codex: None, fake_pi: None, fake_copilot: None, fake_amp: None
) -> None:
    """Put a fake of every harness on PATH; each test runs the one it names."""


@pytest.mark.parametrize(("harness", "response"), HARNESS_RESPONSES, ids=HARNESS_IDS)
@pytest.mark.parametrize("outcome", OUTCOMES)
def test_every_outcome_of_the_schema_is_accepted_and_routed(
    project: Path,
    all_fake_harnesses: None,
    capsys: pytest.CaptureFixture[str],
    harness: str,
    response: Callable[[str], str],
    outcome: str,
) -> None:
    write_workflow(project, "two_outcomes", {"defaults.harness": harness})
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, response(outcome))
    assert main(["run", "two_outcomes", "issue #9"]) == 0
    assert mask_durations(capsys.readouterr().out) == f"plan: {outcome}\nEND · spent Ns\n"


@pytest.mark.parametrize(("harness", "response"), HARNESS_RESPONSES, ids=HARNESS_IDS)
@pytest.mark.parametrize("outcome", ["maybe", "", "Done"])
def test_an_outcome_outside_the_schema_is_refused(
    project: Path,
    all_fake_harnesses: None,
    capsys: pytest.CaptureFixture[str],
    harness: str,
    response: Callable[[str], str],
    outcome: str,
) -> None:
    write_workflow(project, "two_outcomes", {"defaults.harness": harness})
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, response(outcome))
    assert main(["run", "two_outcomes", "issue #9"]) == 2
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "plan: failure\nfailure at plan · spent Ns\n"
    assert "agent reported no outcome from ['done', 'again']" in captured.err
    assert read_project_state()["visits"] == {"plan": 1}
    assert not is_in_progress(project)

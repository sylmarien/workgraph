"""Tests that every harness gives the agent the outcome schema of its node and refuses an outcome
outside it."""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tests.helpers import (
    PLANNER_DEFINITION,
    RUN_STATE_DIR,
    build_amp_response,
    build_codex_response,
    build_copilot_response,
    build_outcome_response,
    build_pi_response,
    find_flag_value,
    mask_durations,
    queue_responses,
    read_project_state,
    read_spawn_argv,
    write_agent,
    write_workflow,
)
from workgraph.cli import main
from workgraph.harness.harness import OUTCOME_INSTRUCTION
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


def read_spawn_schema(project: Path, harness: str) -> dict[str, Any]:
    """Read the outcome schema that the harness gave the agent of the first spawn."""
    argv = read_spawn_argv(project, harness)[0]
    schema_text: str
    if harness == "claude":
        schema_text = find_flag_value(argv, "--json-schema")
    elif harness == "codex":
        schema_text = (project / RUN_STATE_DIR / "plan#1.schema.json").read_text()
    elif harness == "pi":
        schema_text = find_flag_value(argv, "--append-system-prompt").partition(
            OUTCOME_INSTRUCTION
        )[2]
    elif harness == "amp":
        schema_text = argv[0].partition(OUTCOME_INSTRUCTION)[2]
    else:
        agent_file = (
            project / RUN_STATE_DIR / "plan#1.agent" / ".github" / "agents" / "planner.agent.md"
        )
        schema_text = agent_file.read_text().partition(OUTCOME_INSTRUCTION)[2]
    schema: dict[str, Any] = json.loads(schema_text)
    return schema


@pytest.mark.parametrize(("harness", "response"), HARNESS_RESPONSES, ids=HARNESS_IDS)
def test_the_agent_receives_a_schema_that_enumerates_the_node_outcomes(
    project: Path, all_fake_harnesses: None, harness: str, response: Callable[[str], str]
) -> None:
    write_workflow(project, "two_outcomes", {"defaults.harness": harness})
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, response("done"))
    assert main(["run", "two_outcomes", "issue #9"]) == 0
    schema = read_spawn_schema(project, harness)
    assert schema["properties"]["outcome"] == {"enum": OUTCOMES}
    # Codex strict mode requires every property; the other harnesses require only the outcome.
    expected_required = ["outcome", "handoff"] if harness == "codex" else ["outcome"]
    assert schema["required"] == expected_required
    assert "handoff" in schema["properties"]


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

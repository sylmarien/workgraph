"""Tests for write_workflow, the scenario writer of both suites."""

import tomllib
from pathlib import Path

import pytest

from tests.util.workflow_files import write_agent, write_workflow

WORKFLOWS_DIRECTORY = Path(".workgraph") / "workflows"


@pytest.mark.parametrize("value", ["false", None], ids=["set", "delete"])
def test_an_absent_key_path_raises_and_writes_nothing(project: Path, value: str | None) -> None:
    with pytest.raises(KeyError, match="nodes.check.ghost"):
        write_workflow(project, "minimal", {"nodes.check.ghost": value})
    assert not (project / WORKFLOWS_DIRECTORY).exists()


def test_overrides_set_and_delete_keys_of_the_written_file(project: Path) -> None:
    write_workflow(
        project, "minimal", {"nodes.check.command": "false", "nodes.check.transitions.fail": None}
    )
    written = tomllib.loads((project / WORKFLOWS_DIRECTORY / "minimal.toml").read_text())
    assert written["nodes"]["check"] == {
        "command": "false",
        "outcomes": [
            {"name": "pass", "exit": 0, "tone": "success", "handoff": "forward"},
            {"name": "fail", "exit": "catchall", "tone": "failure"},
        ],
        "transitions": {"pass": "END"},
    }


def test_missing_agents_get_a_one_line_definition_and_written_ones_are_kept(
    project: Path,
) -> None:
    write_agent(project, "planner", "Kept.")
    write_workflow(project, "pair")
    agents_directory = project / ".workgraph" / "agents"
    assert (agents_directory / "planner.md").read_text() == "Kept."
    assert (agents_directory / "builder.md").read_text() == "You are the builder."


def test_the_workflow_name_places_the_file(project: Path) -> None:
    write_workflow(project, "minimal", workflow_name="build")
    assert [path.name for path in (project / WORKFLOWS_DIRECTORY).iterdir()] == ["build.toml"]

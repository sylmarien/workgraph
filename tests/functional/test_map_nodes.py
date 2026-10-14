"""Tests for map nodes: fan-out resolution, parallelism, and handoffs."""

from pathlib import Path

import pytest

from tests.helpers import (
    ANY_SPENT_SECONDS,
    FIXTURES_DIR,
    build_outcome_response,
    find_flag_value,
    install_script,
    queue_agent_responses,
    queue_responses,
    read_project_state,
    read_spawn_argv,
    write_workflow,
)
from workgraph.cli import main


def test_map_all_passes_when_every_fanned_out_node_passes(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "fan")
    assert main(["run", "fan", "input"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert sorted(lines[:2]) == ["checks/lint: pass", "checks/typecheck: pass"]
    assert lines[2:] == ["checks: pass", "END · spent 0s"]
    assert read_project_state() == {
        "workflow": "fan",
        "input": "input",
        "node": "END",
        "visits": {"checks": 1},
        "node_runs": {"checks": 1, "lint": 1, "typecheck": 1},
        "spent_time": ANY_SPENT_SECONDS,
        "spent_cost": 0,
    }


def test_map_all_fails_when_one_fanned_out_node_fails(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "fan", {"nodes.typecheck.command": "false"})
    assert main(["run", "fan", "input"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert sorted(lines[:2]) == ["checks/lint: pass", "checks/typecheck: fail"]
    assert lines[2:] == ["checks: fail", "END · spent 0s"]


def test_map_any_passes_when_one_fanned_out_node_passes(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project, "fan", {"nodes.checks.resolve": "any", "nodes.typecheck.command": "false"}
    )
    assert main(["run", "fan", "input"]) == 0
    lines = capsys.readouterr().out.splitlines()
    # No short-circuit: the failing node still runs and prints before the map resolves.
    assert sorted(lines[:2]) == ["checks/lint: pass", "checks/typecheck: fail"]
    assert lines[2:] == ["checks: pass", "END · spent 0s"]


def test_map_any_fails_when_no_fanned_out_node_passes(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project,
        "fan",
        {
            "nodes.checks.resolve": "any",
            "nodes.lint.command": "false",
            "nodes.typecheck.command": "false",
        },
    )
    assert main(["run", "fan", "input"]) == 0
    assert capsys.readouterr().out.splitlines()[2:] == ["checks: fail", "END · spent 0s"]


def test_map_fanned_out_nodes_run_in_parallel(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Each node waits for the other's marker file; a serial fan-out times out and fails.
    write_workflow(project, "rendezvous")
    install_script(FIXTURES_DIR / "scripts" / "await.sh", project / "await")
    assert main(["run", "rendezvous", "input"]) == 0
    assert capsys.readouterr().out.splitlines()[2:] == ["checks: pass", "END · spent 0s"]


def test_map_fanned_out_failure_counts_as_fail_and_never_stops_the_run(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project,
        "fan",
        {"nodes.checks.resolve": "any", "nodes.typecheck.command": "workgraph-no-such-cmd"},
    )
    assert main(["run", "fan", "input"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert sorted(lines[:2]) == ["checks/lint: pass", "checks/typecheck: fail"]
    assert lines[2:] == ["checks: pass", "END · spent 0s"]
    assert read_project_state()["node"] == "END"


def test_map_visit_limit_takes_the_limit_transition(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "fan_loop")
    assert main(["run", "fan_loop", "input"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 7
    assert lines[2] == "checks: pass"
    assert lines[5] == "checks: pass"
    assert read_project_state()["visits"] == {"checks": 2}


def test_resume_reruns_the_entire_fan_out(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "fan_loop", {"nodes.checks.transitions.LIMIT": None})
    assert main(["run", "fan_loop", "input"]) == 3
    capsys.readouterr()
    assert main(["resume"]) == 3
    captured = capsys.readouterr()
    lines = captured.out.splitlines()
    assert sorted(lines[:2]) == ["checks/lint: pass", "checks/typecheck: pass"]
    assert lines[2:] == ["checks: pass", "escalation at checks · spent 0s"]
    assert "node 'checks' reached its visit limit of 2" in captured.err
    assert read_project_state()["visits"] == {"checks": 2}


def test_map_delivers_its_incoming_handoff_to_fanned_out_nodes(
    project: Path, fake_claude: None
) -> None:
    write_workflow(project, "handoff_into_fan")
    queue_agent_responses(
        project, "planner", build_outcome_response("done", handoff="Watch the edges.")
    )
    queue_agent_responses(project, "linter", build_outcome_response("pass"))
    assert main(["run", "handoff_into_fan", "issue #9"]) == 0
    [lint_argv] = [
        argv for argv in read_spawn_argv(project) if find_flag_value(argv, "--agent") == "linter"
    ]
    assert find_flag_value(lint_argv, "-p") == "issue #9\n\nHandoff from plan:\nWatch the edges."


def test_map_of_commands_forwards_the_handoff_it_received(project: Path, fake_claude: None) -> None:
    write_workflow(project, "handoff_through_fan")
    queue_responses(
        project,
        build_outcome_response("done", handoff="Watch the edges."),
        build_outcome_response("done"),
    )
    assert main(["run", "handoff_through_fan", "issue #9"]) == 0
    build_argv = read_spawn_argv(project)[-1]
    assert find_flag_value(build_argv, "-p") == "issue #9\n\nHandoff from plan:\nWatch the edges."


def test_map_handoffs_concatenate_in_declaration_order(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "fan_agents")
    queue_agent_responses(project, "linter", build_outcome_response("pass", handoff="Lint clean."))
    queue_agent_responses(project, "reviewer", build_outcome_response("pass", handoff="Two nits."))
    queue_agent_responses(project, "summarizer", build_outcome_response("done"))
    assert main(["run", "fan_agents", "issue #9"]) == 0
    assert capsys.readouterr().out.splitlines()[3:] == [
        "checks: pass",
        "summarize: done",
        "END · spent 0s",
    ]
    [summarize_args] = [
        argv
        for argv in read_spawn_argv(project)
        if find_flag_value(argv, "--agent") == "summarizer"
    ]
    assert find_flag_value(summarize_args, "-p") == (
        "issue #9\n\nHandoff from checks:\nlint:\nLint clean.\n\nreview:\nTwo nits."
    )
    assert "handoff" not in read_project_state()

"""Tests for the repository's acceptance-run workflow, which runs on Haiku 5.5 through Pi."""

import shutil
from pathlib import Path

import pytest

from tests.helpers import (
    build_pi_response,
    find_flag_value,
    mask_durations,
    queue_agent_responses,
    read_project_journal,
    read_spawn_argv,
)
from workgraph.cli import main

REPOSITORY_WORKGRAPH_DIR = Path(__file__).parents[2] / ".workgraph"


def test_the_acceptance_run_workflow_reaches_end_through_the_gate_and_the_map(
    project: Path, fake_pi: None, capsys: pytest.CaptureFixture[str]
) -> None:
    for workgraph_subdirectory_name in ("agents", "workflows"):
        shutil.copytree(
            REPOSITORY_WORKGRAPH_DIR / workgraph_subdirectory_name,
            project / ".workgraph" / workgraph_subdirectory_name,
        )
    queue_agent_responses(project, "Report", build_pi_response("done", "result: pass"))
    queue_agent_responses(project, "Choose", build_pi_response("pass"))
    queue_agent_responses(project, "Run", build_pi_response("pass", "acceptance-run.toml"))

    assert main(["run", "acceptance-run", "check the setup"]) == 4
    assert mask_durations(capsys.readouterr().out) == (
        "report: done\ncheck: pass\napprove: parked\n"
        "parked at approve: Run the map? · spent Ns\n"
        "Review material from report:\nresult: pass\n"
    )
    stop_event = read_project_journal(project)[-1]
    assert (stop_event["event"], stop_event["reason"], stop_event["node"]) == (
        "stop",
        "gate",
        "approve",
    )

    assert main(["resume", "--decision", "accept"]) == 0
    resume_lines = mask_durations(capsys.readouterr().out).splitlines()
    assert resume_lines[0] == "approve: accept"
    # The map node prints its fanned-out nodes in completion order.
    assert sorted(resume_lines[1:3]) == ["fan/choose: pass", "fan/verify: pass"]
    assert resume_lines[3:] == ["fan: pass", "END · spent Ns"]

    started_node_runs = [
        event["node"] for event in read_project_journal(project) if event["event"] == "start"
    ]
    # The map node starts choose and verify on their own threads, in any order.
    assert started_node_runs[:3] == ["report#1", "check#1", "fan#1"]
    assert sorted(started_node_runs[3:]) == ["choose#1", "verify#1"]

    spawn_argv_by_agent = {
        find_flag_value(argv, "--system-prompt").split()[0]: argv
        for argv in read_spawn_argv(project, "pi")
    }
    assert find_flag_value(spawn_argv_by_agent["Run"], "--tools") == "bash"
    assert "--no-tools" not in spawn_argv_by_agent["Run"]
    assert "--no-tools" in spawn_argv_by_agent["Report"]
    assert "--no-tools" in spawn_argv_by_agent["Choose"]

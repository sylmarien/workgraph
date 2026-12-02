"""Test of a fanned-out spawn that ends on its own during the cancellation."""

import signal
from pathlib import Path

import pytest

from tests.helpers import (
    read_project_journal,
    send_signal_when_every_file_exists,
    write_workflow,
)
from workgraph import run
from workgraph.cli import main


def test_a_fanned_out_spawn_that_ends_on_its_own_during_the_cancellation_keeps_its_end_event(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_workflow(
        project,
        "sleeps",
        {
            "nodes.slow.command": "sh -c 'echo ready > slow.part; mv slow.part slow.ready; sleep 1'",
            "nodes.slower.command": "sh -c 'echo ready > slower.part; mv slower.part slower.ready; sleep 1'",
        },
    )
    # Without the kill, each spawn ends with return code 0 while the refusal is set, so it keeps its end event.
    monkeypatch.setattr(run, "_cancel_spawn", lambda process: None)
    send_signal_when_every_file_exists(
        [project / "slow.ready", project / "slower.ready"], signal.SIGINT
    )
    assert main(["run", "sleeps", "input"]) == 130
    end_events = [event for event in read_project_journal() if event["event"] == "end"]
    assert sorted((event["node"], event["outcome"]) for event in end_events) == [
        ("slow#1", "pass"),
        ("slower#1", "pass"),
    ]

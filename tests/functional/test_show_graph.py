"""This file holds the test of show-journal --graph after a run."""

from pathlib import Path

import pytest

from tests.helpers import write_workflow
from workgraph.cli import main


def test_each_failure_row_reads_the_message_of_its_own_stop(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "broken", {"nodes.check.command": "./fixit"})
    assert main(["run", "broken", "input"]) == 2
    write_workflow(project, "broken", {"nodes.check.command": "./fixup"})
    assert main(["resume"]) == 2
    capsys.readouterr()
    assert main(["show-journal"]) == 0
    journal_output = capsys.readouterr().out
    messages = [
        f"node 'check': spawn failure: [Errno 2] No such file or directory: '{command}'"
        for command in ("./fixit", "./fixup")
    ]
    for index, message in enumerate(messages, start=1):
        assert f"  check#{index}: failure: {message}  " in journal_output
    assert main(["show-journal", "--graph"]) == 0
    failure_rows = [
        line for line in capsys.readouterr().out.splitlines() if line.startswith("✗ failure: ")
    ]
    assert failure_rows == [f"✗ failure: {message}" for message in messages]

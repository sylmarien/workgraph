"""This file holds the test of show-node after a run."""

from pathlib import Path

import pytest

from tests.helpers import find_run_record, write_workflow
from workgraph.cli import main


def test_a_failed_command_node_run_prints_its_handoff(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "loop")
    assert main(["run", "loop", "input"]) == 0
    capsys.readouterr()
    run_record = find_run_record(project)
    assert main(["show-node", "check#1"]) == 0
    assert capsys.readouterr().out.endswith(
        "\n── handoff ──\n"
        "sh -c 'test -f flag || { touch flag; exit 1; }'\n"
        "exit 1\n"
        f"{run_record / 'check#1.stdout'}\n"
        f"{run_record / 'check#1.stderr'}\n\n"
    )

"""Tests for the installed workgraph executable, run as a user runs it."""

import re
import subprocess
import sys
from pathlib import Path

from tests.helpers import write_workflow

# The journal prints each event after its local time and two spaces.
JOURNAL_TIME_WIDTH = len("2026-08-31T12:00:00+02:00  ")
DURATION_PATTERN = re.compile(r"\b\d+( ?s)\b")


def mask_durations(output: str) -> str:
    """Replace the count of every duration with N, since a real run takes a variable time."""
    return DURATION_PATTERN.sub(r"N\1", output)


def run_installed_cli(project: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    """Run the workgraph executable of the test environment in the project directory."""
    return subprocess.run(
        [str(Path(sys.executable).with_name("workgraph")), *arguments],
        cwd=project,
        capture_output=True,
        text=True,
        check=False,
    )


def test_a_gated_run_parks_resumes_and_journals_through_the_installed_cli(project: Path) -> None:
    write_workflow(project, "gated")
    parked = run_installed_cli(project, "run", "gated", "input")
    assert (parked.returncode, parked.stderr) == (4, "")
    assert mask_durations(parked.stdout) == (
        "check: pass\napprove: parked\nparked at approve: Ship it? · spent Ns\n"
        "No review material.\n"
    )
    status = run_installed_cli(project, "status")
    assert status.returncode == 0
    assert mask_durations(status.stdout) == (
        "parked at approve: Ship it? · spent Ns\nNo review material.\nspent time: N s\n"
    )
    resumed = run_installed_cli(project, "resume", "--decision", "accept")
    assert resumed.returncode == 0
    assert mask_durations(resumed.stdout) == "approve: accept\nEND · spent Ns\n"
    journal = run_installed_cli(project, "show-journal")
    assert journal.returncode == 0
    journal_lines = [line[JOURNAL_TIME_WIDTH:] for line in journal.stdout.splitlines()]
    assert mask_durations("\n".join(journal_lines)).splitlines() == [
        'run: gated "input"',
        "check#1: started",
        "check#1: pass → approve  Ns",
        "parked at approve: Ship it? · spent Ns",
        "approve: accept",
        "END · spent Ns",
    ]

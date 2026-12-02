"""Tests for the command-line entry point."""

import subprocess
import sys
from importlib.metadata import version
from pathlib import Path

import pytest

from tests.helpers import write_workflow
from workgraph.cli import main


@pytest.fixture
def build_workflow_project(project: Path) -> Path:
    """Write the minimal workflow into the project dir."""
    write_workflow(project, "minimal")
    return project


def test_console_script_prints_its_installed_version() -> None:
    version_process = subprocess.run(
        [str(Path(sys.executable).with_name("workgraph")), "--version"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert version_process.returncode == 0
    assert version_process.stdout == f"workgraph {version('workgraph')}\n"


def test_viz_widening_does_not_grow_the_diagram_height(
    build_workflow_project: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("COLUMNS", "12")
    assert main(["viz", "minimal"]) == 0
    narrow_height = len(capsys.readouterr().out.splitlines())
    monkeypatch.setenv("COLUMNS", "200")
    assert main(["viz", "minimal"]) == 0
    assert len(capsys.readouterr().out.splitlines()) == narrow_height


def test_viz_theme_changes_the_colors(
    build_workflow_project: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FORCE_COLOR", "1")
    assert main(["viz", "minimal"]) == 0
    default_output = capsys.readouterr().out
    assert main(["viz", "--theme", "mono", "minimal"]) == 0
    assert capsys.readouterr().out != default_output

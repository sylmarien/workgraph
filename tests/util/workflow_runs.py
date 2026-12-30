"""Helpers that start a run of a test workflow or resume a run."""

from pathlib import Path

from tests.util.workflow_files import write_and_load_workflow
from workgraph.run import resume_run, run_workflow


def run_minimal_workflow(project: Path) -> None:
    """Write the minimal workflow into the project directory and run it in the working directory."""
    run_workflow("minimal", write_and_load_workflow(project, "minimal"), "input", Path())


def resume_run_of_the_project(project: Path) -> None:
    """Resume the run of the working directory, which is the project directory."""
    resume_run(Path())

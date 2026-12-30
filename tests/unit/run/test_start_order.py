"""Unit tests of the order of the lock, the configuration files, and the podman check."""

from collections.abc import Callable
from pathlib import Path

import pytest

from tests.util.journal_events import write_previous_run
from tests.util.run_records import RunLockHolder
from tests.util.workflow_files import write_user_configuration
from tests.util.workflow_runs import resume_run_of_the_project, run_minimal_workflow
from workgraph.run import RunInProgress
from workgraph.sandboxing.sandboxing import SandboxingError


@pytest.mark.parametrize(
    "start_or_resume",
    [run_minimal_workflow, resume_run_of_the_project],
    ids=["run_workflow", "resume_run"],
)
def test_a_run_in_progress_precedes_an_invalid_configuration_file(
    project: Path,
    hold_run_lock: RunLockHolder,
    monkeypatch: pytest.MonkeyPatch,
    start_or_resume: Callable[[Path], None],
) -> None:
    monkeypatch.setattr("workgraph.run._LOCK_RETRY_TIMEOUT_SECONDS", 0)
    write_user_configuration(project, "unknown_top_level_key")
    hold_run_lock(project)

    with pytest.raises(RunInProgress) as refusal:
        start_or_resume(project)

    assert str(refusal.value) == "a run is already in progress in ."


@pytest.mark.parametrize(
    ("start_or_resume", "has_stopped_run"),
    [(run_minimal_workflow, True), (resume_run_of_the_project, False)],
    ids=["run_workflow-on-a-stopped-run", "resume_run-without-a-run-state"],
)
def test_a_missing_podman_precedes_the_check_of_the_run_state(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    start_or_resume: Callable[[Path], None],
    has_stopped_run: bool,
) -> None:
    if has_stopped_run:
        write_previous_run(project, "minimal", "check", "failure")
    write_user_configuration(project, "podman")
    monkeypatch.setenv("PATH", str(tmp_path / "no-executables"))

    with pytest.raises(SandboxingError) as refusal:
        start_or_resume(project)

    assert str(refusal.value) == 'sandboxing "podman" needs podman on PATH'

"""Tests of the start check of a podman run: the access of the command nodes and the script nodes."""

import os
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.helpers import (
    init_repository,
    mask_durations,
    read_record_bytes,
    write_user_configuration,
    write_workflow,
)
from workgraph.cli import main
from workgraph.run import RUN_DIR

pytestmark = pytest.mark.usefixtures("podman_image_store")

WORKFLOW_NAME = "command_with_access"
MountsBuilder = Callable[[Path, Path], dict[str, object]]


def build_mounts_with_missing_mount_point(outer_mode: str) -> MountsBuilder:
    """Return the builder of an `inner` mount at `<sources>/missing` and an `outer` mount of `<sources>`."""
    return lambda sources, run_record: {
        # The source of `inner` is an existing directory other than `sources`.
        "inner": {"source": str(sources.parent), "mode": "ro", "destination": f"{sources}/missing"},
        "outer": {"source": str(sources), "mode": outer_mode},
    }


def build_mounts_with_same_destination(sources: Path, run_record: Path) -> dict[str, object]:
    """Return the `[mounts]` table of `alpha` and `beta`, two mounts of `<sources>` at `/srv/shared`."""
    return {
        "alpha": {"source": str(sources), "mode": "ro", "destination": "/srv/shared"},
        "beta": {"source": str(sources), "mode": "rw", "destination": "/srv/shared"},
    }


# The pytest id of each case maps to the access list, the builder of the `[mounts]` table from an
# existing directory and the run record directory, the `[groups]` table, and the message after
# `<workflow>: node 'check': `. In the message, `{sources}` is the existing directory,
# `{run_record}` the run record directory, and `{target}` the real path of the project.
START_CHECK_CASES: dict[str, tuple[list[str], MountsBuilder, dict[str, list[str]], str]] = {
    "name-not-in-the-catalog": (
        ["ghost"],
        lambda sources, run_record: {},
        {},
        "access name 'ghost' is not in the catalog",
    ),
    "source-is-missing": (
        ["cache"],
        lambda sources, run_record: {"cache": {"source": f"{sources}/missing", "mode": "ro"}},
        {},
        "mount 'cache': source {sources}/missing is missing",
    ),
    "source-is-missing-with-optional-false": (
        ["cache"],
        lambda sources, run_record: {
            "cache": {"source": f"{sources}/missing", "mode": "ro", "optional": False}
        },
        {},
        "mount 'cache': source {sources}/missing is missing",
    ),
    "same-destination": (
        ["alpha", "beta"],
        build_mounts_with_same_destination,
        {},
        "mounts 'alpha' and 'beta' have the same destination /srv/shared",
    ),
    "destination-provided-by-workgraph": (
        ["cache"],
        lambda sources, run_record: {
            "cache": {
                "source": str(sources),
                "mode": "ro",
                "destination": f"{run_record}/probe.store",
            }
        },
        {},
        "mount 'cache': destination {run_record}/probe.store is provided by workgraph",
    ),
    "tree-outside-a-git-working-tree": (
        ["cache"],
        lambda sources, run_record: {"cache": {"source": "@tree", "mode": "ro"}},
        {},
        "mount 'cache': source @tree: {target} is in no git working tree",
    ),
    "git-outside-a-git-working-tree": (
        ["cache"],
        lambda sources, run_record: {"cache": {"source": "@git", "mode": "ro"}},
        {},
        "mount 'cache': source @git: {target} is in no git working tree",
    ),
    "mount-point-missing-inside-read-write-mount": (
        ["inner", "outer"],
        build_mounts_with_missing_mount_point("rw"),
        {},
        "mount 'inner': mount point {sources}/missing does not exist inside read-write mount 'outer'",
    ),
    "mount-point-missing-inside-read-write-mount-listed-first": (
        ["outer", "inner"],
        build_mounts_with_missing_mount_point("rw"),
        {},
        "mount 'inner': mount point {sources}/missing does not exist inside read-write mount 'outer'",
    ),
    "mount-point-missing-inside-read-only-mount": (
        ["inner", "outer"],
        build_mounts_with_missing_mount_point("ro"),
        {},
        "mount 'inner': mount point {sources}/missing does not exist inside read-only mount 'outer'",
    ),
    "same-destination-mount-first": (
        ["alpha", "pair"],
        build_mounts_with_same_destination,
        {"pair": ["beta"]},
        "mounts 'alpha' and 'beta' have the same destination /srv/shared",
    ),
    "same-destination-group-first": (
        ["pair", "alpha"],
        build_mounts_with_same_destination,
        {"pair": ["beta"]},
        "mounts 'beta' and 'alpha' have the same destination /srv/shared",
    ),
    "source-missing-through-a-group": (
        ["base"],
        lambda sources, run_record: {"cache": {"source": f"{sources}/missing", "mode": "ro"}},
        {"base": ["cache"]},
        "mount 'cache': source {sources}/missing is missing",
    ),
}


@pytest.mark.parametrize(
    ("access", "build_mounts", "groups", "message"),
    START_CHECK_CASES.values(),
    ids=START_CHECK_CASES.keys(),
)
def test_a_start_check_message_refuses_the_run_and_keeps_the_ended_run_record(
    project: Path,
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    access: list[str],
    build_mounts: MountsBuilder,
    groups: dict[str, list[str]],
    message: str,
) -> None:
    sources = tmp_path / "sources"
    sources.mkdir()
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", os.path.realpath(tmp_path))
    write_workflow(project, WORKFLOW_NAME, {"nodes.check.access": access})
    assert main(["run", WORKFLOW_NAME, "input"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: pass\nEND · spent Ns\n"
    assert captured.err == ""
    record_bytes = read_record_bytes()
    path_values = {
        "sources": sources,
        "run_record": project / RUN_DIR,
        "target": os.path.realpath(project),
    }
    write_user_configuration(
        home, "podman", {"mounts": build_mounts(sources, project / RUN_DIR), "groups": groups}
    )
    assert main(["run", WORKFLOW_NAME, "input"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == f"{WORKFLOW_NAME}: node 'check': {message.format(**path_values)}\n"
    assert read_record_bytes() == record_bytes
    assert not (sources / "missing").exists()


MISSING_COMMAND = "workgraph-no-such-cmd"


@pytest.mark.parametrize(
    ("access", "build_mounts", "groups", "message"),
    START_CHECK_CASES.values(),
    ids=START_CHECK_CASES.keys(),
)
def test_a_start_check_message_refuses_the_resume_and_keeps_the_stopped_run(
    project: Path,
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    access: list[str],
    build_mounts: MountsBuilder,
    groups: dict[str, list[str]],
    message: str,
) -> None:
    sources = tmp_path / "sources"
    sources.mkdir()
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", os.path.realpath(tmp_path))
    write_workflow(
        project,
        WORKFLOW_NAME,
        {"nodes.check.command": MISSING_COMMAND, "nodes.check.access": access},
    )
    assert main(["run", WORKFLOW_NAME, "input"]) == 2
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: failure\nfailure at check · spent Ns\n"
    assert captured.err == (
        f"node 'check': spawn failure: [Errno 2] No such file or directory: '{MISSING_COMMAND}'\n"
    )
    record_bytes = read_record_bytes()
    path_values = {
        "sources": sources,
        "run_record": project / RUN_DIR,
        "target": os.path.realpath(project),
    }
    write_user_configuration(
        home, "podman", {"mounts": build_mounts(sources, project / RUN_DIR), "groups": groups}
    )
    assert main(["resume"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == f"{WORKFLOW_NAME}: node 'check': {message.format(**path_values)}\n"
    assert read_record_bytes() == record_bytes
    assert not (sources / "missing").exists()


def test_a_run_working_tree_mount_and_a_mount_of_its_real_path_have_the_same_destination(
    project: Path, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    init_repository(project)
    write_workflow(project, WORKFLOW_NAME, {"nodes.check.access": ["tree", "checkout"]})
    write_user_configuration(
        home,
        "podman",
        {
            "mounts": {
                "tree": {"source": "@tree", "mode": "ro"},
                "checkout": {"source": os.path.realpath(project), "mode": "ro"},
            }
        },
    )
    assert main(["run", WORKFLOW_NAME, "input"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        f"{WORKFLOW_NAME}: node 'check': mounts 'tree' and 'checkout' have the same destination "
        f"{os.path.realpath(project)}\n"
    )


MISSING_IMAGE = "localhost/workgraph-no-such-image"


def test_a_missing_image_refuses_the_run(
    project: Path, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_user_configuration(home, "podman", {"podman.image": MISSING_IMAGE})
    write_workflow(project, WORKFLOW_NAME)
    assert main(["run", WORKFLOW_NAME, "input"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        f"image {MISSING_IMAGE} is not present; pull it with podman pull {MISSING_IMAGE}\n"
    )
    assert not (project / RUN_DIR).exists()


def test_run_without_podman_on_path_creates_no_workgraph_directory(
    project: Path,
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    empty_directory = tmp_path / "empty-path"
    empty_directory.mkdir()
    write_user_configuration(home, "podman")
    write_workflow(home, WORKFLOW_NAME)
    monkeypatch.setenv("PATH", str(empty_directory))
    assert main(["run", WORKFLOW_NAME, "input"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == 'sandboxing "podman" needs podman on PATH\n'
    assert not (project / ".workgraph").exists()


def test_resume_without_podman_on_path_refuses_the_resume(
    project: Path,
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    empty_directory = tmp_path / "empty-path"
    empty_directory.mkdir()
    write_workflow(project, WORKFLOW_NAME, {"nodes.check.command": MISSING_COMMAND})
    assert main(["run", WORKFLOW_NAME, "input"]) == 2
    capsys.readouterr()
    record_bytes = read_record_bytes()
    write_user_configuration(home, "podman")
    monkeypatch.setenv("PATH", str(empty_directory))
    assert main(["resume"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == 'sandboxing "podman" needs podman on PATH\n'
    assert read_record_bytes() == record_bytes

"""Tests of the start check of a podman run: the access of the agent, command, and script nodes."""

import os
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.helpers import (
    FIXTURES_DIR,
    build_outcome_response,
    find_event,
    init_repository,
    install_script,
    mask_durations,
    queue_responses,
    read_run_state_and_run_records_bytes,
    read_spawn_argv,
    write_user_configuration,
    write_workflow,
)
from workgraph.cli import main
from workgraph.run import RUN_STATE_DIR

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


def build_mounts_with_include_on_a_file_source(
    sources: Path, run_record: Path
) -> dict[str, object]:
    """Create `<sources>/file` and return the `[mounts]` table of `data`, an `include` mount of that file."""
    (sources / "file").write_text("content")
    return {"data": {"source": f"{sources}/file", "mode": "ro", "include": ["x"]}}


def build_mounts_with_mount_point_at_an_excluded_path(
    sources: Path, run_record: Path
) -> dict[str, object]:
    """Create `<sources>/excluded` and return `outer`, a prepared mount that excludes it, and `inner` at it."""
    (sources / "excluded").mkdir()
    return {
        "outer": {"source": str(sources), "mode": "rw", "exclude": ["excluded"]},
        # The source of `inner` is an existing directory other than `sources`.
        "inner": {
            "source": str(sources.parent),
            "mode": "rw",
            "destination": f"{sources}/excluded",
        },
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
    "destination-inside-the-run-state-directory": (
        ["cache"],
        lambda sources, run_record: {
            "cache": {
                "source": str(sources),
                "mode": "ro",
                # The `project` fixture makes the target directory the cwd.
                "destination": f"{Path.cwd()}/.workgraph/run-state/probe.store",
            }
        },
        {},
        "mount 'cache': destination {target}/.workgraph/run-state/probe.store is provided by workgraph",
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
    "two-home-mounts-of-one-harness": (
        ["a", "b"],
        lambda sources, run_record: {
            "a": {"source": str(sources), "mode": "rw", "destination": "/srv/a", "home": "claude"},
            "b": {"source": str(sources), "mode": "rw", "destination": "/srv/b", "home": "claude"},
        },
        {},
        "mounts 'a' and 'b' are both the claude home",
    ),
    "include-on-a-file-source": (
        ["data"],
        build_mounts_with_include_on_a_file_source,
        {},
        "mount 'data': include and exclude need a directory source; {sources}/file is a file",
    ),
    "literal-include-entry-missing": (
        ["data"],
        lambda sources, run_record: {
            "data": {"source": str(sources), "mode": "ro", "include": ["missing"]}
        },
        {},
        "mount 'data': include entry missing is missing in {sources}",
    ),
    "mount-point-at-an-excluded-path": (
        ["outer", "inner"],
        build_mounts_with_mount_point_at_an_excluded_path,
        {},
        "mount 'inner': mount point {sources}/excluded does not exist inside read-write mount 'outer'",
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
    capsys: pytest.CaptureFixture[str],
    access: list[str],
    build_mounts: MountsBuilder,
    groups: dict[str, list[str]],
    message: str,
) -> None:
    sources = tmp_path / "sources"
    sources.mkdir()
    write_workflow(project, WORKFLOW_NAME, {"nodes.check.access": access})
    assert main(["run", WORKFLOW_NAME, "input"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: pass\nEND · spent Ns\n"
    assert captured.err == ""
    record_bytes = read_run_state_and_run_records_bytes()
    path_values = {
        "sources": sources,
        "run_record": project / RUN_STATE_DIR,
        "target": os.path.realpath(project),
    }
    write_user_configuration(
        home, "podman", {"mounts": build_mounts(sources, project / RUN_STATE_DIR), "groups": groups}
    )
    assert main(["run", WORKFLOW_NAME, "input"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == f"{WORKFLOW_NAME}: node 'check': {message.format(**path_values)}\n"
    assert read_run_state_and_run_records_bytes() == record_bytes
    assert not (sources / "missing").exists()


def test_a_missing_host_variable_refuses_the_run_and_keeps_the_ended_run_record(
    project: Path,
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("WG_MISSING", raising=False)
    write_workflow(project, WORKFLOW_NAME, {"nodes.check.access": ["token"]})
    assert main(["run", WORKFLOW_NAME, "input"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: pass\nEND · spent Ns\n"
    assert captured.err == ""
    record_bytes = read_run_state_and_run_records_bytes()
    write_user_configuration(
        home,
        "podman",
        {"variables": {"token": {"set": {"WG_TOKEN": {"source": "WG_MISSING"}}}}},
    )
    assert main(["run", WORKFLOW_NAME, "input"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == f"{WORKFLOW_NAME}: node 'check': host variable WG_MISSING is not set\n"
    assert read_run_state_and_run_records_bytes() == record_bytes


@pytest.mark.parametrize(
    ("access", "groups"),
    [(["zeta", "alpha"], {}), (["pair"], {"pair": ["zeta", "alpha"]})],
    ids=["direct", "through-a-group"],
)
def test_two_entries_that_set_one_variable_refuse_the_run(
    project: Path,
    home: Path,
    capsys: pytest.CaptureFixture[str],
    access: list[str],
    groups: dict[str, list[str]],
) -> None:
    write_workflow(project, WORKFLOW_NAME, {"nodes.check.access": access})
    assert main(["run", WORKFLOW_NAME, "input"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: pass\nEND · spent Ns\n"
    assert captured.err == ""
    record_bytes = read_run_state_and_run_records_bytes()
    write_user_configuration(
        home,
        "podman",
        {
            "variables": {
                "zeta": {"set": {"WG_SHARED": "zeta value"}},
                "alpha": {"set": {"WG_SHARED": "alpha value"}},
            },
            "groups": groups,
        },
    )
    assert main(["run", WORKFLOW_NAME, "input"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        f"{WORKFLOW_NAME}: node 'check': variable WG_SHARED is set by 'zeta' and 'alpha'\n"
    )
    assert read_run_state_and_run_records_bytes() == record_bytes


def test_a_variable_value_with_a_line_break_fails_the_start_check(
    project: Path, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, WORKFLOW_NAME, {"nodes.check.access": ["probe"]})
    assert main(["run", WORKFLOW_NAME, "input"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: pass\nEND · spent Ns\n"
    assert captured.err == ""
    record_bytes = read_run_state_and_run_records_bytes()
    write_user_configuration(
        home,
        "podman",
        {"variables": {"probe": {"set": {"WG_X": "line1\nWG_HOST_SECRET"}}}},
    )
    assert main(["run", WORKFLOW_NAME, "input"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        f"{WORKFLOW_NAME}: node 'check': variable WG_X of 'probe' holds a line break\n"
    )
    assert read_run_state_and_run_records_bytes() == record_bytes


def test_one_entry_reached_twice_through_groups_passes_the_start_check(
    project: Path, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, WORKFLOW_NAME, {"nodes.check.access": ["left", "right"]})
    write_user_configuration(
        home,
        "podman",
        {
            "variables": {"shared": {"set": {"WG_FIRST": "first value", "WG_SECOND": "second"}}},
            "groups": {"left": ["shared"], "right": ["shared"]},
        },
    )
    assert main(["run", WORKFLOW_NAME, "input"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: pass\nEND · spent Ns\n"
    assert captured.err == ""
    assert find_event(project, "check#1", "end")["outcome"] == "pass"


AGENT_WORKFLOW_NAME = "agents"


def build_home_mount(sources: Path, destination: str, harness: str) -> dict[str, object]:
    """Build the table of a read-write home mount of the harness at the destination."""
    return {"source": str(sources), "mode": "rw", "destination": destination, "home": harness}


# The pytest id of each case maps to the access list, the builder of the `[mounts]` table, the
# configured executable of claude, and the message after `agents: node 'plan': `. In the message,
# `{home}` is the home directory of the user.
AGENT_START_CHECK_CASES: dict[str, tuple[list[str], MountsBuilder, str, str]] = {
    "codex-home-only": (
        ["codex-home"],
        lambda sources, run_record: {
            "codex-home": build_home_mount(sources, "/srv/codex", "codex")
        },
        "claude",
        "harness claude has no home mount",
    ),
    "optional-claude-home-with-a-missing-source": (
        ["claude-home"],
        lambda sources, run_record: {
            "claude-home": {
                "source": f"{sources}/missing",
                "mode": "rw",
                "home": "claude",
                "optional": True,
            }
        },
        "claude",
        "harness claude has no home mount",
    ),
    "two-claude-homes": (
        ["a", "b"],
        lambda sources, run_record: {
            "a": build_home_mount(sources, "/srv/a", "claude"),
            "b": build_home_mount(sources, "/srv/b", "claude"),
        },
        "claude",
        "mounts 'a' and 'b' are both the claude home",
    ),
    "missing-executable": (
        ["claude-home"],
        lambda sources, run_record: {
            "claude-home": build_home_mount(sources, "/srv/claude", "claude")
        },
        "no-such-claude",
        "harness claude executable no-such-claude is missing",
    ),
    "missing-executable-after-tilde-expansion": (
        ["claude-home"],
        lambda sources, run_record: {
            "claude-home": build_home_mount(sources, "/srv/claude", "claude")
        },
        "~/no-such-claude",
        "harness claude executable {home}/no-such-claude is missing",
    ),
}


@pytest.mark.usefixtures("fake_claude")
@pytest.mark.parametrize(
    ("access", "build_mounts", "claude_executable", "message"),
    AGENT_START_CHECK_CASES.values(),
    ids=AGENT_START_CHECK_CASES.keys(),
)
def test_a_start_check_message_of_an_agent_node_refuses_the_run_and_keeps_the_ended_run_record(
    project: Path,
    home: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    access: list[str],
    build_mounts: MountsBuilder,
    claude_executable: str,
    message: str,
) -> None:
    sources = tmp_path / "sources"
    sources.mkdir()
    write_workflow(project, AGENT_WORKFLOW_NAME, {"defaults.access": access})
    queue_responses(project, build_outcome_response("done"))
    assert main(["run", AGENT_WORKFLOW_NAME, "input"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "plan: done\nEND · spent Ns\n"
    assert captured.err == ""
    record_bytes = read_run_state_and_run_records_bytes()
    spawns = read_spawn_argv(project)
    write_user_configuration(
        home,
        "podman_harnesses",
        {
            "mounts": build_mounts(sources, project / RUN_STATE_DIR),
            "harnesses.claude": claude_executable,
        },
    )
    assert main(["run", AGENT_WORKFLOW_NAME, "input"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == f"{AGENT_WORKFLOW_NAME}: node 'plan': {message.format(home=home)}\n"
    assert read_run_state_and_run_records_bytes() == record_bytes
    assert read_spawn_argv(project) == spawns


def test_a_harness_executable_whose_real_path_is_in_no_mount_refuses_the_run(
    project: Path,
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    harness_directory = Path(os.path.realpath(tmp_path)) / "harness"
    install_script(
        FIXTURES_DIR / "harness" / "fake_harness.sh", harness_directory / "install" / "claude"
    )
    (harness_directory / "bin").mkdir()
    (harness_directory / "bin" / "claude").symlink_to(harness_directory / "install" / "claude")
    claude_home = harness_directory / "claude-home"
    claude_home.mkdir()
    monkeypatch.setenv("PATH", f"{harness_directory / 'bin'}{os.pathsep}{os.environ['PATH']}")
    write_workflow(
        project, AGENT_WORKFLOW_NAME, {"defaults.access": ["claude-home", "link-directory"]}
    )
    write_user_configuration(
        home,
        "podman",
        {
            "mounts": {
                "claude-home": build_home_mount(claude_home, str(claude_home), "claude"),
                "link-directory": {"source": str(harness_directory / "bin"), "mode": "ro"},
            }
        },
    )
    assert main(["run", AGENT_WORKFLOW_NAME, "input"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        f"{AGENT_WORKFLOW_NAME}: node 'plan': harness claude executable "
        f"{harness_directory}/install/claude is in no mount\n"
    )
    assert not (project / "claude-calls.txt").exists()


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
    capsys: pytest.CaptureFixture[str],
    access: list[str],
    build_mounts: MountsBuilder,
    groups: dict[str, list[str]],
    message: str,
) -> None:
    sources = tmp_path / "sources"
    sources.mkdir()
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
    record_bytes = read_run_state_and_run_records_bytes()
    path_values = {
        "sources": sources,
        "run_record": project / RUN_STATE_DIR,
        "target": os.path.realpath(project),
    }
    write_user_configuration(
        home, "podman", {"mounts": build_mounts(sources, project / RUN_STATE_DIR), "groups": groups}
    )
    assert main(["resume"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == f"{WORKFLOW_NAME}: node 'check': {message.format(**path_values)}\n"
    assert read_run_state_and_run_records_bytes() == record_bytes
    assert not (sources / "missing").exists()


def test_a_missing_host_variable_refuses_the_resume_and_keeps_the_stopped_run(
    project: Path,
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("WG_MISSING", raising=False)
    write_workflow(
        project,
        WORKFLOW_NAME,
        {"nodes.check.command": MISSING_COMMAND, "nodes.check.access": ["token"]},
    )
    assert main(["run", WORKFLOW_NAME, "input"]) == 2
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: failure\nfailure at check · spent Ns\n"
    assert captured.err == (
        f"node 'check': spawn failure: [Errno 2] No such file or directory: '{MISSING_COMMAND}'\n"
    )
    record_bytes = read_run_state_and_run_records_bytes()
    write_user_configuration(
        home,
        "podman",
        {"variables": {"token": {"set": {"WG_TOKEN": {"source": "WG_MISSING"}}}}},
    )
    assert main(["resume"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == f"{WORKFLOW_NAME}: node 'check': host variable WG_MISSING is not set\n"
    assert read_run_state_and_run_records_bytes() == record_bytes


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
    assert not (project / RUN_STATE_DIR).exists()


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
    record_bytes = read_run_state_and_run_records_bytes()
    write_user_configuration(home, "podman")
    monkeypatch.setenv("PATH", str(empty_directory))
    assert main(["resume"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == 'sandboxing "podman" needs podman on PATH\n'
    assert read_run_state_and_run_records_bytes() == record_bytes

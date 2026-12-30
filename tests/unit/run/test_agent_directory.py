"""Unit tests of the agent directory of a Copilot agent node run, through run_workflow()."""

import shlex
from pathlib import Path

import pytest

from tests.util.git_repositories import init_repository
from tests.util.harness_output import (
    COPILOT_NO_OUTCOME_RESPONSE,
    OUTCOME_INSTRUCTION_TEXT,
    build_copilot_response,
    queue_responses,
)
from tests.util.paths import FIXTURES_DIR, RUN_STATE_DIR
from tests.util.podman import (
    READ_WRITE_DESTINATION,
    list_option_values,
    list_podman_run_calls,
    set_up_agent_container_mounts,
)
from tests.util.processes import install_logging_wrapper, install_script, read_masked_output
from tests.util.run_records import (
    find_event,
    read_directory_bytes,
    read_node_run_file,
    read_project_state,
)
from tests.util.workflow_files import write_and_load_workflow, write_user_configuration
from workgraph.harness.harness import NodeFailure
from workgraph.run import run_workflow
from workgraph.workflow import WorkflowDefinition

# The whole text of the agent file of the planner of the workflow rework.
AGENT_FILE_TEXT = (
    '---\nname: "planner"\ndescription: "planner"\n---\n'
    "You are the planner.\n\n"
    f"{OUTCOME_INSTRUCTION_TEXT}"
    '{"type": "object", "properties": {"outcome": {"enum": ["done", "rework"]}, '
    '"handoff": {"type": "string", "description": '
    '"Optional free text delivered to the next node of the workflow."}}, '
    '"required": ["outcome"]}\n'
)


def load_copilot_workflow_with_a_probe_mount(
    project: Path, home: Path, tmp_path: Path, tree_mount: dict[str, object] | None
) -> WorkflowDefinition:
    """Load the workflow rework, whose Copilot node runs a fake harness outside the tree.

    The fake harness and its queue are in the directory `probe` of tmp_path, which the containers
    mount read-write. The tree mount gives the mode of the mount of the run working tree, and None
    leaves that mount out.
    """
    init_repository(project)
    probe_directory = tmp_path / "probe"
    install_script(FIXTURES_DIR / "harness" / "fake_harness.sh", probe_directory / "copilot")
    mounts: dict[str, object] = dict(
        set_up_agent_container_mounts("copilot", tmp_path / "copilot-home")
    )
    del mounts["tree"]
    if tree_mount is not None:
        mounts["tree"] = {"source": "@tree", **tree_mount}
    mounts["probe"] = {
        "source": str(probe_directory),
        "destination": READ_WRITE_DESTINATION,
        "mode": "rw",
    }
    harness_script = f'cd {READ_WRITE_DESTINATION} && exec ./copilot "$@"'
    write_user_configuration(
        home,
        "podman_harnesses",
        {"harnesses": {"copilot": ["sh", "-c", harness_script, "sh"]}, "mounts": mounts},
    )
    return write_and_load_workflow(
        project, "rework", {"defaults.harness": "copilot", "defaults.access": list(mounts)}
    )


def list_agent_directory_mounts(podman_log: Path, node_run_name: str) -> list[str]:
    """Return the --mount values of the podman run call of the node run that name its agent directory."""
    [podman_run_arguments] = [
        arguments
        for arguments in list_podman_run_calls(podman_log)
        if f"workgraph.node-run={node_run_name}" in arguments
    ]
    return [
        value
        for value in list_option_values(podman_run_arguments, "--mount")
        if f"{node_run_name}.agent" in value
    ]


def queue_spawns_that_list_the_agent_directory(harness_working_directory: Path) -> None:
    """Queue a node run of one spawn, then a node run with a fallback and an outcome request.

    The second node run lists the files of its agent directory at each of these two spawns, and
    writes each list in the working directory of the fake harness.
    """
    list_files = 'find "$4" -type f'
    leave_a_file = 'touch "$4/left-file"'
    queue_responses(
        harness_working_directory,
        build_copilot_response("rework"),
        f"RUN{leave_a_file}\tEXIT1",
        f"RUN{list_files} > fallback-files.txt && {leave_a_file}\t{COPILOT_NO_OUTCOME_RESPONSE}",
        f"RUN{list_files} > outcome-request-files.txt\t{build_copilot_response('done')}",
    )


@pytest.mark.parametrize(
    "entry_type", ["symbolic-link", "regular-file", "directory-with-a-named-pipe"]
)
def test_workgraph_replaces_the_entry_at_the_path_of_the_agent_directory_before_a_copilot_spawn_in_a_container(  # noqa: E501
    project: Path,
    home: Path,
    tmp_path: Path,
    remove_project_containers: None,
    capsys: pytest.CaptureFixture[str],
    entry_type: str,
) -> None:
    host_directory = tmp_path / "host-directory"
    host_directory.mkdir()
    (host_directory / "host-file").write_text("host text")
    agent_directory = project / RUN_STATE_DIR / "plan#2.agent"
    agent_file = agent_directory / ".github" / "agents" / "planner.agent.md"
    create_entry_command = {
        "symbolic-link": f"ln -s {shlex.quote(str(host_directory))} '{agent_directory}'",
        "regular-file": f"echo entry > '{agent_directory}'",
        "directory-with-a-named-pipe": f"mkdir -p '{agent_file.parent}' && mkfifo '{agent_file}'",
    }[entry_type]
    workflow = load_copilot_workflow_with_a_probe_mount(project, home, tmp_path, {"mode": "rw"})
    queue_responses(
        tmp_path / "probe",
        f"RUN{create_entry_command}\t{build_copilot_response('rework')}",
        f'RUNtouch "$4/spawn-file"\t{build_copilot_response("done")}',
    )
    run_workflow("rework", workflow, "issue #9", Path())
    assert read_masked_output(capsys) == ("plan: rework\nplan: done\nEND · spent Ns\n", "")
    assert [read_node_run_file(f"plan#{number}", "stderr") for number in (1, 2)] == ["", ""]
    assert read_directory_bytes(host_directory) == {"host-file": b"host text"}
    assert not agent_directory.is_symlink()
    assert read_directory_bytes(agent_directory) == {
        ".github": None,
        ".github/agents": None,
        ".github/agents/planner.agent.md": AGENT_FILE_TEXT.encode(),
        "spawn-file": b"",
    }


def test_a_copilot_agent_directory_that_workgraph_cannot_remove_is_a_spawn_failure_and_starts_no_container(  # noqa: E501
    project: Path,
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    remove_project_containers: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    podman_log = install_logging_wrapper(tmp_path, monkeypatch, "podman")
    workflow = load_copilot_workflow_with_a_probe_mount(project, home, tmp_path, {"mode": "rw"})
    locked_directory = project / RUN_STATE_DIR / "plan#2.agent" / "locked"
    queue_responses(
        tmp_path / "probe",
        f"RUNmkdir -p '{locked_directory}/held' && chmod 500 '{locked_directory}'"
        f"\t{build_copilot_response('rework')}",
    )
    with pytest.raises(NodeFailure) as error_info:
        run_workflow("rework", workflow, "issue #9", Path())
    message = (
        f"node 'plan': spawn failure: [Errno 13] Permission denied: '{locked_directory / 'held'}'"
    )
    assert str(error_info.value) == message
    assert read_masked_output(capsys) == (
        "plan: rework\nplan: failure\nfailure at plan · spent Ns\n",
        "",
    )
    assert read_node_run_file("plan#1", "stderr") == ""
    assert find_event(project, "plan#2", "end")["failure"] == message
    assert read_project_state()["stopped"] == "failure"
    assert [
        label
        for arguments in list_podman_run_calls(podman_log)
        for label in list_option_values(arguments, "--label")
        if label.startswith("workgraph.node-run=")
    ] == ["workgraph.node-run=plan#1"]


def test_the_spawns_of_a_copilot_node_run_on_the_host_share_the_files_of_their_agent_directory(
    project: Path, fake_copilot: None, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(project, "rework", {"defaults.harness": "copilot"})
    queue_spawns_that_list_the_agent_directory(project)
    run_workflow("rework", workflow, "issue #9", Path())
    assert read_masked_output(capsys) == ("plan: rework\nplan: done\nEND · spent Ns\n", "")
    assert [
        read_node_run_file(node_run_name, "stderr")
        for node_run_name in ("plan#1", "plan#2.resume", "plan#2.no-outcome", "plan#2")
    ] == ["", "", "", ""]
    agent_directory = project / RUN_STATE_DIR / "plan#2.agent"
    agent_file = agent_directory / ".github" / "agents" / "planner.agent.md"
    for listing_name in ("fallback-files.txt", "outcome-request-files.txt"):
        assert sorted((project / listing_name).read_text().splitlines()) == [
            str(agent_file),
            str(agent_directory / "left-file"),
        ]


@pytest.mark.parametrize(
    ("tree_mount", "written_directory_names", "refused_write_count"),
    [
        pytest.param({"mode": "ro"}, ["agent directory"], 4, id="ro"),
        pytest.param(
            {"mode": "rw", "readonly": [".workgraph"]},
            ["agent directory", "target directory"],
            3,
            id="rw-with-a-read-only-workgraph-directory",
        ),
        pytest.param(
            {"mode": "rw"},
            [
                "agent directory",
                "target directory",
                ".workgraph",
                "run state directory",
                "agent directory of another node run",
            ],
            0,
            id="rw",
        ),
    ],
)
def test_a_copilot_node_run_in_a_container_writes_its_agent_directory_and_every_other_path_in_the_mode_of_its_mount(  # noqa: E501
    project: Path,
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    remove_project_containers: None,
    capsys: pytest.CaptureFixture[str],
    tree_mount: dict[str, object],
    written_directory_names: list[str],
    refused_write_count: int,
) -> None:
    podman_log = install_logging_wrapper(tmp_path, monkeypatch, "podman")
    workflow = load_copilot_workflow_with_a_probe_mount(project, home, tmp_path, tree_mount)
    agent_directory = project / RUN_STATE_DIR / "plan#2.agent"
    directories = {
        "agent directory": agent_directory,
        "target directory": project,
        ".workgraph": project / ".workgraph",
        "run state directory": project / RUN_STATE_DIR,
        "agent directory of another node run": project / RUN_STATE_DIR / "plan#1.agent",
    }
    written_files = " ".join(
        shlex.quote(str(directory / "spawn-file")) for directory in directories.values()
    )
    queue_responses(
        tmp_path / "probe",
        build_copilot_response("rework"),
        f"RUNtouch {written_files}\t{build_copilot_response('done')}",
    )
    run_workflow("rework", workflow, "issue #9", Path())
    assert read_masked_output(capsys) == ("plan: rework\nplan: done\nEND · spent Ns\n", "")
    assert read_node_run_file("plan#1", "stderr") == ""
    assert [
        name for name, directory in directories.items() if (directory / "spawn-file").exists()
    ] == written_directory_names
    refused_writes = read_node_run_file("plan#2", "stderr").splitlines()
    assert len(refused_writes) == refused_write_count
    assert all(line.endswith("Read-only file system") for line in refused_writes)
    assert list_agent_directory_mounts(podman_log, "plan#2") == [
        f"type=bind,source={agent_directory},destination={agent_directory}"
    ]


def test_a_copilot_node_run_in_a_container_without_a_mount_of_the_run_working_tree_reads_its_agent_file_and_writes_its_agent_directory(  # noqa: E501
    project: Path,
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    remove_project_containers: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    podman_log = install_logging_wrapper(tmp_path, monkeypatch, "podman")
    workflow = load_copilot_workflow_with_a_probe_mount(project, home, tmp_path, None)
    queue_responses(
        tmp_path / "probe",
        'RUNcp "$4/.github/agents/planner.agent.md" agent-file.md && touch "$4/spawn-file"'
        f"\t{build_copilot_response('done')}",
    )
    run_workflow("rework", workflow, "issue #9", Path())
    assert read_masked_output(capsys) == ("plan: done\nEND · spent Ns\n", "")
    assert read_node_run_file("plan#1", "stderr") == ""
    assert (tmp_path / "probe" / "agent-file.md").read_text() == AGENT_FILE_TEXT
    agent_directory = project / RUN_STATE_DIR / "plan#1.agent"
    assert (agent_directory / "spawn-file").is_file()
    assert list_agent_directory_mounts(podman_log, "plan#1") == [
        f"type=bind,source={agent_directory},destination={agent_directory}"
    ]


@pytest.mark.parametrize(
    "linked_path", [".github", ".github/agents", ".github/agents/planner.agent.md"]
)
def test_an_outcome_request_in_a_container_changes_no_target_of_a_symbolic_link_in_the_agent_directory(  # noqa: E501
    project: Path,
    home: Path,
    tmp_path: Path,
    remove_project_containers: None,
    capsys: pytest.CaptureFixture[str],
    linked_path: str,
) -> None:
    host_directory = tmp_path / "host-directory"
    (host_directory / ".github" / "agents").mkdir(parents=True)
    (host_directory / ".github" / "agents" / "planner.agent.md").write_text("host text")
    host_path = shlex.quote(str(host_directory / linked_path))
    workflow = load_copilot_workflow_with_a_probe_mount(project, home, tmp_path, {"mode": "rw"})
    queue_responses(
        tmp_path / "probe",
        f'RUNrm -r "$4/{linked_path}" && ln -s {host_path} "$4/{linked_path}"'
        f"\t{COPILOT_NO_OUTCOME_RESPONSE}",
        'RUNcp "$4/.github/agents/planner.agent.md" agent-file.md'
        f"\t{build_copilot_response('done')}",
    )
    run_workflow("rework", workflow, "issue #9", Path())
    assert read_masked_output(capsys) == ("plan: done\nEND · spent Ns\n", "")
    assert [
        read_node_run_file(node_run_name, "stderr")
        for node_run_name in ("plan#1.no-outcome", "plan#1")
    ] == ["", ""]
    assert read_directory_bytes(host_directory) == {
        ".github": None,
        ".github/agents": None,
        ".github/agents/planner.agent.md": b"host text",
    }
    assert (tmp_path / "probe" / "agent-file.md").read_text() == AGENT_FILE_TEXT


def test_the_fallback_and_the_outcome_request_in_a_container_find_only_the_agent_file_in_the_agent_directory(  # noqa: E501
    project: Path,
    home: Path,
    tmp_path: Path,
    remove_project_containers: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    workflow = load_copilot_workflow_with_a_probe_mount(project, home, tmp_path, {"mode": "rw"})
    queue_spawns_that_list_the_agent_directory(tmp_path / "probe")
    run_workflow("rework", workflow, "issue #9", Path())
    assert read_masked_output(capsys) == ("plan: rework\nplan: done\nEND · spent Ns\n", "")
    assert [
        read_node_run_file(node_run_name, "stderr")
        for node_run_name in ("plan#1", "plan#2.resume", "plan#2.no-outcome", "plan#2")
    ] == ["", "", "", ""]
    agent_file = (
        project / RUN_STATE_DIR / "plan#2.agent" / ".github" / "agents" / "planner.agent.md"
    )
    for listing_name in ("fallback-files.txt", "outcome-request-files.txt"):
        assert (tmp_path / "probe" / listing_name).read_text() == f"{agent_file}\n"

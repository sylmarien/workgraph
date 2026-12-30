"""Unit tests of the spawn of nodes, the run record, and cancellation, through run_workflow()."""

import contextlib
import errno
import io
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import pytest

from tests.util.git_repositories import add_origin, init_repository, read_repository_head
from tests.util.harness_output import (
    FALLBACK_RESPONSES,
    HARNESS_DONE_RESPONSES,
    build_amp_response,
    build_antigravity_response,
    build_codex_response,
    build_copilot_error_response,
    build_copilot_response,
    build_outcome_response,
    build_pi_message_end,
    build_pi_response,
    find_flag_value,
    queue_agent_responses,
    queue_responses,
    queue_usage_responses,
    read_spawn_argv,
    read_spawn_prompts,
)
from tests.util.journal_events import write_previous_run
from tests.util.paths import FIXTURES_DIR, RUN_STATE_DIR
from tests.util.podman import (
    AGENT_CONTAINER_ACCESS,
    READ_WRITE_DESTINATION,
    VARIABLE_ENTRY_WITH_A_LITERAL_AND_A_RENAMED_HOST_VARIABLE,
    build_podman_only_path,
    find_logged_hooks_directory,
    list_memfd_descriptors,
    list_option_values,
    list_podman_run_calls,
    list_run_containers,
    set_up_agent_container_mounts,
    start_labelled_container,
)
from tests.util.processes import (
    install_logging_wrapper,
    install_script,
    mask_durations,
    poll_until,
    read_masked_output,
    send_signal_when_every_file_exists,
    wait_until_process_group_ends,
)
from tests.util.run_records import (
    ANY_SPENT_SECONDS,
    COMMAND_END_FIELDS,
    build_stop_event,
    find_event,
    find_event_index,
    find_run_record,
    list_run_records,
    read_directory_bytes,
    read_journal_events,
    read_node_run_file,
    read_project_journal_events,
    read_project_state,
    read_run_state_and_run_records_bytes,
)
from tests.util.workflow_files import (
    PASS_AND_FAIL_OUTCOME_ENTRIES,
    PLANNER_DEFINITION,
    remove_agent,
    write_agent,
    write_and_load_workflow,
    write_rework_project,
    write_script,
    write_sleeping_fan_out_project,
    write_user_configuration,
    write_workflow,
)
from workgraph.harness.harness import NodeFailure
from workgraph.run import (
    BudgetStop,
    Park,
    RecordError,
    StoppedRunExists,
    is_run_lock_held,
    read_journal,
    read_state,
    run_workflow,
)
from workgraph.workflow import WorkflowDefinition, load_workflow

AGENT_START_FIELDS = {"kind": "agent", "harness": "claude"}
HEAD_PATTERN = re.compile("[0-9a-f]{40}")
LOOP_STDOUT = "check: fail\ncheck: pass\nEND · spent Ns\n"
LOOP_RUN_RECORD_FILES = [
    "check#1.stderr",
    "check#1.stdout",
    "check#2.stderr",
    "check#2.stdout",
    "journal.jsonl",
    "workflow.toml",
]
SPAWN_FAILURE_MESSAGE = (
    "node 'check': spawn failure: [Errno 2] No such file or directory: 'workgraph-no-such-cmd'"
)
SOFT_LIMIT_MESSAGE = "node 'wait': budget.time_soft of 0.1 s reached"
COST_LIMIT_MESSAGE = "node 'plan': budget.cost of 1 USD reached"
FIXIT_FAILURE_MESSAGE = (
    "node 'check': spawn failure: [Errno 2] No such file or directory: './fixit'"
)
NO_OUTCOME_MESSAGE = "node 'plan': agent reported no outcome from ['done']"
STOPPED_STATES = [
    pytest.param("gated", "approve", "gate", id="gate"),
    pytest.param("broken", "check", "failure", id="failure"),
    pytest.param("minimal", "check", "interrupted", id="interrupted"),
]
SPAWN_WITH_A_SLEEPING_CHILD_COMMAND = (
    "sh -c 'echo $$ > spawn.pid; sleep 60 & kill -INT $PPID; wait'"
)
START_DELAY_SECONDS = 0.5
RECORD_SCRIPT_TEXT = (FIXTURES_DIR / "scripts" / "record_script_run.py").read_text()
RECORD_WAIT_LIMIT_SHELL_COMMAND = (
    'printf %s "${COPILOT_TASK_WAIT_TIMEOUT_SECONDS-unset}" > wait-limit.txt'
)
RECORD_AUTO_UPDATE_SHELL_COMMAND = (
    'printf %s "${AGY_CLI_DISABLE_AUTO_UPDATE-unset}" > auto-update.txt'
)
# A shell script that fails on its first run and records its argv and stdin in script-run.txt on
# its second run.
CHECK_SHELL_SCRIPT_TEXT = """#!/bin/sh
if [ ! -f flag ]; then
    touch flag
    exit 1
fi
{
    echo "$0"
    echo "$#"
    if read -r input_line; then
        echo "stdin: $input_line"
    else
        echo "stdin: end of file"
    fi
} > script-run.txt
"""


def set_up_script_loop(
    project: Path, script_name: str = "record.py", script_text: str = RECORD_SCRIPT_TEXT
) -> Path:
    """Write the loop workflow with a script node that fails on its first run; return the script."""
    write_workflow(
        project,
        "loop",
        {
            "nodes.check": {
                "script": script_name,
                "outcomes": PASS_AND_FAIL_OUTCOME_ENTRIES,
                "transitions": {"pass": "END", "fail": "check"},
            }
        },
    )
    write_script(project, script_name, script_text)
    return project / ".workgraph" / "scripts" / script_name


def read_script_run(directory: Path) -> dict[str, Any]:
    """Return what the script recorded in the directory."""
    return json.loads((directory / "script-run.json").read_text())  # type: ignore[no-any-return]


def list_file_names(directory: Path) -> list[str]:
    """Return the sorted names of the entries of the directory."""
    return sorted(path.name for path in directory.iterdir())


def read_fifo_when_process_group_ends(pid_file: Path, fifo_path: Path) -> None:
    """Start a thread that reads the FIFO to its end once the process group of the PID file ends."""

    def read_fifo() -> None:
        while not pid_file.exists():
            time.sleep(0.01)
        wait_until_process_group_ends(int(pid_file.read_text()))
        fifo_path.read_bytes()

    threading.Thread(target=read_fifo, daemon=True).start()


def run_after_each_sh_process_start(
    monkeypatch: pytest.MonkeyPatch, action: Callable[[int], None]
) -> None:
    """Call the action with the PID of each `sh` subprocess, in the thread that starts it."""

    class PopenWithActionAfterStart(subprocess.Popen[bytes]):
        def __init__(self, argv: list[str], *arguments: Any, **keyword_arguments: Any) -> None:
            super().__init__(argv, *arguments, **keyword_arguments)
            if argv[0] == "sh":
                action(self.pid)

    monkeypatch.setattr(subprocess, "Popen", PopenWithActionAfterStart)


def delay_the_end_of_popen(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the start of each `sh` subprocess last START_DELAY_SECONDS longer than its fork."""
    run_after_each_sh_process_start(monkeypatch, lambda pid: time.sleep(START_DELAY_SECONDS))


def signal_the_thread_that_starts_each_sh_process(
    monkeypatch: pytest.MonkeyPatch,
    signal_number: signal.Signals,
    pid_file: Path,
    ended_node_run_name: str | None = None,
) -> None:
    """Send the signal to each thread that starts an `sh` subprocess, after the start.

    Before the signal, write the PID of the subprocess to pid_file. With ended_node_run_name, a new
    thread waits for the end event of that node run and sends the signal.
    """

    def has_node_run_ended() -> bool:
        return any(
            event["node"] == ended_node_run_name
            for event in read_project_journal_events(Path(), "end")
        )

    def signal_thread(thread_id: int) -> None:
        if ended_node_run_name is not None:
            poll_until(has_node_run_ended)
        signal.pthread_kill(thread_id, signal_number)

    def write_pid_and_signal_thread(pid: int) -> None:
        pid_file.write_text(str(pid))
        thread_id = threading.get_ident()
        if ended_node_run_name is None:
            signal_thread(thread_id)
        else:
            threading.Thread(target=signal_thread, args=(thread_id,), daemon=True).start()

    run_after_each_sh_process_start(monkeypatch, write_pid_and_signal_thread)


def delay_the_close_of_the_stdout_file(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the close of each `.stdout` file that Path.open opens for writing last START_DELAY_SECONDS."""
    open_file = io.open

    class FileWithDelayedClose(io.TextIOWrapper):
        def close(self) -> None:
            was_open = not self.closed
            super().close()
            if was_open:
                time.sleep(START_DELAY_SECONDS)

    def open_file_with_delayed_close(
        file: Path, mode: str = "r", *arguments: Any, **keyword_arguments: Any
    ) -> Any:
        opened_file = open_file(file, mode, *arguments, **keyword_arguments)
        if mode != "w" or not str(file).endswith(".stdout"):
            return opened_file
        text_file = cast(io.TextIOWrapper, opened_file)
        buffer = text_file.detach()
        return FileWithDelayedClose(buffer, encoding=text_file.encoding, errors=text_file.errors)

    monkeypatch.setattr(io, "open", open_file_with_delayed_close)


def interrupt_the_start_of_a_thread(
    monkeypatch: pytest.MonkeyPatch, interrupted_start: int
) -> list[threading.Thread]:
    """Raise SIGINT at the end of one thread start, and return the list that receives each started thread."""
    start_thread = threading.Thread.start
    started_threads: list[threading.Thread] = []

    def start_thread_and_interrupt_one_start(thread: threading.Thread) -> None:
        start_thread(thread)
        started_threads.append(thread)
        if len(started_threads) == interrupted_start:
            signal.raise_signal(signal.SIGINT)

    monkeypatch.setattr(threading.Thread, "start", start_thread_and_interrupt_one_start)
    return started_threads


@pytest.fixture
def default_sigterm_handler() -> None:
    """Make a real SIGTERM raise KeyboardInterrupt during the test."""
    signal.signal(signal.SIGTERM, signal.default_int_handler)


def load_command_workflow(project: Path, command: str, access: list[str]) -> WorkflowDefinition:
    """Write and load the workflow whose one command node `check` has the command and the access."""
    return write_and_load_workflow(
        project,
        "command_with_access",
        {"nodes.check.command": command, "nodes.check.access": access},
    )


def assert_run_ends_with_spawn_failure(
    workflow: WorkflowDefinition, capsys: pytest.CaptureFixture[str], message: str
) -> None:
    """Run the workflow of load_command_workflow and assert that `check` ends with the spawn failure."""
    with pytest.raises(NodeFailure) as error_info:
        run_workflow("command_with_access", workflow, "input", Path())
    assert str(error_info.value) == message
    assert read_masked_output(capsys) == ("check: failure\nfailure at check · spent Ns\n", "")
    assert find_event(Path(), "check#1", "end")["failure"] == message
    assert read_project_state()["stopped"] == "failure"


def test_run_names_the_run_record_folder_with_the_utc_start_time_the_workflow_and_four_hex_characters(  # noqa: E501
    project: Path, home: Path, frozen_clock: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "loop")
    workflow = load_workflow("loop", Path())
    run_workflow("loop", workflow, "input", Path())
    assert read_masked_output(capsys) == (LOOP_STDOUT, "")
    [run_record] = list_run_records()
    assert run_record.parent == home / ".workgraph" / "run-records" / "default"
    assert re.fullmatch(r"20260831T100200Z-loop-[0-9a-f]{4}", run_record.name)
    assert read_project_state()["run_record"] == str(run_record)


def test_a_workflow_name_with_a_slash_names_its_run_record_folder_with_an_underscore(
    project: Path, home: Path, frozen_clock: None, capsys: pytest.CaptureFixture[str]
) -> None:
    (project / ".workgraph" / "workflows" / "sub").mkdir(parents=True)
    write_workflow(project, "loop", workflow_name="sub/flow")
    workflow = load_workflow("sub/flow", Path())
    run_workflow("sub/flow", workflow, "input", Path())
    assert read_masked_output(capsys) == (LOOP_STDOUT, "")
    [run_record] = list_run_records()
    assert run_record.parent == home / ".workgraph" / "run-records" / "default"
    assert re.fullmatch(r"20260831T100200Z-sub_flow-[0-9a-f]{4}", run_record.name)
    state = read_project_state()
    assert (state["workflow"], state["run_record"]) == ("sub/flow", str(run_record))
    assert read_journal_events()[0] == {
        "event": "run",
        "workflow": "sub/flow",
        "input": "input",
        "start": "check",
        "directory": str(project),
    }


def test_a_run_in_a_clone_records_the_repository_name_in_its_run_record_folder_and_run_event(
    project: Path, home: Path, frozen_clock: None, capsys: pytest.CaptureFixture[str]
) -> None:
    init_repository(project)
    add_origin(project, "https://example.com/owner/workgraph.git")
    write_workflow(project, "loop")
    workflow = load_workflow("loop", Path())
    run_workflow("loop", workflow, "input", Path())
    assert read_masked_output(capsys) == (LOOP_STDOUT, "")
    run_records_directory = home / ".workgraph" / "run-records"
    [run_record] = list_run_records()
    assert run_record.parent == run_records_directory / "workgraph"
    assert re.fullmatch(r"20260831T100200Z-loop-[0-9a-f]{4}", run_record.name)
    assert not (run_records_directory / "default").exists()
    assert read_project_state()["run_record"] == str(run_record)
    assert read_journal_events()[0] == {
        "event": "run",
        "workflow": "loop",
        "input": "input",
        "start": "check",
        "directory": str(project),
        "repository": "workgraph",
    }


def test_the_run_event_carries_the_normalized_directory_and_resolves_no_symbolic_link(
    project: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    target_directory = tmp_path / "target"
    target_directory.mkdir()
    write_workflow(target_directory, "loop")
    (project / "link").symlink_to(target_directory)
    workflow = load_workflow("loop", Path("link/."))
    run_workflow("loop", workflow, "input", Path("link/."))
    assert read_masked_output(capsys) == (LOOP_STDOUT, "")
    assert read_journal_events(target_directory)[0] == {
        "event": "run",
        "workflow": "loop",
        "input": "input",
        "start": "check",
        "directory": f"{os.getcwd()}/link",
    }


@pytest.mark.parametrize(("workflow_name", "node_name", "stop_reason"), STOPPED_STATES)
def test_run_refuses_a_stopped_state_and_creates_no_run_record(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    workflow_name: str,
    node_name: str,
    stop_reason: str,
) -> None:
    write_previous_run(project, workflow_name, node_name, stop_reason)
    write_workflow(project, "loop")
    workflow = load_workflow("loop", Path())
    record_bytes = read_run_state_and_run_records_bytes()
    with pytest.raises(StoppedRunExists) as error_info:
        run_workflow("loop", workflow, "input", Path())
    assert str(error_info.value) == (
        f"a run is stopped at {node_name}; resume it, or pass --discard to start a new run"
    )
    assert capsys.readouterr() == ("", "")
    assert read_run_state_and_run_records_bytes() == record_bytes


def test_run_refuses_a_malformed_state_and_creates_no_run_record(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    RUN_STATE_DIR.mkdir(parents=True)
    (RUN_STATE_DIR / "state.json").write_text("")
    write_workflow(project, "loop")
    workflow = load_workflow("loop", Path())
    run_state_bytes = read_directory_bytes(RUN_STATE_DIR)
    with pytest.raises(RecordError) as error_info:
        run_workflow("loop", workflow, "input", Path())
    assert str(error_info.value) == (
        "malformed run state at .workgraph/run-state/state.json:"
        " Expecting value: line 1 column 1 (char 0)"
    )
    assert capsys.readouterr() == ("", "")
    assert list_run_records() == []
    assert read_directory_bytes(RUN_STATE_DIR) == run_state_bytes


@pytest.mark.parametrize(("workflow_name", "node_name", "stop_reason"), STOPPED_STATES)
def test_run_discard_creates_a_second_run_record_and_keeps_the_first(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    workflow_name: str,
    node_name: str,
    stop_reason: str,
) -> None:
    first_run_record = write_previous_run(project, workflow_name, node_name, stop_reason)
    write_workflow(project, "loop")
    workflow = load_workflow("loop", Path())
    first_run_record_bytes = read_directory_bytes(first_run_record)
    run_workflow("loop", workflow, "input", Path(), discard_stopped_run=True)
    assert read_masked_output(capsys) == (LOOP_STDOUT, "")
    run_records = list_run_records()
    assert first_run_record in run_records
    [second_run_record] = [record for record in run_records if record != first_run_record]
    assert read_directory_bytes(first_run_record) == first_run_record_bytes
    state = read_project_state()
    assert (state["workflow"], state["node"], state["run_record"]) == (
        "loop",
        "END",
        str(second_run_record),
    )
    assert list_file_names(second_run_record) == LOOP_RUN_RECORD_FILES
    assert read_journal_events()[0] == {
        "event": "run",
        "workflow": "loop",
        "input": "input",
        "start": "check",
        "directory": str(project),
    }
    assert list_file_names(RUN_STATE_DIR) == ["check#2.handoff", "state.json"]


def test_run_discard_wipes_a_malformed_state_and_starts_the_run(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    RUN_STATE_DIR.mkdir(parents=True)
    (RUN_STATE_DIR / "state.json").write_text("")
    write_workflow(project, "loop")
    workflow = load_workflow("loop", Path())
    run_workflow("loop", workflow, "input", Path(), discard_stopped_run=True)
    assert read_masked_output(capsys) == (LOOP_STDOUT, "")
    [run_record] = list_run_records()
    assert read_project_state()["run_record"] == str(run_record)
    assert list_file_names(run_record) == LOOP_RUN_RECORD_FILES
    assert read_journal_events()[0] == {
        "event": "run",
        "workflow": "loop",
        "input": "input",
        "start": "check",
        "directory": str(project),
    }
    assert list_file_names(RUN_STATE_DIR) == ["check#2.handoff", "state.json"]


def test_a_second_run_creates_a_second_run_record_and_keeps_the_first(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    first_run_record = write_previous_run(project, "minimal", "END")
    write_workflow(project, "loop")
    workflow = load_workflow("loop", Path())
    first_run_record_bytes = read_directory_bytes(first_run_record)
    run_workflow("loop", workflow, "second", Path())
    assert read_masked_output(capsys) == (LOOP_STDOUT, "")
    run_records = list_run_records()
    assert first_run_record in run_records
    [second_run_record] = [record for record in run_records if record != first_run_record]
    assert read_directory_bytes(first_run_record) == first_run_record_bytes
    assert read_project_state()["workflow"] == "loop"
    assert read_journal_events()[0] == {
        "event": "run",
        "workflow": "loop",
        "input": "second",
        "start": "check",
        "directory": str(project),
    }


def test_a_run_wipes_the_codex_schema_file_of_a_run_that_reached_end(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_previous_run(project, "minimal", "END")
    schema_file = RUN_STATE_DIR / "plan#1.schema.json"
    schema_file.write_text("{}")
    write_workflow(project, "minimal")
    workflow = load_workflow("minimal", Path())
    run_workflow("minimal", workflow, "input", Path())
    assert read_masked_output(capsys) == ("check: pass\nEND · spent Ns\n", "")
    assert not schema_file.exists()


def test_a_run_wipes_a_directory_of_the_run_state_directory_that_lacks_the_owner_write_bit(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_previous_run(project, "minimal", "END")
    (RUN_STATE_DIR / "plan#1.agent" / "skills").mkdir(parents=True)
    (RUN_STATE_DIR / "plan#1.agent").chmod(0o500)
    write_workflow(project, "minimal")
    workflow = load_workflow("minimal", Path())
    run_workflow("minimal", workflow, "input", Path())
    assert read_masked_output(capsys) == ("check: pass\nEND · spent Ns\n", "")
    assert list_file_names(RUN_STATE_DIR) == ["state.json"]


def test_run_refuses_a_run_records_directory_below_a_regular_file(
    project: Path,
    home: Path,
    tmp_path: Path,
    frozen_clock: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_previous_run(project, "loop", "END")
    write_workflow(project, "loop")
    regular_file = tmp_path / "file"
    regular_file.write_text("")
    run_records_directory = regular_file / "records"
    write_user_configuration(
        home, "every_key", {"run_records_directory": str(run_records_directory)}
    )
    workflow = load_workflow("loop", Path())
    run_state_bytes = read_directory_bytes(RUN_STATE_DIR)
    with pytest.raises(RecordError) as error_info:
        run_workflow("loop", workflow, "input", Path())
    run_record_prefix = f"{run_records_directory}/default/20260831T100200Z-loop-"
    assert re.fullmatch(
        f"cannot create the run record {re.escape(run_record_prefix)}[0-9a-f]{{4}}: "
        "Not a directory",
        str(error_info.value),
    )
    assert capsys.readouterr() == ("", "")
    assert read_directory_bytes(RUN_STATE_DIR) == run_state_bytes


def test_run_refuses_an_existing_run_record_folder(
    project: Path,
    home: Path,
    frozen_clock: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr("secrets.token_hex", lambda nbytes: "abcd")
    write_workflow(project, "loop")
    existing_folder = home / ".workgraph" / "run-records" / "default" / "20260831T100200Z-loop-abcd"
    existing_folder.mkdir(parents=True)
    workflow = load_workflow("loop", Path())
    with pytest.raises(RecordError) as error_info:
        run_workflow("loop", workflow, "input", Path())
    assert str(error_info.value) == f"cannot create the run record {existing_folder}: File exists"
    assert capsys.readouterr() == ("", "")
    assert list(existing_folder.iterdir()) == []
    assert list_run_records() == [existing_folder]
    assert not RUN_STATE_DIR.exists()


def test_run_leaves_a_directory_named_run_of_the_target_directory_unchanged(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    old_state_file = project / ".workgraph" / "run" / "state.json"
    old_journal_file = project / ".workgraph" / "run" / "journal.jsonl"
    old_state_file.parent.mkdir(parents=True)
    old_state_bytes = json.dumps(
        {"workflow": "loop", "node": "check", "run_record": str(project / "old-record")}
    ).encode()
    old_journal_bytes = (
        b'{"event": "run", "workflow": "loop", "input": "old", "start": "check"}\n'
        b'{"event": "start", "node": "check#1", "kind": "command", "handoff": null}\n'
    )
    old_state_file.write_bytes(old_state_bytes)
    old_journal_file.write_bytes(old_journal_bytes)
    write_workflow(project, "loop")
    workflow = load_workflow("loop", Path())
    run_workflow("loop", workflow, "input", Path())
    assert read_masked_output(capsys) == (LOOP_STDOUT, "")
    assert old_state_file.read_bytes() == old_state_bytes
    assert old_journal_file.read_bytes() == old_journal_bytes


def test_run_journals_every_node_run_and_the_stop(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "loop")
    workflow = load_workflow("loop", Path())
    run_workflow("loop", workflow, "issue #5", Path())
    assert read_masked_output(capsys) == (LOOP_STDOUT, "")
    [run_record] = list_run_records()
    handoff_text = (
        "sh -c 'test -f flag || { touch flag; exit 1; }'\n"
        "exit 1 -> fail\n"
        f"{run_record / 'check#1.stdout'}\n"
        f"{run_record / 'check#1.stderr'}"
    )
    assert read_journal_events() == [
        {
            "event": "run",
            "workflow": "loop",
            "input": "issue #5",
            "start": "check",
            "directory": str(project),
        },
        {"event": "start", "node": "check#1", "kind": "command", "handoff": None},
        {
            "event": "end",
            "node": "check#1",
            "outcome": "fail",
            "tone": "failure",
            "target": "check",
            **{**COMMAND_END_FIELDS, "handoff": handoff_text},
        },
        {
            "event": "start",
            "node": "check#2",
            "kind": "command",
            "handoff": {"source": "check", "text": handoff_text},
        },
        {
            "event": "end",
            "node": "check#2",
            "outcome": "pass",
            "tone": "success",
            "target": "END",
            **COMMAND_END_FIELDS,
        },
        build_stop_event("end", "check"),
    ]
    assert read_project_state()["node_runs"] == {"check": 2}


def test_the_end_event_of_an_agent_node_run_carries_the_tone_of_its_outcome_entry(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(project, "toned")
    queue_responses(project, build_outcome_response("stale"), build_outcome_response("done"))
    run_workflow("toned", workflow, "issue #9", Path())
    assert read_masked_output(capsys) == (
        "implement: stale\nimplement: done\nEND · spent Ns\n",
        "",
    )
    assert [
        (event["node"], event["outcome"], event["tone"])
        for event in read_journal_events()
        if event["event"] == "end"
    ] == [("implement#1", "stale", "attention"), ("implement#2", "done", "neutral")]


def test_an_agent_node_run_receives_the_outcome_names_of_its_outcome_entries_and_no_tone(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = write_and_load_workflow(project, "toned")
    queue_responses(project, build_outcome_response("done"))
    run_workflow("toned", workflow, "issue #9", Path())
    assert read_masked_output(capsys) == ("implement: done\nEND · spent Ns\n", "")
    [spawn_argv] = read_spawn_argv(project)
    assert json.loads(find_flag_value(spawn_argv, "--json-schema")) == {
        "type": "object",
        "properties": {
            "outcome": {"enum": ["done", "blocked", "stale", "skip"]},
            "handoff": {
                "type": "string",
                "description": "Optional free text delivered to the next node of the workflow.",
            },
        },
        "required": ["outcome"],
    }
    assert read_spawn_prompts(project) == ["issue #9"]


@pytest.mark.parametrize(
    (
        "workflow_name",
        "overrides",
        "expectation",
        "expected_message",
        "expected_output",
        "expected_stop_event",
    ),
    [
        pytest.param(
            "loop",
            None,
            contextlib.nullcontext(),
            None,
            LOOP_STDOUT,
            build_stop_event("end", "check"),
            id="end",
        ),
        pytest.param(
            "gated",
            None,
            pytest.raises(Park),
            "",
            "check: pass\napprove: parked\nparked at approve: Ship it? · spent Ns\n"
            "decisions: accept, reject (--feedback)\n"
            "No review material.\n",
            build_stop_event("gate", "approve", question="Ship it?"),
            id="gate",
        ),
        pytest.param(
            "broken",
            None,
            pytest.raises(NodeFailure),
            SPAWN_FAILURE_MESSAGE,
            "check: failure\nfailure at check · spent Ns\n",
            build_stop_event("failure", "check", message=SPAWN_FAILURE_MESSAGE),
            id="failure",
        ),
        pytest.param(
            "soft",
            None,
            pytest.raises(BudgetStop),
            SOFT_LIMIT_MESSAGE,
            "wait: pass\nwait: budget\nbudget at wait · spent Ns\n",
            build_stop_event("budget", "wait", message=SOFT_LIMIT_MESSAGE),
            id="soft-time",
        ),
        pytest.param(
            "cost",
            None,
            pytest.raises(BudgetStop),
            COST_LIMIT_MESSAGE,
            "plan: done\nbuild: budget\nbudget at build · spent Ns · $1.50\n",
            build_stop_event("budget", "build", 1.5, message=COST_LIMIT_MESSAGE),
            id="cost",
        ),
    ],
)
def test_a_stop_event_carries_the_spent_amounts_and_the_message_the_run_state_holds(
    project: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    workflow_name: str,
    overrides: dict[str, object] | None,
    expectation: contextlib.AbstractContextManager[pytest.ExceptionInfo[BaseException] | None],
    expected_message: str | None,
    expected_output: str,
    expected_stop_event: dict[str, object],
) -> None:
    write_workflow(project, workflow_name, overrides)
    if workflow_name == "cost":
        queue_responses(
            project, build_outcome_response("done", None, 1.5), build_outcome_response("done")
        )
    workflow = load_workflow(workflow_name, Path())
    with expectation as error_info:
        run_workflow(workflow_name, workflow, "input", Path())
    assert (None if error_info is None else str(error_info.value)) == expected_message
    assert read_masked_output(capsys) == (expected_output, "")
    stop_event = read_journal_events()[-1]
    assert stop_event == expected_stop_event
    state = read_project_state()
    assert (stop_event["spent_time"], stop_event["spent_cost"]) == (
        state["spent_time"],
        state["spent_cost"],
    )
    assert stop_event.get("message") == state.get("reason")
    assert state.get("stopped") == (None if stop_event["reason"] == "end" else stop_event["reason"])


def test_a_run_leaves_its_journal_output_prompt_and_workflow_copy_in_the_run_record(
    project: Path, home: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project,
        "agent_then_command",
        {"nodes.snapshot.command": "sh -c 'echo out; echo err >&2'"},
    )
    agent_response = build_outcome_response("done")
    queue_responses(project, f"{agent_response}\tSTDERRwarning")
    workflow = load_workflow("agent_then_command", Path())
    run_workflow("agent_then_command", workflow, "issue #9", Path())
    output = capsys.readouterr()
    assert (mask_durations(output.out), output.err) == (
        "review: done\nsnapshot: pass\nEND · spent Ns\n",
        "",
    )
    [run_record] = (home / ".workgraph" / "run-records" / "default").iterdir()
    assert list_run_records() == [run_record]
    assert read_project_state()["run_record"] == str(run_record)
    assert list_file_names(run_record) == [
        "journal.jsonl",
        "review#1.prompt",
        "review#1.stderr",
        "review#1.stdout",
        "snapshot#1.stderr",
        "snapshot#1.stdout",
        "workflow.toml",
    ]
    journal_lines = (run_record / "journal.jsonl").read_text().splitlines()
    assert [(event["event"], event.get("node")) for event in map(json.loads, journal_lines)] == [
        ("run", None),
        ("start", "review#1"),
        ("end", "review#1"),
        ("start", "snapshot#1"),
        ("end", "snapshot#1"),
        ("stop", "snapshot"),
    ]
    assert (run_record / "review#1.stdout").read_text() == agent_response + "\n"
    assert (run_record / "review#1.stderr").read_text() == "warning\n"
    assert read_spawn_prompts(project) == [(run_record / "review#1.prompt").read_text()]
    assert (run_record / "snapshot#1.stdout").read_text() == "out\n"
    assert (run_record / "snapshot#1.stderr").read_text() == "err\n"
    workflow_file = project / ".workgraph" / "workflows" / "agent_then_command.toml"
    assert (run_record / "workflow.toml").read_bytes() == workflow_file.read_bytes()
    assert [
        path
        for path in project.rglob("*")
        if path.name in ("journal.jsonl", "workflow.toml")
        or path.suffix in (".stdout", ".stderr", ".prompt")
    ] == []
    assert not (project / ".workgraph" / "run").exists()


def test_the_run_record_is_complete_after_the_target_directory_is_removed(
    project: Path, tmp_path: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    target_directory = tmp_path / "target"
    target_directory.mkdir()
    write_workflow(
        target_directory,
        "agent_then_command",
        {"nodes.snapshot.command": "sh -c 'echo out; echo err >&2; kill -INT $PPID; sleep 10'"},
    )
    agent_response = build_outcome_response("done")
    queue_responses(target_directory, f"{agent_response}\tSTDERRwarning")
    workflow_file = target_directory / ".workgraph" / "workflows" / "agent_then_command.toml"
    workflow_bytes = workflow_file.read_bytes()
    workflow = load_workflow("agent_then_command", target_directory)
    with pytest.raises(KeyboardInterrupt):
        run_workflow("agent_then_command", workflow, "issue #9", target_directory)
    output = capsys.readouterr()
    assert (mask_durations(output.out), output.err) == (
        "review: done\ninterrupted at snapshot · spent Ns\n",
        "",
    )
    [spawn_prompt] = read_spawn_prompts(target_directory)
    shutil.rmtree(target_directory)
    [run_record] = list_run_records()
    assert list_file_names(run_record) == [
        "journal.jsonl",
        "review#1.prompt",
        "review#1.stderr",
        "review#1.stdout",
        "snapshot#1.stderr",
        "snapshot#1.stdout",
        "workflow.toml",
    ]
    journal_events = [
        json.loads(line) for line in (run_record / "journal.jsonl").read_text().splitlines()
    ]
    assert [(event["event"], event.get("node")) for event in journal_events] == [
        ("run", None),
        ("start", "review#1"),
        ("end", "review#1"),
        ("start", "snapshot#1"),
        ("stop", "snapshot"),
    ]
    assert journal_events[-1]["reason"] == "interrupted"
    assert (run_record / "review#1.stdout").read_text() == agent_response + "\n"
    assert (run_record / "review#1.stderr").read_text() == "warning\n"
    assert (run_record / "review#1.prompt").read_text() == spawn_prompt
    assert (run_record / "snapshot#1.stdout").read_text() == "out\n"
    assert (run_record / "snapshot#1.stderr").read_text() == "err\n"
    assert (run_record / "workflow.toml").read_bytes() == workflow_bytes


def test_command_node_runs_leave_both_output_files(
    project: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "minimal", {"nodes.check.command": "sh -c 'echo out; echo err >&2'"})
    workflow = load_workflow("minimal", Path())
    run_workflow("minimal", workflow, "input", Path())
    assert read_masked_output(capfd) == ("check: pass\nEND · spent Ns\n", "")
    assert read_node_run_file("check#1", "stdout") == "out\n"
    assert read_node_run_file("check#1", "stderr") == "err\n"


def test_agent_node_runs_keep_the_raw_stream_json(
    project: Path, fake_claude: None, capfd: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "agents")
    write_agent(project, "planner", PLANNER_DEFINITION)
    lines = [
        '{"type": "system"}',
        '{"type": "assistant"}',
        build_outcome_response("done", "Plan.", 0.5),
        '{"type": "system", "subtype": "task_summary"}',
        "not json",
    ]
    script = "".join(f"echo '{line}'\n" for line in lines) + "echo warning >&2\n"
    (project / "bin" / "claude").write_text(f"#!/bin/sh\n{script}")
    workflow = load_workflow("agents", Path())
    run_workflow("agents", workflow, "issue #9", Path())
    assert read_masked_output(capfd) == (
        "plan: done\nEND · spent Ns · $0.50\n",
        "",
    )
    assert read_node_run_file("plan#1", "stdout") == "\n".join(lines) + "\n"
    assert read_node_run_file("plan#1", "stderr") == "warning\n"
    assert read_journal_events()[2] == {
        "event": "end",
        "node": "plan#1",
        "outcome": "done",
        "tone": "neutral",
        "handoff": "Plan.",
        "target": "END",
        "map": None,
        "cost": 0.5,
        "spent_time": ANY_SPENT_SECONDS,
        "spent_cost": 0.5,
    }


def test_start_events_record_the_harness_the_node_run_resolves(
    project: Path,
    fake_claude: None,
    fake_codex: None,
    fake_pi: None,
    fake_copilot: None,
    fake_amp: None,
    fake_agy: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_workflow(project, "mixed_harnesses")
    queue_responses(
        project,
        build_outcome_response("done"),
        build_codex_response("done"),
        build_pi_response("done"),
        build_copilot_response("done"),
        build_amp_response("done"),
        build_antigravity_response("done"),
    )
    workflow = load_workflow("mixed_harnesses", Path())
    run_workflow("mixed_harnesses", workflow, "input", Path())
    assert read_masked_output(capsys) == (
        "plan: done\nbuild: done\nreview: done\ndocument: done\nship: done\npublish: done\n"
        "END · spent Ns\n",
        "",
    )
    harnesses = {
        event["node"]: event["harness"]
        for event in read_journal_events()
        if event["event"] == "start"
    }
    assert harnesses == {
        "plan#1": "claude",
        "build#1": "codex",
        "review#1": "pi",
        "document#1": "copilot",
        "ship#1": "amp",
        "publish#1": "antigravity",
    }


def test_node_runs_read_no_stdin(
    project: Path, stdin_holding_a_line: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "minimal", {"nodes.check.command": "sh -c 'readlink /proc/$$/fd/0'"})
    workflow = load_workflow("minimal", Path())
    run_workflow("minimal", workflow, "input", Path())
    assert read_masked_output(capsys) == ("check: pass\nEND · spent Ns\n", "")
    assert read_node_run_file("check#1", "stdout") == "/dev/null\n"


def test_fanned_out_ends_carry_map_and_no_spent_amounts_and_a_gate_parks(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "gated_fan")
    queue_agent_responses(project, "tester", build_outcome_response("pass", "Tests green.", 0.75))
    queue_agent_responses(
        project, "reviewer", json.dumps({"type": "result", "total_cost_usd": 0.5}) + "\tEXIT1"
    )
    workflow = load_workflow("gated_fan", Path())
    with pytest.raises(Park):
        run_workflow("gated_fan", workflow, "issue #9", Path())
    captured = capsys.readouterr()
    output_lines = mask_durations(captured.out).splitlines()
    assert sorted(output_lines[:3]) == [
        "checks/lint: pass",
        "checks/review: failure",
        "checks/test: pass",
    ]
    assert output_lines[3:] == [
        "checks: fail",
        "approve: parked",
        "parked at approve: Ship it? · spent Ns · $1.25",
        "decisions: accept, reject (--feedback)",
        "Review material from checks:",
        "lint: pass",
        "",
        "test: pass",
        "Tests green.",
        "",
        "review: FAILURE",
        "node 'review': agent exited with code 1",
    ]
    assert captured.err == ""
    events = read_journal_events()
    assert events[:2] == [
        {
            "event": "run",
            "workflow": "gated_fan",
            "input": "issue #9",
            "start": "checks",
            "directory": str(project),
        },
        {"event": "start", "node": "checks#1", "kind": "map", "handoff": None},
    ]
    fanned_out_fields = {"handoff": None, "target": "END", "map": "checks"}
    assert sorted(
        events[2:8], key=lambda event: (str(event["node"]), event["event"] != "start")
    ) == [
        {
            "event": "start",
            "node": "lint#1",
            "kind": "command",
            "handoff": None,
            "map": "checks",
            "branch": "lint",
        },
        {
            "event": "end",
            "node": "lint#1",
            "outcome": "pass",
            "tone": "success",
            "cost": 0,
            "branch": "lint",
            **fanned_out_fields,
        },
        {
            "event": "start",
            "node": "review#1",
            "handoff": None,
            "map": "checks",
            "branch": "review",
            **AGENT_START_FIELDS,
        },
        {
            "event": "end",
            "node": "review#1",
            "failure": "node 'review': agent exited with code 1",
            "cost": 0.5,
            "branch": "review",
            **{**fanned_out_fields, "target": None},
        },
        {
            "event": "start",
            "node": "test#1",
            "handoff": None,
            "map": "checks",
            "branch": "test",
            **AGENT_START_FIELDS,
        },
        {
            "event": "end",
            "node": "test#1",
            "outcome": "pass",
            "tone": "neutral",
            "cost": 0.75,
            "branch": "test",
            **{**fanned_out_fields, "handoff": "Tests green."},
        },
    ]
    assert events[8:] == [
        {
            "event": "end",
            "node": "checks#1",
            "outcome": "fail",
            "tone": "failure",
            "handoff": (
                "lint: pass\n\ntest: pass\nTests green.\n\n"
                "review: FAILURE\nnode 'review': agent exited with code 1"
            ),
            "target": "approve",
            "map": None,
            "cost": 1.25,
            "spent_time": ANY_SPENT_SECONDS,
            "spent_cost": 1.25,
        },
        build_stop_event("gate", "approve", 1.25, question="Ship it?"),
    ]
    [run_record] = list_run_records()
    assert list_file_names(run_record) == [
        "journal.jsonl",
        "lint#1.stderr",
        "lint#1.stdout",
        "review#1.prompt",
        "review#1.stderr",
        "review#1.stdout",
        "test#1.prompt",
        "test#1.stderr",
        "test#1.stdout",
        "workflow.toml",
    ]
    assert list_file_names(RUN_STATE_DIR) == ["state.json"]


def test_a_budget_transition_journals_a_budget_event(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "spin")
    workflow = load_workflow("spin", Path())
    run_workflow("spin", workflow, "input", Path())
    assert read_masked_output(capsys) == (
        "spin: pass\nspin: pass\nEND · spent Ns\n",
        "",
    )
    assert read_journal_events()[5:] == [
        {"event": "budget", "node": "spin", "budget": "spin.budget.visits", "target": "END"},
        build_stop_event("end", "spin"),
    ]


def test_a_failure_journals_the_end_and_the_stop(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "broken", {"nodes.check.command": "./fixit"})
    workflow = load_workflow("broken", Path())
    with pytest.raises(NodeFailure) as error_info:
        run_workflow("broken", workflow, "input", Path())
    assert str(error_info.value) == FIXIT_FAILURE_MESSAGE
    assert read_masked_output(capsys) == (
        "check: failure\nfailure at check · spent Ns\n",
        "",
    )
    assert read_journal_events()[2:] == [
        {
            "event": "end",
            "node": "check#1",
            "failure": FIXIT_FAILURE_MESSAGE,
            "target": None,
            **COMMAND_END_FIELDS,
        },
        build_stop_event("failure", "check", message=FIXIT_FAILURE_MESSAGE),
    ]


def test_a_fallback_journals_its_event_and_moves_the_resume_output_aside(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_rework_project(project)
    queue_responses(project, *FALLBACK_RESPONSES)
    workflow = load_workflow("rework", Path())
    run_workflow("rework", workflow, "issue #9", Path())
    assert read_masked_output(capsys) == (
        "plan: rework\nplan: done\nEND · spent Ns · $0.95\n",
        "",
    )
    events = read_journal_events()
    assert events[1] == {"event": "start", "node": "plan#1", "handoff": None, **AGENT_START_FIELDS}
    assert events[2]["session"] == "plan-1"
    assert events[3:] == [
        {
            "event": "start",
            "node": "plan#2",
            **AGENT_START_FIELDS,
            "handoff": {"source": "plan", "text": "Again."},
            "session": "plan-1",
        },
        {"event": "fallback", "node": "plan#2", "error": "node 'plan': agent exited with code 1"},
        {
            "event": "end",
            "node": "plan#2",
            "outcome": "done",
            "tone": "neutral",
            "handoff": None,
            "target": "END",
            "map": None,
            "cost": 0.75,
            "session": "plan-2",
            "spent_time": ANY_SPENT_SECONDS,
            "spent_cost": 0.95,
        },
        build_stop_event("end", "plan", 0.95),
    ]
    resume_stdout = read_node_run_file("plan#2", "resume.stdout")
    assert json.loads(resume_stdout)["session_id"] == "plan-1"
    assert read_node_run_file("plan#2", "resume.stderr") == ""
    assert json.loads(read_node_run_file("plan#2", "stdout"))["session_id"] == "plan-2"
    assert read_node_run_file("plan#2", "stderr") == ""
    [run_record] = list_run_records()
    assert "plan#1.resume.stdout" not in list_file_names(run_record)


def test_command_node_runs_record_the_head_at_start_and_end(
    git_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    commit_command = "git -c user.name=workgraph -c user.email=workgraph@example.com"
    write_workflow(
        git_project,
        "minimal",
        {"nodes.check.command": f"{commit_command} commit -q --allow-empty -m next"},
    )
    start_head = read_repository_head(git_project)
    workflow = load_workflow("minimal", Path())
    run_workflow("minimal", workflow, "input", Path())
    assert read_masked_output(capsys) == ("check: pass\nEND · spent Ns\n", "")
    end_head = read_repository_head(git_project)
    assert start_head != end_head
    assert HEAD_PATTERN.fullmatch(start_head)
    assert HEAD_PATTERN.fullmatch(end_head)
    assert read_journal_events()[1:3] == [
        {
            "event": "start",
            "node": "check#1",
            "kind": "command",
            "handoff": None,
            "head": start_head,
        },
        {
            "event": "end",
            "node": "check#1",
            "outcome": "pass",
            "tone": "success",
            "target": "END",
            **COMMAND_END_FIELDS,
            "head": end_head,
        },
    ]


def test_agent_node_runs_record_the_head_at_start_and_end(
    git_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(git_project, "agents")
    write_agent(git_project, "planner", PLANNER_DEFINITION)
    queue_responses(git_project, build_outcome_response("done"))
    workflow = load_workflow("agents", Path())
    run_workflow("agents", workflow, "input", Path())
    assert read_masked_output(capsys) == ("plan: done\nEND · spent Ns\n", "")
    head = read_repository_head(git_project)
    start_event, end_event = read_journal_events()[1:3]
    assert start_event["head"] == head
    assert end_event["head"] == head


def test_fanned_out_node_runs_record_the_head_and_map_node_runs_do_not(
    git_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(git_project, "fan")
    workflow = load_workflow("fan", Path())
    run_workflow("fan", workflow, "input", Path())
    captured = capsys.readouterr()
    output_lines = mask_durations(captured.out).splitlines()
    assert sorted(output_lines[:2]) == ["checks/lint: pass", "checks/typecheck: pass"]
    assert output_lines[2:] == ["checks: pass", "END · spent Ns"]
    assert captured.err == ""
    head = read_repository_head(git_project)
    node_run_events = [event for event in read_journal_events() if "node" in event]
    heads = {
        (event["node"], event["event"]): event.get("head")
        for event in node_run_events
        if event["event"] in ("start", "end")
    }
    assert heads == {
        ("checks#1", "start"): None,
        ("checks#1", "end"): None,
        ("lint#1", "start"): head,
        ("lint#1", "end"): head,
        ("typecheck#1", "start"): head,
        ("typecheck#1", "end"): head,
    }


def test_a_failure_end_records_the_head(
    git_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(git_project, "broken", {"nodes.check.command": "./fixit"})
    workflow = load_workflow("broken", Path())
    with pytest.raises(NodeFailure) as error_info:
        run_workflow("broken", workflow, "input", Path())
    assert str(error_info.value) == FIXIT_FAILURE_MESSAGE
    assert read_masked_output(capsys) == (
        "check: failure\nfailure at check · spent Ns\n",
        "",
    )
    end_event = read_journal_events()[2]
    assert "failure" in end_event
    assert end_event["head"] == read_repository_head(git_project)


def test_read_journal_returns_no_event_for_a_run_record_without_a_journal(
    tmp_path: Path,
) -> None:
    assert read_journal(tmp_path) == []


def test_read_journal_drops_a_last_line_without_a_newline(tmp_path: Path) -> None:
    (tmp_path / "journal.jsonl").write_text('{"event": "run"}\n{"event": "start"}\n{"event": "en')
    assert read_journal(tmp_path) == [{"event": "run"}, {"event": "start"}]


def test_the_handoff_of_a_failed_command_node_run_names_the_output_files_of_the_run_record(
    project: Path, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # The second node run prints the files that the two path lines of its handoff name.
    command = (
        "sh -c 'test -f flag || { touch flag; echo out; echo err >&2; exit 1; }; "
        'sed -n 3,4p "$WORKGRAPH_HANDOFF" | while read -r path; do cat "$path"; done\''
    )
    write_workflow(project, "loop", {"nodes.check.command": command})
    workflow = load_workflow("loop", Path())
    run_workflow("loop", workflow, "input", Path())
    output = capsys.readouterr()
    assert (mask_durations(output.out), output.err) == (LOOP_STDOUT, "")
    [run_record] = list_run_records()
    assert run_record.parent == home / ".workgraph" / "run-records" / "default"
    assert find_run_record() == run_record
    handoff_text = (
        f"{command}\n"
        "exit 1 -> fail\n"
        f"{run_record}/check#1.stdout\n"
        f"{run_record}/check#1.stderr\n"
        "\n"
        "stdout:\n"
        "out\n"
        "\n"
        "stderr:\n"
        "err"
    )
    assert read_node_run_file("check#2", "handoff") == handoff_text
    assert find_event(project, "check#1", "end")["handoff"] == handoff_text
    assert find_event(project, "check#2", "start")["handoff"] == {
        "source": "check",
        "text": handoff_text,
    }
    assert (run_record / "check#1.stdout").read_text() == "out\n"
    assert (run_record / "check#1.stderr").read_text() == "err\n"
    assert (run_record / "check#2.stdout").read_text() == "out\nerr\n"
    assert (run_record / "check#2.stderr").read_text() == ""


def test_a_shell_script_runs_with_its_path_as_the_whole_argv_in_the_target_directory_with_no_stdin(
    project: Path, stdin_holding_a_line: None, capsys: pytest.CaptureFixture[str]
) -> None:
    script_path = set_up_script_loop(project, "check.sh", CHECK_SHELL_SCRIPT_TEXT)
    (project / "target").mkdir()
    workflow = load_workflow("loop", Path("target"))
    run_workflow("loop", workflow, "input", Path("target"))
    assert read_masked_output(capsys) == (LOOP_STDOUT, "")
    assert (project / "target" / "script-run.txt").read_text().splitlines() == [
        str(script_path),
        "0",
        "stdin: end of file",
    ]


def test_a_python_script_runs_through_its_shebang_with_its_path_as_the_whole_argv(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    script_path = set_up_script_loop(project)
    workflow = load_workflow("loop", Path())
    run_workflow("loop", workflow, "input", Path())
    assert read_masked_output(capsys) == (LOOP_STDOUT, "")
    assert read_script_run(project)["argv"] == [str(script_path)]


def test_a_script_resolves_from_the_invocation_directory_and_runs_in_the_target_directory(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    script_path = set_up_script_loop(project)
    (project / "target").mkdir()
    workflow = load_workflow("loop", Path("target"))
    run_workflow("loop", workflow, "input", Path("target"))
    assert read_masked_output(capsys) == (LOOP_STDOUT, "")
    assert not (project / "script-run.json").exists()
    assert read_script_run(project / "target")["argv"] == [str(script_path)]


def test_a_script_node_finds_the_slots_and_the_handoff_in_files(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project,
        "store",
        {
            "nodes.check": {
                "script": "record.py",
                "outcomes": PASS_AND_FAIL_OUTCOME_ENTRIES,
                "read": ["brief"],
                "transitions": {"pass": "END", "fail": "END"},
            }
        },
    )
    write_script(project, "record.py", RECORD_SCRIPT_TEXT)
    queue_agent_responses(project, "designer", build_outcome_response("done", "Brief."))
    queue_agent_responses(project, "planner", build_outcome_response("done"))
    queue_agent_responses(project, "builder", build_outcome_response("done", "Built."))
    workflow = load_workflow("store", Path())
    run_workflow("store", workflow, "issue #9", Path())
    assert read_masked_output(capsys) == (
        "design: done\nplan: done\nbuild: done\ncheck: fail\nEND · spent Ns\n",
        "",
    )
    script_run = read_script_run(project)
    assert script_run["store"] == {"brief": "Brief."}
    assert script_run["handoff"] == "Built."


def test_a_failed_script_delivers_the_command_handoff_to_its_fail_target(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    script_path = set_up_script_loop(project)
    workflow = load_workflow("loop", Path())
    run_workflow("loop", workflow, "input", Path())
    assert read_masked_output(capsys) == (LOOP_STDOUT, "")
    [run_record] = list_run_records()
    assert find_event(project, "check#2", "start")["handoff"] == {
        "source": "check",
        "text": (
            f"{script_path}\n"
            "exit 1 -> fail\n"
            f"{run_record / 'check#1.stdout'}\n"
            f"{run_record / 'check#1.stderr'}"
        ),
    }


def test_a_script_deleted_after_the_load_stops_the_run_with_a_spawn_failure(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project,
        "loop",
        {
            "nodes.check": {
                "script": "vanish.py",
                "outcomes": PASS_AND_FAIL_OUTCOME_ENTRIES,
                "transitions": {"pass": "check", "fail": "END"},
            }
        },
    )
    write_script(
        project,
        "vanish.py",
        "#!/usr/bin/env python3\nfrom pathlib import Path\n\nPath(__file__).unlink()\n",
    )
    script_path = project / ".workgraph" / "scripts" / "vanish.py"
    workflow = load_workflow("loop", Path())
    with pytest.raises(NodeFailure) as error_info:
        run_workflow("loop", workflow, "input", Path())
    assert str(error_info.value) == (
        f"node 'check': spawn failure: [Errno 2] No such file or directory: '{script_path}'"
    )
    assert read_masked_output(capsys) == (
        "check: pass\ncheck: failure\nfailure at check · spent Ns\n",
        "",
    )


@pytest.mark.parametrize(
    ("script_text", "spawn_error"),
    [
        pytest.param(
            "#!/workgraph-no-such-interpreter\n",
            "[Errno 2] No such file or directory: '{script_path}'",
            id="missing-interpreter",
        ),
        pytest.param(
            "echo no shebang\n",
            "[Errno 8] Exec format error: '{script_path}'",
            id="no-shebang",
        ),
    ],
)
def test_a_script_that_cannot_start_stops_the_run_with_a_spawn_failure(
    project: Path, capsys: pytest.CaptureFixture[str], script_text: str, spawn_error: str
) -> None:
    write_workflow(
        project,
        "minimal",
        {
            "nodes.check": {
                "script": "check.sh",
                "outcomes": PASS_AND_FAIL_OUTCOME_ENTRIES,
                "transitions": {"pass": "END", "fail": "END"},
            }
        },
    )
    write_script(project, "check.sh", script_text)
    script_path = project / ".workgraph" / "scripts" / "check.sh"
    workflow = load_workflow("minimal", Path())
    with pytest.raises(NodeFailure) as error_info:
        run_workflow("minimal", workflow, "input", Path())
    assert str(error_info.value) == (
        f"node 'check': spawn failure: {spawn_error.format(script_path=script_path)}"
    )
    assert read_masked_output(capsys) == (
        "check: failure\nfailure at check · spent Ns\n",
        "",
    )


def test_the_start_event_of_a_script_node_run_records_the_script(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    script_path = set_up_script_loop(project)
    workflow = load_workflow("loop", Path())
    run_workflow("loop", workflow, "input", Path())
    assert read_masked_output(capsys) == (LOOP_STDOUT, "")
    events = read_journal_events()
    assert events[find_event_index(events, "check#1", "start")] == {
        "event": "start",
        "node": "check#1",
        "kind": "command",
        "handoff": None,
        "script": str(script_path),
    }


@pytest.mark.parametrize(("harness", "response"), HARNESS_DONE_RESPONSES)
def test_agent_prompts_over_128_kib_reach_the_harness_on_stdin(
    project: Path,
    fake_claude: None,
    fake_codex: None,
    fake_pi: None,
    fake_copilot: None,
    fake_amp: None,
    fake_agy: None,
    capsys: pytest.CaptureFixture[str],
    harness: str,
    response: str,
) -> None:
    prompt = "x" * 140_000
    write_workflow(project, "agents", {"defaults.harness": harness})
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, response)
    workflow = load_workflow("agents", Path())
    run_workflow("agents", workflow, prompt, Path())
    assert read_masked_output(capsys) == ("plan: done\nEND · spent Ns\n", "")
    assert read_spawn_prompts(project, harness) == [prompt]
    assert read_node_run_file("plan#1", "prompt") == prompt


@pytest.mark.parametrize(("harness", "response"), HARNESS_DONE_RESPONSES)
def test_a_prompt_that_starts_with_a_hyphen_reaches_the_harness_on_stdin(
    project: Path,
    fake_claude: None,
    fake_codex: None,
    fake_pi: None,
    fake_copilot: None,
    fake_amp: None,
    fake_agy: None,
    capsys: pytest.CaptureFixture[str],
    harness: str,
    response: str,
) -> None:
    write_workflow(project, "agents", {"defaults.harness": harness})
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, response)
    workflow = load_workflow("agents", Path())
    run_workflow("agents", workflow, "-input", Path())
    assert read_masked_output(capsys) == ("plan: done\nEND · spent Ns\n", "")
    assert read_spawn_prompts(project, harness) == ["-input"]
    [argv] = read_spawn_argv(project, harness)
    assert "-input" not in argv


@pytest.mark.parametrize(
    ("harness", "workgraph_wait_limit", "response", "spawn_wait_limit"),
    [
        pytest.param("copilot", "600", build_copilot_response("done"), "1800", id="copilot"),
        pytest.param("claude", None, build_outcome_response("done"), "unset", id="claude"),
    ],
)
def test_only_a_copilot_agent_spawn_on_the_host_receives_the_background_wait_limit_variable(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    fake_claude: None,
    fake_copilot: None,
    capsys: pytest.CaptureFixture[str],
    harness: str,
    workgraph_wait_limit: str | None,
    response: str,
    spawn_wait_limit: str,
) -> None:
    if workgraph_wait_limit is None:
        monkeypatch.delenv("COPILOT_TASK_WAIT_TIMEOUT_SECONDS", raising=False)
    else:
        monkeypatch.setenv("COPILOT_TASK_WAIT_TIMEOUT_SECONDS", workgraph_wait_limit)
    harness_script = f'{RECORD_WAIT_LIMIT_SHELL_COMMAND}; exec {harness} "$@"'
    write_user_configuration(
        project, "every_key", {"harnesses": {harness: ["sh", "-c", harness_script, "sh"]}}
    )
    queue_responses(project, response)
    workflow = write_and_load_workflow(project, "agents", {"defaults.harness": harness})
    run_workflow("agents", workflow, "input", Path())
    assert read_masked_output(capsys) == ("plan: done\nEND · spent Ns\n", "")
    assert (project / "wait-limit.txt").read_text() == spawn_wait_limit


@pytest.mark.parametrize(
    (
        "configured_harness",
        "workflow_name",
        "overrides",
        "responses",
        "node_name",
        "outcome",
        "wait_limit_env_values",
        "spawn_wait_limit",
    ),
    [
        pytest.param(
            "copilot",
            "agents",
            {"defaults.harness": "copilot", "defaults.access": AGENT_CONTAINER_ACCESS},
            [build_copilot_response("done")],
            "plan",
            "done",
            ["COPILOT_TASK_WAIT_TIMEOUT_SECONDS"],
            "1800",
            id="copilot",
        ),
        pytest.param(
            "claude",
            "agents",
            {"defaults.access": AGENT_CONTAINER_ACCESS},
            [build_outcome_response("done")],
            "plan",
            "done",
            [],
            "unset",
            id="claude",
        ),
        pytest.param(
            "claude",
            "command_with_access",
            {
                "nodes.check.command": f"sh -c '{RECORD_WAIT_LIMIT_SHELL_COMMAND}'",
                "nodes.check.access": ["tree"],
            },
            [],
            "check",
            "pass",
            [],
            "unset",
            id="command",
        ),
    ],
)
def test_only_a_copilot_agent_spawn_in_a_container_receives_the_background_wait_limit_variable(
    project: Path,
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fake_claude: None,
    fake_copilot: None,
    remove_project_containers: None,
    capsys: pytest.CaptureFixture[str],
    configured_harness: str,
    workflow_name: str,
    overrides: dict[str, object],
    responses: list[str],
    node_name: str,
    outcome: str,
    wait_limit_env_values: list[str],
    spawn_wait_limit: str,
) -> None:
    monkeypatch.setenv("COPILOT_TASK_WAIT_TIMEOUT_SECONDS", "600")
    podman_log = install_logging_wrapper(tmp_path, monkeypatch, "podman")
    init_repository(project)
    harness_script = f'{RECORD_WAIT_LIMIT_SHELL_COMMAND}; exec {configured_harness} "$@"'
    write_user_configuration(
        home,
        "podman_harnesses",
        {
            "harnesses": {configured_harness: ["sh", "-c", harness_script, "sh"]},
            "mounts": set_up_agent_container_mounts(configured_harness, tmp_path / "harness-home"),
        },
    )
    queue_responses(project, *responses)
    workflow = write_and_load_workflow(project, workflow_name, overrides)
    run_workflow(workflow_name, workflow, "input", Path())
    assert read_masked_output(capsys) == (f"{node_name}: {outcome}\nEND · spent Ns\n", "")
    assert read_node_run_file(f"{node_name}#1", "stderr") == ""
    [podman_run_arguments] = list_podman_run_calls(podman_log)
    assert [
        value
        for value in list_option_values(podman_run_arguments, "--env")
        if value.startswith("COPILOT_TASK_WAIT_TIMEOUT_SECONDS")
    ] == wait_limit_env_values
    assert (project / "wait-limit.txt").read_text() == spawn_wait_limit


def test_an_antigravity_spawn_on_the_host_receives_the_auto_update_variable(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    fake_agy: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("AGY_CLI_DISABLE_AUTO_UPDATE", "false")
    harness_script = f'{RECORD_AUTO_UPDATE_SHELL_COMMAND}; exec agy "$@"'
    write_user_configuration(
        project, "every_key", {"harnesses": {"antigravity": ["sh", "-c", harness_script, "sh"]}}
    )
    queue_responses(project, build_antigravity_response("done"))
    workflow = write_and_load_workflow(project, "agents", {"defaults.harness": "antigravity"})
    run_workflow("agents", workflow, "input", Path())
    assert read_masked_output(capsys) == ("plan: done\nEND · spent Ns\n", "")
    assert (project / "auto-update.txt").read_text() == "true"


def test_an_antigravity_agent_node_run_in_a_container_receives_the_auto_update_variable_and_reads_its_rule_file_and_outcome_schema_without_write_access(  # noqa: E501
    project: Path,
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    remove_project_containers: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("AGY_CLI_DISABLE_AUTO_UPDATE", "false")
    podman_log = install_logging_wrapper(tmp_path, monkeypatch, "podman")
    init_repository(project)
    # The fake agy and its queue are in a directory outside the tree, which the container mounts.
    probe_directory = tmp_path / "probe"
    install_script(FIXTURES_DIR / "harness" / "fake_harness.sh", probe_directory / "agy")
    mounts = set_up_agent_container_mounts("antigravity", tmp_path / "agy-home")
    mounts["harness-home"]["destination"] = "~/.gemini"
    mounts["probe"] = {
        "source": str(probe_directory),
        "destination": READ_WRITE_DESTINATION,
        "mode": "rw",
    }
    harness_script = f'cd {READ_WRITE_DESTINATION} && exec ./agy "$@"'
    write_user_configuration(
        home,
        "podman_harnesses",
        {"harnesses": {"antigravity": ["sh", "-c", harness_script, "sh"]}, "mounts": mounts},
    )
    # $5 is the outcome schema file and $7 is the agent directory.
    queue_responses(
        probe_directory,
        'RUNcp "$7/.agents/rules/agent.md" rule-file.md && cp "$5" outcome-schema.json'
        ' && printf %s "$AGY_CLI_DISABLE_AUTO_UPDATE" > auto-update.txt'
        '\tRUNtouch "$5"; touch "$7/.agents/rules/agent.md"; touch "$7/spawn-file"'
        f"\t{build_antigravity_response('done')}",
    )
    workflow = write_and_load_workflow(
        project, "agents", {"defaults.harness": "antigravity", "defaults.access": list(mounts)}
    )
    run_workflow("agents", workflow, "input", Path())
    assert read_masked_output(capsys) == ("plan: done\nEND · spent Ns\n", "")
    assert (probe_directory / "rule-file.md").read_bytes() == (
        b"---\ntrigger: always_on\n---\nYou are the planner.\n"
    )
    assert json.loads((probe_directory / "outcome-schema.json").read_text()) == {
        "type": "object",
        "properties": {
            "outcome": {"enum": ["done"]},
            "handoff": {
                "type": "string",
                "description": "Optional free text delivered to the next node of the workflow.",
            },
        },
        "required": ["outcome"],
    }
    assert (probe_directory / "auto-update.txt").read_text() == "true"
    refused_writes = read_node_run_file("plan#1", "stderr").splitlines()
    assert len(refused_writes) == 3
    assert all(line.endswith("Read-only file system") for line in refused_writes)
    schema_file = project / RUN_STATE_DIR / "plan#1.schema.json"
    agent_directory = project / RUN_STATE_DIR / "plan#1.agent"
    assert not (agent_directory / "spawn-file").exists()
    [podman_run_arguments] = list_podman_run_calls(podman_log)
    assert "AGY_CLI_DISABLE_AUTO_UPDATE" in list_option_values(podman_run_arguments, "--env")
    assert [
        value
        for value in list_option_values(podman_run_arguments, "--mount")
        if "plan#1.schema.json" in value or "plan#1.agent" in value
    ] == [
        f"type=bind,source={schema_file},destination={schema_file},ro=true",
        f"type=bind,source={agent_directory},destination={agent_directory},ro=true",
    ]


def test_run_starts_no_agy_for_a_rule_file_above_the_limit(
    project: Path, fake_agy: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_agent(project, "planner", "é" + "a" * 23_971)
    workflow = write_and_load_workflow(project, "agents", {"defaults.harness": "antigravity"})
    with pytest.raises(NodeFailure) as failure:
        run_workflow("agents", workflow, "issue #9", Path())
    message = "agent 'planner': the rule file has 24001 bytes, and agy reads at most 24000"
    assert str(failure.value) == message
    assert read_masked_output(capsys) == ("plan: failure\nfailure at plan · spent Ns\n", "")
    assert not (project / "agy-calls.txt").exists()
    assert not (project / RUN_STATE_DIR / "plan#1.agent").exists()
    assert not (project / RUN_STATE_DIR / "plan#1.schema.json").exists()
    assert find_event(project, "plan#1", "end")["failure"] == message
    assert read_project_state()["stopped"] == "failure"


def test_a_mount_with_read_only_paths_changes_no_node_run_under_sandboxing_none(
    project: Path, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_user_configuration(
        home,
        "podman",
        {
            "sandboxing": "none",
            "mounts": {
                "guarded": {
                    "source": "@tree",
                    "mode": "rw",
                    "readonly": [".workgraph", "absent/inner"],
                }
            },
        },
    )
    workflow = load_command_workflow(project, "touch .workgraph/probe", ["guarded"])
    run_workflow("command_with_access", workflow, "input", Path())
    assert read_masked_output(capsys) == ("check: pass\nEND · spent Ns\n", "")
    assert (project / ".workgraph" / "probe").is_file()
    assert not (project / "absent").exists()


def test_a_missing_path_of_the_run_working_tree_has_no_effect_under_sandboxing_none(
    project: Path, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_user_configuration(
        home,
        "podman",
        {"sandboxing": "none", "mounts": {"absent": {"source": "@tree/absent", "mode": "ro"}}},
    )
    workflow = load_command_workflow(project, "true", ["absent"])
    run_workflow("command_with_access", workflow, "input", Path())
    assert read_masked_output(capsys) == ("check: pass\nEND · spent Ns\n", "")
    assert [event["event"] for event in read_journal_events()] == ["run", "start", "end", "stop"]


def test_a_run_calls_no_podman_under_sandboxing_none(
    project: Path,
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    podman_log = install_logging_wrapper(tmp_path, monkeypatch, "podman")
    write_user_configuration(
        home,
        "podman",
        {
            "sandboxing": "none",
            "networks": {"internet": {"open": True, "blocked_hosts": ["example.com"]}},
        },
    )
    workflow = load_command_workflow(project, "true", ["internet"])
    run_workflow("command_with_access", workflow, "input", Path())
    assert read_masked_output(capsys) == ("check: pass\nEND · spent Ns\n", "")
    assert not podman_log.exists()


def test_an_agent_definition_of_the_target_level_shadows_the_home_level(
    project: Path, home: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "agents")
    write_agent(home, "planner", "You are the home planner.")
    write_agent(project, "planner", "You are the project planner.")
    queue_responses(project, build_outcome_response("done"))
    workflow = load_workflow("agents", Path())
    run_workflow("agents", workflow, "input", Path())
    assert read_masked_output(capsys) == ("plan: done\nEND · spent Ns\n", "")
    [argv] = read_spawn_argv(project)
    assert json.loads(find_flag_value(argv, "--agents"))["planner"]["prompt"] == (
        "You are the project planner."
    )


def test_an_agent_definition_of_the_home_level_is_found(
    project: Path, home: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "agents")
    remove_agent(project, "planner")
    write_agent(home, "planner", "You are the home planner.")
    queue_responses(project, build_outcome_response("done"))
    workflow = load_workflow("agents", Path())
    run_workflow("agents", workflow, "input", Path())
    assert read_masked_output(capsys) == ("plan: done\nEND · spent Ns\n", "")
    [argv] = read_spawn_argv(project)
    assert json.loads(find_flag_value(argv, "--agents"))["planner"]["prompt"] == (
        "You are the home planner."
    )


def test_an_agent_definition_removed_after_the_load_fails_the_agent_node(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "sandwich", {"nodes.test.command": "rm .workgraph/agents/builder.md"})
    queue_responses(project, build_outcome_response("done"))
    workflow = load_workflow("sandwich", Path())
    with pytest.raises(NodeFailure) as error_info:
        run_workflow("sandwich", workflow, "input", Path())
    assert str(error_info.value) == (
        "node 'build': agent definition 'builder' not found in .workgraph/agents of the target"
        " directory, the invocation directory, or the home directory"
    )
    assert read_masked_output(capsys) == (
        "plan: done\ntest: pass\nbuild: failure\nfailure at build · spent Ns\n",
        "",
    )
    state = read_project_state()
    assert state["stopped"] == "failure"
    assert state["visits"] == {"plan": 1, "test": 1}


@pytest.mark.parametrize("harness", ["claude", "codex", "pi"])
def test_run_stops_with_a_spawn_failure_when_the_harness_command_is_not_on_path(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    harness: str,
) -> None:
    write_workflow(project, "agents", {"defaults.harness": harness})
    write_agent(project, "planner", PLANNER_DEFINITION)
    empty_bin_dir = project / "empty_bin_dir-bin"
    empty_bin_dir.mkdir()
    monkeypatch.setenv("PATH", str(empty_bin_dir))
    workflow = load_workflow("agents", Path())
    with pytest.raises(NodeFailure) as error_info:
        run_workflow("agents", workflow, "input", Path())
    assert str(error_info.value) == (
        f"node 'plan': spawn failure: [Errno 2] No such file or directory: '{harness}'"
    )
    assert read_masked_output(capsys) == (
        "plan: failure\nfailure at plan · spent Ns\n",
        "",
    )
    end_event = find_event(project, "plan#1", "end")
    assert end_event["cost"] == 0
    assert "session" not in end_event
    assert "sessions" not in read_project_state()


def test_a_prompt_file_that_cannot_be_written_is_a_spawn_failure(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    # The run record is the one folder under the repository folder `default` of the home.
    write_workflow(
        project,
        "sandwich",
        {
            "nodes.test.command": (
                'sh -c \'mkdir "$(echo "$HOME"/.workgraph/run-records/default/*)"/build#1.prompt\''
            )
        },
    )
    queue_responses(project, build_outcome_response("done"))
    workflow = load_workflow("sandwich", Path())
    with pytest.raises(NodeFailure) as error_info:
        run_workflow("sandwich", workflow, "input", Path())
    [run_record] = list_run_records()
    assert str(error_info.value) == (
        f"node 'build': spawn failure: [Errno 21] Is a directory: '{run_record / 'build#1.prompt'}'"
    )
    assert read_masked_output(capsys) == (
        "plan: done\ntest: pass\nbuild: failure\nfailure at build · spent Ns\n",
        "",
    )
    state = read_project_state()
    assert state["stopped"] == "failure"
    assert state["visits"] == {"plan": 1, "test": 1}


def test_a_run_input_that_utf8_cannot_encode_is_a_spawn_failure(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "agents")
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, build_outcome_response("done"))
    workflow = load_workflow("agents", Path())
    with pytest.raises(NodeFailure) as error_info:
        run_workflow("agents", workflow, "\udcff", Path())
    assert str(error_info.value) == (
        "node 'plan': spawn failure: "
        "'utf-8' codec can't encode character '\\udcff' in position 0: surrogates not allowed"
    )
    assert read_masked_output(capsys) == (
        "plan: failure\nfailure at plan · spent Ns\n",
        "",
    )
    state = read_project_state()
    assert state["stopped"] == "failure"
    assert state["visits"] == {}
    assert not (project / "claude-calls.txt").exists()


@pytest.mark.parametrize(
    ("response", "expected_message", "expected_cost_text", "expected_sessions"),
    [
        pytest.param(
            '{"type": "system", "subtype": "init", "session_id": "s1"}\t'
            '{"type": "result", "session_id": "s1", "total_cost_usd": 0.5}\tEXIT1',
            "node 'plan': agent exited with code 1",
            " · $0.50",
            {"plan": "s1"},
            id="exit-code",
        ),
        pytest.param(
            json.dumps({"type": "result", "result": "done"}),
            NO_OUTCOME_MESSAGE,
            "",
            {},
            id="no-structured-output",
        ),
        pytest.param(
            json.dumps({"type": "result", "structured_output": {"outcome": "maybe"}}),
            NO_OUTCOME_MESSAGE,
            "",
            {},
            id="undeclared-outcome",
        ),
        pytest.param(
            json.dumps({"type": "result", "is_error": True, "session_id": "s1"}),
            "node 'plan': agent reported an error",
            "",
            {"plan": "s1"},
            id="error-result",
        ),
        pytest.param(
            json.dumps({"type": "result", "is_error": True, "session_id": "s1"}) + "\tEXIT1",
            "node 'plan': agent exited with code 1",
            "",
            {"plan": "s1"},
            id="exit-code-error-result",
        ),
    ],
)
def test_run_stops_on_each_kind_of_agent_failure(
    project: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    response: str,
    expected_message: str,
    expected_cost_text: str,
    expected_sessions: dict[str, str],
) -> None:
    write_workflow(project, "agents")
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, response)
    workflow = load_workflow("agents", Path())
    with pytest.raises(NodeFailure) as error_info:
        run_workflow("agents", workflow, "input", Path())
    assert str(error_info.value) == expected_message
    assert read_masked_output(capsys) == (
        f"plan: failure\nfailure at plan · spent Ns{expected_cost_text}\n",
        "",
    )
    state = read_project_state()
    assert state["visits"] == {}
    assert state.get("sessions", {}) == expected_sessions
    assert len(read_spawn_argv(project)) == 1
    journal_event_names = [event["event"] for event in read_journal_events()]
    assert "fallback" not in journal_event_names
    assert "outcome_request" not in journal_event_names
    assert not is_run_lock_held(Path())


def test_run_appends_the_agent_error_message_to_the_failure_of_a_spawn_that_exits_non_zero(
    project: Path, fake_copilot: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "agents", {"defaults.harness": "copilot"})
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(
        project,
        build_copilot_error_response(
            "400 The response was filtered due to the prompt triggering the content management"
            " policy.",
            nano_aiu=40_000_000_000,
        ),
    )
    workflow = load_workflow("agents", Path())
    with pytest.raises(NodeFailure) as error_info:
        run_workflow("agents", workflow, "input", Path())
    failure_message = (
        "node 'plan': agent exited with code 1: 400 The response was filtered due to the prompt"
        " triggering the content management policy."
    )
    assert str(error_info.value) == failure_message
    assert read_masked_output(capsys) == (
        "plan: failure\nfailure at plan · spent Ns · $0.40\n",
        "",
    )
    assert read_journal_events()[2:] == [
        {
            "event": "end",
            "node": "plan#1",
            "failure": failure_message,
            "handoff": None,
            "target": None,
            "map": None,
            "cost": 0.4,
            "session": "copilot-session-1",
            "spent_time": ANY_SPENT_SECONDS,
            "spent_cost": 0.4,
        },
        build_stop_event("failure", "plan", 0.4, message=failure_message),
    ]
    state = read_project_state()
    assert state["stopped"] == "failure"
    assert state["reason"] == failure_message
    assert state["visits"] == {}
    assert state["sessions"] == {"plan": "copilot-session-1"}


def test_run_counts_zero_cost_with_a_warning_when_the_amp_usage_is_unavailable(
    project: Path, fake_amp: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "agents", {"defaults.harness": "amp"})
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, build_amp_response("done"))
    queue_usage_responses(project, "Usage information is currently unavailable for this thread.")
    workflow = load_workflow("agents", Path())
    run_workflow("agents", workflow, "issue #9", Path())
    assert read_masked_output(capsys) == (
        "plan: done\nEND · spent Ns\n",
        "warning: node run 'plan#1': the harness reports no usage for session T-1;"
        " the spawn counts $0\n",
    )
    assert read_project_state()["spent_cost"] == 0.0


def test_run_keeps_a_handoff_with_unicode_line_separators_as_one_handoff(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "agents")
    write_agent(project, "planner", PLANNER_DEFINITION)
    handoff = "a" + chr(0x85) + "b" + chr(0x2028) + "c" + chr(0x2029) + "d"
    event = {
        "type": "result",
        "is_error": False,
        "structured_output": {"outcome": "done", "handoff": handoff},
    }
    queue_responses(project, json.dumps(event, ensure_ascii=False))
    workflow = load_workflow("agents", Path())
    run_workflow("agents", workflow, "input", Path())
    assert read_masked_output(capsys) == ("plan: done\nEND · spent Ns\n", "")
    assert find_event(project, "plan#1", "end")["handoff"] == handoff


def test_run_ends_the_node_run_on_a_result_line_without_a_newline(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "agents")
    write_agent(project, "planner", PLANNER_DEFINITION)
    (project / "bin" / "claude").write_text(
        "#!/bin/sh\nprintf '%s' '" + build_outcome_response("done") + "'\n"
    )
    workflow = load_workflow("agents", Path())
    run_workflow("agents", workflow, "input", Path())
    assert read_masked_output(capsys) == ("plan: done\nEND · spent Ns\n", "")


def test_an_interrupt_ends_a_descendant_that_runs_in_a_new_session(
    project: Path, capsys: pytest.CaptureFixture[str], pid_files_to_kill: list[Path]
) -> None:
    write_workflow(
        project,
        "minimal",
        {
            "nodes.check.command": (
                "sh -c 'setsid sleep 60 & echo $! > child.part; mv child.part child.pid;"
                " kill -INT $PPID; wait'"
            )
        },
    )
    child_pid_file = project / "child.pid"
    workflow = load_workflow("minimal", Path())
    pid_files_to_kill.append(child_pid_file)
    with pytest.raises(KeyboardInterrupt):
        run_workflow("minimal", workflow, "input", Path())
    assert read_masked_output(capsys) == (
        "interrupted at check · spent Ns\n",
        "",
    )
    wait_until_process_group_ends(int(child_pid_file.read_text()))


def test_an_interrupt_ends_the_spawn_when_a_descendant_exits_before_its_pidfd_opens(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    pid_files_to_kill: list[Path],
) -> None:
    def open_pidfd_of_an_exited_process(pid: int) -> int:
        raise ProcessLookupError

    write_workflow(project, "minimal", {"nodes.check.command": SPAWN_WITH_A_SLEEPING_CHILD_COMMAND})
    spawn_pid_file = project / "spawn.pid"
    workflow = load_workflow("minimal", Path())
    monkeypatch.setattr(os, "pidfd_open", open_pidfd_of_an_exited_process)
    pid_files_to_kill.append(spawn_pid_file)
    with pytest.raises(KeyboardInterrupt):
        run_workflow("minimal", workflow, "input", Path())
    assert read_masked_output(capsys) == (
        "interrupted at check · spent Ns\n",
        "",
    )
    assert read_journal_events()[-1] == build_stop_event(
        "interrupted", "check", message="node 'check': interrupted"
    )
    wait_until_process_group_ends(int(spawn_pid_file.read_text()))


def test_an_interrupt_ends_the_spawn_and_closes_its_pidfds_when_a_descendant_exits_before_its_kill(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    pid_files_to_kill: list[Path],
) -> None:
    opened_pidfds: list[int] = []
    open_pidfd = os.pidfd_open

    def open_then_record_pidfd(pid: int) -> int:
        pidfd = open_pidfd(pid)
        opened_pidfds.append(pidfd)
        return pidfd

    def send_signal_to_an_exited_process(pidfd: int, signal_number: int) -> None:
        raise ProcessLookupError

    write_workflow(project, "minimal", {"nodes.check.command": SPAWN_WITH_A_SLEEPING_CHILD_COMMAND})
    spawn_pid_file = project / "spawn.pid"
    workflow = load_workflow("minimal", Path())
    monkeypatch.setattr(os, "pidfd_open", open_then_record_pidfd)
    monkeypatch.setattr(signal, "pidfd_send_signal", send_signal_to_an_exited_process)
    pid_files_to_kill.append(spawn_pid_file)
    try:
        with pytest.raises(KeyboardInterrupt):
            run_workflow("minimal", workflow, "input", Path())
        assert read_masked_output(capsys) == (
            "interrupted at check · spent Ns\n",
            "",
        )
        assert opened_pidfds
        for pidfd in opened_pidfds:
            with pytest.raises(OSError) as closed_pidfd_error:
                os.fstat(pidfd)
            assert closed_pidfd_error.value.errno == errno.EBADF
        wait_until_process_group_ends(int(spawn_pid_file.read_text()))
    finally:
        for pidfd in opened_pidfds:
            with contextlib.suppress(OSError):
                os.close(pidfd)


def test_an_interrupt_ends_the_spawn_when_a_process_exits_during_the_collection(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    pid_files_to_kill: list[Path],
) -> None:
    exited_process = subprocess.Popen(["true"])
    exited_process.wait()
    list_directory = os.listdir

    def list_proc_with_an_exited_process(path: str = ".") -> list[str]:
        entries = list_directory(path)
        if path == "/proc":
            entries.append(str(exited_process.pid))
        return entries

    write_workflow(project, "minimal", {"nodes.check.command": SPAWN_WITH_A_SLEEPING_CHILD_COMMAND})
    spawn_pid_file = project / "spawn.pid"
    workflow = load_workflow("minimal", Path())
    monkeypatch.setattr(os, "listdir", list_proc_with_an_exited_process)
    pid_files_to_kill.append(spawn_pid_file)
    with pytest.raises(KeyboardInterrupt):
        run_workflow("minimal", workflow, "input", Path())
    assert read_masked_output(capsys) == (
        "interrupted at check · spent Ns\n",
        "",
    )
    assert read_journal_events()[-1] == build_stop_event(
        "interrupted", "check", message="node 'check': interrupted"
    )
    wait_until_process_group_ends(int(spawn_pid_file.read_text()))


def test_an_interrupt_kills_the_spawn_when_the_collection_of_its_descendants_fails(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    pid_files_to_kill: list[Path],
) -> None:
    def refuse_to_open_pidfd(pid: int) -> int:
        raise PermissionError("pidfd refused")

    write_workflow(project, "minimal", {"nodes.check.command": SPAWN_WITH_A_SLEEPING_CHILD_COMMAND})
    spawn_pid_file = project / "spawn.pid"
    workflow = load_workflow("minimal", Path())
    monkeypatch.setattr(os, "pidfd_open", refuse_to_open_pidfd)
    pid_files_to_kill.append(spawn_pid_file)
    with pytest.raises(PermissionError) as error_info:
        run_workflow("minimal", workflow, "input", Path())
    assert str(error_info.value) == "pidfd refused"
    assert capsys.readouterr() == ("", "")
    wait_until_process_group_ends(int(spawn_pid_file.read_text()))


@pytest.mark.parametrize(
    "delay",
    [
        pytest.param(delay_the_end_of_popen, id="end_of_popen"),
        pytest.param(delay_the_close_of_the_stdout_file, id="close_of_the_stdout_file"),
    ],
)
@pytest.mark.parametrize(
    ("workflow_name", "node_key", "stop_node"),
    [
        pytest.param("minimal", "nodes.check.command", "check", id="node_run"),
        pytest.param("fan_of_one", "nodes.lint.command", "checks", id="fanned_out_node_run"),
    ],
)
def test_an_interrupt_during_the_start_of_a_spawn_ends_the_spawn(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    pid_files_to_kill: list[Path],
    delay: Callable[[pytest.MonkeyPatch], None],
    workflow_name: str,
    node_key: str,
    stop_node: str,
) -> None:
    write_workflow(project, workflow_name, {node_key: SPAWN_WITH_A_SLEEPING_CHILD_COMMAND})
    spawn_pid_file = project / "spawn.pid"
    workflow = load_workflow(workflow_name, Path())
    pid_files_to_kill.append(spawn_pid_file)
    delay(monkeypatch)
    with pytest.raises(KeyboardInterrupt):
        run_workflow(workflow_name, workflow, "input", Path())
    assert read_masked_output(capsys) == (f"interrupted at {stop_node} · spent Ns\n", "")
    assert read_journal_events()[-1] == build_stop_event(
        "interrupted", stop_node, message=f"node '{stop_node}': interrupted"
    )
    assert read_project_state()["stopped"] == "interrupted"
    wait_until_process_group_ends(int(spawn_pid_file.read_text()))


def test_a_sigterm_during_the_start_of_a_spawn_ends_the_spawn(
    project: Path,
    default_sigterm_handler: None,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    pid_files_to_kill: list[Path],
) -> None:
    write_workflow(
        project,
        "minimal",
        {"nodes.check.command": "sh -c 'echo $$ > spawn.pid; sleep 60 & kill -TERM $PPID; wait'"},
    )
    spawn_pid_file = project / "spawn.pid"
    workflow = load_workflow("minimal", Path())
    pid_files_to_kill.append(spawn_pid_file)
    delay_the_end_of_popen(monkeypatch)
    with pytest.raises(KeyboardInterrupt):
        run_workflow("minimal", workflow, "input", Path())
    assert read_masked_output(capsys) == ("interrupted at check · spent Ns\n", "")
    assert read_journal_events()[-1] == build_stop_event(
        "interrupted", "check", message="node 'check': interrupted"
    )
    assert read_project_state()["stopped"] == "interrupted"
    wait_until_process_group_ends(int(spawn_pid_file.read_text()))


@pytest.mark.parametrize(
    "signal_number",
    [pytest.param(signal.SIGINT, id="sigint"), pytest.param(signal.SIGTERM, id="sigterm")],
)
@pytest.mark.parametrize(
    ("workflow_name", "node_key", "stop_node"),
    [
        pytest.param("minimal", "nodes.check.command", "check", id="node_run"),
        pytest.param("fan_of_one", "nodes.lint.command", "checks", id="fanned_out_node_run"),
    ],
)
def test_a_signal_to_the_thread_that_starts_the_spawn_ends_the_spawn(
    project: Path,
    default_sigterm_handler: None,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    pid_files_to_kill: list[Path],
    signal_number: signal.Signals,
    workflow_name: str,
    node_key: str,
    stop_node: str,
) -> None:
    write_workflow(project, workflow_name, {node_key: "sh -c 'sleep 60 & wait'"})
    spawn_pid_file = project / "spawn.pid"
    workflow = load_workflow(workflow_name, Path())
    pid_files_to_kill.append(spawn_pid_file)
    signal_the_thread_that_starts_each_sh_process(monkeypatch, signal_number, spawn_pid_file)
    with pytest.raises(KeyboardInterrupt) as error_info:
        run_workflow(workflow_name, workflow, "input", Path())
    # The context holds the failure of pytest-timeout when the main thread acts on the signal only
    # after the timeout wakes it.
    if isinstance(error_info.value.__context__, pytest.fail.Exception):
        raise error_info.value.__context__
    assert read_masked_output(capsys) == (f"interrupted at {stop_node} · spent Ns\n", "")
    assert read_journal_events()[-1] == build_stop_event(
        "interrupted", stop_node, message=f"node '{stop_node}': interrupted"
    )
    assert read_project_state()["stopped"] == "interrupted"
    wait_until_process_group_ends(int(spawn_pid_file.read_text()))


@pytest.mark.parametrize(
    "signal_number",
    [pytest.param(signal.SIGINT, id="sigint"), pytest.param(signal.SIGTERM, id="sigterm")],
)
def test_a_fan_out_with_an_ended_node_run_ends_the_other_spawn_on_a_signal_to_its_spawn_thread(
    project: Path,
    default_sigterm_handler: None,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    pid_files_to_kill: list[Path],
    signal_number: signal.Signals,
) -> None:
    write_workflow(project, "fan", {"nodes.typecheck.command": "sh -c 'sleep 60 & wait'"})
    spawn_pid_file = project / "spawn.pid"
    workflow = load_workflow("fan", Path())
    pid_files_to_kill.append(spawn_pid_file)
    signal_the_thread_that_starts_each_sh_process(
        monkeypatch, signal_number, spawn_pid_file, "lint#1"
    )
    with pytest.raises(KeyboardInterrupt) as error_info:
        run_workflow("fan", workflow, "input", Path())
    # The context holds the failure of pytest-timeout when the main thread acts on the signal only
    # after the timeout wakes it.
    if isinstance(error_info.value.__context__, pytest.fail.Exception):
        raise error_info.value.__context__
    assert read_masked_output(capsys) == (
        "checks/lint: pass\ninterrupted at checks · spent Ns\n",
        "",
    )
    end_events = read_project_journal_events(project, "end")
    assert [(event["node"], event["outcome"]) for event in end_events] == [("lint#1", "pass")]
    assert read_journal_events()[-1] == build_stop_event(
        "interrupted", "checks", message="node 'checks': interrupted"
    )
    assert read_project_state()["stopped"] == "interrupted"
    wait_until_process_group_ends(int(spawn_pid_file.read_text()))


def test_run_starts_its_spawn_after_an_interrupt_during_the_start_of_a_spawn(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    pid_files_to_kill: list[Path],
) -> None:
    write_workflow(project, "minimal", {"nodes.check.command": SPAWN_WITH_A_SLEEPING_CHILD_COMMAND})
    spawn_pid_file = project / "spawn.pid"
    interrupted_workflow = load_workflow("minimal", Path())
    pid_files_to_kill.append(spawn_pid_file)
    delay_the_end_of_popen(monkeypatch)
    with pytest.raises(KeyboardInterrupt):
        run_workflow("minimal", interrupted_workflow, "input", Path())
    write_workflow(project, "minimal", {"nodes.check.command": "touch ran"})
    workflow = load_workflow("minimal", Path())
    run_workflow("minimal", workflow, "input", Path(), discard_stopped_run=True)
    assert read_masked_output(capsys) == (
        "interrupted at check · spent Ns\ncheck: pass\nEND · spent Ns\n",
        "",
    )
    assert (project / "ran").exists()
    wait_until_process_group_ends(int(spawn_pid_file.read_text()))


def test_an_interrupt_ends_the_child_of_a_spawn_that_exits_before_the_cancellation(
    project: Path, capsys: pytest.CaptureFixture[str], pid_files_to_kill: list[Path]
) -> None:
    def raise_keyboard_interrupt_after_the_spawn_exits(signal_number: int, frame: object) -> None:
        time.sleep(START_DELAY_SECONDS)
        raise KeyboardInterrupt

    write_workflow(
        project,
        "minimal",
        {"nodes.check.command": "sh -c 'echo $$ > spawn.pid; sleep 60 & kill -INT $PPID'"},
    )
    spawn_pid_file = project / "spawn.pid"
    workflow = load_workflow("minimal", Path())
    pid_files_to_kill.append(spawn_pid_file)
    signal.signal(signal.SIGINT, raise_keyboard_interrupt_after_the_spawn_exits)
    with pytest.raises(KeyboardInterrupt):
        run_workflow("minimal", workflow, "input", Path())
    assert read_masked_output(capsys) == ("interrupted at check · spent Ns\n", "")
    wait_until_process_group_ends(int(spawn_pid_file.read_text()))


@pytest.mark.parametrize(
    ("workflow_name", "node_keys", "stop_node", "interrupted_start"),
    [
        pytest.param("minimal", ["nodes.check.command"], "check", 1, id="node_run"),
        pytest.param(
            "sleeps",
            ["nodes.slow.command", "nodes.slower.command"],
            "checks",
            2,
            id="fanned_out_node_runs",
        ),
    ],
)
def test_run_starts_no_node_command_after_an_interrupt_during_the_start_of_a_thread(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    workflow_name: str,
    node_keys: list[str],
    stop_node: str,
    interrupted_start: int,
) -> None:
    write_workflow(project, workflow_name, dict.fromkeys(node_keys, "touch ran"))
    workflow = load_workflow(workflow_name, Path())
    started_threads = interrupt_the_start_of_a_thread(monkeypatch, interrupted_start)
    with pytest.raises(KeyboardInterrupt):
        run_workflow(workflow_name, workflow, "input", Path())
    for thread in started_threads:
        thread.join()
    assert read_masked_output(capsys) == (f"interrupted at {stop_node} · spent Ns\n", "")
    assert not (project / "ran").exists()


def test_an_interrupted_pi_node_run_counts_no_cost(
    project: Path, fake_pi: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "agents", {"defaults.harness": "pi"})
    write_agent(project, "planner", PLANNER_DEFINITION)
    priced_message = build_pi_message_end("Working.", cost=0.3)
    queue_responses(project, f"{priced_message}\tINTERRUPT")
    workflow = load_workflow("agents", Path())
    with pytest.raises(KeyboardInterrupt):
        run_workflow("agents", workflow, "input", Path())
    assert read_masked_output(capsys) == ("interrupted at plan · spent Ns\n", "")
    # The cut spawn reported its cost before the interrupt.
    assert read_node_run_file("plan#1", "stdout") == f"{priced_message}\n"
    journal = read_journal_events()
    assert [event for event in journal if event["event"] == "end"] == []
    stop_event = journal[-1]
    assert (stop_event["event"], stop_event["reason"], stop_event["node"]) == (
        "stop",
        "interrupted",
        "plan",
    )
    assert stop_event["spent_cost"] == 0.0
    state = read_project_state()
    assert state["stopped"] == "interrupted"
    assert state["spent_cost"] == 0.0
    assert "sessions" not in state
    assert "session_costs" not in state


def test_an_interrupt_cancels_every_fanned_out_spawn(
    project: Path, capsys: pytest.CaptureFixture[str], pid_files_to_kill: list[Path]
) -> None:
    pid_files = write_sleeping_fan_out_project(project)
    workflow = load_workflow("sleeps", Path())
    send_signal_when_every_file_exists(pid_files, signal.SIGINT)
    pid_files_to_kill.extend(pid_files)
    with pytest.raises(KeyboardInterrupt):
        run_workflow("sleeps", workflow, "input", Path())
    assert read_masked_output(capsys) == (
        "interrupted at checks · spent Ns\n",
        "",
    )
    for pid_file in pid_files:
        wait_until_process_group_ends(int(pid_file.read_text()))
    assert not is_run_lock_held(Path())
    stop_event = read_journal_events()[-1]
    assert (stop_event["event"], stop_event["reason"], stop_event["node"]) == (
        "stop",
        "interrupted",
        "checks",
    )
    assert read_project_state()["stopped"] == "interrupted"


def test_a_fan_out_refuses_its_spawns_after_the_spawns_in_progress_are_cancelled(
    project: Path, capsys: pytest.CaptureFixture[str], pid_files_to_kill: list[Path]
) -> None:
    write_workflow(
        project,
        "command_into_fan",
        {
            "nodes.prepare.command": "sh -c 'mkfifo .workgraph/run-state/typecheck#1.handoff; exit 1'",
            "nodes.lint.command": (
                "sh -c 'echo $$ > lint.part; mv lint.part lint.pid; kill -INT $PPID; sleep 60'"
            ),
            "nodes.typecheck.command": "touch ran",
        },
    )
    lint_pid_file = project / "lint.pid"
    workflow = load_workflow("command_into_fan", Path())
    read_fifo_when_process_group_ends(
        lint_pid_file, project / RUN_STATE_DIR / "typecheck#1.handoff"
    )
    pid_files_to_kill.append(lint_pid_file)
    with pytest.raises(KeyboardInterrupt):
        run_workflow("command_into_fan", workflow, "input", Path())
    assert read_masked_output(capsys) == (
        "prepare: fail\ninterrupted at checks · spent Ns\n",
        "",
    )
    assert not (project / "ran").exists()
    assert [
        event
        for event in read_journal_events()
        if event.get("map") is not None and event["event"] == "end"
    ] == []


def test_the_refusal_of_spawns_ends_with_the_fan_out(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project, "fan_of_one", {"nodes.lint.command": "sh -c 'kill -INT $PPID; sleep 60'"}
    )
    interrupted_workflow = load_workflow("fan_of_one", Path())
    with pytest.raises(KeyboardInterrupt):
        run_workflow("fan_of_one", interrupted_workflow, "input", Path())
    write_workflow(project, "fan_of_one", {"nodes.lint.command": "touch ran"})
    workflow = load_workflow("fan_of_one", Path())
    run_workflow("fan_of_one", workflow, "input", Path(), discard_stopped_run=True)
    assert read_masked_output(capsys) == (
        "interrupted at checks · spent Ns\nchecks/lint: pass\nchecks: pass\nEND · spent Ns\n",
        "",
    )
    assert (project / "ran").exists()


def test_a_reader_sees_the_previous_state_until_the_run_replaces_it(
    project: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    replace_file = os.replace
    states_read_during_replace: list[dict[str, Any] | None] = []

    def read_state_then_replace(source: str, destination: Path) -> None:
        states_read_during_replace.append(read_state(Path()))
        replace_file(source, destination)

    write_workflow(project, "minimal")
    workflow = load_workflow("minimal", Path())
    monkeypatch.setattr(os, "replace", read_state_then_replace)
    run_workflow("minimal", workflow, "input", Path())
    assert read_masked_output(capsys) == ("check: pass\nEND · spent Ns\n", "")
    [run_record] = list_run_records()
    state_at_check = {
        "workflow": "minimal",
        "input": "input",
        "node": "check",
        "visits": {},
        "budget": {},
        "variables": {},
        "visit_budgets": {},
        "run_record": str(run_record),
    }
    state_after_check = {
        **state_at_check,
        "spent_time": 0.0,
        "spent_cost": 0.0,
        "node_runs": {"check": 1},
    }
    assert states_read_during_replace == [
        None,
        state_at_check,
        state_after_check,
        {
            **state_after_check,
            "node": "END",
            "visits": {"check": 1},
            "spent_time": ANY_SPENT_SECONDS,
        },
    ]


def test_a_failed_replace_keeps_the_previous_state_and_leaves_no_temporary_file(
    project: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    replace_file = os.replace
    replace_calls: list[str] = []

    def fail_the_second_replace(source: str, destination: Path) -> None:
        replace_calls.append(source)
        if len(replace_calls) == 2:
            raise OSError("disk failure")
        replace_file(source, destination)

    write_workflow(project, "minimal")
    workflow = load_workflow("minimal", Path())
    monkeypatch.setattr(os, "replace", fail_the_second_replace)
    with pytest.raises(OSError) as error_info:
        run_workflow("minimal", workflow, "input", Path())
    assert str(error_info.value) == "disk failure"
    assert read_masked_output(capsys) == ("", "")
    [run_record] = list_run_records()
    assert read_state(Path()) == {
        "workflow": "minimal",
        "input": "input",
        "node": "check",
        "visits": {},
        "budget": {},
        "variables": {},
        "visit_budgets": {},
        "run_record": str(run_record),
    }
    assert list_file_names(RUN_STATE_DIR) == ["state.json"]


def test_a_command_node_run_in_a_container_receives_its_variables_and_leaves_no_memfd_open(
    project: Path,
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    remove_project_containers: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("WG_HOST_SOURCE", "host source value")
    write_user_configuration(
        home, "podman", {"variables": VARIABLE_ENTRY_WITH_A_LITERAL_AND_A_RENAMED_HOST_VARIABLE}
    )
    workflow = load_command_workflow(project, "printenv WG_LITERAL WG_RENAMED", ["probe-variables"])
    run_workflow("command_with_access", workflow, "input", Path())
    assert read_masked_output(capsys) == ("check: pass\nEND · spent Ns\n", "")
    assert read_node_run_file("check#1", "stdout") == "literal value\nhost source value\n"
    assert read_node_run_file("check#1", "stderr") == ""
    assert list_memfd_descriptors() == set()
    assert not (RUN_STATE_DIR / "check#1.home").exists()


def test_run_leaves_no_memfd_open_after_an_interrupt_during_the_start_of_a_thread(
    project: Path,
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    remove_project_containers: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("WG_HOST_SOURCE", "host source value")
    write_user_configuration(
        home, "podman", {"variables": VARIABLE_ENTRY_WITH_A_LITERAL_AND_A_RENAMED_HOST_VARIABLE}
    )
    workflow = load_command_workflow(project, "printenv WG_LITERAL WG_RENAMED", ["probe-variables"])
    started_threads = interrupt_the_start_of_a_thread(monkeypatch, 1)
    with pytest.raises(KeyboardInterrupt):
        run_workflow("command_with_access", workflow, "input", Path())
    for thread in started_threads:
        thread.join()
    assert read_masked_output(capsys) == ("interrupted at check · spent Ns\n", "")
    assert list_memfd_descriptors() == set()


@pytest.mark.parametrize(
    ("workflow_name", "overrides", "expected_output"),
    [
        pytest.param(
            "agents",
            {"defaults.access": [*AGENT_CONTAINER_ACCESS, "nested"]},
            "plan: done\nEND · spent Ns\n",
            id="agent",
        ),
        pytest.param(
            "command_with_access",
            {"nodes.check.access": ["nested"]},
            "check: pass\nEND · spent Ns\n",
            id="command",
        ),
        pytest.param(
            "script_with_access",
            {"nodes.check.access": ["nested"]},
            "check: pass\nEND · spent Ns\n",
            id="script",
        ),
    ],
)
def test_the_spawn_of_each_node_kind_in_a_container_passes_its_seccomp_profile_before_the_other_security_options(  # noqa: E501
    project: Path,
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fake_claude: None,
    remove_project_containers: None,
    capsys: pytest.CaptureFixture[str],
    workflow_name: str,
    overrides: dict[str, object],
    expected_output: str,
) -> None:
    podman_log = install_logging_wrapper(tmp_path, monkeypatch, "podman")
    init_repository(project)
    write_user_configuration(
        home,
        "podman",
        {
            "podman.selinux": "disabled",
            "mounts": set_up_agent_container_mounts("claude", tmp_path / "claude-home"),
            "containers": {"nested": {"unmask_proc": True}},
        },
    )
    write_script(project, "probe.py", "#!/bin/sh\ntrue\n")
    queue_responses(project, build_outcome_response("done"))
    workflow = write_and_load_workflow(project, workflow_name, overrides)
    run_workflow(workflow_name, workflow, "input", Path())
    assert read_masked_output(capsys) == (expected_output, "")
    [podman_run_arguments] = list_podman_run_calls(podman_log)
    seccomp_option, *other_security_options = list_option_values(
        podman_run_arguments, "--security-opt"
    )
    assert re.fullmatch(r"seccomp=/dev/fd/\d+", seccomp_option)
    assert other_security_options == ["label=disable", "unmask=/proc/*"]


def test_a_run_in_podman_journals_what_it_skips_and_removes_before_its_first_node_run(
    project: Path,
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    remove_project_containers: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("WG_MISSING", raising=False)
    missing_source = tmp_path / "missing"
    write_user_configuration(
        home,
        "podman",
        {
            "mounts": {"cache": {"source": str(missing_source), "mode": "ro", "optional": True}},
            "variables": {
                "token": {"optional": True, "set": {"WG_TOKEN": {"source": "WG_MISSING"}}}
            },
        },
    )
    workflow = load_command_workflow(project, "true", ["cache", "token"])
    leftover_container_name = start_labelled_container(
        os.path.realpath(project), node_run_name="check#1"
    )
    run_workflow("command_with_access", workflow, "input", Path())
    assert read_masked_output(capsys) == ("check: pass\nEND · spent Ns\n", "")
    events = read_journal_events()
    assert [event["event"] for event in events] == [
        "run",
        "mount_skipped",
        "variable_skipped",
        "container_removed",
        "start",
        "end",
        "stop",
    ]
    assert events[1:4] == [
        {"event": "mount_skipped", "mount": "cache", "source": str(missing_source)},
        {
            "event": "variable_skipped",
            "entry": "token",
            "variable": "WG_TOKEN",
            "source": "WG_MISSING",
        },
        {"event": "container_removed", "container": leftover_container_name, "node_run": "check#1"},
    ]
    assert list_run_containers(project) == []


def test_an_interrupt_removes_the_container_of_a_command_node_run(
    project: Path,
    home: Path,
    tmp_path: Path,
    remove_project_containers: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    write_user_configuration(
        home,
        "podman",
        {
            "mounts": {
                "data": {"source": str(source), "mode": "rw", "destination": READ_WRITE_DESTINATION}
            }
        },
    )
    workflow = load_command_workflow(
        project, f"sh -c 'touch {READ_WRITE_DESTINATION}/started; exec sleep 60'", ["data"]
    )
    send_signal_when_every_file_exists([source / "started"], signal.SIGINT)
    with pytest.raises(KeyboardInterrupt):
        run_workflow("command_with_access", workflow, "input", Path())
    assert read_masked_output(capsys) == ("interrupted at check · spent Ns\n", "")
    assert list_run_containers(project) == []
    assert not (RUN_STATE_DIR / "check#1.home").exists()
    assert read_project_state()["stopped"] == "interrupted"


def test_a_node_run_with_hosts_gets_a_proxy_that_journals_a_denial_and_closes_with_the_spawn(
    project: Path,
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    remove_project_containers: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    podman_log = install_logging_wrapper(tmp_path, monkeypatch, "podman")
    write_user_configuration(home, "podman", {"networks": {"web": {"hosts": ["pinned.invalid"]}}})
    # The command prints the proxy URL, then the status line of a CONNECT to a host outside the rule.
    workflow = load_command_workflow(
        project,
        """bash -c 'echo "$HTTPS_PROXY"; exec 3<>"/dev/tcp/127.0.0.1/${HTTPS_PROXY##*:}";"""
        """ printf "CONNECT denied.invalid:443 HTTP/1.1\\r\\n\\r\\n" >&3; head -n 1 <&3'""",
        ["web"],
    )
    run_workflow("command_with_access", workflow, "input", Path())
    assert read_masked_output(capsys) == ("check: pass\nEND · spent Ns\n", "")
    assert read_node_run_file("check#1", "stderr") == ""
    proxy_url, status_line = read_node_run_file("check#1", "stdout").splitlines()
    proxy_url_match = re.fullmatch(r"http://127\.0\.0\.1:(\d+)", proxy_url)
    assert proxy_url_match is not None
    assert status_line == "HTTP/1.1 403 Forbidden"
    assert [event for event in read_journal_events() if event["event"] == "network_denied"] == [
        {"event": "network_denied", "node": "check#1", "host": "denied.invalid", "port": 443}
    ]
    with pytest.raises(ConnectionRefusedError):
        socket.create_connection(("127.0.0.1", int(proxy_url_match.group(1))), timeout=5)
    assert not find_logged_hooks_directory(podman_log).exists()


def test_a_node_run_with_hosts_without_ip_on_path_is_a_spawn_failure(
    project: Path,
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    remove_project_containers: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_user_configuration(home, "podman", {"networks": {"web": {"hosts": ["pinned.invalid"]}}})
    workflow = load_command_workflow(project, "true", ["web"])
    monkeypatch.setenv("PATH", build_podman_only_path(tmp_path))
    assert_run_ends_with_spawn_failure(
        workflow, capsys, "node 'check': spawn failure: a node run with hosts needs ip on PATH"
    )


def test_a_host_entry_port_that_is_a_loopback_port_is_a_spawn_failure_naming_the_lowest_one(
    project: Path, home: Path, remove_project_containers: None, capsys: pytest.CaptureFixture[str]
) -> None:
    network_with_two_conflicting_ports = {
        "hosts": ["pinned.invalid:9090", "pinned.invalid:8080"],
        "loopback_ports": [9090, 8080],
    }
    write_user_configuration(
        home, "podman", {"networks": {"web": network_with_two_conflicting_ports}}
    )
    workflow = load_command_workflow(project, "true", ["web"])
    assert_run_ends_with_spawn_failure(
        workflow,
        capsys,
        "node 'check': spawn failure: host entry port 8080 is a loopback port of the node run",
    )


def test_a_command_node_run_in_a_container_finds_each_missing_read_only_path_as_an_empty_directory_that_it_cannot_write(  # noqa: E501
    project: Path, home: Path, remove_project_containers: None, capsys: pytest.CaptureFixture[str]
) -> None:
    init_repository(project)
    write_user_configuration(
        home,
        "podman",
        {
            "mounts": {
                "guarded": {
                    "source": "@tree",
                    "mode": "rw",
                    "readonly": ["absent", "missing/inner"],
                }
            }
        },
    )
    workflow = load_command_workflow(
        project,
        "sh -c '! touch absent/probe && ! rmdir absent && test -d absent"
        " && ! touch missing/inner/probe && ! mv missing renamed && touch missing/sibling'",
        ["guarded"],
    )
    run_workflow("command_with_access", workflow, "input", Path())
    assert read_masked_output(capsys) == ("check: pass\nEND · spent Ns\n", "")
    for created_directory in (project / "absent", project / "missing" / "inner"):
        assert created_directory.is_dir()
        assert list(created_directory.iterdir()) == []
        assert os.stat(created_directory).st_uid == os.getuid()
    assert (project / "missing" / "sibling").exists()
    assert not (project / "renamed").exists()


def test_a_read_only_path_that_is_a_symbolic_link_is_a_spawn_failure_before_the_checks_of_a_node_run_with_hosts(  # noqa: E501
    project: Path,
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    remove_project_containers: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source = tmp_path / "source"
    (source / "directory").mkdir(parents=True)
    (source / "linked").symlink_to(source / "directory")
    podman_log = install_logging_wrapper(tmp_path, monkeypatch, "podman")
    write_user_configuration(
        home,
        "podman",
        {
            "mounts": {
                "data": {
                    "source": str(source),
                    "destination": READ_WRITE_DESTINATION,
                    "mode": "rw",
                    "readonly": ["linked"],
                }
            },
            "networks": {"web": {"hosts": ["pinned.invalid:8080"], "loopback_ports": [8080]}},
        },
    )
    workflow = load_command_workflow(project, "true", ["data", "web"])
    assert_run_ends_with_spawn_failure(
        workflow,
        capsys,
        f"node 'check': spawn failure: mount 'data': read-only path linked:"
        f" {source}/linked is a symbolic link",
    )
    assert list_podman_run_calls(podman_log) == []


def test_a_host_entry_port_that_is_the_proxy_port_is_a_spawn_failure_and_closes_the_proxy(
    project: Path,
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    remove_project_containers: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with socket.create_server(("127.0.0.1", 0)) as proxy_listener:
        proxy_port = proxy_listener.getsockname()[1]
        write_user_configuration(
            home, "podman", {"networks": {"web": {"hosts": [f"pinned.invalid:{proxy_port}"]}}}
        )
        workflow = load_command_workflow(project, "true", ["web"])
        # The proxy of the run gets the listener that the test binds.
        monkeypatch.setattr(socket, "create_server", lambda address: proxy_listener)
        assert_run_ends_with_spawn_failure(
            workflow,
            capsys,
            f"node 'check': spawn failure: host entry port {proxy_port} is the proxy port",
        )
        with pytest.raises(ConnectionRefusedError):
            socket.create_connection(("127.0.0.1", proxy_port), timeout=5)


@pytest.mark.parametrize(
    ("command", "reason"),
    [
        pytest.param("workgraph-no-such-cmd", "No such file or directory", id="catatonit"),
        pytest.param("sh -c 'echo \"Error: probe\" >&2; exit 125'", "probe", id="podman"),
    ],
)
def test_a_container_start_failure_on_the_first_stderr_line_is_a_spawn_failure(
    project: Path,
    home: Path,
    remove_project_containers: None,
    capsys: pytest.CaptureFixture[str],
    command: str,
    reason: str,
) -> None:
    write_user_configuration(home, "podman")
    workflow = load_command_workflow(project, command, [])
    assert_run_ends_with_spawn_failure(workflow, capsys, f"node 'check': spawn failure: {reason}")


def test_a_command_that_fails_in_a_container_hands_off_its_exit_code_and_output(
    project: Path, home: Path, remove_project_containers: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_user_configuration(home, "podman")
    workflow = load_command_workflow(project, "sh -c 'echo broken >&2; exit 1'", [])
    run_workflow("command_with_access", workflow, "input", Path())
    assert read_masked_output(capsys) == ("check: fail\nEND · spent Ns\n", "")
    [run_record] = list_run_records()
    end_event = find_event(Path(), "check#1", "end")
    assert end_event["outcome"] == "fail"
    assert end_event["handoff"] == (
        "sh -c 'echo broken >&2; exit 1'\n"
        "exit 1 -> fail\n"
        f"{run_record / 'check#1.stdout'}\n"
        f"{run_record / 'check#1.stderr'}\n"
        "\n"
        "stderr:\n"
        "broken"
    )


def test_a_codex_agent_node_run_in_a_container_reads_its_outcome_schema_and_cannot_write_it(
    project: Path,
    home: Path,
    tmp_path: Path,
    fake_codex: None,
    remove_project_containers: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    init_repository(project)
    harness_script = (
        'for argument in "$@"; do '
        'if [ "$previous" = --output-schema ]; then schema="$argument"; fi; '
        'previous="$argument"; done; '
        'cat "$schema" > schema.txt; '
        'if { echo x >> "$schema"; } 2>/dev/null; then echo written; else echo refused; fi'
        " > schema-write.txt; "
        'exec codex "$@"'
    )
    write_user_configuration(
        home,
        "podman_harnesses",
        {
            "harnesses": {"codex": ["sh", "-c", harness_script, "sh"]},
            "mounts": set_up_agent_container_mounts("codex", tmp_path / "codex-home"),
        },
    )
    queue_responses(project, build_codex_response("done"))
    workflow = write_and_load_workflow(
        project,
        "agents",
        {
            "defaults.harness": "codex",
            "defaults.codex.model": "gpt-5.6-sol",
            "defaults.access": AGENT_CONTAINER_ACCESS,
        },
    )
    run_workflow("agents", workflow, "issue #9", Path())
    assert read_masked_output(capsys) == ("plan: done\nEND · spent Ns\n", "")
    assert read_spawn_prompts(project, "codex") == ["issue #9"]
    assert read_node_run_file("plan#1", "stderr") == ""
    assert json.loads((project / "schema.txt").read_text()) == {
        "type": "object",
        "properties": {
            "outcome": {"enum": ["done"]},
            "handoff": {
                "type": ["string", "null"],
                "description": "Optional free text delivered to the next node of the workflow.",
            },
        },
        "required": ["outcome", "handoff"],
        "additionalProperties": False,
    }
    assert (project / "schema-write.txt").read_text() == "refused\n"

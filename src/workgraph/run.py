"""Run a workflow of agent, command, map, gate, and steer nodes."""

import collections
import copy
import fcntl
import json
import os
import queue
import re
import secrets
import shlex
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import termios
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import ExitStack, contextmanager, nullcontext, suppress
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from types import FrameType
from typing import IO, Any, NamedTuple, NoReturn, cast

from rich.console import Console
from rich.text import Text

from workgraph.git import (
    read_head,
    read_repository_name,
    read_run_git_directory,
    read_working_tree_git_directory,
)
from workgraph.harness.harness import (
    AgentInvocation,
    FileArgument,
    Harness,
    InteractiveInvocation,
    NodeFailure,
    find_harness,
    read_last_value,
    resolve_default_home,
    split_at_newlines,
)
from workgraph.sandboxing.proxy import ConnectProxy, resolve_pinned_addresses, start_connect_proxy
from workgraph.sandboxing.sandboxing import (
    NODE_RUN_FILE_VARIABLES,
    LeftoverContainer,
    SandboxingError,
    SkippedVariable,
    build_podman_argv,
    build_prepared_mounts,
    check_podman_on_path,
    create_env_file,
    create_home_directory,
    create_read_only_path_mount_points,
    create_seccomp_profile_file,
    find_home_mount_source,
    is_proc_unmasked,
    list_container_mounts,
    list_entry_variables,
    list_home_variables,
    list_proxy_variables,
    merge_network_rules,
    remove_container,
    remove_leftover_containers,
    resolve_run_mount_source,
    run_start_check,
    write_network_hook_file,
)
from workgraph.user_configuration import (
    Mount,
    NetworkRule,
    UserConfiguration,
    load_user_configuration,
    read_prepare_command,
)
from workgraph.workflow import (
    COMPARISON_OPERATORS,
    CONTINUE,
    END,
    FAILURE,
    SPENT_AMOUNT_NAMES,
    Comparison,
    NodeDefinition,
    OutcomeCondition,
    OutcomeEntry,
    TransitionEntry,
    ValueChange,
    WorkflowDefinition,
    WorkflowError,
    describe_missing_agent_definition,
    find_agent_definition_file,
    find_node_kind,
    load_workflow,
    parse_value_change,
    resolve_access,
    resolve_agent_settings,
    split_value_name,
)

_RUN_STATE_DIR = Path(".workgraph") / "run-state"
_STATE_FILE = _RUN_STATE_DIR / "state.json"
JOURNAL_FILE_NAME = "journal.jsonl"
WORKFLOW_FILE_NAME = "workflow.toml"
_DEFAULT_REPOSITORY_FOLDER = "default"
RUN_ID_TIME_FORMAT = "%Y%m%dT%H%M%SZ"
RUN_ID_PATTERN = re.compile(r"(\d{8}T\d{6}Z)-.+-[0-9a-f]{4}")
_LOCK_FILE = Path(".workgraph") / "run.lock"
_LOCK_RETRY_TIMEOUT_SECONDS = 1.0
_LOCK_RETRY_INTERVAL_SECONDS = 0.05
_HARD_LIMIT_SIGINT_WAIT_SECONDS = 5.0
_FUTURE_WAIT_INTERVAL_SECONDS: float = 0.05
# The time after the first SIGINT at which a take-over kills a harness that never clears ISIG.
_TAKE_OVER_SIGINT_TIMEOUT_SECONDS: float = 5.0
_TAKE_OVER_POLL_INTERVAL_SECONDS: float = 0.05
_COMMAND_HANDOFF_OUTPUT_LINE_LIMIT = 100
# The parts of the stderr line of catatonit, the init process of a container.
_CATATONIT_LINE_PREFIX = "ERROR (catatonit:"
_CATATONIT_EXEC_FAILURE_MARKER = "failed to exec pid1: "
# The exit codes of podman on its own errors, and the prefix of its stderr line.
_PODMAN_ERROR_EXIT_CODES = (125, 126, 127)
_PODMAN_ERROR_LINE_PREFIX = "Error: "
# The limits of [budget] and the spent amount that each one bounds, in the order of the check.
_LIMIT_SPENT_AMOUNTS = (
    ("time_hard", "spent_time"),
    ("time_soft", "spent_time"),
    ("cost", "spent_cost"),
)
_OUTCOME_REQUEST_MESSAGE = (
    "workgraph received no outcome from your last run of this node. "
    "Either your last message was not the outcome report, "
    "or the harness stopped background work that still ran after your last message. "
    "Check the state of your work, and complete it when it is not complete. "
    "Wait until all your background work has ended. Then report your outcome."
)
_PATH_PLACEHOLDER_READERS: dict[str, Callable[[Path], Path | None]] = {
    "{run_git_directory}": read_run_git_directory,
    "{working_tree_git_directory}": read_working_tree_git_directory,
}
_PATH_PLACEHOLDER_PATTERN = re.compile("|".join(map(re.escape, _PATH_PLACEHOLDER_READERS)))

# Secondary text style.
GREY = "grey66"

_JOURNAL_LOCK = threading.Lock()
_STATE_LOCK = threading.RLock()


class _SpawnContainer(NamedTuple):
    """The container of a podman spawn and the environment of its podman process."""

    name: str
    env: dict[str, str] | None


_PROCESSES_IN_PROGRESS: dict[subprocess.Popen[bytes], _SpawnContainer | None] = {}
_PROCESSES_IN_PROGRESS_LOCK = threading.Lock()
_PROCESSES_REFUSED = threading.Event()


@dataclass(frozen=True)
class _NodeRunResult:
    """What a node run produced: its outcome entry, its handoff, its USD cost, and its agent session.

    Only an agent node run has a session.
    """

    outcome: OutcomeEntry
    handoff: str | None
    cost: float
    session: str | None = None


@dataclass(frozen=True)
class _Branch:
    """A branch of a map node in one map node run.

    handoff is the one that the map node received. instruction is the one of the run state at the
    start of the map node run. spent_time_at_start is the spent time at that moment, and
    started_monotonic is the monotonic clock at that moment. store_at_start is the store at the
    start of the fan-out, and other_branch_slots holds the slots that the nodes of the other
    branches write.
    """

    map_name: str
    first_node: str
    handoff: tuple[str, str] | None
    instruction: str | None
    spent_time_at_start: float
    started_monotonic: float
    store_at_start: dict[str, str]
    other_branch_slots: frozenset[str]

    def compute_spent_time(self) -> float:
        """Return the spent time at this moment."""
        return self.spent_time_at_start + time.monotonic() - self.started_monotonic


@dataclass(frozen=True)
class _BranchSummary:
    """What a map node reads of a branch: its outcome, its USD cost, and its handoff block.

    The outcome name of a branch that a failed node run ended is FAILURE. was_killed is true when
    the hard limit killed a node run of the branch, and was_stopped is true when a budget keeps the
    branch from starting its next node.
    """

    outcome_name: str
    was_killed: bool
    cost: float
    handoff_block: str
    was_stopped: bool = False


@dataclass(frozen=True)
class _RunContext:
    """The workflow, the run state, the target directory, the run record, and the configuration."""

    workflow: WorkflowDefinition
    state: dict[str, Any]
    directory: Path
    run_record: Path
    user_configuration: UserConfiguration


@dataclass(frozen=True)
class _TakeOver:
    """The harness command and the interactive invocation of a take-over.

    preceding_lines holds the printed lines that precede the shell line.
    """

    preceding_lines: list[str]
    target_directory: str
    home_variable: tuple[str, str] | None
    harness_command: list[str]
    harness: Harness
    invocation: InteractiveInvocation


@dataclass
class _ReceivedSignals:
    """The signals that workgraph receives while the harness of a take-over runs."""

    first_sigint_time: float | None = None
    is_termination_requested: bool = False


class RunInProgress(Exception):
    """Another run holds the target directory; only one run may."""


class StoppedRunExists(Exception):
    """A stopped run is in the directory; run refuses to wipe its run state directory."""


class NothingToResume(Exception):
    """There is no stopped run to resume."""


class Park(Exception):
    """A gate node or a steer node waits for the human; the run stops."""


class BudgetStop(Exception):
    """A reached budget stops the run, and no budget transition applies."""


class DecisionError(Exception):
    """The resume flags do not fit the stopped run."""


class RecordError(Exception):
    """The run record does not hold what the command asks for."""


class PrepareCommandError(Exception):
    """The prepare command cannot start, exits with a code other than 0, or ends by a signal."""


class _NoOutcomeFailure(NodeFailure):
    """A spawn exited with code 0 and reported no outcome of the node."""


class _BudgetFailure(NodeFailure):
    """A reached budget ended the node run without an outcome."""

    def __init__(self, message: str, reached_budget: str, cost: float) -> None:
        super().__init__(message, cost)
        self.reached_budget = reached_budget


class _HardLimitFailure(_BudgetFailure):
    """The hard limit killed the node run, or a fanned-out node run of the map node run."""

    def __init__(self, message: str, cost: float = 0.0) -> None:
        super().__init__(message, "budget.time_hard", cost)


def run_workflow(
    workflow_name: str,
    workflow: WorkflowDefinition,
    run_input: str,
    directory: Path,
    discard_stopped_run: bool = False,
) -> None:
    """Run the workflow from its start node until END or a stop.

    A path placeholder without a value in an argument list of an agent node raises WorkflowError
    before the lock.
    Takes the lock on _LOCK_FILE in directory and holds it for the whole run; one run per
    directory. Inside the lock, it first runs the prepare command of the home configuration
    file, which raises PrepareCommandError on a failure. It then reads the configuration files of
    the target, invocation, and home levels and checks podman on PATH with sandboxing "podman".
    A run then wipes the run state directory when the previous run reached END or has no state
    file, or when discard_stopped_run is true. Otherwise run_workflow raises StoppedRunExists and
    keeps the run state directory; a malformed state file raises RecordError and the run state
    directory stays. An invalid configuration file raises UserConfigurationError, and a missing podman
    raises SandboxingError, before the check of the run state. A failed start check raises
    SandboxingError before the run record exists, and a failed listing or removal of a
    leftover container does the same. A failed creation of the run record raises RecordError
    before the wipe. A failed build of a prepared mount raises SandboxingError after the wipe,
    before the run event.
    Writes the run record, which holds the journal, the copy of the workflow file, and one
    output file per stream per node run. Writes _STATE_FILE, which names the run record, before
    the first node run and after each node run.
    Prints one progress line per node run and ends on the stop line.
    """
    _check_path_placeholders(workflow_name, workflow, directory)
    state: dict[str, Any] = {
        "workflow": workflow_name,
        "input": run_input,
        "node": workflow["start"],
        "visits": {},
        "budget": dict(workflow["budget"]),
        "variables": dict(workflow["variables"]),
        "visit_budgets": _collect_visit_budgets(workflow),
    }
    with _lock(directory):
        _run_prepare_command(directory)
        user_configuration = _load_user_configuration_for_run(directory)
        previous_state = None if discard_stopped_run else read_state(directory)
        if previous_state is not None and previous_state["node"] != END:
            raise StoppedRunExists(
                f"a run is stopped at {previous_state['node']};"
                " resume it, or pass --discard to start a new run"
            )
        user_configuration, skipped_mounts, skipped_variables = _check_start_when_sandboxed(
            workflow_name, workflow, user_configuration, directory
        )
        removed_containers = _remove_leftover_containers_when_sandboxed(
            user_configuration, directory
        )
        repository_name = read_repository_name(directory)
        run_record = _create_run_record(
            workflow_name,
            workflow,
            repository_name or _DEFAULT_REPOSITORY_FOLDER,
            user_configuration.run_records_directory,
        )
        _wipe_run_state_directory(directory)
        (directory / _RUN_STATE_DIR).mkdir()
        build_prepared_mounts(user_configuration.mounts)
        _append_journal_event(
            run_record,
            "run",
            workflow=workflow_name,
            input=run_input,
            start=workflow["start"],
            directory=os.path.abspath(directory),
            **({} if repository_name is None else {"repository": repository_name}),
        )
        state["run_record"] = str(run_record)
        _save_state(state, directory)
        _append_sandboxing_events(run_record, skipped_mounts, skipped_variables, removed_containers)
        run_context = _build_run_context(workflow, state, directory, user_configuration)
        _run_nodes(run_context, stop_node=state["node"])


def _create_run_record(
    workflow_name: str,
    workflow: WorkflowDefinition,
    repository_folder: str,
    run_records_directory: str,
) -> Path:
    """Create the run record of a new run, copy the workflow file into it, and return its path.

    It raises RecordError when the folder exists, when the creation of the folder fails, or when the copy fails.
    """
    run_id = "-".join(
        [
            datetime.now(UTC).strftime(RUN_ID_TIME_FORMAT),
            workflow_name.replace("/", "_"),
            secrets.token_hex(2),
        ]
    )
    run_record = Path(run_records_directory) / repository_folder / run_id
    try:
        run_record.parent.mkdir(parents=True, exist_ok=True)
        run_record.mkdir()
        _copy_workflow_file(workflow, run_record)
    except OSError as error:
        raise RecordError(f"cannot create the run record {run_record}: {error.strerror}") from None
    return run_record


def _copy_workflow_file(workflow: WorkflowDefinition, run_record: Path) -> None:
    """Copy the workflow file to WORKFLOW_FILE_NAME in the run record, replacing any copy."""
    shutil.copyfile(workflow["path"], run_record / WORKFLOW_FILE_NAME)


def _wipe_run_state_directory(directory: Path) -> None:
    """Remove _RUN_STATE_DIR in directory, also a directory that lacks the owner write bit."""

    def retry_with_writable_parent(
        failed_function: Callable[[str], object], failed_path: str, error: BaseException
    ) -> None:
        if isinstance(error, PermissionError):
            parent = Path(failed_path).parent
            parent.chmod(parent.stat().st_mode | stat.S_IWUSR)
            failed_function(failed_path)

    shutil.rmtree(directory / _RUN_STATE_DIR, onexc=retry_with_writable_parent)


def _format_exit_failure(process_label: str, exit_code: int) -> str | None:
    """Return the failure line of a process with the return code, or None for the code 0."""
    if exit_code < 0:
        try:
            signal_name = signal.Signals(-exit_code).name
        except ValueError:
            signal_name = f"signal {-exit_code}"
        return f"{process_label} was ended by {signal_name}"
    if exit_code:
        return f"{process_label} exited with code {exit_code}"
    return None


def _run_prepare_command(directory: Path) -> None:
    """Run the prepare command of the home configuration file, when it is set.

    The command runs on the host in its own process group, in the directory and with the absolute
    path of the directory as its last argument. It gets the environment of workgraph and no stdin,
    and it writes its stdout and stderr to the stderr of workgraph. An interrupt cancels it before
    _run_prepare_command raises KeyboardInterrupt. It raises PrepareCommandError when the command
    cannot start or does not exit with the code 0.
    """
    prepare_command = read_prepare_command(directory)
    if prepare_command is None:
        return
    executable = prepare_command[0]
    started_processes: list[subprocess.Popen[bytes]] = []

    def start_and_wait() -> int:
        process = _start_registered_process(
            [*prepare_command, os.path.abspath(directory)],
            directory,
            env=None,
            stdin=subprocess.DEVNULL,
            stdout=2,
            stderr=None,
            pass_fds=(),
            spawn_container=None,
        )
        started_processes.append(process)
        return process.wait()

    try:
        exit_code = _call_in_spawn_thread(start_and_wait)
    except (OSError, ValueError) as error:
        reason = error.strerror if isinstance(error, OSError) else str(error)
        raise PrepareCommandError(
            f"cannot start the prepare command {executable}: {reason}"
        ) from error
    finally:
        _unregister_processes(started_processes)
    failure_line = _format_exit_failure(f"the prepare command {executable}", exit_code)
    if failure_line is not None:
        raise PrepareCommandError(failure_line)


def _load_user_configuration_for_run(directory: Path) -> UserConfiguration:
    """Merge the configuration files of the levels, then check podman on PATH with sandboxing "podman"."""
    user_configuration = load_user_configuration(directory)
    if user_configuration.sandboxing == "podman":
        check_podman_on_path()
    return user_configuration


def _check_start_when_sandboxed(
    workflow_name: str,
    workflow: WorkflowDefinition,
    user_configuration: UserConfiguration,
    directory: Path,
) -> tuple[UserConfiguration, dict[str, Mount], list[SkippedVariable]]:
    """Run the start check when the configuration files select podman.

    It returns the merged configuration with the resolved mounts, the resolved variable entries, the
    resolved harness commands, and the seccomp profile of the start check, the skipped mounts, and the
    skipped variables.
    With sandboxing "none", it returns the merged configuration as given, no skipped mount, and no
    skipped variable.
    """
    if user_configuration.sandboxing != "podman":
        return user_configuration, {}, []
    start_check_result = run_start_check(
        workflow_name,
        workflow,
        user_configuration,
        os.path.realpath(directory),
        os.path.abspath(directory / _RUN_STATE_DIR),
    )
    return (
        replace(
            user_configuration,
            mounts=start_check_result.resolved_mounts,
            resolved_variables=start_check_result.resolved_variables,
            seccomp_profile=start_check_result.seccomp_profile,
            harness_commands={
                **user_configuration.harness_commands,
                **start_check_result.resolved_harness_commands,
            },
        ),
        start_check_result.skipped_mounts,
        start_check_result.skipped_variables,
    )


def _remove_leftover_containers_when_sandboxed(
    user_configuration: UserConfiguration, directory: Path
) -> list[LeftoverContainer]:
    """Remove the leftover containers of directory when the configuration files select podman.

    With sandboxing "none", it removes no container and returns an empty list.
    """
    if user_configuration.sandboxing != "podman":
        return []
    return remove_leftover_containers(os.path.realpath(directory))


def _append_sandboxing_events(
    run_record: Path,
    skipped_mounts: dict[str, Mount],
    skipped_variables: list[SkippedVariable],
    removed_containers: list[LeftoverContainer],
) -> None:
    """Append the mount_skipped, variable_skipped, and container_removed events, in that order."""
    for mount_name, mount in skipped_mounts.items():
        _append_journal_event(run_record, "mount_skipped", mount=mount_name, source=mount.source)
    for skipped_variable in skipped_variables:
        _append_journal_event(
            run_record,
            "variable_skipped",
            entry=skipped_variable.entry,
            variable=skipped_variable.variable,
            source=skipped_variable.source,
        )
    for removed_container in removed_containers:
        _append_journal_event(
            run_record,
            "container_removed",
            container=removed_container.name,
            node_run=removed_container.node_run,
        )


def read_state(directory: Path) -> dict[str, Any] | None:
    """Read the run state from _STATE_FILE in directory; None when there is no state file.

    read_state raises RecordError when the file is not a JSON object with string workflow, node,
    and run_record.
    """
    path = directory / _STATE_FILE
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise RecordError(f"malformed run state at {path}: {error}") from None
    if not (
        isinstance(state, dict)
        and isinstance(state.get("workflow"), str)
        and isinstance(state.get("node"), str)
        and isinstance(state.get("run_record"), str)
    ):
        raise RecordError(
            f"malformed run state at {path}: expected a JSON object with string"
            ' "workflow", "node", and "run_record"'
        )
    return cast(dict[str, Any], state)


def get_run_record(state: dict[str, Any]) -> Path:
    """Return the run record that the state names."""
    return Path(state["run_record"])


def _load_state(directory: Path) -> dict[str, Any]:
    """Read the state of a resumable run.

    _load_state raises NothingToResume when no state file exists or the run reached END.
    _load_state raises RecordError for a malformed state file, and for a state that predates the
    current format.
    """
    state = read_state(directory)
    if state is None:
        raise NothingToResume(f"no run state at {directory / _STATE_FILE}; nothing to resume")
    if state["node"] == END:
        raise NothingToResume("the run reached END; nothing to resume")
    predates_current_format = state.get("stopped") == "escalation" or any(
        key not in state for key in ("budget", "variables", "visit_budgets")
    )
    if predates_current_format:
        raise RecordError(
            f"the run state at {directory / _STATE_FILE} predates the current format;"
            " start a new run with workgraph run --discard"
        )
    return state


def check_nodes_of_run_state(state: dict[str, Any], workflow: WorkflowDefinition) -> None:
    """Raise WorkflowError for the first node of the run state that the workflow does not declare.

    The order is the node, the sender of steer, and the node of continue.
    """
    node_names = [state["node"]]
    if "steer" in state:
        node_names.append(state["steer"]["sender"])
    if "continue" in state:
        node_names.append(state["continue"]["node"])
    for node_name in node_names:
        if node_name not in workflow["nodes"]:
            raise WorkflowError(
                f"{state['workflow']}: the workflow declares no node '{node_name}',"
                " which the stopped run needs; restore the node in the workflow file"
            )


def _load_stopped_run(directory: Path) -> tuple[dict[str, Any], Path, WorkflowDefinition]:
    """Return the state, the run record, and the workflow of the run that a resume continues.

    It raises WorkflowError for a node of the run state that the workflow does not declare.
    """
    state = _load_state(directory)
    run_record = get_run_record(state)
    if not run_record.is_dir():
        raise NothingToResume(f"no run record at {run_record}; nothing to resume")
    workflow = load_workflow(state["workflow"], directory)
    check_nodes_of_run_state(state, workflow)
    return state, run_record, workflow


def format_review_material(handoff: Sequence[str] | None) -> str:
    """Format the review material a park shows the human."""
    if handoff is None:
        return "No review material."
    source, text = handoff
    return f"Review material from {source}:\n{text}"


def format_removed_container(container: str, node_run: str | None) -> str:
    """Format the line of a removed leftover container."""
    node_run_text = "" if node_run is None else f" of {node_run}"
    return f"leftover container {container}{node_run_text} removed"


def format_duration(seconds: float) -> str:
    """Format whole seconds as 5s, 4m05s, or 2h30m."""
    whole_seconds = int(seconds)
    if whole_seconds < 60:
        return f"{whole_seconds}s"
    if whole_seconds < 3600:
        return f"{whole_seconds // 60}m{whole_seconds % 60:02d}s"
    return f"{whole_seconds // 3600}h{whole_seconds % 3600 // 60:02d}m"


def _format_spent_text(state: dict[str, Any]) -> str:
    """Format the spent amounts: ` · spent <t>`, then ` · $<c>` when the cost is non-zero."""
    text = f" · spent {format_duration(state.get('spent_time', 0))}"
    cost = round(state.get("spent_cost", 0), 2)
    return text + (f" · ${cost:.2f}" if cost else "")


def format_stop_line(
    state: dict[str, Any], stop_reason: str, park_text: str | None = None, sender: str | None = None
) -> Text:
    """Format the stop as one line: END, or `<reason> at <node>`, then the spent amounts.

    park_text is the question of the gate node or the text of the steer node that a parked run
    stopped at, and sender is the sender of the park at a steer node.
    """
    node_name = state["node"]
    match stop_reason:
        case "end":
            head, style = END, "green"
        case "gate":
            head, style = f"parked at {node_name}: {park_text}", "bold yellow"
        case "steer":
            head, style = f"parked at {node_name} from {sender}: {park_text}", "bold yellow"
        case _:
            head, style = (
                f"{stop_reason} at {node_name}",
                "red" if stop_reason == "failure" else "bold yellow",
            )
    return Text(head, style).append(_format_spent_text(state), GREY)


def format_decisions_line(outcome_entries: tuple[OutcomeEntry, ...]) -> str:
    """Format the line `decisions: <names>`, with ` (--feedback)` after each that requires it."""
    decision_labels = [
        f"{entry.name} (--feedback)" if entry.requires_feedback else entry.name
        for entry in outcome_entries
    ]
    return f"decisions: {', '.join(decision_labels)}"


def find_stop_reason(journal: list[dict[str, Any]]) -> str | None:
    """Return the reason of the stop event that ends the journal, or None without one."""
    last_event = journal[-1] if journal else {}
    return last_event["reason"] if last_event.get("event") == "stop" else None


def format_stopped_run_line(
    state: dict[str, Any], journal: list[dict[str, Any]], workflow: WorkflowDefinition
) -> Text:
    """Format the stop line of a stopped run that has not reached END.

    The reason is the one of the last journal event when that event is a stop, and interrupted
    otherwise.
    """
    stop_reason = find_stop_reason(journal) or "interrupted"
    node_definition = workflow["nodes"][state["node"]]
    park_text = node_definition.get("gate", node_definition.get("steer"))
    return format_stop_line(state, stop_reason, park_text, state.get("steer", {}).get("sender"))


def read_first_node(event: Mapping[str, Any]) -> str:
    """Return the first node of the branch of a fanned-out node run's start or end event.

    An event without `branch` reads as its node name.
    """
    return str(event.get("branch") or parse_node_name(event["node"]))


def group_fan_out_events(
    journal: Sequence[dict[str, Any]], map_name: str
) -> dict[str, list[dict[str, Any]]]:
    """Group the start, end, and budget events of the last fan-out of the map node by first node.

    The fan-out begins at the last start event of the map node without `kept_branches`, else at the
    first one. The groups follow the order of the first starts.
    """
    events_by_first_node: dict[str, list[dict[str, Any]]] = {}
    for event in journal:
        if event["event"] == "start" and parse_node_name(event["node"]) == map_name:
            if "kept_branches" not in event:
                events_by_first_node = {}
        elif event["event"] in ("start", "end", "budget") and event.get("map") == map_name:
            events_by_first_node.setdefault(read_first_node(event), []).append(event)
    return events_by_first_node


def find_branch_ending_event(branch_events: Sequence[dict[str, Any]]) -> dict[str, Any] | None:
    """Return the event that ended a branch, or None, from its events in journal order.

    After a budget transition to END, it is the end event before the budget event.
    """
    if not branch_events:
        return None
    last_event = branch_events[-1]
    if last_event["event"] == "start":
        return None
    if last_event["target"] is None:
        return last_event
    if last_event["target"] != END:
        return None
    return last_event if last_event["event"] == "end" else branch_events[-2]


def read_branch_end(
    branch_events: Sequence[dict[str, Any]], has_map_node_run_ended: bool
) -> tuple[str | None, str | None]:
    """Return the reached budget that stopped a branch and its outcome, each None without one.

    The outcome is FAILURE for a failed node run, and for a next node that did not start before
    the map node run ended. Both are None for a branch that has not ended.
    """
    match find_branch_ending_event(branch_events):
        case {"event": "budget", "budget": budget_name}:
            return str(budget_name), None
        case {"outcome": outcome_name}:
            return None, str(outcome_name)
        case None if not has_map_node_run_ended:
            return None, None
        case _:
            return None, FAILURE


def format_budget_stop(budget_name: str) -> str:
    """Return how a line of status names a branch that a reached budget stopped."""
    return f"stopped by {budget_name}"


def format_display_name(event: Mapping[str, Any]) -> str:
    """Return the name of the node run of a start or an end event as the views print it.

    The first node of a branch reads `<map>/<node run>`, and every other node of a branch reads
    `<map>/<first node>/<node run>`. An event without `branch` reads as the first node.
    """
    map_name = event.get("map")
    if not map_name:
        return str(event["node"])
    first_node = read_first_node(event)
    if first_node == parse_node_name(event["node"]):
        return f"{map_name}/{event['node']}"
    return f"{map_name}/{first_node}/{event['node']}"


def find_running_event(journal: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Return the last start, run, or resume event, which the running line names.

    For the start event of a fanned-out node run, it is the last start event of its map node.
    """
    last_started_event = next(
        event for event in reversed(journal) if event["event"] in ("start", "run", "resume")
    )
    map_name = last_started_event.get("map")
    if not map_name:
        return last_started_event
    return next(
        event
        for event in reversed(journal)
        if event["event"] == "start" and parse_node_name(event["node"]) == map_name
    )


def format_running_line(state: dict[str, Any], journal: list[dict[str, Any]]) -> Text:
    """Format the running line of a run in progress.

    `running <node run> <elapsed>… · spent <t>`, from the event of find_running_event.
    After a run or a resume event, the line names the node of the run state, timed from that event.
    """
    running_event = find_running_event(journal)
    running_name = running_event["node"] if running_event["event"] == "start" else state["node"]
    elapsed = datetime.now(UTC) - datetime.fromisoformat(running_event["time"])
    text = Text(f"running {running_name} {format_duration(elapsed.total_seconds())}…", "bold")
    return text.append(_format_spent_text(state), GREY)


def format_stopped_branch_lines(
    state: dict[str, Any], journal: Sequence[dict[str, Any]], workflow: WorkflowDefinition
) -> list[str]:
    """Return the lines of the branches and the `take-over:` line of a stopped run.

    The list is empty when a resume would enter no map node.
    """
    resumed_state = copy.deepcopy(state)
    try:
        map_name = _find_node_to_resume(workflow, resumed_state, None, None, "--interactive")
    except DecisionError:
        return []
    node_definition = workflow["nodes"][map_name]
    if "map" not in node_definition:
        return []
    # At every other stop, each branch reads as one without a node run.
    events_by_first_node = (
        group_fan_out_events(journal, map_name)
        if map_name in state.get("fan_out", {}) or state.get("stopped") == "steer"
        else {}
    )
    lines = []
    branch_entries = _choose_branch_entries(resumed_state, map_name, node_definition, None)
    for first_node, entry in branch_entries.items():
        if "outcome" in entry:
            lines.append(f"branch {first_node}: {entry['outcome']}")
        else:
            branch_events = events_by_first_node.get(first_node, [])
            branch_stop = _describe_branch_stop(journal, map_name, branch_events)
            lines.append(f"branch {first_node}: {branch_stop}, resume starts {entry['node']}")
    candidate_nodes = _list_nodes_where_branches_start(resumed_state, map_name, node_definition)
    take_over_nodes = _collect_take_over_sessions(workflow, resumed_state, candidate_nodes)
    if take_over_nodes:
        lines.append(f"take-over: {', '.join(take_over_nodes)}")
    return lines


def _describe_branch_stop(
    journal: Sequence[dict[str, Any]], map_name: str, branch_events: Sequence[dict[str, Any]]
) -> str:
    """Return why the branch stopped, from its events of the fan-out in journal order."""
    if not branch_events:
        return "not started"
    later_events = journal[journal.index(branch_events[-1]) + 1 :]
    next_map_node_run_event = next(
        (
            event
            for event in later_events
            if event["event"] in ("start", "end") and parse_node_name(event["node"]) == map_name
        ),
        {},
    )
    reached_budget, outcome = read_branch_end(
        branch_events, next_map_node_run_event.get("event") == "end"
    )
    if reached_budget is not None:
        return format_budget_stop(reached_budget)
    return outcome or "interrupted"


def read_journal(run_record: Path) -> list[dict[str, Any]]:
    """Read the journal events; a trailing partial line is dropped, a missing journal is empty."""
    path = run_record / JOURNAL_FILE_NAME
    lines = path.read_text().split("\n")[:-1] if path.exists() else []
    return [json.loads(line) for line in lines]


def echo(text: Text) -> None:
    """Print one styled line: colors on a terminal, plain when piped."""
    Console(highlight=False).print(text, soft_wrap=True)


def compute_time_limits(state: dict[str, Any]) -> dict[str, float]:
    """Return the current soft and hard limits of the run state."""
    budget = state.get("budget", {})
    return {
        limit_kind: budget[f"time_{limit_kind}"]
        for limit_kind in ("soft", "hard")
        if f"time_{limit_kind}" in budget
    }


def compute_cost_limit(state: dict[str, Any]) -> float | None:
    """Return the current cost limit of the run state, or None without one."""
    cost_limit: float | None = state.get("budget", {}).get("cost")
    return cost_limit


def resume_run(
    directory: Path,
    decision: str | None = None,
    feedback: str | None = None,
    value_changes: Sequence[tuple[str, str, str]] = (),
    instruction: str | None = None,
    outcome: str | None = None,
    handoff: str | None = None,
) -> None:
    """Resume the stopped run from its saved state.

    The resume takes the lock on _LOCK_FILE, then runs the prepare command of the home
    configuration file, which raises PrepareCommandError on a failure. It then reads the
    configuration files of the target, invocation, and home levels and checks podman on PATH
    with sandboxing "podman". It reads the state inside the lock, so it acts on the state the
    last run or resume left.
    After a failure, a budget stop, or an interrupt, a resume without outcome enters the node of
    the run state with the undelivered handoff. A map node that it enters goes on with the
    fan-out that the run state holds for it, else it starts a new one.
    After a park at a gate node, the run follows the gate's transition for the decision instead: a decision with
    feedback delivers the feedback as JSON, and every other decision forwards the pending
    handoff. A decision counts one visit of the gate. A decision whose chosen target is
    CONTINUE enters the node of continue with its handoff. A decision drops continue, unless
    its chosen target is a steer node.
    After a park at a steer node, a resume without outcome enters the sender with the handoff
    that the sender received. A resume at such a park takes no decision and no feedback and
    counts one visit of the steer node.
    outcome gives the outcome of the agent node that the resume would enter, the sender after a
    park at a steer node, and handoff the handoff of that outcome. The resume counts one visit
    of that node, writes the handoff to its slot, drops the stored instruction, and follows
    the transition of the outcome without a node run of the node. It raises DecisionError when
    the resume would enter no agent node or the node does not declare the outcome. A visit
    budget that the node reaches takes its budget transition, else raises BudgetStop.
    The run state keeps the current values of the limits, the variables, the visit
    budgets, and the visit counts. The resume adds a newly declared limit, variable,
    or visit budget at its declared value and drops an undeclared one.
    value_changes holds the add, sub, and set options, each an operation, a name,
    and an amount text, which the resume applies in order. instruction stores a
    text in the run state and in the resume event; it replaces a stored
    instruction, and a resume without it and without outcome keeps the stored one. resume_run
    raises DecisionError when the flags do not fit the run, when a value change names an
    undeclared name, holds an amount that does not fit it, or names a name twice,
    when instruction goes with a decision or an outcome whose transition targets END, or
    when the resume is not a decision or an outcome whose transition targets END and, after
    the value changes, a spent amount is at or past a current limit, the visit count is at
    or past the visit budget of the budget stop, or a branch waits in the fan-out that the resume
    goes on with. resume_run raises
    RecordError for a run state that predates the current format, and
    UserConfigurationError for an invalid configuration file before it reads the state.
    With sandboxing "podman", a missing podman on PATH raises SandboxingError before it reads
    the state, and a failed start check raises SandboxingError before the resume event and
    keeps the run record, and a failed listing or removal of a leftover container does the
    same. A failed build of a prepared mount raises SandboxingError before the resume event.
    The resume appends to the run record that the state names. resume_run raises
    NothingToResume when that run record is not a directory, before it loads the workflow.
    A node of the run state that the workflow does not declare raises WorkflowError right
    after the workflow loads, before the check of the path placeholders and before any write.
    A path placeholder without a value in an argument list of an agent node raises
    WorkflowError before any write.
    Right before the resume event, the resume replaces the copy of the workflow file in the
    run record.
    """
    with _lock(directory):
        _run_prepare_command(directory)
        user_configuration = _load_user_configuration_for_run(directory)
        state, run_record, workflow = _load_stopped_run(directory)
        _check_path_placeholders(state["workflow"], workflow, directory)
        stopped_node = state["node"]
        stop_reason = state.get("stopped")
        followed_entry: OutcomeEntry | None = None
        resume_event: dict[str, Any] = {}
        passed_handoff: tuple[str, str] | None = None
        if outcome is not None:
            resumed_node = _find_agent_node_to_resume(workflow, state, decision, feedback)
            node_label = f"node '{resumed_node}'"
            followed_entry = _find_declared_outcome(workflow, resumed_node, outcome)
            resume_event.update(
                node=resumed_node, outcome=outcome, tone=followed_entry.tone, handoff=handoff
            )
            passed_handoff = None if handoff is None else (resumed_node, handoff)
            state.pop("instruction", None)
        else:
            followed_entry = _check_decision(workflow, state, decision, feedback)
            if stop_reason == "steer":
                _leave_steer_node(state)
            resumed_node = state["node"]
            node_label = f"gate '{resumed_node}'"
            if followed_entry is not None:
                resume_event.update(
                    decision=followed_entry.name, tone=followed_entry.tone, feedback=feedback
                )
                passed_handoff = _build_decision_handoff(
                    state, resumed_node, followed_entry, feedback
                )
        _sync_declared_values(workflow, state)
        if stop_reason == "steer":
            _count_visit(state, stopped_node)
        if followed_entry is not None:
            _count_visit(state, resumed_node)
        changed_values = _apply_value_changes(
            state, _parse_resume_value_changes(workflow, value_changes)
        )
        # A resume without a followed outcome enters the resumed node.
        chosen_target = resumed_node
        if followed_entry is not None:
            chosen_entry, entry_changed_values = _choose_entry_and_apply_value_changes(
                state, workflow["nodes"][resumed_node]["transitions"][followed_entry.name]
            )
            changed_values.update(entry_changed_values)
            chosen_target = chosen_entry.target
            _check_instruction(node_label, followed_entry.name, instruction, chosen_target)
        if chosen_target != END:
            # The map node whose fan-out the resume goes on with.
            continued_map_name = None
            if followed_entry is None:
                continued_map_name = resumed_node
            elif chosen_target == CONTINUE:
                continued_map_name = state["continue"]["node"]
            _check_budgets_at_resume(state, workflow["nodes"], continued_map_name)
        user_configuration, skipped_mounts, skipped_variables = _check_start_when_sandboxed(
            state["workflow"], workflow, user_configuration, directory
        )
        target, next_handoff = _resolve_target(state, chosen_target, passed_handoff)
        if outcome is not None or chosen_target == CONTINUE:
            resume_event["target"] = target
        if changed_values:
            resume_event["changed_values"] = changed_values
        if instruction is not None:
            state["instruction"] = instruction
            resume_event["instruction"] = instruction
            _clear_dropped_instructions(state)
        removed_containers = _remove_leftover_containers_when_sandboxed(
            user_configuration, directory
        )
        build_prepared_mounts(user_configuration.mounts)
        _copy_workflow_file(workflow, run_record)
        # The resume drops the stop it resumes from.
        state.update(stopped=None, reason=None, reached_budget=None)
        followed_outcome_name = None if followed_entry is None else followed_entry.name
        _record_event(run_record, resumed_node, followed_outcome_name, "resume", **resume_event)
        _append_sandboxing_events(run_record, skipped_mounts, skipped_variables, removed_containers)
        run_context = _build_run_context(workflow, state, directory, user_configuration)
        if followed_entry is not None:
            _drop_fan_outs(run_context, resumed_node, followed_entry, chosen_target)
            _enter_target_of_outcome(run_context, resumed_node, handoff, target, next_handoff)
        _run_nodes(run_context, stop_node=resumed_node)


def build_take_over_lines(
    directory: Path,
    decision: str | None = None,
    feedback: str | None = None,
    named_node: str | None = None,
) -> list[str]:
    """Return the lines that open an agent session of the stopped run in an interactive harness session.

    named_node is the node that the human names, or None without a name. It writes the file of the
    agent prompt into the run state directory.
    """
    if is_run_lock_held(directory):
        raise RunInProgress(f"a run is already in progress in {directory}")
    user_configuration = load_user_configuration(directory)
    take_over = _find_take_over(
        directory,
        user_configuration,
        _load_stopped_run(directory),
        decision,
        feedback,
        named_node,
    )
    return _format_take_over_lines(take_over, _write_take_over_command(take_over))


def run_take_over(
    directory: Path,
    decision: str | None = None,
    feedback: str | None = None,
    named_node: str | None = None,
) -> bool:
    """Run the interactive harness session of a take-over and return whether the harness exited 0.

    named_node is the node that the human names, or None without a name. It holds the lock on
    _LOCK_FILE until it returns. Inside the lock, it first runs the prepare command of the home
    configuration file, which raises PrepareCommandError on a failure, then reads the
    configuration files. With sandboxing "podman", it removes the leftover containers after the
    refusals and prints one line for each. It writes the file of the agent prompt and prints the
    lines of build_take_over_lines before it starts the harness. After the harness has exited, it
    prints the line of a failure on stderr, then the stop line on stdout. It changes neither the
    state file nor the journal.
    """
    with _lock(directory):
        _run_prepare_command(directory)
        user_configuration = load_user_configuration(directory)
        stopped_run = _load_stopped_run(directory)
        state, run_record, workflow = stopped_run
        # The stop line reads the state as the state file holds it, ahead of _find_take_over.
        stop_line = format_stopped_run_line(state, read_journal(run_record), workflow)
        take_over = _find_take_over(
            directory, user_configuration, stopped_run, decision, feedback, named_node
        )
        if user_configuration.sandboxing == "podman":
            check_podman_on_path()
        for removed_container in _remove_leftover_containers_when_sandboxed(
            user_configuration, directory
        ):
            print(format_removed_container(removed_container.name, removed_container.node_run))
        command = _write_take_over_command(take_over)
        print("\n".join(_format_take_over_lines(take_over, command)), flush=True)
        failure_line = _run_interactive_harness(take_over, command)
        if failure_line is not None:
            print(failure_line, file=sys.stderr)
        echo(stop_line)
    return failure_line is None


def _find_take_over(
    directory: Path,
    user_configuration: UserConfiguration,
    stopped_run: tuple[dict[str, Any], Path, WorkflowDefinition],
    decision: str | None,
    feedback: str | None,
    named_node: str | None,
) -> _TakeOver:
    """Return the take-over of the stopped run after its refusals, and write no file."""
    state, _, workflow = stopped_run
    resumed_node = _find_node_to_resume(workflow, state, decision, feedback, "--interactive")
    run_context = _build_run_context(workflow, state, directory, user_configuration)
    node_name, session = _choose_take_over_node(run_context, resumed_node, named_node)
    node_definition = workflow["nodes"][node_name]
    settings = resolve_agent_settings(node_definition, workflow["defaults"])
    harness_name = settings["harness"]
    harness = find_harness(harness_name)
    preceding_lines: list[str] = []
    harness_home = home_variable = None
    if user_configuration.sandboxing == "podman":
        harness_home = _read_take_over_harness_home(run_context, node_name, harness_name)
        if harness_home is not None:
            home_variable = harness.build_interactive_home_variable(harness_home)
        preceding_lines.append(
            f"the interactive session runs on the host: the access of node '{node_name}'"
            " does not apply"
        )
    target_directory = os.path.realpath(directory)
    invocation = InteractiveInvocation(
        agent_name=node_definition["agent"],
        agent_definition=_load_agent_definition(node_name, node_definition["agent"], directory),
        model=settings["model"],
        effort=settings["effort"],
        session=session,
        agent_prompt_path=(
            Path(target_directory) / _RUN_STATE_DIR / f"{node_name}.take-over.{harness_name}"
        ),
        harness_home=harness_home,
    )
    return _TakeOver(
        preceding_lines,
        target_directory,
        home_variable,
        user_configuration.harness_commands[harness_name],
        harness,
        invocation,
    )


def _choose_take_over_node(
    run_context: _RunContext, resumed_node: str, named_node: str | None
) -> tuple[str, str]:
    """Return the node that the take-over opens and its agent session.

    resumed_node is the node that a resume would enter, and named_node is the node that the human
    names, or None without a name. At a map node, a node where a resume would start a branch can
    qualify. It raises DecisionError when the named node does not qualify, and without a name when
    not exactly one node qualifies.
    """
    nodes = run_context.workflow["nodes"]
    candidate_nodes = (
        _list_nodes_where_branches_start(run_context.state, resumed_node, nodes[resumed_node])
        if "map" in nodes[resumed_node]
        else [resumed_node]
    )
    sessions = _collect_take_over_sessions(run_context.workflow, run_context.state, candidate_nodes)
    chosen_node = named_node
    if chosen_node is None and len(sessions) == 1:
        [chosen_node] = sessions
    if chosen_node in sessions:
        return chosen_node, sessions[chosen_node]
    refused_node = resumed_node if named_node is None else named_node
    if refused_node not in (resumed_node, *candidate_nodes):
        reason = f"resume would not enter node '{refused_node}'"
    elif (node_kind := find_node_kind(nodes[refused_node])) != "agent":
        reason = f"node '{refused_node}' is a {node_kind} node"
    else:
        reason = f"node '{refused_node}' has no agent session"
    next_step = (
        f"pass --interactive with one of {', '.join(sessions)}"
        if sessions
        else "drop --interactive"
    )
    raise DecisionError(f"{reason}; {next_step}")


def _collect_take_over_sessions(
    workflow: WorkflowDefinition, state: dict[str, Any], candidate_nodes: Sequence[str]
) -> dict[str, str]:
    """Return the agent session of each candidate agent node that has one, in candidate order."""
    return {
        node_name: session
        for node_name in candidate_nodes
        if find_node_kind(workflow["nodes"][node_name]) == "agent"
        and (session := _take_session(workflow, state, node_name)) is not None
    }


def _write_take_over_command(take_over: _TakeOver) -> list[str | FileArgument]:
    """Write the file of the agent prompt and return the harness command and its arguments."""
    arguments = take_over.harness.build_interactive_arguments(take_over.invocation)
    return [*take_over.harness_command, *arguments]


def _format_take_over_lines(
    take_over: _TakeOver, command: Sequence[str | FileArgument]
) -> list[str]:
    """Return the preceding lines of the take-over, then the shell line of the command."""
    shell_line = _build_shell_line(take_over.target_directory, take_over.home_variable, command)
    return [*take_over.preceding_lines, shell_line]


def _run_interactive_harness(
    take_over: _TakeOver, command: Sequence[str | FileArgument]
) -> str | None:
    """Run the command in the terminal of workgraph and return the line of its failure, or None.

    The process inherits the standard streams, the session, and the process group of workgraph.
    """
    # The value of a FileArgument is the one that `$(cat <file>)` gives in a POSIX shell.
    argv = [
        argument.prefix + os.fsdecode(argument.path.read_bytes().rstrip(b"\n"))
        if isinstance(argument, FileArgument)
        else argument
        for argument in command
    ]
    environment = dict(os.environ)
    if take_over.home_variable is not None:
        variable, value = take_over.home_variable
        environment[variable] = value
    executable = take_over.harness_command[0]
    failure_line = None
    with _record_signals() as received_signals:
        try:
            process = subprocess.Popen(argv, cwd=take_over.target_directory, env=environment)
        except OSError as error:
            failure_line = f"cannot start {executable}: {error.strerror}"
        else:
            exit_code = _wait_for_interactive_harness(process, received_signals)
            failure_line = _format_exit_failure(executable, exit_code)
    if received_signals.is_termination_requested:
        raise KeyboardInterrupt
    return failure_line


@contextmanager
def _record_signals() -> Iterator[_ReceivedSignals]:
    """Record SIGINT, SIGTERM, and SIGHUP in place of their handlers, then restore the handlers.

    No signal raises an exception, and an ignored SIGHUP stays ignored.
    """
    received_signals = _ReceivedSignals()

    def record_sigint(_signal_number: int, _frame: FrameType | None) -> None:
        if received_signals.first_sigint_time is None:
            received_signals.first_sigint_time = time.monotonic()

    def record_termination(_signal_number: int, _frame: FrameType | None) -> None:
        received_signals.is_termination_requested = True

    handlers = {signal.SIGINT: record_sigint, signal.SIGTERM: record_termination}
    if signal.getsignal(signal.SIGHUP) is not signal.SIG_IGN:
        handlers[signal.SIGHUP] = record_termination
    previous_handlers = {
        signal_number: signal.signal(signal_number, handler)
        for signal_number, handler in handlers.items()
    }
    try:
        yield received_signals
    finally:
        for signal_number, previous_handler in previous_handlers.items():
            signal.signal(signal_number, previous_handler)


def _is_isig_cleared() -> bool:
    """Return whether the terminal of fd 0 has the flag ISIG cleared; False without terminal flags."""
    try:
        local_flags = termios.tcgetattr(0)[3]
    except termios.error:
        return False
    return not local_flags & termios.ISIG


def _wait_for_interactive_harness(
    process: subprocess.Popen[bytes], received_signals: _ReceivedSignals
) -> int:
    """Wait for the harness of a take-over to exit and return its return code.

    A requested termination sends SIGHUP to the harness. SIGKILL ends a harness that has never
    cleared ISIG _TAKE_OVER_SIGINT_TIMEOUT_SECONDS after the first SIGINT.
    """
    was_isig_cleared = False
    while process.poll() is None:
        was_isig_cleared = was_isig_cleared or _is_isig_cleared()
        if received_signals.is_termination_requested:
            process.send_signal(signal.SIGHUP)
            break
        first_sigint_time = received_signals.first_sigint_time
        if (
            not was_isig_cleared
            and first_sigint_time is not None
            and time.monotonic() - first_sigint_time >= _TAKE_OVER_SIGINT_TIMEOUT_SECONDS
        ):
            process.kill()
            break
        with suppress(subprocess.TimeoutExpired):
            process.wait(timeout=_TAKE_OVER_POLL_INTERVAL_SECONDS)
    return process.wait()


def _find_agent_node_to_resume(
    workflow: WorkflowDefinition,
    state: dict[str, Any],
    decision: str | None,
    feedback: str | None,
) -> str:
    """Return the agent node that a resume with --outcome would enter."""
    node_name = _find_node_to_resume(workflow, state, decision, feedback, "--outcome")
    node_kind = find_node_kind(workflow["nodes"][node_name])
    if node_kind != "agent":
        raise DecisionError(f"node '{node_name}' is a {node_kind} node; drop --outcome")
    return node_name


def _find_node_to_resume(
    workflow: WorkflowDefinition,
    state: dict[str, Any],
    decision: str | None,
    feedback: str | None,
    option: str,
) -> str:
    """Return the node that a resume of the stopped run would enter.

    After a park at a steer node, it moves the run state to the sender. The refusal of a park at a
    gate node names option as the one to drop.
    """
    stop_reason = state.get("stopped")
    if stop_reason == "gate":
        raise DecisionError(f"the run is parked at gate '{state['node']}'; drop {option}")
    _check_decision(workflow, state, decision, feedback)
    if stop_reason == "steer":
        _leave_steer_node(state)
    node_name: str = state["node"]
    return node_name


def _read_take_over_harness_home(
    run_context: _RunContext, node_name: str, harness_name: str
) -> Path | None:
    """Return the harness home of the node; None for the default harness home.

    It raises SandboxingError for an access without a home mount of the harness, and for a home
    mount source that does not resolve in the target directory.
    """
    workflow = run_context.workflow
    home_mount_source = find_home_mount_source(
        run_context.user_configuration,
        resolve_access(workflow["nodes"][node_name], workflow["defaults"]),
        harness_name,
    )
    resolved_source = (
        None
        if home_mount_source is None
        else resolve_run_mount_source(
            str(home_mount_source), os.path.realpath(run_context.directory)
        )
    )
    if resolved_source is None:
        raise SandboxingError(
            f"{run_context.state['workflow']}: node '{node_name}':"
            f" harness {harness_name} has no home mount"
        )
    home = os.path.normpath(resolved_source)
    if home == resolve_default_home(find_harness(harness_name)):
        return None
    return Path(home)


def _build_shell_line(
    target_directory: str,
    home_variable: tuple[str, str] | None,
    command: Sequence[str | FileArgument],
) -> str:
    """Return the POSIX shell line that runs the command in the target directory.

    The line sets the home variable for the command when the caller passes one.
    """
    words = [
        f'"{argument.prefix}$(cat {shlex.quote(str(argument.path))})"'
        if isinstance(argument, FileArgument)
        else shlex.quote(argument)
        for argument in command
    ]
    if home_variable is not None:
        variable, value = home_variable
        words.insert(0, f"{variable}={shlex.quote(value)}")
    return f"cd {shlex.quote(target_directory)} && {' '.join(words)}"


def _collect_visit_budgets(workflow: WorkflowDefinition) -> dict[str, int]:
    """Return the declared visit budget of each node that declares one, in file order."""
    return {
        node_name: node_definition["budget"]["visits"]
        for node_name, node_definition in workflow["nodes"].items()
        if "visits" in node_definition["budget"]
    }


def _sync_declared_values(workflow: WorkflowDefinition, state: dict[str, Any]) -> None:
    """Hold in the run state each declared budget and variable, at its current else declared value."""
    declared_tables: dict[str, Mapping[str, float]] = {
        "budget": cast(dict[str, float], workflow["budget"]),
        "variables": workflow["variables"],
        "visit_budgets": _collect_visit_budgets(workflow),
    }
    for table_name, declared_values in declared_tables.items():
        current_values = state[table_name]
        state[table_name] = {
            name: current_values.get(name, declared_value)
            for name, declared_value in declared_values.items()
        }


def _parse_resume_value_changes(
    workflow: WorkflowDefinition, value_changes: Sequence[tuple[str, str, str]]
) -> list[ValueChange]:
    """Return the value changes of the options; refuse a wrong one and a name named twice."""
    parsed_changes: list[ValueChange] = []
    for operation, name, amount in value_changes:
        option = f"--{operation} {name}"
        try:
            parsed_change = parse_value_change(workflow, operation, name, amount)
        except ValueError as error:
            raise DecisionError(f"{option}: {error}") from None
        if any(earlier_change.name == name for earlier_change in parsed_changes):
            raise DecisionError(f"{option}: the options name {name} twice")
        parsed_changes.append(parsed_change)
    return parsed_changes


def _locate_value(state: dict[str, Any], name: str) -> tuple[dict[str, float], str]:
    """Return the dictionary that holds the value of the name, the state or a table, and its key."""
    table_name, key = split_value_name(name)
    return (state if table_name is None else state[table_name]), key


def _read_value(state: dict[str, Any], name: str) -> float:
    """Return the current value of a visit count, a visit budget, a limit, a variable, or a spent amount.

    A node without a visit count and a run without a spent amount give 0.
    """
    table, key = _locate_value(state, name)
    value: float = table.get(key, 0)
    return value


def _apply_value_changes(
    state: dict[str, Any], value_changes: Sequence[ValueChange]
) -> dict[str, float]:
    """Apply each value change in order and return each changed name with its new value.

    A sub stops a visit count at 0.
    """
    changed_values: dict[str, float] = {}
    for value_change in value_changes:
        current_value = _read_value(state, value_change.name)
        match value_change.operation:
            case "add":
                new_value = current_value + value_change.amount
            case "sub":
                new_value = current_value - value_change.amount
                if split_value_name(value_change.name)[0] == "visits":
                    new_value = max(new_value, 0)
            case _:
                new_value = value_change.amount
        table, key = _locate_value(state, value_change.name)
        table[key] = new_value
        changed_values[value_change.name] = new_value
    return changed_values


def _holds_condition(state: dict[str, Any], comparisons: tuple[Comparison, ...]) -> bool:
    """Return whether every comparison holds for the current values of the run state."""
    return all(
        COMPARISON_OPERATORS[comparison.operator](
            _read_value(state, comparison.value_name),
            _read_value(state, comparison.threshold)
            if isinstance(comparison.threshold, str)
            else comparison.threshold,
        )
        for comparison in comparisons
    )


def _choose_transition_entry(
    state: dict[str, Any], transition: str | list[TransitionEntry]
) -> TransitionEntry:
    """Return the first transition entry whose condition holds; a target string is one entry."""
    if isinstance(transition, str):
        return TransitionEntry(transition, None, (), ())
    # The last transition entry holds no comparison, so one entry always matches.
    return next(entry for entry in transition if _holds_condition(state, entry.comparisons))


def _choose_entry_and_apply_value_changes(
    state: dict[str, Any],
    transition: str | list[TransitionEntry],
    condition_spent_time: float | None = None,
) -> tuple[TransitionEntry, dict[str, float]]:
    """Choose the transition entry, apply its value changes, and return it with the changed values.

    The conditions read condition_spent_time, when it is given, as the spent time.
    """
    condition_state = (
        state if condition_spent_time is None else {**state, "spent_time": condition_spent_time}
    )
    chosen_entry = _choose_transition_entry(condition_state, transition)
    return chosen_entry, _apply_value_changes(state, chosen_entry.value_changes)


def _check_budgets_at_resume(
    state: dict[str, Any], nodes: dict[str, NodeDefinition], continued_map_name: str | None
) -> None:
    """Refuse a resume at a reached limit or at a reached visit budget, with one line per budget.

    The visit budgets are the one of the budget stop and those that the branches of
    continued_map_name wait for.
    """
    reached_limits = _list_reached_limits(state)
    refusals = [
        f"the run is at or past its {limit_kind} time limit of"
        f" {state['budget'][f'time_{limit_kind}']:g} s;"
        f" pass --add budget.time_{limit_kind}=<duration> to resume"
        for limit_kind in ("soft", "hard")
        if f"time_{limit_kind}" in reached_limits
    ]
    if "cost" in reached_limits:
        refusals.append(
            f"the run is at or past its cost limit of {state['budget']['cost']:g} USD;"
            " pass --add budget.cost=<usd> to resume"
        )
    awaited_visit_budgets = {
        entry.get("awaited_visit_budget")
        for fan_out in state.get("fan_out", {}).values()
        for entry in fan_out["branches"].values()
    }
    visit_budgets = []
    reached_budget = state.get("reached_budget", "")
    table_name, node_name = split_value_name(reached_budget)
    # Only the branches of continued_map_name report an awaited visit budget.
    if (
        table_name == "visit_budgets"
        and reached_budget not in awaited_visit_budgets
        and _is_visit_budget_reached(state, node_name)
    ):
        visit_budgets.append(reached_budget)
    if continued_map_name is not None:
        visit_budgets.extend(
            _collect_awaited_visit_budgets(state, nodes, continued_map_name).values()
        )
    for visit_budget in visit_budgets:
        budget_node_name = split_value_name(visit_budget)[1]
        refusals.append(
            f"the visit count of node '{budget_node_name}' is at or past its visit budget of"
            f" {_read_value(state, visit_budget):g}; pass --add {visit_budget}=<count>"
            f" or --set {budget_node_name}.visits=<count> to resume"
        )
    if refusals:
        raise DecisionError("\n".join(refusals))


def _find_outcome_entry(
    outcome_entries: tuple[OutcomeEntry, ...], outcome_name: object
) -> OutcomeEntry | None:
    """Return the outcome entry that the name denotes, or None."""
    return next((entry for entry in outcome_entries if entry.name == outcome_name), None)


def _find_declared_outcome(
    workflow: WorkflowDefinition, node_name: str, outcome_name: str
) -> OutcomeEntry:
    """Return the outcome entry of the node that the name denotes; refuse an undeclared name."""
    outcome_entries = workflow["nodes"][node_name]["outcomes"]
    outcome_entry = _find_outcome_entry(outcome_entries, outcome_name)
    if outcome_entry is None:
        declared_names = ", ".join(entry.name for entry in outcome_entries)
        raise DecisionError(
            f"node '{node_name}' declares no outcome '{outcome_name}'; pass one of {declared_names}"
        )
    return outcome_entry


def _enter_target_of_outcome(
    run_context: _RunContext,
    node_name: str,
    handoff_text: str | None,
    target: str,
    next_handoff: tuple[str, str] | None,
) -> None:
    """Write the node's slot, follow the transition to target, and save the node the run enters."""
    _write_slot(run_context, run_context.workflow["nodes"][node_name], handoff_text, target)
    received_handoff = _read_handoff(run_context.state.get("handoff"))
    entered_node = _follow_transition(
        run_context, node_name, received_handoff, target, next_handoff
    )
    _write_state(run_context, entered_node, next_handoff)


def _build_decision_handoff(
    state: dict[str, Any], gate_name: str, decision_entry: OutcomeEntry, feedback: str | None
) -> tuple[str, str] | None:
    """Return the feedback as JSON from the gate for a decision with feedback, else the pending one."""
    pending_handoff = _read_handoff(state.get("handoff"))
    if not decision_entry.requires_feedback:
        return pending_handoff
    received_text = pending_handoff[1] if pending_handoff else None
    return gate_name, json.dumps({"received": received_text, "feedback": feedback})


def _leave_steer_node(state: dict[str, Any]) -> None:
    """Move the run state from the steer node to the sender and the handoff that it received."""
    steer = state.pop("steer")
    state.update(node=steer["sender"], handoff=steer["handoff"])


def _check_decision(
    workflow: WorkflowDefinition,
    state: dict[str, Any],
    decision: str | None,
    feedback: str | None,
) -> OutcomeEntry | None:
    """Return the outcome entry of the decision, or None at a stop that is no park at a gate node.

    It raises DecisionError for a decision or a feedback that does not fit the stop.
    """
    node_name, stop_reason = state["node"], state.get("stopped")
    if stop_reason == "steer":
        for option, option_value in (("--decision", decision), ("--feedback", feedback)):
            if option_value is not None:
                raise DecisionError(f"the run is parked at steer node '{node_name}'; drop {option}")
        return None
    if stop_reason != "gate":
        if decision is not None:
            raise DecisionError(
                f"the run stopped at node '{node_name}', not at a gate; drop --decision"
            )
        return None
    node_definition = workflow["nodes"][node_name]
    node_kind = find_node_kind(node_definition)
    if node_kind != "gate":
        article = "an" if node_kind == "agent" else "a"
        raise DecisionError(
            f"node '{node_name}' is {article} {node_kind} node;"
            " restore the gate node in the workflow file"
        )
    outcome_entries = node_definition["outcomes"]
    decision_names = ", ".join(entry.name for entry in outcome_entries)
    if decision is None:
        raise DecisionError(
            f"the run is parked at gate '{node_name}'; pass --decision {decision_names}"
        )
    decision_entry = _find_outcome_entry(outcome_entries, decision)
    if decision_entry is None:
        raise DecisionError(
            f"gate '{node_name}' has no decision '{decision}'; pass one of {decision_names}"
        )
    if decision_entry.requires_feedback and not feedback:
        raise DecisionError(f"--decision {decision} requires --feedback")
    if not decision_entry.requires_feedback and feedback is not None:
        raise DecisionError(f"--decision {decision} does not take --feedback")
    return decision_entry


def _check_instruction(
    node_label: str, outcome_name: str, instruction: str | None, target: str
) -> None:
    if instruction is not None and target == END:
        raise DecisionError(
            f"the {outcome_name} transition of {node_label} targets END; drop --instruction"
        )


def _clear_dropped_instructions(state: dict[str, Any]) -> None:
    """Mark each branch without an outcome as one that has not dropped the instruction."""
    for fan_out in state.get("fan_out", {}).values():
        for entry in fan_out["branches"].values():
            if "outcome" not in entry:
                entry["dropped_instruction"] = False


def is_run_lock_held(directory: Path) -> bool:
    """Return whether a process holds the lock on _LOCK_FILE in the directory."""
    try:
        with (directory / _LOCK_FILE).open() as lock_file:
            fcntl.flock(lock_file, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except FileNotFoundError:
        return False
    except BlockingIOError:
        return True
    return False


@contextmanager
def _lock(directory: Path) -> Iterator[None]:
    """Hold the exclusive lock on _LOCK_FILE. The kernel releases the lock when the process dies."""
    (directory / _LOCK_FILE).parent.mkdir(exist_ok=True)
    deadline = time.monotonic() + _LOCK_RETRY_TIMEOUT_SECONDS
    with (directory / _LOCK_FILE).open("a") as lock_file:
        while True:
            try:
                fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                # A lock sample holds the lock for an instant.
                if time.monotonic() >= deadline:
                    raise RunInProgress(f"a run is already in progress in {directory}") from None
                time.sleep(_LOCK_RETRY_INTERVAL_SECONDS)
        yield


def _build_run_context(
    workflow: WorkflowDefinition,
    state: dict[str, Any],
    directory: Path,
    user_configuration: UserConfiguration,
) -> _RunContext:
    """Add the spent amounts and node run counts that the state lacks and return its run context."""
    state.setdefault("spent_time", 0.0)
    state.setdefault("spent_cost", 0.0)
    state.setdefault("node_runs", {})
    return _RunContext(workflow, state, directory, get_run_record(state), user_configuration)


def _run_nodes(run_context: _RunContext, stop_node: str) -> None:
    """Run the nodes from the node of the run state until END or a stop, such as a park."""
    workflow, state = run_context.workflow, run_context.state
    nodes = workflow["nodes"]
    current_node = state["node"]
    handoff = _read_handoff(state.get("handoff"))
    while current_node != END:
        node_definition = nodes[current_node]
        if "gate" in node_definition:
            _park_at_gate(run_context, current_node, handoff, node_definition)
        if "steer" in node_definition:
            _park_at_steer(run_context, current_node, handoff, node_definition["steer"])
        received_handoff = handoff
        try:
            node_run_name, result = _run_node_and_add_spent_amounts(
                run_context, current_node, node_definition, handoff
            )
        except _BudgetFailure as failure:
            target = _take_budget_transition(
                run_context, current_node, failure.reached_budget, current_node, handoff
            )
        else:
            target, handoff = _end_node_run_and_find_target(
                run_context, current_node, node_run_name, node_definition, handoff, result
            )
            if not _keeps_instruction(result.outcome, target):
                state.pop("instruction", None)
            target = _follow_transition(
                run_context, current_node, received_handoff, target, handoff
            )
        # The state names the node the run enters, so an interrupted run resumes there.
        _write_state(run_context, target, handoff)
        stop_node = current_node
        current_node = target
    _stop_run(run_context, stop_node, None, "end")


def _follow_transition(
    run_context: _RunContext,
    node_name: str,
    received_handoff: tuple[str, str] | None,
    target: str,
    handoff: tuple[str, str] | None,
) -> str:
    """Follow the transition of the node's outcome to target and return the node the run enters.

    received_handoff is the one the node received, and handoff is the one target receives. A reached
    budget takes its budget transition, else gives the budget stop. No limit acts before a target in
    which every branch left waits.
    """
    workflow, state = run_context.workflow, run_context.state
    if _is_steer_node(workflow, target):
        # A park at a steer node keeps continue, and workgraph checks no budget before it.
        state["steer"] = {"sender": node_name, "handoff": received_handoff}
        return target
    # The run state holds continue during the node run of the target of a budget transition.
    ends_budget_target = state.pop("continue", None) is not None
    if target == END:
        return target
    reached_limit = (
        None
        if _waits_in_every_branch_left(state, workflow["nodes"], target)
        else _find_reached_limit(state)
    )
    reached_budget = reached_limit or _find_reached_visit_budget(state, node_name)
    if reached_budget is None:
        return target
    if ends_budget_target or _find_budget_transition(workflow, reached_budget) is None:
        _stop_run_on_budget(
            run_context,
            target,
            handoff,
            _describe_reached_budget(state, node_name, reached_budget),
            reached_budget,
        )
    return _take_budget_transition(run_context, node_name, reached_budget, target, handoff)


def _drop_fan_outs(
    run_context: _RunContext, node_name: str, outcome_entry: OutcomeEntry, chosen_target: str
) -> None:
    """Drop the fan-outs that end with the transition of the node's outcome entry to chosen_target.

    CONTINUE and a steer node keep the fan-out of the node of continue, unless it is the one of
    node_name. A steer node keeps the fan-out of node_name after an outcome entry whose condition is
    any = "FAILURE" alone.
    """
    state = run_context.state
    parks = _is_steer_node(run_context.workflow, chosen_target)
    kept_map_names = set()
    if parks or chosen_target == CONTINUE:
        kept_map_names = {state.get("continue", {}).get("node")} - {node_name}
    if parks and outcome_entry.condition == OutcomeCondition("any", (FAILURE,)):
        kept_map_names.add(node_name)
    kept_fan_outs = {
        map_name: fan_out
        for map_name, fan_out in state.pop("fan_out", {}).items()
        if map_name in kept_map_names
    }
    if kept_fan_outs:
        state["fan_out"] = kept_fan_outs


def _park_at_gate(
    run_context: _RunContext,
    node_name: str,
    handoff: tuple[str, str] | None,
    node_definition: NodeDefinition,
) -> NoReturn:
    """Stop the run at the gate node, print the decisions and the review material, and raise Park."""
    _stop_run(
        run_context,
        node_name,
        handoff,
        "gate",
        question=node_definition["gate"],
        progress_word="parked",
    )
    print(format_decisions_line(node_definition["outcomes"]), flush=True)
    print(format_review_material(handoff), flush=True)
    raise Park


def _park_at_steer(
    run_context: _RunContext,
    node_name: str,
    handoff: tuple[str, str] | None,
    steer_text: str,
) -> NoReturn:
    """Stop the run at the steer node, print the review material, and raise Park."""
    _stop_run(
        run_context,
        node_name,
        handoff,
        "steer",
        progress_word="parked",
        sender=run_context.state["steer"]["sender"],
        steer_text=steer_text,
    )
    print(format_review_material(handoff), flush=True)
    raise Park


def _is_steer_node(workflow: WorkflowDefinition, node_name: str | None) -> bool:
    """Return whether the workflow declares the node as a steer node."""
    return node_name is not None and "steer" in workflow["nodes"].get(node_name, {})


def _stop_run_on_budget(
    run_context: _RunContext,
    node_name: str,
    handoff: tuple[str, str] | None,
    message: str,
    reached_budget: str,
) -> NoReturn:
    """Stop the run at the node with the budget stop of the reached budget and raise the BudgetStop."""
    run_context.state["reached_budget"] = reached_budget
    error = BudgetStop(message)
    _stop_run(run_context, node_name, handoff, "budget", error, progress_word="budget")
    raise error


def _find_reached_limit(state: dict[str, Any]) -> str | None:
    """Return the name of the first reached limit, or None.

    The order is the hard limit, the soft limit, and the cost limit.
    """
    reached_limits = _list_reached_limits(state)
    return f"budget.{reached_limits[0]}" if reached_limits else None


def _find_reached_visit_budget(state: dict[str, Any], node_name: str) -> str | None:
    """Return the name of the node's visit budget when the node reached it, or None."""
    return f"{node_name}.budget.visits" if _is_visit_budget_reached(state, node_name) else None


def _list_reached_limits(state: dict[str, Any]) -> list[str]:
    """Return the key of each reached limit: the hard limit, the soft limit, the cost limit."""
    budget = state["budget"]
    return [
        limit_key
        for limit_key, spent_amount_name in _LIMIT_SPENT_AMOUNTS
        if limit_key in budget and state.get(spent_amount_name, 0) >= budget[limit_key]
    ]


def _is_visit_budget_reached(state: dict[str, Any], node_name: str) -> bool:
    """Return whether the node has a visit budget and its visit count is at or past it."""
    visit_budgets = state["visit_budgets"]
    return (
        node_name in visit_budgets and state["visits"].get(node_name, 0) >= visit_budgets[node_name]
    )


def _collect_awaited_visit_budgets(
    state: dict[str, Any], nodes: dict[str, NodeDefinition], map_name: str
) -> dict[str, str]:
    """Return the awaited visit budget of each branch of the map node that waits, in map order.

    A branch waits while the node of its awaited visit budget is at or past that visit budget. A
    node that is no map node or has no fan-out in the run state gives no branch.
    """
    fan_out = state.get("fan_out", {}).get(map_name)
    if fan_out is None or "map" not in nodes[map_name]:
        return {}
    return {
        first_node: visit_budget
        for first_node in nodes[map_name]["map"]
        if (visit_budget := fan_out["branches"].get(first_node, {}).get("awaited_visit_budget"))
        and _is_visit_budget_reached(state, split_value_name(visit_budget)[1])
    }


def _waits_in_every_branch_left(
    state: dict[str, Any], nodes: dict[str, NodeDefinition], map_name: str
) -> bool:
    """Return whether a branch of the map node waits and every other branch of it has an outcome."""
    waiting_branches = _collect_awaited_visit_budgets(state, nodes, map_name)
    if not waiting_branches:
        return False
    branch_entries = state["fan_out"][map_name]["branches"]
    return all(
        first_node in waiting_branches or "outcome" in branch_entries.get(first_node, {})
        for first_node in nodes[map_name]["map"]
    )


def _describe_reached_budget(state: dict[str, Any], node_name: str, budget_name: str) -> str:
    """Return the message that names the node, the reached budget, and its value."""
    match split_value_name(budget_name):
        case ("visit_budgets", _):
            unit = ""
        case (_, "cost"):
            unit = " USD"
        case _:
            unit = " s"
    return f"node '{node_name}': {budget_name} of {_read_value(state, budget_name):g}{unit} reached"


def _find_budget_transition(
    workflow: WorkflowDefinition, budget_name: str
) -> str | list[TransitionEntry] | None:
    """Return the budget transition of the budget, or None."""
    table_name, key = split_value_name(budget_name)
    if table_name == "visit_budgets":
        return workflow["nodes"][key]["budget"].get("transitions", {}).get("visits")
    return workflow["budget_transitions"].get(key)


def _take_budget_transition(
    run_context: _RunContext,
    node_name: str,
    budget_name: str,
    continue_node: str,
    continue_handoff: tuple[str, str] | None,
) -> str:
    """Journal the budget event of the node and return the target of the budget transition.

    A target other than END runs while the run state holds continue_node and continue_handoff as
    continue.
    """
    state = run_context.state
    transition = cast(
        str | list[TransitionEntry], _find_budget_transition(run_context.workflow, budget_name)
    )
    chosen_entry, changed_values = _choose_entry_and_apply_value_changes(state, transition)
    if chosen_entry.target != END:
        state["continue"] = {"node": continue_node, "handoff": continue_handoff}
    _append_budget_event(run_context, node_name, budget_name, chosen_entry.target, changed_values)
    return chosen_entry.target


def _append_budget_event(
    run_context: _RunContext,
    node_name: str,
    budget_name: str,
    target: str | None,
    changed_values: dict[str, float],
    branch: _Branch | None = None,
) -> None:
    """Journal the budget event of the node; the target is None for a branch that stops."""
    _append_journal_event(
        run_context.run_record,
        "budget",
        node=node_name,
        budget=budget_name,
        target=target,
        **_build_branch_fields(branch),
        **({"changed_values": changed_values} if changed_values else {}),
    )


def _keeps_instruction(outcome_entry: OutcomeEntry, target: str) -> bool:
    """Return whether the next node run receives the instruction after the outcome and the target."""
    return outcome_entry.handoff == "forward" and target != END


def _run_node_and_add_spent_amounts(
    run_context: _RunContext,
    node_name: str,
    node_definition: NodeDefinition,
    handoff: tuple[str, str] | None,
) -> tuple[str, _NodeRunResult]:
    """Run the node, add its time and cost to the spent amounts, and return its node run name and result.

    A node run that a budget ended raises its _BudgetFailure when the budget is a limit with a
    budget transition and the run state holds no continue, and gives the budget stop otherwise.
    """
    spent_time = run_context.state["spent_time"]
    node_run_name, resumed_session, delivered_slots = _take_session_and_start_node_run(
        run_context, node_name, node_definition, handoff
    )
    started_monotonic = time.monotonic()
    try:
        result = _run_node_by_kind(
            run_context,
            node_run_name,
            node_definition,
            handoff,
            run_context.state.get("instruction"),
            delivered_slots,
            resumed_session,
            spent_time,
        )
    except KeyboardInterrupt:
        # The node run is cut: it has no end event.
        if "agent" in node_definition:
            _store_interrupted_session(run_context, node_run_name, node_definition, resumed_session)
        run_context.state["spent_time"] += time.monotonic() - started_monotonic
        _stop_run(run_context, node_name, handoff, "interrupted")
        raise
    except NodeFailure as error:
        run_context.state["spent_time"] += time.monotonic() - started_monotonic
        # The fanned-out node runs add the cost of a map node run.
        if "map" not in node_definition:
            run_context.state["spent_cost"] += error.cost
        _end_node_run(
            run_context,
            node_run_name,
            node_definition,
            str(error),
            None,
            error.cost,
            error.session,
        )
        if isinstance(error, _BudgetFailure):
            takes_budget_transition = (
                split_value_name(error.reached_budget)[0] == "budget"
                and "continue" not in run_context.state
                and _find_budget_transition(run_context.workflow, error.reached_budget) is not None
            )
            if takes_budget_transition:
                raise error
            _stop_run_on_budget(run_context, node_name, handoff, str(error), error.reached_budget)
        _stop_run(run_context, node_name, handoff, "failure", error)
        raise error from None
    run_context.state["spent_time"] += time.monotonic() - started_monotonic
    if "map" not in node_definition:
        run_context.state["spent_cost"] += result.cost
    return node_run_name, result


def _end_node_run_and_find_target(
    run_context: _RunContext,
    node_name: str,
    node_run_name: str,
    node_definition: NodeDefinition,
    handoff: tuple[str, str] | None,
    result: _NodeRunResult,
) -> tuple[str, tuple[str, str] | None]:
    """End the node run and return the node the run enters next with the handoff it receives.

    It drops the fan-outs that end with the transition. The next node receives the passed handoff of
    the node run. A chosen target END gives no handoff, and a chosen target CONTINUE gives the node
    and the handoff of continue.
    """
    _count_visit(run_context.state, node_name)
    chosen_entry, changed_values = _choose_entry_and_apply_value_changes(
        run_context.state, node_definition["transitions"][result.outcome.name]
    )
    passed_handoff = _choose_passed_handoff(node_name, handoff, result)
    target, next_handoff = _resolve_target(run_context.state, chosen_entry.target, passed_handoff)
    _end_node_run(
        run_context,
        node_run_name,
        node_definition,
        result.outcome,
        passed_handoff,
        result.cost,
        result.session,
        target,
        changed_values=changed_values,
    )
    _drop_fan_outs(run_context, node_name, result.outcome, chosen_entry.target)
    return target, next_handoff


def _resolve_target(
    state: dict[str, Any], chosen_target: str, passed_handoff: tuple[str, str] | None
) -> tuple[str, tuple[str, str] | None]:
    """Return the node that the run enters for the chosen target and the handoff that it receives.

    CONTINUE gives the node and the handoff of continue, and END gives no handoff.
    """
    if chosen_target == CONTINUE:
        continued = state["continue"]
        return continued["node"], _read_handoff(continued["handoff"])
    return chosen_target, None if chosen_target == END else passed_handoff


def _count_visit(state: dict[str, Any], node_name: str) -> None:
    """Add one to the visit count of the node."""
    state["visits"][node_name] = state["visits"].get(node_name, 0) + 1


def _read_handoff(saved_handoff: Sequence[str] | None) -> tuple[str, str] | None:
    """Return the handoff that the run state holds."""
    return (saved_handoff[0], saved_handoff[1]) if saved_handoff else None


def _choose_passed_handoff(
    node_name: str, received_handoff: tuple[str, str] | None, result: _NodeRunResult
) -> tuple[str, str] | None:
    """Return the handoff that the node run passes on.

    It is the handoff that the node run built, with the node as its source. An outcome entry that
    forwards passes the handoff that the node run received, and any other node run passes none.
    """
    if result.handoff is not None:
        return (node_name, result.handoff)
    if result.outcome.handoff == "forward":
        return received_handoff
    return None


def _stop_run(
    run_context: _RunContext,
    node_name: str,
    handoff: tuple[str, str] | None,
    stop_reason: str,
    error: Exception | None = None,
    question: str | None = None,
    progress_word: str | None = None,
    sender: str | None = None,
    steer_text: str | None = None,
) -> None:
    """Write the state, record the stop with its progress line, then print the stop line.

    node_name is the node the run stops at; a run that reaches END names the last node run's node.
    The stop event carries the spent amounts, message, and question. The message is the error text,
    or the fixed text of an interrupt, which the run state does not store. The question is the gate's.
    For a sender, the stop event carries it and steer, the text of the steer node.
    """
    error_message = None if error is None else str(error)
    if stop_reason == "end":
        _write_state(run_context, END, None)
    else:
        _write_state(
            run_context,
            node_name,
            handoff,
            stop_reason=stop_reason,
            error_message=error_message,
        )
    message = f"node '{node_name}': interrupted" if stop_reason == "interrupted" else error_message
    _record_event(
        run_context.run_record,
        node_name,
        progress_word,
        "stop",
        reason=stop_reason,
        node=node_name,
        **{key: run_context.state[key] for key in SPENT_AMOUNT_NAMES},
        **({} if message is None else {"message": message}),
        **({} if question is None else {"question": question}),
        **({} if sender is None else {"sender": sender, "steer": steer_text}),
    )
    echo(format_stop_line(run_context.state, stop_reason, question or steer_text, sender))


def _record_event(
    run_record: Path,
    progress_node: str,
    progress_word: str | None,
    event_kind: str,
    **fields: Any,
) -> None:
    """Print the event's progress line when it has one, then append the event to the journal."""
    if progress_word is not None:
        print(f"{progress_node}: {progress_word}", flush=True)
    _append_journal_event(run_record, event_kind, **fields)


def _append_journal_event(run_record: Path, event_kind: str, **fields: Any) -> None:
    """Append one event to the journal of the run record: one write per line under the in-process lock."""
    now = datetime.now(UTC).isoformat(timespec="seconds")
    line = json.dumps({"event": event_kind, "time": now, **fields}) + "\n"
    with _JOURNAL_LOCK, (run_record / JOURNAL_FILE_NAME).open("a") as journal_file:
        journal_file.write(line)


def _name_next_node_run(run_context: _RunContext, node_name: str) -> str:
    """Count one more node run of the node and name it: <node>#<n>, n from 1 and never reset.

    The state is saved before the name is used, so a resume after an interruption
    names a new node run.
    """
    node_run_counts = run_context.state["node_runs"]
    node_run_counts[node_name] = node_run_counts.get(node_name, 0) + 1
    _save_state(run_context.state, run_context.directory)
    return f"{node_name}#{node_run_counts[node_name]}"


def parse_node_name(node_run_name: str) -> str:
    """Return the node name of a node run name."""
    return node_run_name.rpartition("#")[0]


def build_run_record_file_path(run_record: Path, node_run_name: str, suffix: str) -> Path:
    """Return the path of a node run file of the run record: `<node run>.<suffix>`."""
    return run_record / f"{node_run_name}.{suffix}"


def _build_run_state_file_path(directory: Path, node_run_name: str, suffix: str) -> Path:
    """Return the path of a node run file of the run state directory: `<node run>.<suffix>`."""
    return directory / _RUN_STATE_DIR / f"{node_run_name}.{suffix}"


def _take_session(
    workflow: WorkflowDefinition, state: dict[str, Any], node_name: str
) -> str | None:
    """Pop and return the stored agent session of the node, else the one a cut node run left."""
    stored_session = cast(str | None, state.get("sessions", {}).pop(node_name, None))
    if stored_session is not None or "agent" not in workflow["nodes"][node_name]:
        return stored_session
    return _read_cut_session(workflow, state, node_name)


def _read_cut_session(
    workflow: WorkflowDefinition, state: dict[str, Any], node_name: str
) -> str | None:
    """Return the session of the node's latest node run when it has no `end` event.

    The session is the one the stdout names, else the one of the last `outcome_request`
    event, else the one the last `start` event carries when no `fallback` event follows it.
    Only a `start` event session with no later `fallback` event keeps the stored session cost.
    """
    if node_name not in state.get("node_runs", {}):
        return None
    node_run_name = f"{node_name}#{state['node_runs'][node_name]}"
    run_record = get_run_record(state)
    node_run_events = _read_node_run_events(run_record, node_run_name)
    if node_run_events is None or "end" in [event.get("event") for event in node_run_events]:
        return None
    try:
        stdout_lines = _read_stdout_lines(run_record, node_run_name)
    except (OSError, UnicodeDecodeError):
        stdout_lines = []
    node_definition = workflow["nodes"][node_name]
    harness = find_harness(resolve_agent_settings(node_definition, workflow["defaults"])["harness"])
    start_session = None
    for event in node_run_events:
        if event.get("event") == "start":
            start_session = read_last_value([event], "session")
        elif event.get("event") == "fallback":
            start_session = None
    session = (
        harness.read_session(stdout_lines)
        or _read_outcome_request_session(node_run_events)
        or start_session
    )
    if session != start_session:
        _store_session_cost(state, node_name, 0.0)
    return session


def _read_outcome_request_session(node_run_events: list[dict[str, Any]]) -> str | None:
    """Return the session of the last `outcome_request` event of a node run, or None."""
    outcome_requests = (
        event for event in node_run_events if event.get("event") == "outcome_request"
    )
    return read_last_value(outcome_requests, "session")


def _read_node_run_events(run_record: Path, node_run_name: str) -> list[dict[str, Any]] | None:
    """Return the journal events of the node run, or None when the journal does not parse."""
    try:
        journal = read_journal(run_record)
    except ValueError:
        return None
    return [
        event for event in journal if isinstance(event, dict) and event.get("node") == node_run_name
    ]


def _store_interrupted_session(
    run_context: _RunContext,
    node_run_name: str,
    node_definition: NodeDefinition,
    resumed_session: str | None,
) -> None:
    """Store the session an interrupted agent node run's stdout names, else the one it resumed.

    After an outcome request, the resumed session is the one of the `outcome_request` event.
    A stored session other than the resumed one starts with no session cost.
    """
    node_run_events = _read_node_run_events(run_context.run_record, node_run_name) or []
    resumed_session = _read_outcome_request_session(node_run_events) or resumed_session
    harness = find_harness(
        resolve_agent_settings(node_definition, run_context.workflow["defaults"])["harness"]
    )
    session = _read_node_run_session(run_context, harness, node_run_name, resumed_session)
    if session is None:
        return
    node_name = parse_node_name(node_run_name)
    run_context.state.setdefault("sessions", {})[node_name] = session
    if session != resumed_session:
        _store_session_cost(run_context.state, node_name, 0.0)
    _save_state(run_context.state, run_context.directory)


def _take_session_and_start_node_run(
    run_context: _RunContext,
    node_name: str,
    node_definition: NodeDefinition,
    handoff: tuple[str, str] | None,
    branch: _Branch | None = None,
) -> tuple[str, str | None, dict[str, str]]:
    """Take the node's agent session, name the node run, and journal its start.

    It returns the node run name, the agent session that the node run resumes, and the delivered
    slots.
    """
    # _take_session runs before _name_next_node_run saves the state, so the saved state holds
    # no session while the node run is in progress. An interruption stores the session
    # of the node run.
    resumed_session = _take_session(run_context.workflow, run_context.state, node_name)
    kept_branches = None
    if "map" in node_definition:
        # The save of _name_next_node_run writes the fan-out before the first node run of a branch.
        kept_branches = _enter_fan_out(run_context, node_name, node_definition, handoff)
    node_run_name = _name_next_node_run(run_context, node_name)
    store = run_context.state.get("store", {})
    delivered_slots = _collect_delivered_slots(
        store if branch is None else _build_branch_store(branch, store), node_definition
    )
    _start_node_run(
        run_context,
        node_run_name,
        node_definition,
        handoff,
        delivered_slots,
        branch=branch,
        session=resumed_session,
        kept_branches=kept_branches,
    )
    return node_run_name, resumed_session, delivered_slots


def _enter_fan_out(
    run_context: _RunContext,
    map_name: str,
    node_definition: NodeDefinition,
    handoff: tuple[str, str] | None,
) -> dict[str, str] | None:
    """Hold in the run state the fan-out of the map node run, which receives the handoff.

    It goes on with the fan-out that the run state holds for the map node, else it starts a new one.
    It returns the outcome of each branch that has one by its first node, in map order, and None for
    a new fan-out.
    """
    fan_outs = run_context.state.setdefault("fan_out", {})
    held_fan_out = fan_outs.get(map_name)
    branch_entries = _choose_branch_entries(run_context.state, map_name, node_definition, handoff)
    fan_outs[map_name] = {
        "store": dict(run_context.state.get("store", {}))
        if held_fan_out is None
        else held_fan_out["store"],
        "branches": branch_entries,
    }
    if held_fan_out is None:
        return None
    return {
        first_node: entry["outcome"]
        for first_node, entry in branch_entries.items()
        if "outcome" in entry
    }


def _choose_branch_entries(
    state: dict[str, Any],
    map_name: str,
    node_definition: NodeDefinition,
    handoff: tuple[str, str] | None,
) -> dict[str, dict[str, Any]]:
    """Return the entry of each branch of the next map node run by its first node, in map order.

    It reads the fan-out that the run state holds for the map node and changes no state.
    """
    held_fan_out = state.get("fan_out", {}).get(map_name)
    held_branch_entries = {} if held_fan_out is None else held_fan_out["branches"]
    return {
        first_node: _choose_branch_entry(
            held_branch_entries.get(first_node), node_definition["branches"][first_node], handoff
        )
        for first_node in node_definition["map"]
    }


def _list_nodes_where_branches_start(
    state: dict[str, Any], map_name: str, node_definition: NodeDefinition
) -> list[str]:
    """Return the node where each branch of the next map node run starts, in map order."""
    branch_entries = _choose_branch_entries(state, map_name, node_definition, None)
    return [entry["node"] for entry in branch_entries.values() if "outcome" not in entry]


def _choose_branch_entry(
    held_entry: dict[str, Any] | None,
    branch_nodes: list[str],
    handoff: tuple[str, str] | None,
) -> dict[str, Any]:
    """Return the held entry of the branch, else a new entry at its first node with the handoff.

    branch_nodes holds the nodes of the branch, the first node first. A held entry that names a node
    outside them gives a new entry, which keeps the dropped_instruction and the
    awaited_visit_budget of the held one.
    """
    if held_entry is None:
        return _build_branch_entry(branch_nodes[0], handoff, False)
    if "outcome" in held_entry or held_entry["node"] in branch_nodes:
        return held_entry
    return _build_branch_entry(
        branch_nodes[0],
        handoff,
        held_entry["dropped_instruction"],
        held_entry.get("awaited_visit_budget"),
    )


def _build_branch_entry(
    node_name: str,
    handoff: tuple[str, str] | None,
    dropped_instruction: bool,
    awaited_visit_budget: str | None = None,
) -> dict[str, Any]:
    """Return the entry of a branch that runs the node next with the handoff."""
    entry = {"node": node_name, "handoff": handoff, "dropped_instruction": dropped_instruction}
    if awaited_visit_budget is not None:
        entry["awaited_visit_budget"] = awaited_visit_budget
    return entry


def _collect_delivered_slots(
    store: dict[str, str], node_definition: NodeDefinition
) -> dict[str, str]:
    """Return the slots the node reads that the store holds, in read order."""
    return {slot: store[slot] for slot in node_definition.get("read", []) if slot in store}


def _start_node_run(
    run_context: _RunContext,
    node_run_name: str,
    node_definition: NodeDefinition,
    handoff: tuple[str, str] | None,
    delivered_slots: dict[str, str],
    branch: _Branch | None = None,
    session: str | None = None,
    kept_branches: dict[str, str] | None = None,
) -> None:
    """Create the output files of a command or agent node run, then journal its start.

    The start event carries kind, the node's kind, and harness, the harness the node run
    resolves, only for an agent node run. It carries script, the absolute path of the resolved
    script, only for a script node run.
    The start event of a fanned-out node run carries map, the map node, and branch, the first node
    of the branch.
    It carries store, the delivered slots, only when there are any, session only when the node
    run resumes one, and head, the SHA of HEAD, only for a command or agent node run in a work
    tree with a commit. It carries kept_branches only for a map node run that goes on with a
    fan-out.
    """
    if "map" not in node_definition:
        for stream in ("stdout", "stderr"):
            build_run_record_file_path(run_context.run_record, node_run_name, stream).touch()
    defaults = run_context.workflow["defaults"]
    _append_journal_event(
        run_context.run_record,
        "start",
        node=node_run_name,
        kind=find_node_kind(node_definition),
        **(
            {"harness": resolve_agent_settings(node_definition, defaults)["harness"]}
            if "agent" in node_definition
            else {}
        ),
        handoff={"source": handoff[0], "text": handoff[1]} if handoff else None,
        **({"script": node_definition["script_path"]} if "script_path" in node_definition else {}),
        **({"store": delivered_slots} if delivered_slots else {}),
        **_build_branch_fields(branch),
        **({} if session is None else {"session": session}),
        **({} if kept_branches is None else {"kept_branches": kept_branches}),
        **_build_head_field(run_context.directory, node_definition),
    )


def _build_branch_fields(branch: _Branch | None) -> dict[str, str]:
    """Return the map and branch fields of the event of a fanned-out node run, else none."""
    return {} if branch is None else {"map": branch.map_name, "branch": branch.first_node}


def _build_head_field(directory: Path, node_definition: NodeDefinition) -> dict[str, str]:
    """Return the head field of a command or agent node run's event, empty without a HEAD."""
    head = None if "map" in node_definition else read_head(directory)
    return {} if head is None else {"head": head}


def _end_node_run(
    run_context: _RunContext,
    node_run_name: str,
    node_definition: NodeDefinition,
    outcome_or_failure: OutcomeEntry | str,
    passed_handoff: tuple[str, str] | None,
    cost: float,
    session: str | None,
    target: str | None = None,
    branch: _Branch | None = None,
    changed_values: dict[str, float] | None = None,
) -> None:
    """Store the session and the slot handoff of the node run, then record its end with its progress line.

    A node with a store slot keeps the text of the passed handoff there; a node run that passes
    no handoff, or whose outcome routes to a steer node, leaves the slot.
    The progress word is the name of the outcome entry, or `failure`. The event carries outcome and
    tone of the outcome entry, or failure with the failure text. It carries the text of the passed
    handoff as handoff, and null for an outcome entry that forwards. The event carries map, null
    for a node run that is not fanned out. The end of a fanned-out node run also carries branch,
    carries no spent amounts, and saves the run state. The event carries session only when the
    node run has one,
    changed_values only when the chosen transition entry changed a value, and head, the SHA of
    HEAD, unless the node is a map node or the directory has no HEAD.
    """
    node_name = parse_node_name(node_run_name)
    handoff_text = None if passed_handoff is None else passed_handoff[1]
    if isinstance(outcome_or_failure, OutcomeEntry):
        progress_word = outcome_or_failure.name
        end_fields = {"outcome": outcome_or_failure.name, "tone": outcome_or_failure.tone}
        event_handoff = None if outcome_or_failure.handoff == "forward" else handoff_text
    else:
        progress_word = "failure"
        end_fields = {"failure": outcome_or_failure}
        event_handoff = handoff_text
    # A fan-out ends its node runs from several threads.
    with _STATE_LOCK:
        if session is not None:
            run_context.state.setdefault("sessions", {})[node_name] = session
        wrote_slot = _write_slot(run_context, node_definition, handoff_text, target)
        if branch is not None or session is not None or wrote_slot:
            _save_state(run_context.state, run_context.directory)
    spent_amounts = (
        {} if branch is not None else {key: run_context.state[key] for key in SPENT_AMOUNT_NAMES}
    )
    branch_fields = _build_branch_fields(branch)
    _record_event(
        run_context.run_record,
        parse_node_name(format_display_name({"node": node_run_name, **branch_fields})),
        progress_word,
        "end",
        node=node_run_name,
        **end_fields,
        handoff=event_handoff,
        target=target,
        **{"map": None, **branch_fields},
        cost=cost,
        **({} if session is None else {"session": session}),
        **({"changed_values": changed_values} if changed_values else {}),
        **spent_amounts,
        **_build_head_field(run_context.directory, node_definition),
    )


def _write_slot(
    run_context: _RunContext,
    node_definition: NodeDefinition,
    handoff_text: str | None,
    target: str | None,
) -> bool:
    """Write the text to the node's slot in the run state in memory and return whether it wrote.

    A node without store, a missing text, and a steer node as the target leave the slot.
    """
    if (
        "store" not in node_definition
        or handoff_text is None
        or _is_steer_node(run_context.workflow, target)
    ):
        return False
    run_context.state.setdefault("store", {})[node_definition["store"]] = handoff_text
    return True


def _collect_descendant_pidfds(spawn_pid: int, descendant_pidfds: list[int]) -> None:
    """Append a pidfd for each descendant of the spawn, found through the parent links in /proc."""
    child_pids_by_parent_pid: dict[int, list[int]] = {}
    for entry in os.listdir("/proc"):
        if entry.isdigit():
            with suppress(FileNotFoundError, ProcessLookupError):
                stat_after_name = Path(f"/proc/{entry}/stat").read_bytes().rpartition(b")")[2]
                parent_pid = int(stat_after_name.split()[1])
                child_pids_by_parent_pid.setdefault(parent_pid, []).append(int(entry))
    parent_pids_to_follow = [spawn_pid]
    while parent_pids_to_follow:
        for child_pid in child_pids_by_parent_pid.get(parent_pids_to_follow.pop(), []):
            with suppress(ProcessLookupError):
                descendant_pidfds.append(os.pidfd_open(child_pid))
            parent_pids_to_follow.append(child_pid)


def _kill_descendant_pidfds(descendant_pidfds: list[int]) -> None:
    """Send SIGKILL through each pidfd, then close it."""
    for descendant_pidfd in descendant_pidfds:
        with suppress(ProcessLookupError):
            signal.pidfd_send_signal(descendant_pidfd, signal.SIGKILL)
        os.close(descendant_pidfd)


def _cancel_process(process: subprocess.Popen[bytes]) -> None:
    """Kill the process group and every descendant of the process, reap it, then remove its container.

    A gone process is no error.
    """
    spawn_container = _PROCESSES_IN_PROGRESS.get(process)
    with suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGSTOP)
    descendant_pidfds: list[int] = []
    try:
        if process.returncode is None:
            _collect_descendant_pidfds(process.pid, descendant_pidfds)
    finally:
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
        _kill_descendant_pidfds(descendant_pidfds)
        process.wait()
        if spawn_container is not None:
            remove_container(spawn_container.name, spawn_container.env)


def _cancel_spawn_at_hard_limit(process: subprocess.Popen[bytes]) -> None:
    """Send SIGINT to the process group of the spawn, wait for the spawn to exit, then cancel it.

    It also kills each descendant that the spawn has before the SIGINT.
    """
    descendant_pidfds: list[int] = []
    try:
        _collect_descendant_pidfds(process.pid, descendant_pidfds)
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGINT)
        with suppress(subprocess.TimeoutExpired):
            process.wait(timeout=_HARD_LIMIT_SIGINT_WAIT_SECONDS)
    finally:
        _cancel_process(process)
        _kill_descendant_pidfds(descendant_pidfds)


def _cancel_processes_in_progress() -> None:
    """Cancel every process in progress.

    _start_registered_process refuses new processes until the caller clears _PROCESSES_REFUSED.
    """
    with _PROCESSES_IN_PROGRESS_LOCK:
        _PROCESSES_REFUSED.set()
        processes_in_progress = list(_PROCESSES_IN_PROGRESS)
    for process in processes_in_progress:
        _cancel_process(process)


@contextmanager
def _open_spawn_thread_pool(max_workers: int) -> Iterator[ThreadPoolExecutor]:
    """Yield a thread pool that starts processes; an interrupt cancels them before the pool ends.

    Every thread of the pool starts before the pool yields.
    The pool clears _PROCESSES_REFUSED when it ends.
    """
    try:
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            try:
                # Each task waits up to 1 s for its release, so each submit starts one thread.
                thread_releases: queue.SimpleQueue[None] = queue.SimpleQueue()
                try:
                    for _ in range(max_workers):
                        pool.submit(thread_releases.get, timeout=1)
                finally:
                    for _ in range(max_workers):
                        thread_releases.put(None)
                yield pool
            except KeyboardInterrupt:
                _cancel_processes_in_progress()
                raise
    finally:
        _PROCESSES_REFUSED.clear()


def _wait_for_futures(futures: Sequence[Future[Any]]) -> None:
    """Wait until every future is done, and raise no exception of a future."""
    done_futures: queue.SimpleQueue[Future[Any]] = queue.SimpleQueue()
    for future in futures:
        future.add_done_callback(done_futures.put)
    pending_count = len(futures)
    while pending_count:
        with suppress(queue.Empty):
            done_futures.get(timeout=_FUTURE_WAIT_INTERVAL_SECONDS)
            pending_count -= 1


def _build_spawn_failure(node_run_name: str, error: Exception | str) -> NodeFailure:
    """Return the failure of a node run whose command cannot start."""
    return NodeFailure(f"node '{parse_node_name(node_run_name)}': spawn failure: {error}")


def _split_command(node_run_name: str, command: str | list[str]) -> list[str]:
    """Return the argv of the command: a text splits with shlex.split, a list stays as it is."""
    try:
        return shlex.split(command) if isinstance(command, str) else command
    except ValueError as error:
        raise _build_spawn_failure(node_run_name, error) from error


def _start_registered_process(
    argv: list[str],
    directory: Path,
    env: dict[str, str] | None,
    stdin: IO[bytes] | int,
    stdout: IO[str] | int,
    stderr: IO[str] | None,
    pass_fds: tuple[int, ...],
    spawn_container: _SpawnContainer | None,
) -> subprocess.Popen[bytes]:
    """Start argv in its own process group in the directory and add it to _PROCESSES_IN_PROGRESS.

    It raises KeyboardInterrupt while _PROCESSES_REFUSED is set.
    """
    # The lock spans the check, the start, and the add: _cancel_processes_in_progress sees the
    # process or this function refuses it.
    with _PROCESSES_IN_PROGRESS_LOCK:
        if _PROCESSES_REFUSED.is_set():
            raise KeyboardInterrupt
        process = subprocess.Popen(
            argv,
            cwd=directory,
            env=env,
            stdin=stdin,
            stdout=stdout,
            stderr=stderr,
            start_new_session=True,
            pass_fds=pass_fds,
        )
        _PROCESSES_IN_PROGRESS[process] = spawn_container
    return process


def _start_spawn(
    run_context: _RunContext,
    node_run_name: str,
    command: str | list[str],
    env: dict[str, str] | None,
    prompt: str | None,
    container_name: str | None,
    pass_fds: tuple[int, ...] = (),
) -> subprocess.Popen[bytes]:
    """Open the node run files of the run record and start the command in the target directory.

    It raises KeyboardInterrupt for a refused spawn. The caller closes the descriptors of pass_fds.
    """
    run_record = run_context.run_record
    try:
        argv = _split_command(node_run_name, command)
        prompt_path = build_run_record_file_path(run_record, node_run_name, "prompt")
        if prompt is not None:
            prompt_path.write_text(prompt, encoding="utf-8")
        with (
            build_run_record_file_path(run_record, node_run_name, "stdout").open("w") as stdout,
            build_run_record_file_path(run_record, node_run_name, "stderr").open("w") as stderr,
            prompt_path.open("rb")
            if prompt is not None
            else nullcontext(subprocess.DEVNULL) as stdin,
        ):
            process = _start_registered_process(
                argv,
                run_context.directory,
                env,
                stdin,
                stdout,
                stderr,
                pass_fds,
                None if container_name is None else _SpawnContainer(container_name, env),
            )
    except (OSError, ValueError, IndexError) as error:
        raise _build_spawn_failure(node_run_name, error) from error
    return process


def _compute_remaining_time(state: dict[str, Any], spent_time: float) -> float | None:
    """Return the time left to the hard limit, or None when the hard limit stops no node run.

    It stops none without a hard limit, and while the run state holds continue.
    """
    hard_time_limit: float | None = state["budget"].get("time_hard")
    if hard_time_limit is None or "continue" in state:
        return None
    return hard_time_limit - spent_time


def _start_and_wait_for_spawn(
    run_context: _RunContext,
    node_run_name: str,
    command: str | list[str],
    spent_time: float,
    env: dict[str, str] | None,
    prompt: str | None,
    container_name: str | None,
    pass_fds: tuple[int, ...],
    started_spawns: list[subprocess.Popen[bytes]],
) -> subprocess.Popen[bytes]:
    """Start the spawn, add it to started_spawns, and wait for it up to the hard limit; see _spawn.

    This function runs in a thread other than the main thread, and it has no interrupt handler.
    The spawn stays in _PROCESSES_IN_PROGRESS: the caller removes it.
    """
    with _STATE_LOCK:
        timeout = _compute_remaining_time(run_context.state, spent_time)
    process = _start_spawn(
        run_context, node_run_name, command, env, prompt, container_name, pass_fds
    )
    started_spawns.append(process)
    try:
        process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        _cancel_spawn_at_hard_limit(process)
        if _PROCESSES_REFUSED.is_set():
            raise KeyboardInterrupt from None
        with _STATE_LOCK:
            message = _describe_reached_budget(
                run_context.state, parse_node_name(node_run_name), "budget.time_hard"
            )
        raise _HardLimitFailure(message) from None
    if _PROCESSES_REFUSED.is_set():
        raise KeyboardInterrupt
    return process


def _call_in_spawn_thread[Result](spawn_call: Callable[[], Result]) -> Result:
    """Return the result of the call that starts a registered process and waits for it.

    When the main thread calls, a spawn thread makes the call, the main thread waits for the spawn
    thread with _wait_for_futures, and an interrupt cancels the processes in progress.
    """
    if threading.current_thread() is not threading.main_thread():
        return spawn_call()
    with _open_spawn_thread_pool(1) as pool:
        spawn_future = pool.submit(spawn_call)
        _wait_for_futures([spawn_future])
        return spawn_future.result()


def _unregister_processes(processes: Sequence[subprocess.Popen[bytes]]) -> None:
    """Remove the processes from _PROCESSES_IN_PROGRESS."""
    with _PROCESSES_IN_PROGRESS_LOCK:
        for process in processes:
            del _PROCESSES_IN_PROGRESS[process]


def _spawn(
    run_context: _RunContext,
    node_run_name: str,
    command: str | list[str],
    spent_time: float,
    env: dict[str, str] | None = None,
    prompt: str | None = None,
    container_name: str | None = None,
    pass_fds: tuple[int, ...] = (),
) -> subprocess.Popen[bytes]:
    """Run the command in its own process group in the target directory; write its output to the run record.

    The command reads the prompt on stdin when _spawn receives one, and no stdin otherwise.
    The command runs in env, which defaults to workgraph's environment.
    The command receives the descriptors of pass_fds, and _spawn closes them when it ends.
    A spawn of podman run receives the name of its container, which a cancellation removes with
    podman in env.
    When the spent time reaches the hard limit, _spawn sends SIGINT to the process group of the
    spawn, waits up to _HARD_LIMIT_SIGINT_WAIT_SECONDS for the spawn to exit, cancels it, and
    raises _HardLimitFailure. It waits without a timeout while the run state holds continue.
    An interrupt during the start or the wait cancels the spawn before _spawn raises
    KeyboardInterrupt. _spawn also raises KeyboardInterrupt for a spawn that _start_spawn
    refuses, and for a spawn that ends while _PROCESSES_REFUSED is set.
    """
    started_spawns: list[subprocess.Popen[bytes]] = []
    spawn_call = partial(
        _start_and_wait_for_spawn,
        run_context,
        node_run_name,
        command,
        spent_time,
        env,
        prompt,
        container_name,
        pass_fds,
        started_spawns,
    )
    try:
        return _call_in_spawn_thread(spawn_call)
    finally:
        # A spawn that ended stays in _PROCESSES_IN_PROGRESS until here: an interrupt in the main
        # thread still cancels its process group.
        _unregister_processes(started_spawns)
        for descriptor in pass_fds:
            os.close(descriptor)


def _spawn_in_container(
    run_context: _RunContext,
    node_run_name: str,
    node_definition: NodeDefinition,
    command: str | list[str],
    env: dict[str, str],
    spent_time: float,
    prompt: str | None = None,
    harness_written_paths: list[str] | None = None,
    harness_name: str | None = None,
    harness_variables: dict[str, str] | None = None,
) -> subprocess.Popen[bytes]:
    """Run the command in a podman container that holds the access of the node; see _spawn.

    A command text splits with shlex.split. The container reads the prompt on stdin when
    _spawn_in_container receives one. The container mounts the harness written paths, the paths
    the harness wrote for the spawn, read-write for the harness "copilot" and read-only for every
    other harness. The container receives the harness variables.
    podman reads the seccomp profile of the container from a memfd of the spawn.
    A node run with hosts and no open rule gets the network of
    _start_network_of_node_run_with_hosts, and the harness name selects its proxy variables.
    podman runs the network hook of the hook directory, and the container finds the pinned address
    of each pinned host in /etc/hosts.
    Before the checks of a node run with hosts, it creates the missing components of the read-only
    paths of the access; a failure of that step raises the spawn failure of the node run.
    """
    harness_variables = harness_variables or {}
    command_argv = _split_command(node_run_name, command)
    target_directory = os.path.realpath(run_context.directory)
    home_directory = _build_run_state_file_path(
        run_context.directory, node_run_name, "home"
    ).absolute()
    access = resolve_access(node_definition, run_context.workflow["defaults"])
    try:
        create_read_only_path_mount_points(run_context.user_configuration, access)
    except SandboxingError as error:
        raise _build_spawn_failure(node_run_name, error) from error
    container_mounts = list_container_mounts(
        run_context.user_configuration,
        access,
        env,
        node_definition.get("script_path"),
        harness_written_paths or [],
        target_directory,
        home_directory,
        harness_written_paths_read_only=harness_name != "copilot",
    )
    home_variables = list_home_variables(run_context.user_configuration, access)
    entry_variables = list_entry_variables(run_context.user_configuration, access)
    container_name = f"workgraph-{secrets.token_hex(8)}"
    network_rule = merge_network_rules(run_context.user_configuration, access)

    def report_denial(host: str, port: int) -> None:
        _append_journal_event(
            run_context.run_record, "network_denied", node=node_run_name, host=host, port=port
        )

    proxy_port: int | None = None
    proxy_variables: dict[str, str] = {}
    hooks_directory: str | None = None
    pinned_addresses: dict[str, str] = {}
    try:
        with ExitStack() as network_cleanup:
            if network_rule.hosts and not network_rule.open:
                proxy, hook_directory, pinned_addresses = network_cleanup.enter_context(
                    _start_network_of_node_run_with_hosts(
                        node_run_name, network_rule, report_denial
                    )
                )
                proxy_port = proxy.port
                proxy_variables = list_proxy_variables(proxy.port, harness_name)
                hooks_directory = str(hook_directory)
            create_home_directory(home_directory, container_mounts)
            env_file_descriptor = create_env_file(entry_variables)
            seccomp_profile_descriptor = create_seccomp_profile_file(
                cast(str, run_context.user_configuration.seccomp_profile)
            )
            podman_argv = build_podman_argv(
                container_name,
                node_run_name,
                run_context.user_configuration,
                target_directory,
                container_mounts,
                env,
                home_variables,
                command_argv,
                interactive=prompt is not None,
                network_rule=network_rule,
                proxy_port=proxy_port,
                proxy_variables=proxy_variables,
                harness_variables=harness_variables,
                entry_variables=entry_variables,
                env_file_descriptor=env_file_descriptor,
                unmask_proc=is_proc_unmasked(run_context.user_configuration, access),
                hooks_directory=hooks_directory,
                pinned_addresses=pinned_addresses,
                seccomp_profile_descriptor=seccomp_profile_descriptor,
            )
            return _spawn(
                run_context,
                node_run_name,
                podman_argv,
                spent_time,
                {**env, **home_variables, **proxy_variables, **harness_variables},
                prompt,
                container_name,
                pass_fds=(
                    seccomp_profile_descriptor,
                    *([] if env_file_descriptor is None else [env_file_descriptor]),
                ),
            )
    finally:
        shutil.rmtree(home_directory, ignore_errors=True)


@contextmanager
def _start_network_of_node_run_with_hosts(
    node_run_name: str, network_rule: NetworkRule, report_denial: Callable[[str, int], None]
) -> Iterator[tuple[ConnectProxy, Path, dict[str, str]]]:
    """Yield the proxy, the hook directory, and the pinned addresses of a node run with hosts.

    The node run needs ip on PATH and host entry ports that differ from its loopback ports and
    from the proxy port. The hook directory holds the hook file of the network hook, and the proxy
    relays the direct connections to the pinned pairs. The exit closes the proxy and removes the
    hook directory.
    """
    ip_path = shutil.which("ip")
    if ip_path is None:
        raise _build_spawn_failure(node_run_name, "a node run with hosts needs ip on PATH")
    proxy = start_connect_proxy(network_rule.hosts, report_denial)
    hook_directory: Path | None = None
    try:
        host_entry_ports = {port for _, port in network_rule.hosts}
        if conflicting_ports := host_entry_ports & network_rule.loopback_ports:
            raise _build_spawn_failure(
                node_run_name,
                f"host entry port {min(conflicting_ports)} is a loopback port of the node run",
            )
        if proxy.port in host_entry_ports:
            raise _build_spawn_failure(
                node_run_name, f"host entry port {proxy.port} is the proxy port"
            )
        pinned_addresses = resolve_pinned_addresses(network_rule.hosts)
        pinned_pairs = frozenset(
            (pinned_addresses[host], port)
            for host, port in network_rule.hosts
            if host in pinned_addresses
        )
        hook_directory = Path(tempfile.mkdtemp(prefix="workgraph-hooks-"))
        descriptor_socket_path = hook_directory / "listeners.sock"
        descriptor_listener = socket.socket(socket.AF_UNIX)
        descriptor_listener.bind(str(descriptor_socket_path))
        descriptor_listener.listen()
        write_network_hook_file(hook_directory, descriptor_socket_path, ip_path, pinned_pairs)
        proxy.relay_direct_connections(descriptor_listener, pinned_pairs)
        yield proxy, hook_directory, pinned_addresses
    finally:
        proxy.close()
        if hook_directory is not None:
            shutil.rmtree(hook_directory, ignore_errors=True)


def _read_environment_without_node_run_file_variables() -> dict[str, str]:
    """Return the environment of workgraph without the NODE_RUN_FILE_VARIABLES."""
    return {
        name: value for name, value in os.environ.items() if name not in NODE_RUN_FILE_VARIABLES
    }


def _read_last_node_run_output_lines(output_path: Path) -> list[str]:
    """Return the last lines of a node run output file, with each invalid UTF-8 byte replaced.

    The file is read line by line, so only the kept lines stay in memory.
    """
    with output_path.open("rb") as output_file:
        last_lines = collections.deque(output_file, maxlen=_COMMAND_HANDOFF_OUTPUT_LINE_LIMIT)
    return [line.removesuffix(b"\n").decode("utf-8", errors="replace") for line in last_lines]


def _read_container_start_failure_reason(
    run_record: Path, node_run_name: str, exit_code: int
) -> str | None:
    """Return the reason that catatonit or podman gives on the first stderr line, else None.

    catatonit gives it with exit code 1 when it cannot start the command. podman gives it with a
    _PODMAN_ERROR_EXIT_CODES code on its own error.
    """
    if exit_code != 1 and exit_code not in _PODMAN_ERROR_EXIT_CODES:
        return None
    stderr_path = build_run_record_file_path(run_record, node_run_name, "stderr")
    with stderr_path.open("rb") as stderr_file:
        first_line = stderr_file.readline().removesuffix(b"\n").decode("utf-8", errors="replace")
    if exit_code == 1 and first_line.startswith(_CATATONIT_LINE_PREFIX):
        _, marker, reason = first_line.partition(_CATATONIT_EXEC_FAILURE_MARKER)
        return reason if marker else None
    if exit_code in _PODMAN_ERROR_EXIT_CODES and first_line.startswith(_PODMAN_ERROR_LINE_PREFIX):
        return first_line.removeprefix(_PODMAN_ERROR_LINE_PREFIX)
    return None


def _format_command_handoff(
    node_run_name: str,
    command: str,
    exit_code: int,
    outcome_entry: OutcomeEntry,
    run_record: Path,
) -> str:
    """Return the handoff of a command node run: the header, then the sections that the outcome entry selects.

    A section holds the last lines of a non-empty node run output file.
    """
    output_paths = {
        stream: build_run_record_file_path(run_record, node_run_name, stream)
        for stream in ("stdout", "stderr")
    }
    header = "\n".join(
        [command, f"exit {exit_code} -> {outcome_entry.name}", *map(str, output_paths.values())]
    )
    sections = [header]
    for stream, path in output_paths.items():
        if outcome_entry.handoff not in ("output", stream):
            continue
        lines = _read_last_node_run_output_lines(path)
        if lines:
            sections.append("\n".join([f"{stream}:", *lines]))
    return "\n\n".join(sections)


def _write_node_run_text_file(directory: Path, node_run_name: str, suffix: str, text: str) -> str:
    """Write the text in UTF-8 to the run state file with the suffix and return its absolute path."""
    file_path = _build_run_state_file_path(directory, node_run_name, suffix).absolute()
    file_path.write_text(text, encoding="utf-8")
    return str(file_path)


def _choose_command_outcome_entry(
    outcome_entries: tuple[OutcomeEntry, ...], exit_code: int
) -> OutcomeEntry:
    """Return the outcome entry that lists the exit code, else the catch-all entry."""
    for outcome_entry in outcome_entries:
        if isinstance(outcome_entry.exit_codes, tuple) and exit_code in outcome_entry.exit_codes:
            return outcome_entry
    return next(entry for entry in outcome_entries if entry.exit_codes == "catchall")


def _run_command(
    run_context: _RunContext,
    node_run_name: str,
    node_definition: NodeDefinition,
    handoff: tuple[str, str] | None,
    instruction: str | None,
    delivered_slots: dict[str, str],
    spent_time: float,
) -> _NodeRunResult:
    """Run the command and end with the outcome entry that lists its exit code, else the catch-all entry.

    An outcome entry whose `handoff` is `forward` or `none` reports no handoff. Any other outcome
    entry reports the handoff that the command run built. A command node reports no cost.

    A script node spawns its resolved script file, and the shebang of the file selects the
    interpreter. With sandboxing "podman", the command runs in a container. A container spawn that
    exits with code 1 and whose stderr file starts with the catatonit line raises the spawn failure
    with the text after `failed to exec pid1: `. A container spawn that exits with a code from 125
    to 127 and whose stderr file starts with `Error: ` raises it with the text after `Error: `.

    A node that reads slots finds them in the files of WORKGRAPH_STORE, and a node with an incoming
    handoff finds it in the file WORKGRAPH_HANDOFF names. A node run that receives an instruction
    finds it in the file WORKGRAPH_INSTRUCTION names. These variables are unset otherwise.
    """
    env = _read_environment_without_node_run_file_variables()
    if "read" in node_definition:
        store_directory = _build_run_state_file_path(
            run_context.directory, node_run_name, "store"
        ).absolute()
        store_directory.mkdir()
        for slot, slot_text in delivered_slots.items():
            (store_directory / slot).write_text(slot_text, encoding="utf-8")
        env["WORKGRAPH_STORE"] = str(store_directory)
    if handoff is not None:
        env["WORKGRAPH_HANDOFF"] = _write_node_run_text_file(
            run_context.directory, node_run_name, "handoff", handoff[1]
        )
    if instruction is not None:
        env["WORKGRAPH_INSTRUCTION"] = _write_node_run_text_file(
            run_context.directory, node_run_name, "instruction", instruction
        )
    # _spawn and _spawn_in_container split the text with shlex.split, which inverts shlex.join.
    command = (
        shlex.join([node_definition["script_path"]])
        if "script_path" in node_definition
        else node_definition["command"]
    )
    in_container = run_context.user_configuration.sandboxing == "podman"
    if in_container:
        process = _spawn_in_container(
            run_context, node_run_name, node_definition, command, env, spent_time
        )
    else:
        process = _spawn(run_context, node_run_name, command, spent_time, env)
    if in_container:
        reason = _read_container_start_failure_reason(
            run_context.run_record, node_run_name, process.returncode
        )
        if reason is not None:
            raise _build_spawn_failure(node_run_name, reason)
    outcome_entry = _choose_command_outcome_entry(node_definition["outcomes"], process.returncode)
    if outcome_entry.handoff in ("forward", "none"):
        return _NodeRunResult(outcome_entry, None, 0.0)
    return _NodeRunResult(
        outcome_entry,
        _format_command_handoff(
            node_run_name, command, process.returncode, outcome_entry, run_context.run_record
        ),
        0.0,
    )


def _run_node_by_kind(
    run_context: _RunContext,
    node_run_name: str,
    node_definition: NodeDefinition,
    handoff: tuple[str, str] | None,
    instruction: str | None,
    delivered_slots: dict[str, str],
    resumed_session: str | None,
    spent_time: float,
) -> _NodeRunResult:
    """Run the node as an agent node, a map node, or a command node."""
    if "agent" in node_definition:
        return _run_agent(
            run_context,
            node_run_name,
            node_definition,
            delivered_slots,
            handoff,
            instruction,
            spent_time,
            resumed_session,
        )
    if "map" in node_definition:
        return _run_map(run_context, node_run_name, node_definition, handoff, spent_time)
    return _run_command(
        run_context,
        node_run_name,
        node_definition,
        handoff,
        instruction,
        delivered_slots,
        spent_time,
    )


def _build_branch_store(branch: _Branch, store: dict[str, str]) -> dict[str, str]:
    """Return the store that a node of the branch reads.

    A slot that another branch writes holds its value at the start of the fan-out.
    """
    return {
        **branch.store_at_start,
        **{slot: text for slot, text in store.items() if slot not in branch.other_branch_slots},
    }


def _start_fanned_out_node_run(
    run_context: _RunContext,
    branch: _Branch,
    node_name: str,
    handoff: tuple[str, str] | None,
) -> tuple[str, str | None, dict[str, str]] | None:
    """Start a node run of the branch and return what _take_session_and_start_node_run returns.

    It returns None when no time is left, and raises KeyboardInterrupt while _PROCESSES_REFUSED is set.
    Each of these starts no node run.
    """
    node_definition = run_context.workflow["nodes"][node_name]
    # The two locks make the checks and the start event one step for _cancel_processes_in_progress.
    with _STATE_LOCK, _PROCESSES_IN_PROGRESS_LOCK:
        if _PROCESSES_REFUSED.is_set():
            raise KeyboardInterrupt
        remaining_time = _compute_remaining_time(run_context.state, branch.compute_spent_time())
        if remaining_time is not None and remaining_time <= 0:
            return None
        return _take_session_and_start_node_run(
            run_context, node_name, node_definition, handoff, branch
        )


def _end_fanned_out_node_run(
    run_context: _RunContext,
    branch: _Branch,
    node_run_name: str,
    handoff: tuple[str, str] | None,
    result: _NodeRunResult,
) -> bool:
    """End a node run of a branch with an outcome and replace the entry of the branch.

    A node without transitions targets END. A visit budget that is the first reached budget takes its
    budget transition. The entry names a reached visit budget without budget transition as
    awaited_visit_budget. It returns whether a reached budget keeps the branch from starting its
    next node.
    """
    node_name = parse_node_name(node_run_name)
    node_definition = run_context.workflow["nodes"][node_name]
    passed_handoff = _choose_passed_handoff(node_name, handoff, result)
    target = END
    changed_values: dict[str, float] = {}
    reached_budget: str | None = None
    budget_target: str | None = None
    budget_changed_values: dict[str, float] = {}
    awaited_visit_budget: str | None = None
    # The state lock makes the changes of the run state and the events one step.
    with _STATE_LOCK:
        run_context.state["spent_cost"] += result.cost
        _count_visit(run_context.state, node_name)
        if node_definition["transitions"]:
            chosen_entry, changed_values = _choose_entry_and_apply_value_changes(
                run_context.state,
                node_definition["transitions"][result.outcome.name],
                branch.compute_spent_time(),
            )
            target = chosen_entry.target
        if target != END:
            # The run state holds continue while the map node is the target of a budget transition.
            if "continue" not in run_context.state:
                reached_budget = _find_reached_limit(
                    {**run_context.state, "spent_time": branch.compute_spent_time()}
                )
            visit_budget = _find_reached_visit_budget(run_context.state, node_name)
            if visit_budget is not None:
                transition = _find_budget_transition(run_context.workflow, visit_budget)
                if transition is None:
                    awaited_visit_budget = visit_budget
                    reached_budget = reached_budget or visit_budget
                elif reached_budget is None:
                    reached_budget = visit_budget
                    budget_entry, budget_changed_values = _choose_entry_and_apply_value_changes(
                        run_context.state, transition, branch.compute_spent_time()
                    )
                    budget_target = budget_entry.target
        next_target = target if budget_target is None else budget_target
        branch_entries = run_context.state["fan_out"][branch.map_name]["branches"]
        if next_target == END:
            block = f"{branch.first_node}: {result.outcome.name}"
            # A block never holds the handoff that the map node received.
            if passed_handoff is not None and passed_handoff != branch.handoff:
                block += f"\n{passed_handoff[1]}"
            branch_entries[branch.first_node] = {"outcome": result.outcome.name, "block": block}
        else:
            dropped_instruction = branch_entries[branch.first_node]["dropped_instruction"]
            branch_entries[branch.first_node] = _build_branch_entry(
                next_target,
                passed_handoff,
                dropped_instruction or not _keeps_instruction(result.outcome, next_target),
                awaited_visit_budget,
            )
        # _end_node_run saves the entry, the spent cost, the visit count, and the slot together.
        _end_node_run(
            run_context,
            node_run_name,
            node_definition,
            result.outcome,
            passed_handoff,
            result.cost,
            result.session,
            target,
            branch=branch,
            changed_values=changed_values,
        )
        if reached_budget is not None:
            _append_budget_event(
                run_context,
                node_name,
                reached_budget,
                budget_target,
                budget_changed_values,
                branch,
            )
    return reached_budget is not None and budget_target is None


def _run_branch(run_context: _RunContext, branch: _Branch) -> _BranchSummary:
    """Run the nodes of the branch one after the other and return its summary.

    A node run that fails ends its branch, and the other branches go on.
    """
    branch_entries = run_context.state["fan_out"][branch.map_name]["branches"]
    branch_cost = 0.0
    while "outcome" not in (entry := branch_entries[branch.first_node]):
        node_name, handoff = entry["node"], _read_handoff(entry["handoff"])
        node_definition = run_context.workflow["nodes"][node_name]
        started_node_run = _start_fanned_out_node_run(run_context, branch, node_name, handoff)
        if started_node_run is None:
            # A branch without time for its next node counts as killed.
            return _BranchSummary(FAILURE, True, branch_cost, "")
        node_run_name, resumed_session, delivered_slots = started_node_run
        try:
            result = _run_node_by_kind(
                run_context,
                node_run_name,
                node_definition,
                handoff,
                None if entry["dropped_instruction"] else branch.instruction,
                delivered_slots,
                resumed_session,
                branch.compute_spent_time(),
            )
        except NodeFailure as error:
            with _STATE_LOCK:
                run_context.state["spent_cost"] += error.cost
                _end_node_run(
                    run_context,
                    node_run_name,
                    node_definition,
                    str(error),
                    None,
                    error.cost,
                    error.session,
                    branch=branch,
                )
            return _BranchSummary(
                FAILURE,
                isinstance(error, _HardLimitFailure),
                branch_cost + error.cost,
                f"{branch.first_node}: {FAILURE}\n{error}",
            )
        branch_cost += result.cost
        if _end_fanned_out_node_run(run_context, branch, node_run_name, handoff, result):
            return _BranchSummary(FAILURE, False, branch_cost, "", was_stopped=True)
    return _build_ended_branch_summary(entry, branch_cost)


def _build_ended_branch_summary(entry: dict[str, str], cost: float) -> _BranchSummary:
    """Return the summary of a branch from the entry that holds its outcome."""
    return _BranchSummary(entry["outcome"], False, cost, entry["block"])


def _run_fan_out(run_context: _RunContext, branches: list[_Branch]) -> tuple[_BranchSummary, ...]:
    """Run the branches in parallel and return the summary of each branch, in the given order."""
    if not branches:
        return ()
    with _open_spawn_thread_pool(len(branches)) as pool:
        branch_futures = [pool.submit(_run_branch, run_context, branch) for branch in branches]
        _wait_for_futures(branch_futures)
        return tuple(future.result() for future in branch_futures)


def _holds_outcome_condition(condition: OutcomeCondition, branch_outcomes: list[str]) -> bool:
    """Return whether one branch, for any, or every branch, for all, gave a name of the condition."""
    quantify = any if condition.quantifier == "any" else all
    return quantify(outcome in condition.outcome_names for outcome in branch_outcomes)


def _choose_map_outcome_entry(
    outcome_entries: tuple[OutcomeEntry, ...], branch_outcomes: list[str]
) -> OutcomeEntry:
    """Return the first outcome entry whose condition holds or that has no condition."""
    return next(
        entry
        for entry in outcome_entries
        if entry.condition is None or _holds_outcome_condition(entry.condition, branch_outcomes)
    )


def _run_map(
    run_context: _RunContext,
    node_run_name: str,
    node_definition: NodeDefinition,
    handoff: tuple[str, str] | None,
    spent_time: float,
) -> _NodeRunResult:
    """Run the branches of a map node run and return its result.

    A branch that waits starts no node run. It raises _HardLimitFailure after a kill in a branch,
    else _BudgetFailure when a budget stopped a branch or a branch waits. That failure names the
    first reached limit, and the visit budgets of the branches that wait when no limit is reached or
    no fanned-out node run started.
    """
    map_name = parse_node_name(node_run_name)
    started_monotonic = time.monotonic()
    nodes = run_context.workflow["nodes"]
    fan_out = run_context.state["fan_out"][map_name]
    waiting_branches = _collect_awaited_visit_budgets(run_context.state, nodes, map_name)
    branches_to_run = [
        _Branch(
            map_name,
            first_node,
            handoff,
            run_context.state.get("instruction"),
            spent_time,
            started_monotonic,
            fan_out["store"],
            frozenset(
                nodes[node_name]["store"]
                for other_first_node, node_names in node_definition["branches"].items()
                if other_first_node != first_node
                for node_name in node_names
                if "store" in nodes[node_name]
            ),
        )
        for first_node in node_definition["map"]
        if "outcome" not in fan_out["branches"][first_node] and first_node not in waiting_branches
    ]
    run_summaries = dict(
        zip(
            (branch.first_node for branch in branches_to_run),
            _run_fan_out(run_context, branches_to_run),
            strict=True,
        )
    )
    for first_node in waiting_branches:
        run_summaries[first_node] = _BranchSummary(FAILURE, False, 0.0, "", was_stopped=True)
    # A branch that does not run adds no cost.
    branch_summaries = [
        run_summaries.get(first_node)
        or _build_ended_branch_summary(fan_out["branches"][first_node], 0.0)
        for first_node in node_definition["map"]
    ]
    fanned_out_cost = sum(summary.cost for summary in branch_summaries)
    if any(summary.was_killed for summary in branch_summaries):
        raise _HardLimitFailure(
            _describe_reached_budget(run_context.state, map_name, "budget.time_hard"),
            fanned_out_cost,
        )
    if any(summary.was_stopped for summary in branch_summaries):
        reached_limit = None
        if branches_to_run:
            end_spent_time = spent_time + time.monotonic() - started_monotonic
            reached_limit = _find_reached_limit({**run_context.state, "spent_time": end_spent_time})
        if reached_limit is not None:
            raise _BudgetFailure(
                _describe_reached_budget(run_context.state, map_name, reached_limit),
                reached_limit,
                fanned_out_cost,
            )
        visit_budgets = list(
            _collect_awaited_visit_budgets(run_context.state, nodes, map_name).values()
        )
        raise _BudgetFailure(
            "\n".join(
                _describe_reached_budget(
                    run_context.state, split_value_name(visit_budget)[1], visit_budget
                )
                for visit_budget in visit_budgets
            ),
            visit_budgets[0],
            fanned_out_cost,
        )
    return _NodeRunResult(
        _choose_map_outcome_entry(
            node_definition["outcomes"],
            [summary.outcome_name for summary in branch_summaries],
        ),
        "\n\n".join(summary.handoff_block for summary in branch_summaries),
        fanned_out_cost,
    )


def _build_agent_message(
    agent_node_name: str,
    run_input: str,
    delivered_slots: dict[str, str],
    handoff: tuple[str, str] | None,
    resumed_session: str | None,
    instruction: str | None,
) -> str:
    """Build the user message of an agent node run.

    A fresh session receives the run input, the slot blocks, and the handoff; a resumed session
    receives the slot blocks and the handoff, or a fixed line when there is none. Both end with the
    instruction block.
    """
    slot_blocks = [f"Store {slot}:\n{text}" for slot, text in delivered_slots.items()]
    handoff_blocks = [] if handoff is None else [f"Handoff from {handoff[0]}:\n{handoff[1]}"]
    if resumed_session is None:
        leading_blocks = [run_input, *slot_blocks, *handoff_blocks]
    else:
        no_handoff_line = f"The run re-entered {agent_node_name} with no handoff."
        leading_blocks = [*slot_blocks, *(handoff_blocks or [no_handoff_line])]
    instruction_blocks = (
        [] if instruction is None else [f"Instruction from the human:\n{instruction}"]
    )
    return "\n\n".join([*leading_blocks, *instruction_blocks])


def _read_stdout_lines(run_record: Path, node_run_name: str) -> list[str]:
    """Read the lines a node run wrote to its stdout file in the run record, split at newlines only."""
    stdout_path = build_run_record_file_path(run_record, node_run_name, "stdout")
    return split_at_newlines(stdout_path.read_text(encoding="utf-8"))


def _read_node_run_session(
    run_context: _RunContext, harness: Harness, node_run_name: str, resumed_session: str | None
) -> str | None:
    """Return the agent session the node run's stdout names, else the one the node run resumed."""
    return (
        harness.read_session(_read_stdout_lines(run_context.run_record, node_run_name))
        or resumed_session
    )


def _move_output_aside(run_record: Path, node_run_name: str, spawn_label: str) -> None:
    """Move the output files of a spawn to `<node run>.<label>.<stream>` and open fresh ones."""
    for stream in ("stdout", "stderr"):
        plain_path = build_run_record_file_path(run_record, node_run_name, stream)
        plain_path.rename(
            build_run_record_file_path(run_record, node_run_name, f"{spawn_label}.{stream}")
        )
        plain_path.touch()


def _record_fallback(run_record: Path, node_run_name: str, exit_message: str) -> None:
    """Move the resumed spawn's output aside, open fresh files, then journal the fallback.

    The event comes last, so a follower that reads it finds the fresh output files.
    """
    _move_output_aside(run_record, node_run_name, "resume")
    _append_journal_event(run_record, "fallback", node=node_run_name, error=exit_message)


def _record_outcome_request(
    run_record: Path, node_run_name: str, no_outcome_message: str, session: str
) -> None:
    """Move the prompt and the output of the spawn without outcome aside, then journal the outcome request.

    The event comes last, so a follower that reads it finds the fresh output files.
    """
    build_run_record_file_path(run_record, node_run_name, "prompt").rename(
        build_run_record_file_path(run_record, node_run_name, "no-outcome.prompt")
    )
    _move_output_aside(run_record, node_run_name, "no-outcome")
    _append_journal_event(
        run_record, "outcome_request", node=node_run_name, error=no_outcome_message, session=session
    )


def _read_output_cost_and_agent_error_message(
    harness: Harness, invocation: AgentInvocation, stdout_lines: Sequence[str]
) -> tuple[float, str | None]:
    """Return what the spawn spent and the agent error message of its output, or None."""
    try:
        return harness.read_result(invocation, stdout_lines)[1], None
    except NodeFailure as read_failure:
        return read_failure.cost, read_failure.agent_error_message


def _read_output_cost(
    harness: Harness, invocation: AgentInvocation, run_record: Path, node_run_name: str
) -> float:
    """Return what the spawn spent, whether or not its output holds a result."""
    stdout_lines = _read_stdout_lines(run_record, node_run_name)
    return _read_output_cost_and_agent_error_message(harness, invocation, stdout_lines)[0]


def _read_usage_cost(
    run_context: _RunContext,
    harness: Harness,
    invocation: AgentInvocation,
    harness_command: list[str],
    node_run_name: str,
    spawn_started: datetime,
    spawn_ended: datetime,
) -> float:
    """Return the cost the harness reports for the spawn's session, or 0 when the spawn named none.

    The window covers whole seconds, and its end is exclusive.
    """
    session = harness.read_session(_read_stdout_lines(run_context.run_record, node_run_name))
    if session is None:
        return 0.0
    window_start = spawn_started.replace(microsecond=0)
    window_end = spawn_ended.replace(microsecond=0) + timedelta(seconds=1)
    cost = harness.read_usage_cost(invocation, harness_command, session, window_start, window_end)
    if cost is None:
        print(
            f"warning: node run '{node_run_name}': the harness reports no usage for session {session}; "
            "the spawn counts $0",
            file=sys.stderr,
        )
        return 0.0
    return cost


def _read_spawn_cost(
    run_context: _RunContext,
    harness: Harness,
    invocation: AgentInvocation,
    harness_command: list[str],
    node_run_name: str,
    spawn_started: datetime,
    spawn_ended: datetime,
) -> float:
    """Return the cost the spawn's output reports plus the usage cost of its session."""
    return _read_output_cost(
        harness, invocation, run_context.run_record, node_run_name
    ) + _read_usage_cost(
        run_context,
        harness,
        invocation,
        harness_command,
        node_run_name,
        spawn_started,
        spawn_ended,
    )


def _check_path_placeholders(
    workflow_name: str, workflow: WorkflowDefinition, directory: Path
) -> None:
    """Raise WorkflowError for the first path placeholder without a value in the argument lists of an agent node.

    It reads the fresh list, then the resume list, of each agent node in the order of the workflow file.
    """
    path_placeholder_values = _read_path_placeholder_values(directory)
    for node_name, node_definition in workflow["nodes"].items():
        if "agent" not in node_definition:
            continue
        settings = resolve_agent_settings(node_definition, workflow["defaults"])
        for argument in [*settings["arguments"], *settings["resume_arguments"]]:
            for path_placeholder in _PATH_PLACEHOLDER_PATTERN.findall(argument):
                if path_placeholder not in path_placeholder_values:
                    raise WorkflowError(
                        f"{workflow_name}: node '{node_name}': '{path_placeholder}' has no value,"
                        " because the target directory is in no git repository"
                    )


def _read_path_placeholder_values(directory: Path) -> dict[str, str]:
    """Return the absolute path of each path placeholder whose git directory the directory has."""
    git_directories = {
        path_placeholder: read_git_directory(directory)
        for path_placeholder, read_git_directory in _PATH_PLACEHOLDER_READERS.items()
    }
    return {
        path_placeholder: str(git_directory)
        for path_placeholder, git_directory in git_directories.items()
        if git_directory is not None
    }


def _replace_path_placeholders(
    arguments: list[str], path_placeholder_values: dict[str, str]
) -> list[str]:
    """Replace every occurrence of each path placeholder that has a value in each argument."""
    return [
        _PATH_PLACEHOLDER_PATTERN.sub(
            lambda match: path_placeholder_values.get(match[0], match[0]), argument
        )
        for argument in arguments
    ]


def _build_agent_invocation(
    agent_node_name: str,
    agent_definition: dict[str, str],
    node_definition: NodeDefinition,
    settings: dict[str, Any],
    delivered_slots: dict[str, str],
    handoff: tuple[str, str] | None,
    instruction: str | None,
    state: dict[str, Any],
    resumed_session: str | None,
    outcome_schema_path: Path,
    agent_directory: Path,
    path_placeholder_values: dict[str, str],
    home_mount_source: Path | None,
) -> AgentInvocation:
    """Build the invocation of an agent node run, with the cost its resumed session already holds."""
    return AgentInvocation(
        agent_node_name=agent_node_name,
        agent_name=node_definition["agent"],
        agent_definition=agent_definition,
        prompt=_build_agent_message(
            agent_node_name,
            state["input"],
            delivered_slots,
            handoff,
            resumed_session,
            instruction,
        ),
        model=settings["model"],
        effort=settings["effort"],
        outcomes=[entry.name for entry in node_definition["outcomes"]],
        outcome_schema_path=outcome_schema_path,
        agent_directory=agent_directory,
        arguments=_replace_path_placeholders(settings["arguments"], path_placeholder_values),
        resume_arguments=_replace_path_placeholders(
            settings["resume_arguments"], path_placeholder_values
        ),
        session=resumed_session,
        previous_cost=(
            state.get("session_costs", {}).get(agent_node_name, 0.0)
            if resumed_session is not None
            else 0.0
        ),
        home_mount_source=home_mount_source,
    )


def _store_session_cost(state: dict[str, Any], agent_node_name: str, session_cost: float) -> None:
    """Store the cost the agent session of an agent node holds."""
    with _STATE_LOCK:
        state.setdefault("session_costs", {})[agent_node_name] = session_cost


def _store_spawn_session_cost(
    state: dict[str, Any], invocation: AgentInvocation, session: str, spawn_cost: float
) -> None:
    """Store the spawn's cost plus the cost its session held, when it resumed that session."""
    _store_session_cost(
        state, invocation.agent_node_name, invocation.get_previous_cost(session) + spawn_cost
    )


def _add_cost_and_session_to_failure(
    run_context: _RunContext,
    error: NodeFailure,
    harness: Harness,
    invocation: AgentInvocation,
    earlier_spawns_cost: float,
    node_run_name: str,
) -> None:
    """Add the earlier spawns' cost and the output's agent session, else the resumed one, to a failure."""
    error.cost += earlier_spawns_cost
    error.session = _read_node_run_session(run_context, harness, node_run_name, invocation.session)
    if error.session is not None:
        _store_spawn_session_cost(
            run_context.state, invocation, error.session, error.cost - earlier_spawns_cost
        )


def _read_harness_written_paths(invocation: AgentInvocation, harness_name: str) -> list[str]:
    """Return the paths that the harness wrote for the spawn, which the container mounts."""
    written_paths = {
        "codex": [invocation.outcome_schema_path],
        "copilot": [invocation.agent_directory],
        "antigravity": [invocation.outcome_schema_path, invocation.agent_directory],
    }
    return [str(path) for path in written_paths.get(harness_name, [])]


def _remove_agent_directory(agent_directory: Path) -> None:
    """Remove the entry at the path of the agent directory and follow no symbolic link."""
    if agent_directory.is_dir() and not agent_directory.is_symlink():
        shutil.rmtree(agent_directory)
    else:
        agent_directory.unlink(missing_ok=True)


def _spawn_agent(
    run_context: _RunContext,
    harness_name: str,
    invocation: AgentInvocation,
    node_run_name: str,
    node_definition: NodeDefinition,
    spent_time: float,
) -> int:
    """Spawn the agent once with the harness command and return the exit code of the spawn.

    With sandboxing "podman", the spawn runs in a container that receives no
    NODE_RUN_FILE_VARIABLES, and a Copilot spawn starts after the removal of its agent directory.
    """
    harness_command = run_context.user_configuration.harness_commands[harness_name]
    harness = find_harness(harness_name)
    in_container = run_context.user_configuration.sandboxing == "podman"
    if in_container and harness_name == "copilot":
        try:
            _remove_agent_directory(invocation.agent_directory)
        except OSError as error:
            raise _build_spawn_failure(node_run_name, error) from error
    with harness.build_argv(invocation) as argv:
        command = [*harness_command, *argv[1:]]
        if in_container:
            process = _spawn_in_container(
                run_context,
                node_run_name,
                node_definition,
                command,
                _read_environment_without_node_run_file_variables(),
                spent_time,
                invocation.prompt,
                _read_harness_written_paths(invocation, harness_name),
                harness_name=harness_name,
                harness_variables=harness.SPAWN_VARIABLES,
            )
        else:
            process = _spawn(
                run_context,
                node_run_name,
                command,
                spent_time,
                {**os.environ, **harness.SPAWN_VARIABLES},
                prompt=invocation.prompt,
            )
    return process.returncode


def _spawn_agent_and_add_cost_to_failure(
    run_context: _RunContext,
    harness_name: str,
    harness: Harness,
    invocation: AgentInvocation,
    node_run_name: str,
    node_definition: NodeDefinition,
    spent_time: float,
    spawn_started: datetime,
) -> int:
    """Call _spawn_agent and add the spawn's cost to a NodeFailure it raises."""
    try:
        return _spawn_agent(
            run_context, harness_name, invocation, node_run_name, node_definition, spent_time
        )
    except NodeFailure as spawn_failure:
        spawn_failure.cost += _read_spawn_cost(
            run_context,
            harness,
            invocation,
            run_context.user_configuration.harness_commands[harness_name],
            node_run_name,
            spawn_started,
            datetime.now(UTC),
        )
        raise


def _build_fallback_invocation(
    invocation: AgentInvocation,
    delivered_slots: dict[str, str],
    handoff: tuple[str, str] | None,
    instruction: str | None,
    state: dict[str, Any],
) -> AgentInvocation:
    """Build the invocation of the fallback: no session, no previous cost, and the prompt of a fresh session."""
    return replace(
        invocation,
        session=None,
        previous_cost=0.0,
        prompt=_build_agent_message(
            invocation.agent_node_name,
            state["input"],
            delivered_slots,
            handoff,
            None,
            instruction,
        ),
    )


def _build_outcome_request_invocation(
    invocation: AgentInvocation, session: str, state: dict[str, Any]
) -> AgentInvocation:
    """Build the invocation of the outcome request: the session, its stored cost, and the message."""
    return replace(
        invocation,
        session=session,
        previous_cost=state["session_costs"][invocation.agent_node_name],
        prompt=_OUTCOME_REQUEST_MESSAGE,
    )


def _read_outcome_and_handoff(
    run_context: _RunContext,
    harness: Harness,
    invocation: AgentInvocation,
    outcome_entries: tuple[OutcomeEntry, ...],
    node_run_name: str,
    exit_code: int,
    earlier_spawns_cost: float,
    spawn_usage_cost: float,
) -> _NodeRunResult:
    """Return the outcome entry, the handoff, the cost, and the agent session of a finished spawn.

    The returned cost includes the cost of the earlier spawns, and the cost of a NodeFailure
    excludes it. The failure of a spawn that exits with a non-zero code ends with the agent error
    message when the harness reads one. A spawn that exits with code 0 and reports no outcome
    raises _NoOutcomeFailure, which carries the session that the output names.
    """
    stdout_lines = _read_stdout_lines(run_context.run_record, node_run_name)
    if exit_code != 0:
        output_cost, agent_error_message = _read_output_cost_and_agent_error_message(
            harness, invocation, stdout_lines
        )
        exit_message = f"node '{invocation.agent_node_name}': agent exited with code {exit_code}"
        if agent_error_message is not None:
            exit_message += f": {agent_error_message}"
        raise NodeFailure(exit_message, output_cost + spawn_usage_cost)
    try:
        structured_output, cost = harness.read_result(invocation, stdout_lines)
    except NodeFailure as error:
        error.cost += spawn_usage_cost
        raise
    cost += spawn_usage_cost
    session = harness.read_session(stdout_lines)
    if session is not None:
        _store_spawn_session_cost(run_context.state, invocation, session, cost)
    outcome_entry = (
        _find_outcome_entry(outcome_entries, structured_output.get("outcome"))
        if isinstance(structured_output, dict)
        else None
    )
    if outcome_entry is None:
        no_outcome_failure = _NoOutcomeFailure(
            f"node '{invocation.agent_node_name}': agent reported no outcome from {invocation.outcomes}",
            cost,
        )
        no_outcome_failure.session = session
        raise no_outcome_failure
    handoff_text = structured_output.get("handoff")
    return _NodeRunResult(
        outcome_entry,
        str(handoff_text) if handoff_text is not None else None,
        cost + earlier_spawns_cost,
        session,
    )


def _run_agent(
    run_context: _RunContext,
    node_run_name: str,
    node_definition: NodeDefinition,
    delivered_slots: dict[str, str],
    handoff: tuple[str, str] | None,
    instruction: str | None,
    spent_time: float,
    resumed_session: str | None,
) -> _NodeRunResult:
    """Run the agent and return what the node run produced.

    The harness reads the result from the JSONL events the agent writes to stdout. The spawns share
    the node run name and come in this order: the first spawn, then the fallback when the first
    spawn resumed a session and exits non-zero, then the outcome request when the last spawn exits
    with code 0, reports no outcome, and names a session. The cost and the time of every spawn
    count toward the run. A NodeFailure carries the cost of every spawn.
    """
    agent_node_name = parse_node_name(node_run_name)
    agent_definition = _load_agent_definition(
        agent_node_name, node_definition["agent"], run_context.directory
    )
    settings = resolve_agent_settings(node_definition, run_context.workflow["defaults"])
    harness = find_harness(settings["harness"])
    path_placeholder_values = _read_path_placeholder_values(run_context.directory)
    home_mount_source = (
        find_home_mount_source(
            run_context.user_configuration,
            resolve_access(node_definition, run_context.workflow["defaults"]),
            settings["harness"],
        )
        if run_context.user_configuration.sandboxing == "podman"
        else None
    )
    with _STATE_LOCK:
        invocation = _build_agent_invocation(
            agent_node_name,
            agent_definition,
            node_definition,
            settings,
            delivered_slots,
            handoff,
            instruction,
            run_context.state,
            resumed_session,
            _build_run_state_file_path(
                run_context.directory, node_run_name, "schema.json"
            ).absolute(),
            _build_run_state_file_path(run_context.directory, node_run_name, "agent").absolute(),
            path_placeholder_values,
            home_mount_source,
        )
    earlier_spawns_cost = 0.0
    harness_command = run_context.user_configuration.harness_commands[settings["harness"]]
    started_monotonic = time.monotonic()

    def spawn_and_read_usage_cost(spawn_invocation: AgentInvocation) -> tuple[int, float]:
        """Spawn the agent once and return the exit code and the usage cost of the spawn."""
        spawn_started = datetime.now(UTC)
        exit_code = _spawn_agent_and_add_cost_to_failure(
            run_context,
            settings["harness"],
            harness,
            spawn_invocation,
            node_run_name,
            node_definition,
            spent_time + time.monotonic() - started_monotonic,
            spawn_started,
        )
        spawn_usage_cost = _read_usage_cost(
            run_context,
            harness,
            spawn_invocation,
            harness_command,
            node_run_name,
            spawn_started,
            datetime.now(UTC),
        )
        return exit_code, spawn_usage_cost

    try:
        exit_code, spawn_usage_cost = spawn_and_read_usage_cost(invocation)
        if invocation.session is not None and exit_code != 0:
            earlier_spawns_cost = spawn_usage_cost + _read_output_cost(
                harness, invocation, run_context.run_record, node_run_name
            )
            _record_fallback(
                run_context.run_record,
                node_run_name,
                f"node '{invocation.agent_node_name}': agent exited with code {exit_code}",
            )
            with _STATE_LOCK:
                invocation = _build_fallback_invocation(
                    invocation, delivered_slots, handoff, instruction, run_context.state
                )
            exit_code, spawn_usage_cost = spawn_and_read_usage_cost(invocation)
        try:
            return _read_outcome_and_handoff(
                run_context,
                harness,
                invocation,
                node_definition["outcomes"],
                node_run_name,
                exit_code,
                earlier_spawns_cost,
                spawn_usage_cost,
            )
        except _NoOutcomeFailure as no_outcome_failure:
            if no_outcome_failure.session is None:
                raise
            earlier_spawns_cost += no_outcome_failure.cost
            _record_outcome_request(
                run_context.run_record,
                node_run_name,
                str(no_outcome_failure),
                no_outcome_failure.session,
            )
            with _STATE_LOCK:
                invocation = _build_outcome_request_invocation(
                    invocation, no_outcome_failure.session, run_context.state
                )
            exit_code, spawn_usage_cost = spawn_and_read_usage_cost(invocation)
            return _read_outcome_and_handoff(
                run_context,
                harness,
                invocation,
                node_definition["outcomes"],
                node_run_name,
                exit_code,
                earlier_spawns_cost,
                spawn_usage_cost,
            )
    except NodeFailure as error:
        _add_cost_and_session_to_failure(
            run_context,
            error,
            harness,
            invocation,
            earlier_spawns_cost,
            node_run_name,
        )
        raise


def _load_agent_definition(
    agent_node_name: str, agent_name: str, target_directory: Path
) -> dict[str, str]:
    path = find_agent_definition_file(agent_name, target_directory)
    if path is None:
        raise NodeFailure(describe_missing_agent_definition(agent_node_name, agent_name))
    return _parse_agent_definition(path.read_text())


def _parse_agent_definition(definition_text: str) -> dict[str, str]:
    front_matter, separator, body = definition_text.removeprefix("---\n").partition("\n---\n")
    if not definition_text.startswith("---\n") or not separator:
        return {"prompt": definition_text}
    # ponytail: single-line "key: value" pairs only; a YAML parser when a definition needs more.
    definition_fields = {"prompt": body.lstrip("\n")}
    for line in front_matter.splitlines():
        key, colon, value = line.partition(":")
        if colon:
            definition_fields[key.strip()] = value.strip()
    return definition_fields


def _write_state(
    run_context: _RunContext,
    node_name: str,
    handoff: tuple[str, str] | None,
    stop_reason: str | None = None,
    error_message: str | None = None,
) -> None:
    run_context.state.update(
        node=node_name,
        handoff=list(handoff) if handoff else None,
        stopped=stop_reason,
        reason=error_message,
    )
    _save_state(run_context.state, run_context.directory)


def _save_state(state: dict[str, Any], directory: Path) -> None:
    """Replace _STATE_FILE with the state; None-valued keys are dropped.

    A reader sees the previous or the next complete state.
    """
    written_text = json.dumps({key: value for key, value in state.items() if value is not None})
    with tempfile.NamedTemporaryFile(
        "w", dir=directory / _RUN_STATE_DIR, delete_on_close=False
    ) as temporary_file:
        temporary_file.write(written_text)
        temporary_file.close()
        # NamedTemporaryFile ignores the missing file when it deletes on exit.
        os.replace(temporary_file.name, directory / _STATE_FILE)

"""Readers and writers of the run state, the run records, and the journal of a project."""

import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from tests.util.paths import RUN_STATE_DIR, STATE_FILE
from workgraph.run import JOURNAL_FILE_NAME, get_run_record

RunLockHolder = Callable[[Path], Callable[[], None]]


# What a command prints on stderr for an empty state file in the working directory.
EMPTY_STATE_ERROR = (
    "malformed run state at .workgraph/run-state/state.json:"
    " Expecting value: line 1 column 1 (char 0)\n"
)


def read_project_state(directory: Path = Path()) -> dict[str, object]:
    """Read the run state file of the directory."""
    return dict(json.loads((directory / STATE_FILE).read_text()))


RECORDED_RUN_ID = "20260831T100000Z-observed-0000"


# The suffixes of the node run files that stay in the run state directory.
RUN_STATE_FILE_SUFFIXES = ("schema.json", "agent", "home", "store", "handoff", "instruction")


def build_default_run_records_directory() -> Path:
    """Return the run records directory that a run uses without `run_records_directory`."""
    return Path.home() / ".workgraph" / "run-records"


def create_run_record(
    run_id: str = RECORDED_RUN_ID,
    repository_folder: str = "default",
    run_records_directory: Path | None = None,
) -> Path:
    """Create the run record of the run id in the repository folder and return it."""
    records_directory = run_records_directory or build_default_run_records_directory()
    run_record = records_directory / repository_folder / run_id
    run_record.mkdir(parents=True, exist_ok=True)
    return run_record


def write_run_event(run_record: Path, target_directory: Path) -> None:
    """Write the journal of the run record with the one `run` event of a run in the target directory."""
    run_event = {
        "event": "run",
        "workflow": "implement",
        "input": "#1",
        "start": "check",
        "directory": str(target_directory),
    }
    (run_record / JOURNAL_FILE_NAME).write_text(json.dumps(run_event) + "\n")


def find_run_record(directory: Path = Path()) -> Path:
    """Return the run record that the state of the directory names."""
    return get_run_record(read_project_state(directory))


def list_run_records(run_records_directory: Path | None = None) -> list[Path]:
    """List the run records of every repository folder of the run records directory, sorted."""
    records_directory = run_records_directory or build_default_run_records_directory()
    return sorted(path for path in records_directory.glob("*/*") if path.is_dir())


def read_directory_bytes(directory: Path) -> dict[str, bytes | None]:
    """Read the bytes of every file under the directory by relative path, with None for a directory."""
    return {
        str(path.relative_to(directory)): None if path.is_dir() else path.read_bytes()
        for path in directory.rglob("*")
    }


def read_run_state_and_run_records_bytes(directory: Path = Path()) -> dict[str, bytes | None]:
    """Read the entries of the run state directory and of the run records directory.

    Each key starts with the root of its entry.
    """
    roots = {
        "run-state": directory / RUN_STATE_DIR,
        "run-records": build_default_run_records_directory(),
    }
    return {
        f"{root_name}/{relative_path}": entry_bytes
        for root_name, root in roots.items()
        for relative_path, entry_bytes in read_directory_bytes(root).items()
    }


def read_project_journal(directory: Path = Path()) -> list[dict[str, Any]]:
    """Read the journal events of the run record that the state of the directory names."""
    journal_path = find_run_record(directory) / JOURNAL_FILE_NAME
    return [json.loads(line) for line in journal_path.read_text().splitlines()]


TIME_PATTERN = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00")


def list_start_handoffs_after_the_resume(project: Path) -> dict[str, object]:
    """Return the handoff of each start event that follows the resume event, by node run name."""
    events = read_project_journal(project)
    resume_index = next(index for index, event in enumerate(events) if event["event"] == "resume")
    return {
        event["node"]: event["handoff"]
        for event in events[resume_index:]
        if event["event"] == "start"
    }


def read_journal_events(directory: Path = Path()) -> list[dict[str, object]]:
    """Read the journal events of the directory; check and drop each time stamp."""
    events = read_project_journal(directory)
    for event in events:
        assert TIME_PATTERN.fullmatch(str(event.pop("time")))
    return events


def read_project_journal_events(directory: Path, event_name: str) -> list[dict[str, Any]]:
    """Read the journal events of that name of the run record that the state of the directory names."""
    return [
        journal_event
        for journal_event in read_project_journal(directory)
        if journal_event["event"] == event_name
    ]


def read_node_run_file(node_run_name: str, suffix: str, directory: Path = Path()) -> str:
    """Read a node run file: a run state file from the run state directory, else from the run record."""
    file_directory = (
        directory / RUN_STATE_DIR
        if suffix in RUN_STATE_FILE_SUFFIXES
        else find_run_record(directory)
    )
    return (file_directory / f"{node_run_name}.{suffix}").read_text()


class AtLeastSeconds:
    """Equal to any number of seconds at or above the minimum, since a real run takes a variable time."""

    def __init__(self, minimum: float) -> None:
        self.minimum = minimum

    def __eq__(self, other: object) -> bool:
        return (
            isinstance(other, int | float) and not isinstance(other, bool) and other >= self.minimum
        )

    def __repr__(self) -> str:
        return f"<at least {self.minimum} seconds>"


ANY_SPENT_SECONDS = AtLeastSeconds(0)


COMMAND_END_FIELDS = {
    "handoff": None,
    "map": None,
    "cost": 0,
    "spent_time": ANY_SPENT_SECONDS,
    "spent_cost": 0,
}


def build_stop_event(
    reason: str, node: str, spent_cost: float = 0, **fields: object
) -> dict[str, object]:
    """Build the stop event a run writes: the spent time is any number of seconds."""
    return {
        "event": "stop",
        "reason": reason,
        "node": node,
        "spent_time": ANY_SPENT_SECONDS,
        "spent_cost": spent_cost,
        **fields,
    }


def build_command_handoff(
    command: str, exit_code: int, outcome_name: str, node_run_name: str
) -> str:
    """Return the handoff of a command node run that exited with the code, chose the outcome, and printed nothing."""
    [run_record] = list_run_records()
    return "\n".join(
        [
            command,
            f"exit {exit_code} -> {outcome_name}",
            f"{run_record}/{node_run_name}.stdout",
            f"{run_record}/{node_run_name}.stderr",
        ]
    )


def find_event_index(events: list[dict[str, Any]], node_run_name: str, event_name: str) -> int:
    """Return the index of the node run's event of that name."""
    return next(
        index
        for index, event in enumerate(events)
        if event.get("node") == node_run_name and event["event"] == event_name
    )


def find_event(project: Path, node_run_name: str, event_name: str) -> dict[str, Any]:
    """Return the node run's event of that name in the project's journal."""
    journal = read_project_journal(project)
    return journal[find_event_index(journal, node_run_name, event_name)]

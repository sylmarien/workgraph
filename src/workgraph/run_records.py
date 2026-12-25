"""Removal of the run records of old runs."""

import json
import shutil
import sys
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

from workgraph.run import (
    JOURNAL_FILE_NAME,
    RUN_ID_PATTERN,
    RUN_ID_TIME_FORMAT,
    RecordError,
    get_run_record,
    is_run_lock_held,
    read_state,
)
from workgraph.workflow import END


def remove_run_records(
    run_records_directory: Path, age: float, include_stopped: bool, dry_run: bool
) -> bool:
    """Remove the run records whose run started more than age seconds ago, and report each."""
    cutoff = datetime.now(UTC).timestamp() - age
    # The list handles every run record: all() over a generator stops at the first False.
    return all(
        [
            _handle_run_record(run_record, include_stopped, dry_run)
            for run_record in _list_run_records_started_before(run_records_directory, cutoff)
        ]
    )


def _list_run_records_started_before(run_records_directory: Path, cutoff: float) -> Iterator[Path]:
    """Yield the run records whose run started before the cutoff timestamp, in report order."""
    for repository_folder in _list_repository_folders(run_records_directory):
        for entry in sorted(repository_folder.iterdir()):
            run_start = _read_run_start(entry)
            if run_start is not None and run_start.timestamp() < cutoff:
                yield entry


def _handle_run_record(run_record: Path, include_stopped: bool, dry_run: bool) -> bool:
    """Keep or remove the run record, print its report line, and return False on an error message."""
    try:
        kept_reason = _find_kept_reason(run_record, include_stopped)
    except RecordError as error:
        print(error, file=sys.stderr)
        return False
    if kept_reason is not None:
        print(f"kept {run_record}: {kept_reason}")
    elif dry_run:
        print(f"would remove {run_record}")
    else:
        try:
            shutil.rmtree(run_record)
        except OSError as error:
            print(f"cannot remove the run record {run_record}: {error.strerror}", file=sys.stderr)
            return False
        print(f"removed {run_record}")
    return True


def _list_repository_folders(run_records_directory: Path) -> list[Path]:
    """Return the folders directly in the run records directory, sorted by name."""
    if not run_records_directory.is_dir():
        return []
    return sorted(entry for entry in run_records_directory.iterdir() if entry.is_dir())


def _find_kept_reason(run_record: Path, include_stopped: bool) -> str | None:
    """Return why the command keeps the run record of the run, or None when it removes it."""
    directory = _read_target_directory(run_record)
    if directory is None:
        return None
    target_directory = Path(directory)
    state = read_state(target_directory)
    if state is not None and get_run_record(state).resolve() != run_record.resolve():
        return None
    if is_run_lock_held(target_directory):
        return f"run in progress in {directory}"
    if state is not None and state["node"] != END and not include_stopped:
        return f"run stopped in {directory}"
    return None


def _read_target_directory(run_record: Path) -> str | None:
    """Return the `directory` of the `run` event on the first journal line, or None without one.

    _read_target_directory raises RecordError when the operating system refuses the read.
    """
    journal_path = run_record / JOURNAL_FILE_NAME
    try:
        with journal_path.open(encoding="utf-8") as journal:
            first_event = json.loads(journal.readline())
    except (FileNotFoundError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    except OSError as error:
        raise RecordError(f"cannot read the journal {journal_path}: {error.strerror}") from None
    if not (isinstance(first_event, dict) and first_event.get("event") == "run"):
        return None
    directory = first_event.get("directory")
    return directory if isinstance(directory, str) else None


def _read_run_start(entry: Path) -> datetime | None:
    """Return the UTC start time of the run record folder, or None when the entry is no run record."""
    run_id_match = RUN_ID_PATTERN.fullmatch(entry.name)
    if run_id_match is None or not entry.is_dir():
        return None
    try:
        return datetime.strptime(run_id_match.group(1), RUN_ID_TIME_FORMAT).replace(tzinfo=UTC)
    except ValueError:
        return None

"""Unit tests of the removal of the run records of old runs."""

import json
from pathlib import Path

import pytest

from tests.util.journal_events import write_state
from tests.util.paths import LOCK_FILE, STATE_FILE
from tests.util.run_records import (
    RunLockHolder,
    create_run_record,
    list_run_records,
    read_directory_bytes,
    write_run_event,
)
from workgraph.run_records import remove_run_records

pytestmark = pytest.mark.usefixtures("frozen_clock")

THIRTY_DAYS_IN_SECONDS = 2592000


@pytest.fixture
def run_records_directory(tmp_path: Path) -> Path:
    """Return the run records directory of the test, which does not exist yet."""
    return tmp_path / "records"


def set_up_stopped_run(run_record: Path, target_directory: Path) -> None:
    """Write the journal, the state at the node `check`, and the lock file of a stopped run."""
    write_run_event(run_record, target_directory)
    write_state(target_directory, run_record=str(run_record), node="check")
    (target_directory / LOCK_FILE).touch()


def set_up_ended_run(run_record: Path, target_directory: Path) -> None:
    """Write the journal and the state at the node `END` of an ended run."""
    write_run_event(run_record, target_directory)
    write_state(target_directory, run_record=str(run_record), node="END")


def test_remove_run_records_removes_the_run_records_older_than_the_age_in_every_repository_folder(
    run_records_directory: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    old_alpha = create_run_record("20260701T000000Z-implement-0a0a", "alpha", run_records_directory)
    boundary_alpha = create_run_record(
        "20260801T100200Z-implement-1b1b", "alpha", run_records_directory
    )
    recent_alpha = create_run_record(
        "20260830T000000Z-implement-2c2c", "alpha", run_records_directory
    )
    old_beta = create_run_record("20260601T000000Z-fix_bug-3d3d", "beta", run_records_directory)
    just_before_boundary_beta = create_run_record(
        "20260731T235959Z-implement-4e4e", "beta", run_records_directory
    )

    result = remove_run_records(
        run_records_directory, THIRTY_DAYS_IN_SECONDS, include_stopped=False, dry_run=False
    )

    captured = capsys.readouterr()
    assert result is True
    assert captured.out == (
        f"removed {old_alpha}\nremoved {old_beta}\nremoved {just_before_boundary_beta}\n"
    )
    assert captured.err == ""
    assert list_run_records(run_records_directory) == [boundary_alpha, recent_alpha]


def test_remove_run_records_leaves_the_entries_that_are_not_run_records(
    run_records_directory: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    default_folder = run_records_directory / "default"
    for folder_name in ("notes", "20261301T000000Z-x-0a0a", "20200101T000000Z-x"):
        folder = default_folder / folder_name
        folder.mkdir(parents=True)
        (folder / "content.txt").write_text(f"content of {folder_name}\n")
    file_named_like_a_run_id = default_folder / "20200101T000000Z-x-0b0b"
    file_named_like_a_run_id.write_text("a file, not a run record\n")
    old_run_record = create_run_record("20200101T000000Z-x-0c0c", "other", run_records_directory)
    default_folder_bytes_before = read_directory_bytes(default_folder)

    result = remove_run_records(
        run_records_directory, THIRTY_DAYS_IN_SECONDS, include_stopped=False, dry_run=False
    )

    captured = capsys.readouterr()
    assert result is True
    assert captured.out == f"removed {old_run_record}\n"
    assert captured.err == ""
    assert sorted(entry.name for entry in default_folder.iterdir()) == [
        "20200101T000000Z-x",
        "20200101T000000Z-x-0b0b",
        "20261301T000000Z-x-0a0a",
        "notes",
    ]
    assert file_named_like_a_run_id.is_file()
    assert read_directory_bytes(default_folder) == default_folder_bytes_before
    assert (run_records_directory / "other").is_dir()
    assert list((run_records_directory / "other").iterdir()) == []


def test_remove_run_records_leaves_a_file_directly_in_the_run_records_directory(
    run_records_directory: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run_records_directory.mkdir(parents=True)
    file_named_like_a_run_id = run_records_directory / "20200101T000000Z-x-0a0a"
    file_named_like_a_run_id.write_text("a file, not a repository folder\n")
    old_run_record = create_run_record("20200101T000000Z-x-0b0b", "default", run_records_directory)

    result = remove_run_records(
        run_records_directory, THIRTY_DAYS_IN_SECONDS, include_stopped=False, dry_run=False
    )

    captured = capsys.readouterr()
    assert result is True
    assert captured.out == f"removed {old_run_record}\n"
    assert captured.err == ""
    assert file_named_like_a_run_id.read_text() == "a file, not a repository folder\n"
    assert sorted(entry.name for entry in run_records_directory.iterdir()) == [
        "20200101T000000Z-x-0a0a",
        "default",
    ]
    assert list((run_records_directory / "default").iterdir()) == []


def test_remove_run_records_without_a_run_records_directory_prints_nothing(
    run_records_directory: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    result = remove_run_records(
        run_records_directory, THIRTY_DAYS_IN_SECONDS, include_stopped=False, dry_run=False
    )

    captured = capsys.readouterr()
    assert result is True
    assert captured.out == ""
    assert captured.err == ""
    assert not run_records_directory.exists()


def test_remove_run_records_with_an_age_before_the_year_1_removes_nothing(
    run_records_directory: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    first_year_run_record = create_run_record(
        "00010101T000000Z-x-0a0a", "default", run_records_directory
    )
    recent_run_record = create_run_record(
        "20200101T000000Z-x-0b0b", "default", run_records_directory
    )
    bytes_before = read_directory_bytes(run_records_directory)

    result = remove_run_records(
        run_records_directory, 99999999999 * 86400, include_stopped=False, dry_run=False
    )

    captured = capsys.readouterr()
    assert result is True
    assert captured.out == ""
    assert captured.err == ""
    assert list_run_records(run_records_directory) == [first_year_run_record, recent_run_record]
    assert read_directory_bytes(run_records_directory) == bytes_before


def test_remove_run_records_removes_the_run_records_of_ended_replaced_and_orphaned_runs(
    tmp_path: Path, run_records_directory: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ended_target = tmp_path / "ended"
    replaced_target = tmp_path / "replaced"
    removed_target = tmp_path / "removed-target"
    stateless_target = tmp_path / "stateless"
    stateless_target.mkdir()
    ended_run_record = create_run_record(
        "20260705T000000Z-implement-0a0a", "default", run_records_directory
    )
    set_up_ended_run(ended_run_record, ended_target)
    replaced_run_record = create_run_record(
        "20260703T000000Z-implement-1b1b", "default", run_records_directory
    )
    write_run_event(replaced_run_record, replaced_target)
    younger_run_record = create_run_record(
        "20260830T000000Z-implement-0f0f", "default", run_records_directory
    )
    write_state(replaced_target, run_record=str(younger_run_record), node="check")
    removed_target_run_record = create_run_record(
        "20260706T000000Z-implement-2c2c", "default", run_records_directory
    )
    write_run_event(removed_target_run_record, removed_target)
    stateless_run_record = create_run_record(
        "20260702T000000Z-implement-3d3d", "default", run_records_directory
    )
    write_run_event(stateless_run_record, stateless_target)
    run_record_without_journal = create_run_record(
        "20260704T000000Z-implement-4e4e", "default", run_records_directory
    )
    run_record_without_run_event = create_run_record(
        "20260701T000000Z-implement-5f5f", "default", run_records_directory
    )
    (run_record_without_run_event / "journal.jsonl").write_text(
        json.dumps({"event": "start", "node": "check#1"}) + "\n"
    )
    younger_run_record_bytes = read_directory_bytes(younger_run_record)
    target_directories = [ended_target, replaced_target, stateless_target]
    target_bytes_before = [read_directory_bytes(directory) for directory in target_directories]

    result = remove_run_records(
        run_records_directory, THIRTY_DAYS_IN_SECONDS, include_stopped=False, dry_run=False
    )

    captured = capsys.readouterr()
    assert result is True
    assert captured.out == "".join(
        f"removed {run_record}\n"
        for run_record in (
            run_record_without_run_event,
            stateless_run_record,
            replaced_run_record,
            run_record_without_journal,
            ended_run_record,
            removed_target_run_record,
        )
    )
    assert captured.err == ""
    assert list_run_records(run_records_directory) == [younger_run_record]
    assert read_directory_bytes(younger_run_record) == younger_run_record_bytes
    assert [read_directory_bytes(directory) for directory in target_directories] == (
        target_bytes_before
    )
    assert not any((directory / LOCK_FILE).exists() for directory in target_directories)
    assert not removed_target.exists()


@pytest.mark.parametrize(
    "journal_bytes",
    [
        b"",
        b"not json\n",
        b"\xff\xfe\n",
        b"[]\n",
        b'{"event": "run", "workflow": "implement"}\n',
        b'{"event": "run", "directory": 5}\n',
    ],
    ids=[
        "empty-journal",
        "not-json",
        "not-utf-8",
        "not-an-object",
        "no-directory",
        "directory-is-not-a-string",
    ],
)
def test_remove_run_records_removes_a_run_record_whose_journal_has_no_run_event(
    run_records_directory: Path, capsys: pytest.CaptureFixture[str], journal_bytes: bytes
) -> None:
    run_record = create_run_record(
        "20260701T000000Z-implement-0a0a", "default", run_records_directory
    )
    (run_record / "journal.jsonl").write_bytes(journal_bytes)

    result = remove_run_records(
        run_records_directory, THIRTY_DAYS_IN_SECONDS, include_stopped=False, dry_run=False
    )

    captured = capsys.readouterr()
    assert result is True
    assert captured.out == f"removed {run_record}\n"
    assert captured.err == ""
    assert list_run_records(run_records_directory) == []
    assert not run_record.exists()


def test_remove_run_records_removes_the_run_record_of_a_stopped_run_whose_run_event_is_on_the_second_journal_line(
    tmp_path: Path, run_records_directory: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target_directory = tmp_path / "stopped"
    run_record = create_run_record(
        "20260701T000000Z-implement-0a0a", "default", run_records_directory
    )
    set_up_stopped_run(run_record, target_directory)
    journal_path = run_record / "journal.jsonl"
    start_event_line = json.dumps({"event": "start", "node": "check#1"}) + "\n"
    journal_path.write_text(start_event_line + journal_path.read_text())
    target_bytes_before = read_directory_bytes(target_directory)

    result = remove_run_records(
        run_records_directory, THIRTY_DAYS_IN_SECONDS, include_stopped=False, dry_run=False
    )

    captured = capsys.readouterr()
    assert result is True
    assert captured.out == f"removed {run_record}\n"
    assert captured.err == ""
    assert list_run_records(run_records_directory) == []
    assert not run_record.exists()
    assert read_directory_bytes(target_directory) == target_bytes_before


def test_remove_run_records_keeps_the_run_record_of_a_stopped_run_that_the_state_names_through_a_symbolic_link(
    tmp_path: Path, run_records_directory: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run_records_link = tmp_path / "records-link"
    run_records_link.symlink_to(run_records_directory)
    target_directory = tmp_path / "stopped"
    run_record = create_run_record(
        "20260701T000000Z-implement-0a0a", "default", run_records_directory
    )
    set_up_stopped_run(run_record, target_directory)
    write_state(
        target_directory,
        run_record=str(run_records_link / "default" / run_record.name),
        node="check",
    )
    run_record_bytes = read_directory_bytes(run_record)
    target_bytes_before = read_directory_bytes(target_directory)

    result = remove_run_records(
        run_records_directory, THIRTY_DAYS_IN_SECONDS, include_stopped=False, dry_run=False
    )

    captured = capsys.readouterr()
    assert result is True
    assert captured.out == f"kept {run_record}: run stopped in {target_directory}\n"
    assert captured.err == ""
    assert list_run_records(run_records_directory) == [run_record]
    assert read_directory_bytes(run_record) == run_record_bytes
    assert read_directory_bytes(target_directory) == target_bytes_before


@pytest.mark.parametrize(
    ("include_stopped", "report_template"),
    [
        (False, "kept {run_record}: run stopped in {directory}\n"),
        (True, "removed {run_record}\n"),
    ],
    ids=["without-include-stopped", "with-include-stopped"],
)
def test_remove_run_records_keeps_the_run_record_of_a_stopped_run_unless_include_stopped(
    tmp_path: Path,
    run_records_directory: Path,
    capsys: pytest.CaptureFixture[str],
    include_stopped: bool,
    report_template: str,
) -> None:
    target_directory = tmp_path / "stopped"
    run_record = create_run_record(
        "20260701T000000Z-implement-0a0a", "default", run_records_directory
    )
    set_up_stopped_run(run_record, target_directory)
    run_record_bytes = read_directory_bytes(run_record)
    target_bytes_before = read_directory_bytes(target_directory)

    result = remove_run_records(
        run_records_directory,
        THIRTY_DAYS_IN_SECONDS,
        include_stopped=include_stopped,
        dry_run=False,
    )

    captured = capsys.readouterr()
    assert result is True
    assert captured.out == report_template.format(run_record=run_record, directory=target_directory)
    assert captured.err == ""
    if include_stopped:
        assert list_run_records(run_records_directory) == []
        assert not run_record.exists()
    else:
        assert list_run_records(run_records_directory) == [run_record]
        assert read_directory_bytes(run_record) == run_record_bytes
    assert read_directory_bytes(target_directory) == target_bytes_before


@pytest.mark.parametrize(
    "include_stopped", [False, True], ids=["without-include-stopped", "with-include-stopped"]
)
@pytest.mark.parametrize(
    "state_names_run_record", [True, False], ids=["state-names-the-run-record", "no-state"]
)
def test_remove_run_records_keeps_the_run_record_of_a_run_in_progress(
    tmp_path: Path,
    run_records_directory: Path,
    capsys: pytest.CaptureFixture[str],
    hold_run_lock: RunLockHolder,
    include_stopped: bool,
    state_names_run_record: bool,
) -> None:
    target_directory = tmp_path / "in-progress"
    run_record = create_run_record(
        "20260701T000000Z-implement-0a0a", "default", run_records_directory
    )
    write_run_event(run_record, target_directory)
    if state_names_run_record:
        write_state(target_directory, run_record=str(run_record), node="check")
    else:
        target_directory.mkdir()
    hold_run_lock(target_directory)
    run_record_bytes = read_directory_bytes(run_record)
    target_bytes_before = read_directory_bytes(target_directory)

    result = remove_run_records(
        run_records_directory,
        THIRTY_DAYS_IN_SECONDS,
        include_stopped=include_stopped,
        dry_run=False,
    )

    captured = capsys.readouterr()
    assert result is True
    assert captured.out == f"kept {run_record}: run in progress in {target_directory}\n"
    assert captured.err == ""
    assert list_run_records(run_records_directory) == [run_record]
    assert read_directory_bytes(run_record) == run_record_bytes
    assert read_directory_bytes(target_directory) == target_bytes_before


def test_remove_run_records_removes_the_run_record_that_the_state_of_a_run_in_progress_does_not_name(
    tmp_path: Path,
    run_records_directory: Path,
    capsys: pytest.CaptureFixture[str],
    hold_run_lock: RunLockHolder,
) -> None:
    target_directory = tmp_path / "in-progress"
    earlier_run_record = create_run_record(
        "20260701T000000Z-implement-0a0a", "default", run_records_directory
    )
    write_run_event(earlier_run_record, target_directory)
    current_run_record = create_run_record(
        "20260830T000000Z-implement-0f0f", "default", run_records_directory
    )
    write_state(target_directory, run_record=str(current_run_record), node="check")
    hold_run_lock(target_directory)
    current_run_record_bytes = read_directory_bytes(current_run_record)
    target_bytes_before = read_directory_bytes(target_directory)

    result = remove_run_records(
        run_records_directory, THIRTY_DAYS_IN_SECONDS, include_stopped=False, dry_run=False
    )

    captured = capsys.readouterr()
    assert result is True
    assert captured.out == f"removed {earlier_run_record}\n"
    assert captured.err == ""
    assert list_run_records(run_records_directory) == [current_run_record]
    assert not earlier_run_record.exists()
    assert read_directory_bytes(current_run_record) == current_run_record_bytes
    assert read_directory_bytes(target_directory) == target_bytes_before


@pytest.mark.parametrize(
    ("dry_run", "ended_line_template"),
    [(True, "would remove {run_record}\n"), (False, "removed {run_record}\n")],
    ids=["dry-run", "removal"],
)
def test_remove_run_records_prints_the_kept_lines_and_removes_the_run_record_of_the_ended_run_unless_dry_run(
    tmp_path: Path,
    run_records_directory: Path,
    capsys: pytest.CaptureFixture[str],
    hold_run_lock: RunLockHolder,
    dry_run: bool,
    ended_line_template: str,
) -> None:
    in_progress_target = tmp_path / "in-progress"
    ended_target = tmp_path / "ended"
    stopped_target = tmp_path / "stopped"
    in_progress_run_record = create_run_record(
        "20260703T000000Z-implement-0a0a", "default", run_records_directory
    )
    set_up_stopped_run(in_progress_run_record, in_progress_target)
    hold_run_lock(in_progress_target)
    ended_run_record = create_run_record(
        "20260702T000000Z-implement-1b1b", "default", run_records_directory
    )
    set_up_ended_run(ended_run_record, ended_target)
    stopped_run_record = create_run_record(
        "20260701T000000Z-implement-2c2c", "default", run_records_directory
    )
    set_up_stopped_run(stopped_run_record, stopped_target)
    target_directories = [in_progress_target, ended_target, stopped_target]
    run_records_bytes_before = read_directory_bytes(run_records_directory)
    targets_bytes_before = [read_directory_bytes(directory) for directory in target_directories]

    result = remove_run_records(
        run_records_directory, THIRTY_DAYS_IN_SECONDS, include_stopped=False, dry_run=dry_run
    )

    captured = capsys.readouterr()
    assert result is True
    assert captured.out == (
        f"kept {stopped_run_record}: run stopped in {stopped_target}\n"
        + ended_line_template.format(run_record=ended_run_record)
        + f"kept {in_progress_run_record}: run in progress in {in_progress_target}\n"
    )
    assert captured.err == ""
    if dry_run:
        assert list_run_records(run_records_directory) == [
            stopped_run_record,
            ended_run_record,
            in_progress_run_record,
        ]
        assert read_directory_bytes(run_records_directory) == run_records_bytes_before
    else:
        assert list_run_records(run_records_directory) == [
            stopped_run_record,
            in_progress_run_record,
        ]
    assert [read_directory_bytes(directory) for directory in target_directories] == (
        targets_bytes_before
    )


def test_remove_run_records_reports_a_malformed_state_and_keeps_its_run_record(
    tmp_path: Path, run_records_directory: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target_directory = tmp_path / "malformed-state"
    state_path = target_directory / STATE_FILE
    state_path.parent.mkdir(parents=True)
    state_path.write_text("not json")
    malformed_state_run_record = create_run_record(
        "20260701T000000Z-implement-0a0a", "default", run_records_directory
    )
    write_run_event(malformed_state_run_record, target_directory)
    run_record_without_journal = create_run_record(
        "20260702T000000Z-implement-1b1b", "default", run_records_directory
    )
    malformed_state_run_record_bytes = read_directory_bytes(malformed_state_run_record)
    target_bytes_before = read_directory_bytes(target_directory)

    result = remove_run_records(
        run_records_directory, THIRTY_DAYS_IN_SECONDS, include_stopped=False, dry_run=False
    )

    captured = capsys.readouterr()
    assert result is False
    assert captured.out == f"removed {run_record_without_journal}\n"
    assert captured.err == (
        f"malformed run state at {target_directory}/.workgraph/run-state/state.json:"
        " Expecting value: line 1 column 1 (char 0)\n"
    )
    assert list_run_records(run_records_directory) == [malformed_state_run_record]
    assert read_directory_bytes(malformed_state_run_record) == malformed_state_run_record_bytes
    assert read_directory_bytes(target_directory) == target_bytes_before


def test_remove_run_records_reports_a_journal_it_cannot_read_and_keeps_its_run_record(
    run_records_directory: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    unreadable_run_record = create_run_record(
        "20260701T000000Z-implement-0a0a", "default", run_records_directory
    )
    (unreadable_run_record / "journal.jsonl").mkdir()
    run_record_without_journal = create_run_record(
        "20260702T000000Z-implement-1b1b", "default", run_records_directory
    )

    result = remove_run_records(
        run_records_directory, THIRTY_DAYS_IN_SECONDS, include_stopped=False, dry_run=False
    )

    captured = capsys.readouterr()
    assert result is False
    assert captured.out == f"removed {run_record_without_journal}\n"
    assert captured.err == (
        f"cannot read the journal {unreadable_run_record}/journal.jsonl: Is a directory\n"
    )
    assert list_run_records(run_records_directory) == [unreadable_run_record]
    assert (unreadable_run_record / "journal.jsonl").is_dir()


def test_remove_run_records_reports_a_refused_removal_and_removes_the_other_run_records(
    run_records_directory: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    first_run_record = create_run_record(
        "20260701T000000Z-implement-0a0a", "default", run_records_directory
    )
    refused_run_record = create_run_record(
        "20260702T000000Z-implement-1b1b", "default", run_records_directory
    )
    third_run_record = create_run_record(
        "20260703T000000Z-implement-2c2c", "default", run_records_directory
    )
    (refused_run_record / "check#1.stdout").write_text("check output\n")
    refused_run_record.chmod(0o555)
    try:
        result = remove_run_records(
            run_records_directory, THIRTY_DAYS_IN_SECONDS, include_stopped=False, dry_run=False
        )
    finally:
        refused_run_record.chmod(0o755)

    captured = capsys.readouterr()
    assert result is False
    assert captured.out == f"removed {first_run_record}\nremoved {third_run_record}\n"
    assert captured.err == f"cannot remove the run record {refused_run_record}: Permission denied\n"
    assert list_run_records(run_records_directory) == [refused_run_record]
    assert (refused_run_record / "check#1.stdout").read_text() == "check output\n"

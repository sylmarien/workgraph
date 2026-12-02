"""Tests for `workgraph remove-run-records`: the run records it removes and what it reports."""

import json
from pathlib import Path

import pytest

from tests.helpers import (
    LOCK_FILE,
    STATE_FILE,
    RunLockHolder,
    build_default_run_records_directory,
    create_run_record,
    list_run_records,
    read_directory_bytes,
    write_run_event,
    write_state,
    write_user_configuration,
)
from workgraph.cli import main
from workgraph.run import JOURNAL_FILE_NAME


@pytest.mark.usefixtures("project", "frozen_clock")
def test_remove_run_records_leaves_the_entries_that_are_not_run_records(
    capsys: pytest.CaptureFixture[str],
) -> None:
    run_records_directory = build_default_run_records_directory()
    default_folder = run_records_directory / "default"
    for folder_name in ("notes", "20261301T000000Z-x-0a0a", "20200101T000000Z-x"):
        folder = default_folder / folder_name
        folder.mkdir(parents=True)
        (folder / "content.txt").write_text(f"content of {folder_name}\n")
    file_named_like_a_run_id = default_folder / "20200101T000000Z-x-0b0b"
    file_named_like_a_run_id.write_text("a file, not a run record\n")
    old_run_record = create_run_record("20200101T000000Z-x-0c0c", "other", run_records_directory)
    default_folder_bytes_before = read_directory_bytes(default_folder)

    assert main(["remove-run-records", "--older-than", "30d"]) == 0

    captured = capsys.readouterr()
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


@pytest.mark.usefixtures("project", "frozen_clock")
def test_remove_run_records_leaves_a_file_directly_in_the_run_records_directory(
    capsys: pytest.CaptureFixture[str],
) -> None:
    run_records_directory = build_default_run_records_directory()
    run_records_directory.mkdir(parents=True)
    file_named_like_a_run_id = run_records_directory / "20200101T000000Z-x-0a0a"
    file_named_like_a_run_id.write_text("a file, not a repository folder\n")
    old_run_record = create_run_record("20200101T000000Z-x-0b0b", "default", run_records_directory)

    assert main(["remove-run-records", "--older-than", "30d"]) == 0

    captured = capsys.readouterr()
    assert captured.out == f"removed {old_run_record}\n"
    assert captured.err == ""
    assert file_named_like_a_run_id.read_text() == "a file, not a repository folder\n"
    assert sorted(entry.name for entry in run_records_directory.iterdir()) == [
        "20200101T000000Z-x-0a0a",
        "default",
    ]
    assert list((run_records_directory / "default").iterdir()) == []


@pytest.mark.usefixtures("frozen_clock")
def test_remove_run_records_without_a_run_records_directory_prints_nothing(
    project: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    missing_run_records_directory = tmp_path / "missing"
    write_user_configuration(
        project, "every_key", {"run_records_directory": str(missing_run_records_directory)}
    )

    assert main(["remove-run-records", "--older-than", "30d"]) == 0

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""
    assert not missing_run_records_directory.exists()


@pytest.mark.usefixtures("project", "frozen_clock")
def test_remove_run_records_with_an_age_before_the_year_1_removes_nothing(
    capsys: pytest.CaptureFixture[str],
) -> None:
    run_records_directory = build_default_run_records_directory()
    first_year_run_record = create_run_record(
        "00010101T000000Z-x-0a0a", "default", run_records_directory
    )
    recent_run_record = create_run_record(
        "20200101T000000Z-x-0b0b", "default", run_records_directory
    )
    bytes_before = read_directory_bytes(run_records_directory)

    assert main(["remove-run-records", "--older-than", "99999999999d"]) == 0

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""
    assert list_run_records(run_records_directory) == [first_year_run_record, recent_run_record]
    assert read_directory_bytes(run_records_directory) == bytes_before


@pytest.mark.usefixtures("project", "frozen_clock")
def test_remove_run_records_removes_the_run_records_of_ended_replaced_and_orphaned_runs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run_records_directory = build_default_run_records_directory()
    ended = tmp_path / "ended"
    replaced = tmp_path / "replaced"
    removed_target = tmp_path / "removed-target"
    stateless = tmp_path / "stateless"
    stateless.mkdir()
    # The run ids sort in an order that differs from the order of the creation below.
    ended_run_record = create_run_record(
        "20260705T000000Z-implement-0a0a", "default", run_records_directory
    )
    write_run_event(ended_run_record, ended)
    write_state(ended, run_record=str(ended_run_record), node="END")
    replaced_run_record = create_run_record(
        "20260703T000000Z-implement-1b1b", "default", run_records_directory
    )
    write_run_event(replaced_run_record, replaced)
    younger_run_record = create_run_record(
        "20260830T000000Z-implement-0f0f", "default", run_records_directory
    )
    write_state(replaced, run_record=str(younger_run_record), node="check")
    removed_target_run_record = create_run_record(
        "20260706T000000Z-implement-2c2c", "default", run_records_directory
    )
    write_run_event(removed_target_run_record, removed_target)
    stateless_run_record = create_run_record(
        "20260702T000000Z-implement-3d3d", "default", run_records_directory
    )
    write_run_event(stateless_run_record, stateless)
    run_record_without_journal = create_run_record(
        "20260704T000000Z-implement-4e4e", "default", run_records_directory
    )
    run_record_without_run_event = create_run_record(
        "20260701T000000Z-implement-5f5f", "default", run_records_directory
    )
    (run_record_without_run_event / JOURNAL_FILE_NAME).write_text(
        json.dumps({"event": "start", "node": "check#1"}) + "\n"
    )
    younger_run_record_bytes = read_directory_bytes(younger_run_record)
    target_directories = [ended, replaced, stateless]
    target_bytes_before = [read_directory_bytes(directory) for directory in target_directories]

    exit_code = main(["remove-run-records", "--older-than", "30d"])

    assert exit_code == 0
    captured = capsys.readouterr()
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


@pytest.mark.usefixtures("project", "frozen_clock")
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
    capsys: pytest.CaptureFixture[str], journal_bytes: bytes
) -> None:
    run_records_directory = build_default_run_records_directory()
    run_record = create_run_record(
        "20260701T000000Z-implement-0a0a", "default", run_records_directory
    )
    (run_record / JOURNAL_FILE_NAME).write_bytes(journal_bytes)

    exit_code = main(["remove-run-records", "--older-than", "30d"])

    assert exit_code == 0
    captured = capsys.readouterr()
    assert captured.out == f"removed {run_record}\n"
    assert captured.err == ""
    assert list_run_records(run_records_directory) == []
    assert not run_record.exists()


@pytest.mark.usefixtures("project", "frozen_clock")
def test_remove_run_records_reads_only_the_first_line_of_the_journal(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run_records_directory = build_default_run_records_directory()
    target_directory = tmp_path / "stopped"
    run_record = create_run_record(
        "20260701T000000Z-implement-0a0a", "default", run_records_directory
    )
    # The `run` event of a stopped run is on the second line, so the journal has no `run` event.
    write_run_event(run_record, target_directory)
    run_event_line = (run_record / JOURNAL_FILE_NAME).read_bytes()
    start_event_line = json.dumps({"event": "start", "node": "check#1"}).encode() + b"\n"
    (run_record / JOURNAL_FILE_NAME).write_bytes(start_event_line + run_event_line)
    write_state(target_directory, run_record=str(run_record), node="check")
    # The process of a stopped run has exited and left its lock file, which no process holds.
    (target_directory / LOCK_FILE).touch()
    target_bytes_before = read_directory_bytes(target_directory)

    exit_code = main(["remove-run-records", "--older-than", "30d"])

    assert exit_code == 0
    captured = capsys.readouterr()
    assert captured.out == f"removed {run_record}\n"
    assert captured.err == ""
    assert list_run_records(run_records_directory) == []
    assert not run_record.exists()
    assert read_directory_bytes(target_directory) == target_bytes_before


@pytest.mark.usefixtures("project", "frozen_clock")
def test_remove_run_records_matches_the_state_to_a_run_record_by_real_path(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run_records_directory = build_default_run_records_directory()
    run_records_link = tmp_path / "records-link"
    run_records_link.symlink_to(run_records_directory)
    target_directory = tmp_path / "stopped"
    run_record = create_run_record(
        "20260701T000000Z-implement-0a0a", "default", run_records_directory
    )
    write_run_event(run_record, target_directory)
    run_record_path_through_link = run_records_link / "default" / run_record.name
    write_state(target_directory, run_record=str(run_record_path_through_link), node="check")
    # The process of a stopped run has exited and left its lock file, which no process holds.
    (target_directory / LOCK_FILE).touch()
    run_record_bytes = read_directory_bytes(run_record)
    target_bytes_before = read_directory_bytes(target_directory)

    exit_code = main(["remove-run-records", "--older-than", "30d"])

    assert exit_code == 0
    captured = capsys.readouterr()
    assert captured.out == f"kept {run_record}: run stopped in {target_directory}\n"
    assert captured.err == ""
    assert list_run_records(run_records_directory) == [run_record]
    assert read_directory_bytes(run_record) == run_record_bytes
    assert read_directory_bytes(target_directory) == target_bytes_before


@pytest.mark.usefixtures("project", "frozen_clock")
@pytest.mark.parametrize(
    "extra_arguments",
    [[], ["--include-stopped"]],
    ids=["without-include-stopped", "with-include-stopped"],
)
@pytest.mark.parametrize(
    "state_names_run_record", [True, False], ids=["state-names-the-run-record", "no-state"]
)
def test_remove_run_records_keeps_the_run_record_of_a_run_in_progress(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    hold_run_lock: RunLockHolder,
    extra_arguments: list[str],
    state_names_run_record: bool,
) -> None:
    run_records_directory = build_default_run_records_directory()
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

    exit_code = main(["remove-run-records", "--older-than", "30d", *extra_arguments])

    assert exit_code == 0
    captured = capsys.readouterr()
    assert captured.out == f"kept {run_record}: run in progress in {target_directory}\n"
    assert captured.err == ""
    assert list_run_records(run_records_directory) == [run_record]
    assert read_directory_bytes(run_record) == run_record_bytes
    assert read_directory_bytes(target_directory) == target_bytes_before


@pytest.mark.usefixtures("project", "frozen_clock")
def test_remove_run_records_removes_the_run_record_that_the_state_of_a_run_in_progress_does_not_name(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], hold_run_lock: RunLockHolder
) -> None:
    run_records_directory = build_default_run_records_directory()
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

    exit_code = main(["remove-run-records", "--older-than", "30d"])

    assert exit_code == 0
    captured = capsys.readouterr()
    assert captured.out == f"removed {earlier_run_record}\n"
    assert captured.err == ""
    assert list_run_records(run_records_directory) == [current_run_record]
    assert not earlier_run_record.exists()
    assert read_directory_bytes(current_run_record) == current_run_record_bytes
    assert read_directory_bytes(target_directory) == target_bytes_before


@pytest.mark.usefixtures("project", "frozen_clock")
def test_remove_run_records_dry_run_prints_the_kept_lines_and_changes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], hold_run_lock: RunLockHolder
) -> None:
    run_records_directory = build_default_run_records_directory()
    in_progress_target = tmp_path / "in-progress"
    ended_target = tmp_path / "ended"
    stopped_target = tmp_path / "stopped"
    # The run ids order the kept line of the stopped run, the removal of the ended run, and the
    # kept line of the run in progress, which is not the order of the creation below.
    in_progress_run_record = create_run_record(
        "20260703T000000Z-implement-0a0a", "default", run_records_directory
    )
    write_run_event(in_progress_run_record, in_progress_target)
    write_state(in_progress_target, run_record=str(in_progress_run_record), node="check")
    hold_run_lock(in_progress_target)
    ended_run_record = create_run_record(
        "20260702T000000Z-implement-1b1b", "default", run_records_directory
    )
    write_run_event(ended_run_record, ended_target)
    write_state(ended_target, run_record=str(ended_run_record), node="END")
    stopped_run_record = create_run_record(
        "20260701T000000Z-implement-2c2c", "default", run_records_directory
    )
    write_run_event(stopped_run_record, stopped_target)
    write_state(stopped_target, run_record=str(stopped_run_record), node="check")
    # The process of the stopped run has exited and left its lock file, which no process holds.
    (stopped_target / LOCK_FILE).touch()
    target_directories = [in_progress_target, ended_target, stopped_target]
    run_records_bytes_before = read_directory_bytes(run_records_directory)
    targets_bytes_before = [read_directory_bytes(directory) for directory in target_directories]
    stopped_kept_line = f"kept {stopped_run_record}: run stopped in {stopped_target}\n"
    in_progress_kept_line = (
        f"kept {in_progress_run_record}: run in progress in {in_progress_target}\n"
    )

    dry_run_exit_code = main(["remove-run-records", "--older-than", "30d", "--dry-run"])

    assert dry_run_exit_code == 0
    dry_run_captured = capsys.readouterr()
    assert dry_run_captured.out == (
        f"{stopped_kept_line}would remove {ended_run_record}\n{in_progress_kept_line}"
    )
    assert dry_run_captured.err == ""
    assert list_run_records(run_records_directory) == [
        stopped_run_record,
        ended_run_record,
        in_progress_run_record,
    ]
    assert read_directory_bytes(run_records_directory) == run_records_bytes_before
    assert [read_directory_bytes(directory) for directory in target_directories] == (
        targets_bytes_before
    )

    removal_exit_code = main(["remove-run-records", "--older-than", "30d"])

    assert removal_exit_code == 0
    removal_captured = capsys.readouterr()
    assert removal_captured.out == (
        f"{stopped_kept_line}removed {ended_run_record}\n{in_progress_kept_line}"
    )
    assert removal_captured.err == ""
    assert list_run_records(run_records_directory) == [stopped_run_record, in_progress_run_record]
    assert [read_directory_bytes(directory) for directory in target_directories] == (
        targets_bytes_before
    )


@pytest.mark.usefixtures("project", "frozen_clock")
def test_remove_run_records_reports_a_malformed_state_and_keeps_its_run_record(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run_records_directory = build_default_run_records_directory()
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

    exit_code = main(["remove-run-records", "--older-than", "30d"])

    assert exit_code == 1
    captured = capsys.readouterr()
    assert captured.out == f"removed {run_record_without_journal}\n"
    assert captured.err == (
        f"malformed run state at {target_directory}/.workgraph/run-state/state.json:"
        " Expecting value: line 1 column 1 (char 0)\n"
    )
    assert list_run_records(run_records_directory) == [malformed_state_run_record]
    assert read_directory_bytes(malformed_state_run_record) == malformed_state_run_record_bytes
    assert read_directory_bytes(target_directory) == target_bytes_before


@pytest.mark.usefixtures("project", "frozen_clock")
def test_remove_run_records_reports_a_journal_it_cannot_read_and_keeps_its_run_record(
    capsys: pytest.CaptureFixture[str],
) -> None:
    unreadable_run_record = create_run_record("20260701T000000Z-implement-0a0a")
    # The operating system refuses to open a folder as a file.
    (unreadable_run_record / JOURNAL_FILE_NAME).mkdir()
    run_record_without_journal = create_run_record("20260702T000000Z-implement-1b1b")

    exit_code = main(["remove-run-records", "--older-than", "30d"])

    assert exit_code == 1
    captured = capsys.readouterr()
    assert captured.out == f"removed {run_record_without_journal}\n"
    assert captured.err == (
        f"cannot read the journal {unreadable_run_record}/{JOURNAL_FILE_NAME}: Is a directory\n"
    )
    assert list_run_records() == [unreadable_run_record]
    assert (unreadable_run_record / JOURNAL_FILE_NAME).is_dir()

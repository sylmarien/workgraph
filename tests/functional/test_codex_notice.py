"""Tests for the notice that `run` and `resume` queue to the Codex thread that launched them."""

import os
import sys
import time
from pathlib import Path

import pytest

from tests.helpers import (
    FIXTURES_DIR,
    GATED_RUN_OUTPUT,
    install_script,
    mask_durations,
    write_user_configuration,
    write_workflow,
)
from workgraph import codex_notice
from workgraph.cli import main


@pytest.fixture
def notice_record(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Set a stand-in as the harness command of Codex and return the file that records its calls."""
    stand_in = tmp_path / "stand-in"
    install_script(FIXTURES_DIR / "scripts" / "codex_stand_in.sh", stand_in)
    write_user_configuration(
        home, "every_key", {"harnesses.codex": [str(stand_in), "--profile", "work"]}
    )
    notice_record_path = tmp_path / "record"
    monkeypatch.setenv("STAND_IN_RECORD", str(notice_record_path))
    monkeypatch.setenv("CODEX_HOME", str(home / "codex"))
    return notice_record_path


def build_work_profile_notice_record(notice: str, home: Path, directory: Path) -> list[str]:
    """Build the lines that the `notice_record` stand-in records for the notice."""
    return [
        "--profile",
        "work",
        "queue",
        "--thread",
        "thread-1",
        "--message",
        notice,
        f"CODEX_HOME={home / 'codex'}",
        f"directory={directory}",
    ]


@pytest.fixture
def codex_on_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Install the stand-in as `codex` first on PATH and return the file that records its calls."""
    install_script(FIXTURES_DIR / "scripts" / "codex_stand_in.sh", tmp_path / "bin" / "codex")
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")
    codex_record_path = tmp_path / "record"
    monkeypatch.setenv("STAND_IN_RECORD", str(codex_record_path))
    return codex_record_path


@pytest.fixture
def codex_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run the test as a command that a Codex thread launched."""
    monkeypatch.setenv("CODEX_THREAD_ID", "thread-1")


def test_run_sends_one_notice_with_the_harness_command_the_thread_and_the_stop_line(
    project: Path,
    home: Path,
    notice_record: Path,
    codex_thread: None,
    capfd: pytest.CaptureFixture[str],
) -> None:
    write_workflow(project, "gated")
    assert main(["run", "gated", "x"]) == 4
    captured = capfd.readouterr()
    assert mask_durations(captured.out) == GATED_RUN_OUTPUT
    assert captured.err == ""
    notice_lines = mask_durations(notice_record.read_text()).splitlines()
    assert notice_lines == build_work_profile_notice_record(
        f"workgraph notice: run exited with code 4 in {project};"
        " stop line: parked at approve: Ship it? · spent Ns",
        home,
        project,
    )


def test_resume_sends_a_notice_that_names_resume(
    project: Path,
    home: Path,
    notice_record: Path,
    codex_thread: None,
    capfd: pytest.CaptureFixture[str],
) -> None:
    write_workflow(project, "gated")
    assert main(["run", "gated", "x"]) == 4
    capfd.readouterr()
    notice_record.unlink()
    assert main(["resume", "--decision", "accept"]) == 0
    captured = capfd.readouterr()
    assert mask_durations(captured.out) == "approve: accept\nEND · spent Ns\n"
    assert captured.err == ""
    notice_lines = mask_durations(notice_record.read_text()).splitlines()
    assert notice_lines == build_work_profile_notice_record(
        f"workgraph notice: resume exited with code 0 in {project}; stop line: END · spent Ns",
        home,
        project,
    )


@pytest.mark.parametrize(
    ("workflow_name", "overrides", "exit_code", "expected_stdout", "expected_stderr"),
    [
        pytest.param("minimal", None, 0, "check: pass\nEND · spent Ns\n", "", id="end"),
        pytest.param(
            "broken",
            None,
            2,
            "check: failure\nfailure at check · spent Ns\n",
            "node 'check': spawn failure:"
            " [Errno 2] No such file or directory: 'workgraph-no-such-cmd'\n",
            id="failure",
        ),
        pytest.param(
            "spin",
            {"nodes.spin.transitions.LIMIT": None},
            3,
            "spin: pass\nspin: pass\nescalation at spin · spent Ns\n",
            "node 'spin' reached its visit limit of 2 and has no LIMIT transition\n",
            id="escalation",
        ),
        pytest.param(
            "soft",
            None,
            5,
            "wait: pass\nwait: budget\nbudget at wait · spent Ns\n",
            "node 'wait': soft time limit of 0.1 s reached\n",
            id="budget",
        ),
        pytest.param(
            "minimal",
            {"nodes.check.command": "sh -c 'kill -INT $PPID; sleep 10'"},
            130,
            "interrupted at check · spent Ns\n",
            "",
            id="interrupt",
        ),
    ],
)
def test_the_notice_names_the_exit_code_and_the_stop_line_of_each_stop(
    project: Path,
    home: Path,
    notice_record: Path,
    codex_thread: None,
    capfd: pytest.CaptureFixture[str],
    workflow_name: str,
    overrides: dict[str, object] | None,
    exit_code: int,
    expected_stdout: str,
    expected_stderr: str,
) -> None:
    write_workflow(project, workflow_name, overrides)
    assert main(["run", "--discard", workflow_name, "x"]) == exit_code
    captured = capfd.readouterr()
    assert mask_durations(captured.out) == expected_stdout
    assert captured.err == expected_stderr
    notice_lines = mask_durations(notice_record.read_text()).splitlines()
    assert notice_lines == build_work_profile_notice_record(
        f"workgraph notice: run exited with code {exit_code} in {project};"
        f" stop line: {expected_stdout.splitlines()[-1]}",
        home,
        project,
    )


def test_a_refused_run_sends_a_notice_without_a_stop_line(
    project: Path,
    home: Path,
    notice_record: Path,
    codex_thread: None,
    capfd: pytest.CaptureFixture[str],
) -> None:
    assert main(["run", "nosuch", "x"]) == 1
    captured = capfd.readouterr()
    assert captured.out == ""
    assert captured.err == (
        "workflow 'nosuch' not found in a .workgraph/workflows directory of the"
        " invocation directory or the home directory, nor among the bundled workflows\n"
    )
    notice_lines = mask_durations(notice_record.read_text()).splitlines()
    assert notice_lines == build_work_profile_notice_record(
        f"workgraph notice: run exited with code 1 in {project}", home, project
    )


@pytest.mark.parametrize(
    ("workflow_name", "exit_code", "expected_stdout", "expected_stderr"),
    [
        pytest.param(
            "gated",
            4,
            GATED_RUN_OUTPUT,
            "",
            id="gated",
        ),
        pytest.param(
            "nosuch",
            1,
            "",
            "workflow 'nosuch' not found in a .workgraph/workflows directory of the"
            " invocation directory or the home directory, nor among the bundled workflows\n",
            id="nosuch",
        ),
    ],
)
def test_the_notice_process_starts_after_the_command_wrote_its_output(
    project: Path,
    home: Path,
    codex_thread: None,
    workflow_name: str,
    exit_code: int,
    expected_stdout: str,
    expected_stderr: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    write_user_configuration(
        home,
        "every_key",
        {"harnesses.codex": ["sh", "-c", "cp out.txt out-copy.txt; cp err.txt err-copy.txt"]},
    )
    write_workflow(project, "gated")
    with (
        (project / "out.txt").open("w") as stdout_file,
        (project / "err.txt").open("w") as stderr_file,
        monkeypatch.context() as replaced_streams,
    ):
        replaced_streams.setattr(sys, "stdout", stdout_file)
        replaced_streams.setattr(sys, "stderr", stderr_file)
        assert main(["run", "--discard", workflow_name, "x"]) == exit_code
    assert (project / "out-copy.txt").read_text() == (project / "out.txt").read_text()
    assert (project / "err-copy.txt").read_text() == (project / "err.txt").read_text()
    assert mask_durations((project / "out.txt").read_text()) == expected_stdout
    assert (project / "err.txt").read_text() == expected_stderr


def test_the_notice_names_the_absolute_path_of_a_relative_directory(
    project: Path,
    home: Path,
    tmp_path: Path,
    notice_record: Path,
    codex_thread: None,
    capfd: pytest.CaptureFixture[str],
) -> None:
    other = tmp_path / "other"
    other.mkdir()
    write_workflow(project, "gated")
    assert main(["--directory", "../other", "run", "gated", "x"]) == 4
    captured = capfd.readouterr()
    assert mask_durations(captured.out) == GATED_RUN_OUTPUT
    assert captured.err == ""
    notice_lines = mask_durations(notice_record.read_text()).splitlines()
    assert notice_lines == build_work_profile_notice_record(
        f"workgraph notice: run exited with code 4 in {other};"
        " stop line: parked at approve: Ship it? · spent Ns",
        home,
        other,
    )


@pytest.mark.parametrize("thread_id", [None, ""], ids=["unset", "empty"])
def test_run_sends_no_notice_without_a_thread_id(
    project: Path,
    notice_record: Path,
    thread_id: str | None,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
) -> None:
    if thread_id is not None:
        monkeypatch.setenv("CODEX_THREAD_ID", thread_id)
    write_workflow(project, "gated")
    assert main(["run", "--discard", "gated", "x"]) == 4
    captured = capfd.readouterr()
    assert mask_durations(captured.out) == GATED_RUN_OUTPUT
    assert captured.err == ""
    assert not notice_record.exists()


def test_the_notice_runs_codex_from_path_without_a_harness_command(
    project: Path,
    home: Path,
    codex_on_path: Path,
    codex_thread: None,
    capfd: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CODEX_HOME", str(home / "codex"))
    write_user_configuration(home, "every_key", {"harnesses": None})
    write_workflow(project, "gated")
    assert main(["run", "--discard", "gated", "x"]) == 4
    captured = capfd.readouterr()
    assert mask_durations(captured.out) == GATED_RUN_OUTPUT
    assert captured.err == ""
    assert mask_durations(codex_on_path.read_text()).splitlines() == [
        "queue",
        "--thread",
        "thread-1",
        "--message",
        f"workgraph notice: run exited with code 4 in {project};"
        " stop line: parked at approve: Ship it? · spent Ns",
        f"CODEX_HOME={home / 'codex'}",
        f"directory={project}",
    ]


def test_an_invalid_user_configuration_file_gives_the_codex_command_and_one_error_line(
    project: Path,
    home: Path,
    codex_on_path: Path,
    codex_thread: None,
    capfd: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CODEX_HOME", str(home / "codex"))
    configuration_path = write_user_configuration(home, "every_key", {"harnesses": 3})
    write_workflow(project, "gated")
    assert main(["run", "--discard", "gated", "x"]) == 1
    captured = capfd.readouterr()
    assert captured.out == ""
    assert captured.err == f"{configuration_path}: 'harnesses' must be a table\n"
    assert codex_on_path.read_text().splitlines() == [
        "queue",
        "--thread",
        "thread-1",
        "--message",
        f"workgraph notice: run exited with code 1 in {project}",
        f"CODEX_HOME={home / 'codex'}",
        f"directory={project}",
    ]


def test_a_non_zero_exit_of_the_notice_process_prints_one_warning_and_keeps_the_stop(
    project: Path,
    home: Path,
    notice_record: Path,
    codex_thread: None,
    capfd: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("STAND_IN_EXIT_CODE", "3")
    write_workflow(project, "gated")
    assert main(["run", "--discard", "gated", "x"]) == 4
    captured = capfd.readouterr()
    assert mask_durations(captured.out) == GATED_RUN_OUTPUT
    assert captured.err == "warning: the Codex notice failed: codex queue exited with code 3\n"
    notice_lines = mask_durations(notice_record.read_text()).splitlines()
    assert notice_lines == build_work_profile_notice_record(
        f"workgraph notice: run exited with code 4 in {project};"
        " stop line: parked at approve: Ship it? · spent Ns",
        home,
        project,
    )
    assert main(["status"]) == 0
    status_lines = mask_durations(capfd.readouterr().out).splitlines()
    assert status_lines[0] == "parked at approve: Ship it? · spent Ns"


def test_a_missing_notice_executable_prints_one_warning(
    project: Path,
    home: Path,
    codex_thread: None,
    capfd: pytest.CaptureFixture[str],
) -> None:
    missing_executable = project / "missing-codex"
    write_user_configuration(home, "every_key", {"harnesses.codex": str(missing_executable)})
    write_workflow(project, "gated")
    assert main(["run", "--discard", "gated", "x"]) == 4
    captured = capfd.readouterr()
    assert mask_durations(captured.out) == GATED_RUN_OUTPUT
    assert captured.err == (
        "warning: the Codex notice failed:"
        f" [Errno 2] No such file or directory: '{missing_executable}'\n"
    )
    assert main(["status"]) == 0
    status_lines = mask_durations(capfd.readouterr().out).splitlines()
    assert status_lines[0] == "parked at approve: Ship it? · spent Ns"


def test_a_notice_process_past_the_time_limit_is_killed_with_one_warning(
    project: Path,
    home: Path,
    codex_thread: None,
    capfd: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(codex_notice, "CODEX_NOTICE_TIMEOUT_SECONDS", 1)
    write_user_configuration(
        home,
        "every_key",
        {"harnesses.codex": ["sh", "-c", "echo $$ > notice.pid; exec sleep 60"]},
    )
    write_workflow(project, "gated")
    start = time.monotonic()
    assert main(["run", "--discard", "gated", "x"]) == 4
    elapsed = time.monotonic() - start
    captured = capfd.readouterr()
    assert mask_durations(captured.out) == GATED_RUN_OUTPUT
    assert captured.err == "warning: the Codex notice failed: codex queue ran longer than 1 s\n"
    assert elapsed >= 1
    with pytest.raises(ProcessLookupError):
        os.kill(int((project / "notice.pid").read_text()), 0)


@pytest.mark.parametrize(
    ("arguments", "expected_stdout"),
    [
        pytest.param(
            ["status"],
            "parked at approve: Ship it? · spent Ns\nNo review material.\nspent time: N s\n",
            id="status",
        ),
        pytest.param(
            ["show-journal"],
            '2026-08-31T12:02:00+02:00  run: gated "x"\n'
            "2026-08-31T12:02:00+02:00  check#1: started\n"
            "2026-08-31T12:02:00+02:00  check#1: pass → approve  Ns\n"
            "2026-08-31T12:02:00+02:00  parked at approve: Ship it? · spent Ns\n",
            id="show-journal",
        ),
        pytest.param(
            ["show-node", "check"],
            "check#1\n"
            "started  2026-08-31T12:02:00+02:00\n"
            "ended    2026-08-31T12:02:00+02:00  Ns\n"
            "cost     $0.00  spent $0.00\n"
            "\n"
            "── input ──\n"
            "x\n"
            "\n"
            "── stdout ──\n"
            "(empty)\n"
            "\n"
            "── stderr ──\n"
            "(empty)\n"
            "\n"
            "── outcome ──\n"
            "pass → approve\n"
            "\n"
            "── handoff ──\n"
            "(none)\n"
            "\n",
            id="show-node",
        ),
        pytest.param(
            ["viz", "--mermaid", "gated"],
            "flowchart TD\n"
            "    check([check])\n"
            "    check -->|pass| approve\n"
            "    check -->|fail| END\n"
            "    approve{{approve}}\n"
            "    approve -->|accept| END\n"
            "    approve -->|reject| check\n",
            id="viz",
        ),
        pytest.param(
            ["list-workflows"],
            "gated  project\nwg  project\nwg-eco  project\n",
            id="list-workflows",
        ),
    ],
)
def test_no_other_command_sends_a_notice(
    project: Path,
    notice_record: Path,
    codex_thread: None,
    frozen_clock: None,
    capfd: pytest.CaptureFixture[str],
    arguments: list[str],
    expected_stdout: str,
) -> None:
    write_workflow(project, "gated")
    # Replace the bundled workflows wg and wg-eco with project copies of gated.
    for bundled_workflow_name in ("wg", "wg-eco"):
        write_workflow(project, "gated", workflow_name=bundled_workflow_name)
    assert main(["run", "gated", "x"]) == 4
    capfd.readouterr()
    notice_record.unlink()
    assert main(arguments) == 0
    captured = capfd.readouterr()
    assert mask_durations(captured.out) == expected_stdout
    assert captured.err == ""
    assert not notice_record.exists()


def test_a_usage_error_sends_no_notice(
    project: Path,
    notice_record: Path,
    codex_thread: None,
    capfd: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as excinfo:
        main(["run"])
    assert excinfo.value.code == 2
    captured = capfd.readouterr()
    assert captured.out == ""
    assert captured.err == (
        "usage: workgraph run [-h] [--discard] workflow input\n"
        "workgraph run: error: the following arguments are required: workflow, input\n"
    )
    assert not notice_record.exists()

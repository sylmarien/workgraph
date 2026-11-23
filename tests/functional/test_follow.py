"""Tests for --follow, driven by a thread appending to a hand-written run record."""

import contextlib
import os
import shutil
import signal
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tests.helpers import (
    AT_CHECKS_2_EVENTS,
    AT_PLAN_2_EVENTS,
    CHECKS_2_CUT_EVENTS,
    CHECKS_2_ENDED_EVENTS,
    ENDED_EVENTS,
    FALLBACK_WITH_NODES_LINES,
    IN_PROGRESS_EVENTS,
    INTERRUPTED_PR_RESUMED_EVENTS,
    INTERRUPTED_STOP_EVENT,
    JOURNAL_ENDED_OUTPUT,
    PARKED_EVENTS,
    PLAN_2_ENDED_EVENTS,
    RunLockHolder,
    append_events,
    build_assistant_event,
    build_end_event,
    build_event,
    build_permission_denials_event,
    build_start_event,
    build_text_block,
    build_tool_use_block,
    find_event_index,
    write_record,
)
from workgraph.cli import main
from workgraph.run import JOURNAL_FILE, RUN_DIR, build_node_run_file_path, is_in_progress
from workgraph.view import show


def append_output(
    project: Path, output_name: str, output_text: str, *events: dict[str, Any]
) -> None:
    """Append text to a node run output file, then the events to the journal."""
    with (project / RUN_DIR / output_name).open("a") as output_file:
        output_file.write(output_text)
    append_events(project, *events)


def test_show_journal_follow_ends_after_the_stop_line(
    dev_project: Path,
    capsys: pytest.CaptureFixture[str],
    queue_actions: Callable[..., None],
    hold_run_lock: RunLockHolder,
) -> None:
    write_record(dev_project, PLAN_2_ENDED_EVENTS, {"checks"})
    hold_run_lock(dev_project)
    queue_actions(lambda: append_events(dev_project, *PARKED_EVENTS[11:]))
    assert main(["show-journal", "--follow"]) == 0
    followed_output = capsys.readouterr().out
    assert followed_output.endswith("  parked at ship: Ship it? · spent 1m39s · $1.02\n")
    assert main(["show-journal"]) == 0
    assert followed_output == capsys.readouterr().out


def test_show_journal_follow_ends_at_an_interrupted_stop(
    dev_project: Path,
    capsys: pytest.CaptureFixture[str],
    queue_actions: Callable[..., None],
    hold_run_lock: RunLockHolder,
) -> None:
    write_record(dev_project, IN_PROGRESS_EVENTS, {"checks"})
    hold_run_lock(dev_project)
    queue_actions(lambda: append_events(dev_project, INTERRUPTED_STOP_EVENT))
    assert main(["show-journal", "--follow"]) == 0
    assert capsys.readouterr().out.endswith("  interrupted at checks · spent 2m39s · $1.50\n")


def test_a_stopped_run_prints_the_same_output_as_without_follow(
    dev_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_record(dev_project, PARKED_EVENTS, {"checks"})
    assert main(["show-journal", "--follow"]) == 0
    followed_output = capsys.readouterr().out
    assert main(["show-journal"]) == 0
    assert followed_output == capsys.readouterr().out


def test_until_end_follows_through_a_park(
    dev_project: Path,
    capsys: pytest.CaptureFixture[str],
    queue_actions: Callable[..., None],
    hold_run_lock: RunLockHolder,
) -> None:
    write_record(dev_project, PARKED_EVENTS, {"checks"})
    queue_actions(
        lambda: hold_run_lock(dev_project),
        lambda: append_events(dev_project, *ENDED_EVENTS[13:26]),
        lambda: append_events(dev_project, *ENDED_EVENTS[26:]),
    )
    assert main(["show-journal", "--until-end"]) == 0
    assert capsys.readouterr().out == JOURNAL_ENDED_OUTPUT


def test_until_end_sees_a_resume_that_lands_between_the_lock_sample_and_the_read(
    dev_project: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    queue_actions: Callable[..., None],
    hold_run_lock: RunLockHolder,
) -> None:
    write_record(dev_project, PARKED_EVENTS, {"checks"})
    resumed = False

    def sample_lock(directory: Path) -> bool:
        nonlocal resumed
        lock_held = is_in_progress(directory)
        if not resumed:
            resumed = True
            hold_run_lock(dev_project)
            append_events(dev_project, ENDED_EVENTS[13])
        return lock_held

    monkeypatch.setattr(show, "is_in_progress", sample_lock)
    queue_actions(lambda: append_events(dev_project, *ENDED_EVENTS[14:]))
    assert main(["show-journal", "--until-end"]) == 0
    assert capsys.readouterr().out == JOURNAL_ENDED_OUTPUT


def test_until_end_follows_through_an_interruption(
    dev_project: Path,
    capsys: pytest.CaptureFixture[str],
    queue_actions: Callable[..., None],
    hold_run_lock: RunLockHolder,
) -> None:
    write_record(dev_project, ENDED_EVENTS[:-2], {"checks"})
    release_run_lock = hold_run_lock(dev_project)
    queue_actions(
        release_run_lock,
        lambda: append_events(dev_project, *INTERRUPTED_PR_RESUMED_EVENTS),
    )
    assert main(["show-journal", "--until-end"]) == 0
    assert capsys.readouterr().out.endswith("  END · spent 1h02m · $2.47\n")


def test_a_run_that_exits_without_a_stop_is_an_error(
    dev_project: Path,
    capsys: pytest.CaptureFixture[str],
    queue_actions: Callable[..., None],
    hold_run_lock: RunLockHolder,
) -> None:
    write_record(dev_project, PLAN_2_ENDED_EVENTS, {"checks"})
    release_run_lock = hold_run_lock(dev_project)
    queue_actions(lambda: append_events(dev_project, PARKED_EVENTS[11]), release_run_lock)
    assert main(["show-journal", "--follow"]) == 1
    output, error_output = capsys.readouterr()
    assert output.endswith("\n2026-08-31T12:01:40+02:00  checks: LIMIT → ship\n")
    assert error_output == "the run stopped without a stop event\n"


def truncate_journal(project: Path) -> None:
    (project / JOURNAL_FILE).write_text("")


def unlink_journal(project: Path) -> None:
    (project / JOURNAL_FILE).unlink()


def start_new_run(project: Path) -> None:
    """Replace the run record with a longer one, as a new run does."""
    shutil.rmtree(project / RUN_DIR)
    write_record(project, ENDED_EVENTS, {"checks"})


@pytest.mark.parametrize("replace_record", [truncate_journal, unlink_journal, start_new_run])
@pytest.mark.parametrize("argv", [["show-journal", "--follow"], ["show-node", "test", "--follow"]])
def test_a_replaced_run_is_an_error(
    dev_project: Path,
    capsys: pytest.CaptureFixture[str],
    queue_actions: Callable[..., None],
    replace_record: Callable[[Path], None],
    argv: list[str],
    hold_run_lock: RunLockHolder,
) -> None:
    write_record(dev_project, AT_CHECKS_2_EVENTS, {"checks"})
    hold_run_lock(dev_project)
    queue_actions(lambda: replace_record(dev_project))
    assert main(argv) == 1
    assert capsys.readouterr().err == "the run was replaced\n"


@pytest.mark.parametrize(
    "argv", [["show-journal", "--with-nodes", "--follow"], ["show-node", "test", "--follow"]]
)
def test_a_run_replaced_before_the_open_of_its_output_files_is_an_error(
    dev_project: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    argv: list[str],
    hold_run_lock: RunLockHolder,
) -> None:
    write_record(dev_project, AT_CHECKS_2_EVENTS, {"checks"})
    hold_run_lock(dev_project)

    def wipe_then_build_node_run_file_path(
        directory: Path, node_run_name: str, suffix: str
    ) -> Path:
        """Model a new run wiping the record between the read of test#2's start and the open."""
        if node_run_name == "test#2":
            shutil.rmtree(dev_project / RUN_DIR, ignore_errors=True)
        return build_node_run_file_path(directory, node_run_name, suffix)

    monkeypatch.setattr(show, "build_node_run_file_path", wipe_then_build_node_run_file_path)
    assert main(argv) == 1
    assert capsys.readouterr().err == "the run was replaced\n"


def test_a_journal_replaced_before_its_first_read_is_read_anew(
    dev_project: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    queue_actions: Callable[..., None],
) -> None:
    write_record(dev_project, PARKED_EVENTS, {"checks"})
    run_started = False
    real_fstat = os.fstat

    def start_new_run_then_fstat(file_descriptor: int) -> os.stat_result:
        """Model a new run wiping the record before the first freshness check of the journal."""
        nonlocal run_started
        if not run_started:
            run_started = True
            start_new_run(dev_project)
        return real_fstat(file_descriptor)

    monkeypatch.setattr(os, "fstat", start_new_run_then_fstat)
    queue_actions(lambda: None)
    assert main(["show-journal", "--follow"]) == 0
    assert capsys.readouterr() == (JOURNAL_ENDED_OUTPUT, "")


def test_ctrl_c_ends_the_follow_silently(
    dev_project: Path,
    capsys: pytest.CaptureFixture[str],
    queue_actions: Callable[..., None],
    hold_run_lock: RunLockHolder,
) -> None:
    write_record(dev_project, PLAN_2_ENDED_EVENTS, {"checks"})
    hold_run_lock(dev_project)
    queue_actions(lambda: os.kill(os.getpid(), signal.SIGINT))
    assert main(["show-journal", "--follow"]) == 130
    output, error_output = capsys.readouterr()
    assert output.endswith("\n2026-08-31T12:01:40+02:00  plan#2: done → checks  9s  $0.10\n")
    assert error_output == ""


def test_ctrl_c_during_the_start_wait_exits_130(
    dev_project: Path,
    capsys: pytest.CaptureFixture[str],
    queue_actions: Callable[..., None],
) -> None:
    queue_actions(lambda: os.kill(os.getpid(), signal.SIGINT))
    assert main(["show-journal", "--follow"]) == 130
    assert capsys.readouterr() == ("", "")


def test_a_closed_stdout_ends_the_follow_quietly(
    dev_project: Path, queue_actions: Callable[..., None], hold_run_lock: RunLockHolder
) -> None:
    write_record(dev_project, AT_CHECKS_2_EVENTS, {"checks"})
    hold_run_lock(dev_project)
    read_fd, write_fd = os.pipe()

    def close_the_reader() -> None:
        os.close(read_fd)
        append_output(dev_project, "lint#2.stdout", "All checks passed!\n")

    queue_actions(close_the_reader)
    with (
        os.fdopen(write_fd, "w") as stdout,
        contextlib.redirect_stdout(stdout),
        pytest.raises(SystemExit),
    ):
        main(["show-node", "lint#2", "--follow"])


def test_with_nodes_interleaves_the_output_of_the_node_runs_in_progress_by_arrival(
    dev_project: Path,
    capsys: pytest.CaptureFixture[str],
    queue_actions: Callable[..., None],
    hold_run_lock: RunLockHolder,
) -> None:
    write_record(dev_project, AT_CHECKS_2_EVENTS, {"checks"})
    hold_run_lock(dev_project)
    assert main(["show-journal", "--with-nodes"]) == 0
    lines_before_follow = "".join(capsys.readouterr().out.splitlines(keepends=True)[:-1])
    queue_actions(
        lambda: append_output(dev_project, "lint#2.stdout", "Checking...\n"),
        lambda: append_output(
            dev_project, "test#2.stdout", build_assistant_event(build_text_block("Testing.")) + "\n"
        ),
        lambda: append_output(dev_project, "lint#2.stdout", "All checks"),
        lambda: append_output(dev_project, "lint#2.stderr", "warn: [x]\n"),
        lambda: append_output(
            dev_project, "lint#2.stdout", " passed!\ndone", CHECKS_2_ENDED_EVENTS[0]
        ),
        lambda: append_events(dev_project, *CHECKS_2_ENDED_EVENTS[1:]),
    )
    assert main(["show-journal", "--with-nodes", "--follow"]) == 0
    assert (
        capsys.readouterr().out
        == lines_before_follow
        + """[checks/lint#2] Checking...
[checks/test#2] Testing.
[checks/lint#2 stderr] warn: [x]
[checks/lint#2] All checks passed!
[checks/lint#2] done
[workgraph#] 2026-08-31T12:01:41+02:00  checks/lint#2: pass  1s
[workgraph#] 2026-08-31T12:01:42+02:00  checks/test#2: pass  2s  $0.75
[workgraph#] 2026-08-31T12:01:42+02:00  checks#2: pass → END  2s
[workgraph#] 2026-08-31T12:01:42+02:00  END · spent 1m41s · $1.77
"""
    )


def test_show_node_follow_prints_the_output_as_it_arrives_then_the_end_and_the_outcome(
    dev_project: Path,
    capsys: pytest.CaptureFixture[str],
    queue_actions: Callable[..., None],
    hold_run_lock: RunLockHolder,
) -> None:
    write_record(dev_project, AT_CHECKS_2_EVENTS, {"checks"})
    hold_run_lock(dev_project)
    queue_actions(
        lambda: append_output(
            dev_project, "test#2.stdout", build_assistant_event(build_text_block("Testing.")) + "\n"
        ),
        lambda: append_output(dev_project, "test#2.stderr", "warn: [x]\n"),
        lambda: append_output(
            dev_project,
            "test#2.stdout",
            build_assistant_event(build_tool_use_block("Bash", command="pytest")),
        ),
        lambda: append_output(
            dev_project,
            "test#2.stdout",
            "\n" + build_permission_denials_event("Bash", command="git push") + "\n",
            build_end_event(
                "test#2", 102, outcome="pass", handoff="Green.", map="checks", cost=0.75
            ),
        ),
    )
    assert main(["show-node", "test", "--follow"]) == 0
    output, error_output = capsys.readouterr()
    assert (
        output
        == """checks/test#2
started  2026-08-31T12:01:40+02:00

── input ──
issue #5

── stdout ──
Testing.
▸ Bash: pytest

ended    2026-08-31T12:01:42+02:00  2s
cost     $0.75

── permission denials ──
Bash: git push

── outcome ──
pass

── handoff ──
Green.

"""
    )
    assert error_output == "warn: [x]\n"


def test_show_node_follow_prints_command_output_unchanged_and_flushes_the_partial_line_at_the_end(
    dev_project: Path,
    capsys: pytest.CaptureFixture[str],
    queue_actions: Callable[..., None],
    hold_run_lock: RunLockHolder,
) -> None:
    write_record(dev_project, AT_CHECKS_2_EVENTS, {"checks"})
    hold_run_lock(dev_project)
    queue_actions(
        lambda: append_output(dev_project, "lint#2.stdout", "progress\rAll checks passed!\n\tok"),
        lambda: append_output(dev_project, "lint#2.stderr", "warn"),
        lambda: append_events(dev_project, CHECKS_2_ENDED_EVENTS[0]),
    )
    assert main(["show-node", "lint#2", "--follow"]) == 0
    output, error_output = capsys.readouterr()
    assert (
        "\n── stdout ──\nprogress\rAll checks passed!\n\tok\n\n"
        "ended    2026-08-31T12:01:41+02:00  1s\ncost     $0.00\n\n── outcome ──\npass\n\n"
        in output
    )
    assert error_output == "warn\n"


def test_show_node_follow_renders_the_delivered_slots_in_the_input_section(
    dev_project: Path,
    capsys: pytest.CaptureFixture[str],
    queue_actions: Callable[..., None],
    hold_run_lock: RunLockHolder,
) -> None:
    events = list(AT_CHECKS_2_EVENTS)
    events[find_event_index(events, "lint#2", "start")] = build_start_event(
        "lint#2", 100, kind="command", map="checks", store={"brief": "Brief."}
    )
    write_record(dev_project, events, {"checks"})
    hold_run_lock(dev_project)
    queue_actions(lambda: append_events(dev_project, CHECKS_2_ENDED_EVENTS[0]))
    assert main(["show-node", "lint#2", "--follow"]) == 0
    assert "\n── input ──\nissue #5\n\nStore brief:\nBrief.\n\n── stdout ──\n" in (
        capsys.readouterr().out
    )


def test_show_node_follow_renders_the_script_in_the_input_section(
    dev_project: Path,
    capsys: pytest.CaptureFixture[str],
    queue_actions: Callable[..., None],
    hold_run_lock: RunLockHolder,
) -> None:
    events = list(AT_CHECKS_2_EVENTS)
    events[find_event_index(events, "lint#2", "start")] = build_start_event(
        "lint#2", 100, kind="command", map="checks", script="/home/user/.workgraph/scripts/lint.py"
    )
    write_record(dev_project, events, {"checks"})
    hold_run_lock(dev_project)
    queue_actions(lambda: append_events(dev_project, CHECKS_2_ENDED_EVENTS[0]))
    assert main(["show-node", "lint#2", "--follow"]) == 0
    assert (
        "\n── input ──\nissue #5\n\nScript:\n/home/user/.workgraph/scripts/lint.py\n\n── stdout ──\n"
        in capsys.readouterr().out
    )


def test_show_node_follow_on_an_ended_node_run_prints_the_same_output_as_without_follow(
    dev_project: Path, capsys: pytest.CaptureFixture[str], hold_run_lock: RunLockHolder
) -> None:
    write_record(dev_project, AT_CHECKS_2_EVENTS, {"checks"})
    hold_run_lock(dev_project)
    assert main(["show-node", "plan#1", "--follow"]) == 0
    followed_output = capsys.readouterr().out
    assert main(["show-node", "plan#1"]) == 0
    assert followed_output == capsys.readouterr().out


def test_show_node_follow_on_a_cut_node_run_prints_the_same_output_as_without_follow(
    dev_project: Path,
    capsys: pytest.CaptureFixture[str],
    queue_actions: Callable[..., None],
    hold_run_lock: RunLockHolder,
) -> None:
    write_record(dev_project, CHECKS_2_CUT_EVENTS, {"checks"})
    hold_run_lock(dev_project)
    assert main(["show-node", "checks#2", "--follow"]) == 0
    followed_output = capsys.readouterr().out
    assert main(["show-node", "checks#2"]) == 0
    assert followed_output == capsys.readouterr().out
    assert "\ninterrupted  5s\n" in followed_output


def test_show_node_follow_on_a_map_node_run_waits_for_its_end(
    dev_project: Path,
    capsys: pytest.CaptureFixture[str],
    queue_actions: Callable[..., None],
    hold_run_lock: RunLockHolder,
) -> None:
    write_record(dev_project, AT_CHECKS_2_EVENTS, {"checks"})
    hold_run_lock(dev_project)
    queue_actions(lambda: append_events(dev_project, *CHECKS_2_ENDED_EVENTS))
    assert main(["show-node", "checks", "--follow"]) == 0
    assert capsys.readouterr().out.endswith(
        """── stdout ──
(none: map node)

ended    2026-08-31T12:01:42+02:00  2s
cost     $0.75  spent $1.77

── outcome ──
pass → END
  checks/lint#2  pass  1s
  checks/test#2  pass  2s

── handoff ──
(none)

"""
    )


PR_1_ENDED_OUTPUT = """pr#1
started  2026-08-31T13:06:40+02:00
ended    2026-08-31T13:06:50+02:00  10s
cost     $0.20  spent $2.47

── input ──
issue #5

── stdout ──
(empty)

── stderr ──
(empty)

── permission denials ──
(none)

── outcome ──
done → END

── handoff ──
(none)

"""


def test_show_node_follow_waits_for_the_start_of_the_node_run(
    dev_project: Path,
    capsys: pytest.CaptureFixture[str],
    queue_actions: Callable[..., None],
    hold_run_lock: RunLockHolder,
) -> None:
    write_record(dev_project, ENDED_EVENTS[:-3], {"checks"})
    hold_run_lock(dev_project)

    def start_and_end_the_node_run() -> None:
        append_output(dev_project, "pr#1.stderr", "")
        append_output(dev_project, "pr#1.stdout", "", *ENDED_EVENTS[-3:])

    queue_actions(start_and_end_the_node_run)
    assert main(["show-node", "pr", "--follow"]) == 0
    assert capsys.readouterr() == (PR_1_ENDED_OUTPUT, "")


def test_show_node_follow_waits_through_a_new_run_that_wipes_the_record(
    dev_project: Path,
    capsys: pytest.CaptureFixture[str],
    queue_actions: Callable[..., None],
) -> None:
    write_record(dev_project, PARKED_EVENTS, {"checks"})
    queue_actions(lambda: start_new_run(dev_project))
    assert main(["show-node", "pr", "--follow"]) == 0
    assert capsys.readouterr() == (PR_1_ENDED_OUTPUT, "")


def test_show_node_follow_on_a_run_that_exits_without_a_stop_is_an_error(
    dev_project: Path,
    capsys: pytest.CaptureFixture[str],
    queue_actions: Callable[..., None],
    hold_run_lock: RunLockHolder,
) -> None:
    write_record(dev_project, AT_CHECKS_2_EVENTS, {"checks"})
    release_run_lock = hold_run_lock(dev_project)
    queue_actions(release_run_lock)
    assert main(["show-node", "test", "--follow"]) == 1
    output, error_output = capsys.readouterr()
    assert output.endswith("\n── stdout ──\n")
    assert error_output == "the run stopped without a stop event\n"


# plan#2 in progress, resuming the session of plan#1.
RESUMED_PLAN_2_EVENTS = [
    *AT_PLAN_2_EVENTS[:-1],
    build_start_event("plan#2", 91, kind="agent", harness="claude", session="plan-1"),
]
PLAN_2_ENDED_AFTER_FALLBACK_EVENTS = [
    build_end_event(
        "plan#2",
        100,
        outcome="done",
        target="checks",
        cost=0.1,
        session="plan-2",
        spent_time=99,
        spent_cost=1.0213,
    ),
    build_event(
        "stop",
        100,
        reason="gate",
        node="ship",
        spent_time=99,
        spent_cost=1.0213,
        question="Ship it?",
    ),
]


def fall_back(project: Path) -> None:
    """Move plan#2's output aside, open fresh files, then journal the fallback, as a run does."""
    for stream in ("stdout", "stderr"):
        output_path = project / RUN_DIR / f"plan#2.{stream}"
        output_path.rename(project / RUN_DIR / f"plan#2.resume.{stream}")
        output_path.touch()
    append_events(project, build_event("fallback", 95, node="plan#2", error="boom"))


def queue_fallback_actions(project: Path, queue_actions: Callable[..., None]) -> None:
    """Queue a resumed spawn that falls back, then a fresh spawn that ends the node run."""
    queue_actions(
        lambda: append_output(
            project, "plan#2.stdout", build_assistant_event(build_text_block("Resuming.")) + "\n"
        ),
        lambda: append_output(project, "plan#2.stderr", "resumed warn\n"),
        lambda: fall_back(project),
        lambda: append_output(
            project,
            "plan#2.stdout",
            build_assistant_event(build_text_block("Starting over.")) + "\n",
        ),
        lambda: append_events(project, *PLAN_2_ENDED_AFTER_FALLBACK_EVENTS),
    )


FOLLOWED_FALLBACK_OUTPUT = """plan#2
started  2026-08-31T12:01:31+02:00  resumed plan#1

── input ──
issue #5

── stdout ──
Resuming.
FALLBACK → fresh spawn  boom
Starting over.

fallback 2026-08-31T12:01:35+02:00  boom
ended    2026-08-31T12:01:40+02:00  9s
cost     $0.10  spent $1.02
session  plan-2

── permission denials ──
(none)

── outcome ──
done → checks

── handoff ──
(none)

"""
FOLLOWED_FALLBACK_STDERR = "resumed warn\nFALLBACK → fresh spawn\n"


def test_show_node_follow_attached_before_a_fallback_prints_both_spawns_and_the_markers(
    dev_project: Path,
    capsys: pytest.CaptureFixture[str],
    queue_actions: Callable[..., None],
    hold_run_lock: RunLockHolder,
) -> None:
    write_record(dev_project, RESUMED_PLAN_2_EVENTS, {"checks"})
    hold_run_lock(dev_project)
    queue_fallback_actions(dev_project, queue_actions)
    assert main(["show-node", "plan#2", "--follow"]) == 0
    assert capsys.readouterr() == (FOLLOWED_FALLBACK_OUTPUT, FOLLOWED_FALLBACK_STDERR)


def write_record_after_the_fallback(project: Path, hold_run_lock: RunLockHolder) -> None:
    """Write the record of a node run whose fresh spawn has not written yet."""
    write_record(
        project,
        [*RESUMED_PLAN_2_EVENTS, build_event("fallback", 95, node="plan#2", error="boom")],
        {"checks"},
        {
            "plan#2.resume.stdout": build_assistant_event(build_text_block("Resuming.")) + "\n",
            "plan#2.resume.stderr": "resumed warn\n",
        },
    )
    hold_run_lock(project)


def queue_fresh_spawn_actions(project: Path, queue_actions: Callable[..., None]) -> None:
    """Queue the fresh spawn's output and the events that end the node run."""
    queue_actions(
        lambda: append_output(
            project,
            "plan#2.stdout",
            build_assistant_event(build_text_block("Starting over.")) + "\n",
        ),
        lambda: append_events(project, *PLAN_2_ENDED_AFTER_FALLBACK_EVENTS),
    )


def test_show_node_follow_attached_after_a_fallback_prints_the_same_output(
    dev_project: Path,
    capsys: pytest.CaptureFixture[str],
    queue_actions: Callable[..., None],
    hold_run_lock: RunLockHolder,
) -> None:
    write_record_after_the_fallback(dev_project, hold_run_lock)
    queue_fresh_spawn_actions(dev_project, queue_actions)
    assert main(["show-node", "plan#2", "--follow"]) == 0
    assert capsys.readouterr() == (FOLLOWED_FALLBACK_OUTPUT, FOLLOWED_FALLBACK_STDERR)


def test_show_node_follow_on_an_ended_node_run_that_fell_back_prints_the_same_output(
    dev_project: Path, capsys: pytest.CaptureFixture[str], hold_run_lock: RunLockHolder
) -> None:
    write_record_after_the_fallback(dev_project, hold_run_lock)
    append_output(
        dev_project,
        "plan#2.stdout",
        build_assistant_event(build_text_block("Starting over.")) + "\n",
        *PLAN_2_ENDED_AFTER_FALLBACK_EVENTS,
    )
    assert main(["show-node", "plan#2", "--follow"]) == 0
    followed_output = capsys.readouterr()
    assert main(["show-node", "plan#2"]) == 0
    assert followed_output == capsys.readouterr()


def test_with_nodes_follow_attached_before_a_fallback_prints_both_spawns_output(
    dev_project: Path,
    capsys: pytest.CaptureFixture[str],
    queue_actions: Callable[..., None],
    hold_run_lock: RunLockHolder,
) -> None:
    write_record(dev_project, RESUMED_PLAN_2_EVENTS, {"checks"})
    hold_run_lock(dev_project)
    queue_fallback_actions(dev_project, queue_actions)
    assert main(["show-journal", "--with-nodes", "--follow"]) == 0
    assert FALLBACK_WITH_NODES_LINES in capsys.readouterr().out


def test_with_nodes_follow_attached_after_a_fallback_prints_the_same_lines(
    dev_project: Path,
    capsys: pytest.CaptureFixture[str],
    queue_actions: Callable[..., None],
    hold_run_lock: RunLockHolder,
) -> None:
    write_record_after_the_fallback(dev_project, hold_run_lock)
    queue_fresh_spawn_actions(dev_project, queue_actions)
    assert main(["show-journal", "--with-nodes", "--follow"]) == 0
    assert FALLBACK_WITH_NODES_LINES in capsys.readouterr().out

"""Tests for show-journal, read from a hand-written run record."""

import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tests.helpers import (
    AT_PLAN_2_EVENTS,
    EMPTY_STATE_ERROR,
    ENDED_EVENTS,
    FAILED_EVENTS,
    FAILURE_OUTCOME_EVENTS,
    FALLBACK_EVENTS,
    FALLBACK_WITH_NODES_LINES,
    FAN_ESCALATION_EVENTS,
    IN_PROGRESS_EVENTS,
    INTERRUPTED_EVENTS,
    JOURNAL_ENDED_OUTPUT,
    LIMITED_EVENTS,
    PARKED_EVENTS,
    PLAN_1_STARTED_EVENTS,
    PLAN_2_ENDED_EVENTS,
    PLAN_STDOUT,
    PLAN_TRANSCRIPT,
    RESUMED_EVENTS,
    UNMATCHED_SESSION_EVENTS,
    RunLockHolder,
    build_assistant_event,
    build_end_event,
    build_event,
    build_start_event,
    build_text_block,
    create_run_record,
    find_run_record,
    write_record,
    write_state,
    write_workflow,
)
from workgraph.cli import main
from workgraph.run import LOCK_FILE, RUN_STATE_DIR, STATE_FILE
from workgraph.view import show


def test_lists_every_event_with_its_local_time(
    dev_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_record(dev_project, ENDED_EVENTS, {"checks"})
    assert main(["show-journal"]) == 0
    assert capsys.readouterr().out == JOURNAL_ENDED_OUTPUT


def test_a_skipped_mount_renders_its_name_and_its_source(
    dev_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run_event, *later_events = ENDED_EVENTS
    write_record(
        dev_project,
        [run_event, build_event("mount_skipped", 0, mount="tree", source="@tree"), *later_events],
        {"checks"},
    )
    run_line, *later_lines = JOURNAL_ENDED_OUTPUT.splitlines(keepends=True)
    assert main(["show-journal"]) == 0
    assert capsys.readouterr().out == (
        run_line
        + "2026-08-31T12:00:00+02:00  mount 'tree' skipped: @tree is missing\n"
        + "".join(later_lines)
    )


def test_a_skipped_variable_renders_its_entry_its_variable_and_its_source(
    dev_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run_event, *later_events = ENDED_EVENTS
    write_record(
        dev_project,
        [
            run_event,
            build_event(
                "variable_skipped", 0, entry="token", variable="WG_TOKEN", source="WG_MISSING"
            ),
            *later_events,
        ],
        {"checks"},
    )
    run_line, *later_lines = JOURNAL_ENDED_OUTPUT.splitlines(keepends=True)
    assert main(["show-journal"]) == 0
    assert capsys.readouterr().out == (
        run_line
        + "2026-08-31T12:00:00+02:00  variable WG_TOKEN of 'token' skipped:"
        + " host variable WG_MISSING is not set\n"
        + "".join(later_lines)
    )


@pytest.mark.parametrize(
    ("node_run", "rendered_line"),
    [
        pytest.param(
            "plan#1",
            "leftover container workgraph-0123456789abcdef of plan#1 removed",
            id="with-node-run",
        ),
        pytest.param(
            None, "leftover container workgraph-0123456789abcdef removed", id="without-node-run"
        ),
    ],
)
def test_a_removed_container_renders_its_name_and_its_node_run_when_it_has_one(
    dev_project: Path,
    capsys: pytest.CaptureFixture[str],
    node_run: str | None,
    rendered_line: str,
) -> None:
    run_event, *later_events = ENDED_EVENTS
    write_record(
        dev_project,
        [
            run_event,
            build_event(
                "container_removed", 0, container="workgraph-0123456789abcdef", node_run=node_run
            ),
            *later_events,
        ],
        {"checks"},
    )
    run_line, *later_lines = JOURNAL_ENDED_OUTPUT.splitlines(keepends=True)
    assert main(["show-journal"]) == 0
    assert capsys.readouterr().out == (
        run_line + f"2026-08-31T12:00:00+02:00  {rendered_line}\n" + "".join(later_lines)
    )


def test_a_network_denial_renders_the_node_name_and_the_target(
    dev_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run_event, *later_events = ENDED_EVENTS
    write_record(
        dev_project,
        [
            run_event,
            build_event("network_denied", 0, node="plan#1", host="www.iana.org", port=443),
            *later_events,
        ],
        {"checks"},
    )
    run_line, *later_lines = JOURNAL_ENDED_OUTPUT.splitlines(keepends=True)
    assert main(["show-journal"]) == 0
    assert capsys.readouterr().out == (
        run_line
        + "2026-08-31T12:00:00+02:00  node 'plan': network denied www.iana.org:443\n"
        + "".join(later_lines)
    )


def test_an_outcome_named_failure_renders_as_an_outcome_and_an_execution_failure_as_a_failure(
    dev_project: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    write_record(dev_project, FAILURE_OUTCOME_EVENTS, set())
    assert main(["show-journal"]) == 0
    output = capsys.readouterr().out
    assert "  plan#1: failure → plan  30s  $0.42\n" in output
    assert "  plan#2: failure: node 'plan': agent exited with code 1  30s\n" in output
    monkeypatch.setenv("FORCE_COLOR", "1")
    assert main(["show-journal"]) == 0
    colored_output = capsys.readouterr().out
    assert "\x1b[0mplan#1: failure → plan\x1b[38;5;248m" in colored_output
    assert "\x1b[31mfailure: node 'plan': agent exited with code 1\x1b[0m" in colored_output


@pytest.mark.parametrize(
    ("events", "last_line"),
    [
        (FAILED_EVENTS, "2026-08-31T12:00:31+02:00  failure at plan · spent 30s · $0.42"),
        (
            [
                *PLAN_2_ENDED_EVENTS,
                build_event(
                    "stop",
                    100,
                    reason="escalation",
                    node="checks",
                    spent_time=99,
                    spent_cost=1.0213,
                    message="node 'checks' reached its visit limit of 2 and has no LIMIT transition",
                ),
            ],
            "2026-08-31T12:01:40+02:00  escalation at checks · spent 1m39s · $1.02",
        ),
        (
            [
                *LIMITED_EVENTS,
                build_event(
                    "stop",
                    100,
                    reason="budget",
                    node="ship",
                    spent_time=99,
                    spent_cost=1.0213,
                    message="node 'ship': cost limit of 1 USD reached",
                ),
            ],
            "2026-08-31T12:01:40+02:00  budget at ship · spent 1m39s · $1.02",
        ),
    ],
)
def test_every_stop_reason_ends_on_the_stop_line(
    dev_project: Path,
    capsys: pytest.CaptureFixture[str],
    events: list[dict[str, Any]],
    last_line: str,
) -> None:
    write_record(dev_project, events, {"checks"})
    assert main(["show-journal"]) == 0
    assert capsys.readouterr().out.endswith(f"\n{last_line}\n")


def test_an_interrupted_stop_renders_its_own_spent_amounts(
    dev_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_record(dev_project, INTERRUPTED_EVENTS, {"checks"})
    assert main(["show-journal"]) == 0
    assert capsys.readouterr().out.endswith(
        "\n2026-08-31T12:02:40+02:00  interrupted at checks · spent 2m39s · $1.50\n"
    )


def test_a_resume_without_a_decision_lists_its_grants(
    dev_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_record(
        dev_project,
        [*FAILED_EVENTS, build_event("resume", 400, add_time=300.0, add_cost=0.5)],
        {"checks"},
    )
    write_state(dev_project, node="plan", spent_time=30, spent_cost=0.4213)
    assert main(["show-journal"]) == 0
    assert capsys.readouterr().out.endswith(
        "\n2026-08-31T12:06:40+02:00  resumed  +5m00s  +$0.50\n"
        + " " * len("2026-08-31T12:06:40+02:00  ")
        + "interrupted at plan · spent 30s · $0.42\n"
    )


def test_show_journal_rejects_an_unknown_event_kind(
    dev_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_record(dev_project, [ENDED_EVENTS[0], build_event("heartbeat", 1)], {"checks"})
    assert main(["show-journal"]) == 1
    assert capsys.readouterr().err == "unknown event kind: heartbeat\n"


def test_a_run_in_progress_ends_on_the_untimestamped_running_line(
    dev_project: Path, capsys: pytest.CaptureFixture[str], hold_run_lock: RunLockHolder
) -> None:
    write_record(dev_project, IN_PROGRESS_EVENTS, {"checks"})
    write_state(dev_project, node="checks", spent_time=99, spent_cost=1.0213)
    hold_run_lock(dev_project)
    assert main(["show-journal"]) == 0
    output = capsys.readouterr().out
    assert re.search(
        r"\n2026-08-31T12:01:41\+02:00  checks/lint#2: pass  1s\n"
        r" {27}running checks/test#2 \S+… · spent 1m39s · \$1\.02\n$",
        output,
    )


def test_an_interrupted_run_ends_on_the_interrupted_line(
    dev_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_record(dev_project, IN_PROGRESS_EVENTS, {"checks"})
    write_state(dev_project, node="checks", spent_time=99, spent_cost=1.0213)
    (dev_project / LOCK_FILE).touch()
    assert main(["show-journal"]) == 0
    assert capsys.readouterr().out.endswith(
        "\n"
        + " " * len("2026-08-31T12:06:40+02:00  ")
        + "interrupted at checks · spent 1m39s · $1.02\n"
    )


def test_a_run_interrupted_before_its_state_names_the_start_node(
    dev_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_record(dev_project, PARKED_EVENTS[:1], {"checks"})
    assert main(["show-journal"]) == 0
    assert capsys.readouterr().out.endswith(
        "\n" + " " * len("2026-08-31T12:00:00+02:00  ") + "interrupted at plan · spent 0s\n"
    )


def test_a_malformed_run_state_is_an_error(
    dev_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_record(dev_project, PARKED_EVENTS[:1], {"checks"})
    (dev_project / STATE_FILE).write_text("")
    assert main(["show-journal"]) == 1
    assert capsys.readouterr() == ("", EMPTY_STATE_ERROR)


WITH_NODES_OUTPUT = (
    """[workgraph#] 2026-08-31T12:00:00+02:00  run: observed "issue #5"
[workgraph#] 2026-08-31T12:00:01+02:00  plan#1: started
"""
    + "".join(f"[plan#1] {line}\n" for line in PLAN_TRANSCRIPT.splitlines())
    + """[workgraph#] 2026-08-31T12:00:31+02:00  plan#1: done → checks  30s  $0.42
[workgraph#] 2026-08-31T12:00:31+02:00  checks#1: started
[workgraph#] 2026-08-31T12:00:31+02:00  checks/lint#1: started
[workgraph#] 2026-08-31T12:00:31+02:00  checks/test#1: started
[checks/lint#1] All checks passed!
[checks/lint#1 stderr] warn: [x]
[workgraph#] 2026-08-31T12:00:33+02:00  checks/lint#1: pass  2s
[workgraph#] 2026-08-31T12:01:31+02:00  checks/test#1: failure: node 'test': agent reported an error  1m00s
[workgraph#] 2026-08-31T12:01:31+02:00  checks#1: fail → plan  1m00s
[workgraph#] 2026-08-31T12:01:31+02:00  plan#2: started
[plan#2] Working.
"""
)


@pytest.fixture
def in_progress_project(dev_project: Path, hold_run_lock: RunLockHolder) -> Path:
    """The run in progress at plan#2, with command and agent output on disk."""
    write_record(
        dev_project,
        AT_PLAN_2_EVENTS,
        {"checks"},
        {
            "lint#1.stdout": "All checks passed!\n",
            "lint#1.stderr": "warn: [x]\n",
            "plan#2.stdout": build_assistant_event(build_text_block("Working."))
            + '\n{"type": "assis',
        },
    )
    write_state(dev_project, node="plan", spent_time=90, spent_cost=0.9213)
    hold_run_lock(dev_project)
    return dev_project


def test_with_nodes_prints_each_node_run_output_before_its_end_line(
    in_progress_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["show-journal", "--with-nodes"]) == 0
    output = capsys.readouterr().out
    assert output.startswith(WITH_NODES_OUTPUT)
    assert re.fullmatch(
        r"\[workgraph#\] {28}running plan#2 \S+… · spent 1m30s · \$0\.92\n",
        output.removeprefix(WITH_NODES_OUTPUT),
    )


def test_with_nodes_splits_output_on_newlines_only(
    in_progress_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (find_run_record(in_progress_project) / "lint#1.stdout").write_text(
        "progress\rAll checks passed!\n"
    )
    assert main(["show-journal", "--with-nodes"]) == 0
    assert re.search(
        r"\n\[checks/lint#1\] progress\r?All checks passed!\n\[checks/lint#1 stderr\] ",
        capsys.readouterr().out,
    )


def test_with_nodes_raw_prints_the_stream_json_lines(
    in_progress_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["show-journal", "--with-nodes", "--raw"]) == 0
    output = capsys.readouterr().out
    assert f"[plan#1] {PLAN_STDOUT.splitlines()[0]}\n" in output
    assert '[plan#2] {"type": "assis\n' in output


def test_with_nodes_prints_an_interrupted_node_run_output_before_the_resume_line(
    dev_project: Path, capsys: pytest.CaptureFixture[str], hold_run_lock: RunLockHolder
) -> None:
    write_record(
        dev_project,
        [
            *PLAN_1_STARTED_EVENTS,
            build_event("resume", 40, add_time=300.0),
            build_start_event("plan#2", 40, kind="agent", harness="claude"),
        ],
        {"checks"},
        {"plan#1.stdout": 'Working.\n{"type": "assis'},
    )
    hold_run_lock(dev_project)
    assert main(["show-journal", "--with-nodes", "--raw"]) == 0
    assert (
        '[plan#1] Working.\n[plan#1] {"type": "assis\n'
        "[workgraph#] 2026-08-31T12:00:40+02:00  resumed  +5m00s\n"
        "[workgraph#] 2026-08-31T12:00:40+02:00  plan#2: started\n"
        "[workgraph#] " in capsys.readouterr().out
    )


def test_with_nodes_reports_a_missing_output_file(
    dev_project: Path, capsys: pytest.CaptureFixture[str], hold_run_lock: RunLockHolder
) -> None:
    write_record(dev_project, IN_PROGRESS_EVENTS, {"checks"})
    hold_run_lock(dev_project)
    output_path = find_run_record(dev_project) / "test#2.stdout"
    output_path.unlink()
    assert main(["show-journal", "--with-nodes"]) == 1
    assert capsys.readouterr().err == f"no output file {output_path}\n"


@pytest.mark.parametrize(
    ("state_names_a_run_record", "journal_text"),
    [
        pytest.param(False, None, id="no-state"),
        pytest.param(True, None, id="no-journal"),
        pytest.param(True, "", id="empty-journal"),
    ],
)
def test_no_run_is_an_error(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    state_names_a_run_record: bool,
    journal_text: str | None,
) -> None:
    monkeypatch.setattr(show, "RUN_START_WAIT_SECONDS", 0)
    (project / RUN_STATE_DIR).mkdir(parents=True)
    if state_names_a_run_record:
        run_record = create_run_record()
        if journal_text is not None:
            (run_record / "journal.jsonl").write_text(journal_text)
        write_state(project, node="plan", run_record=str(run_record))
    assert main(["show-journal"]) == 1
    assert capsys.readouterr() == ("", "no run in .\n")


@pytest.mark.parametrize("extra_arguments", [[], ["--follow"]])
def test_show_journal_waits_for_the_journal_of_a_starting_run(
    dev_project: Path,
    capsys: pytest.CaptureFixture[str],
    queue_actions: Callable[..., None],
    extra_arguments: list[str],
) -> None:
    queue_actions(lambda: write_record(dev_project, ENDED_EVENTS, {"checks"}))
    assert main(["show-journal", *extra_arguments]) == 0
    assert capsys.readouterr() == (JOURNAL_ENDED_OUTPUT, "")


def test_colors_on_a_terminal(
    dev_project: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FORCE_COLOR", "1")
    write_record(dev_project, ENDED_EVENTS, {"checks"})
    assert main(["show-journal"]) == 0
    output = capsys.readouterr().out
    assert (
        "\x1b[38;5;248m2026-08-31T12:00:01+02:00  \x1b[0m\x1b[38;5;248mplan#1: started\x1b[0m"
        in output
    )
    assert 'run: observed "issue #5"\n' in output
    assert "\x1b[0mchecks/lint#1: \x1b[32mpass\x1b[0m" in output
    assert "\x1b[33mchecks: LIMIT → ship\x1b[0m" in output
    assert "\x1b[31mship: reject\x1b[0m" in output
    assert "\x1b[32mship: accept\x1b[0m" in output
    assert "\x1b[1;33mparked at ship: Ship it?\x1b[0m" in output
    assert "\x1b[32mEND\x1b[0m" in output
    assert "plan#1: done → checks\x1b[38;5;248m  30s" in output


@pytest.mark.parametrize(
    ("events", "start_line"),
    [
        # plan#2 ends with the session it resumed; the line still names the earlier node run.
        (RESUMED_EVENTS, "plan#2: started  resumed plan#1"),
        (UNMATCHED_SESSION_EVENTS, "plan#2: started  resumed lost-1"),
    ],
)
def test_a_resumed_node_run_names_its_predecessor_on_its_start_line(
    dev_project: Path,
    capsys: pytest.CaptureFixture[str],
    events: list[dict[str, Any]],
    start_line: str,
) -> None:
    write_record(dev_project, events, {"checks"})
    assert main(["show-journal"]) == 0
    assert f"\n2026-08-31T12:01:31+02:00  {start_line}\n" in capsys.readouterr().out


def test_sessions_and_a_fallback_leave_the_status_unchanged(
    dev_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_record(dev_project, PARKED_EVENTS, {"checks"})
    write_state(dev_project, node="ship", spent_time=3770, spent_cost=2.27)
    assert main(["status"]) == 0
    plain_output = capsys.readouterr().out
    write_record(dev_project, FALLBACK_EVENTS, {"checks"})
    write_state(dev_project, node="ship", spent_time=3770, spent_cost=2.27)
    assert main(["status"]) == 0
    assert capsys.readouterr().out == plain_output


def test_a_fallback_prints_its_line_between_the_start_and_the_end(
    dev_project: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FORCE_COLOR", "1")
    write_record(dev_project, FALLBACK_EVENTS, {"checks"})
    assert main(["show-journal"]) == 0
    assert (
        "plan#2: started  resumed plan#1\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T12:01:35+02:00  \x1b[0m"
        "\x1b[33mplan#2: FALLBACK → fresh spawn\x1b[0m\x1b[38;5;248m  boom\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T12:01:40+02:00  \x1b[0mplan#2: done → checks"
    ) in capsys.readouterr().out


def test_with_nodes_prints_both_spawns_output_around_the_fallback_marker(
    dev_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_record(
        dev_project,
        FALLBACK_EVENTS,
        {"checks"},
        {
            "plan#2.resume.stdout": build_assistant_event(build_text_block("Resuming.")) + "\n",
            "plan#2.resume.stderr": "resumed warn\n",
            "plan#2.stdout": build_assistant_event(build_text_block("Starting over.")) + "\n",
        },
    )
    assert main(["show-journal", "--with-nodes"]) == 0
    assert FALLBACK_WITH_NODES_LINES in capsys.readouterr().out


START_HEAD = "a" * 40
END_HEAD = "b" * 40
COMMITTING_CHECK_EVENTS = [
    build_event("run", 0, workflow="loop", input="issue #5", start="check"),
    build_start_event("check#1", 1, kind="command", head=START_HEAD),
    build_end_event(
        "check#1",
        3,
        outcome="pass",
        target="END",
        cost=0,
        spent_time=2,
        spent_cost=0,
        head=END_HEAD,
    ),
    build_event("stop", 3, reason="end", node="check", spent_time=2, spent_cost=0),
]


@pytest.mark.parametrize(
    ("start_fields", "end_fields", "end_text"),
    [
        (
            {"head": START_HEAD},
            {"outcome": "done", "target": "checks", "head": END_HEAD},
            "plan#1: done → checks  30s  $0.42  aaaaaaa..bbbbbbb",
        ),
        (
            {"head": START_HEAD},
            {"failure": "node 'plan': agent reported an error", "head": END_HEAD},
            "plan#1: failure: node 'plan': agent reported an error  30s  aaaaaaa..bbbbbbb",
        ),
        (
            {"head": START_HEAD},
            {"outcome": "done", "target": "checks", "head": START_HEAD},
            "plan#1: done → checks  30s  $0.42",
        ),
        (
            {},
            {"outcome": "done", "target": "checks", "head": END_HEAD},
            "plan#1: done → checks  30s  $0.42",
        ),
        (
            {"head": START_HEAD},
            {"outcome": "done", "target": "checks"},
            "plan#1: done → checks  30s  $0.42",
        ),
    ],
    ids=["committed", "failure", "equal heads", "no start head", "no end head"],
)
def test_an_end_row_shows_the_head_range_when_the_heads_differ(
    dev_project: Path,
    capsys: pytest.CaptureFixture[str],
    start_fields: dict[str, Any],
    end_fields: dict[str, str],
    end_text: str,
) -> None:
    write_record(
        dev_project,
        [
            ENDED_EVENTS[0],
            build_start_event("plan#1", 1, kind="agent", harness="claude", **start_fields),
            build_end_event("plan#1", 31, cost=0.42, spent_time=30, spent_cost=0.42, **end_fields),
            build_event(
                "stop",
                31,
                reason="failure",
                node="plan",
                spent_time=30,
                spent_cost=0.42,
                message="node 'plan': agent reported an error",
            ),
        ],
        {"checks"},
    )
    assert main(["show-journal"]) == 0
    assert f"\n2026-08-31T12:00:31+02:00  {end_text}\n" in capsys.readouterr().out


def test_a_command_node_run_that_commits_shows_its_head_range(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_record(project, COMMITTING_CHECK_EVENTS, set())
    assert main(["show-journal"]) == 0
    assert capsys.readouterr().out == (
        '2026-08-31T12:00:00+02:00  run: loop "issue #5"\n'
        "2026-08-31T12:00:01+02:00  check#1: started\n"
        "2026-08-31T12:00:03+02:00  check#1: pass → END  2s  aaaaaaa..bbbbbbb\n"
        "2026-08-31T12:00:03+02:00  END · spent 2s\n"
    )


def test_with_nodes_shows_the_head_range_on_the_end_row(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_record(project, COMMITTING_CHECK_EVENTS, set())
    assert main(["show-journal", "--with-nodes"]) == 0
    assert (
        "[workgraph#] 2026-08-31T12:00:03+02:00  check#1: pass → END  2s  aaaaaaa..bbbbbbb\n"
        in capsys.readouterr().out
    )


def test_with_nodes_prints_a_skipped_mount_as_a_workgraph_line(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run_event, *later_events = COMMITTING_CHECK_EVENTS
    write_record(
        project,
        [run_event, build_event("mount_skipped", 0, mount="tree", source="@tree"), *later_events],
        set(),
    )
    assert main(["show-journal", "--with-nodes"]) == 0
    assert capsys.readouterr().out == (
        '[workgraph#] 2026-08-31T12:00:00+02:00  run: loop "issue #5"\n'
        "[workgraph#] 2026-08-31T12:00:00+02:00  mount 'tree' skipped: @tree is missing\n"
        "[workgraph#] 2026-08-31T12:00:01+02:00  check#1: started\n"
        "[workgraph#] 2026-08-31T12:00:03+02:00  check#1: pass → END  2s  aaaaaaa..bbbbbbb\n"
        "[workgraph#] 2026-08-31T12:00:03+02:00  END · spent 2s\n"
    )


def test_the_head_range_is_grey_on_a_terminal(
    project: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FORCE_COLOR", "1")
    write_record(project, COMMITTING_CHECK_EVENTS, set())
    assert main(["show-journal"]) == 0
    assert "\x1b[38;5;248m  aaaaaaa..bbbbbbb\x1b[0m" in capsys.readouterr().out


def test_a_fan_out_escalation_renders_the_map_end_and_the_stop(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "escalating_fan")
    write_record(project, FAN_ESCALATION_EVENTS, {"checks"})
    assert main(["show-journal"]) == 0
    assert (
        capsys.readouterr().out
        == """\
2026-08-31T12:00:00+02:00  run: escalating_fan "issue #9"
2026-08-31T12:00:01+02:00  checks#1: started
2026-08-31T12:00:01+02:00  checks/review#1: started
2026-08-31T12:00:01+02:00  checks/lint#1: started
2026-08-31T12:00:03+02:00  checks/lint#1: pass  2s
2026-08-31T12:00:31+02:00  checks/review#1: stale → ESCALATE  30s  $0.42
2026-08-31T12:00:31+02:00  checks#1: escalation at review  30s
2026-08-31T12:00:31+02:00  escalation at review · spent 30s · $0.42
"""
    )


def test_a_fan_out_escalation_is_bold_yellow_on_a_terminal(
    project: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FORCE_COLOR", "1")
    write_workflow(project, "escalating_fan")
    write_record(project, FAN_ESCALATION_EVENTS, {"checks"})
    assert main(["show-journal"]) == 0
    assert capsys.readouterr().out == (
        '\x1b[38;5;248m2026-08-31T12:00:00+02:00  \x1b[0mrun: escalating_fan "issue #9"\n'
        "\x1b[38;5;248m2026-08-31T12:00:01+02:00  \x1b[0m\x1b[38;5;248mchecks#1: started\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T12:00:01+02:00  \x1b[0m"
        "\x1b[38;5;248mchecks/review#1: started\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T12:00:01+02:00  \x1b[0m"
        "\x1b[38;5;248mchecks/lint#1: started\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T12:00:03+02:00  \x1b[0m"
        "checks/lint#1: \x1b[32mpass\x1b[0m\x1b[38;5;248m  2s\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T12:00:31+02:00  \x1b[0m"
        "checks/review#1: stale → ESCALATE\x1b[38;5;248m  30s\x1b[0m\x1b[38;5;248m  $0.42\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T12:00:31+02:00  \x1b[0m"
        "checks#1: \x1b[1;33mescalation at review\x1b[0m\x1b[38;5;248m  30s\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T12:00:31+02:00  \x1b[0m"
        "\x1b[1;33mescalation at review\x1b[0m\x1b[1;38;5;248m · spent 30s · $0.42\x1b[0m\n"
    )

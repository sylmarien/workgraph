"""Tests for show-journal --graph, read from a hand-written run record."""

import contextlib
import os
import pty
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tests.helpers import (
    AT_CHECKS_2_EVENTS,
    CHECKS_2_CUT_BY_RESUME_EVENTS,
    CHECKS_2_CUT_EVENTS,
    CHECKS_2_ENDED_EVENTS,
    EMPTY_STATE_ERROR,
    ENDED_EVENTS,
    FAILED_EVENTS,
    FAILURE_OUTCOME_EVENTS,
    FALLBACK_EVENTS,
    FAN_ESCALATION_EVENTS,
    IN_PROGRESS_EVENTS,
    INTERRUPTED_EVENTS,
    INTERRUPTED_PR_RESUMED_EVENTS,
    LIMITED_EVENTS,
    PARKED_EVENTS,
    PLAN_2_ENDED_EVENTS,
    RESUMED_EVENTS,
    UNMATCHED_SESSION_EVENTS,
    RunLockHolder,
    append_events,
    build_end_event,
    build_event,
    build_start_event,
    find_event_index,
    write_record,
    write_state,
    write_workflow,
)
from workgraph.cli import main
from workgraph.run import LOCK_FILE, STATE_FILE
from workgraph.view import graph, show

GRAPH_ENDED_OUTPUT = """◇ plan#1    30s  $0.42
│ done
✗ checks#1  1m00s ─────┬ ✓ lint#1  2s  pass
│ fail                 └ ✗ test#1  1m00s  $0.50  failure
◇ plan#2    9s  $0.10
│ done
┆ checks → LIMIT
⬡ ship      1m40s
│ reject
◇ plan#3    30s  $0.50
│ done
✓ checks#2  1h00m ─────┬ ✓ lint#2  1s  pass
│ pass                 └ ◇ test#2  1h00m  $0.75  pass
⬡ ship      2m50s
│ accept
◇ pr#1      10s  $0.20
│ done
END

run: observed "issue #5" · spent 1h02m · $2.47 · END
"""


def test_ended_run_draws_the_chain_with_costs_and_the_header(
    dev_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_record(dev_project, ENDED_EVENTS, {"checks"})
    assert main(["show-journal", "--graph"]) == 0
    output = capsys.readouterr().out
    assert output == GRAPH_ENDED_OUTPUT
    assert "\x1b" not in output


def test_the_graph_draws_no_row_for_a_skipped_mount(
    dev_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run_event, *later_events = ENDED_EVENTS
    write_record(
        dev_project,
        [run_event, build_event("mount_skipped", 0, mount="tree", source="@tree"), *later_events],
        {"checks"},
    )
    assert main(["show-journal", "--graph"]) == 0
    assert capsys.readouterr() == (GRAPH_ENDED_OUTPUT, "")


def test_show_graph_waits_for_the_journal_of_a_starting_run(
    dev_project: Path,
    capsys: pytest.CaptureFixture[str],
    queue_actions: Callable[..., None],
) -> None:
    queue_actions(lambda: write_record(dev_project, ENDED_EVENTS, {"checks"}))
    assert main(["show-journal", "--graph"]) == 0
    assert capsys.readouterr() == (GRAPH_ENDED_OUTPUT, "")


def test_the_graph_ignores_the_heads(dev_project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    head_by_event_kind = {"start": "a" * 40, "end": "b" * 40}
    events_with_heads = [
        {**event, "head": head_by_event_kind[event["event"]]}
        if event["event"] in head_by_event_kind and not event["node"].startswith("checks#")
        else event
        for event in ENDED_EVENTS
    ]
    write_record(dev_project, events_with_heads, {"checks"})
    assert main(["show-journal", "--graph"]) == 0
    assert capsys.readouterr().out == GRAPH_ENDED_OUTPUT


def test_a_parked_run_shows_the_gate_waiting(
    dev_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_record(dev_project, PARKED_EVENTS, {"checks"})
    assert main(["show-journal", "--graph"]) == 0
    output = capsys.readouterr().out
    assert re.search(
        r'\n\nrun: observed "issue #5" · spent 1m39s · \$1\.02 · parked at ship for \S+: Ship it\?\n$',
        output,
    )
    assert re.search(r"\n⬡ ship {6}parked \S+\n\n", output)


GRAPH_IN_PROGRESS_OUTPUT = """◇ plan#1    30s  $0.42
│ done
✗ checks#1  1m00s ─────┬ ✓ lint#1  2s  pass
│ fail                 └ ✗ test#1  1m00s  $0.50  failure
◇ plan#2    9s  $0.10
│ done
◆ checks#2  20s… ──────┬ ✓ lint#2  1s  pass
                       └ ◆ test#2  20s…

run: observed "issue #5" · spent 1m59s · $1.02 · running checks#2 20s…
"""


def test_a_run_in_progress_shows_the_current_rows_and_the_running_header(
    dev_project: Path,
    frozen_clock: None,
    capsys: pytest.CaptureFixture[str],
    hold_run_lock: RunLockHolder,
) -> None:
    write_record(dev_project, IN_PROGRESS_EVENTS, {"checks"})
    hold_run_lock(dev_project)
    assert main(["show-journal", "--graph"]) == 0
    output = capsys.readouterr().out
    assert output == GRAPH_IN_PROGRESS_OUTPUT
    assert output.splitlines()[-1] == (
        'run: observed "issue #5" · spent 1m59s · $1.02 · running checks#2 20s…'
    )


def test_a_failed_run_ends_on_the_failure_row(
    dev_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_record(dev_project, FAILED_EVENTS, {"checks"})
    assert main(["show-journal", "--graph"]) == 0
    assert capsys.readouterr().out == (
        "✗ plan#1  30s  $0.42\n"
        "✗ failure: node 'plan': agent exited with code 1\n"
        "\n"
        'run: observed "issue #5" · spent 30s · $0.42 · failure at plan\n'
    )


def test_an_outcome_named_failure_draws_an_edge_row_and_an_execution_failure_ends_the_chain(
    dev_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_record(dev_project, FAILURE_OUTCOME_EVENTS, set())
    assert main(["show-journal", "--graph"]) == 0
    assert capsys.readouterr().out == (
        "◇ plan#1  30s  $0.42\n"
        "│ failure\n"
        "✗ plan#2  30s  $0.10\n"
        "✗ failure: node 'plan': agent exited with code 1\n"
        "\n"
        'run: observed "issue #5" · spent 1m00s · $0.52 · failure at plan\n'
    )


def test_each_failure_row_reads_the_message_of_its_own_stop(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "broken", {"nodes.check.command": "./fixit"})
    assert main(["run", "broken", "input"]) == 2
    write_workflow(project, "broken", {"nodes.check.command": "./fixup"})
    assert main(["resume"]) == 2
    capsys.readouterr()
    assert main(["show-journal"]) == 0
    journal_output = capsys.readouterr().out
    messages = [
        f"node 'check': spawn failure: [Errno 2] No such file or directory: '{command}'"
        for command in ("./fixit", "./fixup")
    ]
    for index, message in enumerate(messages, start=1):
        assert f"  check#{index}: failure: {message}  " in journal_output
    assert main(["show-journal", "--graph"]) == 0
    failure_rows = [
        line
        for line in capsys.readouterr().out.splitlines()
        if line.startswith(f"{graph.GLYPH_FAIL} failure: ")
    ]
    assert failure_rows == [f"{graph.GLYPH_FAIL} failure: {message}" for message in messages]


def test_an_escalation_ends_on_the_warn_row(
    dev_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_record(
        dev_project,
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
        {"checks"},
    )
    assert main(["show-journal", "--graph"]) == 0
    output = capsys.readouterr().out
    assert output.endswith(
        "\n⚠ escalation at checks\n\n"
        'run: observed "issue #5" · spent 1m39s · $1.02 · escalation at checks\n'
    )


def test_a_recorded_interrupt_ends_on_the_warn_row(
    dev_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_record(dev_project, INTERRUPTED_EVENTS, {"checks"})
    assert main(["show-journal", "--graph"]) == 0
    output = capsys.readouterr().out
    assert output.endswith(
        "\n⚠ interrupted at checks\n\n"
        'run: observed "issue #5" · spent 2m39s · $1.50 · interrupted at checks\n'
    )


def test_an_interrupted_run_names_its_node_and_drops_the_running_durations(
    dev_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_record(
        dev_project,
        [
            *PLAN_2_ENDED_EVENTS,
            build_start_event("checks#2", 100, kind="map"),
            build_start_event("lint#2", 100, kind="command", map="checks"),
        ],
        {"checks"},
    )
    write_state(dev_project, node="checks", spent_time=99, spent_cost=1.0213)
    (dev_project / LOCK_FILE).touch()
    assert main(["show-journal", "--graph"]) == 0
    output = capsys.readouterr().out
    assert re.search(
        r"\n◆ checks#2 +─+ ◆ lint#2\n\n"
        r'run: observed "issue #5" · spent 1m39s · \$1\.02 · interrupted at checks\n$',
        output,
    )


def test_a_run_interrupted_before_its_state_names_the_start_node(
    dev_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_record(dev_project, PARKED_EVENTS[:1], {"checks"})
    assert main(["show-journal", "--graph"]) == 0
    assert (
        capsys.readouterr().out == '\nrun: observed "issue #5" · spent 0s · interrupted at plan\n'
    )


def test_a_malformed_run_state_is_an_error(
    dev_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_record(dev_project, PARKED_EVENTS[:1], {"checks"})
    (dev_project / STATE_FILE).write_text("")
    assert main(["show-journal", "--graph"]) == 1
    assert capsys.readouterr() == ("", EMPTY_STATE_ERROR)


def test_a_grant_only_resume_draws_a_resumed_edge(
    dev_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    budget_stop = build_event(
        "stop",
        100,
        reason="budget",
        node="ship",
        spent_time=99,
        spent_cost=1.0213,
        message="node 'ship': cost limit of 1 USD reached",
    )
    write_record(
        dev_project,
        [*LIMITED_EVENTS, budget_stop, build_event("resume", 400, add_cost=1.0)],
        {"checks"},
    )
    write_state(dev_project, node="ship", spent_time=99, spent_cost=1.0213)
    assert main(["show-journal", "--graph"]) == 0
    assert capsys.readouterr().out.endswith(
        "\n⚠ budget at ship\n│ resumed\n\n"
        'run: observed "issue #5" · spent 1m39s · $1.02 · interrupted at ship\n'
    )


def test_colors_on_a_terminal(
    dev_project: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FORCE_COLOR", "1")
    write_record(dev_project, ENDED_EVENTS, {"checks"})
    assert main(["show-journal", "--graph"]) == 0
    output = capsys.readouterr().out
    assert "\x1b[31m✗ checks#1\x1b[0m" in output
    assert "\x1b[32m✓ checks#2\x1b[0m" in output
    assert "\x1b[38;5;248m│ \x1b[0m\x1b[31mfail\x1b[0m" in output
    assert "\x1b[38;5;248m│ \x1b[0mdone" in output
    assert "\x1b[38;5;248m└ \x1b[0m◇ test#2" in output
    assert "\x1b[33m┆ checks → LIMIT\x1b[0m" in output
    assert "\x1b[31m⬡ ship    \x1b[0m" in output
    assert "\x1b[32m⬡ ship    \x1b[0m" in output
    assert "\x1b[32mEND\x1b[0m" in output
    assert "\x1b[38;5;248m  $0.42\x1b[0m" in output


def test_graph_follow_without_a_terminal_is_an_error(
    dev_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_record(dev_project, ENDED_EVENTS, {"checks"})
    assert main(["show-journal", "--graph", "--follow"]) == 1
    assert capsys.readouterr().err == "--graph --follow needs a terminal\n"


def run_on_pty(argv: list[str]) -> tuple[int, str]:
    """Run main with stdout on a pseudo-terminal; return the exit code and the terminal output."""
    parent_fd, child_fd = pty.openpty()
    with os.fdopen(child_fd, "w") as stdout, contextlib.redirect_stdout(stdout):
        exit_code = main(argv)
    terminal_output = b""
    while True:
        try:
            chunk = os.read(parent_fd, 65536)
        except OSError:
            break
        if not chunk:
            break
        terminal_output += chunk
    os.close(parent_fd)
    return exit_code, terminal_output.decode()


def split_frames(follow_output: str) -> list[str]:
    """Split the follow output into frames, each stripped of escape codes."""
    assert follow_output.startswith("\x1b[2J")
    plain_frames = [
        re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", frame).replace("\r", "")
        for frame in follow_output.split("\x1b[H")
    ]
    assert plain_frames[0] == ""
    return plain_frames[1:]


@pytest.fixture
def one_poll_per_frame(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make every redraw poll the journal, so one queued action advances one frame."""
    monkeypatch.setattr(graph, "REDRAW_INTERVAL", show.POLL_INTERVAL)


def test_graph_follow_advances_the_current_row_and_ends_on_the_punctual_output(
    dev_project: Path,
    capsys: pytest.CaptureFixture[str],
    queue_actions: Callable[..., None],
    one_poll_per_frame: None,
    monkeypatch: pytest.MonkeyPatch,
    hold_run_lock: RunLockHolder,
) -> None:
    monkeypatch.setenv("COLORTERM", "truecolor")
    write_record(dev_project, AT_CHECKS_2_EVENTS, {"checks"})
    hold_run_lock(dev_project)
    queue_actions(
        lambda: None,
        lambda: append_events(dev_project, *CHECKS_2_ENDED_EVENTS),
    )
    exit_code, output = run_on_pty(["show-journal", "--graph", "--follow"])
    assert exit_code == 0
    frames = split_frames(output)
    assert len(frames) == 3
    assert "◆ checks#2" in frames[0]
    # The current glyph fades: frame pulses 0 and 0.25 give distinct grey levels.
    assert "38;2;175;175;175" in output.split("\x1b[H")[1]
    assert "38;2;255;255;255" in output.split("\x1b[H")[2]
    assert main(["show-journal", "--graph"]) == 0
    assert frames[-1] == capsys.readouterr().out


def test_graph_follow_redraws_between_polls(
    dev_project: Path,
    queue_actions: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    hold_run_lock: RunLockHolder,
) -> None:
    monkeypatch.setattr(graph, "REDRAW_INTERVAL", show.POLL_INTERVAL / 2)
    write_record(dev_project, AT_CHECKS_2_EVENTS, {"checks"})
    hold_run_lock(dev_project)
    queue_actions(
        lambda: append_events(dev_project, *CHECKS_2_ENDED_EVENTS),
        lambda: None,
    )
    exit_code, output = run_on_pty(["show-journal", "--graph", "--follow"])
    assert exit_code == 0
    frames = split_frames(output)
    assert len(frames) == 3
    # The second frame skips the poll, so it still shows the run in progress.
    assert "◆ checks#2" in frames[1]
    assert frames[-1].endswith(" · END\n")


def test_graph_follow_on_a_stopped_run_draws_one_frame(
    dev_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_record(dev_project, ENDED_EVENTS, {"checks"})
    exit_code, output = run_on_pty(["show-journal", "--graph", "--follow"])
    assert exit_code == 0
    frames = split_frames(output)
    assert len(frames) == 1
    assert main(["show-journal", "--graph"]) == 0
    assert frames[0].rstrip("\n") + "\n" == capsys.readouterr().out


def test_graph_until_end_follows_through_a_park(
    dev_project: Path,
    capsys: pytest.CaptureFixture[str],
    queue_actions: Callable[..., None],
    one_poll_per_frame: None,
    hold_run_lock: RunLockHolder,
) -> None:
    write_record(dev_project, PARKED_EVENTS, {"checks"})
    queue_actions(
        lambda: hold_run_lock(dev_project),
        lambda: append_events(dev_project, *ENDED_EVENTS[13:]),
    )
    exit_code, output = run_on_pty(["show-journal", "--graph", "--until-end"])
    assert exit_code == 0
    frames = split_frames(output)
    assert "parked" in frames[0]
    assert frames[-1].endswith(" · END\n")


def test_graph_until_end_follows_through_an_interruption(
    dev_project: Path,
    capsys: pytest.CaptureFixture[str],
    queue_actions: Callable[..., None],
    one_poll_per_frame: None,
    hold_run_lock: RunLockHolder,
) -> None:
    write_record(dev_project, ENDED_EVENTS[:-2], {"checks"})
    release_run_lock = hold_run_lock(dev_project)
    queue_actions(
        release_run_lock,
        lambda: append_events(dev_project, *INTERRUPTED_PR_RESUMED_EVENTS),
    )
    exit_code, output = run_on_pty(["show-journal", "--graph", "--until-end"])
    assert exit_code == 0
    assert split_frames(output)[-1].endswith(" · END\n")


def test_graph_follow_on_a_run_that_exits_without_a_stop_is_an_error(
    dev_project: Path,
    capsys: pytest.CaptureFixture[str],
    queue_actions: Callable[..., None],
    one_poll_per_frame: None,
    hold_run_lock: RunLockHolder,
) -> None:
    write_record(dev_project, AT_CHECKS_2_EVENTS, {"checks"})
    release_run_lock = hold_run_lock(dev_project)
    queue_actions(release_run_lock)
    exit_code, output = run_on_pty(["show-journal", "--graph", "--follow"])
    assert exit_code == 1
    assert capsys.readouterr().err == "the run stopped without a stop event\n"


@pytest.mark.parametrize(
    ("events", "plan_2_row"),
    [
        (RESUMED_EVENTS, "↻ plan#2    9s  $0.10  resumed plan#1"),
        (FALLBACK_EVENTS, "◇ plan#2    9s  $0.10  resumed plan#1  fallback"),
        (UNMATCHED_SESSION_EVENTS, "↻ plan#2    9s  $0.10  resumed lost-1"),
    ],
)
def test_an_ended_resumed_node_run_draws_its_glyph_and_its_suffix(
    dev_project: Path,
    capsys: pytest.CaptureFixture[str],
    events: list[dict[str, Any]],
    plan_2_row: str,
) -> None:
    write_record(dev_project, events, {"checks"})
    assert main(["show-journal", "--graph"]) == 0
    assert f"\n{plan_2_row}\n" in capsys.readouterr().out


# The run in progress at plan#2, which resumed the session of plan#1.
RESUMED_EVENTS_AT_PLAN_2 = RESUMED_EVENTS[:10]


@pytest.mark.parametrize(
    ("events", "plan_2_row"),
    [
        (RESUMED_EVENTS_AT_PLAN_2, "↻ plan#2    29s…  resumed plan#1"),
        (
            [*RESUMED_EVENTS_AT_PLAN_2, build_event("fallback", 95, node="plan#2", error="boom")],
            "◆ plan#2    29s…  resumed plan#1  fallback",
        ),
    ],
)
def test_a_resumed_node_run_in_progress_draws_its_glyph_and_its_suffix(
    dev_project: Path,
    frozen_clock: None,
    capsys: pytest.CaptureFixture[str],
    events: list[dict[str, Any]],
    plan_2_row: str,
    hold_run_lock: RunLockHolder,
) -> None:
    write_record(dev_project, events, {"checks"})
    hold_run_lock(dev_project)
    assert main(["show-journal", "--graph"]) == 0
    output = capsys.readouterr().out
    assert output.endswith(
        f'\n{plan_2_row}\n\nrun: observed "issue #5" · spent 1m59s · $0.92 · running plan#2 29s…\n'
    )


@pytest.mark.parametrize(
    ("fallback_events", "plan_2_row"),
    [
        ([], "↻ plan#2    9s  resumed plan#1"),
        (
            [build_event("fallback", 95, node="plan#2", error="boom")],
            "◇ plan#2    9s  resumed plan#1  fallback",
        ),
    ],
    ids=["resumed", "fell back"],
)
def test_a_cut_node_run_that_resumed_a_session_draws_the_resumed_glyph_unless_it_fell_back(
    dev_project: Path,
    capsys: pytest.CaptureFixture[str],
    fallback_events: list[dict[str, Any]],
    plan_2_row: str,
) -> None:
    interrupted_stop = build_event(
        "stop",
        100,
        reason="interrupted",
        node="plan",
        spent_time=99,
        spent_cost=0.9213,
        message="node 'plan': interrupted",
    )
    write_record(
        dev_project, [*RESUMED_EVENTS_AT_PLAN_2, *fallback_events, interrupted_stop], {"checks"}
    )
    assert main(["show-journal", "--graph"]) == 0
    assert capsys.readouterr().out.endswith(
        f"\n{plan_2_row}\n⚠ interrupted at plan\n\n"
        'run: observed "issue #5" · spent 1m39s · $0.92 · interrupted at plan\n'
    )


def test_a_resumed_node_run_that_failed_draws_the_failure_glyph(
    dev_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_record(
        dev_project,
        [
            *RESUMED_EVENTS_AT_PLAN_2,
            build_end_event(
                "plan#2", 100, failure="node 'plan': agent exited with code 1", cost=0.1
            ),
            build_event(
                "stop",
                100,
                reason="failure",
                node="plan",
                spent_time=90,
                spent_cost=0.9213,
                message="node 'plan': agent exited with code 1",
            ),
        ],
        {"checks"},
    )
    assert main(["show-journal", "--graph"]) == 0
    assert capsys.readouterr().out.endswith(
        "\n✗ plan#2    9s  $0.10  resumed plan#1\n"
        "✗ failure: node 'plan': agent exited with code 1\n"
        "\n"
        'run: observed "issue #5" · spent 1m30s · $0.92 · failure at plan\n'
    )


def test_a_fanned_out_node_run_carries_its_suffix_before_its_outcome(
    dev_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    events = list(ENDED_EVENTS)
    events[find_event_index(events, "test#1", "end")] = build_end_event(
        "test#1",
        91,
        failure="node 'test': agent reported an error",
        map="checks",
        cost=0.5,
        session="test-1",
    )
    events[find_event_index(events, "test#2", "start")] = build_start_event(
        "test#2", 230, kind="agent", harness="claude", map="checks", session="test-1"
    )
    write_record(dev_project, events, {"checks"})
    assert main(["show-journal", "--graph"]) == 0
    assert "└ ↻ test#2  1h00m  $0.75  resumed test#1  pass\n" in capsys.readouterr().out


def test_the_row_suffix_is_colored_on_a_terminal(
    dev_project: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FORCE_COLOR", "1")
    write_record(dev_project, FALLBACK_EVENTS, {"checks"})
    assert main(["show-journal", "--graph"]) == 0
    assert (
        "\x1b[38;5;248m  resumed plan#1\x1b[0m\x1b[33m  fallback\x1b[0m" in capsys.readouterr().out
    )


def test_graph_follow_pulses_the_resumed_glyph_until_the_fallback(
    dev_project: Path,
    capsys: pytest.CaptureFixture[str],
    queue_actions: Callable[..., None],
    one_poll_per_frame: None,
    monkeypatch: pytest.MonkeyPatch,
    hold_run_lock: RunLockHolder,
) -> None:
    monkeypatch.setenv("COLORTERM", "truecolor")
    write_record(dev_project, RESUMED_EVENTS_AT_PLAN_2, {"checks"})
    hold_run_lock(dev_project)
    queue_actions(
        lambda: None,
        lambda: append_events(
            dev_project, build_event("fallback", 95, node="plan#2", error="boom")
        ),
        lambda: append_events(dev_project, *RESUMED_EVENTS[10:]),
    )
    exit_code, output = run_on_pty(["show-journal", "--graph", "--follow"])
    assert exit_code == 0
    frames = split_frames(output)
    assert "↻ plan#2" in frames[0]
    assert "38;2;175;175;175" in output.split("\x1b[H")[1]
    assert "◆ plan#2" in frames[2]
    assert "fallback" in frames[2]
    assert main(["show-journal", "--graph"]) == 0
    assert frames[-1] == capsys.readouterr().out


def test_a_fan_out_escalation_draws_the_map_node_run_with_the_warn_glyph(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "escalating_fan")
    write_record(project, FAN_ESCALATION_EVENTS, {"checks"})
    assert main(["show-journal", "--graph"]) == 0
    assert capsys.readouterr().out == (
        "⚠ checks#1  30s ┬ ◇ review#1  30s  $0.42  stale\n"
        "│               └ ✓ lint#1  2s  pass\n"
        "⚠ escalation at review\n"
        "\n"
        'run: escalating_fan "issue #9" · spent 30s · $0.42 · escalation at review\n'
    )


def test_a_node_run_cut_by_a_stop_draws_interrupted_rows_and_the_header_counts_its_active_time(
    dev_project: Path,
    frozen_clock: None,
    capsys: pytest.CaptureFixture[str],
    hold_run_lock: RunLockHolder,
) -> None:
    write_record(dev_project, CHECKS_2_CUT_EVENTS, {"checks"})
    hold_run_lock(dev_project)
    assert main(["show-journal", "--graph"]) == 0
    assert capsys.readouterr().out == (
        "◇ plan#1    30s  $0.42\n"
        "│ done\n"
        "✗ checks#1  1m00s ─────┬ ✓ lint#1  2s  pass\n"
        "│ fail                 └ ✗ test#1  1m00s  $0.50  failure\n"
        "◇ plan#2    9s  $0.10\n"
        "│ done\n"
        "◇ checks#2  5s ────────┬ ✓ lint#2  1s  pass\n"
        "                       └ ◇ test#2  5s\n"
        "⚠ interrupted at checks\n"
        "│ resumed\n"
        "◆ checks#3  10s… ──────┬ ◆ lint#3  10s…\n"
        "                       └ ◆ test#3  10s…\n"
        "\n"
        'run: observed "issue #5" · spent 1m54s · $1.02 · running checks#3 10s…\n'
    )


def test_a_node_run_cut_by_a_resume_draws_no_duration_and_is_not_listed_as_running(
    dev_project: Path,
    frozen_clock: None,
    capsys: pytest.CaptureFixture[str],
    hold_run_lock: RunLockHolder,
) -> None:
    write_record(dev_project, CHECKS_2_CUT_BY_RESUME_EVENTS, {"checks"})
    hold_run_lock(dev_project)
    assert main(["show-journal", "--graph"]) == 0
    output = capsys.readouterr().out
    assert output.splitlines()[-1] == (
        'run: observed "issue #5" · spent 1m49s · $1.02 · running checks#3 10s…'
    )
    assert "\n◇ checks#2 ─" in output
    assert "\n                       └ ◇ test#2\n│ resumed\n" in output


def test_graph_follow_draws_the_last_rows_of_a_frame_taller_than_the_terminal(
    dev_project: Path,
    queue_actions: Callable[..., None],
    one_poll_per_frame: None,
    frozen_clock: None,
    monkeypatch: pytest.MonkeyPatch,
    hold_run_lock: RunLockHolder,
) -> None:
    monkeypatch.setenv("LINES", "8")
    write_record(dev_project, AT_CHECKS_2_EVENTS, {"checks"})
    hold_run_lock(dev_project)
    queue_actions(
        lambda: None,
        lambda: append_events(dev_project, *CHECKS_2_ENDED_EVENTS),
    )
    exit_code, output = run_on_pty(["show-journal", "--graph", "--follow"])
    assert exit_code == 0
    drawings = [frame.splitlines() for frame in split_frames(output)]
    last_seven_lines_in_progress = [
        "│ fail                 └ ✗ test#1  1m00s  $0.50  failure",
        "◇ plan#2    9s  $0.10",
        "│ done",
        "◆ checks#2  20s… ──────┬ ◆ lint#2  20s…",
        "                       └ ◆ test#2  20s…",
        "",
        'run: observed "issue #5" · spent 1m59s · $1.02 · running checks#2 20s…',
    ]
    assert drawings[:2] == [last_seven_lines_in_progress] * 2


def test_graph_follow_draws_every_line_of_a_frame_that_fits(
    dev_project: Path,
    queue_actions: Callable[..., None],
    one_poll_per_frame: None,
    frozen_clock: None,
    capsys: pytest.CaptureFixture[str],
    hold_run_lock: RunLockHolder,
) -> None:
    write_record(dev_project, AT_CHECKS_2_EVENTS, {"checks"})
    hold_run_lock(dev_project)
    queue_actions(
        lambda: None,
        lambda: append_events(dev_project, *CHECKS_2_ENDED_EVENTS),
    )
    exit_code, output = run_on_pty(["show-journal", "--graph", "--follow"])
    assert exit_code == 0
    drawings = [frame.splitlines() for frame in split_frames(output)]
    assert [len(drawing) for drawing in drawings] == [10, 10, 11]
    assert main(["show-journal", "--graph"]) == 0
    assert drawings[2] == capsys.readouterr().out.splitlines()


def test_graph_follow_counts_the_rows_of_a_wrapped_line(
    dev_project: Path,
    queue_actions: Callable[..., None],
    one_poll_per_frame: None,
    frozen_clock: None,
    monkeypatch: pytest.MonkeyPatch,
    hold_run_lock: RunLockHolder,
) -> None:
    monkeypatch.setenv("LINES", "8")
    monkeypatch.setenv("COLUMNS", "40")
    write_record(dev_project, AT_CHECKS_2_EVENTS, {"checks"})
    hold_run_lock(dev_project)
    queue_actions(
        lambda: None,
        lambda: append_events(dev_project, *CHECKS_2_ENDED_EVENTS),
    )
    exit_code, output = run_on_pty(["show-journal", "--graph", "--follow"])
    assert exit_code == 0
    drawings = [frame.splitlines() for frame in split_frames(output)]
    assert [len(drawing) for drawing in drawings[:3]] == [6, 6, 4]


def test_graph_follow_counts_the_rows_of_a_run_input_with_a_line_break(
    dev_project: Path,
    queue_actions: Callable[..., None],
    one_poll_per_frame: None,
    frozen_clock: None,
    monkeypatch: pytest.MonkeyPatch,
    hold_run_lock: RunLockHolder,
) -> None:
    monkeypatch.setenv("LINES", "8")
    run_event, *other_events = AT_CHECKS_2_EVENTS
    write_record(
        dev_project,
        [{**run_event, "input": "first line\nsecond line"}, *other_events],
        {"checks"},
    )
    hold_run_lock(dev_project)
    queue_actions(
        lambda: None,
        lambda: append_events(dev_project, *CHECKS_2_ENDED_EVENTS),
    )
    exit_code, output = run_on_pty(["show-journal", "--graph", "--follow"])
    assert exit_code == 0
    first_drawing = split_frames(output)[0].splitlines()
    # The header line holds a line break, so it is two terminal lines in the drawing.
    assert first_drawing[:5] == [
        "◇ plan#2    9s  $0.10",
        "│ done",
        "◆ checks#2  20s… ──────┬ ◆ lint#2  20s…",
        "                       └ ◆ test#2  20s…",
        "",
    ]
    assert first_drawing[5].startswith('run: observed "first line')
    assert len(first_drawing) == 7


def test_graph_follow_moves_a_wide_character_to_the_next_row(
    dev_project: Path,
    queue_actions: Callable[..., None],
    one_poll_per_frame: None,
    frozen_clock: None,
    monkeypatch: pytest.MonkeyPatch,
    hold_run_lock: RunLockHolder,
) -> None:
    monkeypatch.setenv("LINES", "6")
    monkeypatch.setenv("COLUMNS", "40")
    run_event, *other_events = AT_CHECKS_2_EVENTS
    write_record(
        dev_project,
        [{**run_event, "input": "a" * 24 + "日" + "b" * 32}, *other_events],
        {"checks"},
    )
    hold_run_lock(dev_project)
    queue_actions(
        lambda: None,
        lambda: append_events(dev_project, *CHECKS_2_ENDED_EVENTS),
    )
    exit_code, output = run_on_pty(["show-journal", "--graph", "--follow"])
    assert exit_code == 0
    drawings = [frame.splitlines() for frame in split_frames(output)]
    for drawing in drawings[:2]:
        assert len(drawing) == 2
        assert drawing[0] == ""
        assert drawing[1].startswith('run: observed "' + "a" * 24 + "日")


def test_graph_follow_ends_on_the_full_final_frame(
    dev_project: Path,
    queue_actions: Callable[..., None],
    one_poll_per_frame: None,
    frozen_clock: None,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    hold_run_lock: RunLockHolder,
) -> None:
    monkeypatch.setenv("LINES", "8")
    write_record(dev_project, AT_CHECKS_2_EVENTS, {"checks"})
    hold_run_lock(dev_project)
    queue_actions(
        lambda: None,
        lambda: append_events(dev_project, *CHECKS_2_ENDED_EVENTS),
    )
    exit_code, output = run_on_pty(["show-journal", "--graph", "--follow"])
    assert exit_code == 0
    drawings = [frame.splitlines() for frame in split_frames(output)]
    assert [len(drawing) for drawing in drawings] == [7, 7, 7, 11]
    assert main(["show-journal", "--graph"]) == 0
    final_frame = capsys.readouterr().out.splitlines()
    assert len(final_frame) == 11
    assert drawings[2] == final_frame[-7:]
    assert drawings[3] == final_frame


def test_graph_follow_draws_the_full_frame_on_ctrl_c(
    dev_project: Path,
    queue_actions: Callable[..., None],
    one_poll_per_frame: None,
    frozen_clock: None,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    hold_run_lock: RunLockHolder,
) -> None:
    def interrupt() -> None:
        raise KeyboardInterrupt

    monkeypatch.setenv("LINES", "8")
    write_record(dev_project, AT_CHECKS_2_EVENTS, {"checks"})
    hold_run_lock(dev_project)
    queue_actions(lambda: None, interrupt)
    exit_code, output = run_on_pty(["show-journal", "--graph", "--follow"])
    assert exit_code == 130
    drawings = [frame.splitlines() for frame in split_frames(output)]
    assert [len(drawing) for drawing in drawings] == [7, 7, 10]
    assert main(["show-journal", "--graph"]) == 0
    assert drawings[2] == capsys.readouterr().out.splitlines()


def test_graph_follow_draws_the_full_frame_when_the_run_stops_without_a_stop_event(
    dev_project: Path,
    queue_actions: Callable[..., None],
    one_poll_per_frame: None,
    frozen_clock: None,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    hold_run_lock: RunLockHolder,
) -> None:
    monkeypatch.setenv("LINES", "8")
    write_record(dev_project, AT_CHECKS_2_EVENTS, {"checks"})
    release_run_lock = hold_run_lock(dev_project)
    queue_actions(release_run_lock)
    exit_code, output = run_on_pty(["show-journal", "--graph", "--follow"])
    assert exit_code == 1
    assert capsys.readouterr().err == "the run stopped without a stop event\n"
    drawings = [frame.splitlines() for frame in split_frames(output)]
    assert len(drawings[-1]) == 10


def test_graph_until_end_draws_the_full_frame_after_the_end(
    dev_project: Path,
    queue_actions: Callable[..., None],
    one_poll_per_frame: None,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    hold_run_lock: RunLockHolder,
) -> None:
    monkeypatch.setenv("LINES", "8")
    write_record(dev_project, PARKED_EVENTS, {"checks"})
    queue_actions(
        lambda: hold_run_lock(dev_project),
        lambda: append_events(dev_project, *ENDED_EVENTS[13:]),
    )
    exit_code, output = run_on_pty(["show-journal", "--graph", "--until-end"])
    assert exit_code == 0
    drawings = [frame.splitlines() for frame in split_frames(output)]
    assert main(["show-journal", "--graph"]) == 0
    final_frame = capsys.readouterr().out.splitlines()
    assert len(final_frame) == 20
    assert drawings[-1] == final_frame
    assert drawings[-2] == final_frame[-7:]

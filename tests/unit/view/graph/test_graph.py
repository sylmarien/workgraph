"""Unit tests of the graph view."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tests.util.journal_events import (
    append_events,
    build_end_event,
    build_event,
    build_start_event,
    write_record,
    write_state,
    write_workflow_copy,
)
from tests.util.paths import LOCK_FILE
from tests.util.recorded_journals import (
    AT_CHECKS_2_EVENTS,
    AT_REVIEW_1_EVENTS,
    BUDGET_EVENTS,
    BUDGET_STOP_EVENT,
    CHECKS_2_CUT_BY_RESUME_EVENTS,
    CHECKS_2_CUT_EVENTS,
    CHECKS_2_ENDED_EVENTS,
    ENDED_EVENTS,
    FAILED_EVENTS,
    FAILURE_OUTCOME_EVENTS,
    FALLBACK_EVENT,
    FALLBACK_EVENTS,
    GATED_EVENTS,
    GRAPH_AT_CHECKS_2_OUTPUT,
    GRAPH_CHECKS_2_ENDED_OUTPUT,
    GRAPH_ENDED_OUTPUT,
    GRAPH_REVIEW_1_ENDED_OUTPUT,
    IN_PROGRESS_EVENTS,
    INTERRUPTED_EVENTS,
    INTERRUPTED_PR_RESUMED_EVENTS,
    OUTCOME_AFTER_INTERRUPT_EVENTS,
    OUTCOME_AFTER_STEER_EVENTS,
    OUTCOME_REQUEST_EVENTS,
    PARKED_EVENTS,
    PLAN_2_ENDED_EVENTS,
    PLAN_2_FELL_BACK_AND_REQUESTED_OUTCOME_EVENTS,
    REDRAWS_WITHOUT_A_READ,
    RESUMED_EVENTS,
    RESUMED_EVENTS_AT_PLAN_2,
    REVIEW_1_ENDED_EVENTS,
    SPEC_REVIEW_BRANCH_FIELDS,
    STEER_PARK_EVENTS,
    STEER_RESUMED_EVENTS,
    TEST_REVIEW_BRANCH_FIELDS,
    TONES_EVENTS,
    UNMATCHED_SESSION_EVENTS,
    VALIDATE_SPEC_REVIEW_1_START_EVENT,
)
from tests.util.run_records import RunLockHolder, find_event_index
from tests.util.terminal import render_view_lines
from workgraph.run import RecordError
from workgraph.view.graph import GraphFrame, follow_graph, show_graph

GRAPH_IN_PROGRESS_OUTPUT = """· plan#1    30s  $0.42
│ done
✗ checks#1  1m00s ─────┬ ✓ lint#1  2s  pass
│ fail                 └ ✗ test#1  1m00s  $0.50  failure
· plan#2    9s  $0.10
│ done
◆ checks#2  20s… ──────┬ ✓ lint#2  1s  pass
                       └ ◆ test#2  20s…

run: observed "issue #5" · spent 1m59s · $1.02 · running checks#2 20s…
"""

GRAPH_PARKED_OUTPUT = """· plan#1    30s  $0.42
│ done
✗ checks#1  1m00s ─────┬ ✓ lint#1  2s  pass
│ fail                 └ ✗ test#1  1m00s  $0.50  failure
· plan#2    9s  $0.10
│ done
┆ plan → budget.cost
⬡ ship      parked 20s

run: observed "issue #5" · spent 1m39s · $1.02 · parked at ship for 20s: Ship it?
"""

# The graph of FAILED_EVENTS with the workflow copy of observed.
GRAPH_FAILED_PADDED_OUTPUT = """✗ plan#1    30s  $0.42
✗ failure: node 'plan': agent exited with code 1

run: observed "issue #5" · spent 30s · $0.42 · failure at plan
"""


def test_the_graph_draws_no_row_for_a_skipped_mount(dev_project: Path) -> None:
    run_event, *later_events = ENDED_EVENTS
    write_record(
        dev_project,
        [run_event, build_event("mount_skipped", 0, mount="tree", source="@tree"), *later_events],
        {"checks"},
    )
    assert render_view_lines(show_graph(dev_project)) == (GRAPH_ENDED_OUTPUT, "")


def test_show_graph_waits_for_the_journal_of_a_starting_run(
    dev_project: Path, queue_actions: Callable[..., None]
) -> None:
    queue_actions(lambda: write_record(dev_project, ENDED_EVENTS, {"checks"}))
    assert render_view_lines(show_graph(dev_project)) == (GRAPH_ENDED_OUTPUT, "")


def test_the_graph_ignores_the_heads(dev_project: Path) -> None:
    head_by_event_kind = {"start": "a" * 40, "end": "b" * 40}
    events_with_heads = [
        {**event, "head": head_by_event_kind[event["event"]]}
        if event["event"] in head_by_event_kind and not event["node"].startswith("checks#")
        else event
        for event in ENDED_EVENTS
    ]
    write_record(dev_project, events_with_heads, {"checks"})
    assert render_view_lines(show_graph(dev_project)) == (GRAPH_ENDED_OUTPUT, "")


def test_a_parked_run_shows_the_gate_waiting(dev_project: Path, frozen_clock: None) -> None:
    write_record(dev_project, PARKED_EVENTS, {"checks"})
    assert render_view_lines(show_graph(dev_project)) == (GRAPH_PARKED_OUTPUT, "")


def test_the_graph_draws_the_park_at_a_steer_node_while_the_run_waits(
    project: Path, frozen_clock: None
) -> None:
    write_record(project, STEER_PARK_EVENTS, set())
    assert render_view_lines(show_graph(project)) == (
        "✗ first#1  1s\n"
        "│ fail\n"
        "✗ check#1  1s\n"
        "│ fail\n"
        "⬡ ask-human  parked 1m58s\n"
        "\n"
        'run: steer "issue #9" · spent 2s · '
        "parked at ask-human from check for 1m58s: Fix it, then resume.\n",
        "",
    )


def test_the_graph_draws_the_park_at_a_steer_node_after_the_resume_without_the_color_of_a_decision(
    project: Path,
) -> None:
    write_record(project, STEER_RESUMED_EVENTS, set())
    assert render_view_lines(show_graph(project), color=True) == (
        "\x1b[31m✗ first#1\x1b[0m\x1b[38;5;248m  1s\x1b[0m\n"
        "\x1b[38;5;248m│ \x1b[0m\x1b[31mfail\x1b[0m\n"
        "\x1b[31m✗ check#1\x1b[0m\x1b[38;5;248m  1s\x1b[0m\n"
        "\x1b[38;5;248m│ \x1b[0m\x1b[31mfail\x1b[0m\n"
        "⬡ ask-human\x1b[38;5;248m  1m00s\x1b[0m\n"
        "\x1b[38;5;248m│ \x1b[0m\x1b[38;5;248mresumed\x1b[0m\n"
        "\x1b[32m✓ check#2\x1b[0m\x1b[38;5;248m  1s\x1b[0m\n"
        "\x1b[38;5;248m│ \x1b[0m\x1b[32mpass\x1b[0m\n"
        "\x1b[32mEND\x1b[0m\n"
        "\n"
        'run: steer "issue #9" · spent 3s · \x1b[32mEND\x1b[0m\n',
        "",
    )


@pytest.mark.parametrize(
    ("events", "rows"),
    [
        pytest.param(
            OUTCOME_AFTER_INTERRUPT_EVENTS,
            "◇ implement#1\x1b[38;5;248m  12m00s\x1b[0m\n"
            "\x1b[1;33m⚠ interrupted at implement\x1b[0m\n",
            id="after-an-interrupt",
        ),
        pytest.param(
            OUTCOME_AFTER_STEER_EVENTS,
            "\x1b[33m! implement#1\x1b[0m\x1b[38;5;248m  12m00s\x1b[0m"
            "\x1b[38;5;248m  $0.35\x1b[0m\n"
            "\x1b[38;5;248m│ \x1b[0m\x1b[33mblocked\x1b[0m\n"
            "⬡ ask-human  \x1b[38;5;248m  1m00s\x1b[0m\n",
            id="after-a-park-at-a-steer-node",
        ),
    ],
)
def test_the_graph_draws_the_outcome_that_a_resume_gives_in_the_color_of_its_tone(
    project: Path, events: list[dict[str, Any]], rows: str
) -> None:
    write_record(project, events, set())
    assert render_view_lines(show_graph(project), color=True) == (
        rows + "\x1b[38;5;248m│ \x1b[0m\x1b[32mimplement: done\x1b[0m\n"
        "\x1b[37m· review#1   \x1b[0m\x1b[38;5;248m  1m00s\x1b[0m\x1b[38;5;248m  $0.10\x1b[0m\n"
        "\x1b[38;5;248m│ \x1b[0m\x1b[37mapprove\x1b[0m\n"
        "\x1b[32mEND\x1b[0m\n"
        "\n"
        'run: implement_review "issue #9" · spent 13m00s · $0.45 · \x1b[32mEND\x1b[0m\n',
        "",
    )


def test_a_run_in_progress_shows_the_current_rows_and_the_running_header(
    dev_project: Path, frozen_clock: None, hold_run_lock: RunLockHolder
) -> None:
    write_record(dev_project, IN_PROGRESS_EVENTS, {"checks"})
    hold_run_lock(dev_project)
    assert render_view_lines(show_graph(dev_project)) == (GRAPH_IN_PROGRESS_OUTPUT, "")


def test_a_failed_run_ends_on_the_failure_row(dev_project: Path) -> None:
    write_record(dev_project, FAILED_EVENTS, {"checks"})
    assert render_view_lines(show_graph(dev_project)) == (
        "✗ plan#1  30s  $0.42\n"
        "✗ failure: node 'plan': agent exited with code 1\n"
        "\n"
        'run: observed "issue #5" · spent 30s · $0.42 · failure at plan\n',
        "",
    )


# check#1 to check#9 of the loop workflow fail, and check#10 passes into END.
TEN_CHECK_NODE_RUNS_EVENTS = [
    build_event("run", 0, workflow="loop", input="issue #5", start="check"),
    *[
        journal_event
        for number in range(1, 10)
        for journal_event in (
            build_start_event(f"check#{number}", number - 1, kind="command"),
            build_end_event(
                f"check#{number}", number, outcome="fail", tone="failure", target="check", cost=0
            ),
        )
    ],
    build_start_event("check#10", 9, kind="command"),
    build_end_event("check#10", 10, outcome="pass", tone="success", target="END", cost=0),
    build_event("stop", 10, reason="end", node="check", spent_time=10, spent_cost=0),
]


@pytest.mark.parametrize(
    ("events", "scenario_name", "expected_output"),
    [
        (
            FAILED_EVENTS,
            "observed",
            GRAPH_FAILED_PADDED_OUTPUT,
        ),
        (
            TEN_CHECK_NODE_RUNS_EVENTS,
            "loop",
            """✗ check#1   1s
│ fail
✗ check#2   1s
│ fail
✗ check#3   1s
│ fail
✗ check#4   1s
│ fail
✗ check#5   1s
│ fail
✗ check#6   1s
│ fail
✗ check#7   1s
│ fail
✗ check#8   1s
│ fail
✗ check#9   1s
│ fail
✓ check#10  1s
│ pass
END

run: loop "issue #5" · spent 10s · END
""",
        ),
    ],
    ids=["a node that has not started", "a longer node run name"],
)
def test_show_graph_pads_every_node_run_name_to_the_name_width(
    project: Path, events: list[dict[str, Any]], scenario_name: str, expected_output: str
) -> None:
    run_record = write_record(project, events, set())
    write_workflow_copy(run_record, scenario_name)
    assert render_view_lines(show_graph(project)) == (expected_output, "")


def test_graph_follow_pads_its_first_frame_to_the_workflow_copy_width(project: Path) -> None:
    run_record = write_record(project, FAILED_EVENTS, set())
    write_workflow_copy(run_record, "observed")
    frame_texts_and_finished_counts = [
        (render_view_lines(frame.lines)[0], frame.finished_line_count)
        for frame in follow_graph(project, False)
    ]
    assert frame_texts_and_finished_counts == [(GRAPH_FAILED_PADDED_OUTPUT, 2)]


def test_an_outcome_named_failure_draws_an_edge_row_and_an_execution_failure_ends_the_chain(
    dev_project: Path,
) -> None:
    write_record(dev_project, FAILURE_OUTCOME_EVENTS, set())
    assert render_view_lines(show_graph(dev_project)) == (
        "· plan#1  30s  $0.42\n"
        "│ failure\n"
        "✗ plan#2  30s  $0.10\n"
        "✗ failure: node 'plan': agent exited with code 1\n"
        "\n"
        'run: observed "issue #5" · spent 1m00s · $0.52 · failure at plan\n',
        "",
    )


def test_each_failure_row_reads_the_message_of_its_own_stop(project: Path) -> None:
    messages = [
        f"node 'check': spawn failure: [Errno 2] No such file or directory: '{command}'"
        for command in ("./fixit", "./fixup")
    ]
    write_record(
        project,
        [
            build_event("run", 0, workflow="broken", input="input", start="check"),
            build_start_event("check#1", 1, kind="command"),
            build_end_event("check#1", 1, failure=messages[0], cost=0),
            build_event(
                "stop",
                1,
                reason="failure",
                node="check",
                spent_time=0,
                spent_cost=0,
                message=messages[0],
            ),
            build_event("resume", 2),
            build_start_event("check#2", 2, kind="command"),
            build_end_event("check#2", 2, failure=messages[1], cost=0),
            build_event(
                "stop",
                2,
                reason="failure",
                node="check",
                spent_time=0,
                spent_cost=0,
                message=messages[1],
            ),
        ],
        set(),
    )
    assert render_view_lines(show_graph(project)) == (
        """✗ check#1  0s
✗ failure: node 'check': spawn failure: [Errno 2] No such file or directory: './fixit'
│ resumed
✗ check#2  0s
✗ failure: node 'check': spawn failure: [Errno 2] No such file or directory: './fixup'

run: broken "input" · spent 0s · failure at check
""",
        "",
    )


def test_a_recorded_interrupt_ends_on_the_warn_row(dev_project: Path) -> None:
    write_record(dev_project, INTERRUPTED_EVENTS, {"checks"})
    assert render_view_lines(show_graph(dev_project)) == (
        """· plan#1    30s  $0.42
│ done
✗ checks#1  1m00s ─────┬ ✓ lint#1  2s  pass
│ fail                 └ ✗ test#1  1m00s  $0.50  failure
· plan#2    9s  $0.10
│ done
◇ checks#2  1m00s ─────┬ ✓ lint#2  1s  pass
                       └ ◇ test#2  1m00s
⚠ interrupted at checks

run: observed "issue #5" · spent 2m39s · $1.50 · interrupted at checks
""",
        "",
    )


def test_an_interrupted_run_names_its_node_and_drops_the_running_durations(
    dev_project: Path,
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
    assert render_view_lines(show_graph(dev_project)) == (
        """· plan#1    30s  $0.42
│ done
✗ checks#1  1m00s ─────┬ ✓ lint#1  2s  pass
│ fail                 └ ✗ test#1  1m00s  $0.50  failure
· plan#2    9s  $0.10
│ done
◆ checks#2   ─────────── ◆ lint#2

run: observed "issue #5" · spent 1m39s · $1.02 · interrupted at checks
""",
        "",
    )


def test_a_run_interrupted_before_its_state_names_the_start_node(dev_project: Path) -> None:
    write_record(dev_project, PARKED_EVENTS[:1], {"checks"})
    assert render_view_lines(show_graph(dev_project)) == (
        '\nrun: observed "issue #5" · spent 0s · interrupted at plan\n',
        "",
    )


def test_a_resume_that_only_changes_values_draws_a_resumed_edge(dev_project: Path) -> None:
    budget_stop = BUDGET_STOP_EVENT
    write_record(
        dev_project,
        [
            *BUDGET_EVENTS,
            budget_stop,
            build_event("resume", 400, changed_values={"budget.cost": 2.0}),
        ],
        {"checks"},
    )
    write_state(dev_project, node="ship", spent_time=99, spent_cost=1.0213)
    assert render_view_lines(show_graph(dev_project)) == (
        """· plan#1    30s  $0.42
│ done
✗ checks#1  1m00s ─────┬ ✓ lint#1  2s  pass
│ fail                 └ ✗ test#1  1m00s  $0.50  failure
· plan#2    9s  $0.10
│ done
┆ plan → budget.cost
⚠ budget at ship
│ resumed

run: observed "issue #5" · spent 1m39s · $1.02 · interrupted at ship
""",
        "",
    )


def test_show_graph_prints_a_budget_event_as_a_row_of_the_node_and_the_budget(
    dev_project: Path,
) -> None:
    events = [
        build_event("run", 0, workflow="observed", input="issue #5", start="implement"),
        build_event(
            "budget",
            1,
            node="implement",
            budget="budget.cost",
            target="approve-more",
            changed_values={"budget.cost": 40},
        ),
        build_event("stop", 2, reason="end", node="implement", spent_time=0, spent_cost=0),
    ]
    write_record(dev_project, events, set())
    assert render_view_lines(show_graph(dev_project)) == (
        """┆ implement → budget.cost
END

run: observed "issue #5" · spent 0s · END
""",
        "",
    )


def test_show_graph_colors_its_rows_on_a_terminal(dev_project: Path) -> None:
    write_record(dev_project, ENDED_EVENTS, {"checks"})
    assert render_view_lines(show_graph(dev_project), color=True) == (
        "\x1b[37m· plan#1  \x1b[0m\x1b[38;5;248m  30s\x1b[0m\x1b[38;5;248m  $0.42\x1b[0m\n"
        "\x1b[38;5;248m│ \x1b[0m\x1b[37mdone\x1b[0m\n"
        "\x1b[31m✗ checks#1\x1b[0m\x1b[38;5;248m  1m00s\x1b[0m\x1b[38;5;248m ─────\x1b[0m"
        "\x1b[38;5;248m┬ \x1b[0m\x1b[32m✓ lint#1\x1b[0m\x1b[38;5;248m  2s\x1b[0m\x1b[32m  pass\x1b[0m\n"
        "\x1b[38;5;248m│ \x1b[0m\x1b[31mfail\x1b[0m                 "
        "\x1b[38;5;248m└ \x1b[0m\x1b[31m✗ test#1\x1b[0m\x1b[38;5;248m  1m00s\x1b[0m"
        "\x1b[38;5;248m  $0.50\x1b[0m\x1b[31m  failure\x1b[0m\n"
        "\x1b[37m· plan#2  \x1b[0m\x1b[38;5;248m  9s\x1b[0m\x1b[38;5;248m  $0.10\x1b[0m\n"
        "\x1b[38;5;248m│ \x1b[0m\x1b[37mdone\x1b[0m\n"
        "\x1b[33m┆ plan → budget.cost\x1b[0m\n"
        "\x1b[33m⬡ ship    \x1b[0m\x1b[38;5;248m  1m40s\x1b[0m\n"
        "\x1b[38;5;248m│ \x1b[0m\x1b[33mreject\x1b[0m\n"
        "\x1b[37m· plan#3  \x1b[0m\x1b[38;5;248m  30s\x1b[0m\x1b[38;5;248m  $0.50\x1b[0m\n"
        "\x1b[38;5;248m│ \x1b[0m\x1b[37mdone\x1b[0m\n"
        "\x1b[32m✓ checks#2\x1b[0m\x1b[38;5;248m  1h00m\x1b[0m\x1b[38;5;248m ─────\x1b[0m"
        "\x1b[38;5;248m┬ \x1b[0m\x1b[32m✓ lint#2\x1b[0m\x1b[38;5;248m  1s\x1b[0m\x1b[32m  pass\x1b[0m\n"
        "\x1b[38;5;248m│ \x1b[0m\x1b[32mpass\x1b[0m                 "
        "\x1b[38;5;248m└ \x1b[0m\x1b[37m· test#2\x1b[0m\x1b[38;5;248m  1h00m\x1b[0m"
        "\x1b[38;5;248m  $0.75\x1b[0m\x1b[37m  pass\x1b[0m\n"
        "\x1b[32m⬡ ship    \x1b[0m\x1b[38;5;248m  2m50s\x1b[0m\n"
        "\x1b[38;5;248m│ \x1b[0m\x1b[32maccept\x1b[0m\n"
        "\x1b[37m· pr#1    \x1b[0m\x1b[38;5;248m  10s\x1b[0m\x1b[38;5;248m  $0.20\x1b[0m\n"
        "\x1b[38;5;248m│ \x1b[0m\x1b[37mdone\x1b[0m\n"
        "\x1b[32mEND\x1b[0m\n"
        "\n"
        'run: observed "issue #5" · spent 1h02m · $2.47 · \x1b[32mEND\x1b[0m\n',
        "",
    )


def test_show_graph_draws_end_events_and_resume_events_without_tone_with_the_neutral_glyph_and_color(
    dev_project: Path,
) -> None:
    events = [
        {key: value for key, value in event.items() if key != "tone"} for event in GATED_EVENTS
    ]
    write_record(dev_project, events, set())
    assert render_view_lines(show_graph(dev_project), color=True) == (
        "\x1b[37m· check#1\x1b[0m\x1b[38;5;248m  1s\x1b[0m\n"
        "\x1b[38;5;248m│ \x1b[0m\x1b[37mpass\x1b[0m\n"
        "\x1b[37m⬡ approve\x1b[0m\x1b[38;5;248m  1m00s\x1b[0m\n"
        "\x1b[38;5;248m│ \x1b[0m\x1b[37mreject\x1b[0m\n"
        "\x1b[37m· check#2\x1b[0m\x1b[38;5;248m  1s\x1b[0m\n"
        "\x1b[38;5;248m│ \x1b[0m\x1b[37mpass\x1b[0m\n"
        "\x1b[37m⬡ approve\x1b[0m\x1b[38;5;248m  1m00s\x1b[0m\n"
        "\x1b[38;5;248m│ \x1b[0m\x1b[37maccept\x1b[0m\n"
        "\x1b[32mEND\x1b[0m\n"
        "\n"
        'run: gated "issue #9" · spent 2s · \x1b[32mEND\x1b[0m\n',
        "",
    )


@pytest.mark.parametrize(
    "events",
    [
        pytest.param(TONES_EVENTS, id="without-branch"),
        pytest.param(
            [
                {**event, "branch": event["node"].partition("#")[0]} if event.get("map") else event
                for event in TONES_EVENTS
            ],
            id="with-branch",
        ),
    ],
)
@pytest.mark.parametrize(
    ("color", "expected_output"),
    [
        pytest.param(
            False,
            """! implement#1  10s  $0.10
│ stale
✗ implement#2  10s  $0.10
│ blocked
· implement#3  10s  $0.10
│ skip
✓ implement#4  10s  $0.10
│ done
✗ checks#1     10s ───────┬ ✓ lint#1  2s  pass
│ fail                    └ ! review#1  10s  $0.20  stale
✓ fix#1        1s
│ pass
END

run: tones "issue #9" · spent 51s · $0.60 · END
""",
            id="plain",
        ),
        pytest.param(
            True,
            "\x1b[33m! implement#1\x1b[0m\x1b[38;5;248m  10s\x1b[0m\x1b[38;5;248m  $0.10\x1b[0m\n"
            "\x1b[38;5;248m│ \x1b[0m\x1b[33mstale\x1b[0m\n"
            "\x1b[31m✗ implement#2\x1b[0m\x1b[38;5;248m  10s\x1b[0m\x1b[38;5;248m  $0.10\x1b[0m\n"
            "\x1b[38;5;248m│ \x1b[0m\x1b[31mblocked\x1b[0m\n"
            "\x1b[37m· implement#3\x1b[0m\x1b[38;5;248m  10s\x1b[0m\x1b[38;5;248m  $0.10\x1b[0m\n"
            "\x1b[38;5;248m│ \x1b[0m\x1b[37mskip\x1b[0m\n"
            "\x1b[32m✓ implement#4\x1b[0m\x1b[38;5;248m  10s\x1b[0m\x1b[38;5;248m  $0.10\x1b[0m\n"
            "\x1b[38;5;248m│ \x1b[0m\x1b[32mdone\x1b[0m\n"
            "\x1b[31m✗ checks#1   \x1b[0m\x1b[38;5;248m  10s\x1b[0m\x1b[38;5;248m ───────\x1b[0m"
            "\x1b[38;5;248m┬ \x1b[0m\x1b[32m✓ lint#1\x1b[0m\x1b[38;5;248m  2s\x1b[0m\x1b[32m  pass\x1b[0m\n"
            "\x1b[38;5;248m│ \x1b[0m\x1b[31mfail\x1b[0m                    "
            "\x1b[38;5;248m└ \x1b[0m\x1b[33m! review#1\x1b[0m\x1b[38;5;248m  10s\x1b[0m"
            "\x1b[38;5;248m  $0.20\x1b[0m\x1b[33m  stale\x1b[0m\n"
            "\x1b[32m✓ fix#1      \x1b[0m\x1b[38;5;248m  1s\x1b[0m\n"
            "\x1b[38;5;248m│ \x1b[0m\x1b[32mpass\x1b[0m\n"
            "\x1b[32mEND\x1b[0m\n"
            "\n"
            'run: tones "issue #9" · spent 51s · $0.60 · \x1b[32mEND\x1b[0m\n',
            id="colored",
        ),
    ],
)
def test_show_graph_draws_each_node_run_that_ended_with_an_outcome_with_the_glyph_and_the_color_of_its_tone(
    dev_project: Path, color: bool, expected_output: str, events: list[dict[str, Any]]
) -> None:
    write_record(dev_project, events, {"checks"})
    assert render_view_lines(show_graph(dev_project), color=color) == (expected_output, "")


# The graph of FALLBACK_EVENTS.
GRAPH_FELL_BACK_PARKED_OUTPUT = """· plan#1    30s  $0.42
│ done
✗ checks#1  1m00s ──────────────────────────────┬ ✓ lint#1  2s  pass
│ fail                                          └ ✗ test#1  1m00s  $0.50  failure
· plan#2    9s  $0.10  resumed plan#1  fallback
│ done
┆ plan → budget.cost
⬡ ship      parked 20s

run: observed "issue #5" · spent 1m39s · $1.02 · parked at ship for 20s: Ship it?
"""
# The graph of RESUMED_EVENTS_AT_PLAN_2 under a held lock.
GRAPH_RESUMED_AT_PLAN_2_OUTPUT = """· plan#1    30s  $0.42
│ done
✗ checks#1  1m00s ───────────────┬ ✓ lint#1  2s  pass
│ fail                           └ ✗ test#1  1m00s  $0.50  failure
↻ plan#2    29s…  resumed plan#1

run: observed "issue #5" · spent 1m59s · $0.92 · running plan#2 29s…
"""
# The graph of RESUMED_EVENTS_AT_PLAN_2 and FALLBACK_EVENT under a held lock.
GRAPH_FELL_BACK_AT_PLAN_2_OUTPUT = """· plan#1    30s  $0.42
│ done
✗ checks#1  1m00s ─────────────────────────┬ ✓ lint#1  2s  pass
│ fail                                     └ ✗ test#1  1m00s  $0.50  failure
◆ plan#2    29s…  resumed plan#1  fallback

run: observed "issue #5" · spent 1m59s · $0.92 · running plan#2 29s…
"""


@pytest.mark.parametrize(
    ("events", "expected_output"),
    [
        (
            RESUMED_EVENTS,
            """· plan#1    30s  $0.42
│ done
✗ checks#1  1m00s ────────────────────┬ ✓ lint#1  2s  pass
│ fail                                └ ✗ test#1  1m00s  $0.50  failure
· plan#2    9s  $0.10  resumed plan#1
│ done
┆ plan → budget.cost
⬡ ship      parked 20s

run: observed "issue #5" · spent 1m39s · $1.02 · parked at ship for 20s: Ship it?
""",
        ),
        (
            FALLBACK_EVENTS,
            GRAPH_FELL_BACK_PARKED_OUTPUT,
        ),
        (
            [
                {**event, "tone": "failure"}
                if event["event"] == "end" and event["node"] == "plan#2"
                else event
                for event in RESUMED_EVENTS
            ],
            """· plan#1    30s  $0.42
│ done
✗ checks#1  1m00s ────────────────────┬ ✓ lint#1  2s  pass
│ fail                                └ ✗ test#1  1m00s  $0.50  failure
✗ plan#2    9s  $0.10  resumed plan#1
│ done
┆ plan → budget.cost
⬡ ship      parked 20s

run: observed "issue #5" · spent 1m39s · $1.02 · parked at ship for 20s: Ship it?
""",
        ),
        (
            UNMATCHED_SESSION_EVENTS,
            """· plan#1    30s  $0.42
│ done
✗ checks#1  1m00s ────────────────────┬ ✓ lint#1  2s  pass
│ fail                                └ ✗ test#1  1m00s  $0.50  failure
· plan#2    9s  $0.10  resumed lost-1
│ done
┆ plan → budget.cost
⬡ ship      parked 20s

run: observed "issue #5" · spent 1m39s · $1.02 · parked at ship for 20s: Ship it?
""",
        ),
    ],
)
def test_an_ended_resumed_node_run_draws_its_glyph_and_its_suffix(
    dev_project: Path,
    frozen_clock: None,
    events: list[dict[str, Any]],
    expected_output: str,
) -> None:
    write_record(dev_project, events, {"checks"})
    assert render_view_lines(show_graph(dev_project)) == (expected_output, "")


@pytest.mark.parametrize(
    ("events", "expected_output"),
    [
        (
            RESUMED_EVENTS_AT_PLAN_2,
            GRAPH_RESUMED_AT_PLAN_2_OUTPUT,
        ),
        (
            [*RESUMED_EVENTS_AT_PLAN_2, FALLBACK_EVENT],
            GRAPH_FELL_BACK_AT_PLAN_2_OUTPUT,
        ),
    ],
)
def test_a_resumed_node_run_in_progress_draws_its_glyph_and_its_suffix(
    dev_project: Path,
    frozen_clock: None,
    events: list[dict[str, Any]],
    expected_output: str,
    hold_run_lock: RunLockHolder,
) -> None:
    write_record(dev_project, events, {"checks"})
    hold_run_lock(dev_project)
    assert render_view_lines(show_graph(dev_project)) == (expected_output, "")


@pytest.mark.parametrize(
    ("fallback_events", "expected_output"),
    [
        (
            [],
            """· plan#1    30s  $0.42
│ done
✗ checks#1  1m00s ─────────────┬ ✓ lint#1  2s  pass
│ fail                         └ ✗ test#1  1m00s  $0.50  failure
↻ plan#2    9s  resumed plan#1
⚠ interrupted at plan

run: observed "issue #5" · spent 1m39s · $0.92 · interrupted at plan
""",
        ),
        (
            [FALLBACK_EVENT],
            """· plan#1    30s  $0.42
│ done
✗ checks#1  1m00s ───────────────────────┬ ✓ lint#1  2s  pass
│ fail                                   └ ✗ test#1  1m00s  $0.50  failure
◇ plan#2    9s  resumed plan#1  fallback
⚠ interrupted at plan

run: observed "issue #5" · spent 1m39s · $0.92 · interrupted at plan
""",
        ),
    ],
    ids=["resumed", "fell back"],
)
def test_a_cut_node_run_that_resumed_a_session_draws_the_resumed_glyph_unless_it_fell_back(
    dev_project: Path,
    fallback_events: list[dict[str, Any]],
    expected_output: str,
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
    assert render_view_lines(show_graph(dev_project)) == (expected_output, "")


def test_a_resumed_node_run_that_failed_draws_the_failure_glyph(dev_project: Path) -> None:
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
    assert render_view_lines(show_graph(dev_project)) == (
        """· plan#1    30s  $0.42
│ done
✗ checks#1  1m00s ────────────────────┬ ✓ lint#1  2s  pass
│ fail                                └ ✗ test#1  1m00s  $0.50  failure
✗ plan#2    9s  $0.10  resumed plan#1
✗ failure: node 'plan': agent exited with code 1

run: observed "issue #5" · spent 1m30s · $0.92 · failure at plan
""",
        "",
    )


def test_a_fanned_out_node_run_carries_its_suffix_before_its_outcome(dev_project: Path) -> None:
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
    assert render_view_lines(show_graph(dev_project)) == (
        """· plan#1    30s  $0.42
│ done
✗ checks#1  1m00s ─────┬ ✓ lint#1  2s  pass
│ fail                 └ ✗ test#1  1m00s  $0.50  failure
· plan#2    9s  $0.10
│ done
┆ plan → budget.cost
⬡ ship      1m40s
│ reject
· plan#3    30s  $0.50
│ done
✓ checks#2  1h00m ─────┬ ✓ lint#2  1s  pass
│ pass                 └ · test#2  1h00m  $0.75  resumed test#1  pass
⬡ ship      2m50s
│ accept
· pr#1      10s  $0.20
│ done
END

run: observed "issue #5" · spent 1h02m · $2.47 · END
""",
        "",
    )


@pytest.mark.parametrize(
    ("events", "expected_output"),
    [
        (
            OUTCOME_REQUEST_EVENTS,
            """· plan#1    30s  $0.42  outcome request
│ done
✗ checks#1  1m00s ──────────────────────┬ ✓ lint#1  2s  pass
│ fail                                  └ ✗ test#1  1m00s  $0.50  failure
· plan#2    9s  $0.10  resumed plan#1
│ done
┆ plan → budget.cost
⬡ ship      parked 20s

run: observed "issue #5" · spent 1m39s · $1.02 · parked at ship for 20s: Ship it?
""",
        ),
        (
            PLAN_2_FELL_BACK_AND_REQUESTED_OUTCOME_EVENTS,
            """· plan#1    30s  $0.42
│ done
✗ checks#1  1m00s ───────────────────────────────────────────────┬ ✓ lint#1  2s  pass
│ fail                                                           └ ✗ test#1  1m00s  $0.50  failure
· plan#2    9s  $0.10  resumed plan#1  fallback  outcome request
│ done
✓ checks#2  1h00m ───────────────────────────────────────────────┬ ✓ lint#2  1s  pass
│ pass                                                           └ · test#2  1h00m  $0.75  pass
END

run: observed "issue #5" · spent 1h01m · $1.77 · END
""",
        ),
    ],
    ids=["outcome request", "fell back and outcome request"],
)
def test_a_node_run_that_made_an_outcome_request_draws_the_suffix_after_the_fallback(
    dev_project: Path,
    frozen_clock: None,
    events: list[dict[str, Any]],
    expected_output: str,
) -> None:
    write_record(dev_project, events, {"checks"})
    assert render_view_lines(show_graph(dev_project)) == (expected_output, "")


def test_the_row_suffix_is_colored_on_a_terminal(dev_project: Path, frozen_clock: None) -> None:
    events = list(FALLBACK_EVENTS)
    events.insert(
        find_event_index(events, "plan#2", "end"),
        build_event(
            "outcome_request",
            98,
            node="plan#2",
            error="node 'plan': agent reported no outcome from ['done']",
            session="plan-2",
        ),
    )
    write_record(dev_project, events, {"checks"})
    assert render_view_lines(show_graph(dev_project), color=True) == (
        "\x1b[37m· plan#1  \x1b[0m\x1b[38;5;248m  30s\x1b[0m\x1b[38;5;248m  $0.42\x1b[0m\n"
        "\x1b[38;5;248m│ \x1b[0m\x1b[37mdone\x1b[0m\n"
        "\x1b[31m✗ checks#1\x1b[0m\x1b[38;5;248m  1m00s\x1b[0m"
        "\x1b[38;5;248m ───────────────────────────────────────────────\x1b[0m"
        "\x1b[38;5;248m┬ \x1b[0m\x1b[32m✓ lint#1\x1b[0m\x1b[38;5;248m  2s\x1b[0m\x1b[32m  pass\x1b[0m\n"
        "\x1b[38;5;248m│ \x1b[0m\x1b[31mfail\x1b[0m                                                           "
        "\x1b[38;5;248m└ \x1b[0m\x1b[31m✗ test#1\x1b[0m\x1b[38;5;248m  1m00s\x1b[0m"
        "\x1b[38;5;248m  $0.50\x1b[0m\x1b[31m  failure\x1b[0m\n"
        "\x1b[37m· plan#2  \x1b[0m\x1b[38;5;248m  9s\x1b[0m\x1b[38;5;248m  $0.10\x1b[0m"
        "\x1b[38;5;248m  resumed plan#1\x1b[0m\x1b[33m  fallback\x1b[0m\x1b[33m  outcome request\x1b[0m\n"
        "\x1b[38;5;248m│ \x1b[0m\x1b[37mdone\x1b[0m\n"
        "\x1b[33m┆ plan → budget.cost\x1b[0m\n"
        "\x1b[1;33m⬡ ship      parked 20s\x1b[0m\n"
        "\n"
        'run: observed "issue #5" · spent 1m39s · $1.02 · '
        "\x1b[1;33mparked at ship for 20s: Ship it?\x1b[0m\n",
        "",
    )


def test_a_node_run_cut_by_a_stop_draws_interrupted_rows_and_the_header_counts_its_active_time(
    dev_project: Path, frozen_clock: None, hold_run_lock: RunLockHolder
) -> None:
    write_record(dev_project, CHECKS_2_CUT_EVENTS, {"checks"})
    hold_run_lock(dev_project)
    assert render_view_lines(show_graph(dev_project)) == (
        "· plan#1    30s  $0.42\n"
        "│ done\n"
        "✗ checks#1  1m00s ─────┬ ✓ lint#1  2s  pass\n"
        "│ fail                 └ ✗ test#1  1m00s  $0.50  failure\n"
        "· plan#2    9s  $0.10\n"
        "│ done\n"
        "◇ checks#2  5s ────────┬ ✓ lint#2  1s  pass\n"
        "                       └ ◇ test#2  5s\n"
        "⚠ interrupted at checks\n"
        "│ resumed\n"
        "◆ checks#3  10s… ──────┬ ◆ lint#3  10s…\n"
        "                       └ ◆ test#3  10s…\n"
        "\n"
        'run: observed "issue #5" · spent 1m54s · $1.02 · running checks#3 10s…\n',
        "",
    )


def test_a_node_run_cut_by_a_resume_draws_no_duration_and_is_not_listed_as_running(
    dev_project: Path, frozen_clock: None, hold_run_lock: RunLockHolder
) -> None:
    write_record(dev_project, CHECKS_2_CUT_BY_RESUME_EVENTS, {"checks"})
    hold_run_lock(dev_project)
    assert render_view_lines(show_graph(dev_project)) == (
        """· plan#1    30s  $0.42
│ done
✗ checks#1  1m00s ─────┬ ✓ lint#1  2s  pass
│ fail                 └ ✗ test#1  1m00s  $0.50  failure
· plan#2    9s  $0.10
│ done
◇ checks#2 ────────────┬ ✓ lint#2  1s  pass
                       └ ◇ test#2
│ resumed
◆ checks#3  10s… ──────┬ ◆ lint#3  10s…
                       └ ◆ test#3  10s…

run: observed "issue #5" · spent 1m49s · $1.02 · running checks#3 10s…
""",
        "",
    )


def test_graph_follow_redraws_between_polls_and_ends_on_the_graph_of_the_stopped_run(
    dev_project: Path,
    frozen_clock: None,
    queue_actions: Callable[..., None],
    hold_run_lock: RunLockHolder,
) -> None:
    write_record(dev_project, AT_CHECKS_2_EVENTS, {"checks"})
    hold_run_lock(dev_project)
    queue_actions(
        *REDRAWS_WITHOUT_A_READ, lambda: append_events(dev_project, *CHECKS_2_ENDED_EVENTS)
    )
    frame_texts_and_finished_counts = [
        (render_view_lines(frame.lines)[0], frame.finished_line_count)
        for frame in follow_graph(dev_project, False)
    ]
    assert frame_texts_and_finished_counts == [
        *[(GRAPH_AT_CHECKS_2_OUTPUT, 6)] * 5,
        (GRAPH_CHECKS_2_ENDED_OUTPUT, 9),
    ]


def test_graph_follow_fades_the_current_glyph_between_frames(
    dev_project: Path,
    frozen_clock: None,
    queue_actions: Callable[..., None],
    hold_run_lock: RunLockHolder,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("COLORTERM", "truecolor")
    write_record(dev_project, AT_CHECKS_2_EVENTS, {"checks"})
    hold_run_lock(dev_project)
    queue_actions(
        *REDRAWS_WITHOUT_A_READ, lambda: append_events(dev_project, *CHECKS_2_ENDED_EVENTS)
    )
    frames = list(follow_graph(dev_project, False))
    assert render_view_lines(frames[0].lines, color=True) == (
        "\x1b[37m· plan#1  \x1b[0m\x1b[38;5;248m  30s\x1b[0m\x1b[38;5;248m  $0.42\x1b[0m\n"
        "\x1b[38;5;248m│ \x1b[0m\x1b[37mdone\x1b[0m\n"
        "\x1b[31m✗ checks#1\x1b[0m\x1b[38;5;248m  1m00s\x1b[0m\x1b[38;5;248m ─────\x1b[0m\x1b[38;5;248m┬ \x1b[0m"
        "\x1b[32m✓ lint#1\x1b[0m\x1b[38;5;248m  2s\x1b[0m\x1b[32m  pass\x1b[0m\n"
        "\x1b[38;5;248m│ \x1b[0m\x1b[31mfail\x1b[0m                 \x1b[38;5;248m└ \x1b[0m\x1b[31m✗ test#1\x1b[0m"
        "\x1b[38;5;248m  1m00s\x1b[0m\x1b[38;5;248m  $0.50\x1b[0m\x1b[31m  failure\x1b[0m\n"
        "\x1b[37m· plan#2  \x1b[0m\x1b[38;5;248m  9s\x1b[0m\x1b[38;5;248m  $0.10\x1b[0m\n"
        "\x1b[38;5;248m│ \x1b[0m\x1b[37mdone\x1b[0m\n"
        "\x1b[1;38;2;175;175;175m◆\x1b[0m\x1b[1m checks#2  20s…\x1b[0m\x1b[38;5;248m ──────\x1b[0m"
        "\x1b[38;5;248m┬ \x1b[0m\x1b[1;38;2;175;175;175m◆\x1b[0m\x1b[1m lint#2  20s…\x1b[0m\n"
        "                       \x1b[38;5;248m└ \x1b[0m\x1b[1;38;2;175;175;175m◆\x1b[0m\x1b[1m test#2  20s…\x1b[0m\n"
        "\n"
        'run: observed "issue #5" · spent 1m59s · $1.02 · \x1b[1mrunning checks#2 20s…\x1b[0m\n',
        "",
    )
    assert render_view_lines(frames[1].lines, color=True) == (
        "\x1b[37m· plan#1  \x1b[0m\x1b[38;5;248m  30s\x1b[0m\x1b[38;5;248m  $0.42\x1b[0m\n"
        "\x1b[38;5;248m│ \x1b[0m\x1b[37mdone\x1b[0m\n"
        "\x1b[31m✗ checks#1\x1b[0m\x1b[38;5;248m  1m00s\x1b[0m\x1b[38;5;248m ─────\x1b[0m\x1b[38;5;248m┬ \x1b[0m"
        "\x1b[32m✓ lint#1\x1b[0m\x1b[38;5;248m  2s\x1b[0m\x1b[32m  pass\x1b[0m\n"
        "\x1b[38;5;248m│ \x1b[0m\x1b[31mfail\x1b[0m                 \x1b[38;5;248m└ \x1b[0m\x1b[31m✗ test#1\x1b[0m"
        "\x1b[38;5;248m  1m00s\x1b[0m\x1b[38;5;248m  $0.50\x1b[0m\x1b[31m  failure\x1b[0m\n"
        "\x1b[37m· plan#2  \x1b[0m\x1b[38;5;248m  9s\x1b[0m\x1b[38;5;248m  $0.10\x1b[0m\n"
        "\x1b[38;5;248m│ \x1b[0m\x1b[37mdone\x1b[0m\n"
        "\x1b[1;38;2;200;200;200m◆\x1b[0m\x1b[1m checks#2  20s…\x1b[0m\x1b[38;5;248m ──────\x1b[0m"
        "\x1b[38;5;248m┬ \x1b[0m\x1b[1;38;2;200;200;200m◆\x1b[0m\x1b[1m lint#2  20s…\x1b[0m\n"
        "                       \x1b[38;5;248m└ \x1b[0m\x1b[1;38;2;200;200;200m◆\x1b[0m\x1b[1m test#2  20s…\x1b[0m\n"
        "\n"
        'run: observed "issue #5" · spent 1m59s · $1.02 · \x1b[1mrunning checks#2 20s…\x1b[0m\n',
        "",
    )


def test_graph_until_end_follows_through_a_park(
    dev_project: Path,
    frozen_clock: None,
    queue_actions: Callable[..., None],
    hold_run_lock: RunLockHolder,
) -> None:
    write_record(dev_project, PARKED_EVENTS, {"checks"})

    def resume_the_parked_run() -> None:
        hold_run_lock(dev_project)
        append_events(dev_project, *ENDED_EVENTS[13:])

    queue_actions(*REDRAWS_WITHOUT_A_READ, resume_the_parked_run)
    frame_texts_and_finished_counts = [
        (render_view_lines(frame.lines)[0], frame.finished_line_count)
        for frame in follow_graph(dev_project, True)
    ]
    assert frame_texts_and_finished_counts == [
        *[(GRAPH_PARKED_OUTPUT, 7)] * 5,
        (GRAPH_ENDED_OUTPUT, 18),
    ]


def test_graph_until_end_follows_through_an_interruption(
    dev_project: Path, queue_actions: Callable[..., None], hold_run_lock: RunLockHolder
) -> None:
    write_record(dev_project, ENDED_EVENTS[:-2], {"checks"})
    queue_actions(
        *REDRAWS_WITHOUT_A_READ,
        hold_run_lock(dev_project),
        *REDRAWS_WITHOUT_A_READ,
        lambda: append_events(dev_project, *INTERRUPTED_PR_RESUMED_EVENTS),
    )
    frames = list(follow_graph(dev_project, True))
    assert [frame.finished_line_count for frame in frames] == [*[15] * 10, 20]
    assert (
        render_view_lines(frames[-1].lines)[0]
        == """· plan#1    30s  $0.42
│ done
✗ checks#1  1m00s ─────┬ ✓ lint#1  2s  pass
│ fail                 └ ✗ test#1  1m00s  $0.50  failure
· plan#2    9s  $0.10
│ done
┆ plan → budget.cost
⬡ ship      1m40s
│ reject
· plan#3    30s  $0.50
│ done
✓ checks#2  1h00m ─────┬ ✓ lint#2  1s  pass
│ pass                 └ · test#2  1h00m  $0.75  pass
⬡ ship      2m50s
│ accept
◇ pr#1
│ resumed
· pr#2      10s  $0.20
│ done
END

run: observed "issue #5" · spent 1h02m · $2.47 · END
"""
    )


def test_graph_follow_on_a_run_that_exits_without_a_stop_is_an_error(
    dev_project: Path,
    frozen_clock: None,
    queue_actions: Callable[..., None],
    hold_run_lock: RunLockHolder,
) -> None:
    write_record(dev_project, AT_CHECKS_2_EVENTS, {"checks"})
    queue_actions(*REDRAWS_WITHOUT_A_READ, hold_run_lock(dev_project))
    frames: list[GraphFrame] = []
    with pytest.raises(RecordError) as error:
        frames.extend(follow_graph(dev_project, False))
    assert str(error.value) == "the run stopped without a stop event"
    assert [render_view_lines(frame.lines)[0] for frame in frames] == [
        *[GRAPH_AT_CHECKS_2_OUTPUT] * 5,
        """· plan#1    30s  $0.42
│ done
✗ checks#1  1m00s ─────┬ ✓ lint#1  2s  pass
│ fail                 └ ✗ test#1  1m00s  $0.50  failure
· plan#2    9s  $0.10
│ done
◆ checks#2   ──────────┬ ◆ lint#2
                       └ ◆ test#2

run: observed "issue #5" · spent 1m39s · $1.02 · interrupted at plan
""",
    ]


def test_graph_follow_pulses_the_resumed_glyph_until_the_fallback(
    dev_project: Path,
    frozen_clock: None,
    queue_actions: Callable[..., None],
    hold_run_lock: RunLockHolder,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("COLORTERM", "truecolor")
    write_record(dev_project, RESUMED_EVENTS_AT_PLAN_2, {"checks"})
    hold_run_lock(dev_project)
    queue_actions(
        *REDRAWS_WITHOUT_A_READ,
        lambda: append_events(dev_project, FALLBACK_EVENT),
        *REDRAWS_WITHOUT_A_READ,
        lambda: append_events(dev_project, *RESUMED_EVENTS[10:]),
    )
    frames = list(follow_graph(dev_project, False))
    frame_texts = [render_view_lines(frame.lines)[0] for frame in frames]
    assert len(frame_texts) == 11
    assert frame_texts[0] == GRAPH_RESUMED_AT_PLAN_2_OUTPUT
    assert render_view_lines(frames[0].lines, color=True) == (
        "\x1b[37m· plan#1  \x1b[0m\x1b[38;5;248m  30s\x1b[0m\x1b[38;5;248m  $0.42\x1b[0m\n"
        "\x1b[38;5;248m│ \x1b[0m\x1b[37mdone\x1b[0m\n"
        "\x1b[31m✗ checks#1\x1b[0m\x1b[38;5;248m  1m00s\x1b[0m\x1b[38;5;248m ───────────────\x1b[0m"
        "\x1b[38;5;248m┬ \x1b[0m\x1b[32m✓ lint#1\x1b[0m\x1b[38;5;248m  2s\x1b[0m\x1b[32m  pass\x1b[0m\n"
        "\x1b[38;5;248m│ \x1b[0m\x1b[31mfail\x1b[0m                           \x1b[38;5;248m└ \x1b[0m"
        "\x1b[31m✗ test#1\x1b[0m\x1b[38;5;248m  1m00s\x1b[0m\x1b[38;5;248m  $0.50\x1b[0m\x1b[31m  failure\x1b[0m\n"
        "\x1b[1;38;2;175;175;175m↻\x1b[0m\x1b[1m plan#2    29s…\x1b[0m\x1b[38;5;248m  resumed plan#1\x1b[0m\n"
        "\n"
        'run: observed "issue #5" · spent 1m59s · $0.92 · \x1b[1mrunning plan#2 29s…\x1b[0m\n',
        "",
    )
    assert frame_texts[5] == GRAPH_FELL_BACK_AT_PLAN_2_OUTPUT
    assert frame_texts[-1] == GRAPH_FELL_BACK_PARKED_OUTPUT


def build_review_events(*events: dict[str, Any]) -> list[dict[str, Any]]:
    """Build the journal of a run of branched_review whose map node run review#1 holds the events."""
    return [
        build_event("run", 0, workflow="branched_review", input="issue #9", start="review"),
        build_start_event("review#1", 0, kind="map"),
        *events,
    ]


def build_agent_events(
    node_run_name: str,
    branch_fields: dict[str, str],
    start_seconds: int,
    end_seconds: int,
    cost: float,
    **end_fields: Any,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build the start event and the end event of a fanned-out agent node run that passes."""
    return (
        build_start_event(
            node_run_name, start_seconds, None, kind="agent", harness="claude", **branch_fields
        ),
        build_end_event(
            node_run_name,
            end_seconds,
            outcome="pass",
            tone="success",
            cost=cost,
            **end_fields,
            **branch_fields,
        ),
    )


def build_command_events(
    node_run_name: str,
    branch_fields: dict[str, str],
    start_seconds: int,
    end_seconds: int,
    outcome: str = "pass",
    tone: str = "success",
    target: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build the start event and the end event of a fanned-out command node run."""
    return (
        build_start_event(node_run_name, start_seconds, None, kind="command", **branch_fields),
        build_end_event(
            node_run_name,
            end_seconds,
            outcome=outcome,
            tone=tone,
            target=target,
            cost=0,
            **branch_fields,
        ),
    )


def build_review_end_events(
    end_seconds: int, cost: float, **end_fields: Any
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build the end event of review#1 and the stop event of the run that ends with it."""
    spent_amounts = {"spent_time": end_seconds, "spent_cost": cost}
    return (
        build_end_event("review#1", end_seconds, cost=cost, **spent_amounts, **end_fields),
        build_event("stop", end_seconds, reason="end", node="review", **spent_amounts),
    )


def build_spec_review_loop_events() -> list[dict[str, Any]]:
    """Build a loop of spec-review, between whose node runs test-review#1 starts."""
    spec_review_1_start, spec_review_1_end = build_agent_events(
        "spec-review#1", SPEC_REVIEW_BRANCH_FIELDS, 0, 100, 2.1
    )
    check_1_start, check_1_end = build_command_events(
        "validate-spec-review#1", SPEC_REVIEW_BRANCH_FIELDS, 100, 102, "fail", "failure"
    )
    spec_review_2_start, spec_review_2_end = build_agent_events(
        "spec-review#2", SPEC_REVIEW_BRANCH_FIELDS, 102, 148, 0.5
    )
    test_review_start, test_review_end = build_agent_events(
        "test-review#1", TEST_REVIEW_BRANCH_FIELDS, 101, 145, 2.5
    )
    return build_review_events(
        spec_review_1_start,
        spec_review_1_end,
        check_1_start,
        test_review_start,
        check_1_end,
        spec_review_2_start,
        test_review_end,
        spec_review_2_end,
        *build_review_end_events(150, 5.1, outcome="pass", tone="success", target="END"),
    )


def build_three_branch_events() -> list[dict[str, Any]]:
    """Build three branches, of which the middle one runs a second node after all three start."""
    standards_review_fields = {"map": "review", "branch": "standards-review"}
    spec_review_start, spec_review_end = build_agent_events(
        "spec-review#1", SPEC_REVIEW_BRANCH_FIELDS, 0, 100, 2.1
    )
    standards_start, standards_end = build_agent_events(
        "standards-review#1", standards_review_fields, 0, 60, 1.0
    )
    test_review_start, test_review_end = build_agent_events(
        "test-review#1", TEST_REVIEW_BRANCH_FIELDS, 0, 145, 2.5
    )
    return build_review_events(
        spec_review_start,
        standards_start,
        test_review_start,
        standards_end,
        *build_command_events("validate-standards-review#1", standards_review_fields, 60, 62),
        spec_review_end,
        test_review_end,
        *build_review_end_events(150, 5.6, outcome="pass", tone="success", target="END"),
    )


def build_failed_and_killed_events() -> list[dict[str, Any]]:
    """Build a branch whose agent fails and a branch whose check the hard limit kills."""
    spec_review_start, spec_review_end = build_agent_events(
        "spec-review#1", SPEC_REVIEW_BRANCH_FIELDS, 0, 100, 2.1
    )
    test_review_start, _ = build_agent_events(
        "test-review#1", TEST_REVIEW_BRANCH_FIELDS, 0, 120, 0.5
    )
    check_start, _ = build_command_events(
        "validate-spec-review#1", SPEC_REVIEW_BRANCH_FIELDS, 100, 150
    )
    kill_message = "node 'validate-spec-review': budget.time_hard of 150 s reached"
    spent_amounts = {"spent_time": 150, "spent_cost": 2.6}
    return build_review_events(
        spec_review_start,
        test_review_start,
        spec_review_end,
        check_start,
        build_end_event(
            "test-review#1",
            120,
            failure="node 'test-review': agent exited with code 1",
            cost=0.5,
            **TEST_REVIEW_BRANCH_FIELDS,
        ),
        build_end_event(
            "validate-spec-review#1",
            150,
            failure=kill_message,
            cost=0,
            **SPEC_REVIEW_BRANCH_FIELDS,
        ),
        build_end_event(
            "review#1",
            150,
            failure="node 'review': budget.time_hard of 150 s reached",
            cost=2.6,
            **spent_amounts,
        ),
        build_event("stop", 150, reason="budget", node="review", **spent_amounts),
    )


@pytest.mark.parametrize(
    ("events", "expected_output"),
    [
        pytest.param(
            build_spec_review_loop_events(),
            """✓ review#1  2m30s ┬ ✓ spec-review#1  1m40s  $2.10  pass
│ pass            │ ✗ validate-spec-review#1  2s  fail
│                 │ ✓ spec-review#2  46s  $0.50  pass
│                 └ ✓ test-review#1  44s  $2.50  pass
END

run: branched_review "issue #9" · spent 2m30s · $5.10 · END
""",
            id="loop-in-the-first-of-two-branches",
        ),
        pytest.param(
            build_review_events(
                *build_agent_events("spec-review#1", SPEC_REVIEW_BRANCH_FIELDS, 0, 100, 2.1),
                *build_command_events(
                    "validate-spec-review#1", SPEC_REVIEW_BRANCH_FIELDS, 100, 102
                ),
                *build_review_end_events(102, 2.1, outcome="pass", tone="success", target="END"),
            ),
            """✓ review#1  1m42s ─ ✓ spec-review#1  1m40s  $2.10  pass
│ pass              ✓ validate-spec-review#1  2s  pass
END

run: branched_review "issue #9" · spent 1m42s · $2.10 · END
""",
            id="one-group",
        ),
        pytest.param(
            build_three_branch_events(),
            """✓ review#1  2m30s ┬ ✓ spec-review#1  1m40s  $2.10  pass
│ pass            ├ ✓ standards-review#1  1m00s  $1.00  pass
│                 │ ✓ validate-standards-review#1  2s  pass
│                 └ ✓ test-review#1  2m25s  $2.50  pass
END

run: branched_review "issue #9" · spent 2m30s · $5.60 · END
""",
            id="three-groups",
        ),
        pytest.param(
            build_failed_and_killed_events(),
            """✗ review#1  2m30s ┬ ✓ spec-review#1  1m40s  $2.10  pass
│                 │ ✗ validate-spec-review#1  50s  failure
│                 └ ✗ test-review#1  2m00s  $0.50  failure
⚠ budget at review

run: branched_review "issue #9" · spent 2m30s · $2.60 · budget at review
""",
            id="failed-and-killed-node-runs",
        ),
    ],
)
def test_show_graph_draws_the_node_runs_of_each_branch_as_one_group_in_start_order(
    project: Path, events: list[dict[str, Any]], expected_output: str
) -> None:
    write_record(project, events, {"review"})
    assert render_view_lines(show_graph(project)) == (expected_output, "")


def test_graph_follow_draws_a_new_node_run_of_the_first_branch_above_the_rows_of_the_second_branch(
    project: Path,
    frozen_clock: None,
    queue_actions: Callable[..., None],
    hold_run_lock: RunLockHolder,
) -> None:
    write_record(project, AT_REVIEW_1_EVENTS, {"review"})
    hold_run_lock(project)
    queue_actions(
        *REDRAWS_WITHOUT_A_READ,
        lambda: append_events(project, VALIDATE_SPEC_REVIEW_1_START_EVENT),
        *REDRAWS_WITHOUT_A_READ,
        lambda: append_events(project, *REVIEW_1_ENDED_EVENTS),
    )
    frame_texts_and_finished_counts = [
        (render_view_lines(frame.lines)[0], frame.finished_line_count)
        for frame in follow_graph(project, False)
    ]
    text_before_the_check = """◆ review#1  2m00s… ┬ ✓ spec-review#1  1m40s  $2.10  pass
                   └ ◆ test-review#1  2m00s…

run: branched_review "issue #9" · spent 2m00s · running review#1 2m00s…
"""
    text_with_the_check = """◆ review#1  2m00s… ┬ ✓ spec-review#1  1m40s  $2.10  pass
                   │ ◆ validate-spec-review#1  20s…
                   └ ◆ test-review#1  2m00s…

run: branched_review "issue #9" · spent 2m00s · running review#1 2m00s…
"""
    assert frame_texts_and_finished_counts == [
        *[(text_before_the_check, 0)] * 5,
        *[(text_with_the_check, 0)] * 5,
        (GRAPH_REVIEW_1_ENDED_OUTPUT, 4),
    ]


# The run event and implement#1, with which the examples of #780 begin.
IMPLEMENT_1_ENDED_EVENTS: list[dict[str, Any]] = [
    build_event("run", 0, workflow="budgeted_review", input="issue #9", start="implement"),
    build_start_event("implement#1", 0, kind="agent", harness="claude"),
    build_end_event(
        "implement#1",
        300,
        outcome="pass",
        tone="success",
        target="review",
        cost=9.4,
        spent_time=300,
        spent_cost=9.4,
    ),
]


def build_stopped_branch_events() -> list[dict[str, Any]]:
    """Build Example 2 of #780: the cost limit stops the branch of spec-review after its review."""
    spec_review_start, spec_review_end = build_agent_events(
        "spec-review#1",
        SPEC_REVIEW_BRANCH_FIELDS,
        300,
        400,
        2.1,
        target="validate-spec-review",
    )
    test_review_start, test_review_end = build_agent_events(
        "test-review#1", TEST_REVIEW_BRANCH_FIELDS, 300, 445, 2.5
    )
    spent_amounts = {"spent_time": 445, "spent_cost": 14.0}
    return [
        *IMPLEMENT_1_ENDED_EVENTS,
        build_start_event("review#1", 300, kind="map"),
        spec_review_start,
        test_review_start,
        spec_review_end,
        build_event(
            "budget",
            400,
            node="spec-review",
            budget="budget.cost",
            target=None,
            **SPEC_REVIEW_BRANCH_FIELDS,
        ),
        test_review_end,
        build_end_event(
            "review#1",
            445,
            failure="node 'review': budget.cost of 10 USD reached",
            cost=4.6,
            **spent_amounts,
        ),
        build_event("stop", 445, reason="budget", node="review", **spent_amounts),
    ]


def build_branch_budget_transition_events() -> list[dict[str, Any]]:
    """Build Example 3 of #780: the check of spec-review takes the budget transition of its visits."""
    spec_review_1_start, spec_review_1_end = build_agent_events(
        "spec-review#1",
        SPEC_REVIEW_BRANCH_FIELDS,
        300,
        400,
        2.1,
        target="validate-spec-review",
        session="spec-1",
    )
    test_review_start, test_review_end = build_agent_events(
        "test-review#1", TEST_REVIEW_BRANCH_FIELDS, 300, 445, 2.5
    )
    spent_amounts = {"spent_time": 472, "spent_cost": 14.6}
    return [
        *IMPLEMENT_1_ENDED_EVENTS,
        build_start_event("review#1", 300, kind="map"),
        spec_review_1_start,
        test_review_start,
        spec_review_1_end,
        build_start_event(
            "validate-spec-review#1", 400, None, kind="command", **SPEC_REVIEW_BRANCH_FIELDS
        ),
        build_end_event(
            "validate-spec-review#1",
            402,
            outcome="fail",
            tone="failure",
            target="spec-review",
            cost=0,
            **SPEC_REVIEW_BRANCH_FIELDS,
        ),
        build_event(
            "budget",
            402,
            node="validate-spec-review",
            budget="validate-spec-review.budget.visits",
            target="spec-review",
            **SPEC_REVIEW_BRANCH_FIELDS,
        ),
        build_start_event(
            "spec-review#2",
            402,
            None,
            kind="agent",
            harness="claude",
            session="spec-1",
            **SPEC_REVIEW_BRANCH_FIELDS,
        ),
        test_review_end,
        build_end_event(
            "spec-review#2",
            470,
            outcome="pass",
            tone="success",
            target="validate-spec-review",
            cost=0.6,
            **SPEC_REVIEW_BRANCH_FIELDS,
        ),
        *build_command_events("validate-spec-review#2", SPEC_REVIEW_BRANCH_FIELDS, 470, 472),
        build_end_event(
            "review#1",
            472,
            outcome="pass",
            tone="success",
            target="END",
            cost=5.2,
            **spent_amounts,
        ),
        build_event("stop", 472, reason="end", node="review", **spent_amounts),
    ]


@pytest.mark.parametrize(
    ("events", "expected_output"),
    [
        pytest.param(
            build_stopped_branch_events(),
            """✓ implement#1  5m00s  $9.40
│ pass
✗ review#1     2m25s ───────┬ ✓ spec-review#1  1m40s  $2.10  pass
│                           │ ┆ spec-review → budget.cost  validate-spec-review not started
│                           └ ✓ test-review#1  2m25s  $2.50  pass
⚠ budget at review

run: budgeted_review "issue #9" · spent 7m25s · $14.00 · budget at review
""",
            id="branch-that-stops",
        ),
        pytest.param(
            build_branch_budget_transition_events(),
            """✓ implement#1  5m00s  $9.40
│ pass
✓ review#1     2m52s ───────┬ ✓ spec-review#1  1m40s  $2.10  pass
│ pass                      │ ✗ validate-spec-review#1  2s  fail
│                           │ ┆ validate-spec-review → validate-spec-review.budget.visits
│                           │ ✓ spec-review#2  1m08s  $0.60  resumed spec-review#1  pass
│                           │ ✓ validate-spec-review#2  2s  pass
│                           └ ✓ test-review#1  2m25s  $2.50  pass
END

run: budgeted_review "issue #9" · spent 7m52s · $14.60 · END
""",
            id="budget-transition-between-two-node-runs",
        ),
    ],
)
def test_show_graph_draws_a_budget_event_of_a_branch_below_the_node_run_that_reached_the_budget(
    project: Path, events: list[dict[str, Any]], expected_output: str
) -> None:
    write_record(project, events, {"review"})
    assert render_view_lines(show_graph(project)) == (expected_output, "")


def test_show_graph_draws_a_budget_transition_to_end_as_the_last_row_of_the_group_in_yellow(
    project: Path,
) -> None:
    spec_review_start, spec_review_end = build_agent_events(
        "spec-review#1", SPEC_REVIEW_BRANCH_FIELDS, 0, 100, 2.1
    )
    test_review_start, test_review_end = build_agent_events(
        "test-review#1", TEST_REVIEW_BRANCH_FIELDS, 0, 145, 2.5
    )
    events = build_review_events(
        spec_review_start,
        test_review_start,
        spec_review_end,
        *build_command_events(
            "validate-spec-review#1", SPEC_REVIEW_BRANCH_FIELDS, 100, 102, "fail", "failure"
        ),
        build_event(
            "budget",
            102,
            node="validate-spec-review",
            budget="validate-spec-review.budget.visits",
            target="END",
            **SPEC_REVIEW_BRANCH_FIELDS,
        ),
        test_review_end,
        *build_review_end_events(150, 4.6, outcome="fail", tone="failure", target="END"),
    )
    write_record(project, events, {"review"})
    assert render_view_lines(show_graph(project), color=True) == (
        "\x1b[31m✗ review#1\x1b[0m\x1b[38;5;248m  2m30s\x1b[0m\x1b[38;5;248m \x1b[0m"
        "\x1b[38;5;248m┬ \x1b[0m\x1b[32m✓ spec-review#1\x1b[0m\x1b[38;5;248m  1m40s\x1b[0m"
        "\x1b[38;5;248m  $2.10\x1b[0m\x1b[32m  pass\x1b[0m\n"
        "\x1b[38;5;248m│ \x1b[0m\x1b[31mfail\x1b[0m            "
        "\x1b[38;5;248m│ \x1b[0m\x1b[31m✗ validate-spec-review#1\x1b[0m"
        "\x1b[38;5;248m  2s\x1b[0m\x1b[31m  fail\x1b[0m\n"
        "\x1b[38;5;248m│                 \x1b[0m\x1b[38;5;248m│ \x1b[0m"
        "\x1b[33m┆ validate-spec-review → validate-spec-review.budget.visits\x1b[0m\n"
        "\x1b[38;5;248m│                 \x1b[0m\x1b[38;5;248m└ \x1b[0m"
        "\x1b[32m✓ test-review#1\x1b[0m\x1b[38;5;248m  2m25s\x1b[0m\x1b[38;5;248m  $2.50\x1b[0m"
        "\x1b[32m  pass\x1b[0m\n"
        "\x1b[32mEND\x1b[0m\n"
        "\n"
        'run: branched_review "issue #9" · spent 2m30s · $4.60 · \x1b[32mEND\x1b[0m\n',
        "",
    )


def build_resumed_fan_out_events() -> list[dict[str, Any]]:
    """Build Example 1 of #780: an interrupt cuts spec-review#2, and the run resumes."""
    spec_review_1_start, spec_review_1_end = build_agent_events(
        "spec-review#1",
        SPEC_REVIEW_BRANCH_FIELDS,
        300,
        400,
        2.1,
        target="validate-spec-review",
        session="spec-1",
    )
    test_review_start, test_review_end = build_agent_events(
        "test-review#1", TEST_REVIEW_BRANCH_FIELDS, 300, 445, 2.5
    )
    session_fields = {"kind": "agent", "harness": "claude", "session": "spec-1"}
    interrupted_amounts = {"spent_time": 450, "spent_cost": 14.0}
    spent_amounts = {"spent_time": 502, "spent_cost": 14.5}
    return [
        *IMPLEMENT_1_ENDED_EVENTS,
        build_start_event("review#1", 300, kind="map"),
        spec_review_1_start,
        test_review_start,
        spec_review_1_end,
        *build_command_events(
            "validate-spec-review#1", SPEC_REVIEW_BRANCH_FIELDS, 400, 402, "fail", "failure"
        ),
        build_start_event(
            "spec-review#2", 402, None, **session_fields, **SPEC_REVIEW_BRANCH_FIELDS
        ),
        test_review_end,
        build_event("stop", 450, reason="interrupted", node="review", **interrupted_amounts),
        build_event("resume", 500),
        build_start_event("review#2", 500, kind="map", kept_branches={"test-review": "pass"}),
        build_start_event(
            "spec-review#3", 500, None, **session_fields, **SPEC_REVIEW_BRANCH_FIELDS
        ),
        build_end_event(
            "spec-review#3",
            550,
            outcome="pass",
            tone="success",
            target="validate-spec-review",
            cost=0.5,
            **SPEC_REVIEW_BRANCH_FIELDS,
        ),
        *build_command_events("validate-spec-review#2", SPEC_REVIEW_BRANCH_FIELDS, 550, 552),
        build_end_event(
            "review#2",
            552,
            outcome="pass",
            tone="success",
            target="END",
            cost=0.5,
            **spent_amounts,
        ),
        build_event("stop", 552, reason="end", node="review", **spent_amounts),
    ]


def test_show_graph_draws_the_kept_branch_above_the_branch_that_goes_on(project: Path) -> None:
    write_record(project, build_resumed_fan_out_events(), {"review"})
    assert render_view_lines(show_graph(project)) == (
        """✓ implement#1  5m00s  $9.40
│ pass
◇ review#1     2m30s ───────┬ ✓ spec-review#1  1m40s  $2.10  pass
                            │ ✗ validate-spec-review#1  2s  fail
                            │ ↻ spec-review#2  48s  resumed spec-review#1
                            └ ✓ test-review#1  2m25s  $2.50  pass
⚠ interrupted at review
│ resumed
✓ review#2     52s ─────────┬ ✓ test-review  kept from review#1  pass
│ pass                      └ ✓ spec-review#3  50s  $0.50  resumed spec-review#1  pass
│                             ✓ validate-spec-review#2  2s  pass
END

run: budgeted_review "issue #9" · spent 8m22s · $14.50 · END
""",
        "",
    )


@pytest.mark.parametrize(
    ("end_fields", "spec_review_row", "kept_branch_row"),
    [
        pytest.param(
            {"tone": "success"},
            "\x1b[32m✓ spec-review#1\x1b[0m\x1b[38;5;248m  1s\x1b[0m\x1b[32m  done\x1b[0m",
            "\x1b[32m✓ spec-review\x1b[0m\x1b[38;5;248m  kept from review#1\x1b[0m"
            "\x1b[32m  done\x1b[0m",
            id="success",
        ),
        pytest.param(
            {"tone": "attention"},
            "\x1b[33m! spec-review#1\x1b[0m\x1b[38;5;248m  1s\x1b[0m\x1b[33m  done\x1b[0m",
            "\x1b[33m! spec-review\x1b[0m\x1b[38;5;248m  kept from review#1\x1b[0m"
            "\x1b[33m  done\x1b[0m",
            id="attention",
        ),
        pytest.param(
            {"tone": "failure"},
            "\x1b[31m✗ spec-review#1\x1b[0m\x1b[38;5;248m  1s\x1b[0m\x1b[31m  done\x1b[0m",
            "\x1b[31m✗ spec-review\x1b[0m\x1b[38;5;248m  kept from review#1\x1b[0m"
            "\x1b[31m  done\x1b[0m",
            id="failure",
        ),
        pytest.param(
            {"tone": "neutral"},
            "\x1b[37m· spec-review#1\x1b[0m\x1b[38;5;248m  1s\x1b[0m\x1b[37m  done\x1b[0m",
            "\x1b[37m· spec-review\x1b[0m\x1b[38;5;248m  kept from review#1\x1b[0m"
            "\x1b[37m  done\x1b[0m",
            id="neutral",
        ),
        pytest.param(
            {},
            "\x1b[37m· spec-review#1\x1b[0m\x1b[38;5;248m  1s\x1b[0m\x1b[37m  done\x1b[0m",
            "\x1b[37m· spec-review\x1b[0m\x1b[38;5;248m  kept from review#1\x1b[0m"
            "\x1b[37m  done\x1b[0m",
            id="end-event-without-tone",
        ),
        pytest.param(
            None,
            "◇ spec-review#1",
            "\x1b[37m· spec-review\x1b[0m\x1b[38;5;248m  kept from review#1\x1b[0m"
            "\x1b[37m  done\x1b[0m",
            id="no-end-event",
        ),
    ],
)
def test_show_graph_draws_a_kept_branch_with_the_glyph_and_the_color_of_the_tone_of_its_outcome(
    project: Path, end_fields: dict[str, str] | None, spec_review_row: str, kept_branch_row: str
) -> None:
    spent_amounts = {"spent_time": 1, "spent_cost": 0}
    end_events = (
        []
        if end_fields is None
        else [
            build_end_event(
                "spec-review#1",
                1,
                outcome="done",
                target="END",
                cost=0,
                **end_fields,
                **SPEC_REVIEW_BRANCH_FIELDS,
            )
        ]
    )
    events = build_review_events(
        build_start_event("spec-review#1", 0, None, kind="command", **SPEC_REVIEW_BRANCH_FIELDS),
        *end_events,
        build_event("resume", 2),
        build_start_event("review#2", 2, kind="map", kept_branches={"spec-review": "done"}),
        build_end_event(
            "review#2", 3, outcome="pass", tone="success", target="END", cost=0, **spent_amounts
        ),
        build_event("stop", 3, reason="end", node="review", **spent_amounts),
    )
    write_record(project, events, {"review"})
    assert render_view_lines(show_graph(project), color=True) == (
        "◇ review#1\x1b[38;5;248m ────\x1b[0m\x1b[38;5;248m─ \x1b[0m" + spec_review_row + "\n"
        "\x1b[38;5;248m│ \x1b[0m\x1b[38;5;248mresumed\x1b[0m\n"
        "\x1b[32m✓ review#2\x1b[0m\x1b[38;5;248m  1s\x1b[0m\x1b[38;5;248m \x1b[0m"
        "\x1b[38;5;248m─ \x1b[0m" + kept_branch_row + "\n"
        "\x1b[38;5;248m│ \x1b[0m\x1b[32mpass\x1b[0m\n"
        "\x1b[32mEND\x1b[0m\n"
        "\n"
        'run: branched_review "issue #9" · spent 1s · \x1b[32mEND\x1b[0m\n',
        "",
    )


def test_show_graph_draws_one_row_per_kept_branch_for_a_map_node_run_that_starts_no_node_run(
    project: Path,
) -> None:
    interrupted_amounts = {"spent_time": 2, "spent_cost": 0}
    events = build_review_events(
        *build_command_events("test-review#1", TEST_REVIEW_BRANCH_FIELDS, 0, 1),
        *build_command_events("spec-review#1", SPEC_REVIEW_BRANCH_FIELDS, 0, 1),
        build_event("stop", 2, reason="interrupted", node="review", **interrupted_amounts),
        build_event("resume", 3),
        build_start_event(
            "review#2", 3, kind="map", kept_branches={"spec-review": "pass", "test-review": "pass"}
        ),
        build_end_event(
            "review#2",
            3,
            outcome="pass",
            tone="success",
            target="END",
            cost=0,
            **interrupted_amounts,
        ),
        build_event("stop", 3, reason="end", node="review", **interrupted_amounts),
    )
    write_record(project, events, {"review"})
    assert render_view_lines(show_graph(project)) == (
        """◇ review#1  2s ┬ ✓ test-review#1  1s  pass
               └ ✓ spec-review#1  1s  pass
⚠ interrupted at review
│ resumed
✓ review#2  0s ┬ ✓ spec-review  kept from review#1  pass
│ pass         └ ✓ test-review  kept from review#1  pass
END

run: branched_review "issue #9" · spent 2s · END
""",
        "",
    )


def build_waiting_branch_events() -> list[dict[str, Any]]:
    """Build Example 4 of #780: the branch of spec-review waits while summary runs and after it."""
    spec_review_start, spec_review_end = build_agent_events(
        "spec-review#1", SPEC_REVIEW_BRANCH_FIELDS, 300, 400, 2.1
    )
    test_review_start, test_review_end = build_agent_events(
        "test-review#1", TEST_REVIEW_BRANCH_FIELDS, 300, 445, 2.5
    )
    first_amounts = {"spent_time": 445, "spent_cost": 14.0}
    spent_amounts = {"spent_time": 447, "spent_cost": 14.0}
    failure = "node 'validate-spec-review': validate-spec-review.budget.visits of 3 reached"
    return [
        *IMPLEMENT_1_ENDED_EVENTS,
        build_start_event("review#1", 300, kind="map"),
        spec_review_start,
        test_review_start,
        spec_review_end,
        *build_command_events(
            "validate-spec-review#1",
            SPEC_REVIEW_BRANCH_FIELDS,
            400,
            402,
            "fail",
            "failure",
            target="spec-review",
        ),
        build_event(
            "budget",
            402,
            node="validate-spec-review",
            budget="validate-spec-review.budget.visits",
            target=None,
            **SPEC_REVIEW_BRANCH_FIELDS,
        ),
        test_review_end,
        build_end_event("review#1", 445, failure=failure, cost=4.6, **first_amounts),
        build_event("budget", 445, node="review", budget="budget.cost", target="summary"),
        build_start_event("summary#1", 445, kind="command"),
        build_end_event(
            "summary#1",
            447,
            outcome="pass",
            tone="success",
            target="CONTINUE",
            cost=0,
            **spent_amounts,
        ),
        build_start_event("review#2", 447, kind="map", kept_branches={"test-review": "pass"}),
        build_end_event("review#2", 447, failure=failure, cost=0, **spent_amounts),
        build_event("stop", 447, reason="budget", node="review", **spent_amounts),
    ]


@pytest.mark.parametrize(
    ("color", "expected_output"),
    [
        pytest.param(
            False,
            """✓ implement#1  5m00s  $9.40
│ pass
✗ review#1     2m25s ───────┬ ✓ spec-review#1  1m40s  $2.10  pass
│                           │ ✗ validate-spec-review#1  2s  fail
│                           │ ┆ validate-spec-review → validate-spec-review.budget.visits  spec-review not started
│                           └ ✓ test-review#1  2m25s  $2.50  pass
┆ review → budget.cost
✓ summary#1    2s
│ pass
✗ review#2     0s ──────────┬ ✓ test-review  kept from review#1  pass
│                           └ ┆ validate-spec-review → validate-spec-review.budget.visits  spec-review not started
⚠ budget at review

run: budgeted_review "issue #9" · spent 7m27s · $14.00 · budget at review
""",
            id="plain",
        ),
        pytest.param(
            True,
            "\x1b[32m✓ implement#1\x1b[0m\x1b[38;5;248m  5m00s\x1b[0m\x1b[38;5;248m  $9.40\x1b[0m\n"
            "\x1b[38;5;248m│ \x1b[0m\x1b[32mpass\x1b[0m\n"
            "\x1b[31m✗ review#1   \x1b[0m\x1b[38;5;248m  2m25s\x1b[0m\x1b[38;5;248m ───────\x1b[0m"
            "\x1b[38;5;248m┬ \x1b[0m\x1b[32m✓ spec-review#1\x1b[0m\x1b[38;5;248m  1m40s\x1b[0m"
            "\x1b[38;5;248m  $2.10\x1b[0m\x1b[32m  pass\x1b[0m\n"
            "\x1b[38;5;248m│                           \x1b[0m\x1b[38;5;248m│ \x1b[0m"
            "\x1b[31m✗ validate-spec-review#1\x1b[0m\x1b[38;5;248m  2s\x1b[0m\x1b[31m  fail\x1b[0m\n"
            "\x1b[38;5;248m│                           \x1b[0m\x1b[38;5;248m│ \x1b[0m"
            "\x1b[33m┆ validate-spec-review → validate-spec-review.budget.visits"
            "  spec-review not started\x1b[0m\n"
            "\x1b[38;5;248m│                           \x1b[0m\x1b[38;5;248m└ \x1b[0m"
            "\x1b[32m✓ test-review#1\x1b[0m\x1b[38;5;248m  2m25s\x1b[0m\x1b[38;5;248m  $2.50\x1b[0m"
            "\x1b[32m  pass\x1b[0m\n"
            "\x1b[33m┆ review → budget.cost\x1b[0m\n"
            "\x1b[32m✓ summary#1  \x1b[0m\x1b[38;5;248m  2s\x1b[0m\n"
            "\x1b[38;5;248m│ \x1b[0m\x1b[32mpass\x1b[0m\n"
            "\x1b[31m✗ review#2   \x1b[0m\x1b[38;5;248m  0s\x1b[0m\x1b[38;5;248m ──────────\x1b[0m"
            "\x1b[38;5;248m┬ \x1b[0m\x1b[32m✓ test-review\x1b[0m"
            "\x1b[38;5;248m  kept from review#1\x1b[0m\x1b[32m  pass\x1b[0m\n"
            "\x1b[38;5;248m│                           \x1b[0m\x1b[38;5;248m└ \x1b[0m"
            "\x1b[33m┆ validate-spec-review → validate-spec-review.budget.visits"
            "  spec-review not started\x1b[0m\n"
            "\x1b[1;33m⚠ budget at review\x1b[0m\n"
            "\n"
            'run: budgeted_review "issue #9" · spent 7m27s · $14.00 · '
            "\x1b[1;33mbudget at review\x1b[0m\n",
            id="colored",
        ),
    ],
)
def test_show_graph_draws_one_row_for_a_branch_that_waits(
    project: Path, color: bool, expected_output: str
) -> None:
    write_record(project, build_waiting_branch_events(), {"review"})
    assert render_view_lines(show_graph(project), color=color) == (expected_output, "")


def build_branch_budget_stop(
    node_name: str, budget_name: str, offset_seconds: int, branch_fields: dict[str, str]
) -> dict[str, Any]:
    """Build the budget event of a branch that stops after a node run of the node."""
    return build_event(
        "budget",
        offset_seconds,
        node=node_name,
        budget=budget_name,
        target=None,
        **branch_fields,
    )


def test_show_graph_orders_the_branches_that_wait_by_their_last_budget_events(
    project: Path,
) -> None:
    spec_review_start, spec_review_end = build_command_events(
        "spec-review#1", SPEC_REVIEW_BRANCH_FIELDS, 0, 2, target="validate-spec-review"
    )
    test_review_start, test_review_end = build_command_events(
        "test-review#1",
        TEST_REVIEW_BRANCH_FIELDS,
        0,
        1,
        "fail",
        "failure",
        target="test-review",
    )
    stopped_amounts = {"spent_time": 3, "spent_cost": 0}
    interrupted_amounts = {"spent_time": 4, "spent_cost": 0}
    events = build_review_events(
        spec_review_start,
        test_review_start,
        test_review_end,
        build_branch_budget_stop(
            "test-review", "test-review.budget.visits", 1, TEST_REVIEW_BRANCH_FIELDS
        ),
        spec_review_end,
        *build_command_events(
            "validate-spec-review#1",
            SPEC_REVIEW_BRANCH_FIELDS,
            2,
            3,
            "fail",
            "failure",
            target="spec-review",
        ),
        build_branch_budget_stop(
            "validate-spec-review", "budget.cost", 3, SPEC_REVIEW_BRANCH_FIELDS
        ),
        build_end_event("review#1", 3, failure="stopped", cost=0, **stopped_amounts),
        build_event("stop", 3, reason="budget", node="review", **stopped_amounts),
        build_event("resume", 4),
        build_start_event("review#2", 4, kind="map", kept_branches={}),
        build_event("stop", 5, reason="interrupted", node="review", **interrupted_amounts),
    )
    write_record(project, events, {"review"})
    assert render_view_lines(show_graph(project)) == (
        """✗ review#1  3s ┬ ✓ spec-review#1  2s  pass
│              │ ✗ validate-spec-review#1  1s  fail
│              │ ┆ validate-spec-review → budget.cost  spec-review not started
│              └ ✗ test-review#1  1s  fail
│                ┆ test-review → test-review.budget.visits  test-review not started
⚠ budget at review
│ resumed
◇ review#2  1s ┬ ┆ test-review → test-review.budget.visits  test-review not started
               └ ┆ validate-spec-review → budget.cost  spec-review not started
⚠ interrupted at review

run: branched_review "issue #9" · spent 4s · interrupted at review
""",
        "",
    )


def test_show_graph_draws_the_kept_branches_then_the_branches_that_wait_then_the_other_branches(
    project: Path,
) -> None:
    standards_review_fields = {"map": "review", "branch": "standards-review"}
    standards_start, _ = build_command_events("standards-review#1", standards_review_fields, 0, 1)
    spec_review_start, spec_review_end = build_command_events(
        "spec-review#1", SPEC_REVIEW_BRANCH_FIELDS, 0, 2, target="validate-spec-review"
    )
    test_review_start, test_review_end = build_command_events(
        "test-review#1", TEST_REVIEW_BRANCH_FIELDS, 0, 3
    )
    first_amounts = {"spent_time": 3, "spent_cost": 0}
    spent_amounts = {"spent_time": 4, "spent_cost": 0}
    events = build_review_events(
        standards_start,
        spec_review_start,
        test_review_start,
        build_end_event(
            "standards-review#1", 1, failure="failed", cost=0, **standards_review_fields
        ),
        spec_review_end,
        build_branch_budget_stop(
            "spec-review", "spec-review.budget.visits", 2, SPEC_REVIEW_BRANCH_FIELDS
        ),
        test_review_end,
        build_end_event("review#1", 3, failure="stopped", cost=0, **first_amounts),
        build_event("stop", 3, reason="budget", node="review", **first_amounts),
        build_event("resume", 4),
        build_start_event("review#2", 4, kind="map", kept_branches={"test-review": "pass"}),
        *build_command_events("standards-review#2", standards_review_fields, 4, 5),
        build_end_event("review#2", 5, failure="stopped", cost=0, **spent_amounts),
        build_event("stop", 5, reason="budget", node="review", **spent_amounts),
    )
    write_record(project, events, {"review"})
    assert render_view_lines(show_graph(project)) == (
        """✗ review#1  3s ┬ ✗ standards-review#1  1s  failure
│              ├ ✓ spec-review#1  2s  pass
│              │ ┆ spec-review → spec-review.budget.visits  validate-spec-review not started
│              └ ✓ test-review#1  3s  pass
⚠ budget at review
│ resumed
✗ review#2  1s ┬ ✓ test-review  kept from review#1  pass
│              ├ ┆ spec-review → spec-review.budget.visits  validate-spec-review not started
│              └ ✓ standards-review#2  1s  pass
⚠ budget at review

run: branched_review "issue #9" · spent 4s · budget at review
""",
        "",
    )


def test_show_graph_draws_a_map_node_run_that_goes_on_with_a_fan_out_without_an_earlier_map_node_run(
    project: Path,
) -> None:
    spent_amounts = {"spent_time": 1, "spent_cost": 0}
    events = [
        build_event("run", 0, workflow="branched_review", input="issue #9", start="review"),
        build_start_event("review#1", 0, kind="map", kept_branches={}),
        *build_command_events("spec-review#1", SPEC_REVIEW_BRANCH_FIELDS, 0, 1),
        build_end_event(
            "review#1", 1, outcome="pass", tone="success", target="END", cost=0, **spent_amounts
        ),
        build_event("stop", 1, reason="end", node="review", **spent_amounts),
    ]
    write_record(project, events, {"review"})
    assert render_view_lines(show_graph(project)) == (
        """✓ review#1  1s ─ ✓ spec-review#1  1s  pass
│ pass
END

run: branched_review "issue #9" · spent 1s · END
""",
        "",
    )


def build_waiting_spec_review_events(*later_events: dict[str, Any]) -> list[dict[str, Any]]:
    """Build a review#1 whose cost limit stops the branch of spec-review, then the later events."""
    spec_review_start, spec_review_end = build_command_events(
        "spec-review#1", SPEC_REVIEW_BRANCH_FIELDS, 0, 1, target="validate-spec-review"
    )
    test_review_start, test_review_end = build_command_events(
        "test-review#1", TEST_REVIEW_BRANCH_FIELDS, 0, 2
    )
    stopped_amounts = {"spent_time": 2, "spent_cost": 0}
    return build_review_events(
        spec_review_start,
        test_review_start,
        spec_review_end,
        build_branch_budget_stop("spec-review", "budget.cost", 1, SPEC_REVIEW_BRANCH_FIELDS),
        test_review_end,
        build_end_event("review#1", 2, failure="stopped", cost=0, **stopped_amounts),
        build_event("stop", 2, reason="budget", node="review", **stopped_amounts),
        build_event("resume", 3),
        *later_events,
    )


# The rows of review#1 of build_waiting_spec_review_events, the stop, and the resume.
GRAPH_WAITING_SPEC_REVIEW_OUTPUT = """✗ review#1  2s ┬ ✓ spec-review#1  1s  pass
│              │ ┆ spec-review → budget.cost  validate-spec-review not started
│              └ ✓ test-review#1  2s  pass
⚠ budget at review
│ resumed
"""


def build_interrupt(offset_seconds: int, spent_seconds: int) -> dict[str, Any]:
    """Build the stop event of an interrupt at review."""
    return build_event(
        "stop",
        offset_seconds,
        reason="interrupted",
        node="review",
        spent_time=spent_seconds,
        spent_cost=0,
    )


@pytest.mark.parametrize(
    ("later_events", "expected_output"),
    [
        pytest.param(
            [
                build_start_event("review#2", 3, kind="map", kept_branches={"test-review": "pass"}),
                *build_command_events("validate-spec-review#1", SPEC_REVIEW_BRANCH_FIELDS, 3, 4),
                build_interrupt(5, 4),
            ],
            """◇ review#2  2s ┬ ✓ test-review  kept from review#1  pass
               └ ✓ validate-spec-review#1  1s  pass
⚠ interrupted at review

run: branched_review "issue #9" · spent 4s · interrupted at review
""",
            id="branch-that-starts-a-node-run",
        ),
        pytest.param(
            [
                build_start_event("review#2", 3, kind="map", kept_branches={"test-review": "pass"}),
                build_start_event(
                    "validate-spec-review#1", 3, None, kind="command", **SPEC_REVIEW_BRANCH_FIELDS
                ),
                build_interrupt(4, 3),
                build_event("resume", 5),
                build_start_event("review#3", 5, kind="map", kept_branches={"test-review": "pass"}),
                build_interrupt(6, 4),
            ],
            """◇ review#2  1s ┬ ✓ test-review  kept from review#1  pass
               └ ◇ validate-spec-review#1  1s
⚠ interrupted at review
│ resumed
◇ review#3  1s ─ ✓ test-review  kept from review#1  pass
⚠ interrupted at review

run: branched_review "issue #9" · spent 4s · interrupted at review
""",
            id="branch-whose-node-run-is-cut",
        ),
        pytest.param(
            [
                build_start_event("review#2", 3, kind="map"),
                build_start_event(
                    "test-review#2", 3, None, kind="command", **TEST_REVIEW_BRANCH_FIELDS
                ),
                build_interrupt(4, 3),
                build_event("resume", 5),
                build_start_event("review#3", 5, kind="map", kept_branches={}),
                build_interrupt(6, 4),
            ],
            """◇ review#2  1s ─ ◇ test-review#2  1s
⚠ interrupted at review
│ resumed
◇ review#3  1s
⚠ interrupted at review

run: branched_review "issue #9" · spent 4s · interrupted at review
""",
            id="new-fan-out",
        ),
        pytest.param(
            [
                build_start_event("review#2", 3, kind="map", kept_branches={"test-review": "pass"}),
                build_end_event(
                    "review#2",
                    3,
                    outcome="pass",
                    tone="success",
                    target="END",
                    cost=0,
                    spent_time=2,
                    spent_cost=0,
                ),
                build_event("stop", 3, reason="end", node="review", spent_time=2, spent_cost=0),
            ],
            """✓ review#2  0s ─ ✓ test-review  kept from review#1  pass
│ pass
END

run: branched_review "issue #9" · spent 2s · END
""",
            id="map-node-run-that-ended-with-an-outcome",
        ),
    ],
)
def test_show_graph_draws_no_row_of_an_earlier_map_node_run_for_a_branch_that_does_not_wait(
    project: Path, later_events: list[dict[str, Any]], expected_output: str
) -> None:
    write_record(project, build_waiting_spec_review_events(*later_events), {"review"})
    assert render_view_lines(show_graph(project)) == (
        GRAPH_WAITING_SPEC_REVIEW_OUTPUT + expected_output,
        "",
    )


def test_show_graph_draws_the_row_of_a_branch_that_waits_in_each_later_map_node_run_of_the_fan_out(
    project: Path,
) -> None:
    events = build_waiting_spec_review_events(
        build_start_event("review#2", 3, kind="map", kept_branches={"test-review": "pass"}),
        build_interrupt(4, 3),
        build_event("resume", 5),
        build_start_event("review#3", 5, kind="map", kept_branches={"test-review": "pass"}),
        build_interrupt(6, 4),
    )
    write_record(project, events, {"review"})
    assert render_view_lines(show_graph(project)) == (
        GRAPH_WAITING_SPEC_REVIEW_OUTPUT
        + """◇ review#2  1s ┬ ✓ test-review  kept from review#1  pass
               └ ┆ spec-review → budget.cost  validate-spec-review not started
⚠ interrupted at review
│ resumed
◇ review#3  1s ┬ ✓ test-review  kept from review#1  pass
               └ ┆ spec-review → budget.cost  validate-spec-review not started
⚠ interrupted at review

run: branched_review "issue #9" · spent 4s · interrupted at review
""",
        "",
    )


def test_show_graph_draws_a_kept_branch_of_two_node_runs_with_the_tone_of_its_last_end_event(
    project: Path,
) -> None:
    spent_amounts = {"spent_time": 1, "spent_cost": 0}
    events = build_review_events(
        *build_command_events(
            "spec-review#1", SPEC_REVIEW_BRANCH_FIELDS, 0, 1, target="validate-spec-review"
        ),
        *build_command_events(
            "validate-spec-review#1",
            SPEC_REVIEW_BRANCH_FIELDS,
            1,
            2,
            "fail",
            "failure",
            target="END",
        ),
        build_event("resume", 3),
        build_start_event("review#2", 3, kind="map", kept_branches={"spec-review": "fail"}),
        build_end_event(
            "review#2", 4, outcome="pass", tone="success", target="END", cost=0, **spent_amounts
        ),
        build_event("stop", 4, reason="end", node="review", **spent_amounts),
    )
    write_record(project, events, {"review"})
    assert render_view_lines(show_graph(project)) == (
        """◇ review#1 ───── ✓ spec-review#1  1s  pass
                 ✗ validate-spec-review#1  1s  fail
│ resumed
✓ review#2  1s ─ ✗ spec-review  kept from review#1  fail
│ pass
END

run: branched_review "issue #9" · spent 1s · END
""",
        "",
    )

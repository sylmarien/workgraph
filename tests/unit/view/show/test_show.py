"""Unit tests of the node run view and the journal view."""

import fcntl
import json
import re
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from rich.text import Text

from tests.util.harness_output import (
    PLAN_STDOUT,
    PLAN_TRANSCRIPT,
    build_antigravity_init,
    build_antigravity_step,
    build_assistant_event,
    build_permission_denials_event,
    build_text_block,
    read_transcript,
)
from tests.util.journal_events import (
    append_events,
    append_output,
    build_branch_budget_event,
    build_branch_end_event,
    build_branch_start_event,
    build_end_event,
    build_event,
    build_start_event,
    read_journal_fixture,
    write_record,
    write_state,
)
from tests.util.paths import LOCK_FILE, RUN_STATE_DIR, STATE_FILE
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
    FAN_ESCALATION_EVENTS,
    FOUR_REVIEWS_CUT_EVENTS,
    FOUR_REVIEWS_ENDED_EVENTS,
    GATED_EVENTS,
    IN_PROGRESS_EVENTS,
    INTERRUPTED_EVENTS,
    INTERRUPTED_PR_RESUMED_EVENTS,
    INTERRUPTED_STOP_EVENT,
    JOURNAL_ENDED_OUTPUT,
    OUTCOME_AFTER_STEER_EVENTS,
    OUTCOME_REQUEST_EVENTS,
    PARKED_EVENTS,
    PLAN_1_NODE_RUN_OUTPUT,
    PLAN_2_ENDED_EVENTS,
    PLAN_2_FELL_BACK_AND_REQUESTED_OUTCOME_EVENTS,
    RESUMED_EVENTS,
    RESUMED_EVENTS_AT_PLAN_2,
    STEER_RESUMED_EVENTS,
    TEST_2_ENDED_EVENTS,
    TONES_EVENTS,
    UNMATCHED_SESSION_EVENTS,
    VALIDATE_SPEC_REVIEW_1_START_EVENT,
)
from tests.util.run_records import (
    RunLockHolder,
    create_run_record,
    find_event_index,
    find_run_record,
    read_directory_bytes,
)
from tests.util.terminal import render_view_lines
from tests.util.workflow_files import write_workflow
from workgraph.run import RecordError
from workgraph.view.show import (
    RunRecord,
    find_map_node_run_of_kept_outcome,
    follow_journal,
    follow_node,
    format_running_branch_lines,
    read_tone,
    show_journal,
    show_node,
)

PLAN_1_STARTED_EVENTS = PARKED_EVENTS[:2]
AT_PLAN_2_EVENTS = PARKED_EVENTS[:10]
PLAN_HANDOFF = "Plan.\nTwo steps."
CHECKS_HANDOFF = "test:\nGreen."
CHECKS_DELIVERED_HANDOFF = {"source": "checks", "text": CHECKS_HANDOFF}
# The run up to checks#2 in progress: lint#2 has ended, test#2 is running.
TEST_2_RUNNING_EVENTS = TEST_2_ENDED_EVENTS[:-3]


LINT_STDOUT = "progress\rAll checks passed!\n\tok\n"

CHECKS_2_ENDED_OUTPUT = f"""checks#2
started  2026-08-31T12:01:40+02:00
ended    2026-08-31T13:01:40+02:00  1h00m
cost     $0.75  spent $1.77

── input ──
issue #5

── stdout ──
(none: map node)

── stderr ──
(none: map node)

── outcome ──
pass → END
  lint: pass
    lint#2  pass  1s
  test: pass
    test#2  pass  1h00m

── handoff ──
{CHECKS_HANDOFF}

"""
CHECKS_2_CUT_OUTPUT = """checks#2
started  2026-08-31T12:01:40+02:00
interrupted  5s

── input ──
issue #5

── stdout ──
(none: map node)

── stderr ──
(none: map node)

── outcome ──
interrupted  5s
  lint: pass
    lint#2  pass  1s
  test: interrupted
    test#2  interrupted  5s

── handoff ──
(none)

"""
CHECKS_2_INTERRUPTED_OUTPUT = """checks#2
started  2026-08-31T12:01:40+02:00
interrupted

── input ──
issue #5

── stdout ──
(none: map node)

── stderr ──
(none: map node)

── outcome ──
interrupted
  lint: pass
    lint#2  pass  1s
  test: interrupted
    test#2  interrupted

── handoff ──
(none)

"""


@pytest.fixture
def recorded_project(dev_project: Path) -> Path:
    """Write the observed workflow and the record of a run that ended after checks#2."""
    write_record(dev_project, TEST_2_ENDED_EVENTS, {"checks"})
    return dev_project


def read_section(output: str, heading: str) -> str:
    """Return the section under a heading of a show-node output."""
    section = output.partition(f"── {heading} ──\n")[2]
    return re.split(r"\n── [^\n]+ ──\n", section, maxsplit=1)[0]


def test_the_input_section_renders_the_delivered_slots_between_the_run_input_and_the_handoff(
    dev_project: Path,
) -> None:
    events = list(TEST_2_ENDED_EVENTS)
    events[find_event_index(events, "plan#2", "start")] = build_start_event(
        "plan#2",
        91,
        CHECKS_DELIVERED_HANDOFF,
        kind="agent",
        harness="claude",
        store={"brief": "Brief.\nTwo lines.", "plan": "Plan."},
    )
    write_record(dev_project, events, {"checks"})
    stdout_text, stderr_text = render_view_lines(show_node(dev_project, "plan#2", False))
    assert read_section(stdout_text, "input") == (
        f"issue #5\n\nStore brief:\nBrief.\nTwo lines.\n\nStore plan:\nPlan.\n\n"
        f"Handoff from checks:\n{CHECKS_HANDOFF}\n"
    )
    assert stderr_text == ""


def test_a_command_node_run_renders_its_delivered_slots(dev_project: Path) -> None:
    events = list(TEST_2_ENDED_EVENTS)
    events[find_event_index(events, "lint#1", "start")] = build_start_event(
        "lint#1",
        31,
        {"source": "plan", "text": PLAN_HANDOFF},
        kind="command",
        map="checks",
        store={"brief": "Brief."},
    )
    write_record(dev_project, events, {"checks"})
    stdout_text, stderr_text = render_view_lines(show_node(dev_project, "lint#1", False))
    assert read_section(stdout_text, "input") == (
        f"issue #5\n\nStore brief:\nBrief.\n\nHandoff from plan:\n{PLAN_HANDOFF}\n"
    )
    assert stderr_text == ""


def test_a_script_node_run_renders_its_script_before_the_slots_and_the_handoff(
    dev_project: Path,
) -> None:
    events = list(TEST_2_ENDED_EVENTS)
    events[find_event_index(events, "lint#1", "start")] = build_start_event(
        "lint#1",
        31,
        {"source": "plan", "text": PLAN_HANDOFF},
        kind="command",
        map="checks",
        script="/home/user/.workgraph/scripts/lint.py",
        store={"brief": "Brief."},
    )
    write_record(dev_project, events, {"checks"})
    stdout_text, stderr_text = render_view_lines(show_node(dev_project, "lint#1", False))
    assert read_section(stdout_text, "input") == (
        "issue #5\n\nScript:\n/home/user/.workgraph/scripts/lint.py\n\n"
        f"Store brief:\nBrief.\n\nHandoff from plan:\n{PLAN_HANDOFF}\n"
    )
    assert stderr_text == ""


def test_bytes_that_are_not_utf8_print_as_the_replacement_character(dev_project: Path) -> None:
    run_record = write_record(dev_project, TEST_2_ENDED_EVENTS, {"checks"})
    (run_record / "lint#1.stdout").write_bytes(b"caf\xe9\n")
    stdout_text, stderr_text = render_view_lines(show_node(dev_project, "lint#1", False))
    assert read_section(stdout_text, "stdout") == "caf�\n"
    assert stderr_text == ""


def test_a_transcript_without_text_or_tool_calls_prints_none(dev_project: Path) -> None:
    write_record(
        dev_project,
        TEST_2_ENDED_EVENTS,
        {"checks"},
        {"plan#1.stdout": PLAN_STDOUT.splitlines()[0] + "\n"},
    )
    stdout_text, stderr_text = render_view_lines(show_node(dev_project, "plan#1", False))
    assert read_section(stdout_text, "stdout") == "(none)\n"
    assert stderr_text == ""


def test_command_node_run_prints_both_streams_unchanged(dev_project: Path) -> None:
    write_record(
        dev_project,
        TEST_2_ENDED_EVENTS,
        {"checks"},
        {"lint#1.stdout": LINT_STDOUT, "lint#1.stderr": "warn: [x]\n"},
    )
    stdout_text, stderr_text = render_view_lines(show_node(dev_project, "lint#1", False))
    assert (
        stdout_text
        == f"""checks/lint#1
started  2026-08-31T12:00:31+02:00
ended    2026-08-31T12:00:33+02:00  2s
cost     $0.00

── input ──
issue #5

Handoff from plan:
{PLAN_HANDOFF}

── stdout ──
{LINT_STDOUT}
── stderr ──
warn: [x]

── outcome ──
pass

── handoff ──
(none)

"""
    )
    assert stderr_text == ""


def test_map_node_run_lists_its_fanned_out_node_runs_under_outcome(
    recorded_project: Path,
) -> None:
    stdout_text, stderr_text = render_view_lines(show_node(recorded_project, "checks#2", False))
    assert stdout_text == CHECKS_2_ENDED_OUTPUT
    assert stderr_text == ""


@pytest.mark.parametrize(
    ("node_run_identifier", "expected_output"),
    [
        (
            "test#1",
            f"""checks/test#1
started  2026-08-31T12:00:31+02:00
ended    2026-08-31T12:01:31+02:00  1m00s
cost     $0.50

── input ──
issue #5

Handoff from plan:
{PLAN_HANDOFF}

── stdout ──
(empty)

── stderr ──
(empty)

── permission denials ──
(none)

── outcome ──
failure: node 'test': agent reported an error

── handoff ──
(none)

""",
        ),
        (
            "checks#1",
            f"""checks#1
started  2026-08-31T12:00:31+02:00
ended    2026-08-31T12:01:31+02:00  1m00s
cost     $0.50  spent $0.92

── input ──
issue #5

Handoff from plan:
{PLAN_HANDOFF}

── stdout ──
(none: map node)

── stderr ──
(none: map node)

── outcome ──
fail → plan
  lint: pass
    lint#1  pass  2s
  test: FAILURE
    test#1  failure: node 'test': agent reported an error  1m00s

── handoff ──
(none)

""",
        ),
    ],
    ids=["fanned-out", "map"],
)
def test_failure_shows_in_the_outcome_and_the_fanned_out_node_runs(
    recorded_project: Path, node_run_identifier: str, expected_output: str
) -> None:
    stdout_text, stderr_text = render_view_lines(
        show_node(recorded_project, node_run_identifier, False)
    )
    assert stdout_text == expected_output
    assert stderr_text == ""


def test_node_alone_names_its_last_node_run(recorded_project: Path) -> None:
    stdout_text, stderr_text = render_view_lines(show_node(recorded_project, "plan", False))
    assert (
        stdout_text
        == f"""plan#2
started  2026-08-31T12:01:31+02:00
ended    2026-08-31T12:01:40+02:00  9s
cost     $0.10  spent $1.02

── input ──
issue #5

Handoff from checks:
{CHECKS_HANDOFF}

── stdout ──
(empty)

── stderr ──
(empty)

── permission denials ──
(none)

── outcome ──
done → checks

── handoff ──
(none)

"""
    )
    assert stderr_text == ""


def test_node_run_in_progress_shows_running(
    dev_project: Path, frozen_clock: None, hold_run_lock: RunLockHolder
) -> None:
    write_record(
        dev_project,
        TEST_2_RUNNING_EVENTS,
        {"checks"},
        {
            "test#2.stdout": build_assistant_event(build_text_block("Working."))
            + '\n{"type": "assis'
        },
    )
    hold_run_lock(dev_project)
    stdout_text, stderr_text = render_view_lines(show_node(dev_project, "test", False))
    assert (
        stdout_text
        == """checks/test#2
started  2026-08-31T12:01:40+02:00
running  20s…

── input ──
issue #5

── stdout ──
Working.

── stderr ──
(empty)

── permission denials ──
(none)

── outcome ──
running 20s…

── handoff ──
(none)

"""
    )
    assert stderr_text == ""


def test_map_node_run_in_progress_lists_its_fanned_out_node_runs(
    dev_project: Path, frozen_clock: None, hold_run_lock: RunLockHolder
) -> None:
    write_record(dev_project, TEST_2_RUNNING_EVENTS, {"checks"})
    hold_run_lock(dev_project)
    stdout_text, stderr_text = render_view_lines(show_node(dev_project, "checks", False))
    assert (
        stdout_text
        == """checks#2
started  2026-08-31T12:01:40+02:00
running  20s…

── input ──
issue #5

── stdout ──
(none: map node)

── stderr ──
(none: map node)

── outcome ──
running 20s…
  lint: pass
    lint#2  pass  1s
  test: running
    test#2  running 20s…

── handoff ──
(none)

"""
    )
    assert stderr_text == ""


def test_an_interrupted_node_run_shows_interrupted_without_a_duration(dev_project: Path) -> None:
    write_record(dev_project, TEST_2_RUNNING_EVENTS, {"checks"})
    (dev_project / LOCK_FILE).touch()
    stdout_text, stderr_text = render_view_lines(show_node(dev_project, "test", False))
    assert (
        stdout_text
        == """checks/test#2
started  2026-08-31T12:01:40+02:00
interrupted

── input ──
issue #5

── stdout ──
(empty)

── stderr ──
(empty)

── permission denials ──
(none)

── outcome ──
interrupted

── handoff ──
(none)

"""
    )
    assert stderr_text == ""


def test_an_interrupted_map_node_run_lists_its_fanned_out_node_runs(dev_project: Path) -> None:
    write_record(dev_project, TEST_2_RUNNING_EVENTS, {"checks"})
    stdout_text, stderr_text = render_view_lines(show_node(dev_project, "checks", False))
    assert stdout_text == CHECKS_2_INTERRUPTED_OUTPUT
    assert stderr_text == ""


@pytest.mark.parametrize(
    ("node_run_identifier", "expected_output"),
    [
        ("checks#2", CHECKS_2_CUT_OUTPUT),
        (
            "test#2",
            """checks/test#2
started  2026-08-31T12:01:40+02:00
interrupted  5s

── input ──
issue #5

── stdout ──
(empty)

── stderr ──
(empty)

── permission denials ──
(none)

── outcome ──
interrupted  5s

── handoff ──
(none)

""",
        ),
    ],
    ids=["map", "fanned-out"],
)
def test_a_node_run_cut_by_a_stop_shows_interrupted_up_to_the_stop(
    dev_project: Path,
    hold_run_lock: RunLockHolder,
    node_run_identifier: str,
    expected_output: str,
) -> None:
    write_record(dev_project, CHECKS_2_CUT_EVENTS, {"checks"})
    hold_run_lock(dev_project)
    stdout_text, stderr_text = render_view_lines(show_node(dev_project, node_run_identifier, False))
    assert stdout_text == expected_output
    assert stderr_text == ""


def test_a_node_run_cut_by_a_resume_shows_interrupted_without_a_duration(
    dev_project: Path, hold_run_lock: RunLockHolder
) -> None:
    write_record(dev_project, CHECKS_2_CUT_BY_RESUME_EVENTS, {"checks"})
    hold_run_lock(dev_project)
    stdout_text, stderr_text = render_view_lines(show_node(dev_project, "checks#2", False))
    assert stdout_text == CHECKS_2_INTERRUPTED_OUTPUT
    assert stderr_text == ""


def test_a_trailing_partial_journal_line_is_dropped(dev_project: Path) -> None:
    run_record = write_record(dev_project, TEST_2_ENDED_EVENTS, {"checks"})
    with (run_record / "journal.jsonl").open("a") as journal_file:
        journal_file.write('{"event": "sto')
    stdout_text, stderr_text = render_view_lines(show_node(dev_project, "checks#2", False))
    assert stdout_text == CHECKS_2_ENDED_OUTPUT
    assert stderr_text == ""


CODEX_STDOUT = read_transcript("plan_codex")
CODEX_TRANSCRIPT = """▸ command_execution: bash -lc ls
Reading run.py.
Done.
Now editing.
{"note": "prose that is a JSON object"}
▸ file_change: src/workgraph/run.py
Plan.
Two steps.
"""
PI_STDOUT = read_transcript("plan_pi")
PI_TRANSCRIPT = """Reading run.py.
Done.
▸ bash: ls
▸ read: {"path": "src/workgraph/run.py"}
{"note": "prose that is a JSON object"}
Plan.
Two steps.
"""
AMP_STDOUT = read_transcript("plan_amp")
AMP_TRANSCRIPT = """Reading run.py.
Done.
▸ Bash: ls
▸ Task: {"description": "Read run.py", "prompt": "Summarize run.py."}
  ▸ Read: src/workgraph/run.py
  run.py runs the nodes.
{"note": "prose that is a JSON object"}
Plan.
Two steps.
"""
# On a terminal, a tool row is bold, including the two spaces of a sub-agent row.
AMP_TRANSCRIPT_ON_A_TERMINAL = """Reading run.py.
Done.
\x1b[1m▸ Bash: ls\x1b[0m
\x1b[1m▸ Task: {"description": "Read run.py", "prompt": "Summarize run.py."}\x1b[0m
\x1b[1m  ▸ Read: src/workgraph/run.py\x1b[0m
  run.py runs the nodes.
{"note": "prose that is a JSON object"}
Plan.
Two steps.
"""
AMP_COLORED_STDOUT_HEADING = "\x1b[38;5;248m── stdout ──\x1b[0m\n"
AMP_COLORED_STDERR_HEADING = "\n\x1b[38;5;248m── stderr ──\x1b[0m"


def write_record_with_plan_harness(project: Path, harness: str, plan_stdout: str) -> None:
    """Write a run record whose plan#1 start event names the harness, and its stdout."""
    events = [
        {**event, "harness": harness}
        if event["event"] == "start" and event["node"] == "plan#1"
        else event
        for event in TEST_2_ENDED_EVENTS
    ]
    write_record(project, events, {"checks"}, {"plan#1.stdout": plan_stdout})


def test_show_node_renders_the_agent_messages_of_a_codex_node_run(project: Path) -> None:
    write_record_with_plan_harness(project, "codex", CODEX_STDOUT)
    stdout_text, stderr_text = render_view_lines(show_node(project, "plan#1", False))
    assert read_section(stdout_text, "stdout") == CODEX_TRANSCRIPT
    assert stderr_text == ""


def test_show_node_renders_the_assistant_text_and_tool_executions_of_a_pi_node_run(
    project: Path,
) -> None:
    write_record_with_plan_harness(project, "pi", PI_STDOUT)
    stdout_text, stderr_text = render_view_lines(show_node(project, "plan#1", False))
    assert read_section(stdout_text, "stdout") == PI_TRANSCRIPT
    assert stderr_text == ""


def test_show_node_renders_the_text_blocks_tool_calls_and_handoff_of_an_amp_node_run(
    project: Path,
) -> None:
    write_record_with_plan_harness(project, "amp", AMP_STDOUT)
    stdout_text, stderr_text = render_view_lines(show_node(project, "plan#1", False))
    assert read_section(stdout_text, "stdout") == AMP_TRANSCRIPT
    assert stderr_text == ""


def test_show_node_draws_amp_tool_call_rows_bold_on_a_terminal(project: Path) -> None:
    write_record_with_plan_harness(project, "amp", AMP_STDOUT)
    stdout_text, stderr_text = render_view_lines(show_node(project, "plan#1", False), color=True)
    stdout_section = stdout_text.partition(AMP_COLORED_STDOUT_HEADING)[2].partition(
        AMP_COLORED_STDERR_HEADING
    )[0]
    assert stdout_section == AMP_TRANSCRIPT_ON_A_TERMINAL
    assert stderr_text == ""


@pytest.mark.parametrize(
    ("harness", "plan_stdout"),
    [("codex", CODEX_STDOUT), ("pi", PI_STDOUT), ("amp", AMP_STDOUT)],
    ids=["codex", "pi", "amp"],
)
def test_raw_prints_the_stdout_file_of_a_codex_pi_or_amp_node_run_unchanged(
    project: Path, harness: str, plan_stdout: str
) -> None:
    write_record_with_plan_harness(project, harness, plan_stdout)
    stdout_text, stderr_text = render_view_lines(show_node(project, "plan#1", True))
    assert read_section(stdout_text, "stdout") == plan_stdout
    assert stderr_text == ""


def test_show_node_renders_the_transcript_of_the_recorded_harness_whatever_the_workflow_file_sets(
    project: Path,
) -> None:
    write_workflow(project, "observed", {"nodes.plan.harness": "codex"})
    write_record_with_plan_harness(project, "claude", PLAN_STDOUT)
    stdout_text, stderr_text = render_view_lines(show_node(project, "plan#1", False))
    assert read_section(stdout_text, "stdout") == PLAN_TRANSCRIPT
    assert stderr_text == ""


@pytest.mark.parametrize("raw", [False, True], ids=["rendered", "raw"])
def test_show_node_lists_the_permission_denials_of_a_claude_node_run_between_stderr_and_outcome(
    project: Path, raw: bool
) -> None:
    write_record_with_plan_harness(project, "claude", read_transcript("subagent_claude"))
    stdout_text, stderr_text = render_view_lines(show_node(project, "plan#1", raw))
    headings = re.findall(r"^── (.+) ──$", stdout_text, flags=re.MULTILINE)
    assert headings[headings.index("stderr") :][:3] == ["stderr", "permission denials", "outcome"]
    denials_section = read_section(stdout_text, "permission denials")
    assert denials_section == "Read: /tmp/wg202-claude/secret.txt\n"
    assert stderr_text == ""


@pytest.mark.parametrize(
    ("harness", "plan_stdout"),
    [("codex", CODEX_STDOUT), ("pi", PI_STDOUT)],
    ids=["codex", "pi"],
)
def test_show_node_prints_no_permission_denials_section_for_a_codex_or_pi_node_run(
    project: Path, harness: str, plan_stdout: str
) -> None:
    write_record_with_plan_harness(project, harness, plan_stdout)
    stdout_text, stderr_text = render_view_lines(show_node(project, "plan#1", False))
    headings = re.findall(r"^── (.+) ──$", stdout_text, flags=re.MULTILINE)
    assert headings == ["input", "stdout", "stderr", "outcome", "handoff"]
    assert stderr_text == ""


# plan#2 resumed the session of plan#1, fell back to a fresh spawn, and ended with a new session.
PLAN_2_FELL_BACK_EVENTS = read_journal_fixture("observed_plan_2_fell_back")
# plan#2 resumed the session of plan#1 and ended without falling back.
PLAN_2_RESUMED_EVENTS = [
    journal_event
    for journal_event in PLAN_2_FELL_BACK_EVENTS
    if journal_event["event"] != "fallback"
]
RESUMED_SPAWN_OUTPUT = {
    "plan#2.resume.stdout": build_assistant_event(build_text_block("Resuming.")) + "\n",
    "plan#2.resume.stderr": "resumed warn\n",
    "plan#2.stdout": build_assistant_event(build_text_block("Starting over.")) + "\n",
}
# The output of the spawn of plan#1 without outcome, then of its outcome request.
OUTCOME_REQUEST_SPAWN_OUTPUT = {
    "plan#1.no-outcome.stdout": build_assistant_event(build_text_block("Still working.")) + "\n",
    "plan#1.no-outcome.stderr": "first spawn warn\n",
    "plan#1.stdout": build_assistant_event(build_text_block("Reporting.")) + "\n",
}
# The output of the resumed spawn of plan#2, of its fresh spawn without outcome, then of its outcome request.
FELL_BACK_AND_REQUESTED_OUTCOME_SPAWN_OUTPUT = {
    **RESUMED_SPAWN_OUTPUT,
    "plan#2.no-outcome.stdout": RESUMED_SPAWN_OUTPUT["plan#2.stdout"],
    "plan#2.no-outcome.stderr": "fresh spawn warn\n",
    "plan#2.stdout": build_assistant_event(build_text_block("Reporting.")) + "\n",
    "plan#2.stderr": "outcome request warn\n",
}
PLAN_2_FELL_BACK_OUTPUT = f"""plan#2
started  2026-08-31T12:01:31+02:00  resumed plan#1
fallback 2026-08-31T12:01:35+02:00  boom
ended    2026-08-31T12:01:40+02:00  9s
cost     $0.10  spent $1.02
session  plan-2

── input ──
issue #5

Handoff from checks:
{CHECKS_HANDOFF}

── stdout ──
Resuming.
FALLBACK → fresh spawn  boom
Starting over.

── stderr ──
resumed warn
FALLBACK → fresh spawn

── permission denials ──
(none)

── outcome ──
done → checks

── handoff ──
(none)

"""


def test_a_resumed_node_run_that_did_not_fall_back_names_its_predecessor(
    dev_project: Path,
) -> None:
    write_record(dev_project, PLAN_2_RESUMED_EVENTS, {"checks"})
    stdout_text, stderr_text = render_view_lines(show_node(dev_project, "plan#2", False))
    assert (
        stdout_text
        == f"""plan#2
started  2026-08-31T12:01:31+02:00  resumed plan#1
ended    2026-08-31T12:01:40+02:00  9s
cost     $0.10  spent $1.02
session  plan-2

── input ──
issue #5

Handoff from checks:
{CHECKS_HANDOFF}

── stdout ──
(empty)

── stderr ──
(empty)

── permission denials ──
(none)

── outcome ──
done → checks

── handoff ──
(none)

"""
    )
    assert stderr_text == ""


def test_a_node_run_that_fell_back_shows_both_spawns_around_the_marker(dev_project: Path) -> None:
    write_record(dev_project, PLAN_2_FELL_BACK_EVENTS, {"checks"}, RESUMED_SPAWN_OUTPUT)
    stdout_text, stderr_text = render_view_lines(show_node(dev_project, "plan#2", False))
    assert stdout_text == PLAN_2_FELL_BACK_OUTPUT
    assert stderr_text == ""


@pytest.mark.parametrize(
    ("journal_events", "node_run_name", "denied_path_by_spawn_file_prefix", "expected_denials"),
    [
        (
            PLAN_2_FELL_BACK_EVENTS,
            "plan#2",
            {"resume.": "resumed.txt", "": "last.txt"},
            "Read: resumed.txt\nRead: last.txt\n",
        ),
        (
            OUTCOME_REQUEST_EVENTS,
            "plan#1",
            {"no-outcome.": "no-outcome.txt", "": "last.txt"},
            "Read: no-outcome.txt\nRead: last.txt\n",
        ),
        (
            PLAN_2_FELL_BACK_AND_REQUESTED_OUTCOME_EVENTS,
            "plan#2",
            {"resume.": "resumed.txt", "no-outcome.": "no-outcome.txt", "": "last.txt"},
            "Read: resumed.txt\nRead: no-outcome.txt\nRead: last.txt\n",
        ),
    ],
    ids=["fallback", "outcome-request", "fallback-and-outcome-request"],
)
def test_show_node_lists_the_permission_denials_of_every_spawn_of_a_claude_node_run_in_order(
    dev_project: Path,
    journal_events: list[dict[str, Any]],
    node_run_name: str,
    denied_path_by_spawn_file_prefix: dict[str, str],
    expected_denials: str,
) -> None:
    spawn_output = {}
    for spawn_file_prefix, denied_path in denied_path_by_spawn_file_prefix.items():
        spawn_output[f"{node_run_name}.{spawn_file_prefix}stdout"] = (
            build_permission_denials_event("Read", file_path=denied_path) + "\n"
        )
        spawn_output[f"{node_run_name}.{spawn_file_prefix}stderr"] = ""
    write_record(dev_project, journal_events, {"checks"}, spawn_output)
    stdout_text, stderr_text = render_view_lines(show_node(dev_project, node_run_name, False))
    assert read_section(stdout_text, "permission denials") == expected_denials
    assert stderr_text == ""


def test_an_empty_resumed_spawn_still_shows_the_marker(dev_project: Path) -> None:
    write_record(
        dev_project,
        PLAN_2_FELL_BACK_EVENTS,
        {"checks"},
        {**RESUMED_SPAWN_OUTPUT, "plan#2.resume.stdout": "", "plan#2.resume.stderr": ""},
    )
    stdout_text, stderr_text = render_view_lines(show_node(dev_project, "plan#2", False))
    assert (
        stdout_text
        == f"""plan#2
started  2026-08-31T12:01:31+02:00  resumed plan#1
fallback 2026-08-31T12:01:35+02:00  boom
ended    2026-08-31T12:01:40+02:00  9s
cost     $0.10  spent $1.02
session  plan-2

── input ──
issue #5

Handoff from checks:
{CHECKS_HANDOFF}

── stdout ──
FALLBACK → fresh spawn  boom
Starting over.

── stderr ──
FALLBACK → fresh spawn

── permission denials ──
(none)

── outcome ──
done → checks

── handoff ──
(none)

"""
    )
    assert stderr_text == ""


def test_raw_prints_both_spawns_json_lines_around_the_marker(dev_project: Path) -> None:
    write_record(dev_project, PLAN_2_FELL_BACK_EVENTS, {"checks"}, RESUMED_SPAWN_OUTPUT)
    stdout_text, stderr_text = render_view_lines(show_node(dev_project, "plan#2", True))
    assert read_section(stdout_text, "stdout") == (
        RESUMED_SPAWN_OUTPUT["plan#2.resume.stdout"]
        + "FALLBACK → fresh spawn  boom\n"
        + RESUMED_SPAWN_OUTPUT["plan#2.stdout"]
    )
    assert stderr_text == ""


def test_a_node_run_that_made_an_outcome_request_shows_both_spawns_around_the_marker(
    dev_project: Path,
) -> None:
    write_record(dev_project, OUTCOME_REQUEST_EVENTS, {"checks"}, OUTCOME_REQUEST_SPAWN_OUTPUT)
    stdout_text, stderr_text = render_view_lines(show_node(dev_project, "plan#1", True))
    assert stdout_text == (
        """plan#1
started  2026-08-31T12:00:01+02:00
ended    2026-08-31T12:00:31+02:00  30s
cost     $0.42  spent $0.42
session  plan-1

── input ──
issue #5

── stdout ──
"""
        + OUTCOME_REQUEST_SPAWN_OUTPUT["plan#1.no-outcome.stdout"]
        + "OUTCOME REQUEST → same session  node 'plan': agent reported no outcome from ['done']\n"
        + OUTCOME_REQUEST_SPAWN_OUTPUT["plan#1.stdout"]
        + """
── stderr ──
first spawn warn
OUTCOME REQUEST → same session

── permission denials ──
(none)

── outcome ──
done → checks

── handoff ──
Plan.
Two steps.

"""
    )
    assert stderr_text == ""


def test_a_node_run_that_fell_back_and_made_an_outcome_request_shows_its_three_spawns_in_order(
    dev_project: Path,
) -> None:
    write_record(
        dev_project,
        PLAN_2_FELL_BACK_AND_REQUESTED_OUTCOME_EVENTS,
        {"checks"},
        FELL_BACK_AND_REQUESTED_OUTCOME_SPAWN_OUTPUT,
    )
    stdout_text, stderr_text = render_view_lines(show_node(dev_project, "plan#2", True))
    assert stdout_text == (
        f"""plan#2
started  2026-08-31T12:01:31+02:00  resumed plan#1
fallback 2026-08-31T12:01:35+02:00  boom
ended    2026-08-31T12:01:40+02:00  9s
cost     $0.10  spent $1.02
session  plan-2

── input ──
issue #5

Handoff from checks:
{CHECKS_HANDOFF}

── stdout ──
"""
        + FELL_BACK_AND_REQUESTED_OUTCOME_SPAWN_OUTPUT["plan#2.resume.stdout"]
        + "FALLBACK → fresh spawn  boom\n"
        + FELL_BACK_AND_REQUESTED_OUTCOME_SPAWN_OUTPUT["plan#2.no-outcome.stdout"]
        + "OUTCOME REQUEST → same session  node 'plan': agent reported no outcome from ['done']\n"
        + FELL_BACK_AND_REQUESTED_OUTCOME_SPAWN_OUTPUT["plan#2.stdout"]
        + """
── stderr ──
resumed warn
FALLBACK → fresh spawn
fresh spawn warn
OUTCOME REQUEST → same session
outcome request warn

── permission denials ──
(none)

── outcome ──
done → checks

── handoff ──
(none)

"""
    )
    assert stderr_text == ""


def test_a_session_that_matches_no_end_prints_the_identifier(dev_project: Path) -> None:
    events = list(PLAN_2_FELL_BACK_EVENTS)
    events[find_event_index(events, "plan#2", "start")] = build_start_event(
        "plan#2", 91, CHECKS_DELIVERED_HANDOFF, kind="agent", harness="claude", session="lost-1"
    )
    write_record(dev_project, events, {"checks"}, RESUMED_SPAWN_OUTPUT)
    stdout_text, stderr_text = render_view_lines(show_node(dev_project, "plan#2", False))
    assert (
        stdout_text
        == f"""plan#2
started  2026-08-31T12:01:31+02:00  resumed lost-1
fallback 2026-08-31T12:01:35+02:00  boom
ended    2026-08-31T12:01:40+02:00  9s
cost     $0.10  spent $1.02
session  plan-2

── input ──
issue #5

Handoff from checks:
{CHECKS_HANDOFF}

── stdout ──
Resuming.
FALLBACK → fresh spawn  boom
Starting over.

── stderr ──
resumed warn
FALLBACK → fresh spawn

── permission denials ──
(none)

── outcome ──
done → checks

── handoff ──
(none)

"""
    )
    assert stderr_text == ""


def test_the_marker_and_the_status_lines_are_colored_on_a_terminal(dev_project: Path) -> None:
    write_record(dev_project, PLAN_2_FELL_BACK_EVENTS, {"checks"}, RESUMED_SPAWN_OUTPUT)
    stdout_text, stderr_text = render_view_lines(
        show_node(dev_project, "plan#2", False), color=True
    )
    assert (
        stdout_text
        == """\x1b[1mplan#2\x1b[0m
\x1b[38;5;248mstarted  2026-08-31T12:01:31+02:00  resumed plan#1\x1b[0m
\x1b[38;5;248mfallback 2026-08-31T12:01:35+02:00  boom\x1b[0m
\x1b[38;5;248mended    2026-08-31T12:01:40+02:00  9s\x1b[0m
\x1b[38;5;248mcost     $0.10  spent $1.02\x1b[0m
\x1b[38;5;248msession  plan-2\x1b[0m

\x1b[38;5;248m── input ──\x1b[0m
issue #5

\x1b[1mHandoff from checks:\x1b[0m
test:
Green.

\x1b[38;5;248m── stdout ──\x1b[0m
Resuming.
\x1b[33mFALLBACK → fresh spawn\x1b[0m\x1b[38;5;248m  boom\x1b[0m
Starting over.

\x1b[38;5;248m── stderr ──\x1b[0m
resumed warn
\x1b[33mFALLBACK → fresh spawn\x1b[0m

\x1b[38;5;248m── permission denials ──\x1b[0m
\x1b[38;5;248m(none)\x1b[0m

\x1b[38;5;248m── outcome ──\x1b[0m
\x1b[37mdone → checks\x1b[0m

\x1b[38;5;248m── handoff ──\x1b[0m
\x1b[38;5;248m(none)\x1b[0m

"""
    )
    assert stderr_text == ""


def test_secondary_text_is_grey66_on_a_terminal(recorded_project: Path) -> None:
    stdout_text, stderr_text = render_view_lines(
        show_node(recorded_project, "lint#1", False), color=True
    )
    assert (
        stdout_text
        == """\x1b[1mchecks/lint#1\x1b[0m
\x1b[38;5;248mstarted  2026-08-31T12:00:31+02:00\x1b[0m
\x1b[38;5;248mended    2026-08-31T12:00:33+02:00  2s\x1b[0m
\x1b[38;5;248mcost     $0.00\x1b[0m

\x1b[38;5;248m── input ──\x1b[0m
issue #5

\x1b[1mHandoff from plan:\x1b[0m
Plan.
Two steps.

\x1b[38;5;248m── stdout ──\x1b[0m
\x1b[38;5;248m(empty)\x1b[0m

\x1b[38;5;248m── stderr ──\x1b[0m
\x1b[38;5;248m(empty)\x1b[0m

\x1b[38;5;248m── outcome ──\x1b[0m
\x1b[32mpass\x1b[0m

\x1b[38;5;248m── handoff ──\x1b[0m
\x1b[38;5;248m(none)\x1b[0m

"""
    )
    assert stderr_text == ""


PLAN_3_ENDED_OUTPUT = """plan#3
started  2026-08-31T12:03:20+02:00
ended    2026-08-31T12:03:50+02:00  30s
cost     $0.50  spent $1.52

── input ──
issue #5

Handoff from ship:
{"received": null, "feedback": "No."}

── stdout ──
(empty)

── stderr ──
(empty)

── permission denials ──
(none)

── outcome ──
done → checks

── handoff ──
(none)

"""


def test_show_node_waits_for_the_journal_of_a_starting_run(
    dev_project: Path, queue_actions: Callable[..., None]
) -> None:
    queue_actions(lambda: write_record(dev_project, ENDED_EVENTS, {"checks"}))
    assert render_view_lines(show_node(dev_project, "plan", False)) == (PLAN_3_ENDED_OUTPUT, "")


@pytest.mark.parametrize(
    ("node_run_identifier", "message"),
    [
        ("ghost", "no node run of 'ghost'"),
        ("12", "no node run of '12'"),
        ("plan#3", "no node run 'plan#3'"),
    ],
)
def test_missing_node_run_is_an_error(
    recorded_project: Path, instant_sleep: None, node_run_identifier: str, message: str
) -> None:
    with pytest.raises(RecordError) as error:
        show_node(recorded_project, node_run_identifier, False)
    assert str(error.value) == message


def test_show_node_without_a_run_is_an_error(project: Path, instant_sleep: None) -> None:
    with pytest.raises(RecordError) as error:
        show_node(project, "plan", False)
    assert str(error.value) == f"no run in {project}"


@pytest.mark.parametrize("stream", ["stdout", "stderr"])
def test_a_missing_output_file_is_an_error(dev_project: Path, stream: str) -> None:
    run_record = write_record(dev_project, TEST_2_ENDED_EVENTS, {"checks"})
    (run_record / f"test#2.{stream}").unlink()
    with pytest.raises(RecordError) as error:
        show_node(dev_project, "test#2", False)
    assert str(error.value) == f"no output file {run_record}/test#2.{stream}"


def test_a_missing_resumed_output_file_is_an_error(dev_project: Path) -> None:
    run_record = write_record(
        dev_project, PLAN_2_FELL_BACK_EVENTS, {"checks"}, RESUMED_SPAWN_OUTPUT
    )
    (run_record / "plan#2.resume.stdout").unlink()
    with pytest.raises(RecordError) as error:
        show_node(dev_project, "plan#2", False)
    assert str(error.value) == f"no output file {run_record}/plan#2.resume.stdout"


def test_show_node_follow_prints_command_output_unchanged_and_flushes_the_partial_line_at_the_end(
    dev_project: Path, queue_actions: Callable[..., None], hold_run_lock: RunLockHolder
) -> None:
    write_record(dev_project, AT_CHECKS_2_EVENTS, {"checks"})
    hold_run_lock(dev_project)
    queue_actions(
        lambda: append_output(dev_project, "lint#2.stdout", "progress\rAll checks passed!\n\tok"),
        lambda: append_output(dev_project, "lint#2.stderr", "warn"),
        lambda: append_events(dev_project, CHECKS_2_ENDED_EVENTS[0]),
    )
    stdout_text, stderr_text = render_view_lines(follow_node(dev_project, "lint#2", False))
    assert (
        stdout_text
        == """checks/lint#2
started  2026-08-31T12:01:40+02:00

── input ──
issue #5

── stdout ──
progress\rAll checks passed!
\tok

ended    2026-08-31T12:01:41+02:00  1s
cost     $0.00

── outcome ──
pass

── handoff ──
(none)

"""
    )
    assert stderr_text == "warn\n"


ANTIGRAVITY_EVENTS = [
    build_event("run", 0, workflow="agents", input="issue #5", start="plan"),
    build_start_event("plan#1", 0, kind="agent", harness="antigravity"),
]
ANTIGRAVITY_STOP_EVENT = build_event(
    "stop", 30, reason="interrupted", node="plan", spent_time=30, spent_cost=0.0
)


def build_antigravity_command_step(step_index: int, state: str, command_line: str) -> str:
    """Build one event of a tool step of agy that runs the command line."""
    tool_info = {"name": "run_command", "parameters": {"CommandLine": command_line}}
    return build_antigravity_step(step_index, "tool", state, tool_info=tool_info)


def build_antigravity_subagent_step(step_index: int, state: str, role: str) -> str:
    """Build one event of a subagent step of agy that starts a sub-agent with the role."""
    subagent_info = {"subagents": [{"role": role}]}
    return build_antigravity_step(step_index, "subagent", state, subagent_info=subagent_info)


def append_antigravity_output(project: Path, stderr_line: str, *stdout_lines: str) -> None:
    """Append the stdout lines and the stderr line to the output of plan#1."""
    append_output(project, "plan#1.stdout", "".join(f"{line}\n" for line in stdout_lines))
    append_output(project, "plan#1.stderr", f"{stderr_line}\n")


def test_show_node_follow_prints_an_antigravity_message_at_its_end_and_a_call_at_its_start(
    dev_project: Path, queue_actions: Callable[..., None], hold_run_lock: RunLockHolder
) -> None:
    write_record(dev_project, ANTIGRAVITY_EVENTS, set(), {"plan#1.stdout": ""})
    hold_run_lock(dev_project)
    reads = [
        [
            build_antigravity_init("conversation-1"),
            build_antigravity_step(0, "agent_response", "ACTIVE", text_delta="Reading "),
        ],
        [build_antigravity_step(0, "agent_response", "DONE", text_delta="the issue.")],
        [build_antigravity_command_step(1, "ACTIVE", "ls")],
        [build_antigravity_command_step(1, "DONE", "ls")],
        [
            build_antigravity_command_step(2, "ACTIVE", "cat a"),
            build_antigravity_command_step(3, "ACTIVE", "cat b"),
        ],
        [build_antigravity_command_step(2, "DONE", "cat a")],
        [build_antigravity_command_step(3, "DONE", "cat b")],
        [build_antigravity_command_step(4, "ACTIVE", "false")],
        [build_antigravity_command_step(4, "ERROR", "false")],
        [build_antigravity_command_step(5, "DONE", "pwd")],
        [
            build_antigravity_step(6, "agent_response", "ACTIVE", text_delta="Asking "),
            build_antigravity_subagent_step(7, "ACTIVE", "explorer"),
        ],
        [build_antigravity_step(6, "agent_response", "DONE", text_delta="a sub-agent.")],
        [build_antigravity_command_step(8, "ACTIVE", "sleep 100")],
        [build_antigravity_subagent_step(7, "DONE", "explorer")],
    ]
    queue_actions(
        *[
            partial(append_antigravity_output, dev_project, f"read {read_number}", *stdout_lines)
            for read_number, stdout_lines in enumerate(reads, start=1)
        ],
        lambda: append_events(dev_project, ANTIGRAVITY_STOP_EVENT),
    )
    followed_text = "".join(
        "".join(render_view_lines([line])) for line in follow_node(dev_project, "plan#1", False)
    )
    assert (
        followed_text
        == """plan#1
started  2026-08-31T12:00:00+02:00

── input ──
issue #5

── stdout ──
read 1
Reading the issue.
read 2
▸ run_command: ls
read 3
read 4
▸ run_command: cat a
▸ run_command: cat b
read 5
read 6
read 7
▸ run_command: false
read 8
read 9
▸ run_command: pwd
read 10
read 11
Asking a sub-agent.
▸ subagent: explorer
read 12
▸ run_command: sleep 100
read 13
read 14

interrupted  30s

── outcome ──
interrupted  30s

── handoff ──
(none)

"""
    )
    assert render_view_lines(show_node(dev_project, "plan#1", False)) == (
        """plan#1
started  2026-08-31T12:00:00+02:00
interrupted  30s

── input ──
issue #5

── stdout ──
Reading the issue.
▸ run_command: ls
▸ run_command: cat a
▸ run_command: cat b
▸ run_command: false
▸ run_command: pwd
Asking a sub-agent.
▸ subagent: explorer
▸ run_command: sleep 100

── stderr ──
read 1
read 2
read 3
read 4
read 5
read 6
read 7
read 8
read 9
read 10
read 11
read 12
read 13
read 14

── outcome ──
interrupted  30s

── handoff ──
(none)

""",
        "",
    )


def test_show_node_follow_renders_the_delivered_slots_in_the_input_section(
    dev_project: Path, queue_actions: Callable[..., None], hold_run_lock: RunLockHolder
) -> None:
    events = list(AT_CHECKS_2_EVENTS)
    events[find_event_index(events, "lint#2", "start")] = build_start_event(
        "lint#2", 100, kind="command", map="checks", store={"brief": "Brief."}
    )
    write_record(dev_project, events, {"checks"})
    hold_run_lock(dev_project)
    queue_actions(lambda: append_events(dev_project, CHECKS_2_ENDED_EVENTS[0]))
    stdout_text, stderr_text = render_view_lines(follow_node(dev_project, "lint#2", False))
    assert (
        stdout_text
        == """checks/lint#2
started  2026-08-31T12:01:40+02:00

── input ──
issue #5

Store brief:
Brief.

── stdout ──

ended    2026-08-31T12:01:41+02:00  1s
cost     $0.00

── outcome ──
pass

── handoff ──
(none)

"""
    )
    assert stderr_text == ""


def test_show_node_follow_renders_the_script_in_the_input_section(
    dev_project: Path, queue_actions: Callable[..., None], hold_run_lock: RunLockHolder
) -> None:
    events = list(AT_CHECKS_2_EVENTS)
    events[find_event_index(events, "lint#2", "start")] = build_start_event(
        "lint#2", 100, kind="command", map="checks", script="/home/user/.workgraph/scripts/lint.py"
    )
    write_record(dev_project, events, {"checks"})
    hold_run_lock(dev_project)
    queue_actions(lambda: append_events(dev_project, CHECKS_2_ENDED_EVENTS[0]))
    stdout_text, stderr_text = render_view_lines(follow_node(dev_project, "lint#2", False))
    assert (
        stdout_text
        == """checks/lint#2
started  2026-08-31T12:01:40+02:00

── input ──
issue #5

Script:
/home/user/.workgraph/scripts/lint.py

── stdout ──

ended    2026-08-31T12:01:41+02:00  1s
cost     $0.00

── outcome ──
pass

── handoff ──
(none)

"""
    )
    assert stderr_text == ""


def test_show_node_follow_on_an_ended_node_run_prints_the_same_output_as_without_follow(
    dev_project: Path, queue_actions: Callable[..., None], hold_run_lock: RunLockHolder
) -> None:
    write_record(dev_project, AT_CHECKS_2_EVENTS, {"checks"})
    hold_run_lock(dev_project)
    assert render_view_lines(follow_node(dev_project, "plan#1", False)) == (
        PLAN_1_NODE_RUN_OUTPUT,
        "",
    )


def test_show_node_follow_on_a_cut_node_run_prints_the_same_output_as_without_follow(
    dev_project: Path, queue_actions: Callable[..., None], hold_run_lock: RunLockHolder
) -> None:
    write_record(dev_project, CHECKS_2_CUT_EVENTS, {"checks"})
    hold_run_lock(dev_project)
    assert render_view_lines(follow_node(dev_project, "checks#2", False)) == (
        CHECKS_2_CUT_OUTPUT,
        "",
    )


def test_show_node_follow_on_an_ended_node_run_that_fell_back_prints_the_same_output(
    dev_project: Path, queue_actions: Callable[..., None]
) -> None:
    write_record(dev_project, PLAN_2_FELL_BACK_EVENTS, {"checks"}, RESUMED_SPAWN_OUTPUT)
    assert render_view_lines(follow_node(dev_project, "plan#2", False)) == (
        PLAN_2_FELL_BACK_OUTPUT,
        "",
    )


def test_show_node_follow_on_a_map_node_run_waits_for_its_end(
    dev_project: Path, queue_actions: Callable[..., None], hold_run_lock: RunLockHolder
) -> None:
    write_record(dev_project, AT_CHECKS_2_EVENTS, {"checks"})
    hold_run_lock(dev_project)
    queue_actions(lambda: append_events(dev_project, *CHECKS_2_ENDED_EVENTS))
    stdout_text, stderr_text = render_view_lines(follow_node(dev_project, "checks", False))
    assert (
        stdout_text
        == """checks#2
started  2026-08-31T12:01:40+02:00

── input ──
issue #5

── stdout ──
(none: map node)

ended    2026-08-31T12:01:42+02:00  2s
cost     $0.75  spent $1.77

── outcome ──
pass → END
  lint: pass
    lint#2  pass  1s
  test: pass
    test#2  pass  2s

── handoff ──
(none)

"""
    )
    assert stderr_text == ""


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
    dev_project: Path, queue_actions: Callable[..., None], hold_run_lock: RunLockHolder
) -> None:
    write_record(dev_project, ENDED_EVENTS[:-3], {"checks"})
    hold_run_lock(dev_project)

    def start_and_end_the_node_run() -> None:
        append_output(dev_project, "pr#1.stderr", "")
        append_output(dev_project, "pr#1.stdout", "", *ENDED_EVENTS[-3:])

    queue_actions(start_and_end_the_node_run)
    assert render_view_lines(follow_node(dev_project, "pr", False)) == (PR_1_ENDED_OUTPUT, "")


def test_show_node_follow_waits_for_the_journal_of_a_starting_run(
    dev_project: Path, queue_actions: Callable[..., None]
) -> None:
    queue_actions(lambda: write_record(dev_project, ENDED_EVENTS, {"checks"}))
    assert render_view_lines(follow_node(dev_project, "plan", False)) == (PLAN_3_ENDED_OUTPUT, "")


ANOTHER_RUN_ID = "20260831T110000Z-observed-0001"


def write_another_run_record(project: Path) -> None:
    """Write the run record of an ended run with another run id and the state that names it."""
    write_record(project, ENDED_EVENTS, {"checks"}, run_id=ANOTHER_RUN_ID)


def remove_state(project: Path) -> None:
    (project / STATE_FILE).unlink()


# The lines that show-node --follow prints for test#2 before its output.
TEST_2_FOLLOW_HEAD_OUTPUT = """checks/test#2
started  2026-08-31T12:01:40+02:00

── input ──
issue #5

── stdout ──
"""


def run_before_the_first_matching_call(
    monkeypatch: pytest.MonkeyPatch,
    owner: Any,
    function_name: str,
    action: Callable[[], None],
    is_matching_call: Callable[..., bool] = lambda *_arguments: True,
) -> None:
    """Patch the function of the owner to run the action before its first matching call."""
    real_function = getattr(owner, function_name)
    action_run = False

    def run_action_then_call(*arguments: Any, **keyword_arguments: Any) -> Any:
        nonlocal action_run
        if not action_run and is_matching_call(*arguments):
            action_run = True
            action()
        return real_function(*arguments, **keyword_arguments)

    monkeypatch.setattr(owner, function_name, run_action_then_call)


def write_another_run_record_at_the_first_lock_sample(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Model a new run that names its run record in the state after the open of the journal."""
    # The lock file of an ended run: the lock sample of each read of the journal locks it.
    (project / LOCK_FILE).touch()
    run_before_the_first_matching_call(
        monkeypatch, fcntl, "flock", lambda: write_another_run_record(project)
    )


def replace_run_before_the_open_of_test_2_stdout(
    project: Path, first_run_record: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Model a new run between the read of test#2's start and the open of its output files."""

    def replace_run() -> None:
        for stream in ("stdout", "stderr"):
            (first_run_record / f"test#2.{stream}").unlink()
        write_another_run_record(project)

    run_before_the_first_matching_call(
        monkeypatch,
        Path,
        "open",
        replace_run,
        lambda path, *_arguments: path == first_run_record / "test#2.stdout",
    )


def test_show_node_follow_waits_through_a_new_run_that_replaces_the_state(
    dev_project: Path, monkeypatch: pytest.MonkeyPatch, queue_actions: Callable[..., None]
) -> None:
    first_run_record = write_record(
        dev_project, ENDED_EVENTS, {"checks"}, {"pr#1.stderr": "pr#1 of the first run\n"}
    )
    first_run_record_entries = read_directory_bytes(first_run_record)
    write_another_run_record_at_the_first_lock_sample(dev_project, monkeypatch)
    queue_actions(lambda: None)
    assert render_view_lines(follow_node(dev_project, "pr", False)) == (PR_1_ENDED_OUTPUT, "")
    assert read_directory_bytes(first_run_record) == first_run_record_entries


@pytest.mark.parametrize(
    "change_state",
    [
        pytest.param(write_another_run_record, id="state-names-another-run-record"),
        pytest.param(remove_state, id="state-missing"),
    ],
)
def test_a_node_follow_of_a_replaced_run_is_an_error(
    dev_project: Path,
    queue_actions: Callable[..., None],
    hold_run_lock: RunLockHolder,
    change_state: Callable[[Path], None],
) -> None:
    first_run_record = write_record(dev_project, AT_CHECKS_2_EVENTS, {"checks"})
    first_run_record_entries = read_directory_bytes(first_run_record)
    hold_run_lock(dev_project)
    queue_actions(lambda: change_state(dev_project))
    followed_lines: list[Text | str] = []
    with pytest.raises(RecordError) as error:
        followed_lines.extend(follow_node(dev_project, "test", False))
    assert str(error.value) == "the run was replaced"
    assert render_view_lines(followed_lines) == (TEST_2_FOLLOW_HEAD_OUTPUT, "")
    assert read_directory_bytes(first_run_record) == first_run_record_entries


def test_a_node_follow_of_a_run_that_a_new_run_replaces_while_the_follow_starts_is_an_error(
    dev_project: Path,
    queue_actions: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    hold_run_lock: RunLockHolder,
) -> None:
    first_run_record = write_record(dev_project, AT_CHECKS_2_EVENTS, {"checks"})
    kept_entries = {
        entry_name: entry_bytes
        for entry_name, entry_bytes in read_directory_bytes(first_run_record).items()
        if entry_name not in {"test#2.stdout", "test#2.stderr"}
    }
    hold_run_lock(dev_project)
    replace_run_before_the_open_of_test_2_stdout(dev_project, first_run_record, monkeypatch)
    followed_lines: list[Text | str] = []
    with pytest.raises(RecordError) as error:
        followed_lines.extend(follow_node(dev_project, "test", False))
    assert str(error.value) == "the run was replaced"
    assert render_view_lines(followed_lines) == (TEST_2_FOLLOW_HEAD_OUTPUT, "")
    assert read_directory_bytes(first_run_record) == kept_entries


def test_show_node_follow_on_a_run_that_exits_without_a_stop_is_an_error(
    dev_project: Path, queue_actions: Callable[..., None], hold_run_lock: RunLockHolder
) -> None:
    write_record(dev_project, AT_CHECKS_2_EVENTS, {"checks"})
    queue_actions(hold_run_lock(dev_project))
    followed_lines: list[Text | str] = []
    with pytest.raises(RecordError) as error:
        followed_lines.extend(follow_node(dev_project, "test", False))
    assert str(error.value) == "the run stopped without a stop event"
    assert render_view_lines(followed_lines) == (TEST_2_FOLLOW_HEAD_OUTPUT, "")


PLAN_2_ENDED_AFTER_FALLBACK_EVENTS = [
    build_end_event(
        "plan#2",
        100,
        outcome="done",
        tone="neutral",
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


def move_output_aside(project: Path, node_run_name: str, spawn_label: str) -> None:
    """Move a node run's output to `<node run>.<label>.<stream>` and open fresh files."""
    run_record = find_run_record(project)
    for stream in ("stdout", "stderr"):
        output_path = run_record / f"{node_run_name}.{stream}"
        output_path.rename(run_record / f"{node_run_name}.{spawn_label}.{stream}")
        output_path.touch()


def fall_back(project: Path) -> None:
    """Move plan#2's output aside, open fresh files, then journal the fallback, as a run does."""
    move_output_aside(project, "plan#2", "resume")
    append_events(project, FALLBACK_EVENT)


def queue_fallback_actions(project: Path, queue_actions: Callable[..., None]) -> None:
    """Queue a resumed spawn that falls back, then a fresh spawn that ends the node run."""
    queue_actions(
        lambda: append_output(
            project, "plan#2.stdout", RESUMED_SPAWN_OUTPUT["plan#2.resume.stdout"]
        ),
        lambda: append_output(
            project, "plan#2.stderr", RESUMED_SPAWN_OUTPUT["plan#2.resume.stderr"]
        ),
        lambda: fall_back(project),
    )
    queue_fresh_spawn_actions(project, queue_actions)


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
    dev_project: Path, queue_actions: Callable[..., None], hold_run_lock: RunLockHolder
) -> None:
    write_record(dev_project, RESUMED_EVENTS_AT_PLAN_2, {"checks"})
    hold_run_lock(dev_project)
    queue_fallback_actions(dev_project, queue_actions)
    assert render_view_lines(follow_node(dev_project, "plan#2", False)) == (
        FOLLOWED_FALLBACK_OUTPUT,
        FOLLOWED_FALLBACK_STDERR,
    )


def write_record_after_the_fallback(project: Path, hold_run_lock: RunLockHolder) -> None:
    """Write the record of a node run whose fresh spawn has not written yet."""
    write_record(
        project,
        [*RESUMED_EVENTS_AT_PLAN_2, FALLBACK_EVENT],
        {"checks"},
        {
            "plan#2.resume.stdout": RESUMED_SPAWN_OUTPUT["plan#2.resume.stdout"],
            "plan#2.resume.stderr": RESUMED_SPAWN_OUTPUT["plan#2.resume.stderr"],
        },
    )
    hold_run_lock(project)


def queue_fresh_spawn_actions(project: Path, queue_actions: Callable[..., None]) -> None:
    """Queue the fresh spawn's output and the events that end the node run."""
    queue_actions(
        lambda: append_output(project, "plan#2.stdout", RESUMED_SPAWN_OUTPUT["plan#2.stdout"]),
        lambda: append_events(project, *PLAN_2_ENDED_AFTER_FALLBACK_EVENTS),
    )


def test_show_node_follow_attached_after_a_fallback_prints_the_same_output(
    dev_project: Path, queue_actions: Callable[..., None], hold_run_lock: RunLockHolder
) -> None:
    write_record_after_the_fallback(dev_project, hold_run_lock)
    queue_fresh_spawn_actions(dev_project, queue_actions)
    assert render_view_lines(follow_node(dev_project, "plan#2", False)) == (
        FOLLOWED_FALLBACK_OUTPUT,
        FOLLOWED_FALLBACK_STDERR,
    )


def request_outcome(project: Path) -> None:
    """Write plan#1's last partial line, move its output aside, then journal the outcome request."""
    last_stderr_line = OUTCOME_REQUEST_SPAWN_OUTPUT["plan#1.no-outcome.stderr"].removesuffix("\n")
    append_output(project, "plan#1.stderr", last_stderr_line)
    move_output_aside(project, "plan#1", "no-outcome")
    append_events(project, OUTCOME_REQUEST_EVENTS[2])


def queue_outcome_request_actions(
    project: Path, queue_actions: Callable[..., None], attached_after_the_request: bool
) -> None:
    """Queue plan#1's spawn without outcome, its outcome request, and its end.

    For a follow that attaches after the outcome request, the actions up to the request run now.
    """
    actions_through_the_request: list[Callable[[], None]] = [
        lambda: append_output(
            project, "plan#1.stdout", OUTCOME_REQUEST_SPAWN_OUTPUT["plan#1.no-outcome.stdout"]
        ),
        lambda: request_outcome(project),
    ]
    if attached_after_the_request:
        for run_action in actions_through_the_request:
            run_action()
    else:
        queue_actions(*actions_through_the_request)
    queue_actions(
        lambda: append_output(
            project, "plan#1.stdout", OUTCOME_REQUEST_SPAWN_OUTPUT["plan#1.stdout"]
        ),
        lambda: append_output(project, "plan#1.stderr", "outcome request warn\n"),
        lambda: append_events(project, OUTCOME_REQUEST_EVENTS[3]),
    )


@pytest.mark.parametrize(
    "attached_after_the_request",
    [False, True],
    ids=["attached-before-call-1-ends", "attached-after-the-outcome-request"],
)
def test_show_node_follow_prints_the_lines_of_show_node_around_an_outcome_request(
    dev_project: Path,
    queue_actions: Callable[..., None],
    hold_run_lock: RunLockHolder,
    attached_after_the_request: bool,
) -> None:
    write_record(dev_project, OUTCOME_REQUEST_EVENTS[:2], {"checks"}, {"plan#1.stdout": ""})
    hold_run_lock(dev_project)
    queue_outcome_request_actions(dev_project, queue_actions, attached_after_the_request)
    assert render_view_lines(follow_node(dev_project, "plan#1", True)) == (
        """plan#1
started  2026-08-31T12:00:01+02:00

── input ──
issue #5

── stdout ──
"""
        + OUTCOME_REQUEST_SPAWN_OUTPUT["plan#1.no-outcome.stdout"]
        + "OUTCOME REQUEST → same session  node 'plan': agent reported no outcome from ['done']\n"
        + OUTCOME_REQUEST_SPAWN_OUTPUT["plan#1.stdout"]
        + """
ended    2026-08-31T12:00:31+02:00  30s
cost     $0.42  spent $0.42
session  plan-1

── permission denials ──
(none)

── outcome ──
done → checks

── handoff ──
Plan.
Two steps.

""",
        "first spawn warn\nOUTCOME REQUEST → same session\noutcome request warn\n",
    )


def prepare_follow_after_a_fallback_and_an_outcome_request(
    project: Path, queue_actions: Callable[..., None], hold_run_lock: RunLockHolder
) -> None:
    """Write the record of plan#2 before its outcome request writes, then queue its output and end."""
    write_record(
        project,
        PLAN_2_FELL_BACK_AND_REQUESTED_OUTCOME_EVENTS[:12],
        {"checks"},
        {**FELL_BACK_AND_REQUESTED_OUTCOME_SPAWN_OUTPUT, "plan#2.stdout": "", "plan#2.stderr": ""},
    )
    hold_run_lock(project)
    queue_actions(
        lambda: append_output(
            project, "plan#2.stdout", FELL_BACK_AND_REQUESTED_OUTCOME_SPAWN_OUTPUT["plan#2.stdout"]
        ),
        lambda: append_output(
            project, "plan#2.stderr", FELL_BACK_AND_REQUESTED_OUTCOME_SPAWN_OUTPUT["plan#2.stderr"]
        ),
        lambda: append_events(project, *PLAN_2_ENDED_AFTER_FALLBACK_EVENTS),
    )


def test_show_node_follow_after_a_fallback_and_an_outcome_request_prints_the_three_spawns_in_order(
    dev_project: Path, queue_actions: Callable[..., None], hold_run_lock: RunLockHolder
) -> None:
    prepare_follow_after_a_fallback_and_an_outcome_request(
        dev_project, queue_actions, hold_run_lock
    )
    assert render_view_lines(follow_node(dev_project, "plan#2", False)) == (
        f"""plan#2
started  2026-08-31T12:01:31+02:00  resumed plan#1

── input ──
issue #5

Handoff from checks:
{CHECKS_HANDOFF}

── stdout ──
Resuming.
FALLBACK → fresh spawn  boom
Starting over.
OUTCOME REQUEST → same session  node 'plan': agent reported no outcome from ['done']
Reporting.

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

""",
        "resumed warn\nFALLBACK → fresh spawn\n"
        "fresh spawn warn\nOUTCOME REQUEST → same session\n"
        "outcome request warn\n",
    )


@pytest.mark.parametrize(
    ("notice_event", "rendered_line"),
    [
        pytest.param(
            build_event("mount_skipped", 0, mount="tree", source="@tree"),
            "mount 'tree' skipped: @tree is missing",
            id="skipped-mount",
        ),
        pytest.param(
            build_event(
                "variable_skipped", 0, entry="token", variable="WG_TOKEN", source="WG_MISSING"
            ),
            "variable WG_TOKEN of 'token' skipped: host variable WG_MISSING is not set",
            id="skipped-variable",
        ),
        pytest.param(
            build_event(
                "container_removed", 0, container="workgraph-0123456789abcdef", node_run="plan#1"
            ),
            "leftover container workgraph-0123456789abcdef of plan#1 removed",
            id="removed-container-with-node-run",
        ),
        pytest.param(
            build_event(
                "container_removed", 0, container="workgraph-0123456789abcdef", node_run=None
            ),
            "leftover container workgraph-0123456789abcdef removed",
            id="removed-container-without-node-run",
        ),
        pytest.param(
            build_event("network_denied", 0, node="plan#1", host="www.iana.org", port=443),
            "node 'plan': network denied www.iana.org:443",
            id="network-denial",
        ),
    ],
)
def test_a_run_notice_renders_on_its_own_line_after_the_run_line(
    dev_project: Path, notice_event: dict[str, Any], rendered_line: str
) -> None:
    run_event, *later_events = ENDED_EVENTS
    write_record(dev_project, [run_event, notice_event, *later_events], {"checks"})
    run_line, *later_lines = JOURNAL_ENDED_OUTPUT.splitlines(keepends=True)
    stdout_text, stderr_text = render_view_lines(show_journal(dev_project, False, False))
    assert stdout_text == (
        run_line + f"2026-08-31T12:00:00+02:00  {rendered_line}\n" + "".join(later_lines)
    )
    assert stderr_text == ""


@pytest.mark.parametrize(
    ("color", "expected_output"),
    [
        pytest.param(
            False,
            """2026-08-31T12:00:00+02:00  run: observed "issue #5"
2026-08-31T12:00:01+02:00  plan#1: started
2026-08-31T12:00:31+02:00  plan#1: failure → plan  30s  $0.42
2026-08-31T12:00:31+02:00  plan#2: started
2026-08-31T12:01:01+02:00  plan#2: failure: node 'plan': agent exited with code 1  30s
2026-08-31T12:01:01+02:00  failure at plan · spent 1m00s · $0.52
""",
            id="plain",
        ),
        pytest.param(
            True,
            '\x1b[38;5;248m2026-08-31T12:00:00+02:00  \x1b[0mrun: observed "issue #5"\n'
            "\x1b[38;5;248m2026-08-31T12:00:01+02:00  \x1b[0m\x1b[38;5;248mplan#1: started\x1b[0m\n"
            "\x1b[38;5;248m2026-08-31T12:00:31+02:00  \x1b[0m"
            "plan#1: \x1b[37mfailure → plan\x1b[0m\x1b[38;5;248m  30s\x1b[0m\x1b[38;5;248m  $0.42\x1b[0m\n"
            "\x1b[38;5;248m2026-08-31T12:00:31+02:00  \x1b[0m\x1b[38;5;248mplan#2: started\x1b[0m\n"
            "\x1b[38;5;248m2026-08-31T12:01:01+02:00  \x1b[0m"
            "plan#2: \x1b[31mfailure: node 'plan': agent exited with code 1\x1b[0m"
            "\x1b[38;5;248m  30s\x1b[0m\n"
            "\x1b[38;5;248m2026-08-31T12:01:01+02:00  \x1b[0m"
            "\x1b[31mfailure at plan\x1b[0m\x1b[38;5;248m · spent 1m00s · $0.52\x1b[0m\n",
            id="colored",
        ),
    ],
)
def test_an_outcome_named_failure_renders_as_an_outcome_and_an_execution_failure_as_a_failure(
    dev_project: Path, color: bool, expected_output: str
) -> None:
    write_record(dev_project, FAILURE_OUTCOME_EVENTS, set())
    stdout_text, stderr_text = render_view_lines(
        show_journal(dev_project, False, False), color=color
    )
    assert stdout_text == expected_output
    assert stderr_text == ""


FAILED_JOURNAL_OUTPUT = """2026-08-31T12:00:00+02:00  run: observed "issue #5"
2026-08-31T12:00:01+02:00  plan#1: started
2026-08-31T12:00:31+02:00  plan#1: failure: node 'plan': agent exited with code 1  30s
2026-08-31T12:00:31+02:00  failure at plan · spent 30s · $0.42
"""
# The journal lines of PLAN_2_ENDED_EVENTS.
PLAN_2_ENDED_JOURNAL_LINES = JOURNAL_ENDED_OUTPUT.splitlines(keepends=True)[:11]
PLAN_2_ENDED_JOURNAL_OUTPUT = "".join(PLAN_2_ENDED_JOURNAL_LINES)
# The journal lines of AT_CHECKS_2_EVENTS: the lines up to plan#2's end, then the starts of checks#2.
AT_CHECKS_2_JOURNAL_LINES = [
    *PLAN_2_ENDED_JOURNAL_LINES,
    "2026-08-31T12:01:40+02:00  checks#2: started\n",
    "2026-08-31T12:01:40+02:00  checks/lint#2: started\n",
    "2026-08-31T12:01:40+02:00  checks/test#2: started\n",
]
AT_CHECKS_2_JOURNAL_OUTPUT = "".join(AT_CHECKS_2_JOURNAL_LINES)
# The lines of the events of IN_PROGRESS_EVENTS.
IN_PROGRESS_JOURNAL_OUTPUT = (
    AT_CHECKS_2_JOURNAL_OUTPUT + "2026-08-31T12:01:41+02:00  checks/lint#2: pass  1s\n"
)


@pytest.mark.parametrize(
    ("events", "expected_output"),
    [
        pytest.param(FAILED_EVENTS, FAILED_JOURNAL_OUTPUT, id="failure"),
        pytest.param(
            [
                *BUDGET_EVENTS,
                BUDGET_STOP_EVENT,
            ],
            PLAN_2_ENDED_JOURNAL_OUTPUT
            + "2026-08-31T12:01:40+02:00  plan: budget.cost → ship\n"
            + "2026-08-31T12:01:40+02:00  budget at ship · spent 1m39s · $1.02\n",
            id="budget",
        ),
    ],
)
def test_every_stop_reason_ends_on_the_stop_line(
    dev_project: Path, events: list[dict[str, Any]], expected_output: str
) -> None:
    write_record(dev_project, events, {"checks"})
    stdout_text, stderr_text = render_view_lines(show_journal(dev_project, False, False))
    assert stdout_text == expected_output
    assert stderr_text == ""


def test_an_interrupted_stop_renders_its_own_spent_amounts(dev_project: Path) -> None:
    write_record(dev_project, INTERRUPTED_EVENTS, {"checks"})
    stdout_text, stderr_text = render_view_lines(show_journal(dev_project, False, False))
    assert stdout_text == (
        IN_PROGRESS_JOURNAL_OUTPUT
        + "2026-08-31T12:02:40+02:00  interrupted at checks · spent 2m39s · $1.50\n"
    )
    assert stderr_text == ""


def test_a_resume_line_ends_with_each_changed_value(dev_project: Path) -> None:
    changed_values = {"budget.cost": 15.0, "test.visits": 0}
    write_record(
        dev_project,
        [*FAILED_EVENTS, build_event("resume", 400, changed_values=changed_values)],
        {"checks"},
    )
    write_state(dev_project, node="plan", spent_time=30, spent_cost=0.4213)
    stdout_text, stderr_text = render_view_lines(show_journal(dev_project, False, False))
    assert stdout_text == (
        FAILED_JOURNAL_OUTPUT
        + """2026-08-31T12:06:40+02:00  resumed  budget.cost=15  test.visits=0
                           interrupted at plan · spent 30s · $0.42
"""
    )
    assert stderr_text == ""


BUDGET_EVENT_JOURNAL = [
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


def test_show_journal_prints_a_budget_event_as_the_node_the_budget_and_the_target_then_each_changed_value(
    dev_project: Path,
) -> None:
    write_record(dev_project, BUDGET_EVENT_JOURNAL, set())
    stdout_text, stderr_text = render_view_lines(show_journal(dev_project, False, False))
    assert stdout_text == (
        """2026-08-31T12:00:00+02:00  run: observed "issue #5"
2026-08-31T12:00:01+02:00  implement: budget.cost → approve-more  budget.cost=40
2026-08-31T12:00:02+02:00  END · spent 0s
"""
    )
    assert stderr_text == ""


def test_show_journal_prints_the_target_of_a_decision_whose_resume_event_carries_one(
    dev_project: Path,
) -> None:
    events = [
        build_event("run", 0, workflow="observed", input="issue #5", start="approve-more"),
        build_event(
            "stop",
            1,
            reason="gate",
            node="approve-more",
            question="Add 10 USD?",
            spent_time=0,
            spent_cost=0,
        ),
        build_event(
            "resume",
            2,
            decision="accept",
            feedback=None,
            target="find-commit",
            changed_values={"budget.cost": 40},
        ),
        build_event("stop", 3, reason="end", node="find-commit", spent_time=0, spent_cost=0),
    ]
    write_record(dev_project, events, set())
    stdout_text, stderr_text = render_view_lines(show_journal(dev_project, False, False))
    assert stdout_text == (
        """2026-08-31T12:00:00+02:00  run: observed "issue #5"
2026-08-31T12:00:01+02:00  parked at approve-more: Add 10 USD? · spent 0s
2026-08-31T12:00:02+02:00  approve-more: accept → find-commit  budget.cost=40
2026-08-31T12:00:03+02:00  END · spent 0s
"""
    )
    assert stderr_text == ""


def test_show_journal_renders_the_park_at_a_steer_node_and_the_resume(project: Path) -> None:
    write_record(project, STEER_RESUMED_EVENTS, set())
    stdout_text, stderr_text = render_view_lines(show_journal(project, False, False))
    assert stdout_text == (
        """2026-08-31T12:00:00+02:00  run: steer "issue #9"
2026-08-31T12:00:00+02:00  first#1: started
2026-08-31T12:00:01+02:00  first#1: fail → check  1s
2026-08-31T12:00:01+02:00  check#1: started
2026-08-31T12:00:02+02:00  check#1: fail → ask-human  1s
2026-08-31T12:00:02+02:00  parked at ask-human from check: Fix it, then resume. · spent 2s
2026-08-31T12:01:02+02:00  resumed
2026-08-31T12:01:02+02:00  check#2: started
2026-08-31T12:01:03+02:00  check#2: pass → END  1s
2026-08-31T12:01:03+02:00  END · spent 3s
"""
    )
    assert stderr_text == ""


def test_show_journal_prints_the_outcome_that_a_resume_gives_in_the_color_of_its_tone_then_each_changed_value(
    project: Path,
) -> None:
    write_record(project, OUTCOME_AFTER_STEER_EVENTS, set())
    stdout_text, stderr_text = render_view_lines(show_journal(project, False, False), color=True)
    assert stdout_text == (
        "\x1b[38;5;248m2026-08-31T12:00:00+02:00  \x1b[0m"
        'run: implement_review "issue #9"\n'
        "\x1b[38;5;248m2026-08-31T12:00:00+02:00  \x1b[0m"
        "\x1b[38;5;248mimplement#1: started\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T12:12:00+02:00  \x1b[0m"
        "implement#1: \x1b[33mblocked → ask-human\x1b[0m"
        "\x1b[38;5;248m  12m00s\x1b[0m\x1b[38;5;248m  $0.35\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T12:12:00+02:00  \x1b[0m"
        "\x1b[1;33mparked at ask-human from implement: What next?\x1b[0m"
        "\x1b[1;38;5;248m · spent 12m00s · $0.35\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T12:13:00+02:00  \x1b[0m"
        "\x1b[32mimplement: done → review\x1b[0m"
        "\x1b[38;5;248m  implement.budget.visits=4\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T12:13:00+02:00  \x1b[0m"
        "\x1b[38;5;248mreview#1: started\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T12:14:00+02:00  \x1b[0m"
        "review#1: \x1b[37mapprove → END\x1b[0m"
        "\x1b[38;5;248m  1m00s\x1b[0m\x1b[38;5;248m  $0.10\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T12:14:00+02:00  \x1b[0m"
        "\x1b[32mEND\x1b[0m\x1b[38;5;248m · spent 13m00s · $0.45\x1b[0m\n"
    )
    assert stderr_text == ""


IMPLEMENT_1_BLOCKED_OUTPUT = """implement#1
started  2026-08-31T12:00:00+02:00
ended    2026-08-31T12:12:00+02:00  12m00s
cost     $0.35  spent $0.35
session  implement-1

── input ──
issue #9

── stdout ──
(empty)

── stderr ──
(empty)

── permission denials ──
(none)

── outcome ──
blocked → ask-human

── handoff ──
The database is down.

"""


@pytest.mark.parametrize("node_run_identifier", ["implement#1", "implement"])
def test_show_node_shows_the_end_of_the_last_node_run_after_a_resume_that_gives_the_outcome_of_the_node(
    project: Path, node_run_identifier: str
) -> None:
    write_record(project, OUTCOME_AFTER_STEER_EVENTS, set())
    assert render_view_lines(show_node(project, node_run_identifier, False)) == (
        IMPLEMENT_1_BLOCKED_OUTPUT,
        "",
    )


@pytest.mark.parametrize("event_kind", ["heartbeat", "limit"])
def test_show_journal_rejects_an_unknown_event_kind(dev_project: Path, event_kind: str) -> None:
    write_record(dev_project, [ENDED_EVENTS[0], build_event(event_kind, 1)], {"checks"})
    with pytest.raises(RecordError) as error:
        show_journal(dev_project, False, False)
    assert str(error.value) == f"unknown event kind: {event_kind}"


def test_a_run_in_progress_ends_on_the_untimestamped_running_line(
    dev_project: Path, frozen_clock: None, hold_run_lock: RunLockHolder
) -> None:
    write_record(dev_project, IN_PROGRESS_EVENTS, {"checks"})
    write_state(dev_project, node="checks", spent_time=99, spent_cost=1.0213)
    hold_run_lock(dev_project)
    stdout_text, stderr_text = render_view_lines(show_journal(dev_project, False, False))
    assert stdout_text == (
        IN_PROGRESS_JOURNAL_OUTPUT
        + "                           running checks#2 20s… · spent 1m39s · $1.02\n"
    )
    assert stderr_text == ""


def test_an_interrupted_run_ends_on_the_interrupted_line(dev_project: Path) -> None:
    write_record(dev_project, IN_PROGRESS_EVENTS, {"checks"})
    write_state(dev_project, node="checks", spent_time=99, spent_cost=1.0213)
    (dev_project / LOCK_FILE).touch()
    stdout_text, stderr_text = render_view_lines(show_journal(dev_project, False, False))
    assert stdout_text == (
        IN_PROGRESS_JOURNAL_OUTPUT
        + "                           interrupted at checks · spent 1m39s · $1.02\n"
    )
    assert stderr_text == ""


def test_a_run_interrupted_before_its_state_names_the_start_node(dev_project: Path) -> None:
    write_record(dev_project, PARKED_EVENTS[:1], {"checks"})
    stdout_text, stderr_text = render_view_lines(show_journal(dev_project, False, False))
    assert (
        stdout_text
        == """2026-08-31T12:00:00+02:00  run: observed "issue #5"
                           interrupted at plan · spent 0s
"""
    )
    assert stderr_text == ""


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
    in_progress_project: Path, frozen_clock: None
) -> None:
    stdout_text, stderr_text = render_view_lines(show_journal(in_progress_project, True, False))
    assert stdout_text == (
        WITH_NODES_OUTPUT
        + "[workgraph#] "
        + " " * 27
        + "running plan#2 29s… · spent 1m30s · $0.92\n"
    )
    assert stderr_text == ""


def test_with_nodes_splits_output_on_newlines_only(
    in_progress_project: Path, frozen_clock: None
) -> None:
    (find_run_record(in_progress_project) / "lint#1.stdout").write_text(
        "progress\rAll checks passed!\n"
    )
    stdout_text, stderr_text = render_view_lines(show_journal(in_progress_project, True, False))
    assert stdout_text == (
        """[workgraph#] 2026-08-31T12:00:00+02:00  run: observed "issue #5"
[workgraph#] 2026-08-31T12:00:01+02:00  plan#1: started
"""
        + "".join(f"[plan#1] {line}\n" for line in PLAN_TRANSCRIPT.splitlines())
        + """[workgraph#] 2026-08-31T12:00:31+02:00  plan#1: done → checks  30s  $0.42
[workgraph#] 2026-08-31T12:00:31+02:00  checks#1: started
[workgraph#] 2026-08-31T12:00:31+02:00  checks/lint#1: started
[workgraph#] 2026-08-31T12:00:31+02:00  checks/test#1: started
[checks/lint#1] progressAll checks passed!
[checks/lint#1 stderr] warn: [x]
[workgraph#] 2026-08-31T12:00:33+02:00  checks/lint#1: pass  2s
[workgraph#] 2026-08-31T12:01:31+02:00  checks/test#1: failure: node 'test': agent reported an error  1m00s
[workgraph#] 2026-08-31T12:01:31+02:00  checks#1: fail → plan  1m00s
[workgraph#] 2026-08-31T12:01:31+02:00  plan#2: started
[plan#2] Working.
[workgraph#]                            running plan#2 29s… · spent 1m30s · $0.92
"""
    )
    assert stderr_text == ""


def test_with_nodes_raw_prints_the_stream_json_lines(
    in_progress_project: Path, frozen_clock: None
) -> None:
    stdout_text, stderr_text = render_view_lines(show_journal(in_progress_project, True, True))
    assert stdout_text == (
        """[workgraph#] 2026-08-31T12:00:00+02:00  run: observed "issue #5"
[workgraph#] 2026-08-31T12:00:01+02:00  plan#1: started
"""
        + "".join(f"[plan#1] {line}\n" for line in PLAN_STDOUT.splitlines())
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
[plan#2] {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "Working."}]}}
[plan#2] {"type": "assis
[workgraph#]                            running plan#2 29s… · spent 1m30s · $0.92
"""
    )
    assert stderr_text == ""


def test_with_nodes_prints_an_interrupted_node_run_output_before_the_resume_line(
    dev_project: Path, frozen_clock: None, hold_run_lock: RunLockHolder
) -> None:
    write_record(
        dev_project,
        [
            *PLAN_1_STARTED_EVENTS,
            build_event("resume", 40, changed_values={"budget.time_soft": 330.0}),
            build_start_event("plan#2", 40, kind="agent", harness="claude"),
        ],
        {"checks"},
        {"plan#1.stdout": 'Working.\n{"type": "assis'},
    )
    hold_run_lock(dev_project)
    stdout_text, stderr_text = render_view_lines(show_journal(dev_project, True, True))
    assert (
        stdout_text
        == """[workgraph#] 2026-08-31T12:00:00+02:00  run: observed "issue #5"
[workgraph#] 2026-08-31T12:00:01+02:00  plan#1: started
[plan#1] Working.
[plan#1] {"type": "assis
[workgraph#] 2026-08-31T12:00:40+02:00  resumed  budget.time_soft=330
[workgraph#] 2026-08-31T12:00:40+02:00  plan#2: started
[workgraph#]                            running plan#2 1m20s… · spent 0s
"""
    )
    assert stderr_text == ""


def test_with_nodes_reports_a_missing_output_file(
    dev_project: Path, hold_run_lock: RunLockHolder
) -> None:
    run_record = write_record(dev_project, IN_PROGRESS_EVENTS, {"checks"})
    hold_run_lock(dev_project)
    (run_record / "test#2.stdout").unlink()
    with pytest.raises(RecordError) as error:
        show_journal(dev_project, True, False)
    assert str(error.value) == f"no output file {run_record}/test#2.stdout"


@pytest.mark.parametrize(
    ("state_names_a_run_record", "journal_text"),
    [
        pytest.param(False, None, id="no-state"),
        pytest.param(True, None, id="no-journal"),
        pytest.param(True, "", id="empty-journal"),
    ],
)
def test_show_journal_without_a_run_is_an_error(
    project: Path, instant_sleep: None, state_names_a_run_record: bool, journal_text: str | None
) -> None:
    (project / RUN_STATE_DIR).mkdir(parents=True)
    if state_names_a_run_record:
        run_record = create_run_record()
        if journal_text is not None:
            (run_record / "journal.jsonl").write_text(journal_text)
        write_state(project, node="plan", run_record=str(run_record))
    with pytest.raises(RecordError) as error:
        show_journal(project, False, False)
    assert str(error.value) == f"no run in {project}"


def test_show_journal_waits_for_the_journal_of_a_starting_run(
    dev_project: Path, queue_actions: Callable[..., None]
) -> None:
    queue_actions(lambda: write_record(dev_project, ENDED_EVENTS, {"checks"}))
    assert render_view_lines(show_journal(dev_project, False, False)) == (JOURNAL_ENDED_OUTPUT, "")


def test_show_journal_colors_its_lines_on_a_terminal(dev_project: Path) -> None:
    write_record(dev_project, ENDED_EVENTS, {"checks"})
    stdout_text, stderr_text = render_view_lines(
        show_journal(dev_project, False, False), color=True
    )
    assert stdout_text == (
        '\x1b[38;5;248m2026-08-31T12:00:00+02:00  \x1b[0mrun: observed "issue #5"\n'
        "\x1b[38;5;248m2026-08-31T12:00:01+02:00  \x1b[0m\x1b[38;5;248mplan#1: started\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T12:00:31+02:00  \x1b[0m"
        "plan#1: \x1b[37mdone → checks\x1b[0m\x1b[38;5;248m  30s\x1b[0m\x1b[38;5;248m  $0.42\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T12:00:31+02:00  \x1b[0m\x1b[38;5;248mchecks#1: started\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T12:00:31+02:00  \x1b[0m"
        "\x1b[38;5;248mchecks/lint#1: started\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T12:00:31+02:00  \x1b[0m"
        "\x1b[38;5;248mchecks/test#1: started\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T12:00:33+02:00  \x1b[0m"
        "checks/lint#1: \x1b[32mpass\x1b[0m\x1b[38;5;248m  2s\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T12:01:31+02:00  \x1b[0m"
        "checks/test#1: \x1b[31mfailure: node 'test': agent reported an error\x1b[0m"
        "\x1b[38;5;248m  1m00s\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T12:01:31+02:00  \x1b[0m"
        "checks#1: \x1b[31mfail → plan\x1b[0m\x1b[38;5;248m  1m00s\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T12:01:31+02:00  \x1b[0m\x1b[38;5;248mplan#2: started\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T12:01:40+02:00  \x1b[0m"
        "plan#2: \x1b[37mdone → checks\x1b[0m\x1b[38;5;248m  9s\x1b[0m\x1b[38;5;248m  $0.10\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T12:01:40+02:00  \x1b[0m\x1b[33mplan: budget.cost → ship\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T12:01:40+02:00  \x1b[0m"
        "\x1b[1;33mparked at ship: Ship it?\x1b[0m\x1b[1;38;5;248m · spent 1m39s · $1.02\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T12:03:20+02:00  \x1b[0m"
        "\x1b[33mship: reject\x1b[0m\x1b[38;5;248m  budget.cost=2\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T12:03:20+02:00  \x1b[0m\x1b[38;5;248mplan#3: started\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T12:03:50+02:00  \x1b[0m"
        "plan#3: \x1b[37mdone → checks\x1b[0m\x1b[38;5;248m  30s\x1b[0m\x1b[38;5;248m  $0.50\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T12:03:50+02:00  \x1b[0m\x1b[38;5;248mchecks#2: started\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T12:03:50+02:00  \x1b[0m"
        "\x1b[38;5;248mchecks/lint#2: started\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T12:03:50+02:00  \x1b[0m"
        "\x1b[38;5;248mchecks/test#2: started\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T12:03:51+02:00  \x1b[0m"
        "checks/lint#2: \x1b[32mpass\x1b[0m\x1b[38;5;248m  1s\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T13:03:50+02:00  \x1b[0m"
        "checks/test#2: \x1b[37mpass\x1b[0m\x1b[38;5;248m  1h00m\x1b[0m\x1b[38;5;248m  $0.75\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T13:03:50+02:00  \x1b[0m"
        "checks#2: \x1b[32mpass → ship\x1b[0m\x1b[38;5;248m  1h00m\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T13:03:50+02:00  \x1b[0m"
        "\x1b[1;33mparked at ship: Ship it?\x1b[0m\x1b[1;38;5;248m · spent 1h02m · $2.27\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T13:06:40+02:00  \x1b[0m\x1b[32mship: accept\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T13:06:40+02:00  \x1b[0m\x1b[38;5;248mpr#1: started\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T13:06:50+02:00  \x1b[0m"
        "pr#1: \x1b[37mdone → END\x1b[0m\x1b[38;5;248m  10s\x1b[0m\x1b[38;5;248m  $0.20\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T13:06:50+02:00  \x1b[0m"
        "\x1b[32mEND\x1b[0m\x1b[38;5;248m · spent 1h02m · $2.47\x1b[0m\n"
    )
    assert stderr_text == ""


GREY_TIME = "\x1b[38;5;248m2026-08-31T12:0{minute}:{second}+02:00  \x1b[0m"


def build_colored_journal_line(time: str, line: str) -> str:
    """Return a show-journal line of a terminal: the grey time column, then the line text."""
    minute, second = time.split(":")
    return GREY_TIME.format(minute=minute, second=second) + line + "\n"


def test_show_journal_colors_each_end_line_with_the_color_of_its_tone(dev_project: Path) -> None:
    write_record(dev_project, TONES_EVENTS, {"checks"})
    stdout_text, stderr_text = render_view_lines(
        show_journal(dev_project, False, False), color=True
    )
    assert stdout_text == (
        build_colored_journal_line("0:00", 'run: tones "issue #9"')
        + build_colored_journal_line("0:01", "\x1b[38;5;248mimplement#1: started\x1b[0m")
        + build_colored_journal_line(
            "0:11",
            "implement#1: \x1b[33mstale → implement\x1b[0m"
            "\x1b[38;5;248m  10s\x1b[0m\x1b[38;5;248m  $0.10\x1b[0m",
        )
        + build_colored_journal_line("0:11", "\x1b[38;5;248mimplement#2: started\x1b[0m")
        + build_colored_journal_line(
            "0:21",
            "implement#2: \x1b[31mblocked → implement\x1b[0m"
            "\x1b[38;5;248m  10s\x1b[0m\x1b[38;5;248m  $0.10\x1b[0m",
        )
        + build_colored_journal_line("0:21", "\x1b[38;5;248mimplement#3: started\x1b[0m")
        + build_colored_journal_line(
            "0:31",
            "implement#3: \x1b[37mskip → implement\x1b[0m"
            "\x1b[38;5;248m  10s\x1b[0m\x1b[38;5;248m  $0.10\x1b[0m",
        )
        + build_colored_journal_line("0:31", "\x1b[38;5;248mimplement#4: started\x1b[0m")
        + build_colored_journal_line(
            "0:41",
            "implement#4: \x1b[32mdone → checks\x1b[0m"
            "\x1b[38;5;248m  10s\x1b[0m\x1b[38;5;248m  $0.10\x1b[0m",
        )
        + build_colored_journal_line("0:41", "\x1b[38;5;248mchecks#1: started\x1b[0m")
        + build_colored_journal_line("0:41", "\x1b[38;5;248mchecks/lint#1: started\x1b[0m")
        + build_colored_journal_line("0:41", "\x1b[38;5;248mchecks/review#1: started\x1b[0m")
        + build_colored_journal_line(
            "0:43", "checks/lint#1: \x1b[32mpass\x1b[0m\x1b[38;5;248m  2s\x1b[0m"
        )
        + build_colored_journal_line(
            "0:51",
            "checks/review#1: \x1b[33mstale\x1b[0m"
            "\x1b[38;5;248m  10s\x1b[0m\x1b[38;5;248m  $0.20\x1b[0m",
        )
        + build_colored_journal_line(
            "0:51", "checks#1: \x1b[31mfail → fix\x1b[0m\x1b[38;5;248m  10s\x1b[0m"
        )
        + build_colored_journal_line("0:51", "\x1b[38;5;248mfix#1: started\x1b[0m")
        + build_colored_journal_line(
            "0:52", "fix#1: \x1b[32mpass → END\x1b[0m\x1b[38;5;248m  1s\x1b[0m"
        )
        + build_colored_journal_line(
            "0:52", "\x1b[32mEND\x1b[0m\x1b[38;5;248m · spent 51s · $0.60\x1b[0m"
        )
    )
    assert stderr_text == ""


@pytest.mark.parametrize(
    ("event", "expected_tone"),
    [
        pytest.param(
            {"event": "end", "outcome": "stale", "tone": "attention"}, "attention", id="end"
        ),
        pytest.param(
            {"event": "resume", "decision": "accept", "tone": "success"}, "success", id="resume"
        ),
        pytest.param({"event": "end", "outcome": "stale"}, "neutral", id="end-without-tone"),
        pytest.param(
            {"event": "resume", "decision": "reject"}, "neutral", id="resume-without-tone"
        ),
    ],
)
def test_read_tone_returns_the_tone_of_an_event_and_neutral_for_an_event_without_tone(
    event: dict[str, Any], expected_tone: str
) -> None:
    assert read_tone(event) == expected_tone


def test_show_journal_colors_an_end_line_and_a_decision_line_without_tone_in_white(
    dev_project: Path,
) -> None:
    events = [
        {key: value for key, value in event.items() if key != "tone"} for event in GATED_EVENTS
    ]
    write_record(dev_project, events, set())
    stdout_text, stderr_text = render_view_lines(
        show_journal(dev_project, False, False), color=True
    )
    assert stdout_text == (
        build_colored_journal_line("0:00", 'run: gated "issue #9"')
        + build_colored_journal_line("0:01", "\x1b[38;5;248mcheck#1: started\x1b[0m")
        + build_colored_journal_line(
            "0:02", "check#1: \x1b[37mpass → approve\x1b[0m\x1b[38;5;248m  1s\x1b[0m"
        )
        + build_colored_journal_line(
            "0:02",
            "\x1b[1;33mparked at approve: Ship it?\x1b[0m\x1b[1;38;5;248m · spent 1s\x1b[0m",
        )
        + build_colored_journal_line("1:02", "\x1b[37mapprove: reject\x1b[0m")
        + build_colored_journal_line("1:02", "\x1b[38;5;248mcheck#2: started\x1b[0m")
        + build_colored_journal_line(
            "1:03", "check#2: \x1b[37mpass → approve\x1b[0m\x1b[38;5;248m  1s\x1b[0m"
        )
        + build_colored_journal_line(
            "1:03",
            "\x1b[1;33mparked at approve: Ship it?\x1b[0m\x1b[1;38;5;248m · spent 2s\x1b[0m",
        )
        + build_colored_journal_line("2:03", "\x1b[37mapprove: accept\x1b[0m")
        + build_colored_journal_line("2:03", "\x1b[32mEND\x1b[0m\x1b[38;5;248m · spent 2s\x1b[0m")
    )
    assert stderr_text == ""


def test_show_node_colors_the_outcome_section_and_each_fanned_out_line_with_the_color_of_its_tone(
    dev_project: Path,
) -> None:
    write_record(dev_project, TONES_EVENTS, {"checks"})
    stdout_text, stderr_text = render_view_lines(
        show_node(dev_project, "checks#1", False), color=True
    )
    assert stdout_text == (
        "\x1b[1mchecks#1\x1b[0m\n"
        "\x1b[38;5;248mstarted  2026-08-31T12:00:41+02:00\x1b[0m\n"
        "\x1b[38;5;248mended    2026-08-31T12:00:51+02:00  10s\x1b[0m\n"
        "\x1b[38;5;248mcost     $0.20  spent $0.60\x1b[0m\n"
        "\n"
        "\x1b[38;5;248m── input ──\x1b[0m\n"
        "issue #9\n"
        "\n"
        "\x1b[38;5;248m── stdout ──\x1b[0m\n"
        "\x1b[38;5;248m(none: map node)\x1b[0m\n"
        "\n"
        "\x1b[38;5;248m── stderr ──\x1b[0m\n"
        "\x1b[38;5;248m(none: map node)\x1b[0m\n"
        "\n"
        "\x1b[38;5;248m── outcome ──\x1b[0m\n"
        "\x1b[31mfail → fix\x1b[0m\n"
        "  lint: \x1b[32mpass\x1b[0m\n"
        "    lint#1  \x1b[32mpass\x1b[0m\x1b[38;5;248m  2s\x1b[0m\n"
        "  review: \x1b[33mstale\x1b[0m\n"
        "    review#1  \x1b[33mstale\x1b[0m\x1b[38;5;248m  10s\x1b[0m\n"
        "\n"
        "\x1b[38;5;248m── handoff ──\x1b[0m\n"
        "\x1b[38;5;248m(none)\x1b[0m\n"
        "\n"
    )
    assert stderr_text == ""


@pytest.mark.parametrize(
    ("events", "expected_output"),
    [
        pytest.param(
            RESUMED_EVENTS,
            """2026-08-31T12:00:00+02:00  run: observed "issue #5"
2026-08-31T12:00:01+02:00  plan#1: started
2026-08-31T12:00:31+02:00  plan#1: done → checks  30s  $0.42
2026-08-31T12:00:31+02:00  checks#1: started
2026-08-31T12:00:31+02:00  checks/lint#1: started
2026-08-31T12:00:31+02:00  checks/test#1: started
2026-08-31T12:00:33+02:00  checks/lint#1: pass  2s
2026-08-31T12:01:31+02:00  checks/test#1: failure: node 'test': agent reported an error  1m00s
2026-08-31T12:01:31+02:00  checks#1: fail → plan  1m00s
2026-08-31T12:01:31+02:00  plan#2: started  resumed plan#1
2026-08-31T12:01:40+02:00  plan#2: done → checks  9s  $0.10
2026-08-31T12:01:40+02:00  plan: budget.cost → ship
2026-08-31T12:01:40+02:00  parked at ship: Ship it? · spent 1m39s · $1.02
""",
            id="resumed",
        ),
        pytest.param(
            UNMATCHED_SESSION_EVENTS,
            """2026-08-31T12:00:00+02:00  run: observed "issue #5"
2026-08-31T12:00:01+02:00  plan#1: started
2026-08-31T12:00:31+02:00  plan#1: done → checks  30s  $0.42
2026-08-31T12:00:31+02:00  checks#1: started
2026-08-31T12:00:31+02:00  checks/lint#1: started
2026-08-31T12:00:31+02:00  checks/test#1: started
2026-08-31T12:00:33+02:00  checks/lint#1: pass  2s
2026-08-31T12:01:31+02:00  checks/test#1: failure: node 'test': agent reported an error  1m00s
2026-08-31T12:01:31+02:00  checks#1: fail → plan  1m00s
2026-08-31T12:01:31+02:00  plan#2: started  resumed lost-1
2026-08-31T12:01:40+02:00  plan#2: done → checks  9s  $0.10
2026-08-31T12:01:40+02:00  plan: budget.cost → ship
2026-08-31T12:01:40+02:00  parked at ship: Ship it? · spent 1m39s · $1.02
""",
            id="unmatched-session",
        ),
    ],
)
def test_a_resumed_node_run_names_its_predecessor_on_its_start_line(
    dev_project: Path, events: list[dict[str, Any]], expected_output: str
) -> None:
    write_record(dev_project, events, {"checks"})
    stdout_text, stderr_text = render_view_lines(show_journal(dev_project, False, False))
    assert stdout_text == expected_output
    assert stderr_text == ""


def test_a_fallback_prints_its_line_between_the_start_and_the_end(dev_project: Path) -> None:
    write_record(dev_project, FALLBACK_EVENTS, {"checks"})
    stdout_text, stderr_text = render_view_lines(
        show_journal(dev_project, False, False), color=True
    )
    assert stdout_text == (
        '\x1b[38;5;248m2026-08-31T12:00:00+02:00  \x1b[0mrun: observed "issue #5"\n'
        "\x1b[38;5;248m2026-08-31T12:00:01+02:00  \x1b[0m\x1b[38;5;248mplan#1: started\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T12:00:31+02:00  \x1b[0m"
        "plan#1: \x1b[37mdone → checks\x1b[0m\x1b[38;5;248m  30s\x1b[0m\x1b[38;5;248m  $0.42\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T12:00:31+02:00  \x1b[0m\x1b[38;5;248mchecks#1: started\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T12:00:31+02:00  \x1b[0m"
        "\x1b[38;5;248mchecks/lint#1: started\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T12:00:31+02:00  \x1b[0m"
        "\x1b[38;5;248mchecks/test#1: started\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T12:00:33+02:00  \x1b[0m"
        "checks/lint#1: \x1b[32mpass\x1b[0m\x1b[38;5;248m  2s\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T12:01:31+02:00  \x1b[0m"
        "checks/test#1: \x1b[31mfailure: node 'test': agent reported an error\x1b[0m"
        "\x1b[38;5;248m  1m00s\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T12:01:31+02:00  \x1b[0m"
        "checks#1: \x1b[31mfail → plan\x1b[0m\x1b[38;5;248m  1m00s\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T12:01:31+02:00  \x1b[0m"
        "\x1b[38;5;248mplan#2: started  resumed plan#1\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T12:01:35+02:00  \x1b[0m"
        "\x1b[33mplan#2: FALLBACK → fresh spawn\x1b[0m\x1b[38;5;248m  boom\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T12:01:40+02:00  \x1b[0m"
        "plan#2: \x1b[37mdone → checks\x1b[0m\x1b[38;5;248m  9s\x1b[0m\x1b[38;5;248m  $0.10\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T12:01:40+02:00  \x1b[0m\x1b[33mplan: budget.cost → ship\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T12:01:40+02:00  \x1b[0m"
        "\x1b[1;33mparked at ship: Ship it?\x1b[0m\x1b[1;38;5;248m · spent 1m39s · $1.02\x1b[0m\n"
    )
    assert stderr_text == ""


FALLBACK_WITH_NODES_LINES = """[plan#2] Resuming.
[plan#2 stderr] resumed warn
[workgraph#] 2026-08-31T12:01:35+02:00  plan#2: FALLBACK → fresh spawn  boom
[plan#2] Starting over.
[workgraph#] 2026-08-31T12:01:40+02:00  plan#2: done → checks  9s  $0.10
"""
# The --with-nodes lines up to the start of plan#2, which resumed the session of plan#1.
PLAN_2_RESUMED_START_WITH_NODES_OUTPUT = (
    """[workgraph#] 2026-08-31T12:00:00+02:00  run: observed "issue #5"
[workgraph#] 2026-08-31T12:00:01+02:00  plan#1: started
"""
    + "".join(f"[plan#1] {line}\n" for line in PLAN_TRANSCRIPT.splitlines())
    + """[workgraph#] 2026-08-31T12:00:31+02:00  plan#1: done → checks  30s  $0.42
[workgraph#] 2026-08-31T12:00:31+02:00  checks#1: started
[workgraph#] 2026-08-31T12:00:31+02:00  checks/lint#1: started
[workgraph#] 2026-08-31T12:00:31+02:00  checks/test#1: started
[workgraph#] 2026-08-31T12:00:33+02:00  checks/lint#1: pass  2s
[workgraph#] 2026-08-31T12:01:31+02:00  checks/test#1: failure: node 'test': agent reported an error  1m00s
[workgraph#] 2026-08-31T12:01:31+02:00  checks#1: fail → plan  1m00s
[workgraph#] 2026-08-31T12:01:31+02:00  plan#2: started  resumed plan#1
"""
)
# The --with-nodes lines of plan#2 after its start, when it fell back and then made an outcome request.
FELL_BACK_AND_REQUESTED_OUTCOME_WITH_NODES_LINES = (
    """[plan#2] Resuming.
[plan#2 stderr] resumed warn
[workgraph#] 2026-08-31T12:01:35+02:00  plan#2: FALLBACK → fresh spawn  boom
[plan#2] Starting over.
[plan#2 stderr] fresh spawn warn
"""
    "[workgraph#] 2026-08-31T12:01:38+02:00  plan#2: OUTCOME REQUEST → same session"
    "  node 'plan': agent reported no outcome from ['done']\n"
    """[plan#2] Reporting.
[plan#2 stderr] outcome request warn
[workgraph#] 2026-08-31T12:01:40+02:00  plan#2: done → checks  9s  $0.10
"""
)


def test_with_nodes_prints_both_spawns_output_around_the_fallback_marker(
    dev_project: Path,
) -> None:
    write_record(dev_project, FALLBACK_EVENTS, {"checks"}, RESUMED_SPAWN_OUTPUT)
    stdout_text, stderr_text = render_view_lines(show_journal(dev_project, True, False))
    assert stdout_text == (
        PLAN_2_RESUMED_START_WITH_NODES_OUTPUT
        + FALLBACK_WITH_NODES_LINES
        + """[workgraph#] 2026-08-31T12:01:40+02:00  plan: budget.cost → ship
[workgraph#] 2026-08-31T12:01:40+02:00  parked at ship: Ship it? · spent 1m39s · $1.02
"""
    )
    assert stderr_text == ""


def test_an_outcome_request_prints_its_line_between_the_start_and_the_end(
    dev_project: Path,
) -> None:
    write_record(dev_project, OUTCOME_REQUEST_EVENTS, {"checks"}, OUTCOME_REQUEST_SPAWN_OUTPUT)
    stdout_text, stderr_text = render_view_lines(
        show_journal(dev_project, False, False), color=True
    )
    assert stdout_text == (
        '\x1b[38;5;248m2026-08-31T12:00:00+02:00  \x1b[0mrun: observed "issue #5"\n'
        "\x1b[38;5;248m2026-08-31T12:00:01+02:00  \x1b[0m\x1b[38;5;248mplan#1: started\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T12:00:20+02:00  \x1b[0m"
        "\x1b[33mplan#1: OUTCOME REQUEST → same session\x1b[0m"
        "\x1b[38;5;248m  node 'plan': agent reported no outcome from ['done']\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T12:00:31+02:00  \x1b[0m"
        "plan#1: \x1b[37mdone → checks\x1b[0m\x1b[38;5;248m  30s\x1b[0m\x1b[38;5;248m  $0.42\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T12:00:31+02:00  \x1b[0m\x1b[38;5;248mchecks#1: started\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T12:00:31+02:00  \x1b[0m"
        "\x1b[38;5;248mchecks/lint#1: started\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T12:00:31+02:00  \x1b[0m"
        "\x1b[38;5;248mchecks/test#1: started\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T12:00:33+02:00  \x1b[0m"
        "checks/lint#1: \x1b[32mpass\x1b[0m\x1b[38;5;248m  2s\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T12:01:31+02:00  \x1b[0m"
        "checks/test#1: \x1b[31mfailure: node 'test': agent reported an error\x1b[0m"
        "\x1b[38;5;248m  1m00s\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T12:01:31+02:00  \x1b[0m"
        "checks#1: \x1b[31mfail → plan\x1b[0m\x1b[38;5;248m  1m00s\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T12:01:31+02:00  \x1b[0m"
        "\x1b[38;5;248mplan#2: started  resumed plan#1\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T12:01:40+02:00  \x1b[0m"
        "plan#2: \x1b[37mdone → checks\x1b[0m\x1b[38;5;248m  9s\x1b[0m\x1b[38;5;248m  $0.10\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T12:01:40+02:00  \x1b[0m\x1b[33mplan: budget.cost → ship\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T12:01:40+02:00  \x1b[0m"
        "\x1b[1;33mparked at ship: Ship it?\x1b[0m\x1b[1;38;5;248m · spent 1m39s · $1.02\x1b[0m\n"
    )
    assert stderr_text == ""


def test_with_nodes_prints_the_output_of_both_spawns_around_the_outcome_request_line(
    dev_project: Path,
) -> None:
    write_record(dev_project, OUTCOME_REQUEST_EVENTS, {"checks"}, OUTCOME_REQUEST_SPAWN_OUTPUT)
    stdout_text, stderr_text = render_view_lines(show_journal(dev_project, True, True))
    assert stdout_text == (
        """[workgraph#] 2026-08-31T12:00:00+02:00  run: observed "issue #5"
[workgraph#] 2026-08-31T12:00:01+02:00  plan#1: started
[plan#1] """
        + OUTCOME_REQUEST_SPAWN_OUTPUT["plan#1.no-outcome.stdout"]
        + "[plan#1 stderr] first spawn warn\n"
        + "[workgraph#] 2026-08-31T12:00:20+02:00  plan#1: OUTCOME REQUEST → same session"
        + "  node 'plan': agent reported no outcome from ['done']\n"
        + "[plan#1] "
        + OUTCOME_REQUEST_SPAWN_OUTPUT["plan#1.stdout"]
        + """[workgraph#] 2026-08-31T12:00:31+02:00  plan#1: done → checks  30s  $0.42
[workgraph#] 2026-08-31T12:00:31+02:00  checks#1: started
[workgraph#] 2026-08-31T12:00:31+02:00  checks/lint#1: started
[workgraph#] 2026-08-31T12:00:31+02:00  checks/test#1: started
[workgraph#] 2026-08-31T12:00:33+02:00  checks/lint#1: pass  2s
[workgraph#] 2026-08-31T12:01:31+02:00  checks/test#1: failure: node 'test': agent reported an error  1m00s
[workgraph#] 2026-08-31T12:01:31+02:00  checks#1: fail → plan  1m00s
[workgraph#] 2026-08-31T12:01:31+02:00  plan#2: started  resumed plan#1
[workgraph#] 2026-08-31T12:01:40+02:00  plan#2: done → checks  9s  $0.10
[workgraph#] 2026-08-31T12:01:40+02:00  plan: budget.cost → ship
[workgraph#] 2026-08-31T12:01:40+02:00  parked at ship: Ship it? · spent 1m39s · $1.02
"""
    )
    assert stderr_text == ""


def test_with_nodes_prints_the_output_of_the_three_spawns_around_both_marker_lines(
    dev_project: Path,
) -> None:
    write_record(
        dev_project,
        PLAN_2_FELL_BACK_AND_REQUESTED_OUTCOME_EVENTS,
        {"checks"},
        FELL_BACK_AND_REQUESTED_OUTCOME_SPAWN_OUTPUT,
    )
    stdout_text, stderr_text = render_view_lines(show_journal(dev_project, True, False))
    assert stdout_text == (
        PLAN_2_RESUMED_START_WITH_NODES_OUTPUT
        + FELL_BACK_AND_REQUESTED_OUTCOME_WITH_NODES_LINES
        + """[workgraph#] 2026-08-31T12:01:40+02:00  checks#2: started
[workgraph#] 2026-08-31T12:01:40+02:00  checks/lint#2: started
[workgraph#] 2026-08-31T12:01:40+02:00  checks/test#2: started
[workgraph#] 2026-08-31T12:01:41+02:00  checks/lint#2: pass  1s
[workgraph#] 2026-08-31T13:01:40+02:00  checks/test#2: pass  1h00m  $0.75
[workgraph#] 2026-08-31T13:01:40+02:00  checks#2: pass → END  1h00m
[workgraph#] 2026-08-31T13:01:40+02:00  END · spent 1h01m · $1.77
"""
    )
    assert stderr_text == ""


START_HEAD = "a" * 40
END_HEAD = "b" * 40
COMMITTING_CHECK_EVENTS = [
    build_event("run", 0, workflow="loop", input="issue #5", start="check"),
    build_start_event("check#1", 1, kind="command", head=START_HEAD),
    build_end_event(
        "check#1",
        3,
        outcome="pass",
        tone="success",
        target="END",
        cost=0,
        spent_time=2,
        spent_cost=0,
        head=END_HEAD,
    ),
    build_event("stop", 3, reason="end", node="check", spent_time=2, spent_cost=0),
]


@pytest.mark.parametrize(
    ("start_fields", "end_fields", "expected_output"),
    [
        (
            {"head": START_HEAD},
            {"outcome": "done", "tone": "neutral", "target": "checks", "head": END_HEAD},
            """2026-08-31T12:00:00+02:00  run: observed "issue #5"
2026-08-31T12:00:01+02:00  plan#1: started
2026-08-31T12:00:31+02:00  plan#1: done → checks  30s  $0.42  aaaaaaa..bbbbbbb
2026-08-31T12:00:31+02:00  failure at plan · spent 30s · $0.42
""",
        ),
        (
            {"head": START_HEAD},
            {"failure": "node 'plan': agent reported an error", "head": END_HEAD},
            """2026-08-31T12:00:00+02:00  run: observed "issue #5"
2026-08-31T12:00:01+02:00  plan#1: started
2026-08-31T12:00:31+02:00  plan#1: failure: node 'plan': agent reported an error  30s  aaaaaaa..bbbbbbb
2026-08-31T12:00:31+02:00  failure at plan · spent 30s · $0.42
""",
        ),
        (
            {"head": START_HEAD},
            {"outcome": "done", "tone": "neutral", "target": "checks", "head": START_HEAD},
            """2026-08-31T12:00:00+02:00  run: observed "issue #5"
2026-08-31T12:00:01+02:00  plan#1: started
2026-08-31T12:00:31+02:00  plan#1: done → checks  30s  $0.42
2026-08-31T12:00:31+02:00  failure at plan · spent 30s · $0.42
""",
        ),
        (
            {},
            {"outcome": "done", "tone": "neutral", "target": "checks", "head": END_HEAD},
            """2026-08-31T12:00:00+02:00  run: observed "issue #5"
2026-08-31T12:00:01+02:00  plan#1: started
2026-08-31T12:00:31+02:00  plan#1: done → checks  30s  $0.42
2026-08-31T12:00:31+02:00  failure at plan · spent 30s · $0.42
""",
        ),
        (
            {"head": START_HEAD},
            {"outcome": "done", "tone": "neutral", "target": "checks"},
            """2026-08-31T12:00:00+02:00  run: observed "issue #5"
2026-08-31T12:00:01+02:00  plan#1: started
2026-08-31T12:00:31+02:00  plan#1: done → checks  30s  $0.42
2026-08-31T12:00:31+02:00  failure at plan · spent 30s · $0.42
""",
        ),
    ],
    ids=["committed", "failure", "equal heads", "no start head", "no end head"],
)
def test_an_end_row_shows_the_head_range_when_the_heads_differ(
    dev_project: Path,
    start_fields: dict[str, Any],
    end_fields: dict[str, str],
    expected_output: str,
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
    stdout_text, stderr_text = render_view_lines(show_journal(dev_project, False, False))
    assert stdout_text == expected_output
    assert stderr_text == ""


def test_an_end_line_ends_with_each_changed_value_after_the_duration_the_cost_and_the_head_range(
    dev_project: Path,
) -> None:
    write_record(
        dev_project,
        [
            ENDED_EVENTS[0],
            build_start_event("plan#1", 1, kind="agent", harness="claude", head="a" * 40),
            build_end_event(
                "plan#1",
                31,
                outcome="done",
                tone="neutral",
                target="checks",
                cost=0.42,
                spent_time=30,
                spent_cost=0.42,
                head="b" * 40,
                changed_values={"test.visits": 0, "rounds": 2.5},
            ),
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
    stdout_text, stderr_text = render_view_lines(show_journal(dev_project, False, False))
    assert stdout_text == (
        '2026-08-31T12:00:00+02:00  run: observed "issue #5"\n'
        "2026-08-31T12:00:01+02:00  plan#1: started\n"
        "2026-08-31T12:00:31+02:00  plan#1: done → checks  30s  $0.42  aaaaaaa..bbbbbbb"
        "  test.visits=0  rounds=2.5\n"
        "2026-08-31T12:00:31+02:00  failure at plan · spent 30s · $0.42\n"
    )
    assert stderr_text == ""


def test_the_outcome_section_of_show_node_ends_with_each_changed_value(dev_project: Path) -> None:
    write_record(
        dev_project,
        [
            ENDED_EVENTS[0],
            build_start_event("plan#1", 1, kind="agent", harness="claude"),
            build_end_event(
                "plan#1",
                31,
                outcome="fail",
                tone="neutral",
                target="implement",
                cost=0.42,
                changed_values={"max_rounds": 2.0},
            ),
        ],
        {"checks"},
    )
    stdout_text, stderr_text = render_view_lines(show_node(dev_project, "plan#1", False))
    assert read_section(stdout_text, "outcome") == "fail → implement  max_rounds=2\n"
    assert stderr_text == ""


def test_a_command_node_run_that_commits_shows_its_head_range(project: Path) -> None:
    write_record(project, COMMITTING_CHECK_EVENTS, set())
    stdout_text, stderr_text = render_view_lines(show_journal(project, False, False))
    assert stdout_text == (
        '2026-08-31T12:00:00+02:00  run: loop "issue #5"\n'
        "2026-08-31T12:00:01+02:00  check#1: started\n"
        "2026-08-31T12:00:03+02:00  check#1: pass → END  2s  aaaaaaa..bbbbbbb\n"
        "2026-08-31T12:00:03+02:00  END · spent 2s\n"
    )
    assert stderr_text == ""


def test_with_nodes_prints_a_skipped_mount_as_a_workgraph_line(project: Path) -> None:
    run_event, *later_events = COMMITTING_CHECK_EVENTS
    write_record(
        project,
        [run_event, build_event("mount_skipped", 0, mount="tree", source="@tree"), *later_events],
        set(),
    )
    stdout_text, stderr_text = render_view_lines(show_journal(project, True, False))
    assert stdout_text == (
        '[workgraph#] 2026-08-31T12:00:00+02:00  run: loop "issue #5"\n'
        "[workgraph#] 2026-08-31T12:00:00+02:00  mount 'tree' skipped: @tree is missing\n"
        "[workgraph#] 2026-08-31T12:00:01+02:00  check#1: started\n"
        "[workgraph#] 2026-08-31T12:00:03+02:00  check#1: pass → END  2s  aaaaaaa..bbbbbbb\n"
        "[workgraph#] 2026-08-31T12:00:03+02:00  END · spent 2s\n"
    )
    assert stderr_text == ""


def test_the_head_range_is_grey_on_a_terminal(project: Path) -> None:
    write_record(project, COMMITTING_CHECK_EVENTS, set())
    stdout_text, stderr_text = render_view_lines(show_journal(project, False, False), color=True)
    assert stdout_text == (
        '\x1b[38;5;248m2026-08-31T12:00:00+02:00  \x1b[0mrun: loop "issue #5"\n'
        "\x1b[38;5;248m2026-08-31T12:00:01+02:00  \x1b[0m\x1b[38;5;248mcheck#1: started\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T12:00:03+02:00  \x1b[0m"
        "check#1: \x1b[32mpass → END\x1b[0m\x1b[38;5;248m  2s\x1b[0m"
        "\x1b[38;5;248m  aaaaaaa..bbbbbbb\x1b[0m\n"
        "\x1b[38;5;248m2026-08-31T12:00:03+02:00  \x1b[0m"
        "\x1b[32mEND\x1b[0m\x1b[38;5;248m · spent 2s\x1b[0m\n"
    )
    assert stderr_text == ""


def test_with_nodes_renders_the_transcript_of_the_recorded_harness_whatever_the_workflow_file_sets(
    project: Path,
) -> None:
    write_workflow(project, "observed", {"nodes.plan.harness": "codex"})
    write_record_with_plan_harness(project, "claude", PLAN_STDOUT)
    stdout_text, stderr_text = render_view_lines(show_journal(project, True, False))
    prefixed_lines = [
        line.partition("[plan#1] ")[2] for line in stdout_text.splitlines() if "[plan#1] " in line
    ]
    assert prefixed_lines == PLAN_TRANSCRIPT.splitlines()
    assert stderr_text == ""


def test_show_journal_refuses_a_run_record_of_an_older_format(dev_project: Path) -> None:
    run_record = write_record(dev_project, PARKED_EVENTS[:1], {"checks"})
    run_event_without_start = {
        field_name: field_value
        for field_name, field_value in PARKED_EVENTS[0].items()
        if field_name != "start"
    }
    (run_record / "journal.jsonl").write_text(json.dumps(run_event_without_start) + "\n")
    with pytest.raises(RecordError) as error:
        show_journal(dev_project, False, False)
    assert str(error.value) == f"the run record in {dev_project} predates the current format"


def test_show_journal_refuses_a_run_record_whose_journal_holds_an_end_event_with_an_escalation(
    dev_project: Path,
) -> None:
    write_record(dev_project, FAN_ESCALATION_EVENTS, {"checks"})
    with pytest.raises(RecordError) as error:
        show_journal(dev_project, False, False)
    assert str(error.value) == f"the run record in {dev_project} predates the current format"


def test_show_journal_follow_ends_at_an_interrupted_stop(
    dev_project: Path, queue_actions: Callable[..., None], hold_run_lock: RunLockHolder
) -> None:
    write_record(dev_project, IN_PROGRESS_EVENTS, {"checks"})
    hold_run_lock(dev_project)
    queue_actions(lambda: append_events(dev_project, INTERRUPTED_STOP_EVENT))
    stdout_text, stderr_text = render_view_lines(follow_journal(dev_project, False, False, False))
    assert stdout_text == (
        IN_PROGRESS_JOURNAL_OUTPUT
        + "2026-08-31T12:02:40+02:00  interrupted at checks · spent 2m39s · $1.50\n"
    )
    assert stderr_text == ""


def test_a_stopped_run_prints_the_same_output_as_without_follow(
    dev_project: Path, queue_actions: Callable[..., None]
) -> None:
    write_record(dev_project, PARKED_EVENTS, {"checks"})
    assert render_view_lines(follow_journal(dev_project, False, False, False)) == (
        "".join(JOURNAL_ENDED_OUTPUT.splitlines(keepends=True)[:13]),
        "",
    )


def test_show_journal_follow_waits_for_the_journal_of_a_starting_run(
    dev_project: Path, queue_actions: Callable[..., None]
) -> None:
    queue_actions(lambda: write_record(dev_project, ENDED_EVENTS, {"checks"}))
    assert render_view_lines(follow_journal(dev_project, False, False, False)) == (
        JOURNAL_ENDED_OUTPUT,
        "",
    )


def test_the_follow_of_a_run_that_resumes_while_the_follow_starts_reaches_the_stop_line(
    dev_project: Path,
    monkeypatch: pytest.MonkeyPatch,
    queue_actions: Callable[..., None],
    hold_run_lock: RunLockHolder,
) -> None:
    write_record(dev_project, PARKED_EVENTS, {"checks"})
    (dev_project / LOCK_FILE).touch()
    real_flock = fcntl.flock
    first_call_done = False

    def lock_then_resume_the_run(lock_file: Any, operation: int) -> None:
        """Lock as flock does; after the first call, release that lock and resume the run."""
        nonlocal first_call_done
        real_flock(lock_file, operation)
        if not first_call_done:
            first_call_done = True
            real_flock(lock_file, fcntl.LOCK_UN)
            hold_run_lock(dev_project)
            append_events(dev_project, ENDED_EVENTS[13])

    monkeypatch.setattr(fcntl, "flock", lock_then_resume_the_run)
    queue_actions(lambda: append_events(dev_project, *ENDED_EVENTS[14:]))
    assert render_view_lines(follow_journal(dev_project, False, False, False)) == (
        JOURNAL_ENDED_OUTPUT,
        "",
    )


def test_until_end_follows_through_an_interruption(
    dev_project: Path, queue_actions: Callable[..., None], hold_run_lock: RunLockHolder
) -> None:
    write_record(dev_project, ENDED_EVENTS[:-2], {"checks"})
    queue_actions(
        hold_run_lock(dev_project),
        lambda: append_events(dev_project, *INTERRUPTED_PR_RESUMED_EVENTS),
    )
    stdout_text, stderr_text = render_view_lines(follow_journal(dev_project, False, False, True))
    assert stdout_text == (
        "".join(JOURNAL_ENDED_OUTPUT.splitlines(keepends=True)[:-2])
        + """2026-08-31T13:07:00+02:00  resumed
2026-08-31T13:07:00+02:00  pr#2: started
2026-08-31T13:07:10+02:00  pr#2: done → END  10s  $0.20
2026-08-31T13:07:10+02:00  END · spent 1h02m · $2.47
"""
    )
    assert stderr_text == ""


def test_show_journal_follow_on_a_run_that_exits_without_a_stop_is_an_error(
    dev_project: Path, queue_actions: Callable[..., None], hold_run_lock: RunLockHolder
) -> None:
    write_record(dev_project, PLAN_2_ENDED_EVENTS, {"checks"})
    queue_actions(lambda: append_events(dev_project, PARKED_EVENTS[11]), hold_run_lock(dev_project))
    followed_lines: list[Text | str] = []
    with pytest.raises(RecordError) as error:
        followed_lines.extend(follow_journal(dev_project, False, False, False))
    assert str(error.value) == "the run stopped without a stop event"
    assert render_view_lines(followed_lines) == (
        "".join(JOURNAL_ENDED_OUTPUT.splitlines(keepends=True)[:12]),
        "",
    )


AT_CHECKS_2_WITH_NODES_OUTPUT = "".join(
    [
        *(f"[workgraph#] {line}" for line in AT_CHECKS_2_JOURNAL_LINES[:2]),
        *(f"[plan#1] {line}\n" for line in PLAN_TRANSCRIPT.splitlines()),
        *(f"[workgraph#] {line}" for line in AT_CHECKS_2_JOURNAL_LINES[2:]),
    ]
)


@pytest.mark.parametrize(
    "change_state",
    [
        pytest.param(write_another_run_record, id="state-names-another-run-record"),
        pytest.param(remove_state, id="state-missing"),
    ],
)
def test_a_journal_follow_of_a_replaced_run_is_an_error(
    dev_project: Path,
    queue_actions: Callable[..., None],
    hold_run_lock: RunLockHolder,
    change_state: Callable[[Path], None],
) -> None:
    first_run_record = write_record(dev_project, AT_CHECKS_2_EVENTS, {"checks"})
    first_run_record_entries = read_directory_bytes(first_run_record)
    hold_run_lock(dev_project)
    queue_actions(lambda: change_state(dev_project))
    followed_lines: list[Text | str] = []
    with pytest.raises(RecordError) as error:
        followed_lines.extend(follow_journal(dev_project, False, False, False))
    assert str(error.value) == "the run was replaced"
    assert render_view_lines(followed_lines) == (AT_CHECKS_2_JOURNAL_OUTPUT, "")
    assert read_directory_bytes(first_run_record) == first_run_record_entries


def test_a_journal_follow_of_a_run_that_a_new_run_replaces_while_the_follow_starts_is_an_error(
    dev_project: Path,
    queue_actions: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    hold_run_lock: RunLockHolder,
) -> None:
    first_run_record = write_record(dev_project, AT_CHECKS_2_EVENTS, {"checks"})
    kept_entries = {
        entry_name: entry_bytes
        for entry_name, entry_bytes in read_directory_bytes(first_run_record).items()
        if entry_name not in {"test#2.stdout", "test#2.stderr"}
    }
    hold_run_lock(dev_project)
    replace_run_before_the_open_of_test_2_stdout(dev_project, first_run_record, monkeypatch)
    followed_lines: list[Text | str] = []
    with pytest.raises(RecordError) as error:
        followed_lines.extend(follow_journal(dev_project, True, False, False))
    assert str(error.value) == "the run was replaced"
    assert render_view_lines(followed_lines) == (AT_CHECKS_2_WITH_NODES_OUTPUT, "")
    assert read_directory_bytes(first_run_record) == kept_entries


def test_the_follow_prints_the_journal_of_a_new_run_that_replaces_the_state_while_the_follow_starts(
    dev_project: Path, monkeypatch: pytest.MonkeyPatch, queue_actions: Callable[..., None]
) -> None:
    write_record(dev_project, PARKED_EVENTS, {"checks"})
    write_another_run_record_at_the_first_lock_sample(dev_project, monkeypatch)
    queue_actions(lambda: None)
    assert render_view_lines(follow_journal(dev_project, False, False, False)) == (
        JOURNAL_ENDED_OUTPUT,
        "",
    )


def test_with_nodes_interleaves_the_output_of_the_node_runs_in_progress_by_arrival(
    dev_project: Path, queue_actions: Callable[..., None], hold_run_lock: RunLockHolder
) -> None:
    write_record(dev_project, AT_CHECKS_2_EVENTS, {"checks"})
    hold_run_lock(dev_project)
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
    assert render_view_lines(follow_journal(dev_project, True, False, False)) == (
        AT_CHECKS_2_WITH_NODES_OUTPUT
        + """[checks/lint#2] Checking...
[checks/test#2] Testing.
[checks/lint#2 stderr] warn: [x]
[checks/lint#2] All checks passed!
[checks/lint#2] done
[workgraph#] 2026-08-31T12:01:41+02:00  checks/lint#2: pass  1s
[workgraph#] 2026-08-31T12:01:42+02:00  checks/test#2: pass  2s  $0.75
[workgraph#] 2026-08-31T12:01:42+02:00  checks#2: pass → END  2s
[workgraph#] 2026-08-31T12:01:42+02:00  END · spent 1m41s · $1.77
""",
        "",
    )


FOLLOWED_FALLBACK_WITH_NODES_OUTPUT = (
    PLAN_2_RESUMED_START_WITH_NODES_OUTPUT
    + FALLBACK_WITH_NODES_LINES
    + "[workgraph#] 2026-08-31T12:01:40+02:00  parked at ship: Ship it? · spent 1m39s · $1.02\n"
)


def test_with_nodes_follow_attached_before_a_fallback_prints_both_spawns_output(
    dev_project: Path, queue_actions: Callable[..., None], hold_run_lock: RunLockHolder
) -> None:
    write_record(dev_project, RESUMED_EVENTS_AT_PLAN_2, {"checks"})
    hold_run_lock(dev_project)
    queue_fallback_actions(dev_project, queue_actions)
    assert render_view_lines(follow_journal(dev_project, True, False, False)) == (
        FOLLOWED_FALLBACK_WITH_NODES_OUTPUT,
        "",
    )


def test_with_nodes_follow_prints_an_antigravity_tool_row_one_time_when_its_step_starts(
    dev_project: Path, queue_actions: Callable[..., None], hold_run_lock: RunLockHolder
) -> None:
    write_record(dev_project, ANTIGRAVITY_EVENTS, set(), {"plan#1.stdout": ""})
    hold_run_lock(dev_project)
    queue_actions(
        partial(
            append_antigravity_output,
            dev_project,
            "during the step",
            build_antigravity_command_step(1, "ACTIVE", "ls"),
        ),
        partial(
            append_antigravity_output,
            dev_project,
            "after the step",
            build_antigravity_command_step(1, "DONE", "ls"),
        ),
        lambda: append_events(dev_project, ANTIGRAVITY_STOP_EVENT),
    )
    assert render_view_lines(follow_journal(dev_project, True, False, False)) == (
        '[workgraph#] 2026-08-31T12:00:00+02:00  run: agents "issue #5"\n'
        "[workgraph#] 2026-08-31T12:00:00+02:00  plan#1: started\n"
        "[plan#1] ▸ run_command: ls\n"
        "[plan#1 stderr] during the step\n"
        "[plan#1 stderr] after the step\n"
        "[workgraph#] 2026-08-31T12:00:30+02:00  interrupted at plan · spent 30s\n",
        "",
    )


def test_with_nodes_follow_attached_after_a_fallback_prints_the_same_lines(
    dev_project: Path, queue_actions: Callable[..., None], hold_run_lock: RunLockHolder
) -> None:
    write_record_after_the_fallback(dev_project, hold_run_lock)
    queue_fresh_spawn_actions(dev_project, queue_actions)
    assert render_view_lines(follow_journal(dev_project, True, False, False)) == (
        FOLLOWED_FALLBACK_WITH_NODES_OUTPUT,
        "",
    )


@pytest.mark.parametrize(
    "attached_after_the_request",
    [False, True],
    ids=["attached-before-call-1-ends", "attached-after-the-outcome-request"],
)
def test_with_nodes_follow_prints_the_lines_of_show_journal_around_an_outcome_request(
    dev_project: Path,
    queue_actions: Callable[..., None],
    hold_run_lock: RunLockHolder,
    attached_after_the_request: bool,
) -> None:
    write_record(dev_project, OUTCOME_REQUEST_EVENTS[:2], {"checks"}, {"plan#1.stdout": ""})
    hold_run_lock(dev_project)
    queue_outcome_request_actions(dev_project, queue_actions, attached_after_the_request)
    stop_after_plan_1 = build_event(
        "stop",
        31,
        reason="interrupted",
        node="checks",
        spent_time=30,
        spent_cost=0.4213,
        message="node 'checks': interrupted",
    )
    queue_actions(lambda: append_events(dev_project, stop_after_plan_1))
    assert render_view_lines(follow_journal(dev_project, True, True, False)) == (
        """[workgraph#] 2026-08-31T12:00:00+02:00  run: observed "issue #5"
[workgraph#] 2026-08-31T12:00:01+02:00  plan#1: started
[plan#1] """
        + OUTCOME_REQUEST_SPAWN_OUTPUT["plan#1.no-outcome.stdout"]
        + "[plan#1 stderr] first spawn warn\n"
        + "[workgraph#] 2026-08-31T12:00:20+02:00  plan#1: OUTCOME REQUEST → same session"
        + "  node 'plan': agent reported no outcome from ['done']\n"
        + "[plan#1] "
        + OUTCOME_REQUEST_SPAWN_OUTPUT["plan#1.stdout"]
        + """[plan#1 stderr] outcome request warn
[workgraph#] 2026-08-31T12:00:31+02:00  plan#1: done → checks  30s  $0.42
[workgraph#] 2026-08-31T12:00:31+02:00  interrupted at checks · spent 30s · $0.42
""",
        "",
    )


def test_with_nodes_follow_after_a_fallback_and_an_outcome_request_prints_the_three_spawns_in_order(
    dev_project: Path, queue_actions: Callable[..., None], hold_run_lock: RunLockHolder
) -> None:
    prepare_follow_after_a_fallback_and_an_outcome_request(
        dev_project, queue_actions, hold_run_lock
    )
    assert render_view_lines(follow_journal(dev_project, True, False, False)) == (
        PLAN_2_RESUMED_START_WITH_NODES_OUTPUT
        + FELL_BACK_AND_REQUESTED_OUTCOME_WITH_NODES_LINES
        + "[workgraph#] 2026-08-31T12:01:40+02:00  parked at ship: Ship it? · spent 1m39s · $1.02\n",
        "",
    )


_BRANCH_FIELDS: dict[str, Any] = {"map": "review", "branch": "spec-review"}
# An ended run whose branch of spec-review runs two nodes.
BRANCHED_EVENTS = [
    build_event("run", 0, workflow="branched_review", input="issue #5", start="review"),
    build_start_event("review#1", 0, kind="map"),
    build_start_event("spec-review#1", 0, kind="agent", harness="claude", **_BRANCH_FIELDS),
    build_end_event(
        "spec-review#1",
        1,
        outcome="pass",
        tone="neutral",
        target="validate-spec-review",
        cost=0.0,
        **_BRANCH_FIELDS,
    ),
    build_start_event("validate-spec-review#1", 1, kind="command", **_BRANCH_FIELDS),
    build_end_event(
        "validate-spec-review#1",
        3,
        outcome="pass",
        tone="success",
        target="END",
        cost=0.0,
        **_BRANCH_FIELDS,
    ),
    build_end_event(
        "review#1",
        3,
        outcome="pass",
        tone="success",
        target="END",
        cost=0.0,
        spent_time=3,
        spent_cost=0,
    ),
    build_event("stop", 3, reason="end", node="review", spent_time=3, spent_cost=0),
]


def test_show_journal_names_a_later_node_run_with_its_branch_and_prints_its_target(
    project: Path,
) -> None:
    write_record(project, BRANCHED_EVENTS, {"review"})
    stdout_text, stderr_text = render_view_lines(show_journal(project, False, False))
    assert stdout_text == (
        """2026-08-31T12:00:00+02:00  run: branched_review "issue #5"
2026-08-31T12:00:00+02:00  review#1: started
2026-08-31T12:00:00+02:00  review/spec-review#1: started
2026-08-31T12:00:01+02:00  review/spec-review#1: pass → validate-spec-review  1s  $0.00
2026-08-31T12:00:01+02:00  review/spec-review/validate-spec-review#1: started
2026-08-31T12:00:03+02:00  review/spec-review/validate-spec-review#1: pass → END  2s
2026-08-31T12:00:03+02:00  review#1: pass → END  3s
2026-08-31T12:00:03+02:00  END · spent 3s
"""
    )
    assert stderr_text == ""


def test_with_nodes_names_a_later_node_run_with_its_branch_in_the_origins(project: Path) -> None:
    write_record(
        project,
        BRANCHED_EVENTS,
        {"review"},
        {
            "validate-spec-review#1.stdout": "checked\n",
            "validate-spec-review#1.stderr": "warning\n",
        },
    )
    stdout_text, stderr_text = render_view_lines(show_journal(project, True, False))
    assert stdout_text == (
        """[workgraph#] 2026-08-31T12:00:00+02:00  run: branched_review "issue #5"
[workgraph#] 2026-08-31T12:00:00+02:00  review#1: started
[workgraph#] 2026-08-31T12:00:00+02:00  review/spec-review#1: started
[workgraph#] 2026-08-31T12:00:01+02:00  review/spec-review#1: pass → validate-spec-review  1s  $0.00
[workgraph#] 2026-08-31T12:00:01+02:00  review/spec-review/validate-spec-review#1: started
[review/spec-review/validate-spec-review#1] checked
[review/spec-review/validate-spec-review#1 stderr] warning
[workgraph#] 2026-08-31T12:00:03+02:00  review/spec-review/validate-spec-review#1: pass → END  2s
[workgraph#] 2026-08-31T12:00:03+02:00  review#1: pass → END  3s
[workgraph#] 2026-08-31T12:00:03+02:00  END · spent 3s
"""
    )
    assert stderr_text == ""


@pytest.mark.parametrize(
    ("node_run_identifier", "expected_output"),
    [
        pytest.param(
            "validate-spec-review#1",
            """review/spec-review/validate-spec-review#1
started  2026-08-31T12:00:01+02:00
ended    2026-08-31T12:00:03+02:00  2s
cost     $0.00

── input ──
issue #5

── stdout ──
(empty)

── stderr ──
(empty)

── outcome ──
pass → END

── handoff ──
(none)

""",
            id="later-node",
        ),
        pytest.param(
            "review#1",
            """review#1
started  2026-08-31T12:00:00+02:00
ended    2026-08-31T12:00:03+02:00  3s
cost     $0.00  spent $0.00

── input ──
issue #5

── stdout ──
(none: map node)

── stderr ──
(none: map node)

── outcome ──
pass → END
  spec-review: pass
    spec-review#1  pass → validate-spec-review  1s
    validate-spec-review#1  pass → END  2s

── handoff ──
(none)

""",
            id="map-node",
        ),
    ],
)
def test_show_node_names_a_later_node_run_with_its_branch(
    project: Path, node_run_identifier: str, expected_output: str
) -> None:
    write_record(project, BRANCHED_EVENTS, {"review"})
    stdout_text, stderr_text = render_view_lines(show_node(project, node_run_identifier, False))
    assert stdout_text == expected_output
    assert stderr_text == ""


def build_check_events(
    node_run_name: str, offset_seconds: int, outcome: str, tone: str, target: str
) -> list[dict[str, Any]]:
    """Build the start and the end, one second later, of a node run of validate-spec-review."""
    return [
        build_start_event(node_run_name, offset_seconds, kind="command", **_BRANCH_FIELDS),
        build_end_event(
            node_run_name,
            offset_seconds + 1,
            outcome=outcome,
            tone=tone,
            target=target,
            cost=0,
            **_BRANCH_FIELDS,
        ),
    ]


def build_check_budget_event(
    offset_seconds: int, target: str | None, **fields: Any
) -> dict[str, Any]:
    """Build the budget event of the visit budget of validate-spec-review in its branch."""
    return build_event(
        "budget",
        offset_seconds,
        node="validate-spec-review",
        budget="validate-spec-review.budget.visits",
        target=target,
        **_BRANCH_FIELDS,
        **fields,
    )


def build_budgeted_events(*events: dict[str, Any]) -> list[dict[str, Any]]:
    """Return the journal of a run of budgeted_review that holds the events and ends at END."""
    return [
        build_event("run", 0, workflow="budgeted_review", input="issue #5", start="review"),
        *events,
        build_event("stop", 3, reason="end", node="review", spent_time=3, spent_cost=0),
    ]


def test_show_journal_names_the_budget_that_stopped_a_branch_and_the_node_that_did_not_start(
    project: Path,
) -> None:
    events = build_budgeted_events(
        *build_check_events("validate-spec-review#1", 0, "pass", "success", "END"),
        *build_check_events("validate-spec-review#2", 1, "fail", "failure", "spec-review"),
        build_check_budget_event(2, None),
    )
    write_record(project, events, set())
    stdout_text, stderr_text = render_view_lines(show_journal(project, False, False), color=True)
    time_column = "\x1b[38;5;248m2026-08-31T12:00:0{}+02:00  \x1b[0m"
    check_name = "review/spec-review/validate-spec-review"
    assert stdout_text == (
        f'{time_column.format(0)}run: budgeted_review "issue #5"\n'
        f"{time_column.format(0)}\x1b[38;5;248m{check_name}#1: started\x1b[0m\n"
        f"{time_column.format(1)}{check_name}#1: \x1b[32mpass → END\x1b[0m"
        "\x1b[38;5;248m  1s\x1b[0m\n"
        f"{time_column.format(1)}\x1b[38;5;248m{check_name}#2: started\x1b[0m\n"
        f"{time_column.format(2)}{check_name}#2: \x1b[31mfail → spec-review\x1b[0m"
        "\x1b[38;5;248m  1s\x1b[0m\n"
        f"{time_column.format(2)}\x1b[33m{check_name}: validate-spec-review.budget.visits reached,"
        " spec-review not started\x1b[0m\n"
        f"{time_column.format(3)}\x1b[32mEND\x1b[0m\x1b[38;5;248m · spent 3s\x1b[0m\n"
    )
    assert stderr_text == ""


def test_show_journal_prints_a_budget_transition_of_a_later_node_with_its_branch_and_each_changed_value(
    project: Path,
) -> None:
    events = build_budgeted_events(
        *build_check_events("validate-spec-review#3", 0, "fail", "failure", "spec-review"),
        build_check_budget_event(
            1, "END", changed_values={"validate-spec-review.visits": 0, "budget.cost": 40}
        ),
    )
    write_record(project, events, set())
    stdout_text, stderr_text = render_view_lines(show_journal(project, False, False), color=True)
    time_column = "\x1b[38;5;248m2026-08-31T12:00:0{}+02:00  \x1b[0m"
    check_name = "review/spec-review/validate-spec-review"
    assert stdout_text == (
        f'{time_column.format(0)}run: budgeted_review "issue #5"\n'
        f"{time_column.format(0)}\x1b[38;5;248m{check_name}#3: started\x1b[0m\n"
        f"{time_column.format(1)}{check_name}#3: \x1b[31mfail → spec-review\x1b[0m"
        "\x1b[38;5;248m  1s\x1b[0m\n"
        f"{time_column.format(1)}\x1b[33m{check_name}: validate-spec-review.budget.visits → END\x1b[0m"
        "\x1b[38;5;248m  validate-spec-review.visits=0  budget.cost=40\x1b[0m\n"
        f"{time_column.format(3)}\x1b[32mEND\x1b[0m\x1b[38;5;248m · spent 3s\x1b[0m\n"
    )
    assert stderr_text == ""


def test_show_journal_joins_the_failure_lines_of_a_map_node_run_with_semicolons(
    project: Path,
) -> None:
    failure = (
        "node 'validate-spec-review': validate-spec-review.budget.visits of 3 reached\n"
        "node 'test-review': test-review.budget.visits of 2 reached"
    )
    events = build_budgeted_events(
        build_start_event("review#1", 0, kind="map"),
        build_end_event("review#1", 1, failure=failure, cost=0),
    )
    write_record(project, events, {"review"})
    stdout_text, stderr_text = render_view_lines(show_journal(project, False, False))
    assert stdout_text == (
        '2026-08-31T12:00:00+02:00  run: budgeted_review "issue #5"\n'
        "2026-08-31T12:00:00+02:00  review#1: started\n"
        "2026-08-31T12:00:01+02:00  review#1: failure:"
        " node 'validate-spec-review': validate-spec-review.budget.visits of 3 reached;"
        " node 'test-review': test-review.budget.visits of 2 reached  1s\n"
        "2026-08-31T12:00:03+02:00  END · spent 3s\n"
    )
    assert stderr_text == ""


# review#4 starts a new fan-out, and review#2, review#3, and review#5 go on with a fan-out.
# review#2 runs the check of spec-review.
FIVE_MAP_NODE_RUNS_EVENTS = [
    build_event("run", 0, workflow="budgeted_review", input="issue #9", start="review"),
    build_start_event("review#1", 0, kind="map"),
    build_branch_start_event("spec-review#1", 0),
    build_branch_start_event("test-review#1", 0),
    build_event("resume", 1),
    build_start_event("review#2", 1, kind="map", kept_branches={"test-review": "pass"}),
    build_start_event(
        "validate-spec-review#1", 1, None, kind="command", map="review", branch="spec-review"
    ),
    build_event("resume", 2),
    build_start_event(
        "review#3", 2, kind="map", kept_branches={"spec-review": "pass", "test-review": "pass"}
    ),
    build_start_event("review#4", 3, kind="map"),
    build_branch_start_event("spec-review#2", 3),
    build_branch_start_event("test-review#2", 3),
    build_event("resume", 4),
    build_start_event("review#5", 4, kind="map", kept_branches={"test-review": "pass"}),
]


@pytest.mark.parametrize(
    ("map_node_run_name", "first_node", "expected_map_node_run_name"),
    [
        pytest.param("review#2", "test-review", "review#1", id="kept-once"),
        pytest.param("review#3", "test-review", "review#1", id="kept-twice"),
        pytest.param("review#3", "spec-review", "review#2", id="outcome-of-a-later-node"),
        pytest.param("review#5", "test-review", "review#4", id="outcome-in-a-new-fan-out"),
    ],
)
def test_find_map_node_run_of_kept_outcome_returns_the_map_node_run_that_held_the_last_node_run_of_the_branch(
    project: Path, map_node_run_name: str, first_node: str, expected_map_node_run_name: str
) -> None:
    write_record(project, FIVE_MAP_NODE_RUNS_EVENTS, {"review"})
    record = RunRecord(project)
    assert (
        find_map_node_run_of_kept_outcome(record, map_node_run_name, first_node)
        == expected_map_node_run_name
    )


@pytest.mark.parametrize(
    ("events", "node_run_name", "expected_outcome_section"),
    [
        pytest.param(
            FOUR_REVIEWS_CUT_EVENTS,
            "review#1",
            """interrupted  2m30s
  spec-review: interrupted
    spec-review#1  pass → validate-spec-review  1m40s
    validate-spec-review#1  fail → spec-review  2s
    spec-review#2  interrupted  48s
  standards-review: pass
    standards-review#1  pass → END  2m00s
  overengineering-review: FAILURE
    overengineering-review#1  failure: node 'overengineering-review': agent exited with 1:\
 API Error: 529 Overloaded  2m10s
  test-review: pass
    test-review#1  pass → END  2m25s
""",
            id="cut-map-node-run",
        ),
        pytest.param(
            FOUR_REVIEWS_ENDED_EVENTS,
            "review#2",
            """pass → pr
  standards-review: pass  kept from review#1
  test-review: pass  kept from review#1
  spec-review: pass
    spec-review#3  pass → validate-spec-review  50s
    validate-spec-review#2  pass → END  2s
  overengineering-review: pass
    overengineering-review#2  pass → END  1m50s
""",
            id="map-node-run-that-keeps-two-branches",
        ),
    ],
)
def test_show_node_prints_one_group_per_branch_of_a_map_node_run(
    project: Path,
    events: list[dict[str, Any]],
    node_run_name: str,
    expected_outcome_section: str,
) -> None:
    write_record(project, events, {"review"})
    stdout_text, stderr_text = render_view_lines(show_node(project, node_run_name, False))
    assert read_section(stdout_text, "outcome") == expected_outcome_section
    assert stderr_text == ""


def test_show_node_prints_one_line_per_kept_branch_for_a_map_node_run_that_starts_no_node_run(
    project: Path,
) -> None:
    write_record(project, FIVE_MAP_NODE_RUNS_EVENTS, {"review"})
    stdout_text, stderr_text = render_view_lines(show_node(project, "review#3", False))
    assert read_section(stdout_text, "outcome") == (
        """interrupted
  spec-review: pass  kept from review#2
  test-review: pass  kept from review#1
"""
    )
    assert stderr_text == ""


def build_review_events(*events: dict[str, Any]) -> list[dict[str, Any]]:
    """Return the journal of a run of agent_reviews that starts review#1 and holds the events."""
    return [
        build_event("run", 0, workflow="agent_reviews", input="issue #9", start="review"),
        build_start_event("review#1", 0, kind="map"),
        *events,
    ]


def build_review_end_event(
    node_run_name: str, offset_seconds: int, **fields: Any
) -> dict[str, Any]:
    """Build the end event of a node run of a branch of review: pass into END by default."""
    end_fields: dict[str, Any] = (
        {} if "failure" in fields else {"outcome": "pass", "tone": "success", "target": "END"}
    )
    return build_branch_end_event(
        node_run_name, offset_seconds, cost=0.0, **{**end_fields, **fields}
    )


def build_review_map_end_event(
    offset_seconds: int, node_run_name: str = "review#1", **fields: Any
) -> dict[str, Any]:
    """Build the end event of a map node run of review: a failure without an outcome."""
    end_fields: dict[str, Any] = (
        {} if "outcome" in fields else {"failure": "node 'review': budget.cost of 30 USD reached"}
    )
    return build_end_event(
        node_run_name,
        offset_seconds,
        cost=0.0,
        spent_time=offset_seconds,
        spent_cost=0,
        **{**end_fields, **fields},
    )


def read_outcome_section(project: Path, events: list[dict[str, Any]], node_run_name: str) -> str:
    """Return the outcome section that show-node prints for the node run of the record."""
    write_record(project, events, {"review"})
    stdout_text, stderr_text = render_view_lines(show_node(project, node_run_name, False))
    assert stderr_text == ""
    return read_section(stdout_text, "outcome")


def test_show_node_names_the_budget_that_stopped_a_branch_and_the_node_that_did_not_start(
    project: Path,
) -> None:
    events = build_review_events(
        build_branch_start_event("spec-review#1", 0),
        build_review_end_event("spec-review#1", 1, target="validate-spec-review"),
        build_branch_budget_event("spec-review", 1),
        build_review_map_end_event(2),
    )
    assert read_outcome_section(project, events, "review#1") == (
        """failure: node 'review': budget.cost of 30 USD reached
  spec-review: budget.cost reached, validate-spec-review not started
    spec-review#1  pass → validate-spec-review  1s
"""
    )


def test_show_node_prints_the_kept_branches_then_the_branches_that_wait_then_the_started_branches(
    project: Path,
) -> None:
    events = build_review_events(
        build_branch_start_event("spec-review#1", 0),
        build_branch_start_event("standards-review#1", 0),
        build_branch_start_event("test-review#1", 0),
        build_branch_start_event("overengineering-review#1", 0),
        build_review_end_event("test-review#1", 1),
        build_review_end_event(
            "overengineering-review#1", 1, outcome="fail", tone="failure", failure="boom"
        ),
        build_review_end_event("standards-review#1", 1, target="standards-review"),
        build_branch_budget_event("standards-review", 1),
        build_review_end_event("spec-review#1", 2, target="validate-spec-review"),
        build_branch_budget_event("spec-review", 2),
        build_review_map_end_event(3),
        build_event("resume", 4),
        build_start_event("review#2", 4, kind="map", kept_branches={"test-review": "pass"}),
        build_branch_start_event("overengineering-review#2", 4),
    )
    assert read_outcome_section(project, events, "review#2") == (
        """interrupted
  test-review: pass  kept from review#1
  standards-review: budget.cost reached, standards-review not started
  spec-review: budget.cost reached, validate-spec-review not started
  overengineering-review: interrupted
    overengineering-review#2  interrupted
"""
    )


# review#1 ends the branch of test-review, and a budget stops the branch of spec-review.
_STOPPED_REVIEW_1_EVENTS = (
    build_branch_start_event("spec-review#1", 0),
    build_branch_start_event("test-review#1", 0),
    build_review_end_event("test-review#1", 1),
    build_review_end_event("spec-review#1", 1, target="validate-spec-review"),
    build_branch_budget_event("spec-review", 1),
    build_review_map_end_event(2),
    build_event("resume", 3),
)


@pytest.mark.parametrize(
    ("review_events", "map_node_run_name", "expected_outcome_section"),
    [
        pytest.param(
            (
                *_STOPPED_REVIEW_1_EVENTS,
                build_start_event("review#2", 3, kind="map", kept_branches={"test-review": "pass"}),
                build_branch_start_event("validate-spec-review#1", 3, "spec-review"),
            ),
            "review#2",
            """interrupted
  test-review: pass  kept from review#1
  spec-review: interrupted
    validate-spec-review#1  interrupted
""",
            id="branch-that-starts-a-node-run",
        ),
        pytest.param(
            (
                *_STOPPED_REVIEW_1_EVENTS,
                build_start_event("review#2", 3, kind="map"),
                build_branch_start_event("test-review#2", 3),
            ),
            "review#2",
            """interrupted
  test-review: interrupted
    test-review#2  interrupted
""",
            id="new-fan-out",
        ),
        pytest.param(
            (
                *_STOPPED_REVIEW_1_EVENTS,
                build_start_event("review#2", 3, kind="map", kept_branches={"test-review": "pass"}),
                build_review_map_end_event(
                    3, "review#2", outcome="pass", tone="success", target="END"
                ),
            ),
            "review#2",
            """pass → END
  test-review: pass  kept from review#1
""",
            id="map-node-run-that-ended-with-an-outcome",
        ),
        pytest.param(
            (
                *_STOPPED_REVIEW_1_EVENTS,
                build_start_event("review#2", 3, kind="map", kept_branches={"test-review": "pass"}),
                build_branch_start_event("validate-spec-review#1", 3, "spec-review"),
                build_event("resume", 4),
                build_start_event("review#3", 4, kind="map", kept_branches={"test-review": "pass"}),
            ),
            "review#3",
            """interrupted
  test-review: pass  kept from review#1
""",
            id="node-run-after-the-budget-stop",
        ),
        pytest.param(
            (
                build_branch_start_event("spec-review#1", 0),
                build_branch_start_event("test-review#1", 0),
                build_review_end_event("test-review#1", 1),
                build_review_end_event("spec-review#1", 1, target="validate-spec-review"),
                build_branch_budget_event("spec-review", 1, target="validate-spec-review"),
                build_event("resume", 3),
                build_start_event("review#2", 3, kind="map", kept_branches={"test-review": "pass"}),
            ),
            "review#2",
            """interrupted
  test-review: pass  kept from review#1
""",
            id="budget-transition-to-a-node",
        ),
    ],
)
def test_show_node_prints_a_group_without_a_node_run_only_for_a_branch_that_waits(
    project: Path,
    review_events: tuple[dict[str, Any], ...],
    map_node_run_name: str,
    expected_outcome_section: str,
) -> None:
    events = build_review_events(*review_events)
    assert read_outcome_section(project, events, map_node_run_name) == expected_outcome_section


def test_show_node_prints_failure_for_the_branches_that_the_hard_limit_ended(
    project: Path,
) -> None:
    events = build_review_events(
        build_branch_start_event("spec-review#1", 0),
        build_branch_start_event("test-review#1", 0),
        build_review_end_event("spec-review#1", 2, target="validate-spec-review"),
        build_review_end_event(
            "test-review#1", 2, failure="node 'test-review': budget.time_hard of 2s reached"
        ),
        build_review_map_end_event(2, failure="node 'review': budget.time_hard of 2s reached"),
    )
    assert read_outcome_section(project, events, "review#1") == (
        """failure: node 'review': budget.time_hard of 2s reached
  spec-review: FAILURE
    spec-review#1  pass → validate-spec-review  2s
  test-review: FAILURE
    test-review#1  failure: node 'test-review': budget.time_hard of 2s reached  2s
"""
    )


@pytest.mark.parametrize(
    ("later_events", "is_run_in_progress", "expected_outcome_section"),
    [
        pytest.param(
            (),
            True,
            """running 2m00s…
  spec-review: running
    spec-review#1  pass → validate-spec-review  1m40s
  test-review: running
    test-review#1  running 2m00s…
""",
            id="run-in-progress",
        ),
        pytest.param(
            (
                build_event(
                    "stop",
                    130,
                    reason="interrupted",
                    node="review",
                    spent_time=130,
                    spent_cost=2.1,
                ),
            ),
            False,
            """interrupted  2m10s
  spec-review: interrupted
    spec-review#1  pass → validate-spec-review  1m40s
  test-review: interrupted
    test-review#1  interrupted  2m10s
""",
            id="stop",
        ),
        pytest.param(
            (),
            False,
            """interrupted
  spec-review: interrupted
    spec-review#1  pass → validate-spec-review  1m40s
  test-review: interrupted
    test-review#1  interrupted
""",
            id="sigkill",
        ),
        pytest.param(
            (
                build_event("resume", 110),
                build_start_event("review#2", 110, kind="map", kept_branches={}),
            ),
            True,
            """interrupted
  spec-review: interrupted
    spec-review#1  pass → validate-spec-review  1m40s
  test-review: interrupted
    test-review#1  interrupted
""",
            id="resume-after-a-sigkill",
        ),
    ],
)
def test_show_node_prints_whether_an_unfinished_branch_runs_or_was_interrupted(
    project: Path,
    frozen_clock: None,
    hold_run_lock: RunLockHolder,
    later_events: tuple[dict[str, Any], ...],
    is_run_in_progress: bool,
    expected_outcome_section: str,
) -> None:
    if is_run_in_progress:
        hold_run_lock(project)
    events = [*AT_REVIEW_1_EVENTS, *later_events]
    assert read_outcome_section(project, events, "review#1") == expected_outcome_section


# review#2 keeps two branches, and lint has no end event. standards-review waits, and an interrupt
# cuts security-review#1.
_REVIEW_GROUPS_CUT_EVENTS = build_review_events(
    build_branch_start_event("spec-review#1", 0),
    build_branch_start_event("lint#1", 0),
    build_branch_start_event("standards-review#1", 0),
    build_review_end_event("spec-review#1", 1),
    build_review_end_event("standards-review#1", 1, target="standards-review"),
    build_branch_budget_event("standards-review", 1),
    build_review_map_end_event(2),
    build_event("resume", 3),
    build_start_event(
        "review#2", 4, kind="map", kept_branches={"spec-review": "pass", "lint": "pass"}
    ),
    build_branch_start_event("test-review#1", 4),
    build_branch_start_event("overengineering-review#1", 4),
    build_branch_start_event("docs-review#1", 4),
    build_branch_start_event("security-review#1", 4),
    build_review_end_event("test-review#1", 5, outcome="stale", tone="attention"),
    build_review_end_event("overengineering-review#1", 5, failure="boom"),
    build_review_end_event("docs-review#1", 5, target="docs-review"),
    build_branch_budget_event("docs-review", 5),
    build_event("stop", 6, reason="interrupted", node="review", spent_time=4, spent_cost=0),
)


@pytest.mark.parametrize(
    ("events", "is_run_in_progress", "node_run_name", "expected_outcome_section"),
    [
        pytest.param(
            _REVIEW_GROUPS_CUT_EVENTS,
            False,
            "review#2",
            "\x1b[1minterrupted  2s\x1b[0m\n"
            "  spec-review: \x1b[32mpass\x1b[0m\x1b[38;5;248m  kept from review#1\x1b[0m\n"
            "  lint: \x1b[37mpass\x1b[0m\x1b[38;5;248m  kept from review#1\x1b[0m\n"
            "  standards-review: \x1b[33mbudget.cost reached, standards-review not started\x1b[0m\n"
            "  test-review: \x1b[33mstale\x1b[0m\n"
            "    test-review#1  \x1b[33mstale → END\x1b[0m\x1b[38;5;248m  1s\x1b[0m\n"
            "  overengineering-review: \x1b[31mFAILURE\x1b[0m\n"
            "    overengineering-review#1  \x1b[31mfailure: boom\x1b[0m\x1b[38;5;248m  1s\x1b[0m\n"
            "  docs-review: \x1b[33mbudget.cost reached, docs-review not started\x1b[0m\n"
            "    docs-review#1  \x1b[32mpass → docs-review\x1b[0m\x1b[38;5;248m  1s\x1b[0m\n"
            "  security-review: \x1b[1minterrupted\x1b[0m\n"
            "    security-review#1  \x1b[1minterrupted  2s\x1b[0m\n",
            id="cut-map-node-run",
        ),
        pytest.param(
            AT_REVIEW_1_EVENTS,
            True,
            "review#1",
            "\x1b[1mrunning 2m00s…\x1b[0m\n"
            "  spec-review: \x1b[1mrunning\x1b[0m\n"
            "    spec-review#1  \x1b[32mpass → validate-spec-review\x1b[0m"
            "\x1b[38;5;248m  1m40s\x1b[0m\n"
            "  test-review: \x1b[1mrunning\x1b[0m\n"
            "    test-review#1  \x1b[1mrunning 2m00s…\x1b[0m\n",
            id="map-node-run-in-progress",
        ),
    ],
)
def test_show_node_colors_the_first_line_of_each_group(
    project: Path,
    frozen_clock: None,
    hold_run_lock: RunLockHolder,
    events: list[dict[str, Any]],
    is_run_in_progress: bool,
    node_run_name: str,
    expected_outcome_section: str,
) -> None:
    if is_run_in_progress:
        hold_run_lock(project)
    write_record(project, events, {"review"})
    stdout_text, stderr_text = render_view_lines(
        show_node(project, node_run_name, False), color=True
    )
    outcome_heading = "\x1b[38;5;248m── outcome ──\x1b[0m\n"
    handoff_heading = "\n\x1b[38;5;248m── handoff ──"
    assert stdout_text.partition(outcome_heading)[2].partition(handoff_heading)[0] == (
        expected_outcome_section
    )
    assert stderr_text == ""


@pytest.mark.parametrize(
    ("with_nodes", "origin", "run_line"),
    [
        pytest.param(False, "", 'run: agent_reviews "issue #9"', id="without-nodes"),
        pytest.param(
            True,
            "\x1b[38;5;248m[workgraph#] \x1b[0m",
            '\x1b[38;5;248mrun: agent_reviews "issue #9"\x1b[0m',
            id="with-nodes",
        ),
    ],
)
def test_show_journal_ends_the_started_line_of_a_map_node_run_on_its_kept_branches(
    project: Path, with_nodes: bool, origin: str, run_line: str
) -> None:
    events = build_review_events(
        build_event("resume", 1),
        build_start_event("review#2", 1, kind="map", kept_branches={}),
        build_event("resume", 2),
        build_start_event(
            "review#3",
            2,
            kind="map",
            kept_branches={"standards-review": "pass", "test-review": "pass"},
        ),
        build_event("stop", 3, reason="end", node="review", spent_time=3, spent_cost=0),
    )
    write_record(project, events, {"review"})
    stdout_text, stderr_text = render_view_lines(
        show_journal(project, with_nodes, False), color=True
    )
    assert stdout_text == "".join(
        origin + build_colored_journal_line(time, line)
        for time, line in (
            ("0:00", run_line),
            ("0:00", "\x1b[38;5;248mreview#1: started\x1b[0m"),
            ("0:01", "\x1b[38;5;248mresumed\x1b[0m"),
            ("0:01", "\x1b[38;5;248mreview#2: started  kept (none)\x1b[0m"),
            ("0:02", "\x1b[38;5;248mresumed\x1b[0m"),
            (
                "0:02",
                "\x1b[38;5;248mreview#3: started  kept standards-review=pass  test-review=pass\x1b[0m",
            ),
            ("0:03", "\x1b[32mEND\x1b[0m\x1b[38;5;248m · spent 3s\x1b[0m"),
        )
    )
    assert stderr_text == ""


def test_format_running_branch_lines_returns_one_line_per_branch_in_the_order_of_the_groups(
    frozen_clock: None,
) -> None:
    journal = build_review_events(
        build_branch_start_event("spec-review#1", 0),
        build_branch_start_event("standards-review#1", 0),
        build_review_end_event("spec-review#1", 1),
        build_review_end_event("standards-review#1", 1, target="standards-review"),
        build_branch_budget_event("standards-review", 1),
        build_review_map_end_event(2),
        build_event("resume", 3),
        build_start_event("review#2", 4, kind="map", kept_branches={"spec-review": "pass"}),
        build_branch_start_event("test-review#1", 90),
        build_branch_start_event("lint#1", 90),
        build_branch_start_event("docs-review#1", 90),
        build_branch_start_event("security-review#1", 90),
        build_branch_start_event("overengineering-review#1", 90),
        build_review_end_event("lint#1", 91, target="lint"),
        build_review_end_event("docs-review#1", 91, outcome="fail", tone="failure"),
        build_review_end_event("security-review#1", 91, failure="boom"),
        build_review_end_event("overengineering-review#1", 91, target="overengineering-review"),
        build_branch_budget_event("overengineering-review", 91),
    )
    assert format_running_branch_lines(journal) == [
        "branch spec-review: pass",
        "branch standards-review: stopped by budget.cost",
        "branch test-review: running test-review#1 30s…",
        "branch lint: running",
        "branch docs-review: fail",
        "branch security-review: FAILURE",
        "branch overengineering-review: stopped by budget.cost",
    ]


def test_format_running_branch_lines_names_the_node_run_that_a_branch_runs_after_its_first_node(
    frozen_clock: None,
) -> None:
    journal = [*AT_REVIEW_1_EVENTS, VALIDATE_SPEC_REVIEW_1_START_EVENT]
    assert format_running_branch_lines(journal) == [
        "branch spec-review: running validate-spec-review#1 20s…",
        "branch test-review: running test-review#1 2m00s…",
    ]


# review#1 ends the branch of spec-review, and the hard limit leaves no time for the check of
# test-review.
_ENDED_REVIEW_1_EVENTS = build_review_events(
    build_branch_start_event("spec-review#1", 0),
    build_branch_start_event("test-review#1", 0),
    build_review_end_event("spec-review#1", 1),
    build_review_end_event("test-review#1", 1, target="validate-test-review"),
    build_review_map_end_event(2),
)


@pytest.mark.parametrize(
    ("later_events", "expected_lines"),
    [
        pytest.param(
            (),
            ["branch spec-review: pass", "branch test-review: FAILURE"],
            id="ended-map-node-run",
        ),
        pytest.param((build_start_event("ship#1", 3, kind="command"),), [], id="next-node-run"),
        pytest.param((build_event("resume", 3),), [], id="resume-event"),
    ],
)
def test_format_running_branch_lines_returns_the_branches_of_an_ended_map_node_run_until_the_next_start_event(
    later_events: tuple[dict[str, Any], ...], expected_lines: list[str]
) -> None:
    journal = [*_ENDED_REVIEW_1_EVENTS, *later_events]
    assert format_running_branch_lines(journal) == expected_lines

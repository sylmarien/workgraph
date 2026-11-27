"""Tests for show-node, read from a hand-written run record."""

import re
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.helpers import (
    CHECKS_2_CUT_BY_RESUME_EVENTS,
    CHECKS_2_CUT_EVENTS,
    ENDED_EVENTS,
    FAN_ESCALATION_EVENTS,
    PLAN_HANDOFF,
    PLAN_STDOUT,
    PLAN_TRANSCRIPT,
    RunLockHolder,
    build_assistant_event,
    build_permission_denials_event,
    build_start_event,
    build_text_block,
    find_event_index,
    find_run_record,
    read_journal_fixture,
    read_transcript,
    write_record,
    write_workflow,
)
from workgraph.cli import main
from workgraph.run import LOCK_FILE
from workgraph.view import show

CHECKS_HANDOFF = "test:\nGreen."


def read_stdout_section(output: str) -> str:
    """Return the stdout section of a show-node output."""
    return output.partition("── stdout ──\n")[2].partition("\n── stderr ──")[0]


CHECKS_DELIVERED_HANDOFF = {"source": "checks", "text": CHECKS_HANDOFF}
# The run through checks#2, which passes into END.
TEST_2_ENDED_EVENTS = read_journal_fixture("observed_checks_2_ended")
# The run up to checks#2 in progress: lint#2 has ended, test#2 is running.
TEST_2_RUNNING_EVENTS = TEST_2_ENDED_EVENTS[:-3]
# plan#2 resumed the session of plan#1, fell back to a fresh spawn, and ended with a new session.
PLAN_2_FELL_BACK_EVENTS = read_journal_fixture("observed_plan_2_fell_back")
# plan#2 resumed the session of plan#1 and ended without falling back.
PLAN_2_RESUMED_EVENTS = [
    journal_event
    for journal_event in PLAN_2_FELL_BACK_EVENTS
    if journal_event["event"] != "fallback"
]


LINT_STDOUT = "progress\rAll checks passed!\n\tok\n"


@pytest.fixture
def recorded_project(dev_project: Path) -> Path:
    """Write the observed workflow and the record of a run that ended after checks#2."""
    write_record(dev_project, TEST_2_ENDED_EVENTS, {"checks"})
    return dev_project


def read_input_section(output: str) -> str:
    """Return the input section of a show-node output."""
    return output.partition("── input ──\n")[2].partition("── stdout ──\n")[0]


def test_the_input_section_renders_the_delivered_slots_between_the_run_input_and_the_handoff(
    recorded_project: Path, capsys: pytest.CaptureFixture[str]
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
    write_record(recorded_project, events, {"checks"})
    assert main(["show-node", "plan#2"]) == 0
    assert read_input_section(capsys.readouterr().out) == (
        f"issue #5\n\nStore brief:\nBrief.\nTwo lines.\n\nStore plan:\nPlan.\n\n"
        f"Handoff from checks:\n{CHECKS_HANDOFF}\n\n"
    )


def test_a_command_node_run_renders_its_delivered_slots(
    recorded_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    events = list(TEST_2_ENDED_EVENTS)
    events[find_event_index(events, "lint#1", "start")] = build_start_event(
        "lint#1",
        31,
        {"source": "plan", "text": PLAN_HANDOFF},
        kind="command",
        map="checks",
        store={"brief": "Brief."},
    )
    write_record(recorded_project, events, {"checks"})
    assert main(["show-node", "lint#1"]) == 0
    assert read_input_section(capsys.readouterr().out) == (
        f"issue #5\n\nStore brief:\nBrief.\n\nHandoff from plan:\n{PLAN_HANDOFF}\n\n"
    )


def test_a_script_node_run_renders_its_script_before_the_slots_and_the_handoff(
    recorded_project: Path, capsys: pytest.CaptureFixture[str]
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
    write_record(recorded_project, events, {"checks"})
    assert main(["show-node", "lint#1"]) == 0
    assert read_input_section(capsys.readouterr().out) == (
        "issue #5\n\nScript:\n/home/user/.workgraph/scripts/lint.py\n\n"
        f"Store brief:\nBrief.\n\nHandoff from plan:\n{PLAN_HANDOFF}\n\n"
    )


def test_ended_agent_node_run(recorded_project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["show-node", "plan#1"]) == 0
    assert (
        capsys.readouterr().out
        == f"""plan#1
started  2026-08-31T12:00:01+02:00
ended    2026-08-31T12:00:31+02:00  30s
cost     $0.42  spent $0.42
session  plan-1

── input ──
issue #5

── stdout ──
{PLAN_TRANSCRIPT}
── stderr ──
(empty)

── permission denials ──
(none)

── outcome ──
done → checks

── handoff ──
Plan.
Two steps.

"""
    )


def test_raw_prints_the_stream_json_file_unchanged(
    recorded_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    stdout = PLAN_STDOUT + "partial\r\t"
    write_record(recorded_project, TEST_2_ENDED_EVENTS, {"checks"}, {"plan#1.stdout": stdout})
    assert main(["show-node", "--raw", "plan#1"]) == 0
    stdout_section = read_stdout_section(capsys.readouterr().out)
    # The file lacks a final newline; show-node adds one so the next section starts on its own line.
    assert stdout_section == stdout + "\n"


def test_bytes_that_are_not_utf8_print_as_the_replacement_character(
    recorded_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (find_run_record(recorded_project) / "lint#1.stdout").write_bytes(b"caf\xe9\n")
    assert main(["show-node", "lint#1"]) == 0
    assert "\n── stdout ──\ncaf�\n\n── stderr ──\n" in capsys.readouterr().out


def test_a_transcript_without_text_or_tool_calls_prints_none(
    recorded_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_record(
        recorded_project,
        TEST_2_ENDED_EVENTS,
        {"checks"},
        {"plan#1.stdout": PLAN_STDOUT.splitlines()[0] + "\n"},
    )
    assert main(["show-node", "plan#1"]) == 0
    assert "\n── stdout ──\n(none)\n\n── stderr ──\n" in capsys.readouterr().out


def test_command_node_run_prints_both_streams_unchanged(
    recorded_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_record(
        recorded_project,
        TEST_2_ENDED_EVENTS,
        {"checks"},
        {"lint#1.stdout": LINT_STDOUT, "lint#1.stderr": "warn: [x]\n"},
    )
    assert main(["show-node", "lint#1"]) == 0
    assert (
        capsys.readouterr().out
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


def test_map_node_run_lists_its_fanned_out_node_runs_under_outcome(
    recorded_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["show-node", "checks#2"]) == 0
    assert (
        capsys.readouterr().out
        == f"""checks#2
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
  checks/lint#2  pass  1s
  checks/test#2  pass  1h00m

── handoff ──
{CHECKS_HANDOFF}

"""
    )


def test_failure_shows_in_the_outcome_and_the_fanned_out_node_runs(
    recorded_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["show-node", "test#1"]) == 0
    output = capsys.readouterr().out
    assert output.startswith("checks/test#1\n")
    assert "\n── outcome ──\nfailure: node 'test': agent reported an error\n" in output
    assert main(["show-node", "checks#1"]) == 0
    assert (
        capsys.readouterr().out.partition("── outcome ──\n")[2]
        == """fail → plan
  checks/lint#1  pass  2s
  checks/test#1  failure: node 'test': agent reported an error  1m00s

── handoff ──
(none)

"""
    )


def test_node_alone_names_its_last_node_run(
    recorded_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["show-node", "plan"]) == 0
    output = capsys.readouterr().out
    assert output.startswith("plan#2\n")
    assert f"── input ──\nissue #5\n\nHandoff from checks:\n{CHECKS_HANDOFF}\n" in output


def test_node_run_in_progress_shows_running_and_exits_zero(
    recorded_project: Path, capsys: pytest.CaptureFixture[str], hold_run_lock: RunLockHolder
) -> None:
    write_record(recorded_project, TEST_2_RUNNING_EVENTS, {"checks"})
    hold_run_lock(recorded_project)
    (find_run_record(recorded_project) / "test#2.stdout").write_text(
        build_assistant_event(build_text_block("Working.")) + '\n{"type": "assis'
    )
    assert main(["show-node", "test"]) == 0
    output = capsys.readouterr().out
    assert re.match(
        r"checks/test#2\nstarted  2026-08-31T12:01:40\+02:00\nrunning  \S+…\n\n── input ──\n",
        output,
    )
    assert (
        "\n── stdout ──\nWorking.\n\n── stderr ──\n(empty)\n\n"
        "── permission denials ──\n(none)\n\n── outcome ──\nrunning "
    ) in output
    assert output.endswith("…\n\n── handoff ──\n(none)\n\n")


def test_map_node_run_in_progress_lists_its_fanned_out_node_runs(
    recorded_project: Path, capsys: pytest.CaptureFixture[str], hold_run_lock: RunLockHolder
) -> None:
    write_record(recorded_project, TEST_2_RUNNING_EVENTS, {"checks"})
    hold_run_lock(recorded_project)
    assert main(["show-node", "checks"]) == 0
    outcome_section = capsys.readouterr().out.partition("── outcome ──\n")[2]
    assert re.fullmatch(
        r"running \S+…\n  checks/lint#2  pass  1s\n  checks/test#2  running \S+…\n\n"
        r"── handoff ──\n\(none\)\n\n",
        outcome_section,
    )


def test_an_interrupted_node_run_shows_interrupted_without_a_duration(
    recorded_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_record(recorded_project, TEST_2_RUNNING_EVENTS, {"checks"})
    (recorded_project / LOCK_FILE).touch()
    assert main(["show-node", "test"]) == 0
    output = capsys.readouterr().out
    assert output.startswith("checks/test#2\nstarted  2026-08-31T12:01:40+02:00\ninterrupted\n\n")
    assert output.endswith("\n── outcome ──\ninterrupted\n\n── handoff ──\n(none)\n\n")


def test_an_interrupted_map_node_run_lists_its_fanned_out_node_runs(
    recorded_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_record(recorded_project, TEST_2_RUNNING_EVENTS, {"checks"})
    assert main(["show-node", "checks"]) == 0
    assert capsys.readouterr().out.endswith(
        "\n── outcome ──\ninterrupted\n  checks/lint#2  pass  1s\n  checks/test#2  interrupted\n\n"
        "── handoff ──\n(none)\n\n"
    )


def test_a_node_run_cut_by_a_stop_shows_interrupted_up_to_the_stop(
    recorded_project: Path, capsys: pytest.CaptureFixture[str], hold_run_lock: RunLockHolder
) -> None:
    write_record(recorded_project, CHECKS_2_CUT_EVENTS, {"checks"})
    hold_run_lock(recorded_project)
    assert main(["show-node", "checks#2"]) == 0
    output = capsys.readouterr().out
    assert output.startswith("checks#2\nstarted  2026-08-31T12:01:40+02:00\ninterrupted  5s\n\n")
    assert output.endswith(
        "\n── outcome ──\ninterrupted  5s\n  checks/lint#2  pass  1s\n"
        "  checks/test#2  interrupted  5s\n\n── handoff ──\n(none)\n\n"
    )
    assert main(["show-node", "test#2"]) == 0
    assert capsys.readouterr().out.startswith(
        "checks/test#2\nstarted  2026-08-31T12:01:40+02:00\ninterrupted  5s\n\n"
    )


def test_a_node_run_cut_by_a_resume_shows_interrupted_without_a_duration(
    recorded_project: Path, capsys: pytest.CaptureFixture[str], hold_run_lock: RunLockHolder
) -> None:
    write_record(recorded_project, CHECKS_2_CUT_BY_RESUME_EVENTS, {"checks"})
    hold_run_lock(recorded_project)
    assert main(["show-node", "checks#2"]) == 0
    output = capsys.readouterr().out
    assert output.startswith("checks#2\nstarted  2026-08-31T12:01:40+02:00\ninterrupted\n\n")
    assert output.endswith(
        "\n── outcome ──\ninterrupted\n  checks/lint#2  pass  1s\n"
        "  checks/test#2  interrupted\n\n── handoff ──\n(none)\n\n"
    )


def test_a_trailing_partial_journal_line_is_dropped(
    recorded_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with (find_run_record(recorded_project) / "journal.jsonl").open("a") as journal_file:
        journal_file.write('{"event": "sto')
    assert main(["show-node", "checks#2"]) == 0
    assert capsys.readouterr().out.startswith("checks#2\n")


@pytest.mark.parametrize(
    ("node_run_argument", "message"),
    [
        ("ghost", "no node run of 'ghost'"),
        ("12", "no node run of '12'"),
        ("plan#3", "no node run 'plan#3'"),
    ],
)
def test_missing_node_run_is_an_error(
    recorded_project: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    node_run_argument: str,
    message: str,
) -> None:
    monkeypatch.setattr(show, "RUN_START_WAIT_SECONDS", 0)
    assert main(["show-node", node_run_argument]) == 1
    assert capsys.readouterr() == ("", message + "\n")


@pytest.mark.parametrize("stream", ["stdout", "stderr"])
def test_a_missing_output_file_is_an_error(
    recorded_project: Path, capsys: pytest.CaptureFixture[str], stream: str
) -> None:
    output_path = find_run_record(recorded_project) / f"test#2.{stream}"
    output_path.unlink()
    assert main(["show-node", "test#2"]) == 1
    output, error_output = capsys.readouterr()
    assert error_output == f"no output file {output_path}\n"
    assert output == ""


def test_no_run_is_an_error(
    project: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(show, "RUN_START_WAIT_SECONDS", 0)
    elsewhere = project / "elsewhere"
    elsewhere.mkdir()
    assert main(["--directory", str(elsewhere), "show-node", "plan"]) == 1
    assert capsys.readouterr() == ("", f"no run in {elsewhere}\n")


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


@pytest.mark.parametrize("extra_arguments", [[], ["--follow"]])
def test_show_node_waits_for_the_journal_of_a_starting_run(
    dev_project: Path,
    capsys: pytest.CaptureFixture[str],
    queue_actions: Callable[..., None],
    extra_arguments: list[str],
) -> None:
    queue_actions(lambda: write_record(dev_project, ENDED_EVENTS, {"checks"}))
    assert main(["show-node", "plan", *extra_arguments]) == 0
    assert capsys.readouterr() == (PLAN_3_ENDED_OUTPUT, "")


def test_secondary_text_is_grey66_on_a_terminal(
    recorded_project: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FORCE_COLOR", "1")
    assert main(["show-node", "lint#1"]) == 0
    output = capsys.readouterr().out
    assert "\x1b[38;5;248m── input ──\x1b[0m" in output
    assert "\x1b[32mpass\x1b[0m" in output
    assert "\x1b[2m" not in output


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


def write_record_with_plan_harness(project: Path, harness: str, plan_stdout: str) -> None:
    """Write a run record whose plan#1 start event names the harness, and its stdout."""
    events = [
        {**event, "harness": harness}
        if event["event"] == "start" and event["node"] == "plan#1"
        else event
        for event in TEST_2_ENDED_EVENTS
    ]
    write_record(project, events, {"checks"}, {"plan#1.stdout": plan_stdout})


CODEX_MCP_TOOL_CALL_STDOUT = read_transcript("mcp_tool_call_codex")
CODEX_MCP_TOOL_CALL_TRANSCRIPT = """Searching the Python 3.13 release notes.
▸ mcp_tool_call: codex_apps.search_service.web_run
Python 3.13 adds a new interactive interpreter.
"""


@pytest.fixture
def codex_project(project: Path, codex_stdout: str) -> Path:
    """Write a run record whose plan#1 start event names Codex, with the Codex stdout."""
    write_record_with_plan_harness(project, "codex", codex_stdout)
    return project


@pytest.mark.parametrize(
    ("codex_stdout", "codex_transcript"),
    [
        (CODEX_STDOUT, CODEX_TRANSCRIPT),
        (CODEX_MCP_TOOL_CALL_STDOUT, CODEX_MCP_TOOL_CALL_TRANSCRIPT),
    ],
    ids=["plan", "mcp_tool_call"],
)
def test_codex_node_run_renders_its_agent_messages(
    codex_project: Path, codex_transcript: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["show-node", "plan#1"]) == 0
    assert read_stdout_section(capsys.readouterr().out) == codex_transcript


@pytest.mark.parametrize(
    "codex_stdout", [CODEX_STDOUT, CODEX_MCP_TOOL_CALL_STDOUT], ids=["plan", "mcp_tool_call"]
)
def test_codex_raw_prints_the_file_unchanged(
    codex_project: Path, codex_stdout: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["show-node", "--raw", "plan#1"]) == 0
    assert read_stdout_section(capsys.readouterr().out) == codex_stdout


PI_STDOUT = read_transcript("plan_pi")
PI_TRANSCRIPT = """Reading run.py.
Done.
▸ bash: ls
▸ read: {"path": "src/workgraph/run.py"}
{"note": "prose that is a JSON object"}
Plan.
Two steps.
"""


@pytest.fixture
def pi_project(project: Path) -> Path:
    """Write a run record whose plan#1 start event names Pi, with Pi stdout."""
    write_record_with_plan_harness(project, "pi", PI_STDOUT)
    return project


def test_pi_node_run_renders_its_assistant_text_and_tool_executions(
    pi_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["show-node", "plan#1"]) == 0
    assert read_stdout_section(capsys.readouterr().out) == PI_TRANSCRIPT


def test_pi_raw_prints_the_file_unchanged(
    pi_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["show-node", "--raw", "plan#1"]) == 0
    assert read_stdout_section(capsys.readouterr().out) == PI_STDOUT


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


# Under FORCE_COLOR=1, a tool row is bold, including the two spaces of a sub-agent row.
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


@pytest.fixture
def amp_project(project: Path) -> Path:
    """Write a run record whose plan#1 start event names Amp, with Amp stdout."""
    write_record_with_plan_harness(project, "amp", AMP_STDOUT)
    return project


def test_amp_node_run_renders_its_text_blocks_tool_calls_and_handoff(
    amp_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["show-node", "plan#1"]) == 0
    assert read_stdout_section(capsys.readouterr().out) == AMP_TRANSCRIPT


def test_amp_tool_call_rows_are_bold_on_a_terminal(
    amp_project: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FORCE_COLOR", "1")
    assert main(["show-node", "plan#1"]) == 0
    output = capsys.readouterr().out
    stdout_section = output.partition(AMP_COLORED_STDOUT_HEADING)[2].partition(
        AMP_COLORED_STDERR_HEADING
    )[0]
    assert stdout_section == AMP_TRANSCRIPT_ON_A_TERMINAL


def test_amp_raw_prints_the_file_unchanged(
    amp_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["show-node", "--raw", "plan#1"]) == 0
    assert read_stdout_section(capsys.readouterr().out) == AMP_STDOUT


def test_the_recorded_harness_renders_the_transcript_whatever_the_workflow_file_sets(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "observed", {"nodes.plan.harness": "codex"})
    write_record_with_plan_harness(project, "claude", PLAN_STDOUT)
    assert main(["show-node", "plan#1"]) == 0
    assert read_stdout_section(capsys.readouterr().out) == PLAN_TRANSCRIPT
    assert main(["show-journal", "--with-nodes"]) == 0
    prefixed_lines = [
        line.partition("[plan#1] ")[2]
        for line in capsys.readouterr().out.splitlines()
        if "[plan#1] " in line
    ]
    assert prefixed_lines == PLAN_TRANSCRIPT.splitlines()


@pytest.mark.parametrize("raw_arguments", [[], ["--raw"]], ids=["rendered", "raw"])
def test_a_claude_node_run_lists_its_permission_denials_between_stderr_and_outcome(
    project: Path, capsys: pytest.CaptureFixture[str], raw_arguments: list[str]
) -> None:
    write_record_with_plan_harness(project, "claude", read_transcript("subagent_claude"))
    assert main(["show-node", *raw_arguments, "plan#1"]) == 0
    output = capsys.readouterr().out
    headings = re.findall(r"^── (.+) ──$", output, flags=re.MULTILINE)
    assert headings[headings.index("stderr") :][:3] == ["stderr", "permission denials", "outcome"]
    assert output.partition("── permission denials ──\n")[2].partition("\n── outcome ──")[0] == (
        "Read: /tmp/wg202-claude/secret.txt\n"
    )


@pytest.mark.parametrize(
    "node_run_name", ["plan#1", "plan#2"], ids=["result-without-denial", "no-result-event"]
)
def test_a_claude_node_run_without_a_denial_prints_none_under_permission_denials(
    recorded_project: Path, capsys: pytest.CaptureFixture[str], node_run_name: str
) -> None:
    assert main(["show-node", node_run_name]) == 0
    output = capsys.readouterr().out
    headings = re.findall(r"^── (.+) ──$", output, flags=re.MULTILINE)
    assert headings[headings.index("stderr") :][:3] == ["stderr", "permission denials", "outcome"]
    assert output.partition("── permission denials ──\n")[2].partition("\n── outcome ──")[0] == (
        "(none)\n"
    )


@pytest.mark.parametrize(
    ("harness", "plan_stdout"),
    [("codex", CODEX_STDOUT), ("pi", PI_STDOUT)],
    ids=["codex", "pi"],
)
def test_a_codex_or_pi_node_run_prints_no_permission_denials_section(
    project: Path, capsys: pytest.CaptureFixture[str], harness: str, plan_stdout: str
) -> None:
    write_record_with_plan_harness(project, harness, plan_stdout)
    assert main(["show-node", "plan#1"]) == 0
    headings = re.findall(r"^── (.+) ──$", capsys.readouterr().out, flags=re.MULTILINE)
    assert headings == ["input", "stdout", "stderr", "outcome", "handoff"]


def test_an_ended_node_run_without_a_session_prints_no_session_line(
    recorded_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["show-node", "plan#2"]) == 0
    assert "\ncost     $0.10  spent $1.02\n\n── input ──\n" in capsys.readouterr().out


def test_a_resumed_node_run_that_did_not_fall_back_names_its_predecessor(
    recorded_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_record(recorded_project, PLAN_2_RESUMED_EVENTS, {"checks"})
    assert main(["show-node", "plan#2"]) == 0
    assert (
        capsys.readouterr().out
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


RESUMED_SPAWN_OUTPUT = {
    "plan#2.resume.stdout": build_assistant_event(build_text_block("Resuming.")) + "\n",
    "plan#2.resume.stderr": "resumed warn\n",
    "plan#2.stdout": build_assistant_event(build_text_block("Starting over.")) + "\n",
}


def test_a_node_run_that_fell_back_shows_both_spawns_around_the_marker(
    recorded_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_record(recorded_project, PLAN_2_FELL_BACK_EVENTS, {"checks"}, RESUMED_SPAWN_OUTPUT)
    assert main(["show-node", "plan#2"]) == 0
    assert (
        capsys.readouterr().out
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


def test_a_claude_node_run_that_fell_back_lists_the_resumed_spawn_denials_first(
    recorded_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_record(
        recorded_project,
        PLAN_2_FELL_BACK_EVENTS,
        {"checks"},
        {
            **RESUMED_SPAWN_OUTPUT,
            "plan#2.resume.stdout": RESUMED_SPAWN_OUTPUT["plan#2.resume.stdout"]
            + build_permission_denials_event("Read", file_path="resumed.txt")
            + "\n",
            "plan#2.stdout": RESUMED_SPAWN_OUTPUT["plan#2.stdout"]
            + build_permission_denials_event("Bash", command="git push")
            + "\n",
        },
    )
    assert main(["show-node", "plan#2"]) == 0
    output = capsys.readouterr().out
    assert output.partition("── permission denials ──\n")[2].partition("\n── outcome ──")[0] == (
        "Read: resumed.txt\nBash: git push\n"
    )


def test_an_empty_resumed_spawn_still_shows_the_marker(
    recorded_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_record(
        recorded_project,
        PLAN_2_FELL_BACK_EVENTS,
        {"checks"},
        {**RESUMED_SPAWN_OUTPUT, "plan#2.resume.stdout": "", "plan#2.resume.stderr": ""},
    )
    assert main(["show-node", "plan#2"]) == 0
    output = capsys.readouterr().out
    assert read_stdout_section(output) == "FALLBACK → fresh spawn  boom\nStarting over.\n"
    assert (
        "\n── stderr ──\nFALLBACK → fresh spawn\n\n"
        "── permission denials ──\n(none)\n\n── outcome ──\n"
    ) in output


def test_raw_prints_both_spawns_json_lines_around_the_marker(
    recorded_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_record(recorded_project, PLAN_2_FELL_BACK_EVENTS, {"checks"}, RESUMED_SPAWN_OUTPUT)
    assert main(["show-node", "--raw", "plan#2"]) == 0
    assert read_stdout_section(capsys.readouterr().out) == (
        RESUMED_SPAWN_OUTPUT["plan#2.resume.stdout"]
        + "FALLBACK → fresh spawn  boom\n"
        + RESUMED_SPAWN_OUTPUT["plan#2.stdout"]
    )


def test_a_session_that_matches_no_end_prints_the_identifier(
    recorded_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    events = list(PLAN_2_FELL_BACK_EVENTS)
    events[find_event_index(events, "plan#2", "start")] = build_start_event(
        "plan#2", 91, CHECKS_DELIVERED_HANDOFF, kind="agent", harness="claude", session="lost-1"
    )
    write_record(recorded_project, events, {"checks"}, RESUMED_SPAWN_OUTPUT)
    assert main(["show-node", "plan#2"]) == 0
    assert capsys.readouterr().out.startswith(
        "plan#2\nstarted  2026-08-31T12:01:31+02:00  resumed lost-1\n"
    )


def test_the_marker_and_the_status_lines_are_colored_on_a_terminal(
    recorded_project: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FORCE_COLOR", "1")
    write_record(recorded_project, PLAN_2_FELL_BACK_EVENTS, {"checks"}, RESUMED_SPAWN_OUTPUT)
    assert main(["show-node", "plan#2"]) == 0
    output = capsys.readouterr().out
    assert "\x1b[33mFALLBACK → fresh spawn\x1b[0m\x1b[38;5;248m  boom\x1b[0m\n" in output
    assert "\x1b[38;5;248mfallback 2026-08-31T12:01:35+02:00  boom\x1b[0m\n" in output
    assert "\x1b[38;5;248msession  plan-2\x1b[0m\n" in output


def test_a_missing_resumed_output_file_is_an_error(
    recorded_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_record(recorded_project, PLAN_2_FELL_BACK_EVENTS, {"checks"}, RESUMED_SPAWN_OUTPUT)
    output_path = find_run_record(recorded_project) / "plan#2.resume.stdout"
    output_path.unlink()
    assert main(["show-node", "plan#2"]) == 1
    assert capsys.readouterr().err == f"no output file {output_path}\n"


def test_an_escalated_map_node_run_shows_the_escalation_under_outcome(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "escalating_fan")
    write_record(project, FAN_ESCALATION_EVENTS, {"checks"})
    assert main(["show-node", "checks#1"]) == 0
    assert (
        capsys.readouterr().out
        == """\
checks#1
started  2026-08-31T12:00:01+02:00
ended    2026-08-31T12:00:31+02:00  30s
cost     $0.42  spent $0.42

── input ──
issue #9

── stdout ──
(none: map node)

── stderr ──
(none: map node)

── outcome ──
escalation at review
  checks/review#1  stale → ESCALATE  30s
  checks/lint#1  pass  2s

── handoff ──
review: stale
Spec changed.

lint: pass

"""
    )


def test_a_failed_command_node_run_prints_its_handoff(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "loop")
    assert main(["run", "loop", "input"]) == 0
    capsys.readouterr()
    run_record = find_run_record(project)
    assert main(["show-node", "check#1"]) == 0
    assert capsys.readouterr().out.endswith(
        "\n── handoff ──\n"
        "sh -c 'test -f flag || { touch flag; exit 1; }'\n"
        "exit 1\n"
        f"{run_record / 'check#1.stdout'}\n"
        f"{run_record / 'check#1.stderr'}\n\n"
    )

"""Unit tests of the outcome and the handoff of a command node run."""

import shlex
from pathlib import Path

import pytest

from tests.util.harness_output import build_outcome_response, queue_responses, read_spawn_prompts
from tests.util.processes import read_masked_output
from tests.util.run_records import find_event, list_run_records
from tests.util.workflow_files import write_script, write_workflow
from workgraph.run import run_workflow
from workgraph.workflow import load_workflow

TIER_SCRIPT_TEXT = """#!/usr/bin/env python3
import sys

print("tier out")
print("tier err", file=sys.stderr)
sys.exit({exit_code})
"""
SEQ_COMMAND = "sh -c 'seq 1 150; seq 1 150 >&2'"
LAST_100_LINES = "\n".join(str(number) for number in range(51, 151))


@pytest.mark.parametrize(
    ("exit_code", "outcome", "tone"),
    [
        pytest.param(0, "low", "neutral", id="exit-0"),
        pytest.param(10, "standard", "neutral", id="exit-10"),
        pytest.param(11, "high", "attention", id="exit-11"),
        pytest.param(1, "error", "failure", id="catch-all-for-exit-1"),
        pytest.param(3, "error", "failure", id="catch-all-for-exit-3"),
    ],
)
def test_a_command_node_run_ends_with_the_outcome_entry_that_lists_its_exit_code_else_with_the_catch_all_entry(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    exit_code: int,
    outcome: str,
    tone: str,
) -> None:
    write_workflow(project, "review_tier")
    write_script(project, "tier.py", TIER_SCRIPT_TEXT.format(exit_code=exit_code))
    run_workflow("review_tier", load_workflow("review_tier", Path()), "input", Path())
    assert read_masked_output(capsys) == (f"review-tier: {outcome}\nEND · spent Ns\n", "")
    [run_record] = list_run_records()
    script_path = shlex.quote(str(project / ".workgraph" / "scripts" / "tier.py"))
    end_event = find_event(project, "review-tier#1", "end")
    assert (end_event["outcome"], end_event["tone"], end_event["target"]) == (outcome, tone, "END")
    assert end_event["handoff"] == (
        f"{script_path}\nexit {exit_code} -> {outcome}\n"
        f"{run_record}/review-tier#1.stdout\n{run_record}/review-tier#1.stderr"
        "\n\nstdout:\ntier out\n\nstderr:\ntier err"
    )


@pytest.mark.parametrize(
    ("pass_entry_overrides", "expected_sections"),
    [
        pytest.param({"handoff": "output"}, ("stdout", "stderr"), id="output"),
        pytest.param({}, ("stdout", "stderr"), id="no-handoff-value"),
        pytest.param({"handoff": "stdout"}, ("stdout",), id="stdout"),
        pytest.param({"handoff": "stderr"}, ("stderr",), id="stderr"),
    ],
)
def test_the_handoff_of_a_command_node_run_holds_the_header_and_the_sections_that_its_outcome_entry_selects(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    pass_entry_overrides: dict[str, str],
    expected_sections: tuple[str, ...],
) -> None:
    write_workflow(
        project,
        "minimal",
        {
            "nodes.check.command": SEQ_COMMAND,
            "nodes.check.outcomes": [
                {"name": "pass", "exit": 0, **pass_entry_overrides},
                {"name": "fail", "exit": "catchall"},
            ],
        },
    )
    run_workflow("minimal", load_workflow("minimal", Path()), "input", Path())
    assert read_masked_output(capsys) == ("check: pass\nEND · spent Ns\n", "")
    [run_record] = list_run_records()
    header = (
        f"{SEQ_COMMAND}\nexit 0 -> pass\n{run_record}/check#1.stdout\n{run_record}/check#1.stderr"
    )
    sections = [f"{stream}:\n{LAST_100_LINES}" for stream in expected_sections]
    assert find_event(project, "check#1", "end")["handoff"] == "\n\n".join([header, *sections])


def test_a_command_node_run_that_a_signal_kills_ends_with_the_catch_all_entry(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    command = "sh -c 'kill -KILL $$'"
    write_workflow(
        project,
        "minimal",
        {
            "nodes.check.command": command,
            "nodes.check.outcomes": [
                {"name": "pass", "exit": 0},
                {"name": "crash", "exit": "catchall"},
            ],
            "nodes.check.transitions": {"pass": "END", "crash": "END"},
        },
    )
    run_workflow("minimal", load_workflow("minimal", Path()), "input", Path())
    assert read_masked_output(capsys) == ("check: crash\nEND · spent Ns\n", "")
    [run_record] = list_run_records()
    assert find_event(project, "check#1", "end")["handoff"] == (
        f"{command}\nexit -9 -> crash\n{run_record}/check#1.stdout\n{run_record}/check#1.stderr"
    )


def test_a_none_outcome_entry_passes_no_handoff(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project,
        "sandwich",
        {
            "nodes.test.outcomes": [
                {"name": "pass", "exit": 0, "handoff": "none"},
                {"name": "fail", "exit": "catchall"},
            ]
        },
    )
    queue_responses(
        project,
        build_outcome_response("done", "Split the work in two."),
        build_outcome_response("done"),
    )
    run_workflow("sandwich", load_workflow("sandwich", project), "issue #9", project)
    assert read_masked_output(capsys) == (
        "plan: done\ntest: pass\nbuild: done\nEND · spent Ns\n",
        "",
    )
    assert find_event(project, "test#1", "end")["handoff"] is None
    assert find_event(project, "build#1", "start")["handoff"] is None
    assert read_spawn_prompts(project) == ["issue #9", "issue #9"]

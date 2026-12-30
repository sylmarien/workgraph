"""Unit tests of the command-line entry point."""

import contextlib
import json
import os
import signal
import sys
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from types import FrameType
from typing import Any

import pytest

from tests.util.harness_output import (
    PLAN_STDOUT,
    PLAN_TRANSCRIPT,
    build_assistant_event,
    build_permission_denials_event,
    build_text_block,
    build_tool_use_block,
    queue_responses,
)
from tests.util.journal_events import (
    FROZEN_NOW,
    append_events,
    append_output,
    build_branch_end_event,
    build_branch_start_event,
    build_end_event,
    build_event,
    build_start_event,
    write_previous_run,
    write_record,
    write_state,
)
from tests.util.paths import LOCK_FILE, RUN_STATE_DIR, STATE_FILE
from tests.util.podman import install_failing_podman
from tests.util.prepare_commands import install_prepare_command
from tests.util.processes import (
    mask_durations,
    read_masked_output,
    send_signal_when_every_file_exists,
    wait_until_process_group_ends,
)
from tests.util.recorded_journals import (
    AT_CHECKS_2_EVENTS,
    AT_REVIEW_1_EVENTS,
    CHECKS_2_ENDED_EVENTS,
    ENDED_EVENTS,
    FALLBACK_EVENTS,
    FOUR_REVIEWS_RESUMED_EVENTS,
    GRAPH_AT_CHECKS_2_OUTPUT,
    GRAPH_CHECKS_2_ENDED_OUTPUT,
    GRAPH_ENDED_OUTPUT,
    GRAPH_REVIEW_1_ENDED_OUTPUT,
    JOURNAL_ENDED_OUTPUT,
    PARKED_EVENTS,
    PLAN_1_NODE_RUN_OUTPUT,
    PLAN_2_ENDED_EVENTS,
    REDRAWS_WITHOUT_A_READ,
    REVIEW_1_ENDED_EVENTS,
    TEST_2_ENDED_EVENTS,
    VALIDATE_SPEC_REVIEW_1_START_EVENT,
)
from tests.util.run_records import (
    EMPTY_STATE_ERROR,
    RunLockHolder,
    build_default_run_records_directory,
    create_run_record,
    list_run_records,
    read_directory_bytes,
    read_project_journal_events,
    read_project_state,
    read_run_state_and_run_records_bytes,
    write_run_event,
)
from tests.util.terminal import PseudoTerminal, replay_terminal_lines, run_on_pty
from tests.util.workflow_files import (
    PASS_AND_FAIL_OUTCOME_ENTRIES,
    remove_agent,
    write_agent,
    write_sleeping_fan_out_project,
    write_user_configuration,
    write_workflow,
    write_workflow_text,
)
from workgraph.cli import main
from workgraph.run import is_run_lock_held

HELP_TEXT = (
    "usage: workgraph [-h] [--version] [--directory DIRECTORY]\n"
    "                 {run,resume,status,show-node,show-journal,viz,list-workflows,remove-run-records}\n"
    "                 ...\n"
    "\n"
    "Graph workflow orchestrator.\n"
    "\n"
    "positional arguments:\n"
    "  {run,resume,status,show-node,show-journal,viz,list-workflows,remove-run-records}\n"
    "    run                 Run a workflow.\n"
    "    resume              Resume a stopped run, or deliver a decision to a\n"
    "                        parked one.\n"
    "    status              Report the state of the run in the directory.\n"
    "    show-node           Review one node run of the run in the directory.\n"
    "    show-journal        List the events of the run in the directory.\n"
    "    viz                 Print a workflow graph.\n"
    "    list-workflows      List the workflows run resolves, with their labels,\n"
    "                        paths, and descriptions.\n"
    "    remove-run-records  Remove the run records whose run started before an\n"
    "                        age.\n"
    "\n"
    "options:\n"
    "  -h, --help            show this help message and exit\n"
    "  --version             show program's version number and exit\n"
    "  --directory DIRECTORY\n"
    "                        Directory that the run executes in, keeps its run\n"
    "                        state directory in, and resolves files from first.\n"
)

MINIMAL_MERMAID = (
    "flowchart TD\n    check([check])\n    check -->|pass| END\n    check -->|fail| END\n"
)


ROUTED_REVIEW_VIZ_OUTPUT = """\
╭─────────────╮                                         pass
(   review    )◄──────────────────────────────────────────────────────────────────────────────────────╮
╰──────┬──────╯                               ╭───────────────────────────────────────────────────────┼────────────────╮
       │                                      │                                                       │                │
       │                                      │                                                       │                │
       │                                      │                                                       │                │
       │                                      │                                                       │                │
       ├──────────────────────────────────────┴─────────────────────────────────────╮                 │                │
       │                                                                            │                 │                │
       │                                                                            │                 │                │
       │                                                                            │                 │                │
       │                                                                            │                 │                │changes: otherwise
       │                                                                            │                 │                │
       ├──────────────────────────────────────────────────────────────────────╮     │changes: implement.visits < 3     │
approve│                                                                      │     │                 │                │
       │                                                                      │     │                 │                │
       │                                                                      │     │                 │                │
       │                                                                      │     │                 │                │
       │                                                                      │     │                 │                │
       │                                                                      ╰─────┼─╮               │                │
       ▼                                                                            ▼ ▼changes: spent_cost < review_cost and spent_time < review_time
┌─────────────┐                                                               ┌─────────────┐         │         ┌─────────────┐
│     pr      │                                                               │  implement  ├─────────╯         │   summary   │
└────┬─┬──────┘                                                               └──────┬──────┘                   └──────┬──────┘
     │ │                                                                             │                                 │
     │ │                                                                             │                                 │
     │ │   ╭─────────────────────────────────────────────────────────────────────────┼─────────────────────────────────┤
     │ │   │                                                                         │                                 │
     │ │   │                                                                         │                                 │
     │ fail│                                                                         │                                 │
   fail│ ╭─┼─────────────────────────────────────────────────────────────────────────┼─────────────────────────────────╯
 pass│ │ │ │                                                                         │
     pass│ │                                                                         │
   ╭─┼─┼─┼─┼─────────────────────────────────────────────────────────────────────────╯
   ▼fail ▼ ▼
┌─────────────┐
│     END     │
└─────────────┘
"""  # noqa: E501


def build_workflow_file_path(base_directory: Path, workflow_name: str) -> str:
    """Return the real path of a workflow file written under the base directory."""
    return os.path.realpath(base_directory / ".workgraph" / "workflows" / f"{workflow_name}.toml")


@pytest.fixture
def minimal_project(project: Path) -> Path:
    """Write the minimal workflow into the project directory."""
    write_workflow(project, "minimal")
    return project


@pytest.fixture
def stopped_project(minimal_project: Path) -> Path:
    """Write the state of a run of the minimal workflow that stopped at check on a failure."""
    write_previous_run(minimal_project, "minimal", "check", "failure")
    return minimal_project


@pytest.fixture
def parked_project(project: Path) -> Path:
    """Write the state of a run of the gated workflow that parked at approve."""
    write_workflow(project, "gated")
    write_previous_run(project, "gated", "approve", "gate")
    return project


def test_no_arguments_prints_the_help_text_and_returns_zero(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main([]) == 0
    captured = capsys.readouterr()
    assert captured.out == HELP_TEXT
    assert captured.err == ""


def test_help_lists_the_commands_and_describes_the_directory_flag(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as excinfo:
        main(["--help"])
    assert excinfo.value.code == 0
    captured = capsys.readouterr()
    assert captured.out == HELP_TEXT
    assert captured.err == ""


def test_resume_help_lists_its_options(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as excinfo:
        main(["resume", "--help"])
    assert excinfo.value.code == 0
    captured = capsys.readouterr()
    assert captured.out == (
        "usage: workgraph resume [-h] [--decision DECISION] [--feedback FEEDBACK]\n"
        "                        [--outcome OUTCOME] [--handoff HANDOFF]\n"
        "                        [--add NAME=AMOUNT] [--sub NAME=AMOUNT]\n"
        "                        [--set NAME=AMOUNT] [--instruction INSTRUCTION]\n"
        "                        [--interactive [NODE]] [--print-command]\n"
        "\n"
        "options:\n"
        "  -h, --help            show this help message and exit\n"
        "  --decision DECISION   Decision for the gate the run parked at.\n"
        "  --feedback FEEDBACK   Feedback delivered with the decision.\n"
        "  --outcome OUTCOME     Outcome of the agent node that the resume would enter,\n"
        "                        given without a node run of that node.\n"
        "  --handoff HANDOFF     Handoff delivered with the outcome.\n"
        "  --add NAME=AMOUNT     Add to a limit, a variable, a visit count, or a visit\n"
        "                        budget: <name>=<amount>.\n"
        "  --sub NAME=AMOUNT     Subtract from a limit, a variable, a visit count, or a\n"
        "                        visit budget: <name>=<amount>.\n"
        "  --set NAME=AMOUNT     Set a limit, a variable, a visit count, or a visit\n"
        "                        budget: <name>=<amount>.\n"
        "  --instruction INSTRUCTION\n"
        "                        Instruction delivered to the node run the resume\n"
        "                        starts.\n"
        "  --interactive [NODE]  Open the agent session of the stopped run in an\n"
        "                        interactive harness session. NODE names an agent node\n"
        "                        that the resume would enter, or where it would start a\n"
        "                        branch.\n"
        "  --print-command       Print the command that opens the agent session, and\n"
        "                        start no process.\n"
    )
    assert captured.err == ""


def test_remove_run_records_help_lists_its_flags(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as excinfo:
        main(["remove-run-records", "--help"])
    assert excinfo.value.code == 0
    captured = capsys.readouterr()
    assert captured.out == (
        "usage: workgraph remove-run-records [-h] --older-than OLDER_THAN\n"
        "                                    [--include-stopped] [--dry-run]\n"
        "\n"
        "options:\n"
        "  -h, --help            show this help message and exit\n"
        "  --older-than OLDER_THAN\n"
        "                        Age of the run records to remove: seconds, or a number\n"
        "                        with unit s, m, h, or d.\n"
        "  --include-stopped     Also remove the run record of a stopped run.\n"
        "  --dry-run             Print the run records that the command would remove,\n"
        "                        and remove none.\n"
    )
    assert captured.err == ""


def test_nonexistent_directory_is_a_usage_error(
    minimal_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    missing_path = str(minimal_project / "ghost")
    with pytest.raises(SystemExit) as excinfo:
        main(["--directory", missing_path, "run", "minimal", "input"])
    assert excinfo.value.code == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.splitlines()[-1] == (
        f"workgraph: error: argument --directory: '{missing_path}' is not a directory"
    )


def test_viz_style_flags_are_mutually_exclusive(
    minimal_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as excinfo:
        main(["viz", "--unicode", "--mermaid", "minimal"])
    assert excinfo.value.code == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.splitlines()[-1] == (
        "workgraph viz: error: argument --mermaid: not allowed with argument --unicode"
    )


@pytest.mark.parametrize(
    ("arguments", "error_line"),
    [
        (
            ["resume", "--add-time", "1h"],
            "workgraph: error: unrecognized arguments: --add-time 1h",
        ),
        (
            ["resume", "--add-cost", "5"],
            "workgraph: error: unrecognized arguments: --add-cost 5",
        ),
        (
            ["resume", "--add", "budget.cost"],
            "workgraph resume: error: argument --add: invalid value 'budget.cost':"
            " expected <name>=<amount>",
        ),
    ],
    ids=["add-time", "add-cost", "add-without-equals"],
)
def test_resume_refuses_add_time_add_cost_and_a_value_change_without_an_equals_sign(
    stopped_project: Path,
    capsys: pytest.CaptureFixture[str],
    arguments: list[str],
    error_line: str,
) -> None:
    run_state_bytes_before = read_directory_bytes(stopped_project / RUN_STATE_DIR)
    with pytest.raises(SystemExit) as excinfo:
        main(arguments)
    assert excinfo.value.code == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.splitlines()[-1] == error_line
    assert read_directory_bytes(stopped_project / RUN_STATE_DIR) == run_state_bytes_before


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        pytest.param(
            ["--print-command"],
            "--print-command requires --interactive",
            id="print-command",
        ),
        pytest.param(
            ["--print-command", "--add", "budget.cost=1"],
            "--print-command requires --interactive",
            id="print-command-with-add",
        ),
        pytest.param(
            ["--interactive", "--add", "budget.cost=1"],
            "--interactive does not take --add",
            id="interactive-with-add",
        ),
        pytest.param(
            ["--interactive", "--sub", "budget.cost=1"],
            "--interactive does not take --sub",
            id="interactive-with-sub",
        ),
        pytest.param(
            ["--interactive", "--set", "budget.cost=1"],
            "--interactive does not take --set",
            id="interactive-with-set",
        ),
        pytest.param(
            ["--interactive", "--instruction", "x"],
            "--interactive does not take --instruction",
            id="interactive-with-instruction",
        ),
        pytest.param(
            ["--interactive", "--print-command", "--add", "budget.cost=1"],
            "--interactive does not take --add",
            id="add",
        ),
        pytest.param(
            ["--interactive", "--print-command", "--sub", "budget.cost=1"],
            "--interactive does not take --sub",
            id="sub",
        ),
        pytest.param(
            ["--interactive", "--print-command", "--set", "budget.cost=1"],
            "--interactive does not take --set",
            id="set",
        ),
        pytest.param(
            ["--interactive", "--print-command", "--instruction", "x"],
            "--interactive does not take --instruction",
            id="instruction",
        ),
        pytest.param(
            [
                "--interactive",
                "--print-command",
                "--instruction",
                "x",
                "--set",
                "budget.cost=1",
                "--add",
                "budget.cost=2",
            ],
            "--interactive does not take --set",
            id="the-first-value-change-before-instruction",
        ),
        pytest.param(["--handoff", "x"], "--handoff requires --outcome", id="handoff"),
        pytest.param(
            ["--interactive", "--outcome", "done"],
            "--interactive does not take --outcome",
            id="interactive-with-outcome",
        ),
        pytest.param(
            ["--print-command", "--handoff", "x"],
            "--print-command requires --interactive",
            id="print-command-before-handoff",
        ),
        pytest.param(
            ["--interactive", "--handoff", "x"],
            "--handoff requires --outcome",
            id="handoff-before-interactive",
        ),
        pytest.param(
            ["--interactive", "--outcome", "done", "--instruction", "x"],
            "--interactive does not take --instruction",
            id="instruction-before-outcome",
        ),
        *(
            pytest.param(
                ["--interactive", named_node, *options], message, id=f"{case_id}-with-{name_id}"
            )
            for named_node, name_id in (("plan", "a-name"), ("", "an-empty-name"))
            for options, message, case_id in (
                (["--add", "budget.cost=1"], "--interactive does not take --add", "add"),
                (["--sub", "budget.cost=1"], "--interactive does not take --sub", "sub"),
                (["--set", "budget.cost=1"], "--interactive does not take --set", "set"),
                (
                    ["--instruction", "x"],
                    "--interactive does not take --instruction",
                    "instruction",
                ),
                (["--outcome", "done"], "--interactive does not take --outcome", "outcome"),
                (["--handoff", "x"], "--handoff requires --outcome", "handoff"),
                (
                    ["--print-command", "--add", "budget.cost=1"],
                    "--interactive does not take --add",
                    "print-command-with-add",
                ),
            )
        ),
    ],
)
def test_resume_refuses_options_that_do_not_fit_together(
    stopped_project: Path,
    capsys: pytest.CaptureFixture[str],
    arguments: list[str],
    message: str,
) -> None:
    # A resume that reads the configuration files refuses this one.
    write_user_configuration(stopped_project, "unknown_top_level_key")
    project_entries = read_directory_bytes(stopped_project)
    with pytest.raises(SystemExit) as excinfo:
        main(["resume", *arguments])
    assert excinfo.value.code == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.splitlines()[-1] == f"workgraph resume: error: {message}"
    assert read_directory_bytes(stopped_project) == project_entries


def test_resume_passes_the_outcome_and_the_handoff(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "implement_review", {"nodes.implement.transitions.done": "END"})
    write_previous_run(project, "implement_review", "implement", "interrupted")
    assert main(["resume", "--outcome", "done", "--handoff", "text"]) == 0
    assert capsys.readouterr() == ("implement: done\nEND · spent 0s\n", "")
    [resume_event] = read_project_journal_events(project, "resume")
    assert (resume_event["outcome"], resume_event["handoff"]) == ("done", "text")


def test_resume_interactive_print_command_prints_each_take_over_line(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "agents", {"defaults.access": ["claude-home"]})
    write_previous_run(
        project,
        "agents",
        "plan",
        "interrupted",
        sessions={"plan": "plan-1"},
        node_runs={"plan": 1},
    )
    claude_home = {"source": "/srv/claude-home", "mode": "rw", "home": "claude"}
    write_user_configuration(project, "podman", {"mounts": {"claude-home": claude_home}})
    assert main(["resume", "--interactive", "--print-command"]) == 0
    captured = capsys.readouterr()
    agents_path = project / RUN_STATE_DIR / "plan.take-over.claude"
    assert captured.out == (
        "the interactive session runs on the host: the access of node 'plan' does not apply\n"
        f"cd {project} && CLAUDE_CONFIG_DIR=/srv/claude-home claude"
        f' --agents "$(cat {agents_path})" --agent planner --model opus --effort high'
        " --resume plan-1\n"
    )
    assert captured.err == ""


@pytest.mark.parametrize(
    ("response", "exit_code", "stop_line", "error_output"),
    [
        pytest.param("", 0, "interrupted at plan · spent 0s\n", "", id="harness-exits-0"),
        pytest.param(
            "EXIT3",
            1,
            "interrupted at plan · spent 0s\n",
            "claude exited with code 3\n",
            id="harness-exits-3",
        ),
        pytest.param("RUNkill -TERM $PPID; while :; do sleep 0.1; done", 130, "", "", id="sigterm"),
    ],
)
def test_resume_interactive_exits_with_the_code_of_the_take_over(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    fake_claude: None,
    response: str,
    exit_code: int,
    stop_line: str,
    error_output: str,
) -> None:
    write_workflow(project, "agents")
    write_previous_run(
        project,
        "agents",
        "plan",
        "interrupted",
        sessions={"plan": "plan-1"},
        node_runs={"plan": 1},
    )
    queue_responses(project, response)
    assert main(["resume", "--interactive"]) == exit_code
    captured = capsys.readouterr()
    agents_path = project / RUN_STATE_DIR / "plan.take-over.claude"
    assert captured.out == (
        f'cd {project} && claude --agents "$(cat {agents_path})" --agent planner'
        f" --model opus --effort high --resume plan-1\n{stop_line}"
    )
    assert captured.err == error_output


@pytest.mark.parametrize(
    "print_command_options",
    [pytest.param(["--print-command"], id="print-command"), pytest.param([], id="start")],
)
def test_resume_interactive_refuses_a_rule_file_above_the_limit_of_agy(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    fake_agy: None,
    print_command_options: list[str],
) -> None:
    write_workflow(project, "agents", {"defaults.harness": "antigravity"})
    write_agent(project, "planner", "é" + "a" * 23_971)
    write_previous_run(
        project,
        "agents",
        "plan",
        "interrupted",
        sessions={"plan": "plan-1"},
        node_runs={"plan": 1},
    )
    run_state_entries = read_directory_bytes(project / RUN_STATE_DIR)
    assert main(["resume", "--interactive", *print_command_options]) == 2
    assert capsys.readouterr() == (
        "",
        "agent 'planner': the rule file has 24001 bytes, and agy reads at most 24000\n",
    )
    assert read_directory_bytes(project / RUN_STATE_DIR) == run_state_entries
    assert not (project / "agy-calls.txt").exists()


@pytest.mark.parametrize(
    "print_command_options",
    [pytest.param(["--print-command"], id="print-command"), pytest.param([], id="start")],
)
@pytest.mark.parametrize(
    ("options", "option_name"),
    [
        pytest.param(["--decision", "accept"], "--decision", id="decision"),
        pytest.param(["--feedback", "x"], "--feedback", id="feedback"),
    ],
)
def test_resume_interactive_refuses_a_decision_and_feedback_at_a_steer_node(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    print_command_options: list[str],
    options: list[str],
    option_name: str,
) -> None:
    write_workflow(project, "steer_agent")
    write_previous_run(
        project,
        "steer_agent",
        "ask-human",
        "steer",
        steer={"sender": "implement", "handoff": None},
        sessions={"implement": "implement-1"},
        node_runs={"implement": 1},
    )
    entries = read_run_state_and_run_records_bytes(project)
    assert main(["resume", "--interactive", *print_command_options, *options]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == f"the run is parked at steer node 'ask-human'; drop {option_name}\n"
    assert read_run_state_and_run_records_bytes(project) == entries


@pytest.mark.parametrize(
    "print_command_options",
    [pytest.param(["--print-command"], id="print-command"), pytest.param([], id="start")],
)
@pytest.mark.parametrize(
    "named_node", [pytest.param("ghost", id="name"), pytest.param("", id="empty-name")]
)
def test_resume_interactive_refuses_a_name_that_resume_would_not_enter(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    fake_claude: None,
    print_command_options: list[str],
    named_node: str,
) -> None:
    write_workflow(project, "agents")
    write_previous_run(
        project,
        "agents",
        "plan",
        "interrupted",
        sessions={"plan": "plan-1"},
        node_runs={"plan": 1},
    )
    entries = read_run_state_and_run_records_bytes(project)
    assert main(["resume", "--interactive", named_node, *print_command_options]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        f"resume would not enter node '{named_node}'; pass --interactive with one of plan\n"
    )
    assert read_run_state_and_run_records_bytes(project) == entries


def test_resume_passes_the_add_sub_and_set_options_in_command_line_order(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "value_names")
    write_previous_run(project, "value_names", "check", "failure")
    assert (
        main(
            [
                "resume",
                "--sub",
                "max_rounds=1",
                "--add",
                "budget.cost=10",
                "--set",
                "check.visits=0",
            ]
        )
        == 0
    )
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == (
        "check: pass\nchecks/lint: pass\nchecks: pass\nEND · spent Ns\n"
    )
    assert captured.err == ""
    [resume_event] = read_project_journal_events(project, "resume")
    assert resume_event["changed_values"] == {
        "max_rounds": 2,
        "budget.cost": 15,
        "check.visits": 0,
    }
    assert list(resume_event["changed_values"]) == ["max_rounds", "budget.cost", "check.visits"]


@pytest.mark.usefixtures("frozen_clock")
@pytest.mark.parametrize(
    ("arguments", "error_message"),
    [
        (["remove-run-records"], "the following arguments are required: --older-than"),
        (
            ["remove-run-records", "--older-than", "30x"],
            "argument --older-than: invalid duration '30x': "
            "expected seconds or a number with unit s, m, h, or d",
        ),
        (
            ["remove-run-records", "--older-than", "0"],
            "argument --older-than: invalid duration '0': must be positive",
        ),
    ],
    ids=["missing", "unknown-unit", "zero"],
)
def test_remove_run_records_refuses_a_missing_or_invalid_older_than(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    arguments: list[str],
    error_message: str,
) -> None:
    run_records_directory = build_default_run_records_directory()
    run_record = create_run_record("20200101T000000Z-x-0a0a", "default", run_records_directory)
    bytes_before = read_directory_bytes(run_records_directory)

    with pytest.raises(SystemExit) as excinfo:
        main(arguments)

    assert excinfo.value.code == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.splitlines()[-1] == (
        f"workgraph remove-run-records: error: {error_message}"
    )
    assert list_run_records(run_records_directory) == [run_record]
    assert read_directory_bytes(run_records_directory) == bytes_before


@pytest.mark.parametrize(
    "arguments",
    [["viz", "minimal"], ["viz", "--unicode", "minimal"]],
    ids=["default", "unicode-flag"],
)
def test_viz_prints_unicode_box_drawing_by_default_and_with_the_unicode_flag(
    minimal_project: Path, capsys: pytest.CaptureFixture[str], arguments: list[str]
) -> None:
    assert main(arguments) == 0
    captured = capsys.readouterr()
    output = captured.out
    assert not output.isascii()
    assert "check" in output
    assert captured.err == ""


def test_viz_renders_a_workflow_with_transition_entries(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "routed_review")
    assert main(["viz", "routed_review"]) == 0
    captured = capsys.readouterr()
    assert captured.out == ROUTED_REVIEW_VIZ_OUTPUT
    assert captured.err == ""


BUDGET_TRANSITIONS_VIZ_OUTPUT = """\
╭────────────────╮      pass        ┌────────────────┐              ┌────────────────┐     ┌────────────────┐    ┌────────────────┐
(   implement    )◄────────┬───────►│  find-commit   ├───────┬─────►┤      test      ├────►│   acceptance   │    │  budget.cost   │
╰────────┬───────╯         │        └────────┬───────┘    pass      └────────┬───────┘     └────────┬───────┘    └────────┬───────┘
         │             fail│                 │               │               ┆                      │                     ┆
         │                 │                 │               │               ┆                      │                     ┆
         │                 │                 │               │               ┆                      │                     ┆
         │                 ╰─────────────────┼───────────────╯               ┆       ╭──────────────┤                     ┆
         │                                   │                               ┆       │              │                     ┆
         │                                   │                               ┆       │              │                     ┆
         │                                   │                               ┆       │              │                     ┆
         │                                   │                               ┆       │              │                     ┆
         │                                   │                               ┆       │              │                     ┆
         │                                   │                               ┆       │              │                     ┆
         │                                   │                               ┆       │              │                     ┆
         │                                   │                               ┆       │              │                     ┆
         │                                   │                               ┆       │              │                     ┆
         │                                   │                               ┆       │              │                     ┆
         ├┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┼┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┼┄┄┄┄┄┄┄┼┄┄┄┄┄┄┄┄┄┄┄┄┄┄┼┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄╯
         │                                   │                               ┆       │              │
         │                                   │                               ┆       │              │
         ├─────────────────╮                 │                               ┆       │              │
         ▼                 │                 │                               ┆       │              │
 /──────────────\\          │                 │                               ┆       │              │
│  approve-more  │         │                 │                               ┆       │              │
 \\───────┬──────/          │                 ╰───────────────╮               ┆       │              │
         │                 │                                 │               ┆       │              │
         │                 │                                 │               ┆       │              │
         ├─────────────────┼────────────────╮                │               ┆       │              │
         │                 │                │                │               ┆       │              │
         │                 │                │                │               ┆       │              │
         │                 │                │                │               ┆       │              │
         │                 │                │                │               ┆       │              │
         │                 │                │                │               ┆       │              │
         │                 │                │                │               ┆       │              │
         │                 │                │reject          │               ┆       │              │
         │                 │                │                │               ┆       │              │
         │accept: otherwise│                │                │               ┆       │              │
         │                 │                │                │               ┆       │              │
         │                 │                │                │               ┆       │              │
         │                 │                │                │               ┆       │              │
         │                 │                │ ╭┄┄┄┄┄┄┄┄┄┄┄┄┄┄┼┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄╯       │              │
         ▼                 │     budget.visits▼              │                       │              │
┌────────────────┐         │        ┌────────────────┐       │                       │              │
│    CONTINUE    │         │        │    summary     │       │                       │              │
└────────────────┘         │        └────────┬───────┘       │                       │              │
                           │                 │               │                       │              │
                           │                 │               │                       │              │
    ╭─────────┬────────────┴─────────────────┤               │                       │              │
    │         │                              │               │                       │              │
    │         │                              │               │                       │              │
    │         │                              │               │                       │              │
╭───┼─────────┼──────────────────────────────╯               │                       │              │
│   │         │                                              │                       │              │
│   │     fail│                                              │                       │              │
fail│     ╭───┼──────────────────────────────────────────────┼───────────────────────╯              │
│   │     │   │                                              │                                      │
│   │     │   │                                              │                                      │
│   │   ╭─┼───┼──────────────────────────────────────────────┼──────────────────────────────────────╯
│   │ fail│   │                                              │
│   pass│ │   │                                              │
╰───┼─┬─┼─┼─┬pass────────────────────────────────────────────╯
  fail▼ ▼ ▼ ▼ ▼
┌────────────────┐
│      END       │
└────────────────┘
"""  # noqa: E501
BUDGET_TRANSITION_ENTRIES_VIZ_OUTPUT = """\
╭────────────────╮      pass        ┌────────────────┐                  ┌────────────────┐                ┌────────────────┐                ┌────────────────┐
(   implement    )◄────────┬───────►┤  find-commit   ├─────────┬───────►┤      test      ├───────────────►│   acceptance   │                │  budget.cost   │
╰────────┬───────╯         │        └────────────────┘      pass        └────────┬───────┘                └────────┬───────┘                └────────┬───────┘
         │             fail│                                   │                 ┆                                 │                                 │
         │                 │                                   │                 ┆                                 │                                 │
         │                 │                                   │                 ┆                                 │                                 │
         │                 ├───────────────────────────────────╯                 ┆       ╭─────────────────────────┤       ╭┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┤
         │                 │                                                     ┆       │                         │       ┆                         ┆
         │                 │                                                     ┆       │                         │       ┆                         ┆
         │                 │                                                     ┆       │                         │       ┆                         ┆
         │                 │                                                     ┆       │                         │       ┆                         ┆
         │                 │                                                     ┆       │                         │       ┆                         ┆
         │                 │                                                     ┆       │                         │       ┆                         ┆
         │                 │                                                     ┆       │                         │       ┆                         ┆
         │                 │                                                     ┆       │                         │       ┆                         ┆
         │                 │                                                     ┆       │                         │       ┆                         ┆
         │                 │                                                     ┆       │                         │       ┆                         ┆
         │       ╭┄┄┄┄┄┄┄┄┄┼┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┼┄┄┄┄┄┄┄┼┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┼┄┄┄┄┄┄┄╯                         ┆
         │       ┆         │                                                     ┆       │                         │                                 ┆
         │       ┆         │                                                     ┆       │                         │                                 ┆
         │       ┆         │                 ╭┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┼┄┄┄┄┄┄┄┼┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┼┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄╯
         │       ┆         │                 ┆                                   ┆       │                         │
         │       ┆         │  spent_cost < 50┆                                   ┆       │                         │
 otherwise┬──────┴─────────┼┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┼┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄╯       │                         │
        ▼budget.visits     │                 ▼                                           │                         │
┌────────────────┐     reject        /──────────────\\                                    │                         │
│    summary     │◄────────┼────────┤  approve-more  │                                   │                         │
└──────────┬─┬───┘         │         \\───────┬──────/                                    │                         │
           │ │             │                 │                                           │                         │
           │ │             │                 │                                           │                         │
     ╭─────┼─┼─────────────┤                 │                                           │                         │
     │     │ │             │                 │                                           │                         │
     │     │ │             │                 │                                           │                         │
     │ pass│ │             │                 │                                           │                         │
 fail│   ╭─┼─┼─────────────┼─────────────────┼───────────────────────────────────────────╯                         │
     │   │ │ │             │accept: otherwise│                                                                     │
     fail│ │ │             │                 │                                                                     │
     │ ╭─fail┼─────────────┼─────────────────┼─────────────────────────────────────────────────────────────────────╯
   pass▼ ▼ ▼ ▼             │                 ▼
┌────────────────┐  fail   │        ┌────────────────┐
│      END       │◄────────╯        │    CONTINUE    │
└────────────────┘                  └────────────────┘
"""  # noqa: E501


@pytest.mark.parametrize(
    ("overrides", "expected_output"),
    [
        pytest.param({}, BUDGET_TRANSITIONS_VIZ_OUTPUT, id="target-string"),
        pytest.param(
            {
                "budget.transitions.cost": [
                    {"when": "spent_cost < 50", "to": "approve-more"},
                    {"to": "summary"},
                ]
            },
            BUDGET_TRANSITION_ENTRIES_VIZ_OUTPUT,
            id="transition-entries",
        ),
    ],
)
def test_viz_renders_a_workflow_with_budget_transitions(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    overrides: dict[str, object],
    expected_output: str,
) -> None:
    write_workflow(project, "budget_transitions", overrides)
    assert main(["viz", "budget_transitions"]) == 0
    captured = capsys.readouterr()
    assert captured.out == expected_output
    assert captured.err == ""


STEER_VIZ_OUTPUT = """\
╭─────────────────────────╮
(          first          )
╰────────────┬────────────╯
             │
             │
             ├───────────────────────────────╮fail
         pass│                               │
             ▼                               ▼
┌─────────────────────────┐pass ┌─────────────────────────┐
│           END           │◄────┤          check          │
└─────────────────────────┘     └────────────┬────────────┘
                                             │
                                             │
             ╭───────────────────────────────╯
         fail│
             ▼
╭────────────◯────────────╮
│        ask-human        │
╰────────────◯────────────╯
"""
STEER_VIZ_ASCII_OUTPUT = """\
+-------------------------+
(          first          )
+-------------------------+
             |
             |
             +-------------------------------+fail
         pass|                               |
             v                               v
+-------------------------+pass +-------------------------+
|           END           |<----|          check          |
+-------------------------+     +-------------------------+
                                             |
                                             |
             +-------------------------------+
         fail|
             v
+------------O------------+
|        ask-human        |
+------------O------------+
"""


@pytest.mark.parametrize(
    ("arguments", "expected_output"),
    [
        pytest.param(["viz", "steer"], STEER_VIZ_OUTPUT, id="unicode"),
        pytest.param(["viz", "--ascii", "steer"], STEER_VIZ_ASCII_OUTPUT, id="ascii"),
    ],
)
def test_viz_renders_a_workflow_with_a_steer_node(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    arguments: list[str],
    expected_output: str,
) -> None:
    write_workflow(project, "steer")
    assert main(arguments) == 0
    captured = capsys.readouterr()
    assert captured.out == expected_output
    assert captured.err == ""


def test_viz_ascii_prints_ascii_only(
    minimal_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["viz", "--ascii", "minimal"]) == 0
    captured = capsys.readouterr()
    output = captured.out
    assert output.isascii()
    assert "check" in output
    assert captured.err == ""


def test_viz_mermaid_prints_the_mermaid_source(
    minimal_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["viz", "--mermaid", "minimal"]) == 0
    captured = capsys.readouterr()
    assert captured.out == MINIMAL_MERMAID
    assert captured.err == ""


def test_viz_falls_back_to_the_invocation_level(
    minimal_project: Path, target_directory: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["--directory", str(target_directory), "viz", "--mermaid", "minimal"]) == 0
    captured = capsys.readouterr()
    assert captured.out == MINIMAL_MERMAID
    assert captured.err == ""


def test_viz_of_a_missing_workflow_names_the_three_levels(
    project: Path, target_directory: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["--directory", str(target_directory), "viz", "missing"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        "workflow 'missing' not found in a .workgraph/workflows directory of the target"
        " directory, the invocation directory, or the home directory\n"
    )


def test_viz_keeps_the_diagram_within_a_narrow_terminal(
    minimal_project: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("COLUMNS", "12")
    assert main(["viz", "minimal"]) == 0
    captured = capsys.readouterr()
    assert max(len(line) for line in captured.out.splitlines()) <= 12
    assert captured.err == ""


def test_viz_widens_the_diagram_on_a_wide_terminal(
    minimal_project: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("COLUMNS", "200")
    assert main(["viz", "minimal"]) == 0
    captured = capsys.readouterr()
    assert max(len(line) for line in captured.out.splitlines()) > 12
    assert captured.err == ""


def test_list_workflows_prints_nothing_when_no_level_holds_a_workflow(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["list-workflows"]) == 0
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "")


def test_list_workflows_prints_errors_descriptions_and_bare_headers(
    project: Path, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow_text(project, "build", "start = \n")
    write_workflow(
        project, "described", {"description": "First line.\nSecond line.\n"}, workflow_name="wg"
    )
    write_workflow(home, "minimal", workflow_name="wg_codex")
    write_workflow(home, "minimal", workflow_name="wg-eco")
    assert main(["list-workflows"]) == 0
    captured = capsys.readouterr()
    lines = captured.out.splitlines()
    assert len(lines) == 7
    assert lines[0] == f"build  target  {build_workflow_file_path(project, 'build')}"
    assert lines[1].startswith("    error: build: invalid TOML: ")
    assert lines[2:] == [
        f"wg  target  {build_workflow_file_path(project, 'wg')}",
        "    First line.",
        "    Second line.",
        f"wg-eco  home  {build_workflow_file_path(home, 'wg-eco')}",
        f"wg_codex  home  {build_workflow_file_path(home, 'wg_codex')}",
    ]
    assert captured.err == ""


def test_list_workflows_strips_blank_lines_around_the_description(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project,
        "described",
        {"description": "\n  \nFirst line.\nSecond line.\n\n"},
        workflow_name="wg",
    )
    assert main(["list-workflows"]) == 0
    captured = capsys.readouterr()
    assert captured.out.splitlines() == [
        f"wg  target  {build_workflow_file_path(project, 'wg')}",
        "    First line.",
        "    Second line.",
    ]
    assert captured.err == ""


def test_list_workflows_prints_only_the_header_for_a_blank_description(
    project: Path, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "described", {"description": "  \n\n"}, workflow_name="wg")
    write_workflow(home, "minimal", workflow_name="wg-eco")
    assert main(["list-workflows"]) == 0
    captured = capsys.readouterr()
    assert captured.out.splitlines() == [
        f"wg  target  {build_workflow_file_path(project, 'wg')}",
        f"wg-eco  home  {build_workflow_file_path(home, 'wg-eco')}",
    ]
    assert captured.err == ""


def test_list_workflows_reports_a_failed_validation_rule_and_returns_zero(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "minimal", {"start": None}, workflow_name="bad")
    assert main(["list-workflows"]) == 0
    captured = capsys.readouterr()
    assert captured.out.splitlines() == [
        f"bad  target  {build_workflow_file_path(project, 'bad')}",
        "    error: bad: missing top-level 'start'",
    ]
    assert captured.err == ""


def test_list_workflows_lists_a_workflow_of_the_current_directory_once_as_target(
    minimal_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["list-workflows"]) == 0
    captured = capsys.readouterr()
    assert captured.out == (
        f"minimal  target  {build_workflow_file_path(minimal_project, 'minimal')}\n"
    )
    assert captured.err == ""


@pytest.mark.parametrize("level_index", [0, 1, 2], ids=["target", "invocation", "home"])
def test_list_workflows_prints_the_label_and_the_real_path_of_the_file_run_uses(
    project: Path,
    home: Path,
    target_directory: Path,
    capsys: pytest.CaptureFixture[str],
    level_index: int,
) -> None:
    levels = [
        ("target", target_directory, "Target description."),
        ("invocation", project, "Invocation description."),
        ("home", home, "Home description."),
    ]
    for _, base_directory, description in levels[level_index:]:
        write_workflow(
            base_directory, "described", {"description": description}, workflow_name="demo"
        )
    assert main(["--directory", str(target_directory), "list-workflows"]) == 0
    captured = capsys.readouterr()
    label, base_directory, description = levels[level_index]
    assert captured.out == (
        f"demo  {label}  {build_workflow_file_path(base_directory, 'demo')}\n    {description}\n"
    )
    assert captured.err == ""


def test_list_workflows_styles_the_label_and_the_path_on_a_terminal(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    write_workflow(project, "described", {"description": "Described."}, workflow_name="wg")
    monkeypatch.setenv("FORCE_COLOR", "1")
    assert main(["list-workflows"]) == 0
    captured = capsys.readouterr()
    assert captured.out.splitlines() == [
        f"wg  \x1b[38;5;248mtarget  {build_workflow_file_path(project, 'wg')}\x1b[0m",
        "    Described.",
    ]
    assert captured.err == ""


def test_status_without_a_run_exits_with_an_error(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["status"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "no run in .\n"


def test_status_reports_a_run_in_progress_before_its_first_node_run(
    project: Path,
    frozen_clock: None,
    capsys: pytest.CaptureFixture[str],
    hold_run_lock: RunLockHolder,
) -> None:
    write_state(
        project, workflow="loop", input="i", node="check", run_record=str(create_run_record())
    )
    started = (FROZEN_NOW - timedelta(seconds=3)).isoformat(timespec="seconds")
    append_events(project, {"event": "run", "time": started, "start": "check"})
    hold_run_lock(project)
    assert main(["status"]) == 0
    captured = capsys.readouterr()
    assert captured.out == "running check 3s… · spent 0s\n"
    assert captured.err == ""


@pytest.mark.parametrize(
    ("node_name", "stop_reason", "expected_output"),
    [
        pytest.param(
            "approve",
            "gate",
            "parked at approve: Ship it? · spent 0s\n"
            "decisions: accept, reject (--feedback)\nNo review material.\nspent time: 0 s\n",
            id="parked",
        ),
        pytest.param("END", "end", "END · spent 0s\n", id="end"),
    ],
)
def test_status_prints_the_report_of_a_stopped_run_while_a_process_holds_the_lock(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    hold_run_lock: RunLockHolder,
    node_name: str,
    stop_reason: str,
    expected_output: str,
) -> None:
    write_workflow(project, "gated")
    write_previous_run(project, "gated", node_name, stop_reason)
    hold_run_lock(project)
    assert main(["status"]) == 0
    captured = capsys.readouterr()
    assert captured.out == expected_output
    assert captured.err == ""


def test_status_reports_a_resumed_run_in_progress_after_an_earlier_stop(
    project: Path,
    frozen_clock: None,
    capsys: pytest.CaptureFixture[str],
    hold_run_lock: RunLockHolder,
) -> None:
    write_state(
        project, workflow="loop", input="i", node="check", run_record=str(create_run_record())
    )
    started = (FROZEN_NOW - timedelta(seconds=3)).isoformat(timespec="seconds")
    append_events(
        project,
        {"event": "run", "time": started, "start": "check"},
        {"event": "stop", "time": started, "reason": "failure", "node": "check"},
        {"event": "resume", "time": started},
    )
    hold_run_lock(project)
    assert main(["status"]) == 0
    captured = capsys.readouterr()
    assert captured.out == "running check 3s… · spent 0s\n"
    assert captured.err == ""


def test_status_prints_the_branches_of_a_run_in_progress(
    project: Path,
    frozen_clock: None,
    capsys: pytest.CaptureFixture[str],
    hold_run_lock: RunLockHolder,
) -> None:
    write_record(project, FOUR_REVIEWS_RESUMED_EVENTS, {"review"})
    write_state(
        project,
        workflow="agent_reviews",
        input="issue #9",
        node="review",
        spent_time=450,
        spent_cost=16.0,
    )
    hold_run_lock(project)
    assert main(["status"]) == 0
    captured = capsys.readouterr()
    assert captured.out == (
        "running review#2 30s… · spent 7m30s · $16.00\n"
        "branch standards-review: pass\n"
        "branch test-review: pass\n"
        "branch spec-review: running spec-review#3 30s…\n"
        "branch overengineering-review: running overengineering-review#2 30s…\n"
    )
    assert captured.err == ""


def build_stale_review_events() -> list[dict[str, Any]]:
    """Build the journal of a park after a review that standards-review ends as stale."""
    events = [
        build_event("run", -390, workflow="agent_reviews", input="issue #9", start="review"),
        build_start_event("review#1", -90, kind="map"),
    ]
    for node_name, first_node, outcome, target in (
        ("spec-review", "spec-review", "pass", "validate-spec-review"),
        ("validate-spec-review", "spec-review", "pass", "END"),
        ("standards-review", "standards-review", "stale", "END"),
        ("overengineering-review", "overengineering-review", "pass", "END"),
        ("test-review", "test-review", "pass", "END"),
    ):
        events.append(build_branch_start_event(f"{node_name}#1", -90, first_node, kind="agent"))
        events.append(
            build_branch_end_event(
                f"{node_name}#1", -30, first_node, outcome=outcome, target=target
            )
        )
    events.append(build_end_event("review#1", 0, outcome="stale", target="ask-human"))
    events.append(build_event("stop", 0, reason="steer", node="ask-human"))
    return events


def test_status_prints_the_branches_of_a_stopped_run_and_changes_no_file(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "agent_reviews")
    write_user_configuration(project, "unknown_top_level_key")
    write_record(project, build_stale_review_events(), {"review"})
    write_state(
        project,
        workflow="agent_reviews",
        input="issue #9",
        node="ask-human",
        stopped="steer",
        steer={"sender": "review", "handoff": None},
        handoff=["review", "standards-review: stale"],
        sessions={
            "spec-review": "spec-1",
            "standards-review": "standards-1",
            "overengineering-review": "over-1",
            "test-review": "test-1",
        },
        spent_time=450,
        spent_cost=16.0,
    )
    files_before = read_run_state_and_run_records_bytes(project)
    assert main(["status"]) == 0
    captured = capsys.readouterr()
    assert captured.out == (
        "parked at ask-human from review: Remove the cause that the handoff names, then resume."
        " · spent 7m30s · $16.00\n"
        "branch spec-review: pass, resume starts spec-review\n"
        "branch standards-review: stale, resume starts standards-review\n"
        "branch overengineering-review: pass, resume starts overengineering-review\n"
        "branch test-review: pass, resume starts test-review\n"
        "take-over: spec-review, standards-review, overengineering-review, test-review\n"
        "Review material from review:\n"
        "standards-review: stale\n"
        "spent time: 450 s\n"
    )
    assert captured.err == ""
    assert read_run_state_and_run_records_bytes(project) == files_before


def test_status_reports_a_run_at_end_without_its_workflow_file(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_state(
        project,
        workflow="loop",
        node="END",
        run_record=str(create_run_record()),
        spent_time=3725,
        spent_cost=0.5,
    )
    assert main(["status"]) == 0
    captured = capsys.readouterr()
    assert captured.out == "END · spent 1h02m · $0.50\n"
    assert captured.err == ""


def test_status_styles_the_stop_line_on_a_terminal(
    project: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    write_state(project, workflow="loop", node="END", run_record=str(create_run_record()))
    monkeypatch.setenv("FORCE_COLOR", "1")
    assert main(["status"]) == 0
    captured = capsys.readouterr()
    assert captured.out == "\x1b[32mEND\x1b[0m\x1b[38;5;248m · spent 0s\x1b[0m\n"
    assert captured.err == ""


def test_status_prints_the_stop_line_plain_with_no_color(
    project: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    write_state(project, workflow="loop", node="END", run_record=str(create_run_record()))
    monkeypatch.setenv("FORCE_COLOR", "1")
    monkeypatch.setenv("NO_COLOR", "1")
    assert main(["status"]) == 0
    captured = capsys.readouterr()
    assert captured.out == "END · spent 0s\n"
    assert captured.err == ""


@pytest.mark.parametrize(
    ("workflow_name", "node_name", "stop_reason", "state_fields", "expected_output"),
    [
        (
            "broken",
            "check",
            "failure",
            {"reason": "node 'check': spawn failure"},
            "failure at check · spent 0s\nnode 'check': spawn failure\nspent time: 0 s\n",
        ),
        (
            "gated",
            "approve",
            "gate",
            {},
            "parked at approve: Ship it? · spent 0s\ndecisions: accept, reject (--feedback)\n"
            "No review material.\nspent time: 0 s\n",
        ),
        (
            "gated",
            "approve",
            "budget",
            {"reason": "node 'check': budget.time_soft of 1 s reached"},
            "budget at approve · spent 0s\nnode 'check': budget.time_soft of 1 s reached\n"
            "spent time: 0 s\n",
        ),
        (
            "steer",
            "ask-human",
            "steer",
            {"steer": {"sender": "check", "handoff": None}, "handoff": ["check", "Check failed."]},
            "parked at ask-human from check: Fix it, then resume. · spent 0s\n"
            "Review material from check:\nCheck failed.\nspent time: 0 s\n",
        ),
    ],
    ids=["failure", "gate", "budget-at-a-gate-node", "steer"],
)
def test_status_reports_the_stop_reason(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    workflow_name: str,
    node_name: str,
    stop_reason: str,
    state_fields: dict[str, Any],
    expected_output: str,
) -> None:
    write_workflow(project, workflow_name)
    write_previous_run(project, workflow_name, node_name, stop_reason, **state_fields)
    assert main(["status"]) == 0
    captured = capsys.readouterr()
    assert captured.out == expected_output
    assert captured.err == ""


def test_status_shows_the_review_material_of_a_parked_run(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "gated_agents")
    write_previous_run(
        project, "gated_agents", "approve", "gate", handoff=["plan", "Split the work in two."]
    )
    assert main(["status"]) == 0
    captured = capsys.readouterr()
    assert captured.out == (
        "parked at approve: Ship the plan? · spent 0s\ndecisions: accept, reject (--feedback)\n"
        "Review material from plan:\nSplit the work in two.\nspent time: 0 s\n"
    )
    assert captured.err == ""


def test_status_prints_no_decisions_line_when_the_workflow_file_declares_the_parked_node_as_another_kind(
    parked_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        parked_project,
        "gated",
        {
            "nodes.approve": {
                "command": "true",
                "outcomes": PASS_AND_FAIL_OUTCOME_ENTRIES,
                "transitions": {"pass": "END", "fail": "END"},
            }
        },
    )
    assert main(["status"]) == 0
    captured = capsys.readouterr()
    assert captured.out == (
        "parked at approve: None · spent 0s\nNo review material.\nspent time: 0 s\n"
    )
    assert captured.err == ""


def test_status_refuses_a_stopped_run_whose_node_the_workflow_file_does_not_declare(
    parked_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(parked_project, "minimal", workflow_name="gated")
    entries_before = read_run_state_and_run_records_bytes()
    assert main(["status"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        "gated: the workflow declares no node 'approve', which the stopped run needs;"
        " restore the node in the workflow file\n"
    )
    assert read_run_state_and_run_records_bytes() == entries_before


def test_status_reports_an_interrupted_run(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # No held lock and no stop event: the process died between events.
    write_workflow(project, "loop")
    LOCK_FILE.touch()
    write_state(
        project,
        workflow="loop",
        input="i",
        node="check",
        spent_time=3725,
        spent_cost=0.5,
        run_record=str(create_run_record()),
    )
    append_events(project, {"event": "run", "time": "2026-08-30T10:00:00+00:00", "start": "check"})
    assert main(["status"]) == 0
    captured = capsys.readouterr()
    assert captured.out == "interrupted at check · spent 1h02m · $0.50\nspent time: 3725 s\n"
    assert captured.err == ""


def test_status_reports_an_interrupted_run_without_a_journal(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "loop")
    write_state(
        project, workflow="loop", input="i", node="check", run_record=str(create_run_record())
    )
    assert main(["status"]) == 0
    captured = capsys.readouterr()
    assert captured.out == "interrupted at check · spent 0s\nspent time: 0 s\n"
    assert captured.err == ""


def test_status_reports_an_interruption_when_the_journal_holds_no_stop_event(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "loop")
    write_state(
        project,
        workflow="loop",
        input="i",
        node="check",
        stopped="failure",
        run_record=str(create_run_record()),
    )
    append_events(project, {"event": "run", "time": "2026-08-30T10:00:00+00:00", "start": "check"})
    assert main(["status"]) == 0
    captured = capsys.readouterr()
    assert captured.out == "interrupted at check · spent 0s\nspent time: 0 s\n"
    assert captured.err == ""


def test_status_reports_a_handled_interrupt_with_the_spent_time(
    minimal_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_previous_run(minimal_project, "minimal", "check", "interrupted", spent_time=1)
    assert main(["status"]) == 0
    captured = capsys.readouterr()
    assert captured.out == "interrupted at check · spent 1s\nspent time: 1 s\n"
    assert captured.err == ""


def test_status_reports_a_budget_stop_with_the_time_limits(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "soft_with_hard_limit")
    write_previous_run(
        project,
        "soft_with_hard_limit",
        "wait",
        "budget",
        reason="node 'wait': soft time limit of 0.1 s reached",
        spent_time=0.2,
        budget={"time_soft": 0.1, "time_hard": 3600},
    )
    assert main(["status"]) == 0
    captured = capsys.readouterr()
    assert captured.out == (
        "budget at wait · spent 0s\nnode 'wait': soft time limit of 0.1 s reached\n"
        "spent time: 0 s\nsoft limit: 0.1 s\nhard limit: 3600 s\n"
    )
    assert captured.err == ""


def test_status_reports_a_cost_stop_with_the_limits(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "cost_with_time_limit")
    write_previous_run(
        project,
        "cost_with_time_limit",
        "build",
        "budget",
        reason="node 'build': cost limit of 1 USD reached",
        spent_time=12,
        spent_cost=1.5,
        budget={"cost": 1.25, "time_soft": 60},
    )
    assert main(["status"]) == 0
    captured = capsys.readouterr()
    assert captured.out == (
        "budget at build · spent 12s · $1.50\nnode 'build': cost limit of 1 USD reached\n"
        "spent time: 12 s\nsoft limit: 60 s\nspent cost: 1.50 USD\ncost limit: 1.25 USD\n"
    )
    assert captured.err == ""


def test_status_of_a_parked_run_reports_the_cost_limit_after_a_fallback(
    dev_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_record(dev_project, FALLBACK_EVENTS, {"checks"})
    write_state(dev_project, node="ship", spent_time=3770, spent_cost=2.27, budget={"cost": 1})
    assert main(["status"]) == 0
    captured = capsys.readouterr()
    assert captured.out == (
        "parked at ship: Ship it? · spent 1h02m · $2.27\ndecisions: accept, reject (--feedback)\nNo review material.\n"
        "spent time: 3770 s\nspent cost: 2.27 USD\ncost limit: 1 USD\n"
    )
    assert captured.err == ""


def test_status_prints_the_limits_and_each_variable_of_the_run_state(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "value_names")
    write_previous_run(
        project,
        "value_names",
        "check",
        "budget",
        budget={"time_soft": 3, "cost": 15},
        variables={"rounds": 1, "extra": 3},
    )
    assert main(["status"]) == 0
    captured = capsys.readouterr()
    assert captured.out == (
        "budget at check · spent 0s\nspent time: 0 s\nsoft limit: 3 s\n"
        "spent cost: 0.00 USD\ncost limit: 15 USD\nvariable rounds: 1\nvariable extra: 3\n"
    )
    assert captured.err == ""


def test_status_prints_each_visit_budget_with_the_visit_count_of_its_node_after_the_variables(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "value_names")
    write_previous_run(
        project,
        "value_names",
        "check",
        "failure",
        variables={"rounds": 1},
        visit_budgets={"test": 3, "lint": 2},
        visits={"test": 3},
    )
    assert main(["status"]) == 0
    captured = capsys.readouterr()
    assert captured.out == (
        "failure at check · spent 0s\nspent time: 0 s\nvariable rounds: 1\n"
        "visit budget test: 3 of 3\nvisit budget lint: 0 of 2\n"
    )
    assert captured.err == ""


def test_a_missing_agent_definition_refuses_status_on_a_stopped_run(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "agents")
    remove_agent(project, "planner")
    write_previous_run(project, "agents", "plan", "failure")
    assert main(["status"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        "agents: node 'plan': agent definition 'planner' not found in .workgraph/agents"
        " of the target directory, the invocation directory, or the home directory\n"
    )


def test_status_honors_the_directory_flag(
    project: Path, target_directory: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(target_directory, "gated")
    write_previous_run(target_directory, "gated", "approve", "gate")
    assert main(["--directory", str(target_directory), "status"]) == 0
    captured = capsys.readouterr()
    assert captured.out == (
        "parked at approve: Ship it? · spent 0s\n"
        "decisions: accept, reject (--feedback)\nNo review material.\nspent time: 0 s\n"
    )
    assert captured.err == ""


def test_run_prints_a_progress_line_per_node_run_and_the_stop_line(
    minimal_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["run", "minimal", "input"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: pass\nEND · spent Ns\n"
    assert captured.err == ""


def test_run_of_an_unknown_workflow_exits_with_an_error(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["run", "ghost", "input"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        "workflow 'ghost' not found in a .workgraph/workflows directory of the target"
        " directory, the invocation directory, or the home directory\n"
    )
    assert not RUN_STATE_DIR.exists()
    assert not LOCK_FILE.exists()
    assert list_run_records() == []


def test_run_is_refused_while_a_run_is_in_progress(
    minimal_project: Path, capsys: pytest.CaptureFixture[str], hold_run_lock: RunLockHolder
) -> None:
    hold_run_lock(minimal_project)
    assert main(["run", "minimal", "input"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "a run is already in progress in .\n"


def test_run_is_refused_on_a_stopped_run(
    stopped_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["run", "minimal", "input"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        "a run is stopped at check; resume it, or pass --discard to start a new run\n"
    )


def test_run_with_discard_starts_a_new_run_on_a_stopped_run(
    stopped_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["run", "--discard", "minimal", "input"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: pass\nEND · spent Ns\n"
    assert captured.err == ""


def test_resume_without_a_run_exits_with_an_error(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["resume"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ("no run state at .workgraph/run-state/state.json; nothing to resume\n")


def test_resume_runs_a_stopped_run_to_end(
    stopped_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["resume"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: pass\nEND · spent Ns\n"
    assert captured.err == ""


@pytest.mark.parametrize(
    ("arguments", "error_line"),
    [
        (
            ["resume", "--decision", "drpo"],
            "the run stopped at node 'check', not at a gate; drop --decision",
        ),
    ],
    ids=["decision"],
)
def test_resume_refuses_flags_that_do_not_fit_a_stopped_run(
    stopped_project: Path,
    capsys: pytest.CaptureFixture[str],
    arguments: list[str],
    error_line: str,
) -> None:
    assert main(arguments) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == f"{error_line}\n"


@pytest.mark.parametrize(
    ("arguments", "error_line"),
    [
        (
            ["resume", "--decision", "accept", "--feedback", "Split it."],
            "--decision accept does not take --feedback",
        ),
        (
            ["resume", "--decision", "accept", "--instruction", "Use tabs."],
            "the accept transition of gate 'approve' targets END; drop --instruction",
        ),
    ],
    ids=["feedback-with-accept", "instruction-into-end"],
)
def test_resume_refuses_flags_that_do_not_fit_a_parked_run(
    parked_project: Path,
    capsys: pytest.CaptureFixture[str],
    arguments: list[str],
    error_line: str,
) -> None:
    assert main(arguments) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == f"{error_line}\n"


@pytest.mark.parametrize("command", ["status", "resume"])
def test_a_malformed_run_state_exits_with_an_error(
    project: Path, capsys: pytest.CaptureFixture[str], command: str
) -> None:
    STATE_FILE.parent.mkdir(parents=True)
    STATE_FILE.write_text("")
    assert main([command]) == 1
    assert capsys.readouterr() == ("", EMPTY_STATE_ERROR)


def test_run_with_podman_sandboxing_needs_podman_on_path(
    minimal_project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_user_configuration(minimal_project, "podman")
    empty_path_directory = tmp_path / "empty-path"
    empty_path_directory.mkdir()
    monkeypatch.setenv("PATH", str(empty_path_directory))
    assert main(["run", "minimal", "input"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == 'sandboxing "podman" needs podman on PATH\n'


def test_run_with_a_failed_start_check_keeps_the_run_state_and_the_run_records(
    minimal_project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    podman_image_store: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_user_configuration(minimal_project, "podman")
    write_previous_run(minimal_project, "minimal", "END")
    install_failing_podman(tmp_path, monkeypatch, "info")
    entries_before_run = read_run_state_and_run_records_bytes()
    assert main(["run", "minimal", "input"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        "cannot find the default seccomp profile: podman info exited with code 125\n"
    )
    assert read_run_state_and_run_records_bytes() == entries_before_run


def test_resume_with_a_failed_start_check_keeps_the_run_state_and_the_run_records(
    stopped_project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    podman_image_store: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_user_configuration(stopped_project, "podman")
    install_failing_podman(tmp_path, monkeypatch, "info")
    entries_before_resume = read_run_state_and_run_records_bytes()
    assert main(["resume"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        "cannot find the default seccomp profile: podman info exited with code 125\n"
    )
    assert read_run_state_and_run_records_bytes() == entries_before_resume


def test_run_with_an_invalid_configuration_file_exits_with_an_error(
    minimal_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    configuration_path = write_user_configuration(minimal_project, "unknown_top_level_key")
    assert main(["run", "minimal", "input"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == f"{configuration_path}: unknown key 'editor'\n"
    assert not RUN_STATE_DIR.exists()
    assert LOCK_FILE.exists()
    assert list_run_records() == []


def test_run_with_a_failing_prepare_command_exits_with_an_error(
    home: Path, minimal_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    script = install_prepare_command(home, "exit 3")
    assert main(["run", "minimal", "input"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == f"the prepare command {script} exited with code 3\n"
    assert list_run_records() == []


@pytest.mark.parametrize("signal_name", ["INT", "TERM", "HUP"])
def test_a_signal_during_the_prepare_command_ends_its_processes_and_releases_the_lock(
    home: Path,
    minimal_project: Path,
    capsys: pytest.CaptureFixture[str],
    pid_files_to_kill: list[Path],
    signal_name: str,
) -> None:
    install_prepare_command(
        home,
        "setsid sh -c 'echo $$ > child.part; mv child.part child.pid; exec sleep 60' &\n"
        "while [ ! -f child.pid ]; do sleep 0.01; done\n"
        f"echo $$ > prepare.pid\nkill -{signal_name} $PPID\nwait",
    )
    pid_files = [minimal_project / "prepare.pid", minimal_project / "child.pid"]
    pid_files_to_kill.extend(pid_files)
    signal.signal(signal.SIGHUP, signal.SIG_DFL)

    exit_code = main(["run", "minimal", "input"])

    assert exit_code == 130
    assert capsys.readouterr() == ("", "")
    for pid_file in pid_files:
        wait_until_process_group_ends(int(pid_file.read_text()))
    assert not is_run_lock_held(minimal_project)
    assert list_run_records() == []


def test_resume_with_an_invalid_configuration_file_keeps_the_run_state_and_the_run_records(
    stopped_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    configuration_path = write_user_configuration(stopped_project, "unknown_top_level_key")
    entries_before_resume = read_run_state_and_run_records_bytes()
    assert main(["resume"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == f"{configuration_path}: unknown key 'editor'\n"
    assert read_run_state_and_run_records_bytes() == entries_before_resume


@pytest.mark.parametrize(
    ("workflow_name", "overrides", "exit_code", "expected_output", "expected_error"),
    [
        (
            "broken",
            None,
            2,
            "check: failure\nfailure at check · spent Ns\n",
            "node 'check': spawn failure: [Errno 2] No such file or directory:"
            " 'workgraph-no-such-cmd'\n",
        ),
        (
            "gated",
            None,
            4,
            "check: pass\napprove: parked\nparked at approve: Ship it? · spent Ns\n"
            "decisions: accept, reject (--feedback)\n"
            "No review material.\n",
            "",
        ),
        (
            "soft",
            None,
            5,
            "wait: pass\nwait: budget\nbudget at wait · spent Ns\n",
            "node 'wait': budget.time_soft of 0.1 s reached\n",
        ),
    ],
    ids=["failure", "park", "budget"],
)
def test_every_stop_exits_with_its_code_and_ends_on_the_stop_line(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    workflow_name: str,
    overrides: dict[str, object] | None,
    exit_code: int,
    expected_output: str,
    expected_error: str,
) -> None:
    write_workflow(project, workflow_name, overrides)
    assert main(["run", workflow_name, "input"]) == exit_code
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == expected_output
    assert captured.err == expected_error


def test_run_honors_the_directory_flag(
    project: Path, target_directory: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(target_directory, "minimal")
    assert main(["--directory", str(target_directory), "run", "minimal", "input"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: pass\nEND · spent Ns\n"
    assert captured.err == ""
    assert read_project_state(target_directory)["node"] == "END"


def test_resume_honors_the_directory_flag(
    project: Path, target_directory: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["--directory", str(target_directory), "resume"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        f"no run state at {target_directory}/.workgraph/run-state/state.json; nothing to resume\n"
    )


def test_show_node_prints_an_ended_agent_node_run(
    dev_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_record(dev_project, TEST_2_ENDED_EVENTS, {"checks"})
    assert main(["show-node", "plan#1"]) == 0
    captured = capsys.readouterr()
    assert captured.out == PLAN_1_NODE_RUN_OUTPUT
    assert captured.err == ""


def test_show_node_raw_prints_the_stream_json_file_unchanged(
    dev_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    stdout = PLAN_STDOUT + "partial\r\t"
    write_record(dev_project, TEST_2_ENDED_EVENTS, {"checks"}, {"plan#1.stdout": stdout})
    assert main(["show-node", "--raw", "plan#1"]) == 0
    captured = capsys.readouterr()
    # The stdout section holds the file and one newline that the file lacks.
    assert captured.out == PLAN_1_NODE_RUN_OUTPUT.replace(PLAN_TRANSCRIPT, stdout + "\n")
    assert captured.err == ""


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
                "test#2",
                102,
                outcome="pass",
                tone="neutral",
                handoff="Green.",
                map="checks",
                cost=0.75,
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


def test_show_journal_lists_every_event_with_its_local_time(
    dev_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_record(dev_project, ENDED_EVENTS, {"checks"})
    assert main(["show-journal"]) == 0
    captured = capsys.readouterr()
    assert captured.out == JOURNAL_ENDED_OUTPUT
    assert captured.err == ""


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
    captured = capsys.readouterr()
    assert captured.out == "".join(JOURNAL_ENDED_OUTPUT.splitlines(keepends=True)[:13])
    assert captured.err == ""


def test_show_journal_until_end_follows_through_a_park(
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
    captured = capsys.readouterr()
    assert captured.out == JOURNAL_ENDED_OUTPUT
    assert captured.err == ""


def test_show_journal_graph_draws_the_chain_with_costs_and_the_header(
    dev_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_record(dev_project, ENDED_EVENTS, {"checks"})
    assert main(["show-journal", "--graph"]) == 0
    captured = capsys.readouterr()
    assert captured.out == GRAPH_ENDED_OUTPUT
    assert "\x1b" not in captured.out
    assert captured.err == ""


@pytest.mark.parametrize("follow_flag", ["--follow", "--until-end"])
def test_graph_follow_without_a_terminal_is_an_error(
    dev_project: Path, capsys: pytest.CaptureFixture[str], follow_flag: str
) -> None:
    write_record(dev_project, ENDED_EVENTS, {"checks"})
    assert main(["show-journal", "--graph", follow_flag]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "--graph --follow needs a terminal\n"


def test_graph_follow_without_a_run_writes_nothing_to_the_terminal(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    instant_sleep: None,
) -> None:
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.setenv("COLUMNS", "120")
    monkeypatch.setenv("LINES", "10")
    exit_code, terminal_output = run_on_pty(["show-journal", "--graph", "--follow"])
    assert exit_code == 1
    assert terminal_output == ""
    assert capsys.readouterr() == ("", "no run in .\n")


def test_graph_follow_on_a_stopped_run_leaves_the_plain_graph_on_the_terminal(
    dev_project: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.setenv("COLUMNS", "120")
    monkeypatch.setenv("LINES", "10")
    write_record(dev_project, ENDED_EVENTS, {"checks"})
    exit_code, terminal_output = run_on_pty(["show-journal", "--graph", "--follow"])
    assert exit_code == 0
    assert replay_terminal_lines(terminal_output, 10) == GRAPH_ENDED_OUTPUT.splitlines()
    assert capsys.readouterr() == ("", "")


# The rows that still change, the empty line, and the header line need 4 rows before the run ends.
@pytest.mark.usefixtures("frozen_clock")
@pytest.mark.parametrize(
    ("terminal_height", "expected_lines_during_follow"),
    [
        (8, GRAPH_AT_CHECKS_2_OUTPUT.splitlines()),
        # The value holds the 6 finished rows, 2 of the 4 other lines, and the ellipsis line.
        (3, [*GRAPH_AT_CHECKS_2_OUTPUT.splitlines()[:8], "..."]),
    ],
)
def test_graph_follow_leaves_each_row_once_on_the_terminal_and_its_scrollback(
    dev_project: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    queue_actions: Callable[..., None],
    hold_run_lock: RunLockHolder,
    terminal_height: int,
    expected_lines_during_follow: list[str],
) -> None:
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.setenv("COLUMNS", "120")
    monkeypatch.setenv("LINES", str(terminal_height))
    monkeypatch.setenv("NO_COLOR", "1")
    write_record(dev_project, AT_CHECKS_2_EVENTS, {"checks"})
    hold_run_lock(dev_project)
    pseudo_terminal = PseudoTerminal()
    outputs_during_follow: list[str] = []

    def read_the_terminal_then_end_the_run() -> None:
        outputs_during_follow.append(pseudo_terminal.read_output())
        append_events(dev_project, *CHECKS_2_ENDED_EVENTS)

    queue_actions(*REDRAWS_WITHOUT_A_READ, read_the_terminal_then_end_the_run)
    exit_code, terminal_output = run_on_pty(
        ["show-journal", "--graph", "--follow"], pseudo_terminal
    )
    assert exit_code == 0
    *upper_lines, last_line = replay_terminal_lines(outputs_during_follow[0], terminal_height)
    # The strip removes the spaces that center the ellipsis.
    assert [*upper_lines, last_line.strip()] == expected_lines_during_follow
    assert (
        replay_terminal_lines(terminal_output, terminal_height)
        == GRAPH_CHECKS_2_ENDED_OUTPUT.splitlines()
    )
    assert capsys.readouterr() == ("", "")


@pytest.mark.usefixtures("frozen_clock")
@pytest.mark.parametrize("terminal_height", [8, 3])
def test_graph_follow_leaves_each_row_once_on_the_terminal_after_a_group_grew_above_another_group(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    queue_actions: Callable[..., None],
    hold_run_lock: RunLockHolder,
    terminal_height: int,
) -> None:
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.setenv("COLUMNS", "120")
    monkeypatch.setenv("LINES", str(terminal_height))
    monkeypatch.setenv("NO_COLOR", "1")
    write_record(project, AT_REVIEW_1_EVENTS, {"review"})
    hold_run_lock(project)
    queue_actions(
        *REDRAWS_WITHOUT_A_READ,
        lambda: append_events(project, VALIDATE_SPEC_REVIEW_1_START_EVENT),
        *REDRAWS_WITHOUT_A_READ,
        lambda: append_events(project, *REVIEW_1_ENDED_EVENTS),
    )
    exit_code, terminal_output = run_on_pty(["show-journal", "--graph", "--follow"])
    assert exit_code == 0
    assert (
        replay_terminal_lines(terminal_output, terminal_height)
        == GRAPH_REVIEW_1_ENDED_OUTPUT.splitlines()
    )
    assert capsys.readouterr() == ("", "")


@pytest.mark.usefixtures("frozen_clock")
def test_ctrl_c_ends_the_graph_follow_with_its_last_frame_in_full(
    dev_project: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    queue_actions: Callable[..., None],
    hold_run_lock: RunLockHolder,
) -> None:
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.setenv("COLUMNS", "120")
    monkeypatch.setenv("LINES", "3")
    monkeypatch.setenv("NO_COLOR", "1")
    write_record(dev_project, AT_CHECKS_2_EVENTS, {"checks"})
    hold_run_lock(dev_project)
    queue_actions(lambda: os.kill(os.getpid(), signal.SIGINT))
    exit_code, terminal_output = run_on_pty(["show-journal", "--graph", "--follow"])
    assert exit_code == 130
    assert replay_terminal_lines(terminal_output, 3) == GRAPH_AT_CHECKS_2_OUTPUT.splitlines()
    assert capsys.readouterr() == ("", "")


def test_a_closed_stdout_ends_the_follow_quietly(
    dev_project: Path,
    capsys: pytest.CaptureFixture[str],
    queue_actions: Callable[..., None],
    hold_run_lock: RunLockHolder,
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
        pytest.raises(SystemExit) as excinfo,
    ):
        main(["show-node", "lint#2", "--follow"])
    assert excinfo.value.code == 1
    assert capsys.readouterr() == ("", "")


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
    captured = capsys.readouterr()
    assert captured.out == "".join(JOURNAL_ENDED_OUTPUT.splitlines(keepends=True)[:11])
    assert captured.err == ""


def test_ctrl_c_during_the_start_wait_exits_130(
    dev_project: Path,
    capsys: pytest.CaptureFixture[str],
    queue_actions: Callable[..., None],
) -> None:
    queue_actions(lambda: os.kill(os.getpid(), signal.SIGINT))
    assert main(["show-journal", "--follow"]) == 130
    assert capsys.readouterr() == ("", "")


def test_show_journal_honors_the_directory_flag(
    project: Path, target_directory: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(target_directory, "observed")
    write_record(target_directory, ENDED_EVENTS, {"checks"})
    assert main(["--directory", str(target_directory), "show-journal"]) == 0
    captured = capsys.readouterr()
    assert captured.out == JOURNAL_ENDED_OUTPUT
    assert captured.err == ""


def test_show_node_honors_the_directory_flag(
    project: Path, target_directory: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(target_directory, "observed")
    write_record(target_directory, TEST_2_ENDED_EVENTS, {"checks"})
    assert main(["--directory", str(target_directory), "show-node", "plan#1"]) == 0
    captured = capsys.readouterr()
    assert captured.out == PLAN_1_NODE_RUN_OUTPUT
    assert captured.err == ""


@pytest.mark.usefixtures("frozen_clock")
def test_remove_run_records_removes_the_run_records_older_than_the_age_in_every_repository_folder(
    project: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run_records_directory = tmp_path / "records"
    write_user_configuration(
        project, "every_key", {"run_records_directory": str(run_records_directory)}
    )
    old_alpha = create_run_record("20260701T000000Z-implement-0a0a", "alpha", run_records_directory)
    # The run id time is exactly the current time minus 30 days, so the run record is not older.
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

    assert main(["remove-run-records", "--older-than", "30d"]) == 0

    captured = capsys.readouterr()
    assert captured.out == (
        f"removed {old_alpha}\nremoved {old_beta}\nremoved {just_before_boundary_beta}\n"
    )
    assert captured.err == ""
    assert list_run_records(run_records_directory) == [boundary_alpha, recent_alpha]


@pytest.mark.usefixtures("frozen_clock")
def test_remove_run_records_dry_run_prints_would_remove_and_removes_nothing(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run_records_directory = build_default_run_records_directory()
    older_first = create_run_record(
        "20260701T000000Z-implement-0a0a", "default", run_records_directory
    )
    older_second = create_run_record(
        "20260715T120000Z-fix_bug-1b1b", "default", run_records_directory
    )
    younger = create_run_record("20260830T000000Z-implement-2c2c", "default", run_records_directory)
    bytes_before = read_directory_bytes(run_records_directory)

    assert main(["remove-run-records", "--older-than", "30d", "--dry-run"]) == 0

    captured = capsys.readouterr()
    assert captured.out == f"would remove {older_first}\nwould remove {older_second}\n"
    assert captured.err == ""
    assert list_run_records(run_records_directory) == [older_first, older_second, younger]
    assert read_directory_bytes(run_records_directory) == bytes_before


@pytest.mark.usefixtures("project", "frozen_clock")
@pytest.mark.parametrize(
    ("extra_arguments", "report_template", "run_record_stays"),
    [
        ([], "kept {run_record}: run stopped in {directory}\n", True),
        (["--include-stopped"], "removed {run_record}\n", False),
    ],
    ids=["without-include-stopped", "with-include-stopped"],
)
def test_remove_run_records_keeps_a_stopped_run_unless_include_stopped(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    extra_arguments: list[str],
    report_template: str,
    run_record_stays: bool,
) -> None:
    run_records_directory = build_default_run_records_directory()
    target_directory = tmp_path / "stopped"
    run_record = create_run_record(
        "20260701T000000Z-implement-0a0a", "default", run_records_directory
    )
    write_run_event(run_record, target_directory)
    write_state(target_directory, run_record=str(run_record), node="check")
    # The process of a stopped run has exited and left its lock file, which no process holds.
    (target_directory / LOCK_FILE).touch()
    run_record_bytes = read_directory_bytes(run_record)
    target_bytes_before = read_directory_bytes(target_directory)

    exit_code = main(["remove-run-records", "--older-than", "30d", *extra_arguments])

    assert exit_code == 0
    captured = capsys.readouterr()
    assert captured.out == report_template.format(run_record=run_record, directory=target_directory)
    assert captured.err == ""
    if run_record_stays:
        assert list_run_records(run_records_directory) == [run_record]
        assert read_directory_bytes(run_record) == run_record_bytes
    else:
        assert list_run_records(run_records_directory) == []
        assert not run_record.exists()
    assert read_directory_bytes(target_directory) == target_bytes_before


@pytest.mark.usefixtures("project", "frozen_clock")
def test_remove_run_records_reports_a_refused_removal_and_removes_the_other_run_records(
    capsys: pytest.CaptureFixture[str],
) -> None:
    run_records_directory = build_default_run_records_directory()
    first = create_run_record("20260701T000000Z-implement-0a0a", "default", run_records_directory)
    refused = create_run_record("20260702T000000Z-implement-1b1b", "default", run_records_directory)
    third = create_run_record("20260703T000000Z-implement-2c2c", "default", run_records_directory)
    (refused / "check#1.stdout").write_text("check output\n")
    # A run record folder without write permission refuses the removal of the file inside it.
    refused.chmod(0o555)
    try:
        exit_code = main(["remove-run-records", "--older-than", "30d"])
    finally:
        refused.chmod(0o755)

    assert exit_code == 1
    captured = capsys.readouterr()
    assert captured.out == f"removed {first}\nremoved {third}\n"
    assert captured.err == f"cannot remove the run record {refused}: Permission denied\n"
    assert list_run_records(run_records_directory) == [refused]
    assert (refused / "check#1.stdout").read_text() == "check output\n"


@pytest.mark.usefixtures("frozen_clock")
def test_remove_run_records_with_an_invalid_configuration_file_removes_nothing(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    configuration_path = write_user_configuration(project, "unknown_top_level_key")
    run_records_directory = build_default_run_records_directory()
    run_record = create_run_record(
        "20260701T000000Z-implement-0a0a", "default", run_records_directory
    )
    bytes_before = read_directory_bytes(run_records_directory)

    exit_code = main(["remove-run-records", "--older-than", "30d"])

    assert exit_code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == f"{configuration_path}: unknown key 'editor'\n"
    assert list_run_records(run_records_directory) == [run_record]
    assert read_directory_bytes(run_records_directory) == bytes_before


@pytest.mark.usefixtures("project", "frozen_clock")
def test_remove_run_records_reads_the_configuration_files_of_the_directory_flag_without_a_podman_check(
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    target_directory = tmp_path / "target"
    target_records_directory = tmp_path / "target-records"
    home_records_directory = tmp_path / "home-records"
    write_user_configuration(
        target_directory,
        "every_key",
        {"sandboxing": "podman", "run_records_directory": str(target_records_directory)},
    )
    write_user_configuration(
        home, "every_key", {"run_records_directory": str(home_records_directory)}
    )
    target_run_record = create_run_record(
        "20260701T000000Z-implement-0a0a", "default", target_records_directory
    )
    home_run_record = create_run_record(
        "20260701T000000Z-implement-1b1b", "default", home_records_directory
    )
    empty_path_directory = tmp_path / "empty-path"
    empty_path_directory.mkdir()
    monkeypatch.setenv("PATH", str(empty_path_directory))

    exit_code = main(
        ["--directory", str(target_directory), "remove-run-records", "--older-than", "1d"]
    )

    assert exit_code == 0
    captured = capsys.readouterr()
    assert captured.out == f"removed {target_run_record}\n"
    assert captured.err == ""
    assert list_run_records(target_records_directory) == []
    assert list_run_records(home_records_directory) == [home_run_record]


@pytest.mark.parametrize(
    "ignored_signal",
    [pytest.param(signal.SIGINT, id="sigint"), pytest.param(signal.SIGTERM, id="sigterm")],
)
def test_an_ignored_sigint_or_sigterm_still_interrupts(
    project: Path, capsys: pytest.CaptureFixture[str], ignored_signal: signal.Signals
) -> None:
    signal.signal(ignored_signal, signal.SIG_IGN)

    exit_code = main(["status"])

    assert exit_code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "no run in .\n"
    with pytest.raises(KeyboardInterrupt):
        signal.raise_signal(ignored_signal)


def test_an_ignored_sighup_stays_ignored(project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    signal.signal(signal.SIGHUP, signal.SIG_IGN)

    exit_code = main(["status"])

    assert exit_code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "no run in .\n"
    assert signal.getsignal(signal.SIGHUP) is signal.SIG_IGN


@pytest.mark.parametrize("signal_name", ["INT", "TERM", "HUP"])
def test_a_signal_interrupts_the_run_releases_the_lock_and_leaves_the_signals_ignored(
    project: Path, capsys: pytest.CaptureFixture[str], signal_name: str
) -> None:
    write_workflow(
        project,
        "minimal",
        {"nodes.check.command": f"sh -c 'kill -{signal_name} $PPID; sleep 10'"},
    )
    signal.signal(signal.SIGHUP, signal.SIG_DFL)

    exit_code = main(["run", "minimal", "input"])

    assert exit_code == 130
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "interrupted at check · spent Ns\n"
    assert captured.err == ""
    assert not is_run_lock_held(project)
    for signal_number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        assert signal.getsignal(signal_number) is signal.SIG_IGN


def raise_signal_at_cancellation_point(
    monkeypatch: pytest.MonkeyPatch, cancellation_point: str, signal_number: signal.Signals
) -> list[signal.Signals]:
    """Raise the signal once at one point of the cancellation, and return the list of raised signals."""
    raised_signals: list[signal.Signals] = []
    send_signal_to_group = os.killpg
    send_signal_through_pidfd = signal.pidfd_send_signal
    replace_file = os.replace

    def raise_once_at(reached_point: str) -> None:
        if reached_point == cancellation_point and not raised_signals:
            raised_signals.append(signal_number)
            signal.raise_signal(signal_number)

    def send_to_group_and_raise(group_id: int, sent_signal: int) -> None:
        if sent_signal == signal.SIGSTOP:
            raise_once_at("before_sigstop")
        if sent_signal == signal.SIGKILL:
            raise_once_at("before_sigkill")
        send_signal_to_group(group_id, sent_signal)
        if sent_signal == signal.SIGSTOP:
            raise_once_at("after_sigstop")

    def raise_and_send_through_pidfd(pidfd: int, sent_signal: int) -> None:
        raise_once_at("before_descendant_sigkill")
        send_signal_through_pidfd(pidfd, sent_signal)

    def raise_and_replace_file(source_path: str, target_path: Path) -> None:
        if json.loads(Path(source_path).read_text()).get("stopped") == "interrupted":
            raise_once_at("before_the_stop_is_recorded")
        replace_file(source_path, target_path)

    monkeypatch.setattr(os, "killpg", send_to_group_and_raise)
    monkeypatch.setattr(signal, "pidfd_send_signal", raise_and_send_through_pidfd)
    monkeypatch.setattr(os, "replace", raise_and_replace_file)
    return raised_signals


@pytest.mark.parametrize(
    ("cancellation_point", "second_signal"),
    [
        pytest.param("before_sigstop", signal.SIGINT, id="sigint_before_sigstop"),
        pytest.param("after_sigstop", signal.SIGINT, id="sigint_after_sigstop"),
        pytest.param("before_sigkill", signal.SIGINT, id="sigint_before_sigkill"),
        pytest.param(
            "before_descendant_sigkill", signal.SIGINT, id="sigint_before_descendant_sigkill"
        ),
        pytest.param(
            "before_the_stop_is_recorded", signal.SIGINT, id="sigint_before_the_stop_is_recorded"
        ),
        pytest.param("after_sigstop", signal.SIGTERM, id="sigterm_after_sigstop"),
        pytest.param("after_sigstop", signal.SIGHUP, id="sighup_after_sigstop"),
    ],
)
def test_run_completes_the_cancellation_when_a_second_signal_arrives(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    pid_files_to_kill: list[Path],
    cancellation_point: str,
    second_signal: signal.Signals,
) -> None:
    write_workflow(
        project,
        "minimal",
        {
            "nodes.check.command": (
                "sh -c 'setsid sh -c \"echo \\$\\$ > child.part; mv child.part child.pid;"
                ' exec sleep 60" & while [ ! -f child.pid ]; do sleep 0.01; done;'
                " echo $$ > spawn.pid; kill -INT $PPID; wait'"
            )
        },
    )
    pid_files = [project / "spawn.pid", project / "child.pid"]
    pid_files_to_kill.extend(pid_files)
    signal.signal(signal.SIGHUP, signal.SIG_DFL)
    raised_signals = raise_signal_at_cancellation_point(
        monkeypatch, cancellation_point, second_signal
    )

    exit_code = main(["run", "minimal", "input"])

    assert exit_code == 130
    assert read_masked_output(capsys) == ("interrupted at check · spent Ns\n", "")
    assert read_project_state()["stopped"] == "interrupted"
    assert not is_run_lock_held(project)
    assert raised_signals == [second_signal]
    for pid_file in pid_files:
        wait_until_process_group_ends(int(pid_file.read_text()))


def test_run_ends_every_fanned_out_spawn_when_a_second_sigint_arrives_during_the_first_cancellation(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    pid_files_to_kill: list[Path],
) -> None:
    pid_files = write_sleeping_fan_out_project(project)
    pid_files_to_kill.extend(pid_files)
    raised_signals = raise_signal_at_cancellation_point(
        monkeypatch, "before_sigkill", signal.SIGINT
    )
    send_signal_when_every_file_exists(pid_files, signal.SIGINT)

    exit_code = main(["run", "sleeps", "input"])

    assert exit_code == 130
    assert read_masked_output(capsys) == ("interrupted at checks · spent Ns\n", "")
    assert read_project_state()["stopped"] == "interrupted"
    assert not is_run_lock_held(project)
    assert raised_signals == [signal.SIGINT]
    for pid_file in pid_files:
        wait_until_process_group_ends(int(pid_file.read_text()))


@contextlib.contextmanager
def interrupt_before_the_release_of_the_spawn_threads(
    spawn_thread_count: int,
) -> Iterator[None]:
    """Send one SIGINT right before the release of the spawn threads.

    The release is the first call of the submitting frame after spawn_thread_count submissions.
    """
    submitting_frames: list[FrameType | None] = []

    def interrupt_at_the_release(frame: FrameType, event: str, _argument: object) -> None:
        if event not in ("call", "c_call"):
            return
        calling_frame = frame.f_back if event == "call" else frame
        if event == "call" and frame.f_code is ThreadPoolExecutor.submit.__code__:
            submitting_frames.append(calling_frame)
        elif (
            len(submitting_frames) == spawn_thread_count and calling_frame is submitting_frames[-1]
        ):
            signal.raise_signal(signal.SIGINT)

    sys.setprofile(interrupt_at_the_release)
    try:
        yield
    finally:
        sys.setprofile(None)


@pytest.mark.parametrize(
    ("workflow_name", "node_keys", "stop_node", "spawn_thread_count"),
    [
        pytest.param("minimal", ["nodes.check.command"], "check", 1, id="node_run"),
        pytest.param(
            "sleeps", ["nodes.slow.command", "nodes.slower.command"], "checks", 2, id="fan_out"
        ),
    ],
)
def test_an_interrupt_right_before_the_release_of_the_spawn_threads_ends_the_run(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    workflow_name: str,
    node_keys: list[str],
    stop_node: str,
    spawn_thread_count: int,
) -> None:
    write_workflow(project, workflow_name, dict.fromkeys(node_keys, "touch ran"))

    with interrupt_before_the_release_of_the_spawn_threads(spawn_thread_count):
        exit_code = main(["run", workflow_name, "input"])

    assert exit_code == 130
    assert read_masked_output(capsys) == (f"interrupted at {stop_node} · spent Ns\n", "")
    assert read_project_state()["stopped"] == "interrupted"
    assert not is_run_lock_held(project)
    assert not (project / "ran").exists()

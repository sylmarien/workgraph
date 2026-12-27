"""Unit tests of the store, the handoff, and the map nodes of a run."""

import itertools
import json
from pathlib import Path
from typing import Any

import pytest

from tests.util.harness_output import (
    build_outcome_response,
    find_flag_value,
    queue_agent_responses,
    queue_responses,
    read_spawn_argv,
    read_spawn_prompts,
)
from tests.util.paths import FIXTURES_DIR
from tests.util.processes import install_script, mask_durations
from tests.util.run_records import (
    ANY_SPENT_SECONDS,
    build_command_handoff,
    find_event,
    list_run_records,
    read_node_run_file,
    read_project_journal_events,
    read_project_state,
)
from tests.util.workflow_files import PLANNER_DEFINITION, write_agent, write_workflow
from workgraph.harness.harness import NodeFailure
from workgraph.run import BudgetStop, resume_run, run_workflow
from workgraph.workflow import load_workflow

BRIEF_BLOCK = "Store brief:\nBrief."
PLAN_BLOCK = "Store plan:\nPlan."
PLAN_THEN_BRIEF_BLOCKS = f"{PLAN_BLOCK}\n\n{BRIEF_BLOCK}"
BUILD_FRESH_PROMPT = f"issue #9\n\n{PLAN_THEN_BRIEF_BLOCKS}\n\nHandoff from plan:\nPlan."
INTERRUPT_UNTIL_INSTRUCTED_THEN_PRINT_FILE_VARIABLES = (
    "sh -c '"
    'if test -z "${WORKGRAPH_INSTRUCTION+set}"; then kill -INT $PPID; sleep 10; fi; '
    'printf "WORKGRAPH_STORE=%s\\nWORKGRAPH_HANDOFF=%s\\nWORKGRAPH_INSTRUCTION=%s\\n" '
    '"$WORKGRAPH_STORE" "$WORKGRAPH_HANDOFF" "$WORKGRAPH_INSTRUCTION"'
    "'"
)
WHOLE_RUN_OUTPUT = "design: done\nplan: done\nbuild: done\ncheck: pass\nEND · spent Ns\n"
REWORKED_BUILD_OUTPUT = (
    "design: done\nplan: done\nbuild: rework\nbuild: done\ncheck: pass\nEND · spent Ns\n"
)
FAILED_BUILD_OUTPUT = "design: done\nplan: done\nbuild: failure\nfailure at build · spent Ns\n"
SPLIT_HANDOFF_PROMPT = "issue #9\n\nHandoff from plan:\nSplit the work in two."
STALE_COMMAND = "sh -c 'exit 10'"
MISSING_COMMAND = "workgraph-no-such-cmd"
WAIT_FOR_A_FAILURE_EVENT_COMMAND = (
    'sh -c \'until grep -qs failure "$HOME"/.workgraph/run-records/*/*/journal.jsonl; '
    "do sleep 0.01; done'"
)


def start_run(
    workflow_name: str, run_input: str, directory: Path, discard_stopped_run: bool = False
) -> None:
    """Load the workflow from the directory and run it there."""
    run_workflow(
        workflow_name,
        load_workflow(workflow_name, directory),
        run_input,
        directory,
        discard_stopped_run=discard_stopped_run,
    )


def read_store_files(store_directory: Path) -> dict[str, str]:
    """Return the text of each slot file of the store directory, by slot name."""
    return {path.name: path.read_text() for path in store_directory.iterdir()}


def read_agent_prompts(project: Path, agent_name: str) -> list[str]:
    """Return the prompts of the spawns of the agent, in order."""
    return [
        prompt
        for argv, prompt in zip(read_spawn_argv(project), read_spawn_prompts(project), strict=True)
        if find_flag_value(argv, "--agent") == agent_name
    ]


def queue_design_and_plan(
    project: Path, brief: str | None = "Brief.", plan: str | None = "Plan."
) -> None:
    """Queue the design and plan responses that hand off the brief and the plan."""
    queue_agent_responses(project, "designer", build_outcome_response("done", brief))
    queue_agent_responses(project, "planner", build_outcome_response("done", plan))


def build_delivery_path(directory: Path, label: str) -> Path:
    """Return the directory a report-delivery command wrote in the working directory."""
    return directory / f"delivered-{label}"


def list_progress_lines(output: str) -> list[str]:
    """Return the lines of the masked output with each group of fanned-out progress lines sorted."""
    return [
        line
        for is_fanned_out, lines in itertools.groupby(
            mask_durations(output).splitlines(), key=lambda line: "/" in line.partition(":")[0]
        )
        for line in (sorted(lines) if is_fanned_out else lines)
    ]


def drop_event_time(event: dict[str, Any]) -> dict[str, Any]:
    """Return the event without its time."""
    return {key: value for key, value in event.items() if key != "time"}


def test_an_agent_node_receives_the_slot_it_reads_before_the_handoff(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "store", {"nodes.build.read": ["brief"]})
    queue_design_and_plan(project)
    queue_agent_responses(project, "builder", build_outcome_response("done"))
    start_run("store", "issue #9", project)
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == WHOLE_RUN_OUTPUT
    assert captured.err == ""
    assert read_agent_prompts(project, "builder") == [
        f"issue #9\n\n{BRIEF_BLOCK}\n\nHandoff from plan:\nPlan."
    ]
    assert read_project_state()["store"] == {"brief": "Brief.", "plan": "Plan."}


def test_an_agent_node_and_its_start_event_receive_the_slots_in_read_order(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "store")
    queue_design_and_plan(project)
    queue_agent_responses(project, "builder", build_outcome_response("done"))
    start_run("store", "issue #9", project)
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == WHOLE_RUN_OUTPUT
    assert captured.err == ""
    assert read_agent_prompts(project, "builder") == [BUILD_FRESH_PROMPT]
    assert "store" not in find_event(project, "design#1", "start")
    assert "store" not in find_event(project, "plan#1", "start")
    build_store = find_event(project, "build#1", "start")["store"]
    assert build_store == {"plan": "Plan.", "brief": "Brief."}
    assert list(build_store) == ["plan", "brief"]
    assert find_event(project, "check#1", "start")["store"] == {"brief": "Brief."}


@pytest.mark.parametrize(
    ("second_brief", "delivered_brief"), [("Brief 2.", "Brief 2."), (None, "Brief 1.")]
)
def test_a_slot_holds_the_last_handoff_its_node_reported(
    project: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    second_brief: str | None,
    delivered_brief: str,
) -> None:
    write_workflow(project, "store")
    queue_agent_responses(
        project,
        "designer",
        build_outcome_response("again", "Brief 1."),
        build_outcome_response("done", second_brief),
    )
    queue_agent_responses(project, "planner", build_outcome_response("done"))
    queue_agent_responses(project, "builder", build_outcome_response("done"))
    start_run("store", "issue #9", project)
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == (
        "design: again\ndesign: done\nplan: done\nbuild: done\ncheck: pass\nEND · spent Ns\n"
    )
    assert captured.err == ""
    assert read_agent_prompts(project, "builder") == [
        f"issue #9\n\nStore brief:\n{delivered_brief}"
    ]


def test_a_slot_that_no_node_run_wrote_delivers_no_block_and_no_store_field(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "store")
    queue_design_and_plan(project, brief=None, plan=None)
    queue_agent_responses(project, "builder", build_outcome_response("done"))
    start_run("store", "issue #9", project)
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == WHOLE_RUN_OUTPUT
    assert captured.err == ""
    assert read_agent_prompts(project, "builder") == ["issue #9"]
    assert "store" not in find_event(project, "build#1", "start")
    assert "store" not in read_project_state()


@pytest.mark.parametrize(
    ("rework_handoff", "expected_last_part"),
    [
        ("Again.", "Handoff from build:\nAgain."),
        (None, "The run re-entered build with no handoff."),
    ],
)
def test_a_resumed_spawn_receives_the_slots_then_the_handoff_or_the_fixed_line(
    project: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    rework_handoff: str | None,
    expected_last_part: str,
) -> None:
    write_workflow(project, "store")
    queue_design_and_plan(project)
    queue_agent_responses(
        project,
        "builder",
        build_outcome_response("rework", rework_handoff, session="build-1"),
        build_outcome_response("done", session="build-1"),
    )
    start_run("store", "issue #9", project)
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == REWORKED_BUILD_OUTPUT
    assert captured.err == ""
    resumed_argv = read_spawn_argv(project)[3]
    assert find_flag_value(resumed_argv, "--resume") == "build-1"
    assert read_spawn_prompts(project)[3] == f"{PLAN_THEN_BRIEF_BLOCKS}\n\n{expected_last_part}"


def test_the_fallback_spawn_receives_the_slots_in_the_fresh_prompt(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "store")
    queue_design_and_plan(project)
    queue_agent_responses(
        project,
        "builder",
        build_outcome_response("rework", "Again.", session="build-1"),
        "\t".join([build_outcome_response("done", session="build-1"), "EXIT1"]),
        build_outcome_response("done", session="build-2"),
    )
    start_run("store", "issue #9", project)
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == REWORKED_BUILD_OUTPUT
    assert captured.err == ""
    resumed_argv, fallback_argv = read_spawn_argv(project)[3:5]
    assert find_flag_value(resumed_argv, "--resume") == "build-1"
    assert "--resume" not in fallback_argv
    assert read_spawn_prompts(project)[4] == (
        f"issue #9\n\n{PLAN_THEN_BRIEF_BLOCKS}\n\nHandoff from build:\nAgain."
    )


def test_a_resume_after_a_failure_keeps_the_store(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "store")
    queue_design_and_plan(project)
    queue_agent_responses(project, "builder", "EXIT1")
    with pytest.raises(NodeFailure) as raised_error:
        start_run("store", "issue #9", project)
    assert str(raised_error.value) == "node 'build': agent exited with code 1"
    assert read_project_state()["store"] == {"brief": "Brief.", "plan": "Plan."}
    queue_agent_responses(project, "builder", build_outcome_response("done"))
    resume_run(project)
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == (
        FAILED_BUILD_OUTPUT + "build: done\ncheck: pass\nEND · spent Ns\n"
    )
    assert captured.err == ""
    assert read_agent_prompts(project, "builder") == [BUILD_FRESH_PROMPT, BUILD_FRESH_PROMPT]


def test_a_discarded_run_starts_with_an_empty_store(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "store")
    queue_design_and_plan(project)
    queue_agent_responses(project, "builder", "EXIT1")
    with pytest.raises(NodeFailure) as raised_error:
        start_run("store", "issue #9", project)
    assert str(raised_error.value) == "node 'build': agent exited with code 1"
    queue_design_and_plan(project, brief=None, plan=None)
    queue_agent_responses(project, "builder", build_outcome_response("done"))
    start_run("store", "issue #9", project, discard_stopped_run=True)
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == FAILED_BUILD_OUTPUT + WHOLE_RUN_OUTPUT
    assert captured.err == ""
    assert read_agent_prompts(project, "builder")[1] == "issue #9"
    assert "store" not in read_project_state()


def test_a_fanned_out_node_writes_its_slot_and_reads_the_store_from_before_the_fan_out(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "store_fan")
    queue_agent_responses(project, "designer", build_outcome_response("done", "Brief."))
    queue_agent_responses(
        project,
        "critic",
        build_outcome_response("pass", "Critique 1."),
        build_outcome_response("pass", "Critique 2."),
    )
    queue_agent_responses(
        project, "auditor", build_outcome_response("fail"), build_outcome_response("pass")
    )
    queue_agent_responses(project, "summarizer", build_outcome_response("done"))
    start_run("store_fan", "issue #9", project)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "design: done",
        "review/audit: fail",
        "review/critique: pass",
        "review/probe: pass",
        "review: fail",
        "review/audit: pass",
        "review/critique: pass",
        "review/probe: pass",
        "review: pass",
        "summarize: done",
        "END · spent Ns",
    ]
    assert captured.err == ""
    first_fan_out_handoff = "Handoff from design:\nBrief."
    second_fan_out_handoff = (
        "Handoff from review:\ncritique: pass\nCritique 1.\n\naudit: fail\n\nprobe: pass"
    )
    assert read_agent_prompts(project, "auditor") == [
        f"issue #9\n\n{BRIEF_BLOCK}\n\n{first_fan_out_handoff}",
        f"issue #9\n\n{BRIEF_BLOCK}\n\nStore critique:\nCritique 1.\n\n{second_fan_out_handoff}",
    ]
    assert read_agent_prompts(project, "summarizer") == [
        "issue #9\n\nStore critique:\nCritique 2.\n\nHandoff from review:\n"
        "critique: pass\nCritique 2.\n\naudit: pass\n\nprobe: pass"
    ]
    assert "store" not in find_event(project, "review#1", "start")
    assert find_event(project, "audit#1", "start")["store"] == {"brief": "Brief."}
    assert find_event(project, "probe#1", "start")["store"] == {"brief": "Brief."}
    assert find_event(project, "audit#2", "start")["store"] == {
        "brief": "Brief.",
        "critique": "Critique 1.",
    }
    assert read_project_state()["store"] == {"brief": "Brief.", "critique": "Critique 2."}


def test_a_node_receives_the_text_of_the_latest_of_two_nodes_that_write_one_slot(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "store", {"nodes.plan.store": "brief", "nodes.build.read": ["brief"]})
    queue_design_and_plan(project)
    queue_agent_responses(project, "builder", build_outcome_response("done"))
    start_run("store", "issue #9", project)
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == WHOLE_RUN_OUTPUT
    assert captured.err == ""
    assert read_agent_prompts(project, "builder") == [
        "issue #9\n\nStore brief:\nPlan.\n\nHandoff from plan:\nPlan."
    ]
    assert read_project_state()["store"] == {"brief": "Plan."}


@pytest.mark.parametrize("handoff_mode", ["output", "forward", "none"])
def test_the_slot_of_a_command_node_keeps_the_passed_handoff_of_its_outcome_entry(
    project: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    handoff_mode: str,
) -> None:
    probe_command = "sh -c 'test -f flag || { touch flag; exit 1; }'"
    write_workflow(
        project,
        "command_store",
        {
            "nodes.probe.outcomes": [
                {"name": "pass", "exit": 0, "handoff": handoff_mode},
                {"name": "fail", "exit": "catchall"},
            ]
        },
    )
    queue_agent_responses(
        project,
        "planner",
        build_outcome_response("done", "Plan 1."),
        build_outcome_response("done", "Plan 2."),
    )
    queue_agent_responses(project, "builder", build_outcome_response("done"))
    start_run("command_store", "issue #9", project)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "plan: done",
        "probe: fail",
        "plan: done",
        "probe: pass",
        "build: done",
        "END · spent Ns",
    ]
    assert captured.err == ""
    first_probe_handoff = build_command_handoff(probe_command, 1, "fail", "probe#1")
    second_probe_handoff = build_command_handoff(probe_command, 0, "pass", "probe#2")
    assert find_event(project, "probe#1", "end")["handoff"] == first_probe_handoff
    assert find_event(project, "probe#2", "end")["handoff"] == (
        second_probe_handoff if handoff_mode == "output" else None
    )
    expected_slot_text = {
        "output": second_probe_handoff,
        "forward": "Plan 2.",
        "none": first_probe_handoff,
    }[handoff_mode]
    assert find_event(project, "build#1", "start")["store"] == {"result": expected_slot_text}


def test_a_command_node_finds_the_slots_and_the_handoff_in_files(
    project: Path, fake_claude: None, report_delivery: None, capsys: pytest.CaptureFixture[str]
) -> None:
    target = project / "target"
    target.mkdir()
    write_workflow(project, "store", {"nodes.check.command": "report-delivery check"})
    queue_agent_responses(target, "designer", build_outcome_response("done", "Brief."))
    queue_agent_responses(target, "planner", build_outcome_response("done"))
    queue_agent_responses(target, "builder", build_outcome_response("done", "Built."))
    start_run("store", "issue #9", Path("target"))
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == WHOLE_RUN_OUTPUT
    assert captured.err == ""
    delivered = build_delivery_path(target, "check")
    assert (delivered / "store-variable").read_text() == (
        f"{project}/target/.workgraph/run-state/check#1.store"
    )
    assert (delivered / "handoff-variable").read_text() == (
        f"{project}/target/.workgraph/run-state/check#1.handoff"
    )
    assert read_store_files(delivered / "store") == {"brief": "Brief."}
    assert (delivered / "handoff").read_text() == "Built."


def test_a_command_node_run_finds_its_store_handoff_and_instruction_files_in_the_run_state_directory(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    target = project / "target"
    target.mkdir()
    write_workflow(
        project,
        "store",
        {"nodes.check.command": INTERRUPT_UNTIL_INSTRUCTED_THEN_PRINT_FILE_VARIABLES},
    )
    queue_agent_responses(target, "designer", build_outcome_response("done", "Brief."))
    queue_agent_responses(target, "planner", build_outcome_response("done"))
    queue_agent_responses(target, "builder", build_outcome_response("done", "Built."))
    with pytest.raises(KeyboardInterrupt):
        start_run("store", "issue #9", Path("target"))
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == (
        "design: done\nplan: done\nbuild: done\ninterrupted at check · spent Ns\n"
    )
    assert captured.err == ""
    resume_run(Path("target"), instruction="I")
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: pass\nEND · spent Ns\n"
    assert captured.err == ""
    printed_lines = read_node_run_file("check#2", "stdout", target).splitlines()
    printed_variables = dict(line.split("=", 1) for line in printed_lines)
    assert printed_variables == {
        "WORKGRAPH_STORE": f"{target}/.workgraph/run-state/check#2.store",
        "WORKGRAPH_HANDOFF": f"{target}/.workgraph/run-state/check#2.handoff",
        "WORKGRAPH_INSTRUCTION": f"{target}/.workgraph/run-state/check#2.instruction",
    }
    store_directory = Path(printed_variables["WORKGRAPH_STORE"])
    assert read_store_files(store_directory) == {"brief": "Brief."}
    assert Path(printed_variables["WORKGRAPH_HANDOFF"]).read_text() == "Built."
    assert Path(printed_variables["WORKGRAPH_INSTRUCTION"]).read_text() == "I"


def test_a_command_node_without_an_incoming_handoff_runs_with_the_variable_unset(
    project: Path,
    fake_claude: None,
    report_delivery: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("WORKGRAPH_HANDOFF", "/inherited")
    write_workflow(project, "store", {"nodes.check.command": "report-delivery check"})
    queue_design_and_plan(project)
    queue_agent_responses(project, "builder", build_outcome_response("done"))
    start_run("store", "issue #9", project)
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == WHOLE_RUN_OUTPUT
    assert captured.err == ""
    assert not (build_delivery_path(project, "check") / "handoff-variable").exists()
    assert not (project / ".workgraph" / "run-state" / "check#1.handoff").exists()


def test_a_command_node_without_read_runs_with_the_store_variable_unset(
    project: Path,
    fake_claude: None,
    report_delivery: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("WORKGRAPH_STORE", "/inherited")
    write_workflow(
        project, "store", {"nodes.check.command": "report-delivery check", "nodes.check.read": None}
    )
    queue_design_and_plan(project)
    queue_agent_responses(project, "builder", build_outcome_response("done"))
    start_run("store", "issue #9", project)
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == WHOLE_RUN_OUTPUT
    assert captured.err == ""
    assert not (build_delivery_path(project, "check") / "store-variable").exists()
    assert not (project / ".workgraph" / "run-state" / "check#1.store").exists()


def test_an_unwritten_slot_leaves_the_store_directory_empty(
    project: Path, fake_claude: None, report_delivery: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "store", {"nodes.check.command": "report-delivery check"})
    queue_design_and_plan(project, brief=None)
    queue_agent_responses(project, "builder", build_outcome_response("done"))
    start_run("store", "issue #9", project)
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == WHOLE_RUN_OUTPUT
    assert captured.err == ""
    store_directory = build_delivery_path(project, "check") / "store"
    assert store_directory.is_dir()
    assert list(store_directory.iterdir()) == []


def test_a_fanned_out_command_node_finds_the_same_files_and_variables(
    project: Path, fake_claude: None, report_delivery: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "store_fan", {"nodes.probe.command": "report-delivery probe"})
    queue_agent_responses(project, "designer", build_outcome_response("done", "Brief."))
    queue_agent_responses(project, "critic", build_outcome_response("pass"))
    queue_agent_responses(project, "auditor", build_outcome_response("pass"))
    queue_agent_responses(project, "summarizer", build_outcome_response("done"))
    start_run("store_fan", "issue #9", project)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "design: done",
        "review/audit: pass",
        "review/critique: pass",
        "review/probe: pass",
        "review: pass",
        "summarize: done",
        "END · spent Ns",
    ]
    assert captured.err == ""
    delivered = build_delivery_path(project, "probe")
    assert (delivered / "store-variable").read_text() == (
        f"{project}/.workgraph/run-state/probe#1.store"
    )
    assert (delivered / "handoff-variable").read_text() == (
        f"{project}/.workgraph/run-state/probe#1.handoff"
    )
    assert read_store_files(delivered / "store") == {"brief": "Brief."}
    assert (delivered / "handoff").read_text() == "Brief."


def test_handoff_appears_labelled_in_successor_prompt(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "pair")
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(
        project,
        build_outcome_response("done", handoff="Split the work in two."),
        build_outcome_response("rework"),
        build_outcome_response("done"),
        build_outcome_response("done"),
    )
    start_run("pair", "issue #9", project)
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == (
        "plan: done\nbuild: rework\nplan: done\nbuild: done\nEND · spent Ns\n"
    )
    assert captured.err == ""
    assert read_spawn_prompts(project) == [
        "issue #9",
        SPLIT_HANDOFF_PROMPT,
        "issue #9",
        "issue #9",
    ]
    assert find_event(project, "build#1", "start")["handoff"] == {
        "source": "plan",
        "text": "Split the work in two.",
    }
    assert find_event(project, "plan#2", "start")["handoff"] is None
    assert find_event(project, "build#2", "start")["handoff"] is None
    assert "handoff" not in read_project_state()


def test_handoff_forwarded_by_a_command_is_delivered_on_resume(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "sandwich")
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(
        project, build_outcome_response("done", handoff="Split the work in two."), "EXIT2"
    )
    with pytest.raises(NodeFailure) as raised_error:
        start_run("sandwich", "issue #9", project)
    assert str(raised_error.value) == "node 'build': agent exited with code 2"
    assert read_project_state()["handoff"] == ["plan", "Split the work in two."]
    queue_responses(project, build_outcome_response("done"))
    resume_run(project)
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == (
        "plan: done\ntest: pass\nbuild: failure\nfailure at build · spent Ns\n"
        "build: done\nEND · spent Ns\n"
    )
    assert captured.err == ""
    assert read_spawn_prompts(project) == [
        "issue #9",
        SPLIT_HANDOFF_PROMPT,
        SPLIT_HANDOFF_PROMPT,
    ]


def test_the_handoff_of_a_failed_command_is_delivered_on_resume(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "sandwich", {"nodes.test.command": "sh -c 'exit 3'"})
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, build_outcome_response("done"), "EXIT2")
    with pytest.raises(NodeFailure) as raised_error:
        start_run("sandwich", "issue #9", project)
    assert str(raised_error.value) == "node 'build': agent exited with code 2"
    handoff_text = build_command_handoff("sh -c 'exit 3'", 3, "fail", "test#1")
    assert read_project_state()["handoff"] == ["test", handoff_text]
    queue_responses(project, build_outcome_response("done"))
    resume_run(project)
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == (
        "plan: done\ntest: fail\nbuild: failure\nfailure at build · spent Ns\n"
        "build: done\nEND · spent Ns\n"
    )
    assert captured.err == ""
    handoff_prompt = f"issue #9\n\nHandoff from test:\n{handoff_text}"
    assert read_spawn_prompts(project) == ["issue #9", handoff_prompt, handoff_prompt]


def test_undelivered_handoff_is_delivered_on_resume(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "pair")
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(
        project, build_outcome_response("done", handoff="Split the work in two."), "EXIT2"
    )
    with pytest.raises(NodeFailure) as raised_error:
        start_run("pair", "issue #9", project)
    assert str(raised_error.value) == "node 'build': agent exited with code 2"
    queue_responses(project, build_outcome_response("done"))
    resume_run(project)
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == (
        "plan: done\nbuild: failure\nfailure at build · spent Ns\nbuild: done\nEND · spent Ns\n"
    )
    assert captured.err == ""
    assert read_spawn_prompts(project) == [
        "issue #9",
        SPLIT_HANDOFF_PROMPT,
        SPLIT_HANDOFF_PROMPT,
    ]
    assert read_project_state()["visits"] == {"plan": 1, "build": 1}


def test_a_handoff_that_is_not_a_string_is_delivered_as_its_text(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "pair")
    queue_responses(
        project,
        json.dumps(
            {
                "type": "result",
                "is_error": False,
                "structured_output": {"outcome": "done", "handoff": 7},
            }
        ),
        build_outcome_response("done"),
    )
    start_run("pair", "issue #9", project)
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "plan: done\nbuild: done\nEND · spent Ns\n"
    assert captured.err == ""
    assert find_event(project, "plan#1", "end")["handoff"] == "7"
    assert read_spawn_prompts(project)[1] == "issue #9\n\nHandoff from plan:\n7"


def test_map_all_passes_when_every_fanned_out_node_passes(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "fan")
    start_run("fan", "input", project)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "checks/lint: pass",
        "checks/typecheck: pass",
        "checks: pass",
        "END · spent Ns",
    ]
    assert captured.err == ""
    [run_record] = list_run_records()
    assert read_project_state() == {
        "workflow": "fan",
        "run_record": str(run_record),
        "input": "input",
        "node": "END",
        "visits": {"checks": 1},
        "budget": {},
        "variables": {},
        "visit_budgets": {},
        "node_runs": {"checks": 1, "lint": 1, "typecheck": 1},
        "spent_time": ANY_SPENT_SECONDS,
        "spent_cost": 0,
    }
    assert drop_event_time(find_event(project, "checks#1", "start")) == {
        "event": "start",
        "node": "checks#1",
        "kind": "map",
        "handoff": None,
    }
    for node_run_name in ["lint#1", "typecheck#1"]:
        assert drop_event_time(find_event(project, node_run_name, "start")) == {
            "event": "start",
            "node": node_run_name,
            "kind": "command",
            "handoff": None,
            "map": "checks",
        }
        assert drop_event_time(find_event(project, node_run_name, "end")) == {
            "event": "end",
            "node": node_run_name,
            "outcome": "pass",
            "tone": "success",
            "handoff": None,
            "target": None,
            "map": "checks",
            "cost": 0,
        }
    assert drop_event_time(find_event(project, "checks#1", "end")) == {
        "event": "end",
        "node": "checks#1",
        "outcome": "pass",
        "tone": "success",
        "handoff": "lint: pass\n\ntypecheck: pass",
        "target": "END",
        "map": None,
        "cost": 0,
        "spent_time": ANY_SPENT_SECONDS,
        "spent_cost": 0,
    }


def test_map_all_fails_with_the_handoff_of_the_failed_fanned_out_command(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "fan", {"nodes.typecheck.command": "false"})
    start_run("fan", "input", project)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "checks/lint: pass",
        "checks/typecheck: fail",
        "checks: fail",
        "END · spent Ns",
    ]
    assert captured.err == ""
    assert find_event(project, "checks#1", "end")["handoff"] == (
        "lint: pass\n\ntypecheck: fail\n" + build_command_handoff("false", 1, "fail", "typecheck#1")
    )


@pytest.mark.parametrize(
    ("handoff_mode", "expects_built_handoff"),
    [
        pytest.param("output", True, id="output"),
        pytest.param("forward", False, id="forward"),
        pytest.param("none", False, id="none"),
    ],
)
def test_a_map_node_composes_the_block_of_a_fanned_out_command_node_run_from_its_outcome_entry(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    handoff_mode: str,
    expects_built_handoff: bool,
) -> None:
    write_workflow(
        project,
        "fan",
        {
            "nodes.lint.outcomes": [
                {"name": "pass", "exit": 0, "handoff": handoff_mode},
                {"name": "fail", "exit": "catchall"},
            ]
        },
    )
    start_run("fan", "input", project)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "checks/lint: pass",
        "checks/typecheck: pass",
        "checks: pass",
        "END · spent Ns",
    ]
    assert captured.err == ""
    lint_block = "lint: pass"
    if expects_built_handoff:
        lint_block += "\n" + build_command_handoff("true", 0, "pass", "lint#1")
    assert find_event(project, "checks#1", "end")["handoff"] == f"{lint_block}\n\ntypecheck: pass"


@pytest.mark.parametrize(
    ("commands", "reviewer_words", "chosen_entry", "target_lines"),
    [
        pytest.param(
            {"spec-review": STALE_COMMAND, "standards-review": "false"},
            ("pass", "stale", "fail", "pass"),
            ("stale", "attention", "restate"),
            ["restate: done"],
            id="one-stale-and-one-fail",
        ),
        pytest.param(
            {"spec-review": MISSING_COMMAND, "standards-review": "false"},
            ("pass", "failure", "fail", "pass"),
            ("broken", "attention", "repair"),
            ["repair: done"],
            id="one-failure-and-one-fail",
        ),
        pytest.param(
            {"spec-review": STALE_COMMAND, "standards-review": MISSING_COMMAND},
            ("pass", "stale", "failure", "pass"),
            ("stale", "attention", "restate"),
            ["restate: done"],
            id="one-stale-and-one-failure",
        ),
        pytest.param(
            {},
            ("pass", "pass", "pass", "pass"),
            ("pass", "success", "END"),
            [],
            id="four-pass",
        ),
        pytest.param(
            {"spec-review": "false"},
            ("pass", "fail", "pass", "pass"),
            ("fail", "failure", "rework"),
            ["rework: done"],
            id="one-fail-among-pass",
        ),
    ],
)
def test_a_map_node_takes_the_first_outcome_entry_whose_condition_holds(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    commands: dict[str, str],
    reviewer_words: tuple[str, str, str, str],
    chosen_entry: tuple[str, str, str],
    target_lines: list[str],
) -> None:
    write_workflow(
        project,
        "review_outcomes",
        {f"nodes.{reviewer}.command": command for reviewer, command in commands.items()},
    )
    start_run("review_outcomes", "input", project)
    captured = capsys.readouterr()
    reviewers = ("overengineering-review", "spec-review", "standards-review", "test-review")
    outcome_name = chosen_entry[0]
    assert list_progress_lines(captured.out) == [
        *(f"review/{name}: {word}" for name, word in zip(reviewers, reviewer_words, strict=True)),
        f"review: {outcome_name}",
        *target_lines,
        "END · spent Ns",
    ]
    assert captured.err == ""
    review_end = find_event(project, "review#1", "end")
    assert (review_end["outcome"], review_end["tone"], review_end["target"]) == chosen_entry


@pytest.mark.parametrize(
    ("outcome_entries", "commands", "lint_word", "typecheck_word", "chosen_outcome"),
    [
        pytest.param(
            [{"name": "holds", "any": "pass"}, {"name": "else"}],
            {"typecheck": "false"},
            "pass",
            "fail",
            "holds",
            id="any-with-one-branch",
        ),
        pytest.param(
            [{"name": "holds", "any": "pass"}, {"name": "else"}],
            {"lint": "false", "typecheck": "false"},
            "fail",
            "fail",
            "else",
            id="any-with-no-branch",
        ),
        pytest.param(
            [{"name": "holds", "any": ["fail", "FAILURE"]}, {"name": "else"}],
            {"typecheck": MISSING_COMMAND},
            "pass",
            "failure",
            "holds",
            id="any-of-a-list-with-a-failed-branch",
        ),
        pytest.param(
            [{"name": "holds", "all": ["pass", "FAILURE"]}, {"name": "else"}],
            {"typecheck": MISSING_COMMAND},
            "pass",
            "failure",
            "holds",
            id="all-of-a-list-with-a-failed-branch",
        ),
        pytest.param(
            [{"name": "holds", "all": ["pass", "FAILURE"]}, {"name": "else"}],
            {"typecheck": "false"},
            "pass",
            "fail",
            "else",
            id="all-of-a-list-with-a-branch-outside-it",
        ),
        pytest.param(
            [{"name": "done"}],
            {"lint": "false", "typecheck": MISSING_COMMAND},
            "fail",
            "failure",
            "done",
            id="single-outcome-entry",
        ),
    ],
)
def test_a_condition_holds_by_the_outcomes_that_the_branches_give(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    outcome_entries: list[dict[str, object]],
    commands: dict[str, str],
    lint_word: str,
    typecheck_word: str,
    chosen_outcome: str,
) -> None:
    write_workflow(
        project,
        "fan",
        {
            "nodes.checks.outcomes": outcome_entries,
            "nodes.checks.transitions": {entry["name"]: "END" for entry in outcome_entries},
            **{f"nodes.{node_name}.command": command for node_name, command in commands.items()},
        },
    )
    start_run("fan", "input", project)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        f"checks/lint: {lint_word}",
        f"checks/typecheck: {typecheck_word}",
        f"checks: {chosen_outcome}",
        "END · spent Ns",
    ]
    assert captured.err == ""


def test_map_fanned_out_nodes_run_in_parallel(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Each fanned-out node waits for the marker file of the other one.
    write_workflow(project, "rendezvous")
    install_script(FIXTURES_DIR / "scripts" / "await.sh", project / "await")
    start_run("rendezvous", "input", project)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "checks/left: pass",
        "checks/right: pass",
        "checks: pass",
        "END · spent Ns",
    ]
    assert captured.err == ""


def test_a_map_node_takes_its_last_outcome_entry_when_a_branch_gives_an_outcome_that_no_condition_names(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project,
        "review_fan",
        {
            "nodes.review.outcomes": ["done", "skip"],
            "nodes.checks.outcomes": [{"name": "reviewed", "any": "done"}, {"name": "skipped"}],
            "nodes.checks.transitions": {"reviewed": "END", "skipped": "END"},
        },
    )
    queue_agent_responses(project, "reviewer", build_outcome_response("skip", "Nothing to review."))
    start_run("review_fan", "input", project)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "checks/lint: pass",
        "checks/review: skip",
        "checks: skipped",
        "END · spent Ns",
    ]
    assert captured.err == ""
    checks_end = find_event(project, "checks#1", "end")
    assert (checks_end["outcome"], checks_end["handoff"]) == (
        "skipped",
        "review: skip\nNothing to review.\n\nlint: pass",
    )
    review_end = find_event(project, "review#1", "end")
    assert (review_end["outcome"], review_end["target"]) == ("skip", None)


def test_a_failed_fanned_out_node_run_ends_its_branch_and_the_other_branch_goes_on(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project,
        "fan",
        {
            "nodes.lint.command": WAIT_FOR_A_FAILURE_EVENT_COMMAND,
            "nodes.typecheck.command": MISSING_COMMAND,
        },
    )
    start_run("fan", "input", project)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "checks/lint: pass",
        "checks/typecheck: failure",
        "checks: fail",
        "END · spent Ns",
    ]
    assert captured.err == ""
    assert read_project_state()["node"] == "END"
    failure_message = (
        "node 'typecheck': spawn failure: [Errno 2] No such file or directory: "
        "'workgraph-no-such-cmd'"
    )
    typecheck_end = find_event(project, "typecheck#1", "end")
    assert "outcome" not in typecheck_end
    assert typecheck_end["target"] is None
    assert typecheck_end["failure"] == failure_message
    assert find_event(project, "checks#1", "end")["handoff"] == (
        f"lint: pass\n\ntypecheck: FAILURE\n{failure_message}"
    )


def test_a_map_node_run_that_reaches_its_visit_budget_takes_its_budget_transition(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "fan_loop")
    start_run("fan_loop", "input", project)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "checks/lint: pass",
        "checks/typecheck: pass",
        "checks: pass",
        "checks/lint: pass",
        "checks/typecheck: pass",
        "checks: pass",
        "END · spent Ns",
    ]
    assert captured.err == ""
    assert read_project_state()["visits"] == {"checks": 2}
    [budget_event] = read_project_journal_events(Path(), "budget")
    assert (budget_event["node"], budget_event["budget"], budget_event["target"]) == (
        "checks",
        "checks.budget.visits",
        "END",
    )


def test_resume_reruns_the_entire_fan_out(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "fan_loop", {"nodes.checks.budget.transitions": None})
    with pytest.raises(BudgetStop) as raised_error:
        start_run("fan_loop", "input", project)
    assert str(raised_error.value) == "node 'checks': checks.budget.visits of 2 reached"
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "checks/lint: pass",
        "checks/typecheck: pass",
        "checks: pass",
        "checks/lint: pass",
        "checks/typecheck: pass",
        "checks: pass",
        "checks: budget",
        "budget at checks · spent Ns",
    ]
    assert captured.err == ""
    with pytest.raises(BudgetStop) as raised_error:
        resume_run(project, value_changes=[("add", "checks.budget.visits", "1")])
    assert str(raised_error.value) == "node 'checks': checks.budget.visits of 3 reached"
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "checks/lint: pass",
        "checks/typecheck: pass",
        "checks: pass",
        "checks: budget",
        "budget at checks · spent Ns",
    ]
    assert captured.err == ""
    assert read_project_state()["visits"] == {"checks": 3}


def test_map_delivers_its_incoming_handoff_to_fanned_out_nodes(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "handoff_into_fan")
    queue_agent_responses(
        project, "planner", build_outcome_response("done", handoff="Watch the edges.")
    )
    queue_agent_responses(project, "linter", build_outcome_response("pass"))
    start_run("handoff_into_fan", "issue #9", project)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "plan: done",
        "checks/lint: pass",
        "checks: pass",
        "END · spent Ns",
    ]
    assert captured.err == ""
    assert read_agent_prompts(project, "linter") == [
        "issue #9\n\nHandoff from plan:\nWatch the edges."
    ]
    assert find_event(project, "lint#1", "start")["handoff"] == {
        "source": "plan",
        "text": "Watch the edges.",
    }


def test_map_reports_one_header_per_node_and_does_not_forward_the_handoff_it_received(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "handoff_through_fan")
    queue_responses(
        project,
        build_outcome_response("done", handoff="Watch the edges."),
        build_outcome_response("done"),
    )
    start_run("handoff_through_fan", "issue #9", project)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "plan: done",
        "checks/lint: pass",
        "checks: pass",
        "build: done",
        "END · spent Ns",
    ]
    assert captured.err == ""
    build_prompt = read_spawn_prompts(project)[-1]
    assert build_prompt == "issue #9\n\nHandoff from checks:\nlint: pass"


def test_map_handoffs_concatenate_in_declaration_order(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "fan_agents")
    queue_agent_responses(project, "linter", build_outcome_response("pass", handoff="Lint clean."))
    queue_agent_responses(project, "reviewer", build_outcome_response("pass", handoff="Two nits."))
    queue_agent_responses(project, "summarizer", build_outcome_response("done"))
    start_run("fan_agents", "issue #9", project)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "checks/lint: pass",
        "checks/review: pass",
        "checks/smoke: pass",
        "checks: pass",
        "summarize: done",
        "END · spent Ns",
    ]
    assert captured.err == ""
    assert read_agent_prompts(project, "summarizer") == [
        "issue #9\n\nHandoff from checks:\n"
        "lint: pass\nLint clean.\n\nreview: pass\nTwo nits.\n\nsmoke: pass"
    ]
    assert "handoff" not in read_project_state()


def test_map_reports_every_fanned_out_node_outcome_and_failure(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "fan_agents", {"nodes.smoke.command": "workgraph-no-such-cmd"})
    queue_agent_responses(project, "linter", build_outcome_response("pass", handoff="Lint clean."))
    queue_agent_responses(project, "reviewer", build_outcome_response("fail"))
    queue_agent_responses(project, "summarizer", build_outcome_response("done"))
    start_run("fan_agents", "issue #9", project)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "checks/lint: pass",
        "checks/review: fail",
        "checks/smoke: failure",
        "checks: fail",
        "summarize: done",
        "END · spent Ns",
    ]
    assert captured.err == ""
    expected_handoff = (
        "lint: pass\nLint clean.\n\nreview: fail\n\nsmoke: FAILURE\n"
        "node 'smoke': spawn failure: [Errno 2] No such file or directory: 'workgraph-no-such-cmd'"
    )
    assert find_event(project, "checks#1", "end")["handoff"] == expected_handoff
    assert read_agent_prompts(project, "summarizer") == [
        f"issue #9\n\nHandoff from checks:\n{expected_handoff}"
    ]


def test_map_sums_the_costs_of_its_fanned_out_agents(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "cost_map")
    queue_agent_responses(project, "tester", build_outcome_response("pass", cost=0.75))
    queue_agent_responses(
        project, "reviewer", json.dumps({"type": "result", "is_error": True, "total_cost_usd": 0.5})
    )
    start_run("cost_map", "input", project)
    captured = capsys.readouterr()
    assert list_progress_lines(captured.out) == [
        "checks/lint: pass",
        "checks/review: failure",
        "checks/test: pass",
        "checks: fail",
        "END · spent Ns · $1.25",
    ]
    assert captured.err == ""
    assert find_event(project, "checks#1", "end")["cost"] == 1.25
    assert read_project_state()["spent_cost"] == 1.25

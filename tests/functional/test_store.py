"""Tests of the run store: the slots agent nodes write and the slots nodes read."""

from pathlib import Path

import pytest

from tests.helpers import (
    build_outcome_response,
    find_event,
    find_flag_value,
    mask_durations,
    queue_agent_responses,
    read_node_run_file,
    read_project_state,
    read_spawn_argv,
    read_spawn_prompts,
    write_workflow,
)
from workgraph.cli import main
from workgraph.run import RUN_STATE_DIR

BRIEF_BLOCK = "Store brief:\nBrief."
PLAN_BLOCK = "Store plan:\nPlan."
PLAN_THEN_BRIEF_BLOCKS = f"{PLAN_BLOCK}\n\n{BRIEF_BLOCK}"
BUILD_FRESH_PROMPT = f"issue #9\n\n{PLAN_THEN_BRIEF_BLOCKS}\n\nHandoff from plan:\nPlan."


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


def test_an_agent_node_receives_the_slot_it_reads_before_the_handoff(
    project: Path, fake_claude: None
) -> None:
    write_workflow(project, "store", {"nodes.build.read": ["brief"]})
    queue_design_and_plan(project)
    queue_agent_responses(project, "builder", build_outcome_response("done"))
    assert main(["run", "store", "issue #9"]) == 0
    assert read_agent_prompts(project, "builder") == [
        f"issue #9\n\n{BRIEF_BLOCK}\n\nHandoff from plan:\nPlan."
    ]
    assert read_project_state()["store"] == {"brief": "Brief.", "plan": "Plan."}


def test_an_agent_node_receives_its_slots_in_read_order(project: Path, fake_claude: None) -> None:
    write_workflow(project, "store")
    queue_design_and_plan(project)
    queue_agent_responses(project, "builder", build_outcome_response("done"))
    assert main(["run", "store", "issue #9"]) == 0
    assert read_agent_prompts(project, "builder") == [BUILD_FRESH_PROMPT]


@pytest.mark.parametrize(
    ("second_brief", "delivered_brief"), [("Brief 2.", "Brief 2."), (None, "Brief 1.")]
)
def test_a_slot_holds_the_last_handoff_its_node_reported(
    project: Path, fake_claude: None, second_brief: str | None, delivered_brief: str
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
    assert main(["run", "store", "issue #9"]) == 0
    assert read_agent_prompts(project, "builder") == [
        f"issue #9\n\nStore brief:\n{delivered_brief}"
    ]


def test_a_slot_that_no_node_run_wrote_delivers_no_block(project: Path, fake_claude: None) -> None:
    write_workflow(project, "store")
    queue_design_and_plan(project, brief=None, plan=None)
    queue_agent_responses(project, "builder", build_outcome_response("done"))
    assert main(["run", "store", "issue #9"]) == 0
    assert read_agent_prompts(project, "builder") == ["issue #9"]
    assert "store" not in read_project_state()


@pytest.mark.parametrize(
    ("rework_handoff", "expected_last_part"),
    [
        ("Again.", "Handoff from build:\nAgain."),
        (None, "The run re-entered build with no handoff."),
    ],
)
def test_a_resumed_spawn_receives_the_slots_then_the_handoff_or_the_fixed_line(
    project: Path, fake_claude: None, rework_handoff: str | None, expected_last_part: str
) -> None:
    write_workflow(project, "store")
    queue_design_and_plan(project)
    queue_agent_responses(
        project,
        "builder",
        build_outcome_response("rework", rework_handoff, session="build-1"),
        build_outcome_response("done", session="build-1"),
    )
    assert main(["run", "store", "issue #9"]) == 0
    resumed_argv = read_spawn_argv(project)[3]
    assert find_flag_value(resumed_argv, "--resume") == "build-1"
    assert read_spawn_prompts(project)[3] == f"{PLAN_THEN_BRIEF_BLOCKS}\n\n{expected_last_part}"


def test_the_fallback_spawn_receives_the_slots_in_the_fresh_prompt(
    project: Path, fake_claude: None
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
    assert main(["run", "store", "issue #9"]) == 0
    resumed_argv, fallback_argv = read_spawn_argv(project)[3:5]
    assert find_flag_value(resumed_argv, "--resume") == "build-1"
    assert "--resume" not in fallback_argv
    assert read_spawn_prompts(project)[4] == (
        f"issue #9\n\n{PLAN_THEN_BRIEF_BLOCKS}\n\nHandoff from build:\nAgain."
    )


def test_a_resume_after_a_failure_keeps_the_store(project: Path, fake_claude: None) -> None:
    write_workflow(project, "store")
    queue_design_and_plan(project)
    queue_agent_responses(project, "builder", "EXIT1")
    assert main(["run", "store", "issue #9"]) == 2
    assert read_project_state()["store"] == {"brief": "Brief.", "plan": "Plan."}
    queue_agent_responses(project, "builder", build_outcome_response("done"))
    assert main(["resume"]) == 0
    assert read_agent_prompts(project, "builder") == [BUILD_FRESH_PROMPT, BUILD_FRESH_PROMPT]


def test_a_discarded_run_starts_with_an_empty_store(project: Path, fake_claude: None) -> None:
    write_workflow(project, "store")
    queue_design_and_plan(project)
    queue_agent_responses(project, "builder", "EXIT1")
    assert main(["run", "store", "issue #9"]) == 2
    queue_design_and_plan(project, brief=None, plan=None)
    queue_agent_responses(project, "builder", build_outcome_response("done"))
    assert main(["run", "--discard", "store", "issue #9"]) == 0
    assert read_agent_prompts(project, "builder")[1] == "issue #9"
    assert "store" not in read_project_state()


def test_a_fanned_out_node_writes_its_slot_and_reads_the_store_from_before_the_fan_out(
    project: Path, fake_claude: None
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
    assert main(["run", "store_fan", "issue #9"]) == 0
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
    assert read_project_state()["store"] == {"brief": "Brief.", "critique": "Critique 2."}


def build_delivery_path(directory: Path, label: str) -> Path:
    """Return the directory a report-delivery command wrote in the working directory."""
    return directory / f"delivered-{label}"


def test_a_command_node_finds_the_slots_and_the_handoff_in_files(
    project: Path, fake_claude: None, report_delivery: None
) -> None:
    target = project / "target"
    target.mkdir()
    write_workflow(project, "store", {"nodes.check.command": "report-delivery check"})
    queue_agent_responses(target, "designer", build_outcome_response("done", "Brief."))
    queue_agent_responses(target, "planner", build_outcome_response("done"))
    queue_agent_responses(target, "builder", build_outcome_response("done", "Built."))
    assert main(["--directory", "target", "run", "store", "issue #9"]) == 0
    delivered = build_delivery_path(target, "check")
    run_directory = target / RUN_STATE_DIR
    store_variable = Path((delivered / "store-variable").read_text())
    handoff_variable = Path((delivered / "handoff-variable").read_text())
    assert store_variable.is_absolute()
    assert store_variable.samefile(run_directory / "check#1.store")
    assert handoff_variable.is_absolute()
    assert handoff_variable.samefile(run_directory / "check#1.handoff")
    assert {path.name: path.read_text() for path in (delivered / "store").iterdir()} == {
        "brief": "Brief."
    }
    assert (delivered / "handoff").read_text() == "Built."


INTERRUPT_UNTIL_INSTRUCTED_THEN_PRINT_FILE_VARIABLES = (
    "sh -c '"
    'if test -z "${WORKGRAPH_INSTRUCTION+set}"; then kill -INT $PPID; sleep 10; fi; '
    'printf "WORKGRAPH_STORE=%s\\nWORKGRAPH_HANDOFF=%s\\nWORKGRAPH_INSTRUCTION=%s\\n" '
    '"$WORKGRAPH_STORE" "$WORKGRAPH_HANDOFF" "$WORKGRAPH_INSTRUCTION"'
    "'"
)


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
    assert main(["--directory", "target", "run", "store", "issue #9"]) == 130
    assert mask_durations(capsys.readouterr().out) == (
        "design: done\nplan: done\nbuild: done\ninterrupted at check · spent Ns\n"
    )
    assert main(["--directory", "target", "resume", "--instruction", "I"]) == 0
    captured = capsys.readouterr()
    assert (mask_durations(captured.out), captured.err) == ("check: pass\nEND · spent Ns\n", "")
    printed_lines = read_node_run_file("check#2", "stdout", target).splitlines()
    printed_variables = dict(line.split("=", 1) for line in printed_lines)
    assert printed_variables == {
        "WORKGRAPH_STORE": f"{target}/.workgraph/run-state/check#2.store",
        "WORKGRAPH_HANDOFF": f"{target}/.workgraph/run-state/check#2.handoff",
        "WORKGRAPH_INSTRUCTION": f"{target}/.workgraph/run-state/check#2.instruction",
    }
    store_directory = Path(printed_variables["WORKGRAPH_STORE"])
    assert {path.name: path.read_text() for path in store_directory.iterdir()} == {
        "brief": "Brief."
    }
    assert Path(printed_variables["WORKGRAPH_HANDOFF"]).read_text() == "Built."
    assert Path(printed_variables["WORKGRAPH_INSTRUCTION"]).read_text() == "I"


def test_a_command_node_without_an_incoming_handoff_runs_with_the_variable_unset(
    project: Path, fake_claude: None, report_delivery: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WORKGRAPH_HANDOFF", "/inherited")
    write_workflow(project, "store", {"nodes.check.command": "report-delivery check"})
    queue_design_and_plan(project)
    queue_agent_responses(project, "builder", build_outcome_response("done"))
    assert main(["run", "store", "issue #9"]) == 0
    assert not (build_delivery_path(project, "check") / "handoff-variable").exists()
    assert not (project / RUN_STATE_DIR / "check#1.handoff").exists()


def test_a_command_node_without_read_runs_with_the_store_variable_unset(
    project: Path, fake_claude: None, report_delivery: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WORKGRAPH_STORE", "/inherited")
    write_workflow(
        project, "store", {"nodes.check.command": "report-delivery check", "nodes.check.read": None}
    )
    queue_design_and_plan(project)
    queue_agent_responses(project, "builder", build_outcome_response("done"))
    assert main(["run", "store", "issue #9"]) == 0
    assert not (build_delivery_path(project, "check") / "store-variable").exists()
    assert not (project / RUN_STATE_DIR / "check#1.store").exists()


def test_an_unwritten_slot_leaves_the_store_directory_empty(
    project: Path, fake_claude: None, report_delivery: None
) -> None:
    write_workflow(project, "store", {"nodes.check.command": "report-delivery check"})
    queue_design_and_plan(project, brief=None)
    queue_agent_responses(project, "builder", build_outcome_response("done"))
    assert main(["run", "store", "issue #9"]) == 0
    store_directory = build_delivery_path(project, "check") / "store"
    assert store_directory.is_dir()
    assert list(store_directory.iterdir()) == []


def test_a_fanned_out_command_node_finds_the_same_files_and_variables(
    project: Path, fake_claude: None, report_delivery: None
) -> None:
    write_workflow(project, "store_fan", {"nodes.probe.command": "report-delivery probe"})
    queue_agent_responses(project, "designer", build_outcome_response("done", "Brief."))
    queue_agent_responses(project, "critic", build_outcome_response("pass"))
    queue_agent_responses(project, "auditor", build_outcome_response("pass"))
    queue_agent_responses(project, "summarizer", build_outcome_response("done"))
    assert main(["run", "store_fan", "issue #9"]) == 0
    delivered = build_delivery_path(project, "probe")
    assert Path((delivered / "store-variable").read_text()).is_absolute()
    assert Path((delivered / "handoff-variable").read_text()).is_absolute()
    assert {path.name: path.read_text() for path in (delivered / "store").iterdir()} == {
        "brief": "Brief."
    }
    assert (delivered / "handoff").read_text() == "Brief."


def test_the_start_event_carries_the_delivered_slots_in_read_order(
    project: Path, fake_claude: None
) -> None:
    write_workflow(project, "store")
    queue_design_and_plan(project)
    queue_agent_responses(project, "builder", build_outcome_response("done"))
    assert main(["run", "store", "issue #9"]) == 0
    assert "store" not in find_event(project, "design#1", "start")
    assert "store" not in find_event(project, "plan#1", "start")
    build_store = find_event(project, "build#1", "start")["store"]
    assert build_store == {"plan": "Plan.", "brief": "Brief."}
    assert list(build_store) == ["plan", "brief"]
    assert find_event(project, "check#1", "start")["store"] == {"brief": "Brief."}


def test_the_start_event_carries_no_store_without_a_delivered_slot(
    project: Path, fake_claude: None
) -> None:
    write_workflow(project, "store")
    queue_design_and_plan(project, brief=None, plan=None)
    queue_agent_responses(project, "builder", build_outcome_response("done"))
    assert main(["run", "store", "issue #9"]) == 0
    assert "store" not in find_event(project, "build#1", "start")


def test_the_start_events_of_fanned_out_nodes_carry_the_store_from_before_the_fan_out(
    project: Path, fake_claude: None
) -> None:
    write_workflow(project, "store_fan")
    queue_agent_responses(project, "designer", build_outcome_response("done", "Brief."))
    queue_agent_responses(project, "critic", build_outcome_response("pass", "Critique."))
    queue_agent_responses(project, "auditor", build_outcome_response("pass"))
    queue_agent_responses(project, "summarizer", build_outcome_response("done"))
    assert main(["run", "store_fan", "issue #9"]) == 0
    assert find_event(project, "audit#1", "start")["store"] == {"brief": "Brief."}
    assert find_event(project, "probe#1", "start")["store"] == {"brief": "Brief."}
    assert "store" not in find_event(project, "review#1", "start")

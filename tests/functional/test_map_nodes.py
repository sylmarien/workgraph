"""Tests for map nodes: fan-out resolution, parallelism, and handoffs."""

import os
import signal
import threading
from contextlib import suppress
from pathlib import Path

import pytest

from tests.helpers import (
    ANY_SPENT_SECONDS,
    FIXTURES_DIR,
    AtLeastSeconds,
    build_outcome_response,
    find_event,
    find_flag_value,
    find_run_record,
    install_script,
    list_run_records,
    mask_durations,
    queue_agent_responses,
    queue_responses,
    read_project_journal,
    read_project_state,
    read_spawn_argv,
    read_spawn_prompts,
    send_signal_when_every_file_exists,
    wait_until_process_group_ends,
    write_workflow,
)
from workgraph import run
from workgraph.cli import main
from workgraph.run import is_in_progress


def test_map_all_passes_when_every_fanned_out_node_passes(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "fan")
    assert main(["run", "fan", "input"]) == 0
    lines = mask_durations(capsys.readouterr().out).splitlines()
    assert sorted(lines[:2]) == ["checks/lint: pass", "checks/typecheck: pass"]
    assert lines[2:] == ["checks: pass", "END · spent Ns"]
    [run_record] = list_run_records()
    assert read_project_state() == {
        "workflow": "fan",
        "run_record": str(run_record),
        "input": "input",
        "node": "END",
        "visits": {"checks": 1},
        "node_runs": {"checks": 1, "lint": 1, "typecheck": 1},
        "spent_time": ANY_SPENT_SECONDS,
        "spent_cost": 0,
    }


def test_map_all_fails_when_one_fanned_out_node_fails(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "fan", {"nodes.typecheck.command": "false"})
    assert main(["run", "fan", "input"]) == 0
    lines = mask_durations(capsys.readouterr().out).splitlines()
    assert sorted(lines[:2]) == ["checks/lint: pass", "checks/typecheck: fail"]
    assert lines[2:] == ["checks: fail", "END · spent Ns"]


def test_map_any_passes_when_one_fanned_out_node_passes(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project, "fan", {"nodes.checks.resolve": "any", "nodes.typecheck.command": "false"}
    )
    assert main(["run", "fan", "input"]) == 0
    lines = mask_durations(capsys.readouterr().out).splitlines()
    # No short-circuit: the failing node still runs and prints before the map resolves.
    assert sorted(lines[:2]) == ["checks/lint: pass", "checks/typecheck: fail"]
    assert lines[2:] == ["checks: pass", "END · spent Ns"]


def test_map_any_fails_when_no_fanned_out_node_passes(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project,
        "fan",
        {
            "nodes.checks.resolve": "any",
            "nodes.lint.command": "false",
            "nodes.typecheck.command": "false",
        },
    )
    assert main(["run", "fan", "input"]) == 0
    assert mask_durations(capsys.readouterr().out).splitlines()[2:] == [
        "checks: fail",
        "END · spent Ns",
    ]


def test_map_fanned_out_nodes_run_in_parallel(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Each node waits for the other's marker file; a serial fan-out times out and fails.
    write_workflow(project, "rendezvous")
    install_script(FIXTURES_DIR / "scripts" / "await.sh", project / "await")
    assert main(["run", "rendezvous", "input"]) == 0
    assert mask_durations(capsys.readouterr().out).splitlines()[2:] == [
        "checks: pass",
        "END · spent Ns",
    ]


def test_map_fanned_out_failure_counts_as_fail_and_never_stops_the_run(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project,
        "fan",
        {"nodes.checks.resolve": "any", "nodes.typecheck.command": "workgraph-no-such-cmd"},
    )
    assert main(["run", "fan", "input"]) == 0
    lines = mask_durations(capsys.readouterr().out).splitlines()
    assert sorted(lines[:2]) == ["checks/lint: pass", "checks/typecheck: fail"]
    assert lines[2:] == ["checks: pass", "END · spent Ns"]
    assert read_project_state()["node"] == "END"


def test_map_visit_limit_takes_the_limit_transition(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "fan_loop")
    assert main(["run", "fan_loop", "input"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 7
    assert lines[2] == "checks: pass"
    assert lines[5] == "checks: pass"
    assert read_project_state()["visits"] == {"checks": 2}


def test_resume_reruns_the_entire_fan_out(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "fan_loop", {"nodes.checks.transitions.LIMIT": None})
    assert main(["run", "fan_loop", "input"]) == 3
    capsys.readouterr()
    assert main(["resume"]) == 3
    captured = capsys.readouterr()
    lines = mask_durations(captured.out).splitlines()
    assert sorted(lines[:2]) == ["checks/lint: pass", "checks/typecheck: pass"]
    assert lines[2:] == ["checks: pass", "escalation at checks · spent Ns"]
    assert "node 'checks' reached its visit limit of 2" in captured.err
    assert read_project_state()["visits"] == {"checks": 2}


def test_map_delivers_its_incoming_handoff_to_fanned_out_nodes(
    project: Path, fake_claude: None
) -> None:
    write_workflow(project, "handoff_into_fan")
    queue_agent_responses(
        project, "planner", build_outcome_response("done", handoff="Watch the edges.")
    )
    queue_agent_responses(project, "linter", build_outcome_response("pass"))
    assert main(["run", "handoff_into_fan", "issue #9"]) == 0
    [lint_prompt] = [
        prompt
        for argv, prompt in zip(read_spawn_argv(project), read_spawn_prompts(project), strict=True)
        if find_flag_value(argv, "--agent") == "linter"
    ]
    assert lint_prompt == "issue #9\n\nHandoff from plan:\nWatch the edges."


def test_map_reports_one_header_per_node_and_does_not_forward_the_handoff_it_received(
    project: Path, fake_claude: None
) -> None:
    write_workflow(project, "handoff_through_fan")
    queue_responses(
        project,
        build_outcome_response("done", handoff="Watch the edges."),
        build_outcome_response("done"),
    )
    assert main(["run", "handoff_through_fan", "issue #9"]) == 0
    build_prompt = read_spawn_prompts(project)[-1]
    assert build_prompt == "issue #9\n\nHandoff from checks:\nlint: pass"


def test_map_handoffs_concatenate_in_declaration_order(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "fan_agents")
    queue_agent_responses(project, "linter", build_outcome_response("pass", handoff="Lint clean."))
    queue_agent_responses(project, "reviewer", build_outcome_response("pass", handoff="Two nits."))
    queue_agent_responses(project, "summarizer", build_outcome_response("done"))
    assert main(["run", "fan_agents", "issue #9"]) == 0
    assert mask_durations(capsys.readouterr().out).splitlines()[3:] == [
        "checks: pass",
        "summarize: done",
        "END · spent Ns",
    ]
    [summarize_prompt] = [
        prompt
        for argv, prompt in zip(read_spawn_argv(project), read_spawn_prompts(project), strict=True)
        if find_flag_value(argv, "--agent") == "summarizer"
    ]
    assert summarize_prompt == (
        "issue #9\n\nHandoff from checks:\n"
        "lint: pass\nLint clean.\n\nreview: pass\nTwo nits.\n\nsmoke: pass"
    )
    assert "handoff" not in read_project_state()


def test_map_reports_every_fanned_out_node_outcome_and_failure(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "fan_agents", {"nodes.smoke.command": "workgraph-no-such-cmd"})
    queue_agent_responses(project, "linter", build_outcome_response("pass", handoff="Lint clean."))
    queue_agent_responses(project, "reviewer", build_outcome_response("fail"))
    queue_agent_responses(project, "summarizer", build_outcome_response("done"))
    assert main(["run", "fan_agents", "issue #9"]) == 0
    expected_handoff = (
        "lint: pass\nLint clean.\n\nreview: fail\n\nsmoke: failure\n"
        "node 'smoke': spawn failure: [Errno 2] No such file or directory: 'workgraph-no-such-cmd'"
    )
    [summarize_prompt] = [
        prompt
        for argv, prompt in zip(read_spawn_argv(project), read_spawn_prompts(project), strict=True)
        if find_flag_value(argv, "--agent") == "summarizer"
    ]
    assert summarize_prompt == f"issue #9\n\nHandoff from checks:\n{expected_handoff}"
    capsys.readouterr()
    assert main(["show-node", "checks"]) == 0
    assert capsys.readouterr().out.endswith(f"\n── handoff ──\n{expected_handoff}\n\n")


def test_a_failed_fanned_out_command_fills_its_block_with_its_handoff(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "fan", {"nodes.typecheck.command": "false"})
    assert main(["run", "fan", "input"]) == 0
    lines = mask_durations(capsys.readouterr().out).splitlines()
    assert sorted(lines[:2]) == ["checks/lint: pass", "checks/typecheck: fail"]
    assert lines[2:] == ["checks: fail", "END · spent Ns"]
    assert find_event(project, "checks#1", "end")["handoff"] == (
        "lint: pass\n\n"
        "typecheck: fail\n"
        "false\n"
        "exit 1\n"
        f"{find_run_record(project) / 'typecheck#1.stdout'}\n"
        f"{find_run_record(project) / 'typecheck#1.stderr'}"
    )


@pytest.mark.parametrize(
    "signal_number",
    [signal.SIGINT, signal.SIGTERM, signal.SIGHUP],
    ids=["sigint", "sigterm", "sighup"],
)
def test_an_interrupt_cancels_every_fanned_out_spawn(project: Path, signal_number: int) -> None:
    write_workflow(
        project,
        "sleeps",
        {
            "nodes.slow.command": "sh -c 'echo $$ > slow.part; mv slow.part slow.pid; sleep 60'",
            "nodes.slower.command": "sh -c 'echo $$ > slower.part; mv slower.part slower.pid; sleep 60'",
        },
    )
    pid_files = [project / "slow.pid", project / "slower.pid"]
    # A test session under nohup ignores SIGHUP, and main keeps an ignored SIGHUP ignored.
    original_sighup_handler = signal.signal(signal.SIGHUP, signal.SIG_DFL)
    send_signal_when_every_file_exists(pid_files, signal_number)
    try:
        assert main(["run", "sleeps", "input"]) == 130
        for pid_file in pid_files:
            wait_until_process_group_ends(int(pid_file.read_text()))
        assert not is_in_progress(project)
        stop_event = read_project_journal()[-1]
        assert (stop_event["event"], stop_event["reason"], stop_event["node"]) == (
            "stop",
            "interrupted",
            "checks",
        )
        assert read_project_state()["stopped"] == "interrupted"
    finally:
        signal.signal(signal.SIGHUP, original_sighup_handler)
        for pid_file in pid_files:
            if pid_file.exists():
                with suppress(ProcessLookupError):
                    os.killpg(int(pid_file.read_text()), signal.SIGKILL)


def test_a_fanned_out_spawn_that_ends_on_its_own_during_the_cancellation_keeps_its_end_event(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_workflow(
        project,
        "sleeps",
        {
            "nodes.slow.command": "sh -c 'echo ready > slow.part; mv slow.part slow.ready; sleep 1'",
            "nodes.slower.command": "sh -c 'echo ready > slower.part; mv slower.part slower.ready; sleep 1'",
        },
    )
    # Without the kill, each spawn ends with return code 0 while the refusal is set, so it keeps its end event.
    monkeypatch.setattr(run, "_cancel_spawn", lambda process: None)
    send_signal_when_every_file_exists(
        [project / "slow.ready", project / "slower.ready"], signal.SIGINT
    )
    assert main(["run", "sleeps", "input"]) == 130
    end_events = [event for event in read_project_journal() if event["event"] == "end"]
    assert sorted((event["node"], event["outcome"]) for event in end_events) == [
        ("slow#1", "pass"),
        ("slower#1", "pass"),
    ]


def test_an_interrupt_during_the_sigint_wait_at_the_hard_limit_cuts_every_fanned_out_node_run(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project,
        "sleeps_hard_limit",
        {
            "nodes.slow.command": 'sh -c \'echo $$ > slow.pid; trap "touch slow.got-int" INT;'
            " while :; do sleep 0.1; done'",
            "nodes.slower.command": 'sh -c \'echo $$ > slower.pid; trap "touch slower.got-int" INT;'
            " while :; do sleep 0.1; done'",
        },
    )
    pid_files = [project / "slow.pid", project / "slower.pid"]

    def kill_spawn_process_groups() -> None:
        for pid_file in pid_files:
            if pid_file.exists():
                with suppress(ProcessLookupError):
                    os.killpg(int(pid_file.read_text()), signal.SIGKILL)

    # A timer kills the spawn process groups after 40 s.
    hang_cleanup_timer = threading.Timer(40, kill_spawn_process_groups)
    hang_cleanup_timer.daemon = True
    # A spawn creates its got-int file on the SIGINT of the hard limit.
    send_signal_when_every_file_exists(
        [project / "slow.got-int", project / "slower.got-int"], signal.SIGINT
    )
    try:
        hang_cleanup_timer.start()
        assert main(["run", "sleeps_hard_limit", "input"]) == 130
        captured = capsys.readouterr()
        assert mask_durations(captured.out) == "interrupted at checks · spent Ns\n"
        assert captured.err == ""
        journal = read_project_journal()
        assert [event for event in journal if event["event"] == "end"] == []
        stop_event = journal[-1]
        del stop_event["time"]
        assert stop_event == {
            "event": "stop",
            "reason": "interrupted",
            "node": "checks",
            "spent_time": AtLeastSeconds(0.5),
            "spent_cost": 0,
            "message": "node 'checks': interrupted",
        }
        [run_record] = list_run_records()
        assert read_project_state() == {
            "workflow": "sleeps_hard_limit",
            "run_record": str(run_record),
            "input": "input",
            "node": "checks",
            "visits": {"checks": 1},
            "node_runs": {"checks": 1, "slow": 1, "slower": 1},
            "spent_time": AtLeastSeconds(0.5),
            "spent_cost": 0,
            "stopped": "interrupted",
        }
        assert not is_in_progress(project)
        for pid_file in pid_files:
            wait_until_process_group_ends(int(pid_file.read_text()))
    finally:
        hang_cleanup_timer.cancel()
        # Kill the spawns, which loop forever.
        kill_spawn_process_groups()

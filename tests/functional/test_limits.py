"""Tests for visit limits, time budgets, and time grants."""

import json
import os
import signal
import time
from contextlib import suppress
from pathlib import Path

import pytest

from tests.helpers import (
    PLANNER_DEFINITION,
    RUN_STATE_DIR,
    STATE_FILE,
    AtLeastSeconds,
    build_outcome_response,
    list_run_records,
    mask_durations,
    queue_responses,
    read_node_run_file,
    read_project_journal,
    read_project_state,
    read_spawn_prompts,
    send_signal_when_every_file_exists,
    wait_until_process_group_ends,
    write_agent,
    write_workflow,
)
from workgraph.cli import main
from workgraph.run import (
    is_in_progress,
)


def test_visit_limit_takes_the_limit_transition(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "spin")
    assert main(["run", "spin", "input"]) == 0
    assert mask_durations(capsys.readouterr().out) == "spin: pass\nspin: pass\nEND · spent Ns\n"
    assert read_project_state()["visits"] == {"spin": 2}


def test_visit_limit_without_limit_transition_escalates(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "spin", {"nodes.spin.transitions.LIMIT": None})
    assert main(["run", "spin", "input"]) == 3
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "spin: pass\nspin: pass\nescalation at spin · spent Ns\n"
    assert "node 'spin' reached its visit limit of 2" in captured.err
    assert "has no LIMIT transition" in captured.err
    assert read_project_state()["stopped"] == "escalation"


def test_a_malformed_visit_limit_refuses_the_run(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "spin", {"nodes.spin.limits.visits": "3"})
    assert main(["run", "spin", "input"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "spin: node 'spin': 'limits.visits' must be an integer of at least 1\n"
    assert not RUN_STATE_DIR.exists()


def test_reset_outcome_clears_the_visit_count(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "reset")
    assert main(["run", "reset", "input"]) == 0
    assert mask_durations(capsys.readouterr().out) == (
        "check: fail\ncheck: pass\nrecheck: fail\ncheck: fail\ncheck: pass\nrecheck: pass\n"
        "END · spent Ns\n"
    )
    assert read_project_state()["visits"] == {"recheck": 2}


def test_limit_trips_without_an_intervening_reset_outcome(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "spin_with_reset")
    assert main(["run", "spin_with_reset", "input"]) == 0
    assert mask_durations(capsys.readouterr().out) == "spin: pass\nspin: pass\nEND · spent Ns\n"
    assert read_project_state()["visits"] == {"spin": 2}


def test_looping_limit_transitions_escalate(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "spin", {"nodes.spin.transitions.LIMIT": "spin"})
    assert main(["run", "spin", "input"]) == 3
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "spin: pass\nspin: pass\nescalation at spin · spent Ns\n"
    assert "LIMIT transitions loop without running a node" in captured.err
    assert read_project_state()["stopped"] == "escalation"


def test_entries_after_the_grace_re_entry_are_counted(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project,
        "broken",
        {"nodes.check.command": "./fixit", "nodes.check.transitions.fail": "check"},
    )
    assert main(["run", "broken", "input"]) == 2
    fixit = project / "fixit"
    fixit.write_text("#!/bin/sh\ntest -f flag || { touch flag; exit 1; }\n")
    fixit.chmod(0o755)
    assert main(["resume"]) == 0
    assert mask_durations(capsys.readouterr().out) == (
        "check: failure\nfailure at check · spent Ns\ncheck: fail\ncheck: pass\nEND · spent Ns\n"
    )
    assert read_project_state()["visits"] == {"check": 2}


def test_resume_after_an_escalation_grants_one_grace_pass(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "spin", {"nodes.spin.transitions.LIMIT": None})
    assert main(["run", "spin", "input"]) == 3
    capsys.readouterr()
    assert main(["resume"]) == 3
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "spin: pass\nescalation at spin · spent Ns\n"
    assert "node 'spin' reached its visit limit of 2" in captured.err
    assert read_project_state()["visits"] == {"spin": 2}
    assert not is_in_progress(project)


def test_resume_after_a_looping_limit_escalation_grants_one_grace_pass(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "spin", {"nodes.spin.transitions.LIMIT": "spin"})
    assert main(["run", "spin", "input"]) == 3
    capsys.readouterr()
    assert main(["resume"]) == 3
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "spin: pass\nescalation at spin · spent Ns\n"
    assert "LIMIT transitions loop without running a node" in captured.err
    assert read_project_state()["visits"] == {"spin": 2}


def read_spent_time() -> float:
    return float(str(read_project_state()["spent_time"]))


def test_soft_limit_stops_the_run_before_the_next_node(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "soft")
    assert main(["run", "soft", "input"]) == 5
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "wait: pass\nwait: budget\nbudget at wait · spent Ns\n"
    assert captured.err == "node 'wait': soft time limit of 0.1 s reached\n"
    [run_record] = list_run_records()
    assert read_project_state() == {
        "workflow": "soft",
        "run_record": str(run_record),
        "input": "input",
        "node": "wait",
        "visits": {"wait": 1},
        "node_runs": {"wait": 1},
        "spent_time": AtLeastSeconds(0.2),
        "spent_cost": 0,
        "stopped": "budget",
        "reason": "node 'wait': soft time limit of 0.1 s reached",
    }
    assert not is_in_progress(project)


def test_resume_past_a_limit_needs_a_grant(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "soft")
    assert main(["run", "soft", "input"]) == 5
    state_before = read_project_state()
    capsys.readouterr()
    assert main(["resume"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert (
        captured.err
        == "the run is at or past its soft time limit of 0.1 s; pass --add-time to resume\n"
    )
    assert read_project_state() == state_before
    assert not is_in_progress(project)


def test_resume_with_a_grant_that_stays_under_the_spent_time_is_refused(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "soft")
    assert main(["run", "soft", "input"]) == 5
    state_before = read_project_state()
    capsys.readouterr()
    assert main(["resume", "--add-time", "0.05"]) == 1
    assert "soft time limit of 0.15 s" in capsys.readouterr().err
    assert read_project_state() == state_before


def test_budget_stop_resume_with_a_grant_enters_the_node_as_a_grace_entry(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "soft")
    assert main(["run", "soft", "input"]) == 5
    capsys.readouterr()
    assert main(["resume", "--add-time", "0.25"]) == 5
    assert (
        mask_durations(capsys.readouterr().out)
        == "wait: pass\nwait: budget\nbudget at wait · spent Ns\n"
    )
    assert read_project_state()["visits"] == {"wait": 1}
    assert read_spent_time() >= 0.4


def test_budget_stop_keeps_the_pending_handoff_for_the_resume(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "soft_handoff")
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, build_outcome_response("done", handoff="Split the work in two."))
    assert main(["run", "soft_handoff", "issue #9"]) == 5
    assert (
        mask_durations(capsys.readouterr().out)
        == "plan: done\nwait: pass\nbuild: budget\nbudget at build · spent Ns\n"
    )
    assert read_project_state()["handoff"] == ["plan", "Split the work in two."]
    queue_responses(project, build_outcome_response("done"))
    assert main(["resume", "--add-time", "1s"]) == 0
    assert mask_durations(capsys.readouterr().out) == "build: done\nEND · spent Ns\n"
    prompts = read_spawn_prompts(project)
    assert prompts == ["issue #9", "issue #9\n\nHandoff from plan:\nSplit the work in two."]
    assert read_project_state()["node"] == "END"


def test_resume_adds_to_the_stored_spent_time(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "minimal")
    assert main(["run", "minimal", "input"]) == 0
    STATE_FILE.write_text(
        json.dumps(
            {**read_project_state(), "node": "check", "stopped": "failure", "spent_time": 100}
        )
    )
    capsys.readouterr()
    assert main(["resume"]) == 0
    assert capsys.readouterr().out == "check: pass\nEND · spent 1m40s\n"
    assert read_project_state()["node"] == "END"
    assert read_spent_time() >= 100


def test_hard_limit_cuts_the_node_run_as_a_failure(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "hard")
    assert main(["run", "hard", "input"]) == 2
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "wait: failure\nfailure at wait · spent Ns\n"
    assert captured.err == "node 'wait': hard time limit of 0.3 s reached\n"
    [run_record] = list_run_records()
    assert read_project_state() == {
        "workflow": "hard",
        "run_record": str(run_record),
        "input": "input",
        "node": "wait",
        "visits": {"wait": 1},
        "node_runs": {"wait": 1},
        "spent_time": AtLeastSeconds(0.3),
        "spent_cost": 0,
        "stopped": "failure",
        "reason": "node 'wait': hard time limit of 0.3 s reached",
    }
    assert not is_in_progress(project)


def test_the_hard_limit_kills_the_descendants_of_the_node_run(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project, "hard", {"nodes.wait.command": "sh -c '(sleep 1; touch marker) & wait'"}
    )
    assert main(["run", "hard", "input"]) == 2
    assert capsys.readouterr().err == "node 'wait': hard time limit of 0.3 s reached\n"
    time.sleep(1.5)
    assert not (project / "marker").exists()


def test_the_hard_limit_kills_a_spawn_that_ignores_sigint_after_the_wait(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "hard", {"nodes.wait.command": "sh -c 'trap \"\" INT; sleep 30'"})
    assert main(["run", "hard", "input"]) == 2
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "wait: failure\nfailure at wait · spent Ns\n"
    assert captured.err == "node 'wait': hard time limit of 0.3 s reached\n"
    stop_event = read_project_journal()[-1]
    assert (stop_event["event"], stop_event["reason"], stop_event["node"]) == (
        "stop",
        "failure",
        "wait",
    )
    # The hard limit of 0.3 s plus the wait of 5 s after the SIGINT.
    assert stop_event["spent_time"] == AtLeastSeconds(5.3)


def test_a_spawn_that_exits_on_sigint_at_the_hard_limit_writes_its_output(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project,
        "hard",
        {"nodes.wait.command": "sh -c 'trap \"echo interrupted; exit 0\" INT; sleep 30 & wait'"},
    )
    assert main(["run", "hard", "input"]) == 2
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "wait: failure\nfailure at wait · spent Ns\n"
    assert captured.err == "node 'wait': hard time limit of 0.3 s reached\n"
    assert read_node_run_file("wait#1", "stdout") == "interrupted\n"
    stop_event = read_project_journal()[-1]
    assert (stop_event["event"], stop_event["reason"], stop_event["node"]) == (
        "stop",
        "failure",
        "wait",
    )
    assert stop_event["spent_time"] == AtLeastSeconds(0.3)


def test_the_hard_limit_kills_a_descendant_outside_the_process_group_of_a_spawn_that_exits_on_sigint(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project,
        "hard",
        {
            "nodes.wait.command": "sh -c 'setsid sleep 30 & echo $! > child.pid;"
            ' trap "exit 0" INT; wait\''
        },
    )
    # setsid makes the sleep the leader of its own process group.
    child_pid_file = project / "child.pid"
    try:
        assert main(["run", "hard", "input"]) == 2
        captured = capsys.readouterr()
        assert mask_durations(captured.out) == "wait: failure\nfailure at wait · spent Ns\n"
        assert captured.err == "node 'wait': hard time limit of 0.3 s reached\n"
        stop_event = read_project_journal()[-1]
        assert (stop_event["event"], stop_event["reason"], stop_event["node"]) == (
            "stop",
            "failure",
            "wait",
        )
        assert stop_event["spent_time"] == AtLeastSeconds(0.3)
        wait_until_process_group_ends(int(child_pid_file.read_text()))
    finally:
        # Kill the sleep, which is outside the spawn's process group.
        if child_pid_file.exists():
            with suppress(ProcessLookupError):
                os.killpg(int(child_pid_file.read_text()), signal.SIGKILL)


def test_an_interrupt_during_the_sigint_wait_at_the_hard_limit_cuts_the_node_run(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project,
        "hard",
        {
            "nodes.wait.command": 'sh -c \'echo $$ > spawn.pid; trap "touch got-int" INT;'
            " while :; do sleep 0.1; done'"
        },
    )
    spawn_pid_file = project / "spawn.pid"
    # The spawn creates got-int on the SIGINT of the hard limit.
    send_signal_when_every_file_exists([project / "got-int"], signal.SIGINT)
    try:
        assert main(["run", "hard", "input"]) == 130
        captured = capsys.readouterr()
        assert mask_durations(captured.out) == "interrupted at wait · spent Ns\n"
        assert captured.err == ""
        journal = read_project_journal()
        stop_event = journal[-1]
        del stop_event["time"]
        assert stop_event == {
            "event": "stop",
            "reason": "interrupted",
            "node": "wait",
            "spent_time": AtLeastSeconds(0.3),
            "spent_cost": 0,
            "message": "node 'wait': interrupted",
        }
        assert [event for event in journal if event["event"] == "end"] == []
        [run_record] = list_run_records()
        assert read_project_state() == {
            "workflow": "hard",
            "run_record": str(run_record),
            "input": "input",
            "node": "wait",
            "visits": {"wait": 1},
            "node_runs": {"wait": 1},
            "spent_time": AtLeastSeconds(0.3),
            "spent_cost": 0,
            "stopped": "interrupted",
        }
        assert not is_in_progress(project)
        wait_until_process_group_ends(int(spawn_pid_file.read_text()))
    finally:
        # Kill the spawn, which loops forever.
        if spawn_pid_file.exists():
            with suppress(ProcessLookupError):
                os.killpg(int(spawn_pid_file.read_text()), signal.SIGKILL)


def test_hard_cut_resume_without_a_grant_is_refused(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "hard")
    assert main(["run", "hard", "input"]) == 2
    state_before = read_project_state()
    capsys.readouterr()
    assert main(["resume"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert (
        captured.err
        == "the run is at or past its hard time limit of 0.3 s; pass --add-time to resume\n"
    )
    assert read_project_state() == state_before


def test_hard_cut_resume_with_a_grant_is_a_grace_entry(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "hard")
    assert main(["run", "hard", "input"]) == 2
    capsys.readouterr()
    assert main(["resume", "--add-time", "1s"]) == 0
    assert mask_durations(capsys.readouterr().out) == "wait: pass\nEND · spent Ns\n"
    assert read_project_state()["visits"] == {"wait": 1}


INTERRUPT_AT_A_TIME_LIMIT_CASES = pytest.mark.parametrize(
    ("limit_kind", "run_overrides", "resume_overrides"),
    [
        ("soft", {}, {"nodes.wait.transitions.pass": "END"}),
        ("hard", {"budget.time_hard": 5}, {"budget.time_hard": 0.1}),
    ],
)


def interrupt_the_run_at_a_time_limit(
    project: Path,
    limit_kind: str,
    run_overrides: dict[str, object],
    resume_overrides: dict[str, object],
) -> None:
    """Interrupt the run after 0.2 s, then rewrite the workflow so the run is past its limit."""
    write_workflow(
        project,
        limit_kind,
        {"nodes.wait.command": "sh -c 'sleep 0.2; kill -INT $PPID; sleep 60'", **run_overrides},
    )
    assert main(["run", limit_kind, "input"]) == 130
    write_workflow(project, limit_kind, {"nodes.wait.command": "true", **resume_overrides})


@INTERRUPT_AT_A_TIME_LIMIT_CASES
def test_a_resume_after_an_interrupt_at_or_past_a_time_limit_is_refused_without_a_grant(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    limit_kind: str,
    run_overrides: dict[str, object],
    resume_overrides: dict[str, object],
) -> None:
    interrupt_the_run_at_a_time_limit(project, limit_kind, run_overrides, resume_overrides)
    state_before = read_project_state()
    capsys.readouterr()
    assert main(["resume"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        f"the run is at or past its {limit_kind} time limit of 0.1 s; pass --add-time to resume\n"
    )
    assert read_project_state() == state_before


@INTERRUPT_AT_A_TIME_LIMIT_CASES
def test_a_resume_after_an_interrupt_at_or_past_a_time_limit_runs_with_a_grant(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    limit_kind: str,
    run_overrides: dict[str, object],
    resume_overrides: dict[str, object],
) -> None:
    interrupt_the_run_at_a_time_limit(project, limit_kind, run_overrides, resume_overrides)
    capsys.readouterr()
    assert main(["resume", "--add-time", "1s"]) == 0
    assert mask_durations(capsys.readouterr().out) == "wait: pass\nEND · spent Ns\n"


def test_map_run_counts_the_wall_clock_of_the_fan_out(project: Path) -> None:
    write_workflow(project, "sleeps")
    assert main(["run", "sleeps", "input"]) == 0
    assert read_spent_time() >= 0.3


def test_fanned_out_node_run_cut_by_the_hard_limit_fails_and_the_run_stops_before_the_next_node(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "sleeps_hard_limit")
    assert main(["run", "sleeps_hard_limit", "input"]) == 5
    captured = capsys.readouterr()
    assert sorted(mask_durations(captured.out).splitlines()) == [
        "budget at checks · spent Ns",
        "checks/slow: fail",
        "checks/slower: pass",
        "checks: budget",
        "checks: fail",
    ]
    assert captured.err == "node 'checks': hard time limit of 0.5 s reached\n"
    assert read_project_state()["stopped"] == "budget"
    assert read_spent_time() >= 0.5


def test_grants_accumulate_across_resumes(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "soft", {"nodes.wait.limits.visits": 5})
    assert main(["run", "soft", "input"]) == 5
    assert main(["resume", "--add-time", "0.3"]) == 5
    assert main(["resume", "--add-time", "0.3"]) == 5
    capsys.readouterr()
    assert read_project_state()["added_time"] == pytest.approx(0.6)
    assert main(["status"]) == 0
    output = capsys.readouterr().out
    assert output.startswith("budget at wait · spent ")
    assert output.endswith(
        "node 'wait': soft time limit of 0.7 s reached\nspent time: 1 s\nsoft limit: 0.7 s\n"
    )


def test_grant_lets_a_budget_stopped_run_pass_the_old_limit(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "soft")
    assert main(["run", "soft", "input"]) == 5
    capsys.readouterr()
    assert main(["resume", "--add-time", "1s"]) == 0
    assert capsys.readouterr().out.startswith("wait: pass\nwait: pass\nwait: pass\nEND · spent ")
    assert read_project_state()["visits"] == {"wait": 3}
    assert read_spent_time() >= 0.6


def test_grant_raises_only_the_declared_limits(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "hard")
    assert main(["run", "hard", "input"]) == 2
    STATE_FILE.write_text(json.dumps({**read_project_state(), "added_time": 100}))
    capsys.readouterr()
    assert main(["status"]) == 0
    assert mask_durations(capsys.readouterr().out).endswith(
        "spent time: N s\nhard limit: 100.N s\n"
    )


def test_grant_without_a_declared_time_limit_refuses_the_resume(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "broken")
    assert main(["run", "broken", "input"]) == 2
    state_before = read_project_state()
    capsys.readouterr()
    assert main(["resume", "--add-time", "5m"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "the workflow declares no time limit; drop --add-time\n"
    assert read_project_state() == state_before
    assert not is_in_progress(project)


def test_unparsable_grant_is_a_usage_error(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "soft")
    assert main(["run", "soft", "input"]) == 5
    capsys.readouterr()
    with pytest.raises(SystemExit) as excinfo:
        main(["resume", "--add-time", "5x"])
    assert excinfo.value.code == 2
    assert "invalid duration '5x'" in capsys.readouterr().err
    assert read_project_state()["visits"] == {"wait": 1}


@pytest.mark.parametrize(
    ("time_grant", "message"),
    [("inf", "expected seconds"), ("nan", "expected seconds"), ("9" * 400, "must be finite")],
    ids=["inf", "nan", "digit-string-overflow"],
)
def test_non_finite_time_grant_is_a_usage_error(
    project: Path, capsys: pytest.CaptureFixture[str], time_grant: str, message: str
) -> None:
    with pytest.raises(SystemExit) as excinfo:
        main(["resume", "--add-time", time_grant])
    assert excinfo.value.code == 2
    assert message in capsys.readouterr().err


def test_status_reports_a_budget_stop_with_the_limits(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "soft_with_hard_limit")
    assert main(["run", "soft_with_hard_limit", "input"]) == 5
    capsys.readouterr()
    assert main(["status"]) == 0
    assert mask_durations(capsys.readouterr().out) == (
        "budget at wait · spent Ns\nnode 'wait': soft time limit of 0.N s reached\n"
        "spent time: N s\nsoft limit: 0.N s\nhard limit: N s\n"
    )


def test_a_codex_node_run_stops_at_the_hard_time_limit(
    project: Path, fake_codex: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "rework_hard_limit", {"defaults.harness": "codex"})
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, "SLEEP10")
    assert main(["run", "rework_hard_limit", "input"]) == 2
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "plan: failure\nfailure at plan · spent Ns\n"
    assert captured.err == "node 'plan': hard time limit of 0.3 s reached\n"

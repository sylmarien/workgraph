"""Tests for cost accounting, the cost budget, and cost grants."""

import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from tests.helpers import (
    ANY_SPENT_SECONDS,
    PLANNER_DEFINITION,
    STATE_FILE,
    build_amp_line,
    build_amp_response,
    build_claude_session_event,
    build_codex_event,
    build_codex_response,
    build_codex_thread_event,
    build_codex_usage,
    build_outcome_response,
    build_pi_cache_warm_event,
    build_pi_compaction_event,
    build_pi_message_end,
    build_pi_response,
    build_pi_session_event,
    create_run_record,
    find_event,
    list_run_records,
    mask_durations,
    queue_agent_responses,
    queue_responses,
    queue_usage_responses,
    read_node_run_file,
    read_project_journal,
    read_project_state,
    read_spawn_prompts,
    read_usage_queries,
    set_up_cost_run,
    write_agent,
    write_user_configuration,
    write_workflow,
)
from workgraph.cli import main
from workgraph.run import (
    is_in_progress,
)

# At gpt-5.4 rates this usage costs about 0.22 USD.
CODEX_USAGE_EVENT = build_codex_usage(
    input_tokens=100_000,
    cached_input_tokens=80_000,
    output_tokens=10_000,
    reasoning_output_tokens=4_000,
)


def test_cost_limit_stops_the_run_before_the_next_node(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    set_up_cost_run(project, 1.0)
    assert main(["run", "cost", "input"]) == 5
    captured = capsys.readouterr()
    assert (
        mask_durations(captured.out)
        == "plan: done\nbuild: budget\nbudget at build · spent Ns · $1.00\n"
    )
    assert captured.err == "node 'build': cost limit of 1 USD reached\n"
    [run_record] = list_run_records()
    assert read_project_state() == {
        "workflow": "cost",
        "run_record": str(run_record),
        "input": "input",
        "node": "build",
        "visits": {"plan": 1},
        "node_runs": {"plan": 1},
        "handoff": ["plan", "plan 0"],
        "spent_time": ANY_SPENT_SECONDS,
        "spent_cost": 1.0,
        "stopped": "budget",
        "reason": "node 'build': cost limit of 1 USD reached",
    }


def test_cost_stop_resume_needs_a_sufficient_grant(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    set_up_cost_run(project, 1.5)
    assert main(["run", "cost", "input"]) == 5
    state_before = read_project_state()
    capsys.readouterr()
    assert main(["resume"]) == 1
    assert capsys.readouterr().err == (
        "the run is at or past its cost limit of 1 USD; pass --add-cost to resume\n"
    )
    assert main(["resume", "--add-cost", "0.25"]) == 1
    assert capsys.readouterr().err == (
        "the run is at or past its cost limit of 1.25 USD; pass --add-cost to resume\n"
    )
    assert read_project_state() == state_before
    assert not is_in_progress(project)


def test_cost_grant_enters_the_node_as_a_grace_entry_and_accumulates(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    set_up_cost_run(project, 1.5, 0.5)
    assert main(["run", "cost", "input"]) == 5
    STATE_FILE.write_text(json.dumps({**read_project_state(), "added_cost": 0.3}))
    capsys.readouterr()
    assert main(["resume", "--add-cost", "0.5"]) == 0
    assert mask_durations(capsys.readouterr().out) == "build: done\nEND · spent Ns · $2.00\n"
    assert read_spawn_prompts(project)[1] == "input\n\nHandoff from plan:\nplan 0"
    assert read_project_state()["visits"] == {"plan": 1}
    assert read_project_state()["added_cost"] == 0.8
    assert read_project_state()["spent_cost"] == 2.0


def test_map_sums_the_costs_of_its_fanned_out_agents(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "cost_map")
    queue_agent_responses(project, "tester", build_outcome_response("pass", cost=0.75))
    queue_agent_responses(
        project, "reviewer", json.dumps({"type": "result", "is_error": True, "total_cost_usd": 0.5})
    )
    assert main(["run", "cost_map", "input"]) == 0
    assert read_project_state()["spent_cost"] == 1.25


@pytest.mark.parametrize("cost", [None, "abc", [1], -0.5, float("nan"), float("inf")])
def test_a_result_with_a_missing_or_malformed_cost_adds_nothing(
    project: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    cost: object,
) -> None:
    set_up_cost_run(project, 0.5)
    queue_responses(
        project,
        json.dumps(
            {"type": "result", "structured_output": {"outcome": "done"}, "total_cost_usd": cost}
        ),
        build_outcome_response("done", cost=0.5),
    )
    assert main(["run", "cost", "input"]) == 0
    assert read_project_state()["spent_cost"] == 0.5


def test_a_failed_agent_run_counts_its_cost(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    set_up_cost_run(project)
    queue_responses(
        project, json.dumps({"type": "result", "structured_output": {}, "total_cost_usd": 0.5})
    )
    assert main(["run", "cost", "input"]) == 2
    assert read_project_state()["spent_cost"] == 0.5
    assert read_project_state()["stopped"] == "failure"


@pytest.mark.parametrize("exit_code", [0, 1])
@pytest.mark.parametrize(
    ("response", "failure_when_exit_0", "cost"),
    [
        (build_outcome_response("done", cost=0.5), None, 0.5),
        (build_outcome_response("done"), None, 0),
        (build_outcome_response("rework", cost=0.5), "agent reported no outcome", 0.5),
        (build_outcome_response("rework"), "agent reported no outcome", 0),
        (build_claude_session_event("plan-1"), "agent output holds no result event", 0),
    ],
    ids=[
        "outcome with cost",
        "outcome without cost",
        "unknown outcome with cost",
        "unknown outcome without cost",
        "no result event",
    ],
)
def test_a_claude_node_run_counts_its_reported_cost_whatever_its_exit_and_output(
    project: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    exit_code: int,
    response: str,
    failure_when_exit_0: str | None,
    cost: float,
) -> None:
    write_workflow(project, "agents")
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, f"{response}\tEXIT1" if exit_code else response)
    expected_failure = "agent exited with code 1" if exit_code else failure_when_exit_0
    assert main(["run", "agents", "issue #9"]) == (2 if expected_failure else 0)
    captured_err = capsys.readouterr().err
    if expected_failure:
        assert expected_failure in captured_err
    else:
        assert captured_err == ""
    assert read_project_state()["spent_cost"] == cost
    [end_event] = [event for event in read_project_journal() if event["event"] == "end"]
    assert end_event["cost"] == cost


def test_spent_cost_and_grants_survive_an_escalation(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "spin", {"nodes.spin.transitions.LIMIT": None})
    STATE_FILE.parent.mkdir()
    state = {
        "workflow": "spin",
        "input": "input",
        "node": "spin",
        "visits": {"spin": 2},
        "run_record": str(create_run_record()),
    }
    STATE_FILE.write_text(json.dumps({**state, "spent_cost": 0.5, "added_cost": 0.25}))
    assert main(["resume"]) == 3
    assert read_project_state()["stopped"] == "escalation"
    assert read_project_state()["spent_cost"] == 0.5
    assert read_project_state()["added_cost"] == 0.25


def test_cost_grant_without_a_declared_cost_limit_refuses_the_resume(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "broken")
    assert main(["run", "broken", "input"]) == 2
    state_before = read_project_state()
    capsys.readouterr()
    assert main(["resume", "--add-cost", "5"]) == 1
    assert capsys.readouterr().err == "the workflow declares no cost limit; drop --add-cost\n"
    assert read_project_state() == state_before


@pytest.mark.parametrize("cost_grant", ["0", "-1", "abc", "nan"])
def test_non_positive_cost_grant_is_a_usage_error(
    project: Path, capsys: pytest.CaptureFixture[str], cost_grant: str
) -> None:
    with pytest.raises(SystemExit) as excinfo:
        main(["resume", "--add-cost", cost_grant])
    assert excinfo.value.code == 2
    assert f"invalid cost '{cost_grant}': expected a positive USD number" in capsys.readouterr().err


@pytest.mark.parametrize("cost_grant", ["inf", "1e400"])
def test_non_finite_cost_grant_is_a_usage_error(
    project: Path, capsys: pytest.CaptureFixture[str], cost_grant: str
) -> None:
    with pytest.raises(SystemExit) as excinfo:
        main(["resume", "--add-cost", cost_grant])
    assert excinfo.value.code == 2
    assert f"invalid cost '{cost_grant}': must be finite" in capsys.readouterr().err


def test_status_reports_a_cost_stop_with_the_limits(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "cost_with_time_limit")
    queue_responses(project, build_outcome_response("done", "plan 0", 1.5))
    assert main(["run", "cost_with_time_limit", "input"]) == 5
    STATE_FILE.write_text(json.dumps({**read_project_state(), "added_cost": 0.25}))
    capsys.readouterr()
    assert main(["status"]) == 0
    assert mask_durations(capsys.readouterr().out) == (
        "budget at build · spent Ns · $1.50\nnode 'build': cost limit of 1 USD reached\n"
        "spent time: N s\nsoft limit: N s\nspent cost: 1.50 USD\ncost limit: 1.25 USD\n"
    )


def test_run_ends_on_the_stop_line_with_cost_when_non_zero(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "loop")
    assert main(["run", "loop", "input"]) == 0
    assert mask_durations(capsys.readouterr().out) == "check: fail\ncheck: pass\nEND · spent Ns\n"
    set_up_cost_run(project, 0.25, 0.5)
    assert main(["run", "cost", "input"]) == 0
    assert (
        mask_durations(capsys.readouterr().out)
        == "plan: done\nbuild: done\nEND · spent Ns · $0.75\n"
    )
    # A cost that rounds to $0.00 counts as zero.
    set_up_cost_run(project, 0.001, 0.002)
    assert main(["run", "cost", "input"]) == 0
    assert mask_durations(capsys.readouterr().out) == "plan: done\nbuild: done\nEND · spent Ns\n"


def test_a_codex_node_run_estimates_its_cost_from_its_usage(
    project: Path, fake_codex: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "agents", {"defaults.harness": "codex", "defaults.model": "gpt-5.4"})
    write_agent(project, "planner", PLANNER_DEFINITION)
    # The fake replays a tab-separated response as several stdout lines.
    queue_responses(project, f"{build_codex_response('done')}\t{CODEX_USAGE_EVENT}")
    assert main(["run", "agents", "issue #9"]) == 0
    assert mask_durations(capsys.readouterr().out) == "plan: done\nEND · spent Ns · $0.22\n"
    assert read_project_state()["spent_cost"] == pytest.approx(0.22)


def test_two_codex_node_runs_in_one_agent_session_store_the_sum_of_their_estimated_costs(
    project: Path, fake_codex: None, capsys: pytest.CaptureFixture[str]
) -> None:
    """The resumed spawn reports the cumulative usage of the agent session, twice the first spawn's."""
    write_workflow(project, "rework", {"defaults.harness": "codex", "defaults.model": "gpt-5.4"})
    write_agent(project, "planner", PLANNER_DEFINITION)
    first_response = "\t".join(
        [
            build_codex_thread_event("plan-1"),
            build_codex_response("rework", handoff="Again."),
            CODEX_USAGE_EVENT,
        ]
    )
    cumulative_usage_event = build_codex_usage(
        input_tokens=200_000,
        cached_input_tokens=160_000,
        output_tokens=20_000,
        reasoning_output_tokens=8_000,
    )
    second_response = "\t".join(
        [build_codex_thread_event("plan-1"), build_codex_response("done"), cumulative_usage_event]
    )
    queue_responses(project, first_response, second_response)
    assert main(["run", "rework", "issue #9"]) == 0
    assert (
        mask_durations(capsys.readouterr().out)
        == "plan: rework\nplan: done\nEND · spent Ns · $0.44\n"
    )
    state = read_project_state()
    assert state["session_costs"] == {"plan": pytest.approx(0.44)}
    assert state["sessions"] == {"plan": "plan-1"}
    assert state["spent_cost"] == pytest.approx(0.44)


@pytest.mark.parametrize(
    ("response", "expected_error"),
    [
        (CODEX_USAGE_EVENT, "node 'plan': agent output holds no agent message\n"),
        (
            f"{build_codex_event('agent_message', text='not json')}\t{CODEX_USAGE_EVENT}",
            "node 'plan': agent reported no outcome from ['done']\n",
        ),
        (f"{CODEX_USAGE_EVENT}\tEXIT1", "node 'plan': agent exited with code 1\n"),
    ],
)
def test_a_failed_codex_node_run_counts_its_estimated_cost(
    project: Path,
    fake_codex: None,
    capsys: pytest.CaptureFixture[str],
    response: str,
    expected_error: str,
) -> None:
    write_workflow(project, "agents", {"defaults.harness": "codex", "defaults.model": "gpt-5.4"})
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, response)
    assert main(["run", "agents", "issue #9"]) == 2
    assert capsys.readouterr().err == expected_error
    assert read_project_state()["spent_cost"] == pytest.approx(0.22)
    [end_event] = [event for event in read_project_journal() if event["event"] == "end"]
    assert end_event["cost"] == pytest.approx(0.22)


def test_an_amp_node_run_adds_the_credits_and_the_estimate_of_its_spawn(
    project: Path, fake_amp: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project,
        "agents",
        {"defaults.harness": "amp", "defaults.model": "medium", "defaults.effort": "high"},
    )
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, build_amp_response("done"))
    queue_usage_responses(
        project,
        "Cost: $0.10\\nYour personal Anthropic was used for some inference, with an estimated "
        "token list price of $0.02.",
    )
    assert main(["run", "agents", "issue #9"]) == 0
    assert mask_durations(capsys.readouterr().out) == "plan: done\nEND · spent Ns · $0.12\n"
    assert read_project_state()["spent_cost"] == pytest.approx(0.12)
    assert main(["show-node", "plan#1"]) == 0
    assert "cost     $0.12  spent $0.12" in capsys.readouterr().out.splitlines()


def test_an_amp_usage_query_covers_the_spawn_window_of_its_session(
    project: Path, fake_amp: None
) -> None:
    write_workflow(project, "agents", {"defaults.harness": "amp"})
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, build_amp_response("done", session="T-7"))
    assert main(["run", "agents", "issue #9"]) == 0
    first_query, second_query = read_usage_queries(project)
    assert first_query == second_query
    assert re.fullmatch(
        r"threads usage T-7 --details --start \d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ"
        r" --end \d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ",
        first_query,
    )


def test_an_amp_spawn_whose_usage_is_unavailable_counts_zero_with_a_warning(
    project: Path, fake_amp: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "agents", {"defaults.harness": "amp"})
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, build_amp_response("done"))
    queue_usage_responses(project, "Usage information is currently unavailable for this thread.")
    assert main(["run", "agents", "issue #9"]) == 0
    captured = capsys.readouterr()
    assert captured.err == (
        "warning: node run 'plan#1': the harness reports no usage for session T-1;"
        " the spawn counts $0\n"
    )
    assert read_project_state()["spent_cost"] == 0.0


def test_a_pi_node_run_sums_the_costs_pi_reports_per_model_call_compaction_and_cache_warm(
    project: Path, fake_pi: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "agents", {"defaults.harness": "pi"})
    write_agent(project, "planner", PLANNER_DEFINITION)
    # A user message that carries a cost adds nothing.
    stream = [
        build_pi_session_event("pi-session-1"),
        build_pi_message_end("Reading.", cost=0.1),
        build_pi_message_end('{"outcome": "done"}', cost=5, role="user"),
        build_pi_compaction_event(0.05),
        build_pi_cache_warm_event(0.05),
        build_pi_response("done", cost=0.2),
    ]
    queue_responses(project, "\t".join(stream))
    assert main(["run", "agents", "issue #9"]) == 0
    assert mask_durations(capsys.readouterr().out) == "plan: done\nEND · spent Ns · $0.40\n"
    state = read_project_state()
    assert state["spent_cost"] == pytest.approx(0.4)
    assert state["session_costs"] == {"plan": pytest.approx(0.4)}


PRICED_PI_TEXT = build_pi_message_end("Working.", cost=0.1)
NO_ASSISTANT_MESSAGE_ERROR = "node 'plan': agent output holds no assistant message\n"


@pytest.mark.parametrize(
    ("stream", "expected_error"),
    [
        (
            [
                PRICED_PI_TEXT,
                build_pi_message_end(
                    "", cost=0.2, stop_reason="error", error_message="rate limited"
                ),
            ],
            "node 'plan': agent reported an error: rate limited\n",
        ),
        ([build_pi_compaction_event(0.3)], NO_ASSISTANT_MESSAGE_ERROR),
        ([build_pi_cache_warm_event(0.3)], NO_ASSISTANT_MESSAGE_ERROR),
        (
            [PRICED_PI_TEXT, build_pi_message_end('```json\n{"outcome": "done"}\n```', cost=0.2)],
            "node 'plan': agent reported no outcome from ['done']\n",
        ),
        (
            [build_pi_message_end("Working.", cost=0.3), "EXIT1"],
            "node 'plan': agent exited with code 1\n",
        ),
    ],
    ids=[
        "error stop reason",
        "compaction alone",
        "cache warm alone",
        "fenced outcome",
        "exit code",
    ],
)
def test_a_failed_pi_node_run_counts_its_summed_cost(
    project: Path,
    fake_pi: None,
    capsys: pytest.CaptureFixture[str],
    stream: list[str],
    expected_error: str,
) -> None:
    write_workflow(project, "agents", {"defaults.harness": "pi"})
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, "\t".join(stream))
    assert main(["run", "agents", "issue #9"]) == 2
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "plan: failure\nfailure at plan · spent Ns · $0.30\n"
    assert captured.err == expected_error
    assert read_project_state()["spent_cost"] == pytest.approx(0.3)
    [end_event] = [event for event in read_project_journal() if event["event"] == "end"]
    assert end_event["cost"] == pytest.approx(0.3)


def test_a_pi_node_run_killed_at_the_hard_limit_counts_its_cost(
    project: Path, fake_pi: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "rework_hard_limit", {"defaults.harness": "pi"})
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, build_pi_message_end("Working.", cost=0.3) + "\tSLEEP10")
    assert main(["run", "rework_hard_limit", "input"]) == 2
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "plan: failure\nfailure at plan · spent Ns · $0.30\n"
    assert captured.err == "node 'plan': hard time limit of 0.3 s reached\n"
    journal = read_project_journal()
    [end_event] = [event for event in journal if event["event"] == "end"]
    assert end_event["cost"] == pytest.approx(0.3)
    [stop_event] = [event for event in journal if event["event"] == "stop"]
    assert stop_event["spent_cost"] == pytest.approx(0.3)
    assert read_project_state()["spent_cost"] == pytest.approx(0.3)


def set_up_killed_claude_run(project: Path, *later_responses: str) -> None:
    """Queue a Claude spawn that reports 0.4 USD on the hard limit's SIGINT, then the responses."""
    write_workflow(project, "rework_hard_limit")
    write_agent(project, "planner", PLANNER_DEFINITION)
    result_event_on_sigint = json.dumps(
        {
            "type": "result",
            "is_error": True,
            "total_cost_usd": 0.4,
            "session_id": "claude-session-1",
        }
    )
    stream = [
        build_claude_session_event("claude-session-1"),
        f"TRAPINT{result_event_on_sigint}",
        "SLEEP10",
    ]
    queue_responses(project, "\t".join(stream), *later_responses)


def test_a_claude_node_run_killed_at_the_hard_limit_counts_the_cost_it_reports_on_sigint(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    set_up_killed_claude_run(project)
    assert main(["run", "rework_hard_limit", "input"]) == 2
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "plan: failure\nfailure at plan · spent Ns · $0.40\n"
    assert captured.err == "node 'plan': hard time limit of 0.3 s reached\n"
    journal = read_project_journal()
    [end_event] = [event for event in journal if event["event"] == "end"]
    assert end_event["cost"] == pytest.approx(0.4)
    assert end_event["session"] == "claude-session-1"
    [stop_event] = [event for event in journal if event["event"] == "stop"]
    assert stop_event["spent_cost"] == pytest.approx(0.4)
    state = read_project_state()
    assert state["spent_cost"] == pytest.approx(0.4)
    assert state["sessions"] == {"plan": "claude-session-1"}
    assert state["session_costs"] == {"plan": pytest.approx(0.4)}


def test_the_resume_of_a_killed_claude_agent_session_adds_the_difference_of_its_total(
    project: Path, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    set_up_killed_claude_run(
        project, build_outcome_response("done", cost=1.0, session="claude-session-1")
    )
    assert main(["run", "rework_hard_limit", "input"]) == 2
    capsys.readouterr()
    assert main(["resume", "--add-time", "10"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "plan: done\nEND · spent Ns · $1.00\n"
    assert captured.err == ""
    assert find_event(project, "plan#2", "start")["session"] == "claude-session-1"
    assert find_event(project, "plan#2", "end")["cost"] == pytest.approx(0.6)
    state = read_project_state()
    assert state["spent_cost"] == pytest.approx(1.0)
    assert state["session_costs"] == {"plan": pytest.approx(1.0)}


def test_a_codex_node_run_killed_at_the_hard_limit_counts_nothing_and_keeps_its_thread(
    project: Path, fake_codex: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "rework_hard_limit", {"defaults.harness": "codex"})
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(project, build_codex_thread_event("thread-1") + "\tSLEEP10")
    assert main(["run", "rework_hard_limit", "input"]) == 2
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "plan: failure\nfailure at plan · spent Ns\n"
    assert captured.err == "node 'plan': hard time limit of 0.3 s reached\n"
    journal = read_project_journal()
    [end_event] = [event for event in journal if event["event"] == "end"]
    assert end_event["cost"] == 0.0
    assert end_event["session"] == "thread-1"
    [stop_event] = [event for event in journal if event["event"] == "stop"]
    assert stop_event["spent_cost"] == 0.0
    state = read_project_state()
    assert state["spent_cost"] == 0.0
    assert state["sessions"] == {"plan": "thread-1"}
    assert state["session_costs"] == {"plan": 0.0}


@pytest.mark.parametrize(
    ("usage_answer", "expected_warning", "expected_cost", "expected_stop_line_cost"),
    [
        ("Cost: $0.10", "", 0.1, " · $0.10"),
        (
            "Usage information is currently unavailable for this thread.",
            "warning: node run 'plan#1': the harness reports no usage for session T-7;"
            " the spawn counts $0\n",
            0.0,
            "",
        ),
    ],
    ids=["reported", "unavailable"],
)
def test_an_amp_node_run_killed_at_the_hard_limit_counts_the_usage_of_its_window(
    project: Path,
    fake_amp: None,
    capsys: pytest.CaptureFixture[str],
    usage_answer: str,
    expected_warning: str,
    expected_cost: float,
    expected_stop_line_cost: str,
) -> None:
    write_workflow(
        project, "rework_hard_limit", {"defaults.harness": "amp", "budget.time_hard": 1.5}
    )
    write_agent(project, "planner", PLANNER_DEFINITION)
    queue_responses(
        project, build_amp_line("system", subtype="init", session_id="T-7") + "\tSLEEP10"
    )
    queue_usage_responses(project, usage_answer)
    # The usage window starts at a whole second.
    run_called_second = datetime.now(UTC).replace(microsecond=0)
    assert main(["run", "rework_hard_limit", "input"]) == 2
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == (
        f"plan: failure\nfailure at plan · spent Ns{expected_stop_line_cost}\n"
    )
    assert captured.err == f"{expected_warning}node 'plan': hard time limit of 1.5 s reached\n"
    query_match = re.fullmatch(
        r"threads usage T-7 --details --start (\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ)"
        r" --end (\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ)",
        read_usage_queries(project)[0],
    )
    assert query_match is not None
    window_start, window_end = map(datetime.fromisoformat, query_match.groups())
    assert window_start >= run_called_second
    # The window spans at least two whole seconds when it ends after the kill.
    assert window_end >= window_start + timedelta(seconds=2)
    journal = read_project_journal()
    [end_event] = [event for event in journal if event["event"] == "end"]
    assert end_event["cost"] == pytest.approx(expected_cost)
    assert end_event["session"] == "T-7"
    [stop_event] = [event for event in journal if event["event"] == "stop"]
    assert stop_event["spent_cost"] == pytest.approx(expected_cost)
    state = read_project_state()
    assert state["spent_cost"] == pytest.approx(expected_cost)
    assert state["sessions"] == {"plan": "T-7"}
    assert state["session_costs"] == {"plan": pytest.approx(expected_cost)}


def test_a_fresh_spawn_killed_at_the_hard_limit_after_a_fallback_counts_both_spawns(
    project: Path, fake_pi: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "rework_hard_limit", {"defaults.harness": "pi", "budget.time_hard": 1})
    write_agent(project, "planner", PLANNER_DEFINITION)
    first_stream = [
        build_pi_session_event("pi-session-1"),
        build_pi_response("rework", handoff="Again."),
    ]
    fallback_stream = [
        build_pi_session_event("pi-session-2"),
        build_pi_message_end("Working.", cost=0.3),
        "SLEEP10",
    ]
    queue_responses(project, "\t".join(first_stream), "\t".join(fallback_stream))
    # The resumed spawn reads the responses of the session it resumes.
    queue_agent_responses(
        project, "pi-session-1", build_pi_message_end("Working.", cost=0.2) + "\tEXIT1"
    )
    assert main(["run", "rework_hard_limit", "input"]) == 2
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == (
        "plan: rework\nplan: failure\nfailure at plan · spent Ns · $0.50\n"
    )
    assert captured.err == "node 'plan': hard time limit of 1 s reached\n"
    assert find_event(project, "plan#2", "fallback")["error"] == (
        "node 'plan': agent exited with code 1"
    )
    end_event = find_event(project, "plan#2", "end")
    assert end_event["cost"] == pytest.approx(0.5)
    assert end_event["session"] == "pi-session-2"
    [stop_event] = [event for event in read_project_journal() if event["event"] == "stop"]
    assert stop_event["spent_cost"] == pytest.approx(0.5)
    state = read_project_state()
    assert state["spent_cost"] == pytest.approx(0.5)
    assert state["sessions"] == {"plan": "pi-session-2"}
    assert state["session_costs"] == {"plan": pytest.approx(0.3)}


def test_a_fanned_out_pi_node_run_killed_at_the_hard_limit_counts_its_cost_in_the_map_node_run(
    project: Path, fake_pi: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "cost_map", {"budget": {"time_hard": 0.5}, "defaults.harness": "pi"})
    # The fake pi keys a fresh spawn on the first word of its system prompt.
    write_agent(project, "tester", "tester runs the tests.")
    write_agent(project, "reviewer", "reviewer reads the diff.")
    queue_agent_responses(
        project, "tester", build_pi_message_end("Working.", cost=0.3) + "\tSLEEP10"
    )
    queue_agent_responses(project, "reviewer", build_pi_response("pass", cost=0.1))
    assert main(["run", "cost_map", "input"]) == 0
    captured = capsys.readouterr()
    lines = mask_durations(captured.out).splitlines()
    # The fanned-out nodes print in completion order.
    assert sorted(lines[:3]) == ["checks/lint: pass", "checks/review: pass", "checks/test: fail"]
    assert lines[3:] == ["checks: fail", "END · spent Ns · $0.40"]
    assert captured.err == ""
    killed_end_event = find_event(project, "test#1", "end")
    assert killed_end_event["failure"] == "node 'test': hard time limit of 0.5 s reached"
    assert killed_end_event["cost"] == pytest.approx(0.3)
    assert find_event(project, "review#1", "end")["cost"] == pytest.approx(0.1)
    map_end_event = find_event(project, "checks#1", "end")
    assert map_end_event["outcome"] == "fail"
    assert map_end_event["cost"] == pytest.approx(0.4)
    assert map_end_event["spent_cost"] == pytest.approx(0.4)
    [stop_event] = [event for event in read_project_journal() if event["event"] == "stop"]
    assert stop_event["spent_cost"] == pytest.approx(0.4)
    assert read_project_state()["spent_cost"] == pytest.approx(0.4)


def test_a_spawn_failure_of_an_agent_node_run_counts_no_cost(
    project: Path, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "agents", {"defaults.harness": "pi"})
    write_agent(project, "planner", PLANNER_DEFINITION)
    write_user_configuration(home, "every_key", {"harnesses.pi": "workgraph-no-such-cmd"})
    assert main(["run", "agents", "input"]) == 2
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "plan: failure\nfailure at plan · spent Ns\n"
    assert captured.err == (
        "node 'plan': spawn failure: [Errno 2] No such file or directory: 'workgraph-no-such-cmd'\n"
    )
    journal = read_project_journal()
    [end_event] = [event for event in journal if event["event"] == "end"]
    assert end_event["cost"] == 0.0
    assert "session" not in end_event
    [stop_event] = [event for event in journal if event["event"] == "stop"]
    assert stop_event["spent_cost"] == 0.0
    state = read_project_state()
    assert state["spent_cost"] == 0.0
    assert "sessions" not in state
    assert "session_costs" not in state


def test_an_interrupted_pi_node_run_counts_no_cost(
    project: Path, fake_pi: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "agents", {"defaults.harness": "pi"})
    write_agent(project, "planner", PLANNER_DEFINITION)
    priced_message = build_pi_message_end("Working.", cost=0.3)
    queue_responses(project, f"{priced_message}\tINTERRUPT")
    assert main(["run", "agents", "input"]) == 130
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "interrupted at plan · spent Ns\n"
    assert captured.err == ""
    # The cut spawn reported its cost before the interrupt.
    assert read_node_run_file("plan#1", "stdout") == f"{priced_message}\n"
    journal = read_project_journal()
    assert [event for event in journal if event["event"] == "end"] == []
    stop_event = journal[-1]
    assert (stop_event["event"], stop_event["reason"], stop_event["node"]) == (
        "stop",
        "interrupted",
        "plan",
    )
    assert stop_event["spent_cost"] == 0.0
    state = read_project_state()
    assert state["stopped"] == "interrupted"
    assert state["spent_cost"] == 0.0
    assert "sessions" not in state
    assert "session_costs" not in state

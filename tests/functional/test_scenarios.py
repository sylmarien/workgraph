"""The functional scenarios of the CLI boundary.

Each test runs one scenario of #554 or #608 through the `workgraph` executable, one subprocess per
CLI call.
"""

import re
import signal
import subprocess
from pathlib import Path

from tests.util.git_repositories import init_repository
from tests.util.harness_output import (
    OUTCOME_REQUEST_MESSAGE,
    build_amp_response,
    build_codex_response,
    build_copilot_response,
    build_outcome_response,
    build_pi_response,
    find_flag_value,
    queue_agent_responses,
    queue_responses,
    read_spawn_argv,
    read_spawn_prompts,
)
from tests.util.podman import (
    AGENT_CONTAINER_ACCESS,
    PODMAN_IMAGE,
    list_run_containers,
    set_up_agent_container_mounts,
)
from tests.util.processes import (
    mask_durations,
    poll_until,
    run_workgraph,
    sort_fan_out_lines,
    start_workgraph,
)
from tests.util.workflow_files import write_script, write_user_configuration, write_workflow


def mask_times_durations_and_run_ids(output: str) -> str:
    """Mask the times, the durations, and the run ids, which differ from one real run to the next."""
    output = re.sub(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d", "<time>", output)
    output = re.sub(r"\d{8}T\d{6}Z-[\w.-]+-[0-9a-f]{4}", "<run id>", output)
    return mask_durations(output)


def assert_cli_call(
    completed_process: subprocess.CompletedProcess[str],
    exit_code: int,
    stdout: str,
    stderr: str = "",
) -> None:
    """Assert the exit code, the whole masked stdout, and the whole masked stderr of a CLI call."""
    assert completed_process.returncode == exit_code
    assert mask_times_durations_and_run_ids(completed_process.stdout) == stdout
    assert mask_times_durations_and_run_ids(completed_process.stderr) == stderr


def assert_fan_out_call(
    completed_process: subprocess.CompletedProcess[str],
    exit_code: int,
    fan_outs: list[tuple[int, int]],
    stdout_lines: list[str],
    stderr: str = "",
) -> None:
    """Assert a CLI call like `assert_cli_call`, with the stdout lines of each fan-out range sorted."""
    assert completed_process.returncode == exit_code
    stdout = mask_times_durations_and_run_ids(completed_process.stdout)
    for first, end in fan_outs:
        stdout = "\n".join(sort_fan_out_lines(stdout, first, end))
    assert stdout.splitlines() == stdout_lines
    assert mask_times_durations_and_run_ids(completed_process.stderr) == stderr


def read_stdout_through_line(started_process: subprocess.Popen[str], last_line_end: str) -> str:
    """Read stdout line by line through the first line that ends with `last_line_end`, or to EOF."""
    assert started_process.stdout is not None
    lines: list[str] = []
    for line in started_process.stdout:
        lines.append(line)
        if line.endswith(last_line_end):
            break
    return "".join(lines)


def finish_started_call(
    started_process: subprocess.Popen[str], stdout_read: str
) -> subprocess.CompletedProcess[str]:
    """Wait for the process to end and return its call, whose stdout starts with `stdout_read`."""
    assert started_process.stdout is not None
    rest_of_stdout = started_process.stdout.read()
    _, stderr = started_process.communicate()
    return subprocess.CompletedProcess(
        started_process.args, started_process.returncode, stdout_read + rest_of_stdout, stderr
    )


def test_a_run_reaches_end_through_one_agent_node_of_each_harness(
    project: Path,
    fake_claude: None,
    fake_codex: None,
    fake_pi: None,
    fake_copilot: None,
    fake_amp: None,
) -> None:
    """S1: The run reaches `END` through one agent node run of each of the five harnesses."""
    write_workflow(project, "mixed_harnesses")
    queue_responses(
        project,
        build_outcome_response("done"),
        build_codex_response("done"),
        build_pi_response("done"),
        build_copilot_response("done"),
        build_amp_response("done"),
    )

    assert_cli_call(
        run_workgraph(project, "list-workflows"),
        0,
        f"mixed_harnesses  target  {project}/.workgraph/workflows/mixed_harnesses.toml\n",
    )
    assert_cli_call(
        run_workgraph(project, "viz", "mixed_harnesses"),
        0,
        """\
╭────────────────────────╮
(          plan          )
╰────────────┬───────────╯
             │
         done│
             ▼
┌────────────────────────┐
│         build          │
└────────────┬───────────┘
             │
         done│
             ▼
┌────────────────────────┐
│         review         │
└────────────┬───────────┘
             │
         done│
             ▼
┌────────────────────────┐
│        document        │
└────────────┬───────────┘
             │
         done│
             ▼
┌────────────────────────┐
│          ship          │
└────────────┬───────────┘
             │
         done│
             ▼
┌────────────────────────┐
│          END           │
└────────────────────────┘
""",
    )
    assert_cli_call(
        run_workgraph(project, "run", "mixed_harnesses", "issue #9"),
        0,
        """\
plan: done
build: done
review: done
document: done
ship: done
END · spent Ns
""",
    )
    assert_cli_call(run_workgraph(project, "status"), 0, "END · spent Ns\n")
    assert_cli_call(
        run_workgraph(project, "show-node", "plan"),
        0,
        """\
plan#1
started  <time>
ended    <time>  Ns
cost     $0.00  spent $0.00

── input ──
issue #9

── stdout ──
(none)

── stderr ──
(empty)

── permission denials ──
(none)

── outcome ──
done → build

── handoff ──
(none)

""",
    )
    assert_cli_call(
        run_workgraph(project, "show-journal"),
        0,
        """\
<time>  run: mixed_harnesses "issue #9"
<time>  plan#1: started
<time>  plan#1: done → build  Ns  $0.00
<time>  build#1: started
<time>  build#1: done → review  Ns  $0.00
<time>  review#1: started
<time>  review#1: done → document  Ns  $0.00
<time>  document#1: started
<time>  document#1: done → ship  Ns  $0.00
<time>  ship#1: started
<time>  ship#1: done → END  Ns  $0.00
<time>  END · spent Ns
""",
    )


def test_a_gated_run_parks_reroutes_on_reject_and_ends_on_accept(project: Path) -> None:
    """S2: The run parks at `approve`, a reject reruns `check` and parks again, and accept ends it."""
    write_workflow(project, "gated")

    assert_cli_call(
        run_workgraph(project, "run", "gated", "issue #9"),
        4,
        """\
check: pass
approve: parked
parked at approve: Ship it? · spent Ns
No review material.
""",
    )
    assert_cli_call(
        run_workgraph(project, "status"),
        0,
        """\
parked at approve: Ship it? · spent Ns
No review material.
spent time: N s
""",
    )
    assert_cli_call(
        run_workgraph(project, "resume", "--decision", "reject", "--feedback", "Add a test."),
        4,
        """\
approve: reject
check: pass
approve: parked
parked at approve: Ship it? · spent Ns
Review material from approve:
{"received": null, "feedback": "Add a test."}
""",
    )
    assert_cli_call(
        run_workgraph(project, "resume", "--decision", "accept"),
        0,
        """\
approve: accept
END · spent Ns
""",
    )
    assert_cli_call(
        run_workgraph(project, "show-journal"),
        0,
        """\
<time>  run: gated "issue #9"
<time>  check#1: started
<time>  check#1: pass → approve  Ns
<time>  parked at approve: Ship it? · spent Ns
<time>  approve: reject
<time>  check#2: started
<time>  check#2: pass → approve  Ns
<time>  parked at approve: Ship it? · spent Ns
<time>  approve: accept
<time>  END · spent Ns
""",
    )


def test_a_rework_outcome_routes_back_to_the_node_and_a_done_outcome_ends_the_run(
    project: Path, fake_claude: None
) -> None:
    """S3: `rework` routes `plan#1` back to `plan`, and `done` routes `plan#2` to `END`."""
    write_workflow(project, "rework")
    queue_responses(
        project,
        build_outcome_response("rework", "Split the change."),
        build_outcome_response("done"),
    )

    assert_cli_call(
        run_workgraph(project, "run", "rework", "issue #9"),
        0,
        """\
plan: rework
plan: done
END · spent Ns
""",
    )
    assert_cli_call(
        run_workgraph(project, "show-journal"),
        0,
        """\
<time>  run: rework "issue #9"
<time>  plan#1: started
<time>  plan#1: rework → plan  Ns  $0.00
<time>  plan#2: started
<time>  plan#2: done → END  Ns  $0.00
<time>  END · spent Ns
""",
    )


def test_run_fails_the_node_run_on_an_outcome_outside_the_schema_and_a_resume_ends_the_run(
    project: Path, fake_claude: None
) -> None:
    """S4: An outcome outside the schema fails `plan#1`, and the resume runs `plan#2` to `END`."""
    write_workflow(project, "two_outcomes")
    queue_responses(project, build_outcome_response("ship"))

    assert_cli_call(
        run_workgraph(project, "run", "two_outcomes", "issue #9"),
        2,
        """\
plan: failure
failure at plan · spent Ns
""",
        "node 'plan': agent reported no outcome from ['done', 'again']\n",
    )
    assert_cli_call(
        run_workgraph(project, "show-node", "plan"),
        0,
        """\
plan#1
started  <time>
ended    <time>  Ns
cost     $0.00  spent $0.00

── input ──
issue #9

── stdout ──
(none)

── stderr ──
(empty)

── permission denials ──
(none)

── outcome ──
failure: node 'plan': agent reported no outcome from ['done', 'again']

── handoff ──
(none)

""",
    )
    queue_responses(project, build_outcome_response("done"))
    assert_cli_call(
        run_workgraph(project, "resume"),
        0,
        """\
plan: done
END · spent Ns
""",
    )
    assert_cli_call(run_workgraph(project, "status"), 0, "END · spent Ns\n")


def test_an_escalated_run_resumes_with_an_instruction_that_the_node_run_receives(
    project: Path, home: Path
) -> None:
    """S5: `check#1` escalates, and `check#2` prints the resume instruction and reaches `END`."""
    write_workflow(project, "instructed_escalation")
    run_record = f"{home}/.workgraph/run-records/default/<run id>"
    failure_handoff = f"""\
sh -c 'test -n "$WORKGRAPH_INSTRUCTION" && cat "$WORKGRAPH_INSTRUCTION"'
exit 1
{run_record}/check#1.stdout
{run_record}/check#1.stderr
"""

    assert_cli_call(
        run_workgraph(project, "run", "instructed_escalation", "issue #9"),
        3,
        """\
check: fail
escalation at check · spent Ns
""",
        failure_handoff,
    )
    assert_cli_call(
        run_workgraph(project, "status"),
        0,
        f"""\
escalation at check · spent Ns
{failure_handoff}spent time: N s
""",
    )
    assert_cli_call(
        run_workgraph(project, "show-node", "check"),
        0,
        f"""\
check#1
started  <time>
ended    <time>  Ns
cost     $0.00  spent $0.00

── input ──
issue #9

── stdout ──
(empty)

── stderr ──
(empty)

── outcome ──
fail → ESCALATE

── handoff ──
{failure_handoff}
""",
    )
    assert_cli_call(
        run_workgraph(project, "resume", "--instruction", "Use the cached build."),
        0,
        """\
check: pass
END · spent Ns
""",
    )
    assert_cli_call(
        run_workgraph(project, "show-journal", "--with-nodes"),
        0,
        """\
[workgraph#] <time>  run: instructed_escalation "issue #9"
[workgraph#] <time>  check#1: started
[workgraph#] <time>  check#1: fail → ESCALATE  Ns
[workgraph#] <time>  escalation at check · spent Ns
[workgraph#] <time>  resumed
[workgraph#] <time>  check#2: started
[check#2] Use the cached build.
[workgraph#] <time>  check#2: pass → END  Ns
[workgraph#] <time>  END · spent Ns
""",
    )


def test_a_visit_limit_takes_the_limit_transition_to_end(project: Path) -> None:
    """S6: After `spin#1` and `spin#2`, the visit limit takes the `LIMIT` transition to `END`."""
    write_workflow(project, "spin")

    assert_cli_call(
        run_workgraph(project, "run", "spin", "issue #9"),
        0,
        """\
spin: pass
spin: pass
END · spent Ns
""",
    )
    assert_cli_call(
        run_workgraph(project, "show-journal"),
        0,
        """\
<time>  run: spin "issue #9"
<time>  spin#1: started
<time>  spin#1: pass → spin  Ns
<time>  spin#2: started
<time>  spin#2: pass → spin  Ns
<time>  spin: LIMIT → END
<time>  END · spent Ns
""",
    )


def test_a_visit_limit_without_a_limit_transition_escalates_and_a_resume_runs_the_grace_entry(
    project: Path,
) -> None:
    """S7: The third entry of `check` escalates, and the resume runs `check#3` to `END`."""
    write_workflow(project, "limit_escalation")
    stop_message = "node 'check' reached its visit limit of 2 and has no LIMIT transition\n"

    assert_cli_call(
        run_workgraph(project, "run", "limit_escalation", "issue #9"),
        3,
        """\
check: fail
check: fail
escalation at check · spent Ns
""",
        stop_message,
    )
    assert_cli_call(
        run_workgraph(project, "status"),
        0,
        f"""\
escalation at check · spent Ns
{stop_message}spent time: N s
""",
    )
    assert_cli_call(
        run_workgraph(project, "resume"),
        0,
        """\
check: pass
END · spent Ns
""",
    )
    assert_cli_call(
        run_workgraph(project, "show-journal"),
        0,
        """\
<time>  run: limit_escalation "issue #9"
<time>  check#1: started
<time>  check#1: fail → check  Ns
<time>  check#2: started
<time>  check#2: fail → check  Ns
<time>  escalation at check · spent Ns
<time>  resumed
<time>  check#3: started
<time>  check#3: pass → END  Ns
<time>  END · spent Ns
""",
    )


def test_a_reset_outcome_returns_the_visit_count_to_zero(project: Path) -> None:
    """S8: The reset outcome of `check` lets it run four times under a visit limit of 2."""
    write_workflow(project, "reset")

    assert_cli_call(
        run_workgraph(project, "run", "reset", "issue #9"),
        0,
        """\
check: fail
check: pass
recheck: fail
check: fail
check: pass
recheck: pass
END · spent Ns
""",
    )
    assert_cli_call(
        run_workgraph(project, "show-journal"),
        0,
        """\
<time>  run: reset "issue #9"
<time>  check#1: started
<time>  check#1: fail → check  Ns
<time>  check#2: started
<time>  check#2: pass → recheck  Ns
<time>  recheck#1: started
<time>  recheck#1: fail → check  Ns
<time>  check#3: started
<time>  check#3: fail → check  Ns
<time>  check#4: started
<time>  check#4: pass → recheck  Ns
<time>  recheck#2: started
<time>  recheck#2: pass → END  Ns
<time>  END · spent Ns
""",
    )


def test_a_soft_time_limit_stops_the_run_before_the_next_entry_and_an_add_ends_it(
    project: Path,
) -> None:
    """S9: The soft limit stops the run before `wait#2`, and an add lets the run reach `END`."""
    write_workflow(project, "soft")
    stop_message = "node 'wait': soft time limit of 0.1 s reached\n"

    assert_cli_call(
        run_workgraph(project, "run", "soft", "issue #9"),
        5,
        """\
wait: pass
wait: budget
budget at wait · spent Ns
""",
        stop_message,
    )
    assert_cli_call(
        run_workgraph(project, "status"),
        0,
        f"""\
budget at wait · spent Ns
{stop_message}spent time: N s
soft limit: 0.1 s
""",
    )
    assert_cli_call(
        run_workgraph(project, "resume", "--add", "budget.time_soft=10s"),
        0,
        """\
wait: pass
wait: pass
END · spent Ns
""",
    )
    assert_cli_call(run_workgraph(project, "status"), 0, "END · spent Ns\n")


def test_a_hard_time_limit_cancels_the_node_run_and_an_add_ends_the_run(
    project: Path,
) -> None:
    """S10: The hard limit cancels `wait#1`, and an add lets `wait#2` run and reach `END`."""
    write_workflow(project, "hard")
    stop_message = "node 'wait': hard time limit of 0.3 s reached\n"

    assert_cli_call(
        run_workgraph(project, "run", "hard", "issue #9"),
        2,
        """\
wait: failure
failure at wait · spent Ns
""",
        stop_message,
    )
    assert_cli_call(
        run_workgraph(project, "status"),
        0,
        f"""\
failure at wait · spent Ns
{stop_message}spent time: N s
hard limit: 0.3 s
""",
    )
    assert_cli_call(
        run_workgraph(project, "show-node", "wait"),
        0,
        f"""\
wait#1
started  <time>
ended    <time>  Ns
cost     $0.00  spent $0.00

── input ──
issue #9

── stdout ──
(empty)

── stderr ──
(empty)

── outcome ──
failure: {stop_message}
── handoff ──
(none)

""",
    )
    assert_cli_call(
        run_workgraph(project, "resume", "--add", "budget.time_hard=10s"),
        0,
        """\
wait: pass
END · spent Ns
""",
    )
    assert_cli_call(run_workgraph(project, "status"), 0, "END · spent Ns\n")


def test_a_cost_limit_stops_the_run_before_the_next_node_and_an_add_ends_it(
    project: Path, fake_claude: None
) -> None:
    """S11: The cost of `plan#1` stops the run before `build`, and an add lets it reach `END`."""
    write_workflow(project, "cost_with_time_limit")
    queue_responses(
        project,
        build_outcome_response("done", "Plan ready.", 1.2),
        build_outcome_response("done", cost=0.3),
    )
    stop_message = "node 'build': cost limit of 1 USD reached\n"

    assert_cli_call(
        run_workgraph(project, "run", "cost_with_time_limit", "issue #9"),
        5,
        """\
plan: done
build: budget
budget at build · spent Ns · $1.20
""",
        stop_message,
    )
    assert_cli_call(
        run_workgraph(project, "status"),
        0,
        f"""\
budget at build · spent Ns · $1.20
{stop_message}spent time: N s
soft limit: N s
spent cost: 1.20 USD
cost limit: 1 USD
""",
    )
    assert_cli_call(
        run_workgraph(project, "resume", "--add", "budget.cost=1"),
        0,
        """\
build: done
END · spent Ns · $1.50
""",
    )
    assert_cli_call(run_workgraph(project, "status"), 0, "END · spent Ns · $1.50\n")


def test_a_command_node_receives_the_slot_that_the_last_node_run_wrote(
    project: Path, fake_claude: None
) -> None:
    """S12: `design#2` overwrites the slot `brief`, and `check` receives the value that it wrote."""
    write_workflow(
        project, "store", {"nodes.check.command": """sh -c 'cat "$WORKGRAPH_STORE/brief"'"""}
    )
    queue_responses(
        project,
        build_outcome_response("again", "Brief one."),
        build_outcome_response("done", "Brief two."),
        build_outcome_response("done", "Plan."),
        build_outcome_response("done"),
    )

    assert_cli_call(
        run_workgraph(project, "run", "store", "issue #9"),
        0,
        """\
design: again
design: done
plan: done
build: done
check: pass
END · spent Ns
""",
    )
    assert_cli_call(
        run_workgraph(project, "show-node", "check"),
        0,
        """\
check#1
started  <time>
ended    <time>  Ns
cost     $0.00  spent $0.00

── input ──
issue #9

Store brief:
Brief two.

── stdout ──
Brief two.

── stderr ──
(empty)

── outcome ──
pass → END

── handoff ──
(none)

""",
    )
    assert_cli_call(
        run_workgraph(project, "show-journal"),
        0,
        """\
<time>  run: store "issue #9"
<time>  design#1: started
<time>  design#1: again → design  Ns  $0.00
<time>  design#2: started
<time>  design#2: done → plan  Ns  $0.00
<time>  plan#1: started
<time>  plan#1: done → build  Ns  $0.00
<time>  build#1: started
<time>  build#1: done → check  Ns  $0.00
<time>  check#1: started
<time>  check#1: pass → END  Ns
<time>  END · spent Ns
""",
    )


def test_a_fanned_out_escalation_stops_the_map_node_and_a_resume_fans_out_again(
    project: Path, fake_claude: None
) -> None:
    """S13: `review#1` escalates the map node `checks`, and the resume fans out again to `END`."""
    write_workflow(
        project, "escalating_fan", {"nodes.lint.command": "sh -c 'echo 1 lint error; exit 1'"}
    )
    queue_agent_responses(
        project,
        "reviewer",
        build_outcome_response("stale", "Spec changed."),
        build_outcome_response("pass"),
    )

    assert_fan_out_call(
        run_workgraph(project, "run", "escalating_fan", "issue #9"),
        3,
        [(0, 2)],
        [
            "checks/lint: fail",
            "checks/review: stale",
            "checks: escalation",
            "escalation at review · spent Ns",
        ],
        "Spec changed.\n",
    )
    assert_cli_call(
        run_workgraph(project, "status"),
        0,
        """\
escalation at review · spent Ns
Spec changed.
spent time: N s
""",
    )
    assert_cli_call(
        run_workgraph(project, "show-node", "review"),
        0,
        """\
checks/review#1
started  <time>
ended    <time>  Ns
cost     $0.00

── input ──
issue #9

── stdout ──
(none)

── stderr ──
(empty)

── permission denials ──
(none)

── outcome ──
stale → ESCALATE

── handoff ──
Spec changed.

""",
    )
    assert_fan_out_call(
        run_workgraph(project, "resume"),
        0,
        [(0, 2)],
        ["checks/lint: fail", "checks/review: pass", "checks: fail", "END · spent Ns"],
    )
    assert_fan_out_call(
        run_workgraph(project, "show-journal", "--with-nodes"),
        0,
        [(2, 7), (11, 16)],
        [
            '[workgraph#] <time>  run: escalating_fan "issue #9"',
            "[workgraph#] <time>  checks#1: started",
            "[checks/lint#1] 1 lint error",
            "[workgraph#] <time>  checks/lint#1: fail  Ns",
            "[workgraph#] <time>  checks/lint#1: started",
            "[workgraph#] <time>  checks/review#1: stale → ESCALATE  Ns  $0.00",
            "[workgraph#] <time>  checks/review#1: started",
            "[workgraph#] <time>  checks#1: escalation at review  Ns",
            "[workgraph#] <time>  escalation at review · spent Ns",
            "[workgraph#] <time>  resumed",
            "[workgraph#] <time>  checks#2: started",
            "[checks/lint#2] 1 lint error",
            "[workgraph#] <time>  checks/lint#2: fail  Ns",
            "[workgraph#] <time>  checks/lint#2: started",
            "[workgraph#] <time>  checks/review#2: pass  Ns  $0.00",
            "[workgraph#] <time>  checks/review#2: started",
            "[workgraph#] <time>  checks#2: fail → END  Ns",
            "[workgraph#] <time>  END · spent Ns",
        ],
    )


def test_a_failed_command_hands_off_to_an_agent_and_a_script_node_runs_after_an_agent(
    project: Path, home: Path, fake_claude: None
) -> None:
    """S14: `build` receives the handoff of the failed `test#1`, and `report` runs after `plan`."""
    write_workflow(
        project, "sandwich", {"nodes.test.command": "sh -c 'echo 2 tests failed; exit 1'"}
    )
    queue_responses(project, build_outcome_response("done"), build_outcome_response("done"))
    run_record = f"{home}/.workgraph/run-records/default/<run id>"
    failure_handoff = f"""\
sh -c 'echo 2 tests failed; exit 1'
exit 1
{run_record}/test#1.stdout
{run_record}/test#1.stderr

stdout:
2 tests failed"""

    assert_cli_call(
        run_workgraph(project, "run", "sandwich", "issue #9"),
        0,
        """\
plan: done
test: fail
build: done
END · spent Ns
""",
    )
    assert_cli_call(
        run_workgraph(project, "show-node", "build"),
        0,
        f"""\
build#1
started  <time>
ended    <time>  Ns
cost     $0.00  spent $0.00

── input ──
issue #9

Handoff from test:
{failure_handoff}

── stdout ──
(none)

── stderr ──
(empty)

── permission denials ──
(none)

── outcome ──
done → END

── handoff ──
(none)

""",
    )
    assert_cli_call(
        run_workgraph(project, "show-journal"),
        0,
        """\
<time>  run: sandwich "issue #9"
<time>  plan#1: started
<time>  plan#1: done → test  Ns  $0.00
<time>  test#1: started
<time>  test#1: fail → build  Ns
<time>  build#1: started
<time>  build#1: done → END  Ns  $0.00
<time>  END · spent Ns
""",
    )
    write_workflow(project, "agent_then_script")
    write_script(project, "report.py", "#!/bin/sh\necho report written\n")
    queue_responses(project, build_outcome_response("done"))
    assert_cli_call(
        run_workgraph(project, "run", "agent_then_script", "issue #9"),
        0,
        """\
plan: done
report: pass
END · spent Ns
""",
    )
    assert_cli_call(
        run_workgraph(project, "show-node", "report"),
        0,
        f"""\
report#1
started  <time>
ended    <time>  Ns
cost     $0.00  spent $0.00

── input ──
issue #9

Script:
{project}/.workgraph/scripts/report.py

── stdout ──
report written

── stderr ──
(empty)

── outcome ──
pass → END

── handoff ──
(none)

""",
    )
    assert_cli_call(
        run_workgraph(project, "show-journal"),
        0,
        """\
<time>  run: agent_then_script "issue #9"
<time>  plan#1: started
<time>  plan#1: done → report  Ns  $0.00
<time>  report#1: started
<time>  report#1: pass → END  Ns
<time>  END · spent Ns
""",
    )


def test_an_interrupt_cuts_the_node_run_and_a_resume_ends_the_run(project: Path) -> None:
    """S15: SIGINT cuts `wait#1`, and the resume runs `wait#2`, which reaches `END`."""
    write_workflow(project, "interruptible")

    started_run = start_workgraph(project, "run", "interruptible", "issue #9")
    poll_until((project / "wait-started").exists)
    started_run.send_signal(signal.SIGINT)
    assert_cli_call(finish_started_call(started_run, ""), 130, "interrupted at wait · spent Ns\n")
    assert_cli_call(
        run_workgraph(project, "status"),
        0,
        """\
interrupted at wait · spent Ns
spent time: N s
""",
    )
    assert_cli_call(
        run_workgraph(project, "resume"),
        0,
        """\
wait: pass
END · spent Ns
""",
    )
    assert_cli_call(run_workgraph(project, "status"), 0, "END · spent Ns\n")


def test_a_follow_prints_the_events_and_the_output_as_they_arrive_until_the_run_stops(
    project: Path,
) -> None:
    """S16: Each follow prints the events or the output as they arrive, and ends when the run stops."""
    write_workflow(
        project,
        "sleeps",
        {
            "nodes.slow.command": "sh -c 'echo slow started; touch slow-started;"
            " until test -f release; do sleep 0.05; done; echo slow released'"
        },
    )

    started_run = start_workgraph(project, "run", "sleeps", "issue #9")
    try:
        poll_until((project / "slow-started").exists)
        journal_follow = start_workgraph(project, "show-journal", "--follow")
        node_follow = start_workgraph(project, "show-node", "slow", "--follow")
        journal_head = read_stdout_through_line(journal_follow, "checks/slow#1: started\n")
        node_head = read_stdout_through_line(node_follow, "slow started\n")
    finally:
        (project / "release").touch()

    assert_fan_out_call(
        finish_started_call(started_run, ""),
        0,
        [(0, 2)],
        ["checks/slow: pass", "checks/slower: pass", "checks: pass", "END · spent Ns"],
    )
    assert_fan_out_call(
        finish_started_call(journal_follow, journal_head),
        0,
        [(2, 6)],
        [
            '<time>  run: sleeps "issue #9"',
            "<time>  checks#1: started",
            "<time>  checks/slow#1: pass  Ns",
            "<time>  checks/slow#1: started",
            "<time>  checks/slower#1: pass  Ns",
            "<time>  checks/slower#1: started",
            "<time>  checks#1: pass → END  Ns",
            "<time>  END · spent Ns",
        ],
    )
    assert_cli_call(
        finish_started_call(node_follow, node_head),
        0,
        """\
checks/slow#1
started  <time>

── input ──
issue #9

── stdout ──
slow started
slow released

ended    <time>  Ns
cost     $0.00

── outcome ──
pass

── handoff ──
(none)

""",
    )


def test_a_container_run_refuses_access_that_the_catalog_lacks_and_an_interrupt_removes_the_container(  # noqa: E501
    project: Path,
    home: Path,
    tmp_path: Path,
    fake_claude: None,
    remove_project_containers: None,
) -> None:
    """S17: A run needs its access in the catalog, and SIGINT removes the container of `plan`."""
    init_repository(project)
    write_user_configuration(home, "podman")
    write_workflow(
        project,
        "agent_then_command_with_access",
        {
            "nodes.plan.access": AGENT_CONTAINER_ACCESS,
            # The command passes only inside a podman container.
            "nodes.check.command": "test -f /run/.containerenv",
        },
    )

    assert_cli_call(
        run_workgraph(project, "run", "agent_then_command_with_access", "issue #9"),
        1,
        "",
        "agent_then_command_with_access: node 'plan': access name 'usr' is not in the catalog\n",
    )
    mounts = set_up_agent_container_mounts("claude", tmp_path / "claude-home")
    mounts["cache"] = {"source": str(tmp_path / "cache"), "mode": "rw"}
    (tmp_path / "cache").mkdir()
    write_user_configuration(home, "podman", {"mounts": mounts})
    queue_responses(project, build_outcome_response("done"))
    assert_cli_call(
        run_workgraph(project, "run", "agent_then_command_with_access", "issue #9"),
        0,
        """\
plan: done
check: pass
END · spent Ns
""",
    )
    assert_cli_call(
        run_workgraph(project, "show-node", "plan"),
        0,
        """\
plan#1
started  <time>
ended    <time>  Ns
cost     $0.00  spent $0.00

── input ──
issue #9

── stdout ──
(none)

── stderr ──
(empty)

── permission denials ──
(none)

── outcome ──
done → check

── handoff ──
(none)

""",
    )
    queue_responses(project, "SLEEP60")
    started_run = start_workgraph(project, "run", "agent_then_command_with_access", "issue #9")
    poll_until(lambda: bool(list_run_containers(project)))
    started_run.send_signal(signal.SIGINT)
    assert_cli_call(finish_started_call(started_run, ""), 130, "interrupted at plan · spent Ns\n")
    assert_cli_call(
        run_workgraph(project, "status"),
        0,
        """\
interrupted at plan · spent Ns
spent time: N s
""",
    )
    assert list_run_containers(project) == []


def test_a_configuration_file_that_fails_a_file_check_refuses_the_run_and_the_fixed_levels_merge(
    project: Path, home: Path, remove_project_containers: None
) -> None:
    """S18: A failed file check refuses the run, and the fixed home and target levels merge."""
    # The command passes only inside a podman container.
    write_workflow(project, "minimal", {"nodes.check.command": "test -f /run/.containerenv"})
    write_user_configuration(project, "target_level", {"podman.image": PODMAN_IMAGE})
    write_user_configuration(home, "home_level", {"podman.selinux": "sometimes"})

    assert_cli_call(
        run_workgraph(project, "run", "minimal", "issue #9"),
        1,
        "",
        f"""\
{home}/.workgraph/config.toml: 'podman.selinux' must be "confined" or "disabled"
""",
    )
    write_user_configuration(home, "home_level")
    assert_cli_call(
        run_workgraph(project, "run", "minimal", "issue #9"),
        0,
        """\
check: pass
END · spent Ns
""",
    )
    assert_cli_call(run_workgraph(project, "status"), 0, "END · spent Ns\n")


def test_remove_run_records_removes_the_records_of_an_escalated_run_and_of_the_run_that_discarded_it(  # noqa: E501
    project: Path, home: Path
) -> None:
    """S19: The removal removes the records of both runs, and `status` still shows `END`."""
    write_workflow(
        project,
        "minimal",
        {
            "nodes.check.command": "sh -c 'test -f escalated || { touch escalated; exit 1; }'",
            "nodes.check.transitions.fail": "ESCALATE",
        },
    )
    repository_folder = home / ".workgraph" / "run-records" / "default"
    masked_run_record = f"{repository_folder}/<run id>"

    assert_cli_call(
        run_workgraph(project, "run", "minimal", "issue #9"),
        3,
        """\
check: fail
escalation at check · spent Ns
""",
        f"""\
sh -c 'test -f escalated || {{ touch escalated; exit 1; }}'
exit 1
{masked_run_record}/check#1.stdout
{masked_run_record}/check#1.stderr
""",
    )
    assert_cli_call(
        run_workgraph(project, "run", "minimal", "issue #9", "--discard"),
        0,
        """\
check: pass
END · spent Ns
""",
    )
    created_run_records = sorted(repository_folder.iterdir())
    dry_run = run_workgraph(project, "remove-run-records", "--older-than", "0.001", "--dry-run")
    assert_cli_call(dry_run, 0, f"would remove {masked_run_record}\n" * 2)
    removal = run_workgraph(project, "remove-run-records", "--older-than", "0.001")
    assert_cli_call(removal, 0, f"removed {masked_run_record}\n" * 2)
    assert dry_run.stdout == "".join(f"would remove {path}\n" for path in created_run_records)
    assert removal.stdout == "".join(f"removed {path}\n" for path in created_run_records)
    assert list(repository_folder.iterdir()) == []
    assert_cli_call(run_workgraph(project, "status"), 0, "END · spent Ns\n")


def test_run_makes_one_outcome_request_for_a_spawn_without_outcome_and_the_views_show_it(
    project: Path, fake_claude: None
) -> None:
    """S20: `plan#1` reports no outcome, its outcome request reports `done`, and the views show it."""
    write_workflow(project, "agents")
    init_line = '{"type":"system","subtype":"init","session_id":"s1"}'
    no_outcome_result_line = '{"type":"result","session_id":"s1","total_cost_usd":0.5}'
    done_result_line = (
        '{"type":"result","session_id":"s1","total_cost_usd":0.8,'
        '"structured_output":{"outcome":"done","handoff":"h"}}'
    )
    queue_responses(project, f"{init_line}\t{no_outcome_result_line}", done_result_line)

    assert_cli_call(
        run_workgraph(project, "run", "agents", "input"),
        0,
        """\
plan: done
END · spent Ns · $0.80
""",
    )
    first_spawn_argv, outcome_request_argv = read_spawn_argv(project)
    assert "--resume" not in first_spawn_argv
    assert find_flag_value(outcome_request_argv, "--resume") == "s1"
    assert read_spawn_prompts(project)[1] == OUTCOME_REQUEST_MESSAGE
    assert_cli_call(
        run_workgraph(project, "show-journal"),
        0,
        """\
<time>  run: agents "input"
<time>  plan#1: started
<time>  plan#1: OUTCOME REQUEST → same session  node 'plan': agent reported no outcome from ['done']
<time>  plan#1: done → END  Ns  $0.80
<time>  END · spent Ns · $0.80
""",
    )
    assert_cli_call(
        run_workgraph(project, "show-node", "plan#1", "--raw"),
        0,
        f"""\
plan#1
started  <time>
ended    <time>  Ns
cost     $0.80  spent $0.80
session  s1

── input ──
input

── stdout ──
{init_line}
{no_outcome_result_line}
OUTCOME REQUEST → same session  node 'plan': agent reported no outcome from ['done']
{done_result_line}

── stderr ──
OUTCOME REQUEST → same session

── permission denials ──
(none)

── outcome ──
done → END

── handoff ──
h

""",
    )
    assert_cli_call(
        run_workgraph(project, "show-journal", "--graph"),
        0,
        """\
◇ plan#1  Ns  $0.80  outcome request
│ done
END

run: agents "input" · spent Ns · $0.80 · END
""",
    )


def test_a_stopped_run_keeps_its_limits_and_variables_after_an_edit_and_an_add_raises_the_soft_limit(
    project: Path,
) -> None:
    """S21: An edit of the file changes no value of the stopped run, and an add raises its limit."""
    write_workflow(project, "sleep_chain")

    # The mask of durations replaces a limit too, so the texts that hold a limit stay unmasked.
    first_run = run_workgraph(project, "run", "sleep_chain", "issue #9")
    assert first_run.returncode == 5
    assert mask_durations(first_run.stdout) == "a: pass\nb: budget\nbudget at b · spent Ns\n"
    assert first_run.stderr == "node 'b': soft time limit of 1 s reached\n"
    write_workflow(
        project,
        "sleep_chain",
        {"budget.time_soft": "1h", "variables": {"rounds": 7, "extra": 3}},
    )
    refused_resume = run_workgraph(project, "resume")
    assert (refused_resume.returncode, refused_resume.stdout) == (1, "")
    assert refused_resume.stderr == (
        "the run is at or past its soft time limit of 1 s;"
        " pass --add budget.time_soft=<duration> to resume\n"
    )
    raised_resume = run_workgraph(project, "resume", "--add", "budget.time_soft=2")
    assert raised_resume.returncode == 5
    assert mask_durations(raised_resume.stdout) == "b: pass\nc: budget\nbudget at c · spent Ns\n"
    assert raised_resume.stderr == "node 'c': soft time limit of 3 s reached\n"
    status = run_workgraph(project, "status")
    assert_cli_call(
        status,
        0,
        """\
budget at c · spent Ns
node 'c': soft time limit of N s reached
spent time: N s
soft limit: N s
variable rounds: 1
variable extra: 3
""",
    )
    status_lines = status.stdout.splitlines()
    assert [status_lines[1], status_lines[3]] == [
        "node 'c': soft time limit of 3 s reached",
        "soft limit: 3 s",
    ]


def test_a_condition_routes_review_back_to_implement_and_the_views_show_the_changed_variable(
    project: Path, home: Path
) -> None:
    """S22: A transition entry lowers `max_rounds`, so the second `review` routes to `END`."""
    write_workflow(
        project,
        "routed",
        {
            "nodes.review.transitions.fail": [
                {
                    "when": "implement.visits < max_rounds",
                    "to": "implement",
                    "sub": {"max_rounds": 1},
                },
                {"to": "END"},
            ]
        },
    )
    run_record = f"{home}/.workgraph/run-records/default/<run id>"

    assert_cli_call(
        run_workgraph(project, "run", "routed", "issue #9"),
        0,
        """\
implement: pass
review: fail
implement: pass
review: fail
END · spent Ns
""",
    )
    assert_cli_call(
        run_workgraph(project, "show-journal"),
        0,
        """\
<time>  run: routed "issue #9"
<time>  implement#1: started
<time>  implement#1: pass → review  Ns
<time>  review#1: started
<time>  review#1: fail → implement  Ns  max_rounds=2
<time>  implement#2: started
<time>  implement#2: pass → review  Ns
<time>  review#2: started
<time>  review#2: fail → END  Ns
<time>  END · spent Ns
""",
    )
    assert_cli_call(
        run_workgraph(project, "show-node", "review#1"),
        0,
        f"""\
review#1
started  <time>
ended    <time>  Ns
cost     $0.00  spent $0.00

── input ──
issue #9

── stdout ──
(empty)

── stderr ──
(empty)

── outcome ──
fail → implement  max_rounds=2

── handoff ──
false
exit 1
{run_record}/review#1.stdout
{run_record}/review#1.stderr

""",
    )

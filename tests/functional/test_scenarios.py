"""The functional scenarios of the CLI boundary.

Each test runs one scenario of #554 or #608 through the `workgraph` executable, one subprocess per
CLI call.
"""

import re
import shlex
import signal
import subprocess
from pathlib import Path

import pytest

from tests.util.git_repositories import init_repository
from tests.util.harness_output import (
    OUTCOME_REQUEST_MESSAGE,
    build_amp_response,
    build_codex_response,
    build_copilot_response,
    build_outcome_response,
    build_pi_response,
    find_flag_value,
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
    write_executable,
    write_shell_script,
)
from tests.util.run_records import read_run_state_and_run_records_bytes
from tests.util.tmux import list_tmux_panes, list_tmux_sessions, list_tmux_windows
from tests.util.workflow_files import (
    write_script,
    write_tmux_configuration,
    write_user_configuration,
    write_workflow,
)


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


def test_a_run_parks_at_a_steer_node_and_a_resume_with_an_instruction_runs_the_sender_again(
    project: Path, home: Path
) -> None:
    """The run parks at `ask-human`, and the resume runs `check` again, which reaches `END`."""
    write_workflow(project, "steer")
    run_record = f"{home}/.workgraph/run-records/default/<run id>"
    parked_line = "parked at ask-human from check: Fix it, then resume. · spent Ns"
    review_material = f"""\
Review material from check:
sh -c 'cat "$WORKGRAPH_INSTRUCTION" 2>/dev/null; test -f fixed'
exit 1 -> fail
{run_record}/check#1.stdout
{run_record}/check#1.stderr
"""
    journal_through_the_park = f"""\
<time>  run: steer "issue #9"
<time>  first#1: started
<time>  first#1: fail → check  Ns
<time>  check#1: started
<time>  check#1: fail → ask-human  Ns
<time>  {parked_line}
"""

    assert_cli_call(
        run_workgraph(project, "run", "steer", "issue #9"),
        4,
        f"""\
first: fail
check: fail
ask-human: parked
{parked_line}
{review_material}""",
    )
    assert_cli_call(
        run_workgraph(project, "status"),
        0,
        f"""\
{parked_line}
{review_material}spent time: N s
""",
    )
    assert_cli_call(run_workgraph(project, "show-journal"), 0, journal_through_the_park)
    assert_cli_call(
        run_workgraph(project, "show-journal", "--graph"),
        0,
        """\
✗ first#1      Ns
│ fail
✗ check#1      Ns
│ fail
⬡ ask-human    parked Ns

run: steer "issue #9" · spent Ns · parked at ask-human from check for Ns: Fix it, then resume.
""",
    )
    (project / "fixed").touch()
    assert_cli_call(
        run_workgraph(project, "resume", "--instruction", "retry"),
        0,
        """\
check: pass
END · spent Ns
""",
    )
    assert_cli_call(
        run_workgraph(project, "show-node", "check#2"),
        0,
        f"""\
check#2
started  <time>
ended    <time>  Ns
cost     $0.00  spent $0.00

── input ──
issue #9

Handoff from first:
false
exit 1 -> fail
{run_record}/first#1.stdout
{run_record}/first#1.stderr

── stdout ──
retry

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
        journal_through_the_park
        + """\
<time>  resumed
<time>  check#2: started
<time>  check#2: pass → END  Ns
<time>  END · spent Ns
""",
    )
    assert_cli_call(
        run_workgraph(project, "show-journal", "--graph"),
        0,
        """\
✗ first#1      Ns
│ fail
✗ check#1      Ns
│ fail
⬡ ask-human    Ns
│ resumed
✓ check#2      Ns
│ pass
END

run: steer "issue #9" · spent Ns · END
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


def test_a_visit_budget_transition_takes_the_review_loop_to_its_target_with_the_handoff_of_review(
    project: Path,
) -> None:
    """S6: At the visit budget of `loop`, the run goes to `summary` in place of `review`."""
    write_workflow(project, "visit_budget_review")

    assert_cli_call(
        run_workgraph(project, "run", "visit_budget_review", "issue #9"),
        0,
        """\
review: fail
loop: pass
review: fail
loop: pass
summary: pass
END · spent Ns
""",
    )
    assert_cli_call(
        run_workgraph(project, "show-journal"),
        0,
        """\
<time>  run: visit_budget_review "issue #9"
<time>  review#1: started
<time>  review#1: fail → loop  Ns
<time>  loop#1: started
<time>  loop#1: pass → review  Ns
<time>  review#2: started
<time>  review#2: fail → loop  Ns
<time>  loop#2: started
<time>  loop#2: pass → review  Ns
<time>  loop: loop.budget.visits → summary
<time>  summary#1: started
<time>  summary#1: pass → END  Ns
<time>  END · spent Ns
""",
    )
    assert_cli_call(
        run_workgraph(project, "viz", "visit_budget_review", "--mermaid"),
        0,
        """\
flowchart TD
    review([review])
    review -->|pass| END
    review -->|fail| loop
    loop -->|pass| review
    loop -->|fail| END
    loop -.->|budget.visits| summary
    summary -->|pass| END
    summary -->|fail| END
""",
    )


def test_a_visit_budget_stops_the_run_and_a_resume_with_an_add_or_a_set_runs_on(
    project: Path,
) -> None:
    """S7: The third `test` run stops the run, and an add and then a set each let it run on."""
    write_workflow(project, "visit_budget_loop")

    assert_cli_call(
        run_workgraph(project, "run", "visit_budget_loop", "issue #9"),
        5,
        """\
test: fail
fix: pass
test: fail
fix: pass
test: fail
fix: budget
budget at fix · spent Ns
""",
        "node 'test': test.budget.visits of 3 reached\n",
    )
    assert_cli_call(
        run_workgraph(project, "show-journal"),
        0,
        """\
<time>  run: visit_budget_loop "issue #9"
<time>  test#1: started
<time>  test#1: fail → fix  Ns
<time>  fix#1: started
<time>  fix#1: pass → test  Ns
<time>  test#2: started
<time>  test#2: fail → fix  Ns
<time>  fix#2: started
<time>  fix#2: pass → test  Ns
<time>  test#3: started
<time>  test#3: fail → fix  Ns
<time>  budget at fix · spent Ns
""",
    )
    assert_cli_call(
        run_workgraph(project, "status"),
        0,
        """\
budget at fix · spent Ns
node 'test': test.budget.visits of 3 reached
spent time: N s
visit budget test: 3 of 3
""",
    )
    entries_before = read_run_state_and_run_records_bytes(project)
    assert_cli_call(
        run_workgraph(project, "resume"),
        1,
        "",
        "the visit count of node 'test' is at or past its visit budget of 3;"
        " pass --add test.budget.visits=<count> or --set test.visits=<count> to resume\n",
    )
    assert read_run_state_and_run_records_bytes(project) == entries_before
    assert_cli_call(
        run_workgraph(project, "resume", "--add", "test.budget.visits=1"),
        5,
        """\
fix: pass
test: fail
fix: budget
budget at fix · spent Ns
""",
        "node 'test': test.budget.visits of 4 reached\n",
    )
    assert_cli_call(
        run_workgraph(project, "resume", "--set", "test.visits=0"),
        5,
        """\
fix: pass
test: fail
fix: pass
test: fail
fix: pass
test: fail
fix: pass
test: fail
fix: budget
budget at fix · spent Ns
""",
        "node 'test': test.budget.visits of 4 reached\n",
    )


def test_a_transition_entry_that_sets_the_visit_count_to_zero_keeps_a_loop_under_its_visit_budget(
    project: Path,
) -> None:
    """S8: The pass entry of `check` sets its visit count to 0, and it runs four times under 3."""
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
<time>  check#2: pass → recheck  Ns  check.visits=0
<time>  recheck#1: started
<time>  recheck#1: fail → check  Ns
<time>  check#3: started
<time>  check#3: fail → check  Ns
<time>  check#4: started
<time>  check#4: pass → recheck  Ns  check.visits=0
<time>  recheck#2: started
<time>  recheck#2: pass → END  Ns
<time>  END · spent Ns
""",
    )


def test_a_soft_time_limit_stops_the_run_at_the_end_of_a_node_run_and_an_add_ends_it(
    project: Path,
) -> None:
    """S9: The soft limit stops the run at the end of `wait#1`, and an add lets it reach `END`."""
    write_workflow(
        project,
        "soft",
        {
            "nodes.wait.transitions.pass": [
                {"when": "wait.visits < 3", "to": "wait"},
                {"to": "END"},
            ]
        },
    )
    stop_message = "node 'wait': budget.time_soft of 0.1 s reached\n"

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


def test_a_hard_time_limit_kills_the_node_run_with_a_budget_stop_and_an_add_ends_the_run(
    project: Path,
) -> None:
    """S10: The hard limit kills `wait#1`, and an add lets `wait#2` run and reach `END`."""
    write_workflow(project, "hard")
    stop_message = "node 'wait': budget.time_hard of 0.3 s reached\n"

    assert_cli_call(
        run_workgraph(project, "run", "hard", "issue #9"),
        5,
        """\
wait: failure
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
        run_workgraph(project, "resume"),
        1,
        "",
        "the run is at or past its hard time limit of 0.3 s;"
        " pass --add budget.time_hard=<duration> to resume\n",
    )
    assert_cli_call(
        run_workgraph(project, "resume", "--add", "budget.time_hard=10s"),
        0,
        """\
wait: pass
END · spent Ns
""",
    )
    assert_cli_call(
        run_workgraph(project, "show-journal"),
        0,
        """\
<time>  run: hard "issue #9"
<time>  wait#1: started
<time>  wait#1: failure: node 'wait': budget.time_hard of 0.3 s reached  Ns
<time>  budget at wait · spent Ns
<time>  resumed  budget.time_hard=10.3
<time>  wait#2: started
<time>  wait#2: pass → END  Ns
<time>  END · spent Ns
""",
    )
    assert_cli_call(run_workgraph(project, "status"), 0, "END · spent Ns\n")


def test_a_cost_limit_stops_the_run_before_the_next_node_and_an_add_ends_it(
    project: Path, fake_claude: None
) -> None:
    """S11: The cost of `plan#1` stops the run at its end, and an add lets `build` reach `END`."""
    write_workflow(project, "cost_with_time_limit")
    queue_responses(
        project,
        build_outcome_response("done", "Plan ready.", 1.2),
        build_outcome_response("done", cost=0.3),
    )
    stop_message = "node 'plan': budget.cost of 1 USD reached\n"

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
exit 1 -> fail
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


def test_remove_run_records_removes_the_records_of_a_parked_run_and_of_the_run_that_discarded_it(
    project: Path, home: Path
) -> None:
    """S19: The removal removes the records of both runs, and `status` still shows `END`."""
    write_workflow(
        project,
        "steer",
        {
            "nodes.first.command": "true",
            "nodes.first.transitions.pass": "check",
            "nodes.check.command": "sh -c 'test -f parked || { touch parked; exit 1; }'",
        },
    )
    repository_folder = home / ".workgraph" / "run-records" / "default"
    masked_run_record = f"{repository_folder}/<run id>"

    assert_cli_call(
        run_workgraph(project, "run", "steer", "issue #9"),
        4,
        f"""\
first: pass
check: fail
ask-human: parked
parked at ask-human from check: Fix it, then resume. · spent Ns
Review material from check:
sh -c 'test -f parked || {{ touch parked; exit 1; }}'
exit 1 -> fail
{masked_run_record}/check#1.stdout
{masked_run_record}/check#1.stderr
""",
    )
    assert_cli_call(
        run_workgraph(project, "run", "steer", "issue #9", "--discard"),
        0,
        """\
first: pass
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
· plan#1  Ns  $0.80  outcome request
│ done
END

run: agents "input" · spent Ns · $0.80 · END
""",
    )


def test_a_run_with_toned_outcome_entries_draws_each_node_run_with_the_glyph_of_its_tone(
    project: Path, fake_claude: None
) -> None:
    """The tone of an outcome entry decides the glyph of the node run in show-journal --graph."""
    write_workflow(project, "toned")
    queue_responses(project, build_outcome_response("stale"), build_outcome_response("done"))

    assert_cli_call(
        run_workgraph(project, "run", "toned", "issue #9"),
        0,
        """\
implement: stale
implement: done
END · spent Ns
""",
    )
    assert_cli_call(
        run_workgraph(project, "show-journal", "--graph"),
        0,
        """\
! implement#1  Ns  $0.00
│ stale
· implement#2  Ns  $0.00
│ done
END

run: toned "issue #9" · spent Ns · END
""",
    )


def test_a_script_node_chooses_its_outcome_by_the_exit_code_of_its_script(project: Path) -> None:
    """The exit code of the script selects the outcome entry, and the catch-all entry takes any other code."""
    write_workflow(project, "review_tier")
    tier_script = "#!/bin/sh\necho tier out\necho tier err >&2\nexit {exit_code}\n"
    write_script(project, "tier.py", tier_script.format(exit_code=11))

    assert_cli_call(
        run_workgraph(project, "viz", "review_tier", "--mermaid"),
        0,
        """\
flowchart TD
    review-tier([review-tier])
    review-tier -->|low| END
    review-tier -->|standard| END
    review-tier -->|high| END
    review-tier -->|error| END
""",
    )
    assert_cli_call(
        run_workgraph(project, "run", "review_tier", "input"),
        0,
        "review-tier: high\nEND · spent Ns\n",
    )
    assert_cli_call(
        run_workgraph(project, "show-journal", "--graph"),
        0,
        """\
! review-tier#1  Ns
│ high
END

run: review_tier "input" · spent Ns · END
""",
    )
    for exit_code, outcome in ((0, "low"), (10, "standard"), (1, "error")):
        write_script(project, "tier.py", tier_script.format(exit_code=exit_code))
        assert_cli_call(
            run_workgraph(project, "run", "review_tier", "input"),
            0,
            f"review-tier: {outcome}\nEND · spent Ns\n",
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
    assert first_run.stderr == "node 'a': budget.time_soft of 1 s reached\n"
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
    assert raised_resume.stderr == "node 'b': budget.time_soft of 3 s reached\n"
    status = run_workgraph(project, "status")
    assert_cli_call(
        status,
        0,
        """\
budget at c · spent Ns
node 'b': budget.time_soft of N s reached
spent time: N s
soft limit: N s
variable rounds: 1
variable extra: 3
""",
    )
    status_lines = status.stdout.splitlines()
    assert [status_lines[1], status_lines[3]] == [
        "node 'b': budget.time_soft of 3 s reached",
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
exit 1 -> fail
{run_record}/review#1.stdout
{run_record}/review#1.stderr

""",
    )


def test_a_soft_limit_takes_its_budget_transition_to_a_gate_and_an_accept_to_continue_ends_the_run(
    project: Path, home: Path
) -> None:
    """A budget transition parks at `approve-more`, and `accept` continues the run at `next`."""
    write_workflow(project, "soft_budget_gate")
    run_record = f"{home}/.workgraph/run-records/default/<run id>"
    parked_line = "parked at approve-more: The soft time limit is reached. Add 1 hour? · spent Ns"
    journal_through_the_park = f"""\
<time>  run: soft_budget_gate "issue #9"
<time>  first#1: started
<time>  first#1: fail → next  Ns
<time>  first: budget.time_soft → approve-more
<time>  {parked_line}
"""

    assert_cli_call(
        run_workgraph(project, "run", "soft_budget_gate", "issue #9"),
        4,
        f"""\
first: fail
approve-more: parked
{parked_line}
Review material from first:
sh -c 'sleep 0.2; exit 1'
exit 1 -> fail
{run_record}/first#1.stdout
{run_record}/first#1.stderr
""",
    )
    assert_cli_call(run_workgraph(project, "show-journal"), 0, journal_through_the_park)
    assert_cli_call(
        run_workgraph(project, "show-journal", "--graph"),
        0,
        """\
✗ first#1         Ns
│ fail
┆ first → budget.time_soft
⬡ approve-more    parked Ns

run: soft_budget_gate "issue #9" · spent Ns · parked at approve-more for Ns: The soft time limit is reached. Add 1 hour?
""",  # noqa: E501
    )
    entries_before = read_run_state_and_run_records_bytes(project)
    assert_cli_call(
        run_workgraph(project, "resume", "--decision", "reject", "--feedback", "no"),
        1,
        "",
        "the run is at or past its soft time limit of 0.1 s;"
        " pass --add budget.time_soft=<duration> to resume\n",
    )
    assert read_run_state_and_run_records_bytes(project) == entries_before
    assert_cli_call(
        run_workgraph(project, "resume", "--decision", "accept"),
        0,
        """\
approve-more: accept
next: pass
END · spent Ns
""",
    )
    assert_cli_call(
        run_workgraph(project, "show-journal"),
        0,
        journal_through_the_park
        + """\
<time>  approve-more: accept → next  budget.time_soft=3600.1
<time>  next#1: started
<time>  next#1: pass → END  Ns
<time>  END · spent Ns
""",
    )


def test_a_hard_limit_kill_takes_its_budget_transition_and_continue_runs_the_killed_node_again(
    project: Path,
) -> None:
    """The hard limit kills `slow#1`, `wait` continues the run, and `slow#2` reaches `END`."""
    write_workflow(project, "hard_budget_wait")

    assert_cli_call(
        run_workgraph(project, "run", "hard_budget_wait", "issue #9"),
        0,
        """\
first: fail
slow: failure
wait: pass
slow: pass
END · spent Ns
""",
    )
    assert_cli_call(
        run_workgraph(project, "show-journal"),
        0,
        """\
<time>  run: hard_budget_wait "issue #9"
<time>  first#1: started
<time>  first#1: fail → slow  Ns
<time>  slow#1: started
<time>  slow#1: failure: node 'slow': budget.time_hard of 0.3 s reached  Ns
<time>  slow: budget.time_hard → wait
<time>  wait#1: started
<time>  wait#1: pass → slow  Ns  budget.time_hard=3600.3
<time>  slow#2: started
<time>  slow#2: pass → END  Ns
<time>  END · spent Ns
""",
    )


def test_a_tmux_run_creates_the_session_window_and_pane_for_an_agent_and_closes_them_after_the_spawn(
    project: Path, private_tmux_server: None
) -> None:
    ready_path = project / "ready"
    release_path = project / "release"
    harness_path = write_shell_script(
        project / "waiting-harness.sh",
        [
            f"touch {shlex.quote(str(ready_path))}",
            f"while [ ! -f {shlex.quote(str(release_path))} ]; do sleep 0.01; done",
            'printf \'%s\\n\' \'{"type":"result","is_error":false,'
            '"structured_output":{"outcome":"done"}}\'',
        ],
    )
    snapshot_record_path = project / "snapshot-tmux-pane.txt"
    snapshot_script = project / "snapshot.sh"
    write_executable(
        snapshot_script,
        "#!/bin/sh\n"
        f"printf '%s' \"${{TMUX_PANE-unset}}\" > {shlex.quote(str(snapshot_record_path))}\n",
    )
    write_workflow(project, "agent_then_command", {"nodes.snapshot.command": str(snapshot_script)})
    write_tmux_configuration(project, {"harnesses.claude": str(harness_path)})
    process = start_workgraph(project, "run", "agent_then_command", "issue #9")
    try:
        poll_until(ready_path.exists)
        assert list_tmux_sessions() == ["workgraph"]
        assert [window["window_name"] for window in list_tmux_windows("workgraph")] == [
            f"{project.name}-{process.pid}"
        ]
        panes = list_tmux_panes("workgraph")
        assert len(panes) == 1
        assert panes[0]["pane_title"] == "review#1"
    finally:
        release_path.touch()
        stdout, stderr = process.communicate()
    assert_cli_call(
        subprocess.CompletedProcess(process.args, process.returncode, stdout, stderr),
        0,
        "review: done\nsnapshot: pass\nEND · spent Ns\n",
    )
    assert snapshot_record_path.read_text() == "unset"
    assert list_tmux_panes("workgraph") == []
    assert list_tmux_windows("workgraph") == []
    assert list_tmux_sessions() == []


def test_a_tmux_run_without_tmux_on_path_fails_the_agent_node_and_runs_a_command_only_workflow(
    project: Path,
    private_tmux_server: None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    write_tmux_configuration(project)
    write_workflow(project, "rework")
    empty_bin_directory = tmp_path / "empty-bin"
    empty_bin_directory.mkdir()
    monkeypatch.setenv("PATH", str(empty_bin_directory))

    assert_cli_call(
        run_workgraph(project, "run", "rework", "issue #9"),
        2,
        "plan: failure\nfailure at plan · spent Ns\n",
        "node 'plan': spawn failure: [Errno 2] No such file or directory: 'tmux'\n",
    )
    write_workflow(project, "minimal", {"nodes.check.command": "/bin/true"})
    assert_cli_call(
        run_workgraph(project, "run", "minimal", "issue #9", "--discard"),
        0,
        "check: pass\nEND · spent Ns\n",
    )


def test_a_tmux_agent_that_exits_with_code_7_right_away_ends_the_run_with_the_agent_failure(
    project: Path, private_tmux_server: None
) -> None:
    harness_path = write_shell_script(project / "exit7-harness.sh", ["exit 7"])
    write_tmux_configuration(project, {"harnesses.claude": str(harness_path)})
    write_workflow(project, "rework")

    assert_cli_call(
        run_workgraph(project, "run", "rework", "issue #9"),
        2,
        "plan: failure\nfailure at plan · spent Ns\n",
        "node 'plan': agent exited with code 7\n",
    )
    assert list_tmux_sessions() == []


@pytest.mark.parametrize(
    "signal_number", [signal.SIGINT, signal.SIGTERM], ids=["ctrl-c", "sigterm"]
)
def test_a_signal_during_a_tmux_spawn_ends_the_run_with_130_and_leaves_no_process_or_pane(
    project: Path,
    private_tmux_server: None,
    tmp_path: Path,
    signal_number: signal.Signals,
    child_pids_to_kill: list[int],
) -> None:
    child_pid_path = tmp_path / "child.pid"
    ready_path = tmp_path / "ready"
    harness_path = write_shell_script(
        project / "signal-harness.sh",
        [
            "setsid sleep 60 >/dev/null 2>&1 &",
            f"echo $! > {shlex.quote(str(child_pid_path))}",
            f"touch {shlex.quote(str(ready_path))}",
            "sleep 60",
        ],
    )
    write_tmux_configuration(project, {"harnesses.claude": str(harness_path)})
    write_workflow(project, "rework")
    started_process = start_workgraph(project, "run", "rework", "issue #9")
    poll_until(ready_path.exists)
    child_pid = int(child_pid_path.read_text().strip())
    child_pids_to_kill.append(child_pid)
    started_process.send_signal(signal_number)
    stdout, stderr = started_process.communicate()

    assert_cli_call(
        subprocess.CompletedProcess(
            started_process.args, started_process.returncode, stdout, stderr
        ),
        130,
        "interrupted at plan · spent Ns\n",
    )
    poll_until(lambda: not Path(f"/proc/{child_pid}").exists())
    assert list_tmux_panes("workgraph") == []
    assert list_tmux_sessions() == []

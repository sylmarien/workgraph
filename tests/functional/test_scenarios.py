"""The functional scenarios of the CLI boundary.

Each test runs one scenario of #554, #608, #713, #744, #745, #746, #748, #755, #767, #773, #774,
#775, #776, #777, #778, #794, or #796 through the `workgraph` executable, one subprocess per CLI
call.
"""

import os
import re
import shlex
import shutil
import signal
import subprocess
import time
from pathlib import Path

import pytest

from tests.util.git_repositories import init_repository
from tests.util.harness_output import (
    OUTCOME_REQUEST_MESSAGE,
    build_amp_response,
    build_antigravity_response,
    build_claude_session_event,
    build_codex_response,
    build_copilot_response,
    build_outcome_response,
    build_pi_response,
    build_response_after_the_budget_event,
    find_flag_value,
    queue_agent_responses,
    queue_budgeted_review_responses,
    queue_responses,
    read_spawn_argv,
    read_spawn_prompts,
)
from tests.util.podman import (
    AGENT_CONTAINER_ACCESS,
    PODMAN_IMAGE,
    install_podman_that_interrupts_the_process_group_of_its_parent,
    is_container_running,
    list_run_containers,
    set_up_agent_container_mounts,
)
from tests.util.prepare_commands import build_log_command, install_prepare_command
from tests.util.processes import (
    build_journal_wait,
    mask_durations,
    poll_until,
    run_workgraph,
    sort_fan_out_lines,
    start_workgraph,
    wait_until_process_group_ends,
)
from tests.util.run_records import (
    find_run_record,
    list_run_records,
    list_start_handoffs_after_the_resume,
    read_directory_bytes,
    read_project_journal,
    read_project_state,
    read_run_state_and_run_records_bytes,
)
from tests.util.workflow_files import (
    PLANNER_DEFINITION,
    write_agent,
    write_script,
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


def order_rows_by_start[Row](project: Path, rows: dict[str, Row]) -> list[Row]:
    """Return the rows, keyed by node run name, in the order of their start events."""
    return [
        rows[event["node"]]
        for event in read_project_journal(project)
        if event["event"] == "start" and event["node"] in rows
    ]


def draw_groups_by_start(project: Path, groups: dict[str, list[str]]) -> list[str]:
    """Return the graph rows of the two groups of a fan-out, each row after its connector.

    The key of a group is the name of its first node run, and the groups follow the order of the
    start events of these node runs.
    """
    first_group, last_group = order_rows_by_start(project, groups)
    return [
        f"┬ {first_group[0]}",
        *(f"│ {row}" for row in first_group[1:]),
        f"└ {last_group[0]}",
        *(f"  {row}" for row in last_group[1:]),
    ]


def list_groups_by_start(project: Path, groups: dict[str, list[str]]) -> list[str]:
    """Return the lines of the groups of show-node in the order of their first starts.

    The key of a group is the name of its first node run.
    """
    return [line for group_lines in order_rows_by_start(project, groups) for line in group_lines]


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
    fake_agy: None,
) -> None:
    """S1: The run reaches `END` through one agent node run of each of the six harnesses."""
    write_workflow(project, "mixed_harnesses")
    queue_responses(
        project,
        build_outcome_response("done"),
        build_codex_response("done"),
        build_pi_response("done"),
        build_copilot_response("done"),
        build_amp_response("done"),
        build_antigravity_response("done"),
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
│        publish         │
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
publish: done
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
<time>  ship#1: done → publish  Ns  $0.00
<time>  publish#1: started
<time>  publish#1: done → END  Ns  $0.00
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
decisions: accept, reject (--feedback)
No review material.
""",
    )
    assert_cli_call(
        run_workgraph(project, "status"),
        0,
        """\
parked at approve: Ship it? · spent Ns
decisions: accept, reject (--feedback)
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
decisions: accept, reject (--feedback)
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


def test_a_run_parks_at_a_gate_node_with_declared_decisions_and_each_resume_follows_the_chosen_one(
    project: Path, home: Path
) -> None:
    """`revise` runs `design` again with the feedback, and `plan` ends the run through `plan`."""
    write_workflow(project, "named_decisions")
    run_record = f"{home}/.workgraph/run-records/default/<run id>"
    parked_line = "parked at approve-design: Plan from this design? · spent Ns"
    decisions_line = "decisions: plan, revise (--feedback), drop"

    def build_design_handoff(node_run_name: str) -> str:
        return (
            f"true\nexit 0 -> done\n{run_record}/{node_run_name}.stdout\n"
            f"{run_record}/{node_run_name}.stderr\n"
        )

    def build_park_output(node_run_name: str) -> str:
        return (
            f"approve-design: parked\n{parked_line}\n{decisions_line}\n"
            f"Review material from design:\n{build_design_handoff(node_run_name)}"
        )

    assert_cli_call(
        run_workgraph(project, "viz", "named_decisions", "--mermaid"),
        0,
        """\
flowchart TD
    design([design])
    design -->|done| approve-design
    design -->|fail| END
    approve-design{{approve-design}}
    approve-design -->|plan| plan
    approve-design -->|revise| design
    approve-design -->|drop| END
    plan -->|pass| END
    plan -->|fail| END
""",
    )
    assert_cli_call(
        run_workgraph(project, "run", "named_decisions", "issue #9"),
        4,
        f"design: done\n{build_park_output('design#1')}",
    )
    assert_cli_call(
        run_workgraph(project, "status"),
        0,
        f"{parked_line}\n{decisions_line}\nReview material from design:\n"
        f"{build_design_handoff('design#1')}spent time: N s\n",
    )
    entries_before = read_run_state_and_run_records_bytes(project)
    assert_cli_call(
        run_workgraph(project, "resume"),
        1,
        "",
        "the run is parked at gate 'approve-design'; pass --decision plan, revise, drop\n",
    )
    assert_cli_call(
        run_workgraph(project, "resume", "--decision", "drpo"),
        1,
        "",
        "gate 'approve-design' has no decision 'drpo'; pass one of plan, revise, drop\n",
    )
    assert read_run_state_and_run_records_bytes(project) == entries_before
    assert_cli_call(
        run_workgraph(project, "resume", "--decision", "revise", "--feedback", "Add a test."),
        4,
        f"approve-design: revise\ndesign: done\n{build_park_output('design#2')}",
    )
    assert_cli_call(
        run_workgraph(project, "resume", "--decision", "plan", "--instruction", "Keep it short."),
        0,
        "approve-design: plan\nplan: pass\nEND · spent Ns\n",
    )
    assert_cli_call(
        run_workgraph(project, "show-node", "plan#1"),
        0,
        f"""\
plan#1
started  <time>
ended    <time>  Ns
cost     $0.00  spent $0.00

── input ──
issue #9

Handoff from design:
{build_design_handoff("design#2")}
── stdout ──
Keep it short.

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
<time>  run: named_decisions "issue #9"
<time>  design#1: started
<time>  design#1: done → approve-design  Ns
<time>  parked at approve-design: Plan from this design? · spent Ns
<time>  approve-design: revise
<time>  design#2: started
<time>  design#2: done → approve-design  Ns
<time>  parked at approve-design: Plan from this design? · spent Ns
<time>  approve-design: plan
<time>  plan#1: started
<time>  plan#1: pass → END  Ns
<time>  END · spent Ns
""",
    )
    assert_cli_call(
        run_workgraph(project, "show-journal", "--graph"),
        0,
        """\
✓ design#1          Ns
│ done
⬡ approve-design    Ns
│ revise
✓ design#2          Ns
│ done
⬡ approve-design    Ns
│ plan
✓ plan#1            Ns
│ pass
END

run: named_decisions "issue #9" · spent Ns · END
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


def test_a_resume_gives_the_outcome_of_a_parked_agent_node_and_a_later_node_run_resumes_its_agent_session(
    project: Path, fake_claude: None
) -> None:
    """A resume gives `done` for the parked `implement#1`, and `implement#2` resumes its session."""
    write_workflow(project, "implement_review")
    queue_agent_responses(
        project,
        "implementer",
        build_outcome_response("blocked", "The database is down.", session="implement-1"),
        build_outcome_response("done", session="implement-1"),
    )
    queue_agent_responses(
        project,
        "reviewer",
        build_outcome_response("changes", "Add a test."),
        build_outcome_response("approve"),
    )
    parked_line = "parked at ask-human from implement: What next? · spent Ns"
    implement_node_run = """\
implement#1
started  <time>
ended    <time>  Ns
cost     $0.00  spent $0.00
session  implement-1

── input ──
issue #9

── stdout ──
(none)

── stderr ──
(empty)

── permission denials ──
(none)

── outcome ──
blocked → ask-human

── handoff ──
The database is down.

"""

    assert_cli_call(
        run_workgraph(project, "run", "implement_review", "issue #9"),
        4,
        f"""\
plan: pass
implement: blocked
ask-human: parked
{parked_line}
Review material from implement:
The database is down.
""",
    )
    assert_cli_call(run_workgraph(project, "show-node", "implement#1"), 0, implement_node_run)
    assert_cli_call(
        run_workgraph(
            project, "resume", "--outcome", "done", "--handoff", "Implemented with the v2 API."
        ),
        0,
        """\
implement: done
review: changes
implement: done
review: approve
END · spent Ns
""",
    )
    spawns = read_spawn_argv(project)
    assert len(spawns) == 4
    assert find_flag_value(spawns[2], "--resume") == "implement-1"
    assert_cli_call(
        run_workgraph(project, "show-node", "review#1"),
        0,
        """\
review#1
started  <time>
ended    <time>  Ns
cost     $0.00  spent $0.00

── input ──
issue #9

Handoff from implement:
Implemented with the v2 API.

── stdout ──
(none)

── stderr ──
(empty)

── permission denials ──
(none)

── outcome ──
changes → implement

── handoff ──
Add a test.

""",
    )
    assert_cli_call(run_workgraph(project, "show-node", "implement#1"), 0, implement_node_run)
    assert_cli_call(
        run_workgraph(project, "show-journal"),
        0,
        f"""\
<time>  run: implement_review "issue #9"
<time>  plan#1: started
<time>  plan#1: pass → implement  Ns
<time>  implement#1: started
<time>  implement#1: blocked → ask-human  Ns  $0.00
<time>  {parked_line}
<time>  implement: done → review
<time>  review#1: started
<time>  review#1: changes → implement  Ns  $0.00
<time>  implement#2: started  resumed implement#1
<time>  implement#2: done → review  Ns  $0.00
<time>  review#2: started
<time>  review#2: approve → END  Ns  $0.00
<time>  END · spent Ns
""",
    )
    assert_cli_call(
        run_workgraph(project, "show-journal", "--graph"),
        0,
        """\
✓ plan#1       Ns
│ pass
! implement#1  Ns  $0.00
│ blocked
⬡ ask-human    Ns
│ implement: done
· review#1     Ns  $0.00
│ changes
✓ implement#2  Ns  $0.00  resumed implement#1
│ done
· review#2     Ns  $0.00
│ approve
END

run: implement_review "issue #9" · spent Ns · END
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


def test_a_take_over_line_opens_the_agent_session_of_a_failed_run_and_a_resume_continues_it(
    project: Path, tmp_path: Path, fake_claude: None
) -> None:
    """A take-over of the failed `plan#1` opens its agent session, and the hand-back reaches `END`."""
    write_workflow(project, "rework")
    queue_responses(project, build_outcome_response("done", cost=0.5, session="plan-1") + "\tEXIT1")
    assert_cli_call(
        run_workgraph(project, "run", "rework", "issue #9"),
        2,
        """\
plan: failure
failure at plan · spent Ns · $0.50
""",
        "node 'plan': agent exited with code 1\n",
    )

    take_over = run_workgraph(project, "resume", "--interactive", "--print-command")
    agents_path = project / ".workgraph" / "run-state" / "plan.take-over.claude"
    assert_cli_call(
        take_over,
        0,
        f'cd {project} && claude --agents "$(cat {agents_path})" --agent planner'
        " --model opus --effort high --resume plan-1\n",
    )
    queue_responses(project, "")
    interactive_session = subprocess.run(
        ["sh", "-c", take_over.stdout],
        cwd=tmp_path,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )
    assert_cli_call(interactive_session, 0, "")
    assert read_spawn_argv(project)[1] == [
        "--agents",
        '{"planner": {"description": "planner", "prompt": "You are the planner."}}',
        "--agent",
        "planner",
        "--model",
        "opus",
        "--effort",
        "high",
        "--resume",
        "plan-1",
    ]
    assert_cli_call(
        run_workgraph(project, "status"),
        0,
        """\
failure at plan · spent Ns · $0.50
node 'plan': agent exited with code 1
spent time: N s
""",
    )

    queue_responses(project, build_outcome_response("done", cost=0.75, session="plan-1"))
    assert_cli_call(
        run_workgraph(project, "resume"),
        0,
        """\
plan: done
END · spent Ns · $0.75
""",
    )
    assert find_flag_value(read_spawn_argv(project)[2], "--resume") == "plan-1"


def test_a_take_over_holds_the_lock_until_the_harness_exits_and_a_resume_continues_its_agent_session(
    project: Path, fake_claude: None
) -> None:
    """A take-over that workgraph starts on the failed `plan#1` refuses every run until it ends."""
    write_workflow(project, "rework")
    queue_responses(project, build_outcome_response("done", cost=0.5, session="plan-1") + "\tEXIT1")
    assert_cli_call(
        run_workgraph(project, "run", "rework", "issue #9"),
        2,
        """\
plan: failure
failure at plan · spent Ns · $0.50
""",
        "node 'plan': agent exited with code 1\n",
    )

    queue_responses(
        project,
        "harness started\tRUNtouch take-over-started; until test -f release; do sleep 0.05; done",
    )
    take_over = start_workgraph(project, "resume", "--interactive")
    try:
        poll_until((project / "take-over-started").exists)
        for arguments in (
            ["run", "rework", "issue #9"],
            ["run", "rework", "issue #9", "--discard"],
            ["resume"],
            ["resume", "--interactive"],
        ):
            assert_cli_call(
                run_workgraph(project, *arguments),
                1,
                "",
                "a run is already in progress in .\n",
            )
        assert_cli_call(
            run_workgraph(project, "status"),
            0,
            """\
failure at plan · spent Ns · $0.50
node 'plan': agent exited with code 1
spent time: N s
""",
        )
    finally:
        (project / "release").touch()
    agents_path = project / ".workgraph" / "run-state" / "plan.take-over.claude"
    assert_cli_call(
        finish_started_call(take_over, ""),
        0,
        f'cd {project} && claude --agents "$(cat {agents_path})" --agent planner'
        " --model opus --effort high --resume plan-1\n"
        "harness started\n"
        "failure at plan · spent Ns · $0.50\n",
    )

    queue_responses(project, build_outcome_response("done", cost=0.75, session="plan-1"))
    assert_cli_call(
        run_workgraph(project, "resume"),
        0,
        """\
plan: done
END · spent Ns · $0.75
""",
    )
    assert find_flag_value(read_spawn_argv(project)[-1], "--resume") == "plan-1"


def test_two_take_overs_of_a_cut_fan_out_change_no_run_state_and_a_resume_continues_both_agent_sessions(  # noqa: E501
    project: Path, fake_claude: None
) -> None:
    """An interrupt cuts `spec-review` and `test-review` after the two other branches have ended."""
    write_workflow(project, "agent_reviews")
    wait_for_ended_branches = "; ".join(
        build_journal_wait(f'"end".*"{node_name}#1"')
        for node_name in ("standards-review", "overengineering-review")
    )
    waiting_files = []
    for node_name in ("spec-review", "test-review"):
        waiting_file = project / f"{node_name}-waits"
        waiting_files.append(waiting_file)
        session_event = build_claude_session_event(f"{node_name}-session")
        queue_agent_responses(
            project,
            node_name,
            f"{session_event}\tRUN{wait_for_ended_branches}; touch {waiting_file.name}; sleep 60",
        )
    for node_name in ("standards-review", "overengineering-review"):
        queue_agent_responses(project, node_name, build_outcome_response("pass"))
    started_run = start_workgraph(project, "run", "agent_reviews", "issue #9")
    for waiting_file in waiting_files:
        poll_until(waiting_file.exists)
    started_run.send_signal(signal.SIGINT)
    assert_fan_out_call(
        finish_started_call(started_run, ""),
        130,
        [(0, 2)],
        [
            "review/overengineering-review: pass",
            "review/standards-review: pass",
            "interrupted at review · spent Ns",
        ],
    )
    state_path = project / ".workgraph" / "run-state" / "state.json"
    state_bytes = state_path.read_bytes()
    journal_path = find_run_record(project) / "journal.jsonl"
    journal_bytes = journal_path.read_bytes()

    assert_cli_call(
        run_workgraph(project, "status"),
        0,
        """\
interrupted at review · spent Ns
branch spec-review: interrupted, resume starts spec-review
branch standards-review: pass
branch overengineering-review: pass
branch test-review: interrupted, resume starts test-review
take-over: spec-review, test-review
spent time: N s
""",
    )
    assert_cli_call(
        run_workgraph(project, "resume", "--interactive"),
        1,
        "",
        "node 'review' is a map node; pass --interactive with one of spec-review, test-review\n",
    )
    for node_name in ("spec-review", "test-review"):
        queue_agent_responses(project, node_name, "")
        agents_path = project / ".workgraph" / "run-state" / f"{node_name}.take-over.claude"
        assert_cli_call(
            run_workgraph(project, "resume", "--interactive", node_name),
            0,
            f'cd {project} && claude --agents "$(cat {agents_path})" --agent {node_name}'
            f" --model opus --effort high --resume {node_name}-session\n"
            "interrupted at review · spent Ns\n",
        )
    assert state_path.read_bytes() == state_bytes
    assert journal_path.read_bytes() == journal_bytes

    for node_name in ("spec-review", "test-review"):
        queue_agent_responses(project, node_name, build_outcome_response("pass"))
    assert_fan_out_call(
        run_workgraph(project, "resume"),
        0,
        [(0, 3)],
        [
            "review/spec-review/validate-spec-review: pass",
            "review/spec-review: pass",
            "review/test-review: pass",
            "review: pass",
            "END · spent Ns",
        ],
    )
    for node_name in ("spec-review", "test-review"):
        _, take_over_argv, resumed_argv = [
            argv
            for argv in read_spawn_argv(project)
            if find_flag_value(argv, "--agent") == node_name
        ]
        assert find_flag_value(take_over_argv, "--resume") == f"{node_name}-session"
        assert find_flag_value(resumed_argv, "--resume") == f"{node_name}-session"
    assert sorted(list_start_handoffs_after_the_resume(project)) == [
        "review#2",
        "spec-review#2",
        "test-review#2",
        "validate-spec-review#1",
    ]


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


def test_a_run_parks_at_a_steer_node_after_a_failed_branch_and_a_resume_runs_only_the_failed_branch(
    project: Path,
) -> None:
    """The review of `test-review` fails until the executable that its command names exists."""
    write_workflow(
        project,
        "review_outcomes",
        {
            "nodes.repair": {"steer": "Repair the test review, then resume."},
            "nodes.test-review.command": "./run-test-review",
        },
    )
    parked_line = "parked at repair from review: Repair the test review, then resume. · spent Ns"
    review_material = [
        "Review material from review:",
        "spec-review: pass",
        "",
        "standards-review: pass",
        "",
        "overengineering-review: pass",
        "",
        "test-review: FAILURE",
        "node 'test-review': spawn failure: [Errno 2] No such file or directory:"
        " './run-test-review'",
    ]

    assert_fan_out_call(
        run_workgraph(project, "run", "review_outcomes", "issue #9"),
        4,
        [(0, 4)],
        [
            "review/overengineering-review: pass",
            "review/spec-review: pass",
            "review/standards-review: pass",
            "review/test-review: failure",
            "review: broken",
            "repair: parked",
            parked_line,
            *review_material,
        ],
    )
    script = project / "run-test-review"
    script.write_text("#!/bin/sh\n")
    script.chmod(0o755)
    assert_cli_call(
        run_workgraph(project, "resume"),
        0,
        "review/test-review: pass\nreview: pass\nEND · spent Ns\n",
    )


def test_a_resume_after_a_sigkill_in_a_fan_out_starts_no_node_run_of_the_ended_branch(
    project: Path, home: Path, pid_files_to_kill: list[Path]
) -> None:
    """The command of `lint` sleeps after the branch of `smoke` has ended, and a SIGKILL ends the run."""
    sleep_until_killed = (
        "test -f killed && exit 0; "
        + build_journal_wait('"end".*"report#1"')
        + "; echo $$ > lint.part; mv lint.part lint.pid; sleep 60"
    )
    write_workflow(
        project,
        "branched_checks",
        {"nodes.lint.command": shlex.join(["sh", "-c", sleep_until_killed])},
    )
    lint_pid_file = project / "lint.pid"
    pid_files_to_kill.append(lint_pid_file)

    started_run = start_workgraph(project, "run", "branched_checks", "issue #9")
    poll_until(lint_pid_file.exists)
    # The branches of the first map node run start in no fixed order.
    running_branch_lines = order_rows_by_start(
        project,
        {"lint#1": "branch lint: running lint#1 Ns…\n", "smoke#1": "branch smoke: pass\n"},
    )
    assert_cli_call(
        run_workgraph(project, "status"),
        0,
        "running checks#1 Ns… · spent Ns\n" + "".join(running_branch_lines),
    )
    started_run.kill()
    assert_fan_out_call(
        finish_started_call(started_run, ""),
        -signal.SIGKILL,
        [(1, 3)],
        ["prepare: pass", "checks/smoke/report: pass", "checks/smoke: pass"],
    )
    assert_cli_call(
        run_workgraph(project, "status"),
        0,
        """\
interrupted at checks · spent Ns
branch lint: interrupted, resume starts lint
branch smoke: pass
spent time: N s
hard limit: N s
""",
    )
    (project / "killed").touch()
    assert_fan_out_call(
        run_workgraph(project, "resume"),
        0,
        [(0, 2)],
        ["checks/lint/typecheck: pass", "checks/lint: pass", "checks: pass", "END · spent Ns"],
    )
    assert_cli_call(run_workgraph(project, "status"), 0, "END · spent Ns\n")
    # The branches of the first map node run start and end in no fixed order.
    assert_fan_out_call(
        run_workgraph(project, "show-journal"),
        0,
        [(4, 9)],
        [
            '<time>  run: branched_checks "issue #9"',
            "<time>  prepare#1: started",
            "<time>  prepare#1: pass → checks  Ns",
            "<time>  checks#1: started",
            "<time>  checks/lint#1: started",
            "<time>  checks/smoke#1: pass → report  Ns",
            "<time>  checks/smoke#1: started",
            "<time>  checks/smoke/report#1: pass → END  Ns",
            "<time>  checks/smoke/report#1: started",
            "<time>  resumed",
            "<time>  checks#2: started  kept smoke=pass",
            "<time>  checks/lint#2: started",
            "<time>  checks/lint#2: pass → typecheck  Ns",
            "<time>  checks/lint/typecheck#1: started",
            "<time>  checks/lint/typecheck#1: pass → END  Ns",
            "<time>  checks#2: pass → END  Ns",
            "<time>  END · spent Ns",
        ],
    )
    # The graph draws the groups of the first map node run in the order of their first starts.
    first_row, second_row, third_row = draw_groups_by_start(
        project,
        {
            "lint#1": ["◇ lint#1"],
            "smoke#1": ["✓ smoke#1  Ns  pass", "✓ report#1  Ns  pass"],
        },
    )
    assert_cli_call(
        run_workgraph(project, "show-journal", "--graph"),
        0,
        f"""\
✓ prepare#1    Ns
│ pass
◇ checks#1    ────{first_row}
                  {second_row}
                  {third_row}
│ resumed
✓ checks#2     Ns ┬ ✓ smoke  kept from checks#1  pass
│ pass            └ ✓ lint#2  Ns  pass
│                   ✓ typecheck#1  Ns  pass
END

run: branched_checks "issue #9" · spent Ns · END
""",
    )
    run_record = f"{home}/.workgraph/run-records/default/<run id>"
    assert_cli_call(
        run_workgraph(project, "show-node", "checks"),
        0,
        f"""\
checks#2
started  <time>
ended    <time>  Ns
cost     $0.00  spent $0.00

── input ──
issue #9

Handoff from prepare:
printf prepared
exit 0 -> pass
{run_record}/prepare#1.stdout
{run_record}/prepare#1.stderr

stdout:
prepared

── stdout ──
(none: map node)

── stderr ──
(none: map node)

── outcome ──
pass → END
  smoke: pass  kept from checks#1
  lint: pass
    lint#2  pass → typecheck  Ns
    typecheck#1  pass → END  Ns

── handoff ──
lint: pass

smoke: pass

""",
    )


def test_a_resume_ends_the_map_node_run_after_the_workflow_file_dropped_the_only_cut_branch(
    project: Path, home: Path
) -> None:
    """The interrupt cuts `lint`, and the file that the resume reads has no branch of `lint`."""
    wait_for_interrupt = build_journal_wait('"end".*"report#1"') + "; touch lint-waits; sleep 60"
    write_workflow(
        project,
        "branched_checks",
        {"nodes.lint.command": shlex.join(["sh", "-c", wait_for_interrupt])},
    )

    started_run = start_workgraph(project, "run", "branched_checks", "issue #9")
    poll_until((project / "lint-waits").exists)
    started_run.send_signal(signal.SIGINT)
    assert_fan_out_call(
        finish_started_call(started_run, ""),
        130,
        [(1, 3)],
        [
            "prepare: pass",
            "checks/smoke/report: pass",
            "checks/smoke: pass",
            "interrupted at checks · spent Ns",
        ],
    )
    write_workflow(
        project,
        "branched_checks",
        {"nodes.checks.map": ["smoke"], "nodes.lint": None, "nodes.typecheck": None},
    )
    assert_cli_call(run_workgraph(project, "resume"), 0, "checks: pass\nEND · spent Ns\n")
    assert_cli_call(run_workgraph(project, "status"), 0, "END · spent Ns\n")
    # The branches of the first map node run start and end in no fixed order.
    assert_fan_out_call(
        run_workgraph(project, "show-journal"),
        0,
        [(4, 9)],
        [
            '<time>  run: branched_checks "issue #9"',
            "<time>  prepare#1: started",
            "<time>  prepare#1: pass → checks  Ns",
            "<time>  checks#1: started",
            "<time>  checks/lint#1: started",
            "<time>  checks/smoke#1: pass → report  Ns",
            "<time>  checks/smoke#1: started",
            "<time>  checks/smoke/report#1: pass → END  Ns",
            "<time>  checks/smoke/report#1: started",
            "<time>  interrupted at checks · spent Ns",
            "<time>  resumed",
            "<time>  checks#2: started  kept smoke=pass",
            "<time>  checks#2: pass → END  Ns",
            "<time>  END · spent Ns",
        ],
    )
    # The graph draws the groups of the first map node run in the order of their first starts.
    first_row, second_row, third_row = draw_groups_by_start(
        project,
        {
            "lint#1": ["◇ lint#1  Ns"],
            "smoke#1": ["✓ smoke#1  Ns  pass", "✓ report#1  Ns  pass"],
        },
    )
    assert_cli_call(
        run_workgraph(project, "show-journal", "--graph"),
        0,
        f"""\
✓ prepare#1  Ns
│ pass
◇ checks#1   Ns {first_row}
                {second_row}
                {third_row}
⚠ interrupted at checks
│ resumed
✓ checks#2   Ns ─ ✓ smoke  kept from checks#1  pass
│ pass
END

run: branched_checks "issue #9" · spent Ns · END
""",
    )
    run_record = f"{home}/.workgraph/run-records/default/<run id>"
    assert_cli_call(
        run_workgraph(project, "show-node", "checks"),
        0,
        f"""\
checks#2
started  <time>
ended    <time>  Ns
cost     $0.00  spent $0.00

── input ──
issue #9

Handoff from prepare:
printf prepared
exit 0 -> pass
{run_record}/prepare#1.stdout
{run_record}/prepare#1.stderr

stdout:
prepared

── stdout ──
(none: map node)

── stderr ──
(none: map node)

── outcome ──
pass → END
  smoke: pass  kept from checks#1

── handoff ──
smoke: pass

""",
    )


def test_a_run_ends_through_two_reviewers_and_two_script_nodes_that_take_shared_settings(
    project: Path, fake_claude: None
) -> None:
    """The reviewers and the script nodes take their settings from two tables of shared settings."""
    write_workflow(project, "shared_settings")
    write_script(
        project,
        "validate-review.py",
        """\
#!/bin/sh
for slot_file in "$WORKGRAPH_STORE"/*; do
    echo "${slot_file##*/}: $(cat "$slot_file")"
done
""",
    )
    queue_responses(
        project,
        build_outcome_response("done", "Design.", session="design-1"),
        build_outcome_response("done", "Reply.", session="implement-1"),
        build_outcome_response("pass", "Spec findings.", session="spec-review-1"),
        build_outcome_response("pass", "Test findings.", session="test-review-1"),
    )

    assert_cli_call(
        run_workgraph(project, "viz", "shared_settings", "--mermaid"),
        0,
        """\
flowchart TD
    design([design])
    design -->|done| implement
    implement -->|done| spec-review
    spec-review -->|pass| validate-spec-review
    spec-review -->|fail| END
    spec-review -->|stale| END
    validate-spec-review -->|pass| test-review
    validate-spec-review -->|fail| spec-review
    test-review -->|pass| validate-test-review
    test-review -->|fail| END
    test-review -->|stale| END
    validate-test-review -->|pass| END
    validate-test-review -->|fail| test-review
""",
    )
    assert_cli_call(
        run_workgraph(project, "run", "shared_settings", "issue #9"),
        0,
        """\
design: done
implement: done
spec-review: pass
validate-spec-review: pass
test-review: pass
validate-test-review: pass
END · spent Ns
""",
    )
    assert_cli_call(
        run_workgraph(project, "show-journal"),
        0,
        """\
<time>  run: shared_settings "issue #9"
<time>  design#1: started
<time>  design#1: done → implement  Ns  $0.00
<time>  implement#1: started
<time>  implement#1: done → spec-review  Ns  $0.00
<time>  spec-review#1: started
<time>  spec-review#1: pass → validate-spec-review  Ns  $0.00
<time>  validate-spec-review#1: started
<time>  validate-spec-review#1: pass → test-review  Ns
<time>  test-review#1: started
<time>  test-review#1: pass → validate-test-review  Ns  $0.00
<time>  validate-test-review#1: started
<time>  validate-test-review#1: pass → END  Ns
<time>  END · spent Ns
""",
    )
    for reviewer, findings, target in (
        ("spec-review", "Spec findings.", "test-review"),
        ("test-review", "Test findings.", "END"),
    ):
        assert_cli_call(
            run_workgraph(project, "show-node", f"validate-{reviewer}"),
            0,
            f"""\
validate-{reviewer}#1
started  <time>
ended    <time>  Ns
cost     $0.00  spent $0.00

── input ──
issue #9

Script:
{project}/.workgraph/scripts/validate-review.py

Store design:
Design.

Store {reviewer}:
{findings}

Handoff from {reviewer}:
{findings}

── stdout ──
design: Design.
{reviewer}: {findings}

── stderr ──
(empty)

── outcome ──
pass → {target}

── handoff ──
(none)

""",
        )
    _, _, spec_review_argv, test_review_argv = read_spawn_argv(project)
    review_arguments = [
        "--permission-mode",
        "dontAsk",
        "--allowedTools",
        "Bash, Read, Glob, Grep",
    ]
    assert find_flag_value(spec_review_argv, "--agent") == "spec-review"
    assert spec_review_argv[-4:] == review_arguments
    assert find_flag_value(test_review_argv, "--agent") == "test-review"
    assert test_review_argv[-4:] == review_arguments
    slot_blocks = "Store design:\nDesign.\n\nStore reply:\nReply."
    assert read_spawn_prompts(project)[2:] == [
        f"issue #9\n\n{slot_blocks}\n\nHandoff from implement:\nReply.",
        f"issue #9\n\n{slot_blocks}\n\nHandoff from spec-review:\nSpec findings.",
    ]
    state = read_project_state()
    assert state["store"] == {
        "design": "Design.",
        "reply": "Reply.",
        "spec-review": "Spec findings.",
        "test-review": "Test findings.",
    }
    assert state["sessions"] == {
        "design": "design-1",
        "implement": "implement-1",
        "spec-review": "spec-review-1",
        "test-review": "test-review-1",
    }
    assert state["visits"] == {
        "design": 1,
        "implement": 1,
        "spec-review": 1,
        "validate-spec-review": 1,
        "test-review": 1,
        "validate-test-review": 1,
    }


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


def test_run_exits_130_under_repeated_sigint_and_a_resume_ends_the_run(project: Path) -> None:
    """#767: SIGINT every 1 ms until the exit interrupts `wait#1`, and the resume reaches `END`."""
    write_workflow(project, "interruptible")

    started_run = start_workgraph(project, "run", "interruptible", "issue #9")
    poll_until((project / "wait-started").exists)
    while started_run.poll() is None:
        started_run.send_signal(signal.SIGINT)
        time.sleep(0.001)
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


def test_a_resume_refuses_a_workflow_file_without_the_stopped_node_and_enters_the_node_after_its_restore(
    project: Path,
) -> None:
    """`status` and `resume` refuse a file that lacks `wait`, and accept it once it declares `wait`."""
    write_workflow(project, "interruptible")

    started_run = start_workgraph(project, "run", "interruptible", "issue #9")
    poll_until((project / "wait-started").exists)
    started_run.send_signal(signal.SIGINT)
    assert_cli_call(finish_started_call(started_run, ""), 130, "interrupted at wait · spent Ns\n")
    interrupted_bytes = read_run_state_and_run_records_bytes(project)

    write_workflow(project, "minimal", {"start": "wait"}, workflow_name="interruptible")
    invalid_file_line = "interruptible: start node 'wait' does not exist\n"
    assert_cli_call(run_workgraph(project, "status"), 1, "", invalid_file_line)
    assert_cli_call(run_workgraph(project, "resume"), 1, "", invalid_file_line)

    write_workflow(project, "minimal", workflow_name="interruptible")
    refusal_line = (
        "interruptible: the workflow declares no node 'wait', which the stopped run needs;"
        " restore the node in the workflow file\n"
    )
    for arguments in (
        ["status"],
        ["resume"],
        ["resume", "--interactive"],
        ["resume", "--interactive", "--print-command"],
    ):
        assert_cli_call(run_workgraph(project, *arguments), 1, "", refusal_line)
    assert read_run_state_and_run_records_bytes(project) == interrupted_bytes
    assert_cli_call(
        run_workgraph(project, "show-journal"),
        0,
        """\
<time>  run: interruptible "issue #9"
<time>  wait#1: started
<time>  interrupted at wait · spent Ns
""",
    )

    write_workflow(project, "interruptible")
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
            "<time>  checks/slow#1: pass → END  Ns",
            "<time>  checks/slow#1: started",
            "<time>  checks/slower#1: pass → END  Ns",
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
pass → END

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


def test_run_in_podman_removes_the_container_when_a_second_sigint_reaches_its_process_group_during_podman_rm(  # noqa: E501
    project: Path,
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    remove_project_containers: None,
) -> None:
    """#767: A second SIGINT to the process group of workgraph during `podman rm` leaves no container."""
    write_user_configuration(home, "podman")
    write_workflow(project, "command_with_access", {"nodes.check.command": "sleep 60"})
    install_podman_that_interrupts_the_process_group_of_its_parent(tmp_path, monkeypatch, "rm")

    started_run = start_workgraph(
        project, "run", "command_with_access", "issue #9", start_new_session=True
    )
    poll_until(lambda: any(map(is_container_running, list_run_containers(project))))
    os.killpg(started_run.pid, signal.SIGINT)
    assert_cli_call(finish_started_call(started_run, ""), 130, "interrupted at check · spent Ns\n")
    assert_cli_call(
        run_workgraph(project, "status"),
        0,
        """\
interrupted at check · spent Ns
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
decisions: accept, reject (--feedback)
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
<time>  slow#1: failure: node 'slow': budget.time_hard of 2.5 s reached  Ns
<time>  slow: budget.time_hard → wait
<time>  wait#1: started
<time>  wait#1: pass → slow  Ns  budget.time_hard=3602.5
<time>  slow#2: started
<time>  slow#2: pass → END  Ns
<time>  END · spent Ns
""",
    )


def test_a_node_run_with_read_only_paths_cannot_shadow_the_workflow_file_of_the_home_level_and_a_later_node_run_reads_what_it_wrote(  # noqa: E501
    project: Path, home: Path, remove_project_containers: None
) -> None:
    """A read-only `.workgraph` keeps `probe` from writing the target level, and `write` writes the tree."""
    init_repository(project)
    write_user_configuration(
        home,
        "podman",
        {
            "mounts": {
                "guarded": {"source": "@tree", "mode": "rw", "readonly": [".workgraph"]},
                "tree-ro": {"source": "@tree", "mode": "ro"},
            }
        },
    )
    write_workflow(home, "guarded_probe", workflow_name="guarded-probe")

    assert_cli_call(
        run_workgraph(project, "run", "guarded-probe", "issue #9"),
        0,
        """\
probe: fail
write: pass
read: pass
END · spent Ns
""",
    )
    assert not (project / ".workgraph" / "workflows" / "guarded-probe.toml").exists()
    assert (project / "probe.txt").read_text() == "written\n"
    assert (project / "probe.txt").stat().st_uid == os.getuid()
    assert_cli_call(
        run_workgraph(project, "list-workflows"),
        0,
        f"guarded-probe  home  {home}/.workgraph/workflows/guarded-probe.toml\n",
    )
    run_record = f"{home}/.workgraph/run-records/default/<run id>"
    assert_cli_call(
        run_workgraph(project, "show-node", "read"),
        0,
        f"""\
read#1
started  <time>
ended    <time>  Ns
cost     $0.00  spent $0.00

── input ──
issue #9

Handoff from probe:
sh -c 'mkdir -p .workgraph/workflows && cp /dev/null .workgraph/workflows/guarded-probe.toml'
exit 1 -> fail
{run_record}/probe#1.stdout
{run_record}/probe#1.stderr

stderr:
mkdir: cannot create directory '.workgraph/workflows': Read-only file system

── stdout ──
written

── stderr ──
(empty)

── outcome ──
pass → END

── handoff ──
(none)

""",
    )


def read_tree_workgraph_bytes(
    project: Path,
) -> tuple[bytes, dict[str, bytes | None], dict[str, bytes | None]]:
    """Read config.toml and the entries of workflows and agents of the target level."""
    workgraph_directory = project / ".workgraph"
    return (
        (workgraph_directory / "config.toml").read_bytes(),
        read_directory_bytes(workgraph_directory / "workflows"),
        read_directory_bytes(workgraph_directory / "agents"),
    )


def test_a_run_writes_workgraph_files_in_a_read_only_run_working_tree_and_reads_a_sibling_directory(
    project: Path, home: Path, tmp_path: Path, remove_project_containers: None
) -> None:
    """`write` and `tamper` write only in `.workgraph`, and `compare` reads the parent directory."""
    init_repository(project)
    write_user_configuration(
        project,
        "podman",
        {
            "mounts": {
                "tree-ro": {"source": "@tree", "mode": "ro"},
                "tree-rw": {"source": "@tree", "mode": "rw"},
                "tree-workgraph-rw": {
                    "source": "@tree/.workgraph",
                    "mode": "rw",
                    "readonly": ["workflows", "agents", "config.toml"],
                },
                "worktrees-ro": {"source": "@tree/..", "mode": "ro"},
            }
        },
    )
    write_workflow(project, "tree_paths")
    write_agent(project, "planner", PLANNER_DEFINITION)
    (tmp_path / "sibling").mkdir()
    (tmp_path / "sibling" / "kept.txt").write_text("kept")
    bytes_before_the_run = read_tree_workgraph_bytes(project)

    assert_cli_call(
        run_workgraph(project, "run", "tree_paths", "issue #9"),
        0,
        """\
write: pass
tamper: fail
compare: pass
END · spent Ns
""",
    )
    run_record = f"{home}/.workgraph/run-records/default/<run id>"
    assert_cli_call(
        run_workgraph(project, "show-node", "write"),
        0,
        f"""\
write#1
started  <time>
ended    <time>  Ns
cost     $0.00  spent $0.00

── input ──
issue #9

── stdout ──
(empty)

── stderr ──
touch: cannot touch 'probe': Read-only file system

── outcome ──
pass → tamper

── handoff ──
sh -c 'touch .workgraph/probe && : >> .workgraph/run.lock && ! touch probe'
exit 0 -> pass
{run_record}/write#1.stdout
{run_record}/write#1.stderr

stderr:
touch: cannot touch 'probe': Read-only file system

""",
    )
    assert read_tree_workgraph_bytes(project) == bytes_before_the_run
    assert (find_run_record(project) / "compare#1.stdout").read_text() == "kept"
    assert (project / ".workgraph" / "probe").is_file()
    assert (project / ".workgraph" / "probe").stat().st_uid == os.getuid()
    assert (project / "compared").exists()
    assert not (project / "probe").exists()
    assert not (tmp_path / "sibling" / "probe").exists()


def test_a_check_sends_a_review_back_in_its_branch_and_the_views_show_each_node_run(
    project: Path, fake_claude: None
) -> None:
    check_once = shlex.join(
        ["sh", "-c", "echo checking; test -f checked || { touch checked; exit 1; }"]
    )
    write_workflow(project, "branched_review", {"nodes.validate-spec-review.command": check_once})
    # The first review waits for the other branch, so one order of the later events is possible.
    wait_for_test_review = "RUN" + build_journal_wait('"end".*"test-review#1"')
    first_review = build_outcome_response("pass", "First review.", session="spec-session")
    queue_agent_responses(
        project,
        "spec-review",
        f"{wait_for_test_review}\t{first_review}",
        build_outcome_response("pass", "Second review.", session="spec-session"),
    )
    queue_agent_responses(project, "test-review", build_outcome_response("pass", "Tests fine."))

    assert_cli_call(
        run_workgraph(project, "viz", "branched_review", "--mermaid"),
        0,
        """\
flowchart TD
    review([review])
    review --> spec-review
    review --> test-review
    review -->|stale| END
    review -->|broken| END
    review -->|pass| END
    review -->|fail| END
    spec-review -->|pass| validate-spec-review
    spec-review -->|fail| END
    spec-review -->|stale| END
    validate-spec-review -->|pass| END
    validate-spec-review -->|fail| spec-review
""",
    )
    assert_cli_call(
        run_workgraph(project, "run", "branched_review", "issue #9"),
        0,
        """\
review/test-review: pass
review/spec-review: pass
review/spec-review/validate-spec-review: fail
review/spec-review: pass
review/spec-review/validate-spec-review: pass
review: pass
END · spent Ns
""",
    )
    # The first two lines of the branches and the end of test-review have no fixed order.
    assert_fan_out_call(
        run_workgraph(project, "show-journal"),
        0,
        [(2, 5)],
        [
            '<time>  run: branched_review "issue #9"',
            "<time>  review#1: started",
            "<time>  review/spec-review#1: started",
            "<time>  review/test-review#1: pass → END  Ns  $0.00",
            "<time>  review/test-review#1: started",
            "<time>  review/spec-review#1: pass → validate-spec-review  Ns  $0.00",
            "<time>  review/spec-review/validate-spec-review#1: started",
            "<time>  review/spec-review/validate-spec-review#1: fail → spec-review  Ns",
            "<time>  review/spec-review#2: started  resumed spec-review#1",
            "<time>  review/spec-review#2: pass → validate-spec-review  Ns  $0.00",
            "<time>  review/spec-review/validate-spec-review#2: started",
            "<time>  review/spec-review/validate-spec-review#2: pass → END  Ns",
            "<time>  review#1: pass → END  Ns",
            "<time>  END · spent Ns",
        ],
    )
    assert_cli_call(
        run_workgraph(project, "show-node", "validate-spec-review"),
        0,
        """\
review/spec-review/validate-spec-review#2
started  <time>
ended    <time>  Ns
cost     $0.00

── input ──
issue #9

Handoff from spec-review:
Second review.

── stdout ──
checking

── stderr ──
(empty)

── outcome ──
pass → END

── handoff ──
(none)

""",
    )
    group_lines = list_groups_by_start(
        project,
        {
            "spec-review#1": [
                "  spec-review: pass",
                "    spec-review#1  pass → validate-spec-review  Ns",
                "    validate-spec-review#1  fail → spec-review  Ns",
                "    spec-review#2  pass → validate-spec-review  Ns",
                "    validate-spec-review#2  pass → END  Ns",
            ],
            "test-review#1": [
                "  test-review: pass",
                "    test-review#1  pass → END  Ns",
            ],
        },
    )
    joined_group_lines = "\n".join(group_lines)
    assert_cli_call(
        run_workgraph(project, "show-node", "review"),
        0,
        f"""\
review#1
started  <time>
ended    <time>  Ns
cost     $0.00  spent $0.00

── input ──
issue #9

── stdout ──
(none: map node)

── stderr ──
(none: map node)

── outcome ──
pass → END
{joined_group_lines}

── handoff ──
spec-review: pass
Second review.

test-review: pass
Tests fine.

""",
    )
    assert_fan_out_call(
        run_workgraph(project, "show-journal", "--with-nodes"),
        0,
        [(2, 5)],
        [
            '[workgraph#] <time>  run: branched_review "issue #9"',
            "[workgraph#] <time>  review#1: started",
            "[workgraph#] <time>  review/spec-review#1: started",
            "[workgraph#] <time>  review/test-review#1: pass → END  Ns  $0.00",
            "[workgraph#] <time>  review/test-review#1: started",
            "[workgraph#] <time>  review/spec-review#1: pass → validate-spec-review  Ns  $0.00",
            "[workgraph#] <time>  review/spec-review/validate-spec-review#1: started",
            "[review/spec-review/validate-spec-review#1] checking",
            "[workgraph#] <time>  review/spec-review/validate-spec-review#1: fail → spec-review  Ns",
            "[workgraph#] <time>  review/spec-review#2: started  resumed spec-review#1",
            "[workgraph#] <time>  review/spec-review#2: pass → validate-spec-review  Ns  $0.00",
            "[workgraph#] <time>  review/spec-review/validate-spec-review#2: started",
            "[review/spec-review/validate-spec-review#2] checking",
            "[workgraph#] <time>  review/spec-review/validate-spec-review#2: pass → END  Ns",
            "[workgraph#] <time>  review#1: pass → END  Ns",
            "[workgraph#] <time>  END · spent Ns",
        ],
    )


def test_a_visit_budget_transition_ends_the_loop_of_a_branch_and_the_views_show_it(
    project: Path, home: Path, fake_claude: None
) -> None:
    """The third failure of the check takes its budget transition, and `review` gives `fail`."""
    write_workflow(project, "budgeted_review", {"nodes.review.transitions.fail": "END"})
    queue_budgeted_review_responses(
        project, [build_outcome_response("pass")] * 3, [build_outcome_response("pass")]
    )

    assert_fan_out_call(
        run_workgraph(project, "run", "budgeted_review", "issue #9"),
        0,
        [(1, 8)],
        [
            "implement: done",
            "review/spec-review/validate-spec-review: fail",
            "review/spec-review/validate-spec-review: fail",
            "review/spec-review/validate-spec-review: fail",
            "review/spec-review: pass",
            "review/spec-review: pass",
            "review/spec-review: pass",
            "review/test-review: pass",
            "review: fail",
            "END · spent Ns · $28.00",
        ],
    )
    assert_cli_call(run_workgraph(project, "status"), 0, "END · spent Ns · $28.00\n")
    check_name = "review/spec-review/validate-spec-review"
    assert_fan_out_call(
        run_workgraph(project, "show-journal"),
        0,
        [(4, 19)],
        [
            '<time>  run: budgeted_review "issue #9"',
            "<time>  implement#1: started",
            "<time>  implement#1: done → review  Ns  $28.00",
            "<time>  review#1: started",
            "<time>  review/spec-review#1: pass → validate-spec-review  Ns  $0.00",
            "<time>  review/spec-review#1: started",
            "<time>  review/spec-review#2: pass → validate-spec-review  Ns  $0.00",
            "<time>  review/spec-review#2: started",
            "<time>  review/spec-review#3: pass → validate-spec-review  Ns  $0.00",
            "<time>  review/spec-review#3: started",
            f"<time>  {check_name}#1: fail → spec-review  Ns",
            f"<time>  {check_name}#1: started",
            f"<time>  {check_name}#2: fail → spec-review  Ns",
            f"<time>  {check_name}#2: started",
            f"<time>  {check_name}#3: fail → spec-review  Ns",
            f"<time>  {check_name}#3: started",
            f"<time>  {check_name}: validate-spec-review.budget.visits → END",
            "<time>  review/test-review#1: pass → END  Ns  $0.00",
            "<time>  review/test-review#1: started",
            "<time>  review#1: fail → END  Ns",
            "<time>  END · spent Ns · $28.00",
        ],
    )
    fanned_out_rows = draw_groups_by_start(
        project,
        {
            "spec-review#1": [
                "· spec-review#1  Ns  $0.00  pass",
                "✗ validate-spec-review#1  Ns  fail",
                "· spec-review#2  Ns  $0.00  pass",
                "✗ validate-spec-review#2  Ns  fail",
                "· spec-review#3  Ns  $0.00  pass",
                "✗ validate-spec-review#3  Ns  fail",
                "┆ validate-spec-review → validate-spec-review.budget.visits",
            ],
            "test-review#1": ["· test-review#1  Ns  $0.00  pass"],
        },
    )
    assert_cli_call(
        run_workgraph(project, "show-journal", "--graph"),
        0,
        f"""\
· implement#1             Ns  $28.00
│ done
✗ review#1                Ns ────────{fanned_out_rows[0]}
│ fail                               {fanned_out_rows[1]}
│                                    {fanned_out_rows[2]}
│                                    {fanned_out_rows[3]}
│                                    {fanned_out_rows[4]}
│                                    {fanned_out_rows[5]}
│                                    {fanned_out_rows[6]}
│                                    {fanned_out_rows[7]}
END

run: budgeted_review "issue #9" · spent Ns · $28.00 · END
""",
    )
    group_lines = list_groups_by_start(
        project,
        {
            "spec-review#1": [
                "  spec-review: fail",
                "    spec-review#1  pass → validate-spec-review  Ns",
                "    validate-spec-review#1  fail → spec-review  Ns",
                "    spec-review#2  pass → validate-spec-review  Ns",
                "    validate-spec-review#2  fail → spec-review  Ns",
                "    spec-review#3  pass → validate-spec-review  Ns",
                "    validate-spec-review#3  fail → spec-review  Ns",
            ],
            "test-review#1": [
                "  test-review: pass",
                "    test-review#1  pass → END  Ns",
            ],
        },
    )
    run_record = f"{home}/.workgraph/run-records/default/<run id>"
    joined_group_lines = "\n".join(group_lines)
    assert_cli_call(
        run_workgraph(project, "show-node", "review"),
        0,
        f"""\
review#1
started  <time>
ended    <time>  Ns
cost     $0.00  spent $28.00

── input ──
issue #9

── stdout ──
(none: map node)

── stderr ──
(none: map node)

── outcome ──
fail → END
{joined_group_lines}

── handoff ──
spec-review: fail
false
exit 1 -> fail
{run_record}/validate-spec-review#3.stdout
{run_record}/validate-spec-review#3.stderr

test-review: pass

""",
    )


def test_a_visit_budget_stops_a_branch_and_a_resume_with_an_add_keeps_the_result_of_the_other_branch(
    project: Path, fake_claude: None
) -> None:
    """The check reaches its visit budget, and the resume starts only the branch of the check."""
    write_workflow(
        project,
        "budgeted_review",
        {
            "nodes.validate-spec-review.budget.transitions": None,
            "nodes.validate-spec-review.command": "test -f fixed",
        },
    )
    queue_budgeted_review_responses(
        project, [build_outcome_response("pass")] * 4, [build_outcome_response("pass")]
    )
    stop_message = "node 'validate-spec-review': validate-spec-review.budget.visits of 3 reached"

    assert_fan_out_call(
        run_workgraph(project, "run", "budgeted_review", "issue #9"),
        5,
        [(1, 8)],
        [
            "implement: done",
            "review/spec-review/validate-spec-review: fail",
            "review/spec-review/validate-spec-review: fail",
            "review/spec-review/validate-spec-review: fail",
            "review/spec-review: pass",
            "review/spec-review: pass",
            "review/spec-review: pass",
            "review/test-review: pass",
            "review: failure",
            "review: budget",
            "budget at review · spent Ns · $28.00",
        ],
        f"{stop_message}\n",
    )
    assert_cli_call(
        run_workgraph(project, "status"),
        0,
        f"""\
budget at review · spent Ns · $28.00
{stop_message}
branch spec-review: stopped by validate-spec-review.budget.visits, resume starts spec-review
branch test-review: pass
spent time: N s
spent cost: 28.00 USD
cost limit: 30 USD
visit budget validate-spec-review: 3 of 3
""",
    )
    check_name = "review/spec-review/validate-spec-review"
    assert_fan_out_call(
        run_workgraph(project, "show-journal"),
        0,
        [(4, 19)],
        [
            '<time>  run: budgeted_review "issue #9"',
            "<time>  implement#1: started",
            "<time>  implement#1: done → review  Ns  $28.00",
            "<time>  review#1: started",
            "<time>  review/spec-review#1: pass → validate-spec-review  Ns  $0.00",
            "<time>  review/spec-review#1: started",
            "<time>  review/spec-review#2: pass → validate-spec-review  Ns  $0.00",
            "<time>  review/spec-review#2: started",
            "<time>  review/spec-review#3: pass → validate-spec-review  Ns  $0.00",
            "<time>  review/spec-review#3: started",
            f"<time>  {check_name}#1: fail → spec-review  Ns",
            f"<time>  {check_name}#1: started",
            f"<time>  {check_name}#2: fail → spec-review  Ns",
            f"<time>  {check_name}#2: started",
            f"<time>  {check_name}#3: fail → spec-review  Ns",
            f"<time>  {check_name}#3: started",
            f"<time>  {check_name}: validate-spec-review.budget.visits reached,"
            " spec-review not started",
            "<time>  review/test-review#1: pass → END  Ns  $0.00",
            "<time>  review/test-review#1: started",
            f"<time>  review#1: failure: {stop_message}  Ns",
            "<time>  budget at review · spent Ns · $28.00",
        ],
    )
    fanned_out_rows = draw_groups_by_start(
        project,
        {
            "spec-review#1": [
                "· spec-review#1  Ns  $0.00  pass",
                "✗ validate-spec-review#1  Ns  fail",
                "· spec-review#2  Ns  $0.00  pass",
                "✗ validate-spec-review#2  Ns  fail",
                "· spec-review#3  Ns  $0.00  pass",
                "✗ validate-spec-review#3  Ns  fail",
                "┆ validate-spec-review → validate-spec-review.budget.visits"
                "  spec-review not started",
            ],
            "test-review#1": ["· test-review#1  Ns  $0.00  pass"],
        },
    )
    assert_cli_call(
        run_workgraph(project, "show-journal", "--graph"),
        0,
        f"""\
· implement#1             Ns  $28.00
│ done
✗ review#1                Ns ────────{fanned_out_rows[0]}
│                                    {fanned_out_rows[1]}
│                                    {fanned_out_rows[2]}
│                                    {fanned_out_rows[3]}
│                                    {fanned_out_rows[4]}
│                                    {fanned_out_rows[5]}
│                                    {fanned_out_rows[6]}
│                                    {fanned_out_rows[7]}
⚠ budget at review

run: budgeted_review "issue #9" · spent Ns · $28.00 · budget at review
""",
    )
    group_lines = list_groups_by_start(
        project,
        {
            "spec-review#1": [
                "  spec-review: validate-spec-review.budget.visits reached, spec-review not started",
                "    spec-review#1  pass → validate-spec-review  Ns",
                "    validate-spec-review#1  fail → spec-review  Ns",
                "    spec-review#2  pass → validate-spec-review  Ns",
                "    validate-spec-review#2  fail → spec-review  Ns",
                "    spec-review#3  pass → validate-spec-review  Ns",
                "    validate-spec-review#3  fail → spec-review  Ns",
            ],
            "test-review#1": [
                "  test-review: pass",
                "    test-review#1  pass → END  Ns",
            ],
        },
    )
    joined_group_lines = "\n".join(group_lines)
    assert_cli_call(
        run_workgraph(project, "show-node", "review"),
        0,
        f"""\
review#1
started  <time>
ended    <time>  Ns
cost     $0.00  spent $28.00

── input ──
issue #9

── stdout ──
(none: map node)

── stderr ──
(none: map node)

── outcome ──
failure: {stop_message}
{joined_group_lines}

── handoff ──
(none)

""",
    )
    (project / "fixed").touch()
    assert_cli_call(
        run_workgraph(project, "resume", "--add", "validate-spec-review.budget.visits=2"),
        0,
        """\
review/spec-review: pass
review/spec-review/validate-spec-review: pass
review: pass
summary: pass
END · spent Ns · $28.00
""",
    )


def test_a_cost_limit_stops_a_branch_before_its_check_and_a_resume_with_an_add_starts_only_the_check(
    project: Path, fake_claude: None
) -> None:
    """The cost of `spec-review` reaches the cost limit, so the branch does not start its check."""
    write_workflow(project, "budgeted_review", {"nodes.validate-spec-review.command": "true"})
    queue_budgeted_review_responses(
        project,
        [build_outcome_response("pass", "Reviewed.", cost=3)],
        [build_outcome_response("pass")],
    )
    stop_message = "node 'review': budget.cost of 30 USD reached"

    assert_fan_out_call(
        run_workgraph(project, "run", "budgeted_review", "issue #9"),
        5,
        [(1, 3)],
        [
            "implement: done",
            "review/spec-review: pass",
            "review/test-review: pass",
            "review: failure",
            "review: budget",
            "budget at review · spent Ns · $31.00",
        ],
        f"{stop_message}\n",
    )
    assert_cli_call(
        run_workgraph(project, "status"),
        0,
        f"""\
budget at review · spent Ns · $31.00
{stop_message}
branch spec-review: stopped by budget.cost, resume starts validate-spec-review
branch test-review: pass
spent time: N s
spent cost: 31.00 USD
cost limit: 30 USD
visit budget validate-spec-review: 0 of 3
""",
    )
    assert_fan_out_call(
        run_workgraph(project, "show-journal"),
        0,
        [(4, 9)],
        [
            '<time>  run: budgeted_review "issue #9"',
            "<time>  implement#1: started",
            "<time>  implement#1: done → review  Ns  $28.00",
            "<time>  review#1: started",
            "<time>  review/spec-review#1: pass → validate-spec-review  Ns  $3.00",
            "<time>  review/spec-review#1: started",
            "<time>  review/spec-review: budget.cost reached, validate-spec-review not started",
            "<time>  review/test-review#1: pass → END  Ns  $0.00",
            "<time>  review/test-review#1: started",
            f"<time>  review#1: failure: {stop_message}  Ns",
            "<time>  budget at review · spent Ns · $31.00",
        ],
    )
    fanned_out_rows = draw_groups_by_start(
        project,
        {
            "spec-review#1": [
                "· spec-review#1  Ns  $3.00  pass",
                "┆ spec-review → budget.cost  validate-spec-review not started",
            ],
            "test-review#1": ["· test-review#1  Ns  $0.00  pass"],
        },
    )
    assert_cli_call(
        run_workgraph(project, "show-journal", "--graph"),
        0,
        f"""\
· implement#1             Ns  $28.00
│ done
✗ review#1                Ns ────────{fanned_out_rows[0]}
│                                    {fanned_out_rows[1]}
│                                    {fanned_out_rows[2]}
⚠ budget at review

run: budgeted_review "issue #9" · spent Ns · $31.00 · budget at review
""",
    )
    group_lines = list_groups_by_start(
        project,
        {
            "spec-review#1": [
                "  spec-review: budget.cost reached, validate-spec-review not started",
                "    spec-review#1  pass → validate-spec-review  Ns",
            ],
            "test-review#1": [
                "  test-review: pass",
                "    test-review#1  pass → END  Ns",
            ],
        },
    )
    joined_group_lines = "\n".join(group_lines)
    assert_cli_call(
        run_workgraph(project, "show-node", "review"),
        0,
        f"""\
review#1
started  <time>
ended    <time>  Ns
cost     $3.00  spent $31.00

── input ──
issue #9

── stdout ──
(none: map node)

── stderr ──
(none: map node)

── outcome ──
failure: {stop_message}
{joined_group_lines}

── handoff ──
(none)

""",
    )
    assert_cli_call(
        run_workgraph(project, "resume", "--add", "budget.cost=10"),
        0,
        """\
review/spec-review/validate-spec-review: pass
review: pass
summary: pass
END · spent Ns · $31.00
""",
    )
    check_start = next(
        event
        for event in read_project_journal(project)
        if event["event"] == "start" and event["node"] == "validate-spec-review#1"
    )
    assert check_start["handoff"] == {"source": "spec-review", "text": "Reviewed."}


def test_two_branches_stop_at_their_visit_budgets_and_a_resume_needs_a_raise_of_each_one(
    project: Path, fake_claude: None
) -> None:
    """Both branches reach a visit budget, and only a raise of both visit budgets lets them go on."""
    write_workflow(
        project,
        "budgeted_review",
        {
            "nodes.validate-spec-review.budget.transitions": None,
            "nodes.validate-spec-review.command": "test -f fixed",
            "nodes.test-review": {
                "agent": "test-review",
                "outcomes": ["pass", "fail"],
                "transitions": {"pass": "END", "fail": "test-review"},
                "budget": {"visits": 2},
            },
        },
    )
    queue_budgeted_review_responses(
        project,
        [build_outcome_response("pass")] * 4,
        [
            build_response_after_the_budget_event(
                "validate-spec-review", build_outcome_response("fail")
            ),
            build_outcome_response("fail"),
            build_outcome_response("pass"),
        ],
    )
    check_line = "node 'validate-spec-review': validate-spec-review.budget.visits of 3 reached"
    test_review_line = "node 'test-review': test-review.budget.visits of 2 reached"

    assert_fan_out_call(
        run_workgraph(project, "run", "budgeted_review", "issue #9"),
        5,
        [(1, 9)],
        [
            "implement: done",
            "review/spec-review/validate-spec-review: fail",
            "review/spec-review/validate-spec-review: fail",
            "review/spec-review/validate-spec-review: fail",
            "review/spec-review: pass",
            "review/spec-review: pass",
            "review/spec-review: pass",
            "review/test-review: fail",
            "review/test-review: fail",
            "review: failure",
            "review: budget",
            "budget at review · spent Ns · $28.00",
        ],
        f"{check_line}\n{test_review_line}\n",
    )
    assert_cli_call(
        run_workgraph(project, "status"),
        0,
        f"""\
budget at review · spent Ns · $28.00
{check_line}
{test_review_line}
branch spec-review: stopped by validate-spec-review.budget.visits, resume starts spec-review
branch test-review: stopped by test-review.budget.visits, resume starts test-review
spent time: N s
spent cost: 28.00 USD
cost limit: 30 USD
visit budget validate-spec-review: 3 of 3
visit budget test-review: 2 of 2
""",
    )
    check_name = "review/spec-review/validate-spec-review"
    assert_fan_out_call(
        run_workgraph(project, "show-journal"),
        0,
        [(4, 22)],
        [
            '<time>  run: budgeted_review "issue #9"',
            "<time>  implement#1: started",
            "<time>  implement#1: done → review  Ns  $28.00",
            "<time>  review#1: started",
            "<time>  review/spec-review#1: pass → validate-spec-review  Ns  $0.00",
            "<time>  review/spec-review#1: started",
            "<time>  review/spec-review#2: pass → validate-spec-review  Ns  $0.00",
            "<time>  review/spec-review#2: started",
            "<time>  review/spec-review#3: pass → validate-spec-review  Ns  $0.00",
            "<time>  review/spec-review#3: started",
            f"<time>  {check_name}#1: fail → spec-review  Ns",
            f"<time>  {check_name}#1: started",
            f"<time>  {check_name}#2: fail → spec-review  Ns",
            f"<time>  {check_name}#2: started",
            f"<time>  {check_name}#3: fail → spec-review  Ns",
            f"<time>  {check_name}#3: started",
            f"<time>  {check_name}: validate-spec-review.budget.visits reached,"
            " spec-review not started",
            "<time>  review/test-review#1: fail → test-review  Ns  $0.00",
            "<time>  review/test-review#1: started",
            "<time>  review/test-review#2: fail → test-review  Ns  $0.00",
            "<time>  review/test-review#2: started",
            "<time>  review/test-review: test-review.budget.visits reached,"
            " test-review not started",
            f"<time>  review#1: failure: {check_line}; {test_review_line}  Ns",
            "<time>  budget at review · spent Ns · $28.00",
        ],
    )
    fanned_out_rows = draw_groups_by_start(
        project,
        {
            "spec-review#1": [
                "· spec-review#1  Ns  $0.00  pass",
                "✗ validate-spec-review#1  Ns  fail",
                "· spec-review#2  Ns  $0.00  pass",
                "✗ validate-spec-review#2  Ns  fail",
                "· spec-review#3  Ns  $0.00  pass",
                "✗ validate-spec-review#3  Ns  fail",
                "┆ validate-spec-review → validate-spec-review.budget.visits"
                "  spec-review not started",
            ],
            "test-review#1": [
                "· test-review#1  Ns  $0.00  fail",
                "· test-review#2  Ns  $0.00  fail",
                "┆ test-review → test-review.budget.visits  test-review not started",
            ],
        },
    )
    assert_cli_call(
        run_workgraph(project, "show-journal", "--graph"),
        0,
        f"""\
· implement#1             Ns  $28.00
│ done
✗ review#1                Ns ────────{fanned_out_rows[0]}
│                                    {fanned_out_rows[1]}
│                                    {fanned_out_rows[2]}
│                                    {fanned_out_rows[3]}
│                                    {fanned_out_rows[4]}
│                                    {fanned_out_rows[5]}
│                                    {fanned_out_rows[6]}
│                                    {fanned_out_rows[7]}
│                                    {fanned_out_rows[8]}
│                                    {fanned_out_rows[9]}
⚠ budget at review

run: budgeted_review "issue #9" · spent Ns · $28.00 · budget at review
""",
    )
    group_lines = list_groups_by_start(
        project,
        {
            "spec-review#1": [
                "  spec-review: validate-spec-review.budget.visits reached, spec-review not started",
                "    spec-review#1  pass → validate-spec-review  Ns",
                "    validate-spec-review#1  fail → spec-review  Ns",
                "    spec-review#2  pass → validate-spec-review  Ns",
                "    validate-spec-review#2  fail → spec-review  Ns",
                "    spec-review#3  pass → validate-spec-review  Ns",
                "    validate-spec-review#3  fail → spec-review  Ns",
            ],
            "test-review#1": [
                "  test-review: test-review.budget.visits reached, test-review not started",
                "    test-review#1  fail → test-review  Ns",
                "    test-review#2  fail → test-review  Ns",
            ],
        },
    )
    joined_group_lines = "\n".join(group_lines)
    assert_cli_call(
        run_workgraph(project, "show-node", "review"),
        0,
        f"""\
review#1
started  <time>
ended    <time>  Ns
cost     $0.00  spent $28.00

── input ──
issue #9

── stdout ──
(none: map node)

── stderr ──
(none: map node)

── outcome ──
failure: {check_line}; {test_review_line}
{joined_group_lines}

── handoff ──
(none)

""",
    )
    check_refusal = (
        "the visit count of node 'validate-spec-review' is at or past its visit budget of 3;"
        " pass --add validate-spec-review.budget.visits=<count>"
        " or --set validate-spec-review.visits=<count> to resume\n"
    )
    test_review_refusal = (
        "the visit count of node 'test-review' is at or past its visit budget of 2;"
        " pass --add test-review.budget.visits=<count>"
        " or --set test-review.visits=<count> to resume\n"
    )
    entries_before = read_run_state_and_run_records_bytes(project)
    assert_cli_call(run_workgraph(project, "resume"), 1, "", check_refusal + test_review_refusal)
    check_raise = ("--add", "validate-spec-review.budget.visits=2")
    assert_cli_call(run_workgraph(project, "resume", *check_raise), 1, "", test_review_refusal)
    assert read_run_state_and_run_records_bytes(project) == entries_before
    (project / "fixed").touch()
    assert_fan_out_call(
        run_workgraph(project, "resume", *check_raise, "--add", "test-review.budget.visits=2"),
        0,
        [(0, 3)],
        [
            "review/spec-review/validate-spec-review: pass",
            "review/spec-review: pass",
            "review/test-review: pass",
            "review: pass",
            "summary: pass",
            "END · spent Ns · $28.00",
        ],
    )


def test_a_run_and_a_resume_in_podman_mount_what_the_prepare_command_prepares(
    project: Path, home: Path, tmp_path: Path, remove_project_containers: None
) -> None:
    """#796: A run and a resume in podman read the mount that the prepare command prepares."""
    write_workflow(project, "gated_mount")
    prepared_directory = tmp_path / "prepared"
    prepared_configuration = write_user_configuration(
        tmp_path / "prepared-level",
        "podman",
        {
            "mounts": {
                "prepared": {
                    "source": str(prepared_directory),
                    "mode": "ro",
                    "destination": "/srv/prepared",
                }
            }
        },
    )
    target_configuration = project / ".workgraph" / "config.toml"

    def install_prepare_command_that_writes(value: str) -> None:
        install_prepare_command(
            home,
            f"mkdir -p {shlex.quote(str(prepared_directory))}\n"
            f"echo {value} > {shlex.quote(str(prepared_directory / 'value'))}\n"
            f"cp {shlex.quote(str(prepared_configuration))} "
            f"{shlex.quote(str(target_configuration))}",
            overrides={"sandboxing": "podman"},
        )

    install_prepare_command_that_writes("first")
    assert_cli_call(
        run_workgraph(project, "run", "gated_mount", "issue #9"),
        4,
        """\
probe: pass
approve: parked
parked at approve: Ship it? · spent Ns
decisions: accept, reject (--feedback)
No review material.
""",
    )
    assert (find_run_record(project) / "probe#1.stdout").read_text() == "first\n"
    target_configuration.unlink()
    shutil.rmtree(prepared_directory)
    install_prepare_command_that_writes("second")
    assert_cli_call(
        run_workgraph(project, "resume", "--decision", "accept"),
        0,
        """\
approve: accept
probe-again: pass
END · spent Ns
""",
    )
    assert (find_run_record(project) / "probe-again#1.stdout").read_text() == "second\n"


def test_a_resume_after_a_failing_prepare_command_ends_the_parked_run_once_the_command_is_fixed(
    project: Path, home: Path
) -> None:
    """#796: A failing prepare command keeps the parked run, and a resume ends the run once the command exits 0."""
    write_workflow(project, "gated")
    install_prepare_command(home, "exit 0")

    assert_cli_call(
        run_workgraph(project, "run", "gated", "issue #9"),
        4,
        """\
check: pass
approve: parked
parked at approve: Ship it? · spent Ns
decisions: accept, reject (--feedback)
No review material.
""",
    )
    script = install_prepare_command(home, "exit 3")
    entries_before = read_run_state_and_run_records_bytes(project)
    assert_cli_call(
        run_workgraph(project, "resume", "--decision", "accept"),
        1,
        "",
        f"the prepare command {script} exited with code 3\n",
    )
    assert read_run_state_and_run_records_bytes(project) == entries_before
    install_prepare_command(home, "exit 0")
    assert_cli_call(
        run_workgraph(project, "resume", "--decision", "accept"),
        0,
        """\
approve: accept
END · spent Ns
""",
    )


def test_a_sigterm_during_the_prepare_command_leaves_no_run_record_and_the_next_run_ends(
    project: Path, home: Path, pid_files_to_kill: list[Path]
) -> None:
    """#796: SIGTERM during the prepare command ends its processes, and the next run ends."""
    write_workflow(project, "minimal")
    install_prepare_command(
        home,
        "[ -f prepare.pid ] && exit 0\n"
        "sleep 300 &\n"
        "echo $$ > prepare.part\n"
        "mv prepare.part prepare.pid\n"
        "wait",
    )
    prepare_pid_file = project / "prepare.pid"
    pid_files_to_kill.append(prepare_pid_file)

    started_run = start_workgraph(project, "run", "minimal", "issue #9")
    poll_until(prepare_pid_file.exists)
    assert_cli_call(
        run_workgraph(project, "run", "minimal", "issue #9"),
        1,
        "",
        "a run is already in progress in .\n",
    )
    started_run.send_signal(signal.SIGTERM)
    assert_cli_call(finish_started_call(started_run, ""), 130, "")
    wait_until_process_group_ends(int(prepare_pid_file.read_text()))
    assert list_run_records() == []
    assert_cli_call(
        run_workgraph(project, "run", "minimal", "issue #9"),
        0,
        """\
check: pass
END · spent Ns
""",
    )
    assert len(list_run_records()) == 1


def test_a_take_over_of_a_stopped_run_runs_the_prepare_command_and_the_views_do_not(
    project: Path, home: Path, tmp_path: Path, fake_claude: None
) -> None:
    """#796: A take-over runs the prepare command, and the other commands of a stopped run do not."""
    write_workflow(project, "rework")
    queue_responses(project, build_outcome_response("done", cost=0.5, session="plan-1") + "\tEXIT1")
    assert_cli_call(
        run_workgraph(project, "run", "rework", "issue #9"),
        2,
        """\
plan: failure
failure at plan · spent Ns · $0.50
""",
        "node 'plan': agent exited with code 1\n",
    )
    log_file = tmp_path / "prepare.log"
    prepared_configuration = write_user_configuration(
        tmp_path / "prepared-level", "every_key", {"harnesses.claude": ["claude", "--prepared"]}
    )
    install_prepare_command(
        home,
        f"{build_log_command(log_file)}\n"
        f"cp {shlex.quote(str(prepared_configuration))} "
        f"{shlex.quote(str(project / '.workgraph' / 'config.toml'))}",
    )
    agents_path = project / ".workgraph" / "run-state" / "plan.take-over.claude"

    assert_cli_call(
        run_workgraph(project, "status"),
        0,
        """\
failure at plan · spent Ns · $0.50
node 'plan': agent exited with code 1
spent time: N s
""",
    )
    assert_cli_call(
        run_workgraph(project, "show-journal"),
        0,
        """\
<time>  run: rework "issue #9"
<time>  plan#1: started
<time>  plan#1: failure: node 'plan': agent exited with code 1  Ns
<time>  failure at plan · spent Ns · $0.50
""",
    )
    assert_cli_call(
        run_workgraph(project, "show-node", "plan"),
        0,
        """\
plan#1
started  <time>
ended    <time>  Ns
cost     $0.50  spent $0.50
session  plan-1

── input ──
issue #9

── stdout ──
(none)

── stderr ──
(empty)

── permission denials ──
(none)

── outcome ──
failure: node 'plan': agent exited with code 1

── handoff ──
(none)

""",
    )
    assert_cli_call(
        run_workgraph(project, "viz", "rework"),
        0,
        """\
╭────────────────────┬──╮
(        plan rework )◄─╯
╰──────────┬─────────╯
           │
           │
           │
       done│
           ▼
┌────────────────────┐
│        END         │
└────────────────────┘
""",
    )
    assert_cli_call(
        run_workgraph(project, "list-workflows"),
        0,
        f"rework  target  {project}/.workgraph/workflows/rework.toml\n",
    )
    assert_cli_call(
        run_workgraph(project, "remove-run-records", "--older-than", "1d", "--dry-run"), 0, ""
    )
    assert_cli_call(
        run_workgraph(project, "resume", "--interactive", "--print-command"),
        0,
        f'cd {project} && claude --agents "$(cat {agents_path})" --agent planner'
        " --model opus --effort high --resume plan-1\n",
    )
    assert_cli_call(
        run_workgraph(project, "run", "absent", "x"),
        1,
        "",
        "workflow 'absent' not found in a .workgraph/workflows directory of the target directory,"
        " the invocation directory, or the home directory\n",
    )
    assert not log_file.exists()

    queue_responses(project, "")
    assert_cli_call(
        run_workgraph(project, "resume", "--interactive"),
        0,
        f'cd {project} && claude --prepared --agents "$(cat {agents_path})" --agent planner'
        " --model opus --effort high --resume plan-1\n"
        "failure at plan · spent Ns · $0.50\n",
    )
    assert read_spawn_argv(project)[1][0] == "--prepared"
    assert log_file.read_text().splitlines() == [str(project), str(project)]

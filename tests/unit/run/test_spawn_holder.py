"""Unit tests of the tmux spawn holder through run_workflow() and resume_run()."""

import json
import os
import shlex
import signal
from pathlib import Path

import pytest

from tests.util.harness_output import (
    build_claude_session_event,
    build_outcome_response,
    queue_agent_responses,
    queue_responses,
)
from tests.util.journal_events import write_previous_run
from tests.util.paths import FIXTURES_DIR
from tests.util.processes import (
    mask_durations,
    poll_until,
    send_signal_when_every_file_exists,
    write_executable,
    write_shell_script,
)
from tests.util.run_records import (
    find_event,
    read_project_journal_events,
    read_project_state,
)
from tests.util.tmux import (
    list_tmux_panes,
    list_tmux_sessions,
    list_tmux_windows,
)
from tests.util.workflow_files import (
    write_rework_project,
    write_script,
    write_tmux_configuration,
    write_user_configuration,
    write_workflow,
)
from workgraph.harness.harness import NodeFailure
from workgraph.run import BudgetStop, resume_run, run_workflow
from workgraph.workflow import load_workflow


def install_recording_fake_harness(
    project: Path, monkeypatch: pytest.MonkeyPatch, record_path: Path
) -> None:
    """Put a fake claude on PATH that records each spawn's pane title and window name."""
    bin_directory = project / "recording-bin"
    bin_directory.mkdir()
    fake_harness_body = (FIXTURES_DIR / "harness" / "fake_harness.sh").read_text().split("\n", 1)[1]
    write_executable(
        bin_directory / "claude",
        "#!/bin/sh\n"
        "tmux display-message -p -t \"$TMUX_PANE\" '#{pane_title}|#{window_name}'"
        f" >> {shlex.quote(str(record_path))}\n" + fake_harness_body,
    )
    monkeypatch.setenv("PATH", f"{bin_directory}{os.pathsep}{os.environ['PATH']}")


def read_recorded_panes(record_path: Path) -> list[tuple[str, str]]:
    """Return the pane title and window name of each spawn, in order."""
    records: list[tuple[str, str]] = []
    for line in record_path.read_text().splitlines():
        pane_title, window_name = line.split("|", 1)
        records.append((pane_title, window_name))
    return records


def test_the_default_spawn_holder_runs_the_agent_as_a_child_process_without_tmux_on_path(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    parent_pid_path = tmp_path / "harness-parent.pid"
    harness_path = write_shell_script(
        project / "custom-harness.sh",
        [
            f"printf '%s' \"$PPID\" > {shlex.quote(str(parent_pid_path))}",
            'printf \'%s\\n\' \'{"type":"result","is_error":false,'
            '"structured_output":{"outcome":"done"}}\'',
        ],
    )
    empty_bin_directory = tmp_path / "empty-bin"
    empty_bin_directory.mkdir()
    monkeypatch.setenv("PATH", str(empty_bin_directory))
    write_user_configuration(
        project,
        "every_key",
        {"spawn_holder": "none", "harnesses.claude": str(harness_path)},
    )
    write_workflow(project, "rework")
    workflow = load_workflow("rework", project)

    run_workflow("rework", workflow, "issue #9", project)

    assert parent_pid_path.read_text() == str(os.getpid())
    assert read_project_state(project)["node"] == "END"


def test_a_tmux_run_starts_the_first_resumed_fallback_and_outcome_request_spawns_in_panes_with_their_titles(
    project: Path, private_tmux_server: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_tmux_configuration(project)
    record_path = project / "panes-record.txt"
    install_recording_fake_harness(project, monkeypatch, record_path)
    write_rework_project(project)
    no_outcome_response = "\t".join(
        [
            json.dumps({"type": "system", "session_id": "plan-2"}),
            json.dumps({"type": "result", "is_error": False, "session_id": "plan-2"}),
        ]
    )
    queue_responses(
        project,
        build_outcome_response("rework", session="plan-1"),
        build_outcome_response("done", session="plan-1") + "\tEXIT1",
        no_outcome_response,
        build_outcome_response("done", session="plan-2"),
    )
    workflow = load_workflow("rework", project)

    run_workflow("rework", workflow, "issue #9", project)

    assert [title for title, _window_name in read_recorded_panes(record_path)] == [
        "plan#1",
        "plan#2.resume",
        "plan#2",
        "plan#2",
    ]
    assert [event["node"] for event in read_project_journal_events(project, "fallback")] == [
        "plan#2"
    ]
    assert [event["node"] for event in read_project_journal_events(project, "outcome_request")] == [
        "plan#2"
    ]
    assert read_project_state(project)["node"] == "END"
    assert list_tmux_panes("workgraph") == []
    assert list_tmux_windows("workgraph") == []
    assert list_tmux_sessions() == []


def test_a_fanned_out_agent_node_run_uses_a_pane_and_a_fanned_out_command_node_run_stays_a_child_process(
    project: Path, private_tmux_server: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    smoke_record_path = project / "smoke-pane-variable.txt"
    smoke_script = project / "smoke.sh"
    write_executable(
        smoke_script,
        "#!/bin/sh\n"
        f"printf '%s' \"${{TMUX_PANE-unset}}\" > {shlex.quote(str(smoke_record_path))}\n",
    )
    write_tmux_configuration(project)
    record_path = project / "panes-record.txt"
    install_recording_fake_harness(project, monkeypatch, record_path)
    write_workflow(project, "fan_agents", {"nodes.smoke.command": str(smoke_script)})
    queue_agent_responses(project, "linter", build_outcome_response("pass"))
    queue_agent_responses(project, "reviewer", build_outcome_response("pass"))
    queue_agent_responses(project, "summarizer", build_outcome_response("done"))
    workflow = load_workflow("fan_agents", project)

    run_workflow("fan_agents", workflow, "issue #9", project)

    assert sorted(title for title, _window_name in read_recorded_panes(record_path)) == [
        "lint#1",
        "review#1",
        "summarize#1",
    ]
    assert smoke_record_path.read_text() == "unset"
    assert read_project_state(project)["node"] == "END"
    assert list_tmux_sessions() == []


def test_a_script_node_run_with_the_tmux_holder_stays_a_child_process_and_creates_no_pane(
    project: Path, private_tmux_server: None, fake_claude: None, capsys: pytest.CaptureFixture[str]
) -> None:
    write_tmux_configuration(project)
    write_workflow(project, "agent_then_script")
    record_path = project / "script-record.json"
    write_script(
        project,
        "report.py",
        "#!/usr/bin/env python3\n"
        "import json, os, subprocess\n"
        "from pathlib import Path\n"
        "completed = subprocess.run(\n"
        "    ['tmux', 'list-panes', '-a', '-F', '#{pane_title}'],\n"
        "    capture_output=True,\n"
        "    text=True,\n"
        ")\n"
        "Path('script-record.json').write_text(json.dumps({\n"
        "    'tmux_pane': os.environ.get('TMUX_PANE'),\n"
        "    'parent_pid': os.getppid(),\n"
        "    'panes': completed.stdout.splitlines(),\n"
        "}))\n",
    )
    queue_responses(project, build_outcome_response("done"))
    workflow = load_workflow("agent_then_script", project)

    run_workflow("agent_then_script", workflow, "issue #9", project)

    assert mask_durations(capsys.readouterr().out) == "plan: done\nreport: pass\nEND · spent Ns\n"
    record = json.loads(record_path.read_text())
    assert record == {"tmux_pane": None, "parent_pid": os.getpid(), "panes": []}
    assert list_tmux_sessions() == []


def test_a_tmux_agent_that_exits_with_code_7_right_away_fails_with_the_agent_exit_code(
    project: Path, private_tmux_server: None
) -> None:
    harness_path = write_shell_script(project / "custom-harness.sh", ["exit 7"])
    write_tmux_configuration(project, {"harnesses.claude": str(harness_path)})
    write_workflow(project, "rework")
    workflow = load_workflow("rework", project)

    with pytest.raises(NodeFailure) as error:
        run_workflow("rework", workflow, "issue #9", project)

    assert str(error.value) == "node 'plan': agent exited with code 7"
    assert list_tmux_sessions() == []


def test_a_tmux_run_without_tmux_on_path_fails_the_agent_node_and_runs_a_command_only_workflow(
    project: Path, private_tmux_server: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_tmux_configuration(project)
    write_workflow(project, "rework")
    empty_bin_directory = tmp_path / "empty-bin"
    empty_bin_directory.mkdir()
    monkeypatch.setenv("PATH", str(empty_bin_directory))
    workflow = load_workflow("rework", project)

    with pytest.raises(NodeFailure) as error:
        run_workflow("rework", workflow, "issue #9", project)

    assert (
        str(error.value)
        == "node 'plan': spawn failure: [Errno 2] No such file or directory: 'tmux'"
    )
    write_workflow(project, "minimal", {"nodes.check.command": "/bin/true"})
    minimal_workflow = load_workflow("minimal", project)
    run_workflow("minimal", minimal_workflow, "issue #9", project, discard_stopped_run=True)
    assert read_project_state(project)["node"] == "END"


def test_a_sigint_during_a_tmux_agent_spawn_kills_the_process_group_and_descendants_and_closes_the_pane(
    project: Path,
    private_tmux_server: None,
    tmp_path: Path,
    child_pids_to_kill: list[int],
) -> None:
    child_pid_path = tmp_path / "child.pid"
    ready_path = tmp_path / "ready"
    harness_path = write_shell_script(
        project / "custom-harness.sh",
        [
            "setsid sleep 60 >/dev/null 2>&1 &",
            f"echo $! > {shlex.quote(str(child_pid_path))}",
            f"touch {shlex.quote(str(ready_path))}",
            "sleep 60",
        ],
    )
    write_tmux_configuration(project, {"harnesses.claude": str(harness_path)})
    write_workflow(project, "rework")
    workflow = load_workflow("rework", project)
    send_signal_when_every_file_exists([ready_path], signal.SIGINT)

    with pytest.raises(KeyboardInterrupt):
        run_workflow("rework", workflow, "issue #9", project)

    poll_until(child_pid_path.exists)
    child_pid = int(child_pid_path.read_text().strip())
    child_pids_to_kill.append(child_pid)
    poll_until(lambda: not Path(f"/proc/{child_pid}").exists())
    assert list_tmux_panes("workgraph") == []
    assert list_tmux_sessions() == []


def test_the_hard_limit_cancels_a_tmux_agent_spawn_and_gives_the_budget_stop(
    project: Path,
    private_tmux_server: None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    child_pids_to_kill: list[int],
) -> None:
    monkeypatch.setattr("workgraph.spawn_holder._HARD_LIMIT_SIGINT_WAIT_SECONDS", 0.1)
    child_pid_path = tmp_path / "child.pid"
    ready_path = tmp_path / "ready"
    harness_path = write_shell_script(
        project / "custom-harness.sh",
        [
            "trap '' INT",
            "setsid sleep 60 >/dev/null 2>&1 &",
            f"echo $! > {shlex.quote(str(child_pid_path))}",
            f"touch {shlex.quote(str(ready_path))}",
            "sleep 60",
        ],
    )
    write_tmux_configuration(project, {"harnesses.claude": str(harness_path)})
    write_workflow(project, "rework_hard_limit")
    workflow = load_workflow("rework_hard_limit", project)

    with pytest.raises(BudgetStop) as error:
        run_workflow("rework_hard_limit", workflow, "issue #9", project)

    assert str(error.value) == "node 'plan': budget.time_hard of 0.3 s reached"
    poll_until(child_pid_path.exists)
    child_pid = int(child_pid_path.read_text().strip())
    child_pids_to_kill.append(child_pid)
    poll_until(lambda: not Path(f"/proc/{child_pid}").exists())
    assert list_tmux_panes("workgraph") == []
    assert list_tmux_sessions() == []


def test_the_hard_limit_cancels_a_tmux_agent_spawn_and_takes_the_budget_transition(
    project: Path,
    private_tmux_server: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_tmux_configuration(project)
    record_path = project / "panes-record.txt"
    install_recording_fake_harness(project, monkeypatch, record_path)
    write_workflow(project, "hard_budget_agent")
    queue_responses(
        project,
        build_claude_session_event("plan-1") + "\tSLEEP10",
        build_outcome_response("done"),
    )
    workflow = load_workflow("hard_budget_agent", project)

    run_workflow("hard_budget_agent", workflow, "issue #9", project)

    assert mask_durations(capsys.readouterr().out) == (
        "plan: failure\nwait: pass\nplan: done\nEND · spent Ns\n"
    )
    [budget_event] = read_project_journal_events(project, "budget")
    assert (budget_event["node"], budget_event["budget"], budget_event["target"]) == (
        "plan",
        "budget.time_hard",
        "wait",
    )
    assert [title for title, _window_name in read_recorded_panes(record_path)] == [
        "plan#1",
        "plan#2.resume",
    ]
    assert find_event(project, "plan#2", "start")["session"] == "plan-1"
    assert list_tmux_panes("workgraph") == []
    assert list_tmux_sessions() == []


def test_a_resume_process_starts_the_agent_spawn_in_a_tmux_pane_with_the_resume_process_id(
    project: Path, private_tmux_server: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_tmux_configuration(project)
    record_path = project / "panes-record.txt"
    install_recording_fake_harness(project, monkeypatch, record_path)
    write_workflow(project, "rework")
    write_previous_run(project, "rework", "plan", "failure")
    queue_responses(project, build_outcome_response("done"))

    resume_run(project)

    assert read_recorded_panes(record_path) == [("plan#1", f"{project.name}-{os.getpid()}")]

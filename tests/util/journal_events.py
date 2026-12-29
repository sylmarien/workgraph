"""Builders of journal events and fan-out entries, and writers of prepared run records."""

import json
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from tests.util.harness_output import PLAN_STDOUT
from tests.util.paths import FIXTURES_DIR, RUN_STATE_DIR, STATE_FILE, WORKFLOW_CONFIGS_DIR
from tests.util.run_records import RECORDED_RUN_ID, create_run_record, find_run_record
from workgraph.run import JOURNAL_FILE_NAME

FROZEN_NOW = datetime(2026, 8, 31, 10, 2, 0, tzinfo=UTC)


def build_event(event_name: str, offset_seconds: int, **fields: Any) -> dict[str, Any]:
    """Build one journal event <offset_seconds> seconds after 10:00:00 UTC."""
    event_time = datetime(2026, 8, 31, 10, tzinfo=UTC) + timedelta(seconds=offset_seconds)
    return {"event": event_name, "time": event_time.isoformat(timespec="seconds"), **fields}


def build_start_event(
    node_run_name: str,
    offset_seconds: int,
    handoff: dict[str, str] | None = None,
    *,
    kind: str,
    **fields: Any,
) -> dict[str, Any]:
    """Build a start event; an agent node run passes `harness` in fields."""
    return build_event(
        "start", offset_seconds, node=node_run_name, kind=kind, handoff=handoff, **fields
    )


def build_end_event(node_run_name: str, offset_seconds: int, **fields: Any) -> dict[str, Any]:
    return build_event(
        "end",
        offset_seconds,
        node=node_run_name,
        **{"handoff": None, "target": None, "map": None, **fields},
    )


def build_branch_start_event(
    node_run_name: str, offset_seconds: int, first_node: str | None = None, **fields: Any
) -> dict[str, Any]:
    """Build the start event of a node run of a branch of review, by default of its first node.

    It is a command node run unless fields holds another kind.
    """
    return build_start_event(
        node_run_name,
        offset_seconds,
        map="review",
        branch=first_node or node_run_name.partition("#")[0],
        **{"kind": "command", **fields},
    )


def build_branch_end_event(
    node_run_name: str, offset_seconds: int, first_node: str | None = None, **fields: Any
) -> dict[str, Any]:
    """Build the end event of a node run of a branch of review, by default of its first node."""
    return build_end_event(
        node_run_name,
        offset_seconds,
        map="review",
        branch=first_node or node_run_name.partition("#")[0],
        **fields,
    )


def build_branch_budget_event(
    node_name: str, offset_seconds: int, target: str | None = None
) -> dict[str, Any]:
    """Build the budget event of the cost limit at the first node of a branch of review.

    Without a target, the budget stops the branch.
    """
    return build_event(
        "budget",
        offset_seconds,
        node=node_name,
        budget="budget.cost",
        target=target,
        map="review",
        branch=node_name,
    )


def read_journal_fixture(name: str) -> list[dict[str, Any]]:
    """Read the events of a prepared journal under fixtures/journals."""
    journal_text = (FIXTURES_DIR / "journals" / f"{name}.jsonl").read_text()
    return [json.loads(line) for line in journal_text.splitlines()]


def write_record(
    base_directory: Path,
    events: list[dict[str, Any]],
    map_node_names: set[str],
    output_files: dict[str, str] | None = None,
    run_id: str = RECORDED_RUN_ID,
) -> Path:
    """Write the journal, the given output files, and an empty file per other stream.

    The files go to the run record of the run id, and the state of the base directory names it.
    A map node run has no output files. The state is at the start node of the run event.
    """
    run_record = create_run_record(run_id)
    (run_record / JOURNAL_FILE_NAME).write_text(
        "".join(json.dumps(journal_event) + "\n" for journal_event in events)
    )
    for journal_event in events:
        node_name = str(journal_event.get("node", "")).partition("#")[0]
        if journal_event["event"] == "start" and node_name not in map_node_names:
            for stream in ("stdout", "stderr"):
                (run_record / f"{journal_event['node']}.{stream}").touch()
    for file_name, content in {"plan#1.stdout": PLAN_STDOUT, **(output_files or {})}.items():
        (run_record / file_name).write_bytes(content.encode())
    run_event = events[0]
    (base_directory / RUN_STATE_DIR).mkdir(parents=True, exist_ok=True)
    (base_directory / STATE_FILE).write_text(
        json.dumps(
            {
                "workflow": run_event["workflow"],
                "node": run_event["start"],
                "run_record": str(run_record),
            }
        )
    )
    return run_record


def write_workflow_copy(run_record: Path, scenario_name: str) -> None:
    """Copy the scenario file of tests/configs to workflow.toml in the run record, as `run` does."""
    shutil.copyfile(WORKFLOW_CONFIGS_DIR / f"{scenario_name}.toml", run_record / "workflow.toml")


def write_state(project: Path, **state: Any) -> None:
    """Replace the state of the project; the new state keeps the run record of the old one."""
    state_path = project / STATE_FILE
    previous_state = json.loads(state_path.read_text()) if state_path.exists() else {}
    kept_state = (
        {"run_record": previous_state["run_record"]} if "run_record" in previous_state else {}
    )
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps({"workflow": "observed", **kept_state, **state}))


def build_branch_entry(node_name: str, **fields: object) -> dict[str, object]:
    """Build the fan-out entry of a branch that runs the node next; the fields replace its defaults."""
    return {"node": node_name, "handoff": None, "dropped_instruction": False, **fields}


def write_previous_run(
    directory: Path,
    workflow_name: str,
    node_name: str,
    stop_reason: str | None = None,
    **state_fields: Any,
) -> Path:
    """Write the run record and the state of an earlier run at the node, and return the run record.

    The run stopped for the stop reason, or holds no stop without one.
    """
    events = [build_event("run", 0, workflow=workflow_name, input="input", start=node_name)]
    stopped_field = {}
    if stop_reason is not None:
        events.append(
            build_event("stop", 1, reason=stop_reason, node=node_name, spent_time=0, spent_cost=0)
        )
        stopped_field = {"stopped": stop_reason}
    run_record = write_record(directory, events, set())
    write_state(
        directory,
        **{
            "workflow": workflow_name,
            "input": "input",
            "node": node_name,
            "visits": {node_name: 1},
            "budget": {},
            "variables": {},
            "visit_budgets": {},
            **stopped_field,
            **state_fields,
        },
    )
    return run_record


def append_events(project: Path, *events: dict[str, Any]) -> None:
    """Append events to the journal of the project's run record, one write per line as the run does."""
    with (find_run_record(project) / JOURNAL_FILE_NAME).open("a") as journal_file:
        for journal_event in events:
            journal_file.write(json.dumps(journal_event) + "\n")


def append_output(
    project: Path, output_name: str, output_text: str, *events: dict[str, Any]
) -> None:
    """Append text to a node run output file of the run record, then the events to the journal."""
    with (find_run_record(project) / output_name).open("a") as output_file:
        output_file.write(output_text)
    append_events(project, *events)


def write_cut_node_run(
    project: Path,
    node_run_name: str,
    stdout: bytes | None,
    kind: str = "agent",
    session: str | int | None = None,
) -> None:
    """Journal the start event of the node run, then write its stdout file, or remove it for None."""
    start_fields: dict[str, Any] = {"harness": "claude"} if kind == "agent" else {}
    if session is not None:
        start_fields["session"] = session
    append_events(project, build_start_event(node_run_name, 2, kind=kind, **start_fields))
    stdout_path = find_run_record(project) / f"{node_run_name}.stdout"
    if stdout is None:
        stdout_path.unlink(missing_ok=True)
    else:
        stdout_path.write_bytes(stdout)

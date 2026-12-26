"""PROTOTYPE for #760: what `status`, `show-journal`, `show-node`, and the progress lines print for a branch.

Throwaway. It writes a synthetic run record with the events of #759 to a temporary directory and
prints it through the view code of `workgraph.view.show`, with three variants of the lines that
concern a branch:

  A  the shape of today: `review/<node run>`, a flat list in show-node, no branch in status
  B  the branch in the name: `review/<branch>/<node run>`, one group per branch in show-node,
     one line per branch in status
  C  one line per branch: an extra journal line at the end of a branch, the path of the branch on
     one line in show-node, one line for all the branches in status

The human chose variant B.

Cases: ended, running, cut, resumed, budget, parked. Outputs: progress, journal, node, status.

  uv run python src/workgraph/prototype_branch_views.py --variant B --case cut
  uv run python src/workgraph/prototype_branch_views.py --variant B --case resumed --output node --time
"""

import argparse
import fcntl
import json
import re
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from rich.console import Console
from rich.text import Text

from workgraph.run import GREY, format_running_line, format_stop_line
from workgraph.view import show

BRANCHES = ["spec-review", "standards-review", "overengineering-review", "test-review"]
AGENTS = {*BRANCHES, "implement", "pr"}
STEER = "A Review could not run or found a stale specification. Fix the cause, then resume."
API_ERROR = "node 'overengineering-review': agent exited with 1: API Error: 529 Overloaded"
COST_MESSAGE = "node 'review': budget.cost of 30 reached"
TIME_COLUMN = re.compile(r"\d{4}-\d\d-\d\dT(\d\d:\d\d:\d\d)[+-]\d\d:\d\d")

Event = dict[str, Any]


class Journal:
    """Build the events of a run; `at` is the second of the event since the start of the run."""

    def __init__(self) -> None:
        self.events: list[Event] = []
        self.origin = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=30)
        self.cost = 0.0

    def add(self, at: int, event: str, **fields: Any) -> None:
        time = (self.origin + timedelta(seconds=at)).isoformat()
        self.events.append({"event": event, "time": time, **fields})

    def start(self, at: int, run: str, branch: str | None = None, **fields: Any) -> None:
        node = run.split("#")[0]
        kind = "map" if node == "review" else "agent" if node in AGENTS else "command"
        if kind == "agent":
            fields["harness"] = "pi"
        if branch:
            fields |= {"map": "review", "branch": branch}
        self.add(at, "start", node=run, kind=kind, handoff=None, **fields)

    def end(
        self, at: int, run: str, outcome: str | None, target: str | None, cost: float = 0,
        branch: str | None = None, failure: str | None = None, **fields: Any,
    ) -> None:
        tones = {"pass": "success", "fail": "failure", "stale": "attention", "broken": "attention"}
        result = {"failure": failure} if failure else {"outcome": outcome, "tone": tones[str(outcome)]}
        if branch:
            fields |= {"map": "review", "branch": branch}
            self.cost += cost
        else:
            fields |= {"spent_cost": self.cost, "spent_time": at}
        if run.split("#")[0] in AGENTS:
            fields["session"] = f"session-{run.split('#')[0]}"
        self.add(at, "end", node=run, **result, handoff=None, target=target, cost=cost, **fields)

    def stop(self, at: int, reason: str, node: str, **fields: Any) -> None:
        self.add(at, "stop", reason=reason, node=node, spent_time=at, spent_cost=self.cost, **fields)


def build_case(case: str) -> tuple[Journal, bool, str, dict[str, str]]:
    """Return the journal, whether the run is in progress, the node of the run state, and where each branch stands."""
    j = Journal()
    spec, standards, over, test = BRANCHES
    check = "validate-spec-review"
    j.add(0, "run", workflow="wg", input="#760", start="implement")
    j.start(0, "implement#1")
    j.cost = 9.4
    j.end(300, "implement#1", "pass", "review", 9.4)
    j.start(300, "review#1")
    for branch in BRANCHES:
        j.start(300, f"{branch}#1", branch)
    if case == "parked":
        j.end(380, f"{spec}#1", "stale", "END", 0.7, spec)
        j.end(420, f"{standards}#1", "pass", "END", 1.8, standards)
        j.end(430, f"{over}#1", "pass", "END", 0.9, over)
        j.end(560, f"{test}#1", "fail", "END", 2.5, test)
        j.end(560, "review#1", "stale", "ask-human", 5.9)
        j.stop(560, "steer", "ask-human", sender="review", steer=STEER)
        return j, False, "ask-human", {
            branch: f"{outcome}, resume starts {branch}"
            for branch, outcome in zip(BRANCHES, ["stale", "pass", "pass", "fail"], strict=True)
        }
    j.end(400, f"{spec}#1", "pass", check, 2.1, spec)
    if case == "budget":
        j.cost += 16.5
        j.add(400, "budget", node=spec, budget="budget.cost", target=None, map="review", branch=spec)
        j.end(420, f"{standards}#1", "pass", "END", 1.8, standards)
        j.end(430, f"{over}#1", "pass", "END", 0.9, over)
        j.end(560, f"{test}#1", "pass", "END", 2.5, test)
        j.end(560, "review#1", None, None, 7.3, failure=COST_MESSAGE)
        j.stop(560, "budget", "review", message=COST_MESSAGE)
        return j, False, "review", {
            spec: f"stopped by budget.cost, resume starts {check}",
            standards: "pass", over: "pass", test: "pass",
        }
    j.start(400, f"{check}#1", spec)
    j.end(402, f"{check}#1", "fail", spec, 0, spec)
    j.start(402, f"{spec}#2", spec, session=f"session-{spec}")
    j.end(420, f"{standards}#1", "pass", "END", 1.8, standards)
    if case in ("ended", "running"):
        j.end(430, f"{over}#1", "fail", "END", 0.9, over)
        j.end(470, f"{spec}#2", "pass", check, 0.6, spec)
        j.start(470, f"{check}#2", spec)
        j.end(472, f"{check}#2", "pass", "END", 0, spec)
        if case == "running":
            return j, True, "review", {}
        j.end(560, f"{test}#1", "pass", "END", 2.5, test)
        j.end(560, "review#1", "fail", "review-loop", 7.9)
        j.start(560, "review-loop#1")
        return j, True, "review-loop", {}
    j.end(430, f"{over}#1", None, None, 0.2, over, failure=API_ERROR)
    j.end(445, f"{test}#1", "pass", "END", 2.5, test)
    j.stop(450, "interrupted", "review", message="node 'review': interrupted")
    if case == "cut":
        return j, False, "review", {
            spec: f"interrupted, resume starts {spec}",
            standards: "pass",
            over: f"FAILURE, resume starts {over}",
            test: "pass",
        }
    j.add(900, "resume")
    j.start(900, "review#2", kept_branches={standards: "pass", test: "pass"})
    j.start(900, f"{spec}#3", spec, session=f"session-{spec}")
    j.start(900, f"{over}#2", over, session=f"session-{over}")
    j.end(950, f"{spec}#3", "pass", check, 0.5, spec)
    j.start(950, f"{check}#2", spec)
    j.end(952, f"{check}#2", "pass", "END", 0, spec)
    j.end(1010, f"{over}#2", "pass", "END", 0.9, over)
    j.end(1010, "review#2", "pass", "pr", 1.4)
    j.start(1010, "pr#1")
    return j, True, "pr", {}


# The lines of each variant. `today` keeps the functions of the view code.
render_event_row_today = show._JournalRenderer._render_row
render_outcome_today = show._render_outcome
VARIANT = "A"


def format_name(event: Event) -> str:
    if not event.get("map"):
        return str(event["node"])
    node_name = event["node"].split("#")[0]
    if VARIANT == "B" and node_name != event["branch"]:
        return f"{event['map']}/{event['branch']}/{event['node']}"
    return f"{event['map']}/{event['node']}"


def find_branch_end(events: list[Event], event: Event) -> bool:
    return bool(event["event"] == "end" and event.get("branch") and event["target"] in ("END", None))


def render_event_row(renderer: Any, event: Event) -> Text:
    if event["event"] == "budget" and event["target"] is None:
        next_node = next(
            end["target"] for end in reversed(renderer.record.events[: renderer.record.events.index(event)])
            if end["event"] == "end" and end["branch"] == event["branch"]
        )
        name = format_name(event)
        texts = {
            "A": f"{event['node']}: {event['budget']} → (none)",
            "B": f"{name}: {event['budget']} reached, {next_node} not started",
            "C": f"{name}: {event['budget']} reached\n",
        }
        row = Text().append(show._format_time_column(event["time"]), GREY)
        row.append(texts[VARIANT].rstrip("\n"), "yellow")
        if VARIANT == "C":
            row.append("\n").append(show._format_time_column(event["time"]), GREY)
            row.append(f"branch {event['branch']}: stopped before {next_node}", "yellow")
        return row
    row = render_event_row_today(renderer, event)
    if "kept_branches" in event:
        kept = event["kept_branches"]
        row.append("  kept " + ("  ".join(f"{b}={o}" for b, o in kept.items()) or "(none)"), GREY)
    if VARIANT == "C" and find_branch_end(renderer.record.events, event):
        row.append("\n").append(show._format_time_column(event["time"]), GREY)
        outcome = event.get("outcome", "FAILURE")
        style = "red" if outcome == "FAILURE" else show.TONE_STYLES[event["tone"]]
        row.append(f"branch {event['branch']}: {outcome}", style)
    return row


def list_branch_events(record: Any, node_run_name: str) -> list[Event]:
    start = record.events.index(record.start_events[node_run_name])
    closing = record.end_events.get(node_run_name) or record.cutting_events.get(node_run_name)
    last = record.events.index(closing) if closing else len(record.events)
    return list(record.events[start + 1 : last])


def find_kept_source(record: Any, node_run_name: str, branch: str) -> str:
    """Return the map node run in which a kept branch gave its outcome."""
    map_run = ""
    source = ""
    for event in record.events[: record.events.index(record.start_events[node_run_name])]:
        if event["event"] == "start" and event["kind"] == "map":
            map_run = event["node"]
        if event["event"] == "end" and event.get("branch") == branch:
            source = map_run
    return source


def render_outcome(record: Any, node_run_name: str, now: datetime | None) -> list[Any]:
    map_start = record.start_events[node_run_name]
    if map_start["kind"] != "map":
        return render_outcome_today(record, node_run_name, now)
    kept = map_start.get("kept_branches", {})
    if VARIANT == "A":
        lines = render_outcome_today(record, node_run_name, now)
        return [lines[0], *[Text(f"  review/{b}  {o}  kept") for b, o in kept.items()], *lines[1:]]
    lines = [show._render_outcome_text(record, node_run_name, now)]
    for branch, outcome in kept.items():
        line = Text(f"  {branch}: ").append(outcome, "green")
        lines.append(line.append(f"  kept from {find_kept_source(record, node_run_name, branch)}", GREY))
    events = [e for e in list_branch_events(record, node_run_name) if e.get("branch")]
    for branch in dict.fromkeys(event["branch"] for event in events):
        branch_events = [event for event in events if event["branch"] == branch]
        last = branch_events[-1]
        runs = [event["node"] for event in branch_events if event["event"] == "start"]
        if last["event"] == "budget":
            next_node = branch_events[-2]["target"]
            head = Text(f"{last['budget']} reached, {next_node} not started", "yellow")
        elif last["event"] == "start":
            head = Text("interrupted" if now is None or runs[-1] in record.cutting_events else "running", "bold")
        elif "failure" in last:
            head = Text("FAILURE", "red")
        else:
            head = Text(last["outcome"], show.TONE_STYLES[last["tone"]])
        line = Text(f"  {branch}: ").append_text(head)
        if VARIANT == "C":
            steps = []
            for run in runs:
                end = record.end_events.get(run)
                steps.append(run if end is None else f"{run} {end.get('outcome', 'failure')}")
            lines.append(line.append(f"  {' → '.join(steps)}", GREY))
            continue
        lines.append(line)
        for run in runs:
            run_line = Text(f"    {run}  ").append_text(show._render_outcome_text(record, run, now))
            if run in record.end_events:
                duration = show._format_event_duration(record.start_events[run], record.end_events[run])
                run_line.append(f"  {duration}", GREY)
            lines.append(run_line)
    return lines


def render_status(journal: Journal, in_progress: bool, node: str, branches: dict[str, str]) -> list[Text]:
    last = journal.events[-1]
    state = {"node": node, "spent_time": 450, "spent_cost": journal.cost} | {
        key: last[key] for key in ("spent_time", "spent_cost") if key in last
    }
    if in_progress:
        lines = [format_running_line(state, journal.events)]
        if VARIANT == "B" and node == "review":
            map_start = next(e for e in reversed(journal.events) if e["event"] == "start" and e["kind"] == "map")
            lines = [format_running_line(state, [map_start])]
            for branch in BRANCHES:
                event = [e for e in journal.events if e.get("branch") == branch][-1]
                ended = event["event"] == "end"
                elapsed = datetime.now(UTC) - datetime.fromisoformat(event["time"])
                lines.append(Text(f"branch {branch}: " + (
                    event.get("outcome", "FAILURE") if ended
                    else f"running {event['node']} {show.format_duration(elapsed.total_seconds())}…"
                )))
        return lines
    lines = [format_stop_line(state, last["reason"], last.get("steer"), last.get("sender"))]
    if last["reason"] == "budget":
        lines.append(Text(last["message"]))
    if VARIANT == "B":
        lines += [Text(f"branch {branch}: {text}") for branch, text in branches.items()]
    starts = {b: t.rsplit(" ", 1)[1] for b, t in branches.items() if "resume starts" in t}
    kept = [f"{b} ({t})" for b, t in branches.items() if "resume starts" not in t]
    if VARIANT == "C":
        lines.append(Text(f"resume starts: {', '.join(starts.values())}"))
        lines.append(Text(f"resume keeps: {', '.join(kept) or '(none)'}"))
    if VARIANT in "BC":
        qualifying = [node_name for node_name in starts.values() if node_name in AGENTS]
        if qualifying:
            lines.append(Text(f"take-over: {', '.join(qualifying)}"))
    if last["reason"] == "steer":
        lines.append(Text("<the review material, as today>", GREY))
    lines += [
        Text(f"spent time: {state['spent_time']} s"),
        Text(f"spent cost: {state['spent_cost']:.2f} USD"),
        Text("cost limit: 30 USD"),
        Text("visit budget validate-spec-review: 1 of 3" if last["reason"] != "budget"
             else "visit budget validate-spec-review: 0 of 3"),
    ]
    return lines


def render_progress(journal: Journal) -> list[Text]:
    lines = []
    for event in journal.events:
        if event["event"] == "end":
            name = re.sub(r"#\d+", "", format_name(event))
            lines.append(Text(f"{name}: {event.get('outcome', 'failure')}"))
        elif event["event"] == "stop":
            if event["reason"] == "budget":
                lines.append(Text(f"{event['node']}: budget"))
            lines.append(format_stop_line(event, event["reason"], event.get("steer"), event.get("sender")))
    return lines


def main() -> None:
    global VARIANT
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    cases = ["ended", "running", "cut", "resumed", "budget", "parked"]
    outputs = ["progress", "journal", "node", "status"]
    parser.add_argument("--variant", choices=["A", "B", "C"], default="B")
    parser.add_argument("--case", choices=cases, default="cut")
    parser.add_argument("--output", choices=outputs, action="append")
    parser.add_argument("--time", action="store_true", help="print the full ISO 8601 times")
    parser.add_argument("--origins", action="store_true", help="show-journal --with-nodes")
    args = parser.parse_args()
    VARIANT = args.variant
    show._format_display_name = format_name  # type: ignore[assignment]
    show._render_outcome = render_outcome  # type: ignore[assignment]
    show._JournalRenderer._render_row = render_event_row  # type: ignore[method-assign]
    console = Console(highlight=False)
    journal, in_progress, node, branches = build_case(args.case)
    with tempfile.TemporaryDirectory(prefix="PROTOTYPE-760-") as folder:
        directory = Path(folder)
        run_record = directory / "record"
        run_record.mkdir()
        (directory / ".workgraph" / "run-state").mkdir(parents=True)
        spent = {"spent_time": 450, "spent_cost": journal.cost}
        state = {"workflow": "wg", "node": node, "run_record": str(run_record), **spent}
        (directory / show.JOURNAL_FILE_NAME).touch()
        from workgraph.run import _LOCK_FILE, _STATE_FILE

        (directory / _STATE_FILE).write_text(json.dumps(state))
        (run_record / show.JOURNAL_FILE_NAME).write_text(
            "".join(json.dumps(event) + "\n" for event in journal.events)
        )
        for event in journal.events:
            if event["event"] == "start":
                for stream in ("stdout", "stderr"):
                    text = "2 findings\n" if stream == "stdout" and event["kind"] == "command" else ""
                    (run_record / f"{event['node']}.{stream}").write_text(text)
        with (directory / _LOCK_FILE).open("w") as lock:
            if in_progress:
                fcntl.flock(lock, fcntl.LOCK_EX)
            for output in args.output or outputs:
                console.print(f"\n===== variant {args.variant}, case {args.case}: {output} =====", style="bold cyan")
                match output:
                    case "progress":
                        lines = render_progress(journal)
                    case "journal":
                        lines = show.show_journal(directory, args.origins, False)
                    case "node":
                        lines = show.show_node(directory, "review", False)
                    case _:
                        lines = render_status(journal, in_progress, node, branches)
                for line in lines:
                    if isinstance(line, str):
                        print(line, end="")
                    elif args.time:
                        console.print(line, soft_wrap=True)
                    else:
                        plain = TIME_COLUMN.sub(r"\1", line.plain)
                        console.print(plain if plain != line.plain else line, soft_wrap=True)


if __name__ == "__main__":
    main()

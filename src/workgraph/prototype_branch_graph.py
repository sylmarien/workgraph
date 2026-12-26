"""PROTOTYPE for #761: how `show-journal --graph` and `viz` draw a branch.

Throwaway. `graph` writes a synthetic run record with the events of #759 to a temporary directory
and draws it through the code of `workgraph.view.graph`. `viz` builds the mermaid source of a
workflow file with branches and draws it with termaid, as `workgraph viz` does.

Variants of `graph`:
  A  one row per fanned-out node run in start order, as today, with the names of #760
  B  one group of rows per branch: the node runs of a branch follow each other, one row each
  C  one group per branch, drawn as the main chain: a node row, then an edge row
  D  one row per branch: its node runs follow each other on the row

The human chose variant B of `graph` and variant C of `viz`.

Variants of `viz`:
  A  an edge for each outcome that ends a branch, to one circle `END of a branch`
  B  the edges that end a branch go to a second box of the map node, where its outcomes leave
  C  no edge for the end of a branch: the box of a node lists the outcomes that end the branch,
     and the box of the map node lists its outcome entries

  uv run python src/workgraph/prototype_branch_graph.py graph --variant B --case loop
  uv run python src/workgraph/prototype_branch_graph.py viz --variant B --workflow small
"""

import argparse
import fcntl
import json
import tempfile
import tomllib
from datetime import datetime
from pathlib import Path
from typing import Any

from rich.cells import cell_len
from rich.console import Console
from rich.text import Text
from termaid import render_rich

from workgraph.prototype_branch_views import API_ERROR, Journal, find_kept_source
from workgraph.run import _LOCK_FILE, _STATE_FILE, GREY, JOURNAL_FILE_NAME
from workgraph.view import graph, show

VARIANT = "B"
SPEC, CHECK, TEST = "spec-review", "validate-spec-review", "test-review"
CASES = ["loop", "running", "resumed", "failure", "cost", "cost-resumed", "visits"]


def build_case(case: str) -> tuple[Journal, bool, str]:
    """Return the journal, whether the run is in progress, and the node of the run state."""
    j = Journal()
    j.add(0, "run", workflow="wg", input="#761", start="implement")
    j.start(0, "implement#1")
    j.cost = 9.4
    j.end(300, "implement#1", "pass", "review", 9.4)
    j.start(300, "review#1")
    j.start(300, f"{SPEC}#1", SPEC)
    j.start(300, f"{TEST}#1", TEST)
    j.end(400, f"{SPEC}#1", "pass", CHECK, 2.1, SPEC)
    if case.startswith("cost"):
        j.cost += 18.5
        j.add(400, "budget", node=SPEC, budget="budget.cost", target=None, map="review", branch=SPEC)
        j.end(445, f"{TEST}#1", "pass", "END", 2.5, TEST)
        message = "node 'review': budget.cost of 30 reached"
        j.end(445, "review#1", None, None, 4.6, failure=message)
        j.stop(445, "budget", "review", message=message)
        if case == "cost":
            return j, False, "review"
        j.add(900, "resume", changed_values={"budget.cost": 40})
        j.start(900, "review#2", kept_branches={TEST: "pass"})
        j.start(900, f"{CHECK}#1", SPEC)
        j.end(902, f"{CHECK}#1", "pass", "END", 0, SPEC)
        j.end(902, "review#2", "pass", "pr")
        j.start(902, "pr#1")
        return j, True, "pr"
    j.start(400, f"{CHECK}#1", SPEC)
    j.end(402, f"{CHECK}#1", "fail", SPEC, 0, SPEC)
    j.start(402, f"{SPEC}#2", SPEC, session=f"session-{SPEC}")
    if case == "resumed":
        j.end(445, f"{TEST}#1", "pass", "END", 2.5, TEST)
        j.stop(450, "interrupted", "review", message="node 'review': interrupted")
        j.add(900, "resume")
        j.start(900, "review#2", kept_branches={TEST: "pass"})
        j.start(900, f"{SPEC}#3", SPEC, session=f"session-{SPEC}")
        j.end(950, f"{SPEC}#3", "pass", CHECK, 0.5, SPEC)
        j.start(950, f"{CHECK}#2", SPEC)
        j.end(952, f"{CHECK}#2", "pass", "END", 0, SPEC)
        j.end(952, "review#2", "pass", "pr", 0.5)
        j.start(952, "pr#1")
        return j, True, "pr"
    if case == "failure":
        j.end(430, f"{TEST}#1", None, None, 0.2, TEST, failure=API_ERROR.replace("overengineering", "test"))
    else:
        j.end(445, f"{TEST}#1", "fail" if case == "loop" else "pass", "END", 2.5, TEST)
    if case == "running":
        return j, True, "review"
    j.end(470, f"{SPEC}#2", "pass", CHECK, 0.6, SPEC)
    j.start(470, f"{CHECK}#2", SPEC)
    if case == "visits":
        j.end(472, f"{CHECK}#2", "fail", SPEC, 0, SPEC)
        j.start(472, f"{SPEC}#3", SPEC, session=f"session-{SPEC}")
        j.end(510, f"{SPEC}#3", "pass", CHECK, 0.4, SPEC)
        j.start(510, f"{CHECK}#3", SPEC)
        j.end(512, f"{CHECK}#3", "fail", SPEC, 0, SPEC)
        j.add(512, "budget", node=CHECK, budget=f"{CHECK}.budget.visits", target="END", map="review", branch=SPEC)
        j.end(512, "review#1", "fail", "implement", 5.6)
        j.start(512, "implement#2", session="session-implement")
        return j, True, "implement"
    j.end(472, f"{CHECK}#2", "pass", "END", 0, SPEC)
    j.end(472, "review#1", "fail", "implement", 5.2)
    j.start(472, "implement#2", session="session-implement")
    return j, True, "implement"


# ---------------------------------------------------------------- show-journal --graph

build_chain_today = graph._build_chain
render_fan_out_today = graph._render_fan_out


def build_chain(record: Any) -> list[Any]:
    """Leave the budget events of a branch out of the main chain."""
    return [entry for entry in build_chain_today(record) if not (isinstance(entry, dict) and entry.get("branch"))]


def list_fan_out_budget_events(record: Any, map_run: Any) -> dict[str, dict[str, Any]]:
    """Return the budget event of each branch in the time of the map node run."""
    start = record.events.index(record.start_events[map_run.node_run_name])
    closing = record.end_events.get(map_run.node_run_name)
    last = record.events.index(closing) if closing else len(record.events)
    return {e["branch"]: e for e in record.events[start:last] if e["event"] == "budget" and e.get("branch")}


def render_budget(record: Any, event: dict[str, Any]) -> Text:
    row = Text(f"┆ {event['node']} → {event['budget']}", "yellow")
    if event["target"] is None:
        next_node = next(
            e["target"] for e in reversed(record.events[: record.events.index(event)])
            if e["event"] == "end" and e.get("branch") == event["branch"]
        )
        row.append(f"  {next_node} not started", "yellow")
    return row


def render_kept(record: Any, map_run: Any, branch: str, outcome: str) -> Text:
    ends = [e for e in record.events if e["event"] == "end" and e.get("branch") == branch]
    tone = next(e["tone"] for e in ends if e.get("outcome") == outcome)
    row = Text(f"{graph._TONE_GLYPHS[tone]} {branch}", show.TONE_STYLES[tone])
    row.append(f"  kept from {find_kept_source(record, map_run.node_run_name, branch)}", GREY)
    return row.append(f"  {outcome}", show.TONE_STYLES[tone])


def render_run(record: Any, run: Any, now: datetime | None, pulse: float | None, with_outcome: bool = True) -> Text:
    row = graph._render_node_row(record, run, now, pulse)
    outcome = "failure" if run.failure is not None else run.outcome
    if outcome and with_outcome:
        row.append("  " + outcome, graph._pick_outcome_style(run))
    return row


def render_fan_out(record: Any, map_run: Any, now: datetime | None, pulse: float | None) -> list[Text]:
    if map_run.kind != "map":
        return []
    kept = record.start_events[map_run.node_run_name].get("kept_branches", {})
    budgets = list_fan_out_budget_events(record, map_run)
    groups: list[list[Text]] = [[render_kept(record, map_run, b, o)] for b, o in kept.items()]
    runs_by_branch: dict[str, list[Any]] = {}
    for run in map_run.fanned_out_runs:
        runs_by_branch.setdefault(record.start_events[run.node_run_name]["branch"], []).append(run)
    if VARIANT == "A":
        for run in map_run.fanned_out_runs:
            branch = record.start_events[run.node_run_name]["branch"]
            row = render_run(record, run, now, pulse)
            if run.node_name != branch:
                named = Text(row.plain[:2], row.style)
                row = named.append(f"{branch}/", GREY).append_text(row[2:])
            groups.append([row])
            if branch in budgets and run is runs_by_branch[branch][-1]:
                groups.append([render_budget(record, budgets[branch])])
    else:
        for branch, runs in runs_by_branch.items():
            rows: list[Text] = []
            if VARIANT == "B":
                rows = [render_run(record, run, now, pulse) for run in runs]
            elif VARIANT == "C":
                for run in runs:
                    rows.append(render_run(record, run, now, pulse, with_outcome=False))
                    if run.outcome:
                        rows.append(graph._render_edge(run.outcome, graph._pick_outcome_style(run)))
                last_end = record.end_events.get(runs[-1].node_run_name)
                if last_end and last_end["target"] == "END":
                    rows.append(Text("END", "green"))
            else:
                line = Text()
                for index, run in enumerate(runs):
                    line.append(" → " if index else "", GREY)
                    line.append_text(render_run(record, run, now, pulse))
                rows = [line]
            if branch in budgets:
                if VARIANT == "D":
                    rows[-1].append("  ").append_text(render_budget(record, budgets[branch]))
                else:
                    rows.append(render_budget(record, budgets[branch]))
            groups.append(rows)
    lines = []
    for index, rows in enumerate(groups):
        last = index == len(groups) - 1
        first_mark = ("─" if last else "┬") if index == 0 else "└" if last else "├"
        for row_index, row in enumerate(rows):
            mark = first_mark if row_index == 0 else " " if last else "│"
            lines.append(Text().append(mark + " ", GREY).append_text(row))
    return lines


def draw_graph(console: Console, case: str) -> None:
    graph._build_chain = build_chain  # type: ignore[assignment]
    graph._render_fan_out = render_fan_out  # type: ignore[assignment]
    journal, in_progress, node = build_case(case)
    with tempfile.TemporaryDirectory(prefix="PROTOTYPE-761-") as folder:
        directory = Path(folder)
        run_record = directory / "record"
        run_record.mkdir()
        (directory / _STATE_FILE).parent.mkdir(parents=True)
        (directory / _STATE_FILE).write_text(
            json.dumps({"workflow": "wg", "node": node, "run_record": str(run_record)})
        )
        (run_record / JOURNAL_FILE_NAME).write_text(
            "".join(json.dumps(event) + "\n" for event in journal.events)
        )
        with (directory / _LOCK_FILE).open("w") as lock:
            if in_progress:
                fcntl.flock(lock, fcntl.LOCK_EX)
            for line in graph.show_graph(directory):
                console.print(line, soft_wrap=True)


# ---------------------------------------------------------------- viz

SMALL_WORKFLOW = """
start = "implement"

[nodes.implement]
agent = "implement"
[nodes.implement.transitions]
done = "review"

[nodes.review]
map = ["spec-review", "test-review"]
outcomes = [
  { name = "pass", all = "pass", tone = "success" },
  { name = "fail", tone = "failure" },
]
[nodes.review.transitions]
pass = "pr"
fail = "implement"

[nodes.spec-review]
agent = "spec-review"
[nodes.spec-review.transitions]
pass = "validate-spec-review"
fail = "END"

[nodes.validate-spec-review]
script = "validate-spec-review.py"
[nodes.validate-spec-review.budget]
visits = 3
[nodes.validate-spec-review.budget.transitions]
visits = "END"
[nodes.validate-spec-review.transitions]
pass = "END"
fail = "spec-review"

[nodes.test-review]
agent = "test-review"
outcomes = ["pass", "fail"]

[nodes.pr]
agent = "pr"
[nodes.pr.transitions]
done = "END"
"""

# The fan-out of `wg.toml`, with the rules of #729 and a validation script in the first branch.
WG_WORKFLOW = """
start = "implement"

[nodes.implement]
agent = "implement"
[nodes.implement.transitions]
done = "review"

[nodes.review]
map = ["spec-review", "standards-review", "overengineering-review", "test-review"]
outcomes = [
  { name = "stale", any = ["stale", "FAILURE"], tone = "attention" },
  { name = "pass", all = "pass", tone = "success" },
  { name = "fail", tone = "failure" },
]
[nodes.review.transitions]
stale = "ask-human"
pass = "pr"
fail = "implement"

[nodes.spec-review]
agent = "spec-review"
[nodes.spec-review.transitions]
pass = "validate-spec-review"
fail = "END"
stale = "END"

[nodes.validate-spec-review]
script = "validate-spec-review.py"
[nodes.validate-spec-review.transitions]
pass = "END"
fail = "spec-review"

[nodes.standards-review]
agent = "standards-review"
outcomes = ["pass", "fail", "stale"]

[nodes.overengineering-review]
agent = "overengineering-review"
outcomes = ["pass", "fail", "stale"]

[nodes.test-review]
agent = "test-review"
outcomes = ["pass", "fail", "stale"]

[nodes.ask-human]
steer = "Fix the cause, then resume."

[nodes.pr]
agent = "pr"
[nodes.pr.transitions]
done = "END"
"""


def format_entry(entry: dict[str, Any]) -> str:
    for key in ("any", "all"):
        if key in entry:
            names = [entry[key]] if isinstance(entry[key], str) else entry[key]
            return f"{entry['name']}: {key} {', '.join(names)}"
    return f"{entry['name']}: otherwise"


def build_mermaid(workflow: dict[str, Any], variant: str) -> str:
    nodes = workflow["nodes"]
    map_of_node: dict[str, str] = {}
    for name, node in nodes.items():
        pending = list(node.get("map", []))
        while pending:
            member = pending.pop()
            if member in map_of_node:
                continue
            map_of_node[member] = name
            targets = [
                *nodes[member].get("transitions", {}).values(),
                *nodes[member].get("budget", {}).get("transitions", {}).values(),
            ]
            pending += [target for target in targets if target != "END"]
    start = workflow["start"]
    lines = ["flowchart TD", f"    {start}([{start}])"]
    boxes: dict[str, list[str]] = {}
    end_boxes = []
    for name, node in nodes.items():
        if "steer" in node:
            lines.append(f"    {name}(({name}))")
        map_node = map_of_node.get(name)
        transitions = node.get("transitions", {}) or dict.fromkeys(node.get("outcomes", []), "END")
        if "map" in node:
            lines += [f"    {name} --> {first}" for first in node["map"]]
            texts = {entry["name"]: format_entry(entry) for entry in node["outcomes"]}
            source = f"{name}.END" if variant == "B" else name
            for outcome, target in transitions.items():
                label = texts[outcome] if variant == "B" else outcome
                end_boxes.append(f"    {source} -->|{label}| {target}")
            if variant == "A":
                end_boxes.insert(0, f"    {name}.END((END of a branch))")
            elif variant == "B":
                end_boxes.insert(0, f"    {name}.END[[outcome of {name}]]")
            else:
                boxes[name] = list(texts.values())
            continue
        budget_transitions = node.get("budget", {}).get("transitions", {})
        edges = [("-->", o, t) for o, t in transitions.items()]
        edges += [("-.->", f"budget.{key}", t) for key, t in budget_transitions.items()]
        ending = [label for _, label, target in edges if target == "END"] if map_node else []
        for arrow, label, target in edges:
            if not (map_node and target == "END"):
                lines.append(f"    {name} {arrow}|{label}| {target}")
        if ending and variant == "C":
            boxes[name] = [f"END: {', '.join(ending)}"]
        elif ending:
            lines.append(f"    {name} -->|{', '.join(ending)}| {map_node}.END")
    lines += [f'    {name}["{name}\\n{"\\n".join(texts)}"]' for name, texts in boxes.items()]
    return "\n".join(lines + end_boxes)


def draw_viz(console: Console, variant: str, workflow_text: str, mermaid_only: bool) -> None:
    source = build_mermaid(tomllib.loads(workflow_text), variant)
    if mermaid_only:
        print(source)
        return
    # The width search of `_print_viz` in cli.py.
    diagram = render_rich(source, padding_y=0)
    for padding_x in range(6, 17, 2):
        wider = render_rich(source, padding_x=padding_x, padding_y=0)
        if max(cell_len(line) for line in wider.plain.splitlines()) > console.width:
            break
        diagram = wider
    console.print(diagram, soft_wrap=True)


def main() -> None:
    global VARIANT
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    subparsers = parser.add_subparsers(dest="output", required=True)
    graph_parser = subparsers.add_parser("graph")
    graph_parser.add_argument("--variant", choices="ABCD", default="B")
    graph_parser.add_argument("--case", choices=CASES, default="loop")
    viz_parser = subparsers.add_parser("viz")
    viz_parser.add_argument("--variant", choices="ABC", default="C")
    viz_parser.add_argument("--workflow", choices=["small", "wg"], default="small")
    viz_parser.add_argument("--mermaid", action="store_true")
    args = parser.parse_args()
    console = Console(highlight=False)
    if args.output == "graph":
        VARIANT = args.variant
        draw_graph(console, args.case)
    else:
        text = SMALL_WORKFLOW if args.workflow == "small" else WG_WORKFLOW
        draw_viz(console, args.variant, text, args.mermaid)


main()

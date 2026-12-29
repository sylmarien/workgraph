"""Draw the run's path as a vertical chain: show-journal --graph."""

import math
import time
import tomllib
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from itertools import zip_longest
from pathlib import Path

from rich.text import Text

from workgraph.run import (
    GREY,
    WORKFLOW_FILE_NAME,
    format_duration,
    parse_node_name,
    read_first_node,
)
from workgraph.view import show
from workgraph.view.show import (
    TONE_STYLES,
    Event,
    RunRecord,
    find_map_node_run_of_kept_outcome,
    format_resumed_suffix,
    read_tone,
    wait_for_run_record,
)
from workgraph.workflow import END

# Seconds between two redraws under follow; the journal poll keeps show.POLL_INTERVAL.
_REDRAW_INTERVAL = 0.1
# Seconds per sine fade of the current glyph, from #606060 to white and back.
_PULSE_PERIOD = 2.0

_GLYPH_CURRENT = "◆"
_GLYPH_PAST = "◇"
_GLYPH_RESUMED = "↻"
_GLYPH_FAIL = "✗"
_GLYPH_PARK = "⬡"
_GLYPH_BUDGET = "┆"
_GLYPH_WARN = "⚠"
# The glyph of a node run that ended with an outcome, by the tone of the outcome.
_TONE_GLYPHS = {"success": "✓", "attention": "!", "failure": _GLYPH_FAIL, "neutral": "·"}


@dataclass
class _NodeRun:
    """One node run read from its start and end events.

    kept_branch_rows, waiting_branch_rows, and started_branches hold the fan-out of a map node run.
    """

    node_run_name: str
    node_name: str
    start_time: datetime
    kind: str
    end_time: datetime | None = None
    outcome: str | None = None
    tone: str = "neutral"
    failure: str | None = None
    cost: float = 0.0
    resumed_session: bool = False
    fell_back: bool = False
    made_outcome_request: bool = False
    # A stop or resume event follows the start without an end; cut_time is the stop's time.
    cut: bool = False
    cut_time: datetime | None = None
    # The row of each kept branch, in the order of kept_branches.
    kept_branch_rows: list[Text] = field(default_factory=list)
    # The row of each branch that waits by its first node, in the order of the budget events.
    waiting_branch_rows: dict[str, Text] = field(default_factory=dict)
    # The node runs and budget rows of each branch by its first node, in the order of first starts.
    started_branches: dict[str, list["_NodeRun | Text"]] = field(default_factory=dict)

    @property
    def in_progress(self) -> bool:
        """Whether the node run has neither ended nor been cut."""
        return self.end_time is None and not self.cut


# The chain in journal order: node runs, and the budget, stop, and resume events.
_ChainEntry = _NodeRun | Event


@dataclass
class _Row:
    """One line of the chain: the left column, and a fan-out part hanging to the right."""

    left: Text
    right: Text = field(default_factory=Text)
    # The right part continues the chain, reached with a `─` fill.
    connects: bool = False
    # A stop row carries no right part, so it may run past the column.
    overruns: bool = False
    # No later event of the journal changes the row.
    finished: bool = True


@dataclass
class GraphFrame:
    """One drawing of the graph: the rows of the chain, an empty line, and the header line."""

    lines: list[Text]
    # The number of leading lines that are finished rows.
    finished_line_count: int


def show_graph(directory: Path) -> list[Text]:
    """Render the run's path once: the chain, an empty line, then the header line."""
    record = wait_for_run_record(directory)
    return _render_graph(record, _read_workflow_name_width(record), pulse=None).lines


def follow_graph(directory: Path, until_end: bool) -> Iterator[GraphFrame]:
    """Yield one frame per redraw until the run stops; the last frame shows the final state.

    The current glyph fades with the frame count. The journal poll stays at show.POLL_INTERVAL,
    one poll every POLL_INTERVAL / _REDRAW_INTERVAL frames.
    """
    record = wait_for_run_record(directory)
    workflow_name_width = _read_workflow_name_width(record)
    frame_count = 0
    while True:
        pulse = frame_count * _REDRAW_INTERVAL % _PULSE_PERIOD / _PULSE_PERIOD
        yield _render_graph(record, workflow_name_width, pulse)
        stop_event = record.stop_event
        if stop_event and (stop_event["reason"] == "end" or not until_end):
            return
        if not until_end:
            record.check_interrupted()
        time.sleep(_REDRAW_INTERVAL)
        frame_count += 1
        if frame_count % round(show.POLL_INTERVAL / _REDRAW_INTERVAL) == 0:
            record.read_events()


def _read_workflow_name_width(record: RunRecord) -> int:
    """Return the longest node name length of the workflow copy plus 2; 0 without a copy."""
    try:
        with (record.run_record / WORKFLOW_FILE_NAME).open("rb") as workflow_file:
            node_names = tomllib.load(workflow_file)["nodes"]
    except FileNotFoundError:
        return 0
    # The 2 columns hold the `#` and one digit that a node run name adds to its node name.
    return max(map(len, node_names)) + 2


def _render_graph(record: RunRecord, workflow_name_width: int, pulse: float | None) -> GraphFrame:
    chain = _build_chain(record)
    now = record.now
    chain_lines, finished_line_count = _render_chain(record, chain, now, pulse, workflow_name_width)
    lines = [*chain_lines, Text(), _render_header(record, chain, now)]
    return GraphFrame(lines, finished_line_count)


def _build_chain(record: RunRecord) -> list[_ChainEntry]:
    """Pair the start and end events into node runs, keeping the journal order.

    The map node run holds its fanned-out node runs and the budget events of its branches, and the
    chain holds none of them.
    A node run that the record's cutting events name is cut.
    """
    chain: list[_ChainEntry] = []
    runs_by_name: dict[str, _NodeRun] = {}
    last_run_of_node: dict[str, _NodeRun] = {}
    # The last end event of each branch, by its map node and its first node.
    last_end_events: dict[tuple[str, str], Event] = {}
    # By map node and first node, the budget row of each branch that stopped in the current fan-out.
    stopped_branch_rows: defaultdict[str, dict[str, Text]] = defaultdict(dict)
    for event in record.events:
        match event["event"]:
            case "start":
                cutting_event = record.cutting_events.get(event["node"])
                node_run = _NodeRun(
                    node_run_name=event["node"],
                    node_name=parse_node_name(event["node"]),
                    start_time=datetime.fromisoformat(event["time"]),
                    kind=event["kind"],
                    resumed_session=event.get("session") is not None,
                    cut=cutting_event is not None,
                )
                if cutting_event is not None and cutting_event["event"] == "stop":
                    node_run.cut_time = datetime.fromisoformat(cutting_event["time"])
                if event.get("map"):
                    map_node_run = last_run_of_node[event["map"]]
                    first_node = read_first_node(event)
                    map_node_run.started_branches.setdefault(first_node, []).append(node_run)
                    stopped_branch_rows[event["map"]].pop(first_node, None)
                    map_node_run.waiting_branch_rows.pop(first_node, None)
                else:
                    chain.append(node_run)
                    last_run_of_node[node_run.node_name] = node_run
                    for first_node, outcome in event.get("kept_branches", {}).items():
                        end_event = last_end_events.get((node_run.node_name, first_node), {})
                        kept_branch_row = _render_kept_branch(
                            record,
                            node_run.node_run_name,
                            first_node,
                            outcome,
                            read_tone(end_event),
                        )
                        node_run.kept_branch_rows.append(kept_branch_row)
                    if "kept_branches" in event:
                        node_run.waiting_branch_rows = dict(stopped_branch_rows[node_run.node_name])
                    else:
                        # Drop the stopped branches of the earlier fan-out.
                        stopped_branch_rows.pop(node_run.node_name, None)
                runs_by_name[node_run.node_run_name] = node_run
            case "end":
                node_run = runs_by_name[event["node"]]
                node_run.end_time = datetime.fromisoformat(event["time"])
                node_run.outcome = event.get("outcome")
                node_run.tone = read_tone(event)
                node_run.failure = event.get("failure")
                node_run.cost = event["cost"]
                if event.get("map"):
                    last_end_events[event["map"], read_first_node(event)] = event
            case "fallback":
                runs_by_name[event["node"]].fell_back = True
            case "outcome_request":
                runs_by_name[event["node"]].made_outcome_request = True
            case "budget" if event.get("map"):
                first_node = event["branch"]
                budget_row = _render_budget(event)
                if event["target"] is None:
                    next_node = last_end_events[event["map"], first_node]["target"]
                    budget_row.append(f"  {next_node} not started")
                    stopped_branch_rows[event["map"]][first_node] = budget_row
                last_run_of_node[event["map"]].started_branches[first_node].append(budget_row)
            case "budget" | "stop" | "resume":
                chain.append(event)
    return chain


def _render_header(record: RunRecord, chain: list[_ChainEntry], now: datetime | None) -> Text:
    """Render `run: <workflow> "<input>" · spent <t> · $<c> · <status>`; $<c> only when non-zero.

    The spent amounts are those of the last event that records them, plus the elapsed time of
    the node run in progress.
    """
    spent_event = next((event for event in reversed(record.events) if "spent_time" in event), {})
    spent_seconds = spent_event.get("spent_time", 0)
    if now is not None:
        spent_seconds += sum(
            (now - entry.start_time).total_seconds()
            for entry in chain
            if isinstance(entry, _NodeRun) and entry.in_progress
        )
    spent_cost = round(spent_event.get("spent_cost", 0), 2)
    run_event = record.events[0]
    head = f'run: {run_event["workflow"]} "{run_event["input"]}"'
    head += f" · spent {format_duration(spent_seconds)}"
    if spent_cost:
        head += f" · ${spent_cost:.2f}"
    return Text(head + " · ").append_text(_render_run_status(record, chain, now))


def _render_run_status(record: RunRecord, chain: list[_ChainEntry], now: datetime | None) -> Text:
    last_entry = chain[-1] if chain else None
    if isinstance(last_entry, dict) and last_entry["event"] == "stop":
        node_name, stop_reason = last_entry["node"], last_entry["reason"]
        if stop_reason in ("gate", "steer"):
            waited_seconds = (
                datetime.now(UTC) - datetime.fromisoformat(last_entry["time"])
            ).total_seconds()
            sender_text = f" from {last_entry['sender']}" if stop_reason == "steer" else ""
            park_text = last_entry.get("question", last_entry.get("steer"))
            return Text(
                f"parked at {node_name}{sender_text} for {format_duration(waited_seconds)}: {park_text}",
                "bold yellow",
            )
        if stop_reason == "end":
            return Text(END, "green")
        return Text(
            f"{stop_reason} at {node_name}", "red" if stop_reason == "failure" else "bold yellow"
        )
    if now is None:
        state = record.read_run_state()
        return Text(f"interrupted at {state['node']}", "bold yellow")
    in_progress_text = ", ".join(
        f"{entry.node_run_name} {_format_node_run_duration(entry, now)}"
        for entry in chain
        if isinstance(entry, _NodeRun) and entry.in_progress
    )
    return Text(f"running {in_progress_text or 'between nodes'}", "bold")


def _format_node_run_duration(node_run: _NodeRun, now: datetime | None) -> str:
    """Format the node run's duration: `<elapsed>…` while it runs, empty when interrupted.

    A cut node run lasts until the stop that cut it; a resume that cut it leaves no duration.
    """
    if node_run.cut:
        if node_run.cut_time is None:
            return ""
        return format_duration((node_run.cut_time - node_run.start_time).total_seconds())
    if node_run.end_time is None:
        if now is None:
            return ""
        return format_duration((now - node_run.start_time).total_seconds()) + "…"
    return format_duration((node_run.end_time - node_run.start_time).total_seconds())


def _render_chain(
    record: RunRecord,
    chain: list[_ChainEntry],
    now: datetime | None,
    pulse: float | None,
    workflow_name_width: int,
) -> tuple[list[Text], int]:
    """Render the chain's lines and count those before the first row that is not finished."""
    node_run_name_lengths = (
        len(entry.node_run_name) for entry in chain if isinstance(entry, _NodeRun)
    )
    name_width = max([workflow_name_width, *node_run_name_lengths])
    rows: list[_Row] = []
    for index, entry in enumerate(chain):
        if isinstance(entry, _NodeRun):
            rows += _render_node_run(record, entry, now, pulse, name_width)
        elif entry["event"] == "budget":
            rows.append(_Row(_render_budget(entry)))
        elif entry["event"] == "stop":
            following_entry = chain[index + 1] if index + 1 < len(chain) else None
            rows.append(_render_stop(entry, following_entry, name_width))
        else:
            rows.append(_Row(_render_resume(entry)))
    finished_line_count = next(
        (index for index, row in enumerate(rows) if not row.finished), len(rows)
    )
    return _join_columns(rows), finished_line_count


def _render_node_run(
    record: RunRecord,
    node_run: _NodeRun,
    now: datetime | None,
    pulse: float | None,
    name_width: int,
) -> list[_Row]:
    """Render a node run: its row and outcome edge on the left, its fan-out on the right."""
    left = [_render_node_row(record, node_run, now, pulse, name_width)]
    if node_run.end_time and node_run.failure is None:
        left.append(_render_edge(node_run.outcome or "", _pick_outcome_style(node_run)))
    right = _render_fan_out(record, node_run, now, pulse)
    while len(left) < len(right):
        left.append(Text("│", GREY) if node_run.end_time else Text())
    rows = [
        _Row(left_part, right_part, finished=not node_run.in_progress)
        for left_part, right_part in zip_longest(left, right, fillvalue=Text())
    ]
    if right:
        rows[0].connects = True
    return rows


def _render_fan_out(
    record: RunRecord, node_run: _NodeRun, now: datetime | None, pulse: float | None
) -> list[Text]:
    """Render one group of rows per branch of a map node run, each row after its connector."""
    groups = [[kept_branch_row] for kept_branch_row in node_run.kept_branch_rows]
    if node_run.outcome is None:
        groups += [[waiting_row] for waiting_row in node_run.waiting_branch_rows.values()]
    groups += [
        [
            branch_item
            if isinstance(branch_item, Text)
            else _render_fanned_out_node_run(record, branch_item, now, pulse)
            for branch_item in branch_items
        ]
        for branch_items in node_run.started_branches.values()
    ]
    rows = []
    for group_index, group in enumerate(groups):
        is_last_group = group_index == len(groups) - 1
        first_connector, other_connector = ("└", " ") if is_last_group else ("├", "│")
        if group_index == 0:
            first_connector = "─" if is_last_group else "┬"
        for row_index, group_row in enumerate(group):
            connector = first_connector if row_index == 0 else other_connector
            rows.append(Text().append(connector + " ", GREY).append_text(group_row))
    return rows


def _render_fanned_out_node_run(
    record: RunRecord, node_run: _NodeRun, now: datetime | None, pulse: float | None
) -> Text:
    """Render the row of a fanned-out node run, which ends on `failure` or on the outcome."""
    row = _render_node_row(record, node_run, now, pulse)
    outcome_text = "failure" if node_run.failure is not None else node_run.outcome
    if outcome_text:
        row.append("  " + outcome_text, _pick_outcome_style(node_run))
    return row


def _render_kept_branch(
    record: RunRecord, map_node_run_name: str, first_node: str, outcome: str, tone: str
) -> Text:
    """Render the row of a kept branch, in the color of the tone except for `kept from`."""
    outcome_map_node_run_name = find_map_node_run_of_kept_outcome(
        record, map_node_run_name, first_node
    )
    row = Text().append(f"{_TONE_GLYPHS[tone]} {first_node}", TONE_STYLES[tone])
    row.append(f"  kept from {outcome_map_node_run_name}", GREY)
    return row.append(f"  {outcome}", TONE_STYLES[tone])


def _render_node_row(
    record: RunRecord,
    node_run: _NodeRun,
    now: datetime | None,
    pulse: float | None,
    name_width: int = 0,
) -> Text:
    row = Text()
    # A fallback ends the resumed spawn, so the fresh spawn draws the regular glyphs.
    resumed_glyph = _GLYPH_RESUMED if node_run.resumed_session and not node_run.fell_back else None
    if node_run.cut:
        row.append(f"{resumed_glyph or _GLYPH_PAST} {node_run.node_run_name.ljust(name_width)}")
        duration = _format_node_run_duration(node_run, now)
        if duration:
            row.append("  " + duration, GREY)
        return _append_resumed_suffix(record, row, node_run)
    if node_run.end_time is None:
        row.append(
            resumed_glyph or _GLYPH_CURRENT,
            "bold" if pulse is None else _pick_pulse_style(pulse),
        )
        row.append(
            f" {node_run.node_run_name.ljust(name_width)}  {_format_node_run_duration(node_run, now)}",
            "bold",
        )
        return _append_resumed_suffix(record, row, node_run)
    glyph = _GLYPH_FAIL if node_run.failure is not None else _TONE_GLYPHS[node_run.tone]
    row.append(f"{glyph} {node_run.node_run_name.ljust(name_width)}", _pick_outcome_style(node_run))
    row.append("  " + _format_node_run_duration(node_run, now), GREY)
    if node_run.kind == "agent":
        row.append(f"  ${node_run.cost:.2f}", GREY)
    return _append_resumed_suffix(record, row, node_run)


def _append_resumed_suffix(record: RunRecord, row: Text, node_run: _NodeRun) -> Text:
    """Append the node run the row resumed the session of, its fallback, and its outcome request."""
    row.append(format_resumed_suffix(record, node_run.node_run_name), GREY)
    if node_run.fell_back:
        row.append("  fallback", "yellow")
    if node_run.made_outcome_request:
        row.append("  outcome request", "yellow")
    return row


def _pick_outcome_style(node_run: _NodeRun) -> str:
    """Return the color of the tone of the outcome, and red for a failure."""
    return "red" if node_run.failure is not None else TONE_STYLES[node_run.tone]


def _render_edge(label: str, style: str) -> Text:
    return Text().append("│ ", GREY).append(label, style)


def _render_budget(event: Event) -> Text:
    """Render a budget event as `┆ <node> → <budget>` in yellow."""
    return Text(f"{_GLYPH_BUDGET} {event['node']} → {event['budget']}", "yellow")


def _render_stop(event: Event, following_entry: _ChainEntry | None, name_width: int) -> _Row:
    stop_reason = event["reason"]
    if stop_reason in ("gate", "steer"):
        resume_event = (
            following_entry
            if isinstance(following_entry, dict) and following_entry["event"] == "resume"
            else None
        )
        return _Row(
            _render_park(event, resume_event, name_width), finished=resume_event is not None
        )
    if stop_reason == "end":
        return _Row(Text(END, "green"))
    if stop_reason == "failure":
        return _Row(Text(f"{_GLYPH_FAIL} failure: {event['message']}", "red"), overruns=True)
    return _Row(
        Text(f"{_GLYPH_WARN} {stop_reason} at {event['node']}", "bold yellow"), overruns=True
    )


def _render_park(event: Event, resume_event: Event | None, name_width: int) -> Text:
    """Render the park: its wait until the resume, or `parked <wait>` while it waits."""
    stop_time = datetime.fromisoformat(event["time"])
    if resume_event is not None:
        waited_seconds = (datetime.fromisoformat(resume_event["time"]) - stop_time).total_seconds()
        decision = resume_event.get("decision")
        row = Text(
            f"{_GLYPH_PARK} {event['node'].ljust(name_width)}",
            TONE_STYLES[read_tone(resume_event)] if decision else "",
        )
        return row.append(f"  {format_duration(waited_seconds)}", GREY)
    waited_seconds = (datetime.now(UTC) - stop_time).total_seconds()
    return Text(
        f"{_GLYPH_PARK} {event['node'].ljust(name_width)}  parked {format_duration(waited_seconds)}",
        "bold yellow",
    )


def _render_resume(event: Event) -> Text:
    if event.get("outcome"):
        return _render_edge(f"{event['node']}: {event['outcome']}", TONE_STYLES[read_tone(event)])
    if event.get("decision"):
        return _render_edge(event["decision"], TONE_STYLES[read_tone(event)])
    return _render_edge("resumed", GREY)


def _join_columns(rows: list[_Row]) -> list[Text]:
    """Chain the left column; reach a fan-out on the right with a `─` fill."""
    left_column_width = max((row.left.cell_len for row in rows if not row.overruns), default=0) + 1
    lines = []
    for row in rows:
        line = row.left.copy()
        line.append(" ")
        line.pad_right(left_column_width - line.cell_len, "─" if row.connects else " ")
        if row.connects:
            line.stylize(GREY, row.left.cell_len, left_column_width)
        line.append_text(row.right)
        line.rstrip()
        lines.append(line)
    return lines


def _pick_pulse_style(pulse: float) -> str:
    """Grey level of the current glyph: a sine fade between #606060 and white."""
    grey_level = int(96 + 159 * (0.5 + 0.5 * math.sin(2 * math.pi * pulse)))
    return f"bold #{grey_level:02x}{grey_level:02x}{grey_level:02x}"

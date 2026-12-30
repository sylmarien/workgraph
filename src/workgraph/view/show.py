"""Read the run record: show-node and show-journal, with or without --follow."""

import json
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from rich.text import Text

from workgraph.harness import claude
from workgraph.harness.harness import Harness, find_harness, split_lines
from workgraph.run import (
    GREY,
    JOURNAL_FILE_NAME,
    RecordError,
    build_run_record_file_path,
    find_branch_ending_event,
    find_running_event,
    format_budget_stop,
    format_display_name,
    format_duration,
    format_removed_container,
    format_running_line,
    format_stop_line,
    get_run_record,
    group_fan_out_events,
    is_run_lock_held,
    parse_node_name,
    read_branch_end,
    read_first_node,
    read_state,
)
from workgraph.workflow import FAILURE

# No node run name ends with '#'.
_WORKGRAPH_ORIGIN = "workgraph#"
TONE_STYLES = {"success": "green", "attention": "yellow", "failure": "red", "neutral": "white"}
# Seconds between two polls of the run record under follow.
POLL_INTERVAL = 0.5
# The bound in seconds of the start wait, from the command's first read of the run record.
_RUN_START_WAIT_SECONDS: float = 10.0
# The marker text of each journal event kind that separates two spawns of a node run.
_MARKER_TEXT_BY_EVENT_KIND = {
    "fallback": "FALLBACK → fresh spawn",
    "outcome_request": "OUTCOME REQUEST → same session",
}

Event = dict[str, Any]
# A str prints verbatim; a Text renders through rich.
Line = Text | str


class StderrLine(str):
    """A line that prints verbatim on stderr: the followed node run's stderr."""


class _NotYetRecorded(RecordError):
    """The run record does not yet hold the run or the node run; the start wait reads it again."""


class _LineReader:
    """Read the complete lines a file gains between calls; hold a trailing partial line."""

    def __init__(self, path: Path) -> None:
        self.file = path.open("rb")
        self.partial_line = b""
        # The lines whose steps can gain an event, and the count of their rows that a follow printed.
        self.held_lines: list[str] = []
        self.held_row_count = 0

    def read_lines(self, include_partial: bool = False) -> list[str]:
        """Return the lines completed since the last call. Bytes that are not UTF-8 read as `�`.

        With include_partial, a trailing partial line returns as a line: the writer has exited.
        """
        *lines, self.partial_line = (self.partial_line + self.file.read()).split(b"\n")
        if include_partial and self.partial_line:
            lines.append(self.partial_line)
            self.partial_line = b""
        return [line.decode(errors="replace") for line in lines]

    def read_transcript_rows(
        self, transcript_harness: Harness, include_partial: bool
    ) -> list[Text]:
        """Return the printable transcript rows that no earlier call returned.

        With include_partial, every row is printable: the writer has exited.
        """
        lines = self.held_lines + self.read_lines(include_partial)
        printable_line_count = complete_line_count = len(lines)
        if not include_partial:
            printable_line_count, complete_line_count = transcript_harness.count_followed_lines(
                lines
            )
        rows = transcript_harness.render_transcript(lines[:printable_line_count])
        new_rows = rows[self.held_row_count :]
        self.held_lines = lines[complete_line_count:]
        self.held_row_count = len(
            transcript_harness.render_transcript(lines[complete_line_count:printable_line_count])
        )
        return new_rows


class RunRecord:
    """The journal events of the run record that the state names, read so far, indexed by node run.

    The record refuses a journal of an older format. read_events() appends the events the run
    wrote since; a follow calls it on every poll.
    """

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        no_run_error = _NotYetRecorded(f"no run in {directory}")
        state = read_state(directory)
        if state is None:
            raise no_run_error
        self.run_record = get_run_record(state)
        try:
            self.journal_reader = _LineReader(self.run_record / JOURNAL_FILE_NAME)
        except FileNotFoundError:
            raise no_run_error from None
        self.events: list[Event] = []
        self.start_events: dict[str, Event] = {}
        self.end_events: dict[str, Event] = {}
        # The stop or resume event that cut each node run: it follows the start without an end.
        self.cutting_events: dict[str, Event] = {}
        self.fallback_events: dict[str, Event] = {}
        self.outcome_request_events: dict[str, Event] = {}
        self.read_events()
        if self._read_state_of_run_record() is None or not self.events:
            raise no_run_error
        if "start" not in self.events[0]:
            raise self._build_older_format_error()

    def _build_older_format_error(self) -> RecordError:
        return RecordError(f"the run record in {self.directory} predates the current format")

    def read_events(self) -> None:
        """Append the events written since the last read; sample the lock first.

        The run writes its stop before it releases the lock, and a resume takes the lock
        before it writes its event. A read that brings events after a free lock samples again.
        Every read after the first reads the state first.
        """
        if self.events:
            self.read_run_state()
        while True:
            self.in_progress = is_run_lock_held(self.directory)
            new_events = [json.loads(line) for line in self.journal_reader.read_lines()]
            for event in new_events:
                if event["event"] == "start":
                    self.start_events[event["node"]] = event
                elif event["event"] == "end":
                    if "escalation" in event:
                        raise self._build_older_format_error()
                    self.end_events[event["node"]] = event
                elif event["event"] == "fallback":
                    self.fallback_events[event["node"]] = event
                elif event["event"] == "outcome_request":
                    self.outcome_request_events[event["node"]] = event
                elif event["event"] in ("stop", "resume"):
                    self.cutting_events.update(
                        (node_run_name, event)
                        for node_run_name in self.start_events
                        if node_run_name not in self.end_events
                        and node_run_name not in self.cutting_events
                    )
            self.events += new_events
            if self.in_progress or not new_events:
                return

    def poll(self) -> None:
        """Sleep one poll interval, then read."""
        time.sleep(POLL_INTERVAL)
        self.read_events()

    def check_interrupted(self) -> None:
        """Raise when the run exited without writing its stop event."""
        if not self.in_progress and not self.stop_event:
            raise RecordError("the run stopped without a stop event")

    def find_predecessor_name(self, node_run_name: str) -> str | None:
        """Return the node run whose end carried the agent session this node run resumed.

        Return the session identifier when no earlier end carries it, and None when the
        node run resumed no session.
        """
        start_event = self.start_events[node_run_name]
        session = start_event.get("session")
        if session is None:
            return None
        predecessor_names = [
            event["node"]
            for event in self.events[: self.events.index(start_event)]
            if event["event"] == "end" and event.get("session") == session
        ]
        return predecessor_names[-1] if predecessor_names else str(session)

    def find_transcript_harness(self, node_run_name: str, raw: bool) -> Harness | None:
        """Return the harness that renders a node run's stdout; None when it renders unchanged."""
        start_event = self.start_events[node_run_name]
        if raw or start_event["kind"] != "agent":
            return None
        return find_harness(start_event["harness"])

    def read_run_state(self) -> dict[str, Any]:
        """Return the state; raise `the run was replaced` when it does not name the run record."""
        state = self._read_state_of_run_record()
        if state is None:
            raise RecordError("the run was replaced")
        return state

    def _read_state_of_run_record(self) -> dict[str, Any] | None:
        """Return the state; None when the state is missing or names another run record."""
        state = read_state(self.directory)
        if state is None or get_run_record(state) != self.run_record:
            return None
        return state

    @property
    def stop_event(self) -> Event | None:
        """Return the stop event when the run has stopped."""
        last_event = self.events[-1]
        return last_event if last_event["event"] == "stop" else None

    @property
    def now(self) -> datetime | None:
        """Return the time a running duration ends at; None unless the run is in progress."""
        return datetime.now(UTC) if self.in_progress and not self.stop_event else None


def _wait_until_recorded[Recorded](read_recorded: Callable[[], Recorded]) -> Recorded:
    """Return read_recorded's result; on _NotYetRecorded, read again until the start wait ends."""
    deadline = time.monotonic() + _RUN_START_WAIT_SECONDS
    while True:
        try:
            return read_recorded()
        except _NotYetRecorded:
            if time.monotonic() >= deadline:
                raise
            time.sleep(POLL_INTERVAL)


def wait_for_run_record(directory: Path) -> RunRecord:
    """Read the run record of a run that may still be starting."""
    return _wait_until_recorded(lambda: RunRecord(directory))


def _wait_for_node_run(directory: Path, node_run_identifier: str) -> tuple[RunRecord, str]:
    """Return the run record and the node run the identifier names, once the run records them."""

    def read_node_run() -> tuple[RunRecord, str]:
        record = RunRecord(directory)
        return record, _resolve_node_run(node_run_identifier, record.start_events)

    return _wait_until_recorded(read_node_run)


def show_node(directory: Path, node_run_identifier: str, raw: bool) -> list[Line]:
    """Render one node run: a header, then the input, stdout, stderr, permission denials, outcome, and handoff."""
    record, node_run_name = _wait_for_node_run(directory, node_run_identifier)
    return _render_node_run(record, node_run_name, raw)


def follow_node(directory: Path, node_run_identifier: str, raw: bool) -> Iterator[Line]:
    """Yield the name, start, and input, the output as it arrives, then the end, permission denials, and the outcome.

    The node run's stdout renders as show_node renders it; its stderr lines yield as StderrLine.
    Only a Claude agent node run yields permission denials.
    For an ended or cut node run, yield show_node's lines.
    """
    record, node_run_name = _wait_for_node_run(directory, node_run_identifier)
    if (
        node_run_name in record.end_events
        or node_run_name in record.cutting_events
        or record.stop_event is not None
    ):
        yield from _render_node_run(record, node_run_name, raw)
        return
    start_event = record.start_events[node_run_name]
    yield from _render_header(record, node_run_name)
    yield Text()
    yield from _render_section("input", _render_input(record.events[0]["input"], start_event))
    yield _render_heading("stdout")
    output_readers = (
        None if start_event["kind"] == "map" else _open_first_spawn_outputs(record, node_run_name)
    )
    if output_readers is None:
        yield Text("(none: map node)", GREY)
    yield from _follow_node_run_output(record, node_run_name, output_readers, raw)
    now = record.now
    yield Text()
    yield from _render_status(record, node_run_name, now)
    yield Text()
    yield from _render_footer(record, node_run_name, now)


def _follow_node_run_output(
    record: RunRecord,
    node_run_name: str,
    output_readers: tuple[_LineReader, _LineReader] | None,
    raw: bool,
) -> Iterator[Line]:
    """Yield the node run output and the markers until the node run ends or the run stops."""
    transcript_harness = record.find_transcript_harness(node_run_name, raw)
    rendered_marker_count = 0
    while True:
        if output_readers is not None:
            marker_events = [event for _, event in _list_spawns(record, node_run_name) if event]
            for marker_event in marker_events[rendered_marker_count:]:
                yield from _render_new_output(output_readers, transcript_harness, True)
                yield _render_marker_text(marker_event, with_error=True)
                yield StderrLine(_render_marker_text(marker_event, with_error=False).plain + "\n")
                output_readers = _open_outputs_after_marker(record, node_run_name, marker_event)
            rendered_marker_count = len(marker_events)
        output_complete = node_run_name in record.end_events or record.stop_event is not None
        if output_readers is not None:
            yield from _render_new_output(output_readers, transcript_harness, output_complete)
        if output_complete:
            return
        record.check_interrupted()
        record.poll()


def _render_new_output(
    output_readers: tuple[_LineReader, _LineReader],
    transcript_harness: Harness | None,
    include_partial: bool,
) -> Iterator[Line]:
    """Yield the new stdout lines rendered, then the new stderr lines as one StderrLine."""
    stdout_reader, stderr_reader = output_readers
    if transcript_harness is not None:
        yield from stdout_reader.read_transcript_rows(transcript_harness, include_partial)
    else:
        yield from _render_output_lines(stdout_reader.read_lines(include_partial), None)
    stderr_lines = stderr_reader.read_lines(include_partial)
    if stderr_lines:
        yield StderrLine("\n".join(stderr_lines) + "\n")


def _render_node_run(record: RunRecord, node_run_name: str, raw: bool) -> list[Line]:
    start_event, now = record.start_events[node_run_name], record.now
    stdout_body: Sequence[Line]
    stderr_body: Sequence[Line]
    if start_event["kind"] == "map":
        stdout_body = stderr_body = [Text("(none: map node)", GREY)]
    else:
        stdout_body = _render_stream_body(
            record, node_run_name, "stdout", record.find_transcript_harness(node_run_name, raw)
        )
        stderr_body = _render_stream_body(record, node_run_name, "stderr", None)
    return [
        *_render_header(record, node_run_name),
        *_render_status(record, node_run_name, now),
        Text(),
        *_render_section("input", _render_input(record.events[0]["input"], start_event)),
        *_render_section("stdout", stdout_body),
        *_render_section("stderr", stderr_body),
        *_render_footer(record, node_run_name, now),
    ]


def _render_header(record: RunRecord, node_run_name: str) -> list[Text]:
    """Render the node run name, its start time, and the node run it resumed the session of."""
    start_event = record.start_events[node_run_name]
    resumed_suffix = format_resumed_suffix(record, node_run_name)
    return [
        Text(format_display_name(start_event), "bold"),
        Text(f"started  {_format_local_time(start_event['time'])}{resumed_suffix}", GREY),
    ]


def read_tone(event: Event) -> str:
    """Return the tone of an end or resume event; an event without `tone` reads as neutral."""
    return str(event.get("tone", "neutral"))


def find_map_node_run_of_kept_outcome(
    record: RunRecord, map_node_run_name: str, first_node: str
) -> str:
    """Return the map node run in which the kept branch of a map node run gave its outcome.

    It is the last map node run that started before the last node run of the branch.
    """
    map_name = parse_node_name(map_node_run_name)
    latest_map_node_run_name = outcome_map_node_run_name = ""
    for event in record.events[: record.events.index(record.start_events[map_node_run_name])]:
        if event["event"] != "start":
            continue
        if parse_node_name(event["node"]) == map_name:
            latest_map_node_run_name = event["node"]
        elif event.get("map") == map_name and read_first_node(event) == first_node:
            outcome_map_node_run_name = latest_map_node_run_name
    return outcome_map_node_run_name


def format_resumed_suffix(record: RunRecord, node_run_name: str) -> str:
    """Return `  resumed <predecessor>`; empty when the node run resumed no session."""
    predecessor_name = record.find_predecessor_name(node_run_name)
    return f"  resumed {predecessor_name}" if predecessor_name else ""


def _render_status(record: RunRecord, node_run_name: str, now: datetime | None) -> list[Text]:
    """Render the fallback, the end time, duration, cost, and session.

    Without an end: `running…`, or `interrupted` for a cut node run and in a run that holds no lock.
    """
    start_event, end_event = (
        record.start_events[node_run_name],
        record.end_events.get(node_run_name),
    )
    status_lines = []
    fallback_event = record.fallback_events.get(node_run_name)
    if fallback_event is not None:
        fallback_time = _format_local_time(fallback_event["time"])
        status_lines.append(Text(f"fallback {fallback_time}  {fallback_event['error']}", GREY))
    if end_event is None:
        status_text = (
            _format_interrupted_text(record, node_run_name)
            if now is None or node_run_name in record.cutting_events
            else f"running  {_format_elapsed(start_event, now)}…"
        )
        return [*status_lines, Text(status_text, GREY)]
    cost_line = f"cost     ${end_event['cost']:.2f}"
    if "spent_cost" in end_event:
        cost_line += f"  spent ${end_event['spent_cost']:.2f}"
    status_lines += [
        Text(
            f"ended    {_format_local_time(end_event['time'])}  {_format_event_duration(start_event, end_event)}",
            GREY,
        ),
        Text(cost_line, GREY),
    ]
    if "session" in end_event:
        status_lines.append(Text(f"session  {end_event['session']}", GREY))
    return status_lines


def _render_stream_body(
    record: RunRecord, node_run_name: str, stream: str, transcript_harness: Harness | None
) -> Sequence[Line]:
    """Return one stream of a node run whole: every spawn in spawn order, with the markers.

    A single spawn that wrote nothing renders as `(empty)`; of several spawns, one that wrote
    nothing renders as no line at all.
    """
    spawns = _list_spawns(record, node_run_name)
    body: list[Line] = []
    for spawn_file_prefix, marker_event in spawns:
        output = _open_output(record, node_run_name, stream, spawn_file_prefix)
        output_lines = output.read_lines(include_partial=True)
        if len(spawns) == 1 and not output_lines:
            return [Text("(empty)", GREY)]
        body.extend(_render_output_lines(output_lines, transcript_harness))
        if marker_event is not None:
            body.append(_render_marker_text(marker_event, with_error=stream == "stdout"))
    return body


def _render_permission_denials(record: RunRecord, node_run_name: str) -> list[Line]:
    """Render the permission denials of a Claude agent node run, in spawn order."""
    start_event = record.start_events[node_run_name]
    if start_event["kind"] != "agent" or start_event["harness"] != "claude":
        return []
    denial_rows: list[Line] = []
    for spawn_file_prefix, _ in _list_spawns(record, node_run_name):
        stdout = _open_output(record, node_run_name, "stdout", spawn_file_prefix)
        denial_rows.extend(claude.read_permission_denials(stdout.read_lines(include_partial=True)))
    return _render_section("permission denials", denial_rows)


def _render_footer(record: RunRecord, node_run_name: str, now: datetime | None) -> list[Line]:
    """Render the permission denials, outcome, and handoff sections."""
    end_event = record.end_events.get(node_run_name)
    return [
        *_render_permission_denials(record, node_run_name),
        *_render_section("outcome", _render_outcome(record, node_run_name, now)),
        *_render_section("handoff", split_lines(end_event["handoff"] if end_event else None)),
    ]


def show_journal(directory: Path, with_nodes: bool, raw: bool) -> list[Text]:
    """Render one line per journal event, then the untimestamped running or interrupted line.

    With `with_nodes`, every line starts with its origin. A node run's output precedes
    its end line; the output of a node run in progress precedes the last line.
    """
    renderer = _JournalRenderer(directory, with_nodes, raw)
    lines = list(renderer.render_lines(include_partial=True))
    if not renderer.record.stop_event:
        last_line = _render_last_line(renderer.record)
        lines.append(
            _render_origin(_WORKGRAPH_ORIGIN).append_text(last_line) if with_nodes else last_line
        )
    return lines


def follow_journal(directory: Path, with_nodes: bool, raw: bool, until_end: bool) -> Iterator[Text]:
    """Yield the journal lines as the run writes them; end after the stop line.

    With `until_end`, only a stop with reason end ends the follow, and it waits through an
    interruption for the resume.
    """
    renderer = _JournalRenderer(directory, with_nodes, raw)
    while True:
        yield from renderer.render_lines()
        stop_event = renderer.record.stop_event
        if stop_event and (stop_event["reason"] == "end" or not until_end):
            return
        if not until_end:
            renderer.record.check_interrupted()
        renderer.record.poll()


class _JournalRenderer:
    """Render the journal: one line per event, with the node run output under --with-nodes."""

    def __init__(self, directory: Path, with_nodes: bool, raw: bool) -> None:
        self.record = wait_for_run_record(directory)
        self.with_nodes = with_nodes
        self.raw = raw
        self.rendered_event_count = 0
        self.stopped_at_node = ""
        # The last rendered end event of each node by node name.
        self.last_end_events: dict[str, Event] = {}
        # The output readers of the node runs in progress, in start order.
        self.output_readers: dict[str, tuple[_LineReader, _LineReader]] = {}

    def render_lines(self, include_partial: bool = False) -> Iterator[Text]:
        """Render the new events, then the new output of the node runs in progress.

        The remaining output of a node run, a trailing partial line included, precedes its
        end line, or the resume or stop line that follows its interruption. With include_partial,
        a trailing partial line of a node run in progress renders as a line. The remaining
        output of a spawn precedes the marker line that follows it.
        """
        for event in self.record.events[self.rendered_event_count :]:
            if not self.with_nodes:
                yield self._render_row(event)
                continue
            match event["event"]:
                case "end":
                    closing_node_runs = [event["node"]]
                case "resume" | "stop":
                    closing_node_runs = list(self.output_readers)
                case "fallback" | "outcome_request":
                    yield from self._render_spawn_before_marker(event["node"], event)
                    closing_node_runs = []
                case _:
                    closing_node_runs = []
            for node_run_name in closing_node_runs:
                if node_run_name in self.output_readers:
                    yield from self._render_output(
                        node_run_name, self.output_readers[node_run_name], include_partial=True
                    )
                    del self.output_readers[node_run_name]
            yield _render_origin(_WORKGRAPH_ORIGIN).append_text(self._render_row(event))
            if event["event"] == "start" and event["kind"] != "map":
                self.output_readers[event["node"]] = _open_first_spawn_outputs(
                    self.record, event["node"]
                )
        self.rendered_event_count = len(self.record.events)
        for node_run_name, output_readers in self.output_readers.items():
            yield from self._render_output(node_run_name, output_readers, include_partial)

    def _render_spawn_before_marker(
        self, node_run_name: str, marker_event: Event
    ) -> Iterator[Text]:
        """Render the remaining output of the spawn before a marker, then hold the next spawn's files."""
        yield from self._render_output(
            node_run_name, self.output_readers[node_run_name], include_partial=True
        )
        self.output_readers[node_run_name] = _open_outputs_after_marker(
            self.record, node_run_name, marker_event
        )

    def _render_output(
        self,
        node_run_name: str,
        output_readers: tuple[_LineReader, _LineReader],
        include_partial: bool,
    ) -> Iterator[Text]:
        """Render the new lines of a node run's output: stdout, then stderr, each with its origin.

        With include_partial, a trailing partial line renders as a line.
        """
        stdout_reader, stderr_reader = output_readers
        origin = format_display_name(self.record.start_events[node_run_name])
        transcript_harness = self.record.find_transcript_harness(node_run_name, self.raw)
        if transcript_harness is not None:
            for transcript_row in stdout_reader.read_transcript_rows(
                transcript_harness, include_partial
            ):
                yield _render_origin(origin).append_text(transcript_row)
        else:
            for stdout_line in stdout_reader.read_lines(include_partial):
                yield _render_origin(origin).append(stdout_line)
        for stderr_line in stderr_reader.read_lines(include_partial):
            yield _render_origin(f"{origin} stderr").append(stderr_line)

    def _render_row(self, event: Event) -> Text:
        """Render one event as `<local time>  <event text>`."""
        record = self.record
        match event["event"]:
            case "run":
                event_text = Text(f'run: {event["workflow"]} "{event["input"]}"')
            case "start":
                resumed_suffix = format_resumed_suffix(record, event["node"])
                event_text = Text(f"{format_display_name(event)}: started{resumed_suffix}", GREY)
                event_text.append(_format_kept_branches(event))
            case "end":
                self.last_end_events[parse_node_name(event["node"])] = event
                event_text = _render_end_row_text(record, event)
            case "budget":
                event_text = self._render_budget_row_text(event)
            case "fallback" | "outcome_request":
                event_text = _render_marker_text(
                    event, with_error=True, prefix=f"{event['node']}: "
                )
            case "resume":
                event_text = _render_resume_row_text(event, self.stopped_at_node)
            case "stop":
                self.stopped_at_node = event["node"]
                park_text = event.get("question", event.get("steer"))
                event_text = format_stop_line(
                    event, event["reason"], park_text, event.get("sender")
                )
            case "mount_skipped":
                event_text = Text(f"mount '{event['mount']}' skipped: {event['source']} is missing")
            case "variable_skipped":
                event_text = Text(
                    f"variable {event['variable']} of '{event['entry']}' skipped:"
                    f" host variable {event['source']} is not set"
                )
            case "container_removed":
                event_text = Text(format_removed_container(event["container"], event["node_run"]))
            case "network_denied":
                event_text = Text(
                    f"node '{parse_node_name(event['node'])}': network denied {event['host']}:{event['port']}"
                )
            case _:
                raise RecordError(f"unknown event kind: {event['event']}")
        return Text().append(_format_time_column(event["time"]), GREY).append_text(event_text)

    def _render_budget_row_text(self, event: Event) -> Text:
        """Render a budget event: the target and changed values, or the node that did not start.

        The event of a branch names the node run whose end event precedes it, without its number.
        """
        name = event["node"]
        next_node = None
        if event.get("map"):
            end_event = self.last_end_events[name]
            name = parse_node_name(format_display_name(end_event))
            next_node = end_event["target"]
        if event["target"] is None:
            return Text(f"{name}: {event['budget']} reached, {next_node} not started", "yellow")
        event_text = Text(f"{name}: {event['budget']} → {event['target']}", "yellow")
        return event_text.append(_format_changed_values(event.get("changed_values", {})), GREY)


def _render_end_row_text(record: RunRecord, event: Event) -> Text:
    """Render an end event: outcome, duration, cost of an agent node run, head range, changed values."""
    event_text = Text(f"{format_display_name(event)}: ").append_text(
        _render_end_text(record, event["node"])
    )
    event_text.append(
        f"  {_format_event_duration(record.start_events[event['node']], event)}", GREY
    )
    if record.start_events[event["node"]]["kind"] == "agent" and "failure" not in event:
        event_text.append(f"  ${event['cost']:.2f}", GREY)
    start_head = record.start_events[event["node"]].get("head")
    end_head = event.get("head")
    if start_head and end_head and start_head != end_head:
        event_text.append(f"  {start_head[:7]}..{end_head[:7]}", GREY)
    event_text.append(_format_changed_values(event.get("changed_values", {})), GREY)
    return event_text


def _render_resume_row_text(event: Event, stopped_at_node: str) -> Text:
    """Render a resume event: outcome or decision and target, or `resumed`, then changed values."""
    outcome_name = event.get("outcome") or event.get("decision")
    if outcome_name:
        target_text = f" → {event['target']}" if "target" in event else ""
        event_text = Text(
            f"{event.get('node', stopped_at_node)}: {outcome_name}{target_text}",
            TONE_STYLES[read_tone(event)],
        )
    else:
        event_text = Text("resumed", GREY)
    event_text.append(_format_changed_values(event.get("changed_values", {})), GREY)
    return event_text


def _format_kept_branches(start_event: Event) -> str:
    """Return `  kept <branch>=<outcome>` or `  kept (none)`; empty without `kept_branches`."""
    kept_branches = start_event.get("kept_branches")
    if kept_branches is None:
        return ""
    branch_texts = [f"{first_node}={outcome}" for first_node, outcome in kept_branches.items()]
    return "  kept " + ("  ".join(branch_texts) or "(none)")


def _format_changed_values(changed_values: dict[str, float]) -> str:
    """Return `  <name>=<value>` for each changed value of an event."""
    return "".join(f"  {name}={value:g}" for name, value in changed_values.items())


def _list_spawns(record: RunRecord, node_run_name: str) -> list[tuple[str, Event | None]]:
    """Return the file prefix of each spawn and the event whose marker follows it, in spawn order."""
    earlier_spawns = [
        (spawn_file_prefix, marker_events[node_run_name])
        for spawn_file_prefix, marker_events in (
            ("resume.", record.fallback_events),
            ("no-outcome.", record.outcome_request_events),
        )
        if node_run_name in marker_events
    ]
    return [*earlier_spawns, ("", None)]


def _open_first_spawn_outputs(
    record: RunRecord, node_run_name: str
) -> tuple[_LineReader, _LineReader]:
    """Return the output readers of a node run's first spawn."""
    first_spawn_file_prefix, _ = _list_spawns(record, node_run_name)[0]
    return _open_outputs(record, node_run_name, first_spawn_file_prefix)


def _open_outputs_after_marker(
    record: RunRecord, node_run_name: str, marker_event: Event
) -> tuple[_LineReader, _LineReader]:
    """Return the output readers of the spawn that follows a marker."""
    spawns = _list_spawns(record, node_run_name)
    events_after_spawns = [event for _, event in spawns]
    next_spawn_file_prefix, _ = spawns[events_after_spawns.index(marker_event) + 1]
    return _open_outputs(record, node_run_name, next_spawn_file_prefix)


def _open_outputs(
    record: RunRecord, node_run_name: str, spawn_file_prefix: str
) -> tuple[_LineReader, _LineReader]:
    """Return the readers of the stdout and stderr of one spawn of a node run."""
    return (
        _open_output(record, node_run_name, "stdout", spawn_file_prefix),
        _open_output(record, node_run_name, "stderr", spawn_file_prefix),
    )


def _open_output(
    record: RunRecord, node_run_name: str, stream: str, spawn_file_prefix: str
) -> _LineReader:
    """Return the reader of one node run output file; a missing file is an error."""
    output_path = build_run_record_file_path(
        record.run_record, node_run_name, f"{spawn_file_prefix}{stream}"
    )
    try:
        return _LineReader(output_path)
    except FileNotFoundError:
        record.read_run_state()
        raise RecordError(f"no output file {output_path}") from None


def _format_time_column(journal_time: str) -> str:
    return f"{_format_local_time(journal_time)}  "


def _render_last_line(record: RunRecord) -> Text:
    """Render the untimestamped last line of a run without a stop: running, or interrupted."""
    run_state = record.read_run_state()
    last_line = (
        format_running_line(run_state, record.events)
        if record.in_progress
        else format_stop_line(run_state, "interrupted")
    )
    return Text(" " * len(_format_time_column(record.events[0]["time"]))).append_text(last_line)


def _render_origin(origin: str) -> Text:
    return Text(f"[{origin}] ", GREY)


def _resolve_node_run(node_run_identifier: str, start_events: dict[str, Event]) -> str:
    """Return the node run the identifier names.

    The identifier is either a node run name `<node>#<n>`, which must be in the record,
    or a node name `<node>`, which names the last node run of that node.
    Raise _NotYetRecorded when the record holds no such node run.
    """
    if node_run_identifier in start_events:
        return node_run_identifier
    _, separator, node_run_count = node_run_identifier.rpartition("#")
    if separator and node_run_count.isdigit():
        raise _NotYetRecorded(f"no node run '{node_run_identifier}'")
    node_runs = [name for name in start_events if parse_node_name(name) == node_run_identifier]
    if not node_runs:
        raise _NotYetRecorded(f"no node run of '{node_run_identifier}'")
    return node_runs[-1]


def _format_local_time(journal_time: str) -> str:
    """Return a journal time as local ISO 8601 with the offset."""
    return datetime.fromisoformat(journal_time).astimezone().isoformat(timespec="seconds")


def _format_event_duration(start_event: Event, end_event: Event) -> str:
    """Return the wall-clock between the two events as `12s`, `3m05s`, or `1h02m`."""
    return _format_elapsed(start_event, datetime.fromisoformat(end_event["time"]))


def _format_elapsed(start_event: Event, end_time: datetime) -> str:
    return format_duration((end_time - datetime.fromisoformat(start_event["time"])).total_seconds())


def _render_heading(title: str) -> Text:
    return Text(f"── {title} ──", GREY)


def _render_section(title: str, body: Sequence[Line]) -> list[Line]:
    return [_render_heading(title), *(body or [Text("(none)", GREY)]), Text()]


def _render_input(run_input: str, start_event: Event) -> list[Line]:
    """Return the run input, then the script path, the slots, and the handoff the start event records."""
    lines: list[Line] = [Text(run_input)]
    if "script" in start_event:
        lines += [Text(), Text("Script:", "bold"), Text(start_event["script"])]
    for slot, slot_text in start_event.get("store", {}).items():
        lines += [Text(), Text(f"Store {slot}:", "bold"), *split_lines(slot_text)]
    handoff = start_event["handoff"]
    if handoff:
        lines += [Text(), Text(f"Handoff from {handoff['source']}:", "bold")]
        lines += split_lines(handoff["text"])
    return lines


def _render_output_lines(
    lines: Sequence[str], transcript_harness: Harness | None
) -> Sequence[Line]:
    """Render output lines: a transcript, or the lines unchanged as one str ending in a newline."""
    if transcript_harness is not None:
        return transcript_harness.render_transcript(lines)
    return ["\n".join(lines) + "\n"] if lines else []


@dataclass(frozen=True)
class _BranchGroup:
    """What a map node run shows of one branch.

    events holds the events of the branch in the map node run, and it is empty for a kept branch and
    for a branch that waits. outcome is None for a branch that a reached budget stopped, and for a
    branch without an ending event in a map node run without an end. next_node is the node that the
    reached budget kept from starting.
    """

    first_node: str
    events: list[Event]
    outcome: str | None = None
    tone: str = "neutral"
    is_kept: bool = False
    reached_budget: str | None = None
    next_node: str | None = None


def _list_branch_groups(events: Sequence[Event], map_node_run_name: str) -> list[_BranchGroup]:
    """Return the groups of the map node run: kept branches, waiting branches, then the others."""
    map_name = parse_node_name(map_node_run_name)
    map_node_run_events = {
        event["event"]: event for event in events if event.get("node") == map_node_run_name
    }
    start_event, end_event = map_node_run_events["start"], map_node_run_events.get("end")
    start_index = events.index(start_event)
    next_start_index = next(
        (
            index
            for index in range(start_index + 1, len(events))
            if events[index]["event"] == "start"
            and parse_node_name(events[index]["node"]) == map_name
        ),
        len(events),
    )
    earlier_events_by_branch = group_fan_out_events(events[: start_index + 1], map_name)
    run_events_by_branch = group_fan_out_events(events[start_index:next_start_index], map_name)
    kept_outcomes = start_event.get("kept_branches", {})
    kept_groups = []
    for first_node, outcome in kept_outcomes.items():
        ending_event = find_branch_ending_event(earlier_events_by_branch.get(first_node, []))
        tone = read_tone(ending_event or {})
        kept_groups.append(_BranchGroup(first_node, [], outcome, tone, is_kept=True))
    waiting_groups = []
    # The groups of the branches that wait follow the journal order of their budget events.
    if end_event is None or "outcome" not in end_event:
        for event in events[:start_index]:
            first_node = event.get("branch", "")
            if (
                event["event"] == "budget"
                and event["target"] is None
                and event is earlier_events_by_branch.get(first_node, [None])[-1]
                and first_node not in kept_outcomes
                and first_node not in run_events_by_branch
            ):
                waiting_group = _BranchGroup(
                    first_node,
                    [],
                    reached_budget=event["budget"],
                    next_node=earlier_events_by_branch[first_node][-2]["target"],
                )
                waiting_groups.append(waiting_group)
    started_groups = [
        _build_branch_group(first_node, branch_events, end_event is not None)
        for first_node, branch_events in run_events_by_branch.items()
    ]
    return [*kept_groups, *waiting_groups, *started_groups]


def _build_branch_group(
    first_node: str, branch_events: list[Event], has_map_node_run_ended: bool
) -> _BranchGroup:
    """Build the group of a branch from its events, the last of which decides what it shows."""
    reached_budget, outcome = read_branch_end(branch_events, has_map_node_run_ended)
    if reached_budget is not None:
        return _BranchGroup(
            first_node,
            branch_events,
            reached_budget=reached_budget,
            next_node=branch_events[-2]["target"],
        )
    ending_event = find_branch_ending_event(branch_events) or {}
    tone = "failure" if outcome == FAILURE else read_tone(ending_event)
    return _BranchGroup(first_node, branch_events, outcome, tone)


def format_running_branch_lines(journal: Sequence[Event]) -> list[str]:
    """Return one line per branch of the map node run that the running line names, else none."""
    running_event = find_running_event(journal)
    if running_event.get("kind") != "map":
        return []
    now = datetime.now(UTC)
    return [
        f"branch {group.first_node}: {_describe_running_branch(group, now)}"
        for group in _list_branch_groups(journal, running_event["node"])
    ]


def _describe_running_branch(group: _BranchGroup, now: datetime) -> str:
    """Return what the branch waits for, how it ended, or the node run that it runs."""
    if group.reached_budget is not None:
        return format_budget_stop(group.reached_budget)
    if group.outcome is not None:
        return group.outcome
    last_event = group.events[-1]
    if last_event["event"] == "start":
        return f"running {last_event['node']} {_format_elapsed(last_event, now)}…"
    return "running"


def _render_group_line(
    record: RunRecord, map_node_run_name: str, group: _BranchGroup, now: datetime | None
) -> Text:
    """Render the first line of a group: the branch, then its outcome, its reached budget, "running",
    or "interrupted".
    """
    group_line = Text(f"  {group.first_node}: ")
    if group.reached_budget is not None:
        budget_text = f"{group.reached_budget} reached, {group.next_node} not started"
        group_line.append(budget_text, "yellow")
    elif group.outcome is not None:
        group_line.append(group.outcome, TONE_STYLES[group.tone])
    elif now is None or map_node_run_name in record.cutting_events:
        group_line.append("interrupted", "bold")
    else:
        group_line.append("running", "bold")
    if group.is_kept:
        kept_from = find_map_node_run_of_kept_outcome(record, map_node_run_name, group.first_node)
        group_line.append(f"  kept from {kept_from}", GREY)
    return group_line


def _render_branch_node_run(record: RunRecord, start_event: Event, now: datetime | None) -> Text:
    """Render the line of a node run of a group: its name, end text, and duration."""
    node_run_name = start_event["node"]
    node_run_line = Text(f"    {node_run_name}  ").append_text(
        _render_outcome_text(record, node_run_name, now)
    )
    if node_run_name in record.end_events:
        end_event = record.end_events[node_run_name]
        node_run_line.append(f"  {_format_event_duration(start_event, end_event)}", GREY)
    return node_run_line


def _render_outcome(record: RunRecord, node_run_name: str, now: datetime | None) -> list[Line]:
    """Render the end text and changed values; a map node run adds one group per branch."""
    outcome_text = _render_outcome_text(record, node_run_name, now)
    changed_values = record.end_events.get(node_run_name, {}).get("changed_values", {})
    outcome_text.append(_format_changed_values(changed_values), GREY)
    outcome_lines: list[Line] = [outcome_text]
    if record.start_events[node_run_name]["kind"] == "map":
        for group in _list_branch_groups(record.events, node_run_name):
            outcome_lines.append(_render_group_line(record, node_run_name, group, now))
            outcome_lines.extend(
                _render_branch_node_run(record, event, now)
                for event in group.events
                if event["event"] == "start"
            )
    return outcome_lines


def _render_outcome_text(record: RunRecord, node_run_name: str, now: datetime | None) -> Text:
    """Render the end text.

    Without an end: `running <running time>…`, or `interrupted` for a cut node run and without a lock.
    """
    if node_run_name in record.end_events:
        return _render_end_text(record, node_run_name)
    return Text(
        _format_interrupted_text(record, node_run_name)
        if now is None or node_run_name in record.cutting_events
        else f"running {_format_elapsed(record.start_events[node_run_name], now)}…",
        "bold",
    )


def _format_interrupted_text(record: RunRecord, node_run_name: str) -> str:
    """Return `interrupted  <duration>` for a node run a stop cut, else `interrupted`."""
    cutting_event = record.cutting_events.get(node_run_name)
    if cutting_event is None or cutting_event["event"] != "stop":
        return "interrupted"
    duration = _format_event_duration(record.start_events[node_run_name], cutting_event)
    return f"interrupted  {duration}"


def _render_marker_text(marker_event: Event, with_error: bool, prefix: str = "") -> Text:
    """Render the marker of a `fallback` or `outcome_request` event; with_error appends its error."""
    marker_text = Text(f"{prefix}{_MARKER_TEXT_BY_EVENT_KIND[marker_event['event']]}", "yellow")
    if with_error:
        marker_text.append(f"  {marker_event['error']}", GREY)
    return marker_text


def _render_end_text(record: RunRecord, node_run_name: str) -> Text:
    """Render the outcome and target in the color of the tone of the outcome, a failure in red.

    The lines of the failure of a map node run join with `; `.
    """
    end_event = record.end_events[node_run_name]
    if "failure" in end_event:
        failure = end_event["failure"]
        if record.start_events[node_run_name]["kind"] == "map":
            failure = "; ".join(failure.splitlines())
        return Text(f"failure: {failure}", "red")
    outcome = str(end_event["outcome"])
    text = f"{outcome} → {end_event['target']}" if end_event["target"] else outcome
    return Text(text, TONE_STYLES[read_tone(end_event)])

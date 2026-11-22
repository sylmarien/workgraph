# Commands

- `workgraph --version` — print the installed workgraph version.
- `workgraph run <workflow> "<input>"` — run a workflow in the current
  directory. The input is free text, typically an issue ref like `#12`.
  `run` refuses a directory that holds a stopped run: it prints
  `a run is stopped at <node>; resume it, or pass --discard to start a new run`
  on stderr, exits 1, and keeps the record. A malformed state file makes `run`
  refuse the same way, with the `malformed run state at <path>: <reason>` line.
  `--discard` wipes that record and starts a new run. `run` reads the
  [user configuration file](user-configuration.md) before it takes the lock.
  With sandboxing `"podman"`, `run` applies the podman check before the lock
  and the start check inside the lock; see [Sandboxing](sandboxing.md#start-check).
- `workgraph resume` — resume the stopped run in the current directory at the
  node where it stopped. `--decision accept|reject` delivers a decision to a
  parked run. `reject` requires `--feedback "<text>"`; `accept` does not
  take it. `--add-time <duration>` grants the run more time (see
  [Time budget](workflow-files.md#time-budget)); `--add-cost <usd>` grants
  it more cost (see [Cost budget](workflow-files.md#cost-budget)).
  `--instruction "<text>"` attaches free text to the resume. It works on
  every resume: with `--decision accept`, with `--decision reject --feedback`,
  and with `--add-time` and `--add-cost`. A new instruction replaces a stored
  one, and a resume without the option keeps it. `resume` refuses
  `--instruction` when the transition of the decision targets `END`: it prints
  `the <decision> transition of gate '<gate>' targets END; drop --instruction`
  on stderr, exits 1, and changes nothing. `resume` reads the
  [user configuration file](user-configuration.md) before it takes the lock.
  With sandboxing `"podman"`, `resume` applies the podman check before the
  lock and the start check inside the lock; see
  [Sandboxing](sandboxing.md#start-check).
- `workgraph status` — report the run in the current directory. Without a
  run: `no run in <dir>` on stderr, exit 1. With a malformed run state:
  `malformed run state at <path>: <reason>` on stderr, exit 1. The first
  line is one of:
  - the stop line (see below) when the journal ends on a stop;
  - `running <node run> <elapsed>…` with the spent suffix of the stop line
    while the run is in progress; a fanned-out node run reads
    `<map>/<node run>`;
  - `interrupted at <node> · …` when no run holds the lock and the journal has no
    stop.

  A stopped or interrupted run then prints:
  - the stop message when the run recorded one;
  - the review material for a parked run;
  - the spent time and each effective time limit;
  - the spent cost and the effective cost limit when the workflow declares
    one.
- `workgraph show-node <node>#<n>` — review one node run of the run in the
  current directory; `<node>` alone names the node's last node run. The
  command reads only the run record and needs no workflow file, with and
  without `--follow`. Times are local ISO 8601. Every header label pads to
  the width of `started  `, so `fallback` is followed by one space and
  `session` by two. The header lists, in order:
  - the start time, then `resumed <predecessor>` when the node run resumed an
    agent session;
  - `fallback <time>  <error>` when the node run fell back to a fresh spawn;
  - the end time and duration, or the running time of a node run in progress;
    `interrupted  <duration>`, the duration running up to the stop that cut the
    node run, or `interrupted` alone when a resume cut it or the node run has
    no end in a run that holds no lock;
  - the cost and the spent cost;
  - `session <id>` for an agent node run that ended with a session.

  The sections follow:
  - `input`: the run input, the script path of a script node run, the
    delivered slots, and the delivered handoff.
  - `stdout` and `stderr`: the node run output. Agent stdout renders as a
    transcript; `--raw` prints the harness's JSONL lines instead. Each row of
    a sub-agent of a Claude node run starts with two spaces, at any depth.
    This holds for a sub-agent of Claude Code 2.1.211, a nested sub-agent of
    2.1.219, and a forked skill and its sub-agents of 2.1.275. A Codex node
    run renders each web search of Codex CLI 0.156.0 as
    `▸ web_search: <query>`. After a fallback each section holds the resumed
    spawn's output, the marker `FALLBACK → fresh spawn` (with the error on
    `stdout`), then the fresh spawn's output; `--raw` applies to both spawns.
  - `permission denials`: for a Claude node run, one row
    `<tool_name>: <summary>` per permission denial of each `result` event, in
    stdout order. After a fallback, the denials of the resumed spawn come
    first. The section reads `(none)` without a denial and prints with
    `--raw`. Claude Code 2.1.269 reports the denials of a path rule. Other
    node runs print no such section.
  - `outcome`: `<outcome> → <target>`; a map node run lists its children.
  - `handoff`: the emitted handoff.

  The command waits up to 10 s for the start event of the node run it names,
  with and without `--follow`. It reads the run record every 0.5 s and prints
  nothing while it waits. A run record that holds that start event prints at
  once. After the 10 s it prints `no run in <dir>`, `no node run of '<node>'`,
  or `no node run '<node>#<n>'`. Every other error prints at once.

  Each error prints its message on stderr and exits 1:
  - `no run in <dir>`
  - `no node run of '<node>'`
  - `no node run '<node>#<n>'`
  - `no output file <path>`
  - `the run record in <dir> predates the current format`, when the `run`
    event has no `start`

  `--follow` keeps the view current while the run writes. `show-node
  --follow` prints, in order:
  - the name, the start time, and the `input` section;
  - the node run's stdout on stdout and its stderr on stderr, as complete
    lines arrive;
  - the `fallback`, end time, duration, cost, and `session` lines, then the
    `permission denials`, `outcome`, and `handoff` sections, at the node run's
    end.

  For an ended node run, a cut node run, or a run that has stopped, `show-node
  --follow` prints the output of `show-node` and ends.

  At a fallback the marker `FALLBACK → fresh spawn  <error>` prints on stdout
  and `FALLBACK → fresh spawn` on stderr, and the fresh spawn's output
  follows. A follow attached after the fallback prints the resumed spawn's
  output and the markers first.
- `workgraph show-journal` — list the events of the run in the current
  directory, one line per event, each starting with the local ISO 8601 time.
  The command reads only the run record and needs no workflow file, with
  `--graph` and with `--follow`. The lines are:
  - `run: <workflow> "<input>"`
  - `mount '<name>' skipped: <source> is missing`
  - `<node run>: started`, then `resumed <predecessor>` when the node run
    resumed an agent session. The predecessor is the node run whose end
    carried that session, or the session identifier when no end did.
  - `<node run>: <outcome> → <target>  <duration>`, then `$<cost>` for an
    agent node run; `<node run>: failure: <message>  <duration>`. Both end
    on `<start head>..<end head>`, seven characters each, when the node run's
    `start` and `end` events both carry `head` and the two differ.
  - `<node>: LIMIT → <target>`
  - `<node run>: FALLBACK → fresh spawn  <error>` when a resumed spawn exits
    non-zero
  - `<gate>: accept` or `<gate>: reject`, or `resumed`; then `+<time>` and
    `+$<cost>` for the grants
  - the stop line

  A fanned-out node run reads `<map>/<node run>`. A run without a stop ends on an untimestamped line:
  `running <node run> <elapsed>… · spent <t>` while the run is in progress,
  `interrupted at <node> · …` otherwise.
  `--with-nodes` prints a node run's stdout and stderr before its end line,
  the output of every node run in progress before the untimestamped last
  line, and prefixes every line with its origin:
  - `[workgraph#] ` for a journal event
  - `[<node run>] ` for a stdout line
  - `[<node run> stderr] ` for a stderr line

  A node run that fell back prints the resumed spawn's stdout and stderr
  before its `FALLBACK → fresh spawn` marker. The fresh spawn's output
  follows the marker. The lines and their order are the same with and
  without `--follow`, and whenever the follow attached.

  The command waits up to 10 s for a journal that holds the `run` event, with
  every flag (`--with-nodes`, `--raw`, `--follow`, `--until-end`, `--graph`).
  It reads the run record every 0.5 s and prints nothing while it waits. A run
  record that holds the `run` event prints at once. After the 10 s it prints
  `no run in <dir>`. Every other error prints at once.

  Agent stdout renders as a transcript unless `--raw`. Each error prints its
  message on stderr and exits 1:
  - `no run in <dir>`
  - `no output file <path>`, under `--with-nodes` when a node run output file
    is gone
  - `the run record in <dir> predates the current format`, when the `run`
    event has no `start`
  - `malformed run state at <path>: <reason>`, when the run has no stop event
    and its run state is not a JSON object with string `workflow` and `node`

  `--follow` keeps the view current while the run writes. `show-journal
  --follow` prints, in order:
  - the events so far, without the untimestamped last line;
  - every event as it arrives;
  - the stop line, which ends the follow.

  `--until-end` follows through every stop but `END`:
  - the follow waits at a park, another stop, or an interruption;
  - it prints the resume line when the run resumes;
  - it ends at `END`.

  `--with-nodes --follow` prints the output of every node run in progress
  as it arrives.

  `--graph` draws the run's path as a vertical chain instead of the event
  lines: a header `run: <workflow> "<input>" · spent <t> · $<c> · <state>`
  (`$<c>` only when non-zero), then one row per node run in journal order
  with its glyph, name, duration, and `$<cost>` for an agent node run, the
  outcome on an edge row `│ <outcome>`, and fan-outs to the right, one child
  per row. Glyphs: `◇` ended agent node run, `✓` coded pass, `✗` coded fail
  or failure, `◆` current, `↻` resumed agent node run, in progress or ended,
  `⬡` gate, `┆ <node> → LIMIT` diversion, `⚠` escalation or budget. `⚠` also
  marks the map node run of an escalated fan-out, which has no outcome edge
  row. After a fallback the row draws `◆`, then `◇` at the node run's end.
  The row of a resumed node run carries `resumed <predecessor>`, and a row
  that fell back carries `fallback` after it. Both follow the duration and
  the cost, and precede the outcome of a fanned-out row. The chain ends on
  `END`, `✗ failure: <message>`, or `⚠ <reason> at <node>`. A cut node run
  draws `◇`, or `↻` when it resumed a session and did not fall back, with its
  duration up to the stop that cut it, no cost, and no edge row; a resume that
  cut it leaves no duration. The header lists under `running` only node runs
  that are neither ended nor cut. The header's
  spent time and cost are those of the last event that records them. While a
  process holds the lock, the spent time adds the elapsed time of the node
  run in progress. A record with no such event shows `spent 0s`.
  `--graph --follow` needs a terminal and redraws the chain in place every
  0.1 s, the current glyph fading on a 2 s sine period, until the run stops;
  the last frame shows the final state.
- `workgraph viz <workflow>` — print the workflow graph. `--unicode`
  (default), `--ascii`, or `--mermaid` for the mermaid source. The unicode and
  ascii styles widen the diagram to the terminal width. `--theme <name>` picks
  one of termaid's color themes; `--help` lists them.
- `workgraph list-workflows` — list every workflow `run` resolves, sorted by
  name. Each entry starts with a header line: the name, two spaces, and the
  source. The body lines follow, indented by four spaces, and hold the
  workflow's `description` without its surrounding whitespace. The source is
  `project` for the invocation directory, `home` for the home directory, and
  `bundled` for the package. A name appears once, and its entry describes the
  file `run` uses. A file that fails to load appears with the body line
  `error: <message>`. The command exits 0, including when an entry shows an
  error.

A follow polls the run record every 0.5 s and never writes to it. For a
stopped run without `--until-end`, or for an ended node run, it prints the
same output as the command without `--follow`. It exits 0 at its end, and
130 on Ctrl-C. Two conditions end it with a message on stderr and exit 1:
- `the run stopped without a stop event`: the run's process exited between
  events.
- `the run was replaced`: the journal shrank or is gone; a new `run` wiped
  the record.

Every subcommand takes `--directory <dir>` ahead of it:
`workgraph --directory <dir> run <workflow> "<input>"`. The flag separates
resolution from execution:

- `workgraph` resolves the workflow TOML and the agent definitions from the
  invocation directory.
- Nodes execute in `<dir>`, and the run record is stored there:
  - `.workgraph/run/state.json`: the run state.
  - `.workgraph/run/journal.jsonl`: the journal, one JSON event per line.
  - `.workgraph/run/<node>#<n>.stdout` and `.stderr`: the output of every
    command and agent node run, `n` counting the node's node runs from 1.
  - `.workgraph/run/<node>#<n>.prompt`: the prompt that the last spawn of an
    agent node run reads on stdin.
  - `.workgraph/run/<node>#<n>.schema.json`: the outcome schema that every
    spawn of a Codex agent node run reads through `--output-schema`.
  - `.workgraph/run/<node>#<n>.resume.stdout` and `.resume.stderr`: the output
    of a resumed spawn, present only after a fallback (see
    [Agent sessions](workflow-files.md#agent-sessions)).

  `run` wipes `.workgraph/run/` when its previous run reached `END`, and the
  record of a stopped run only with `--discard`; `resume` appends to it.
  The run holds a lock on `.workgraph/run.lock` while it is in progress. The
  file stays on disk after the run.
- `resume` reads the state from `<dir>` and re-resolves the workflow from the
  invocation directory, so a run resumes from the directory it was started
  from.
- `viz` and `list-workflows` accept the flag and ignore it: they only resolve
  files.

Without the flag, both directories are the current directory. `workgraph`
can therefore run one directory's workflows in another directory.

A run prints one line per node run: `<node>: <outcome>`, `<node>: failure`, or
`<map>: escalation` for a map node run that ends with the escalation of a
fanned-out node.
A fanned-out node prints as `<map>/<node>: <outcome>`, in completion order.
The output ends on the stop line:

- `END`, `parked at <gate>: <question>`, `failure at <node>`,
  `escalation at <node>`, `budget at <node>`, or `interrupted at <node>`;
- then ` · spent <t>`;
- then ` · $<c>` when the spent cost is non-zero.

The line is colored on a terminal and plain when piped. Exit codes:

- `0` — the run reached `END`.
- `1` — usage error, invalid workflow, an invalid
  [user configuration file](user-configuration.md#validation), a run already
  in progress, a stopped run in the directory, nothing to resume, or a
  malformed run state.
- `2` — failure: a node run ended without an outcome. The error names the
  node and the failure kind.
- `3` — escalation: a node hit its visit limit and has no `LIMIT` transition,
  or the outcome of a node run routes to `ESCALATE`. The stop message is the
  error.
- `4` — park: a gate node waits for a decision. The output is the progress
  line `<gate>: parked`, the stop line with the gate question, then the
  review material.
- `5` — budget stop: the spent time or the spent cost reached a limit of a
  budget. The output is the progress line `<node>: budget` and the stop
  line; the error names the limit.
- `130` — interrupted: Ctrl+C, SIGTERM, or SIGHUP during a node run. A run
  started under `nohup` ignores SIGHUP. The run
  kills the process group and every descendant of every spawn in progress.
  It records a stop with reason `interrupted` and adds the node run's time
  to the spent time.
  `resume` enters the node.

When `CODEX_THREAD_ID` is set and not empty, `run` and `resume` send one
notice to that Codex thread after they write every other line, for every exit
code above. workgraph runs
`<harness command of Codex> queue --thread <CODEX_THREAD_ID> --message <notice>`
with no shell, in the target directory, on the host with every sandboxing
value. The [harness command](user-configuration.md#harnesses) comes from the
user configuration file. workgraph discards the output of the process and waits
at most 30 seconds for it. Then the command exits with its exit code.

- The notice is `workgraph notice: <command> exited with code <exit code> in
  <directory>`. `<command>` is `run` or `resume`, and `<directory>` is the
  absolute path of the target directory. Example:
  `workgraph notice: run exited with code 1 in /home/user/project`.
- When the command printed a stop line, the notice ends with
  `; stop line: <stop line>`, where `<stop line>` is the plain text of the
  stop line. Example:
  `workgraph notice: run exited with code 4 in /home/user/project; stop line: parked at approve: Ship it? · spent 4m05s`.
- A failed call writes one line on stderr, after every other line of the
  command:
  - `warning: the Codex notice failed: <error text of the operating system>`
    when the process cannot start.
  - `warning: the Codex notice failed: codex queue exited with code <code>`
    when the process exits with a non-zero code.
  - `warning: the Codex notice failed: codex queue ran longer than 30 s` when
    the process runs longer than 30 seconds. workgraph kills it.
- A failed call changes neither the exit code nor the run record, and
  workgraph does not retry it.
- No other command sends a notice, and a usage error sends none.

`workgraph resume` restarts a stopped run; a run that reached `END` cannot
be resumed. What the resume does depends on the stop:

- After a failure, an escalation, a budget stop, or an interrupt, the run
  enters the stopped node. After the escalation of a fanned-out node, the
  stopped node is the map node, and the run fans out again.
- After a park, `--decision accept|reject` prints `<gate>: <decision>` and
  follows the matching transition without re-running the gate.

The resume delivers the instruction to the node run it starts. The run state
keeps the instruction until the run follows the transition of a node run's
outcome:

- A command node run that ends with `pass` passes the instruction to the next
  node run, unless its `pass` targets `END`.
- The run drops the instruction when it follows the transition of any other
  outcome, and when the `pass` of a command node run targets `END`.
- A failure, an escalation, a budget stop, a park, an interrupt, and a `LIMIT`
  diversion keep the instruction. The node run that the next resume or the
  diversion starts receives it.

The first entry of every resume is a grace entry: it does not count toward
the visit limit. A grace entry into an agent node resumes the node's latest
agent session. A run at or past a limit of a budget resumes only with a
grant (`--add-time`, `--add-cost`); otherwise `resume` refuses (exit 1) and
changes nothing.

# Commands

- `workgraph --version` — print the installed workgraph version.
- `workgraph run <workflow> "<input>"` — run a workflow in the current
  directory. The input is free text, typically an issue ref like `#12`.
  `run` refuses a directory that holds a stopped run: it prints
  `a run is stopped at <node>; resume it, or pass --discard to start a new run`
  on stderr, exits 1, and keeps the run state directory. A malformed state file
  makes `run` refuse the same way, with the
  `malformed run state at <path>: <reason>` line. A refused `run` creates no
  run record. `--discard` wipes the run state directory and starts a new run.
  Before it reads the configuration files, `run` checks the argument lists of
  the agent nodes. When the directory is in no git repository and such a list
  holds a [path placeholder](workflow-files.md#path-placeholders), `run` prints
  `<workflow>: node '<node>': '<placeholder>' has no value, because the target directory is in no git repository`
  on stderr, exits 1, and creates no run record. The run state directory stays
  unchanged.
  `run` takes the lock, runs the
  [prepare command](configuration.md#prepare-command), then reads the
  [configuration files](configuration.md) of the target level, the invocation
  level, and the home level.
  With sandboxing `"podman"`, `run` applies the podman check and the start check
  inside the lock; see [Sandboxing](sandboxing.md#start-check).
  With sandboxing `"podman"`, `run` then removes the leftover containers of the
  directory inside the lock; see
  [Sandboxing](sandboxing.md#leftover-containers).
- `workgraph resume` — resume the stopped run in the current directory at the
  node where it stopped. `--decision <name>` delivers a decision to a run
  parked at a gate node. The workflow file names the decisions of the gate
  node. A decision with `feedback = true`, such as the default `reject`,
  requires `--feedback "<text>"`, and every other decision refuses it (see
  [Refusals of a decision](#refusals-of-a-decision)). `--add`, `--sub`, and
  `--set` change the limits, the variables, the
  visit counts, and the visit budgets of the run (see
  [Resume options](#resume-options)). `--interactive [<node>]` starts an
  interactive harness session that opens the agent session of the stopped run,
  and `--interactive [<node>] --print-command` prints the shell line that opens
  it. `<node>` names the node of that agent session. Both leave the run stopped
  (see [Take-over](#take-over)).
  `--outcome <outcome>` and `--handoff "<text>"` give the outcome of the agent
  node that the resume would enter, without a node run of that node (see
  [Outcome of an agent node](#outcome-of-an-agent-node)).
  `--instruction "<text>"` attaches free text to the resume. It works on
  every resume: with every decision, with `--outcome`, and with `--add`,
  `--sub`, and `--set`. A new instruction
  replaces a stored one, and a resume without the option keeps it. A resume with
  `--outcome` drops a stored instruction. `resume` refuses `--instruction` when
  the decision or the outcome routes to `END`, by its target string or by its
  chosen [transition entry](workflow-files.md#transition-entries): it prints
  `the <decision> transition of gate '<gate>' targets END; drop --instruction`
  or
  `the <outcome> transition of node '<node>' targets END; drop --instruction`
  on stderr, exits 1, and changes nothing. After `resume` loads the workflow, it
  checks that the workflow file declares each node that the run state names, in
  this order: the node where the run stopped, the sender of a park at a steer
  node, and the `CONTINUE` node of a
  [budget transition](workflow-files.md#budget-transitions). For the first node
  that the file does not declare, `resume` prints
  `<workflow>: the workflow declares no node '<node>', which the stopped run needs; restore the node in the workflow file`
  on stderr, exits 1, and changes neither the state file, nor the journal, nor
  the copy of the workflow file in the run record. `resume` then checks the
  argument lists of the agent nodes. When the directory is in no git
  repository and such a list holds a
  [path placeholder](workflow-files.md#path-placeholders), `resume` prints
  `<workflow>: node '<node>': '<placeholder>' has no value, because the target directory is in no git repository`
  on stderr, exits 1, and changes nothing: the journal holds no resume event,
  and the state file stays unchanged. `resume` takes the lock, runs the
  [prepare command](configuration.md#prepare-command), then reads the
  [configuration files](configuration.md) of the target level, the invocation
  level, and the home level.
  With sandboxing `"podman"`, `resume` applies the podman check and the start
  check inside the lock; see
  [Sandboxing](sandboxing.md#start-check). With sandboxing `"podman"`, `resume`
  then removes the leftover containers of the directory inside the lock; see
  [Sandboxing](sandboxing.md#leftover-containers).
- `workgraph status` — report the run in the current directory. Without a
  run: `no run in <dir>` on stderr, exit 1. With a malformed run state:
  `malformed run state at <path>: <reason>` on stderr, exit 1. The first
  line is one of:
  - the stop line (see below) when the journal ends on a `stop` event, also
    while a process holds the lock;
  - `running <node run> <elapsed>…` with the spent suffix of the stop line
    when the journal ends on another event and a process holds the lock. During
    a fan-out, `<node run>` is the map node run, and one line per branch follows
    in the order of the groups of `show-node`: `branch <first node>: `, then
    `running <node run> <elapsed>…`, `running` between two node runs, the
    outcome, `FAILURE`, or `stopped by <budget>`;
  - `interrupted at <node> · …` when the journal ends on another event and no
    process holds the lock.

  A plain `resume` shows the previous stop until it writes its `resume` event.

  The running line and the stop line of a run that reached `END` need no
  workflow file. For another stopped or interrupted run, `status` reads the
  workflow file. When the run state names a node that the file does not
  declare, `status` prints
  `<workflow>: the workflow declares no node '<node>', which the stopped run needs; restore the node in the workflow file`
  on stderr, as `resume` does, and exits 1.

  A stopped or interrupted run then prints:
  - the stop message when the run recorded one;
  - at a stop where `resume` would enter a map node, one line per branch in
    `map` order: `branch <first node>: <outcome>` for a branch that keeps its
    outcome, and `branch <first node>: <why>, resume starts <node>` for every
    other branch. `<why>` is `not started`, `interrupted`, `FAILURE`,
    `stopped by <budget>`, or the outcome of a branch that runs again;
  - `take-over: <nodes>` after these lines, when
    [`resume --interactive <node>`](#take-over) accepts a node: the nodes that
    it accepts, in `map` order, separated by `, `;
  - `decisions: <decisions>` for a run parked at a gate node: the names of the
    decisions in the order of the outcome entries, separated by `, `, with
    ` (--feedback)` after each decision with `feedback = true`. `status` reads
    the decisions from the workflow file at the time of the command, and it
    prints no such line when that file declares the node as another kind;
  - the review material for a run parked at a gate node or a steer node;
  - the spent time and each current time limit;
  - the spent cost and the current cost limit when the run has one;
  - `variable <name>: <value>` for each variable of the run;
  - `visit budget <node>: <count> of <value>` for each
    [visit budget](workflow-files.md#visit-budget) of the run, with the visit
    count of the node.
- `workgraph show-node <node>#<n>` — review one node run of the run in the
  current directory; `<node>` alone names the node's last node run. The
  command reads only the state and the run record and needs no workflow file,
  with and without `--follow`. The first line is the name of the node run, as
  `show-journal` prints it. Times are local ISO 8601. Every header label pads to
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
    a sub-agent of a Claude or Amp node run starts with two spaces, at any
    depth. This holds for a sub-agent of Claude Code 2.1.211, a nested sub-agent of
    2.1.219, and a forked skill and its sub-agents of 2.1.275. A Codex node
    run renders each web search of Codex CLI 0.156.0 as
    `▸ web_search: <query>`. A Codex node run renders each MCP tool call of
    Codex CLI 0.172.0 as `▸ mcp_tool_call: <server>.<tool>`. After a fallback
    or an outcome request, each section holds the output of every spawn in
    this order:
    - the resumed spawn's output and the marker `FALLBACK → fresh spawn`, after
      a fallback;
    - the output of the spawn without outcome and the marker
      `OUTCOME REQUEST → same session`, after an outcome request;
    - the output of the last spawn.

    A marker carries the error on `stdout`. `--raw` applies to every spawn.
  - `permission denials`: for a Claude node run, one row
    `<tool_name>: <summary>` per permission denial of each `result` event, in
    stdout order. The section lists the denials of every spawn, in spawn
    order. It reads `(none)` without a denial and prints with `--raw`. Claude
    Code 2.1.269 reports the denials of a path rule. Other node runs print no
    such section.
  - `outcome`: `<outcome> → <target>`, then `<name>=<value>` for each value
    that the transition entry of the node run changed; a map node run adds one
    group per [branch](workflow-files.md#node-runs-of-a-branch): a first line,
    then the node runs of the branch in this map node run, in start order. The
    branches that keep their outcome come first, then the branches that wait,
    then the others in the order of their first start. The first line is
    `<first node>: `, then `<outcome>`, `<outcome>  kept from <map node run>`,
    `<budget> reached, <node> not started`, `FAILURE`, `interrupted`, or
    `running`. The section takes the text and the color of the `show-journal`
    event line of the node run, and each line of a fanned-out node run takes
    the color of its tone.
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
    event has no `start` or an `end` event holds `escalation`
  - `malformed run state at <path>: <reason>`, when the state is not a JSON
    object with string `workflow`, `node`, and `run_record`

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
  and `FALLBACK → fresh spawn` on stderr. At an outcome request the marker
  `OUTCOME REQUEST → same session  <error>` prints on stdout and
  `OUTCOME REQUEST → same session` on stderr. The output of the next spawn
  follows the markers. A follow attached after a fallback or an outcome request
  prints the output of the earlier spawns and their markers first.
- `workgraph show-journal` — list the events of the run in the current
  directory, one line per event, each starting with the local ISO 8601 time.
  The command reads only the state and the run record and needs no workflow
  file, with `--graph` and with `--follow`. The lines are:
  - `run: <workflow> "<input>"`
  - `mount '<name>' skipped: <source> is missing`
  - `variable <variable> of '<entry>' skipped: host variable <source> is not set`
  - `<node run>: started`, then `resumed <predecessor>` when the node run
    resumed an agent session. The predecessor is the node run whose end
    carried that session, or the session identifier when no end did. The line of
    a map node run that goes on with a fan-out ends on `kept` and one
    `<first node>=<outcome>` per branch that keeps its outcome, or on
    `kept (none)`.
  - `<node run>: <outcome> → <target>  <duration>`, then `$<cost>` for an
    agent node run; `<node run>: failure: <message>  <duration>`. Both end
    on `<start head>..<end head>`, seven characters each, when the node run's
    `start` and `end` events both carry `head` and the two differ. A node run
    line then ends on `<name>=<value>` for each value that its transition entry
    changed. The text `<outcome> → <target>` takes the color of the tone of the
    outcome on every node kind. The `<target>` of a fanned-out node run is the
    next node of its branch, or `END`. The `<message>` of a map node run holds
    its lines joined with `; `.
  - `<node>: <budget> → <target>` for a `budget` event, then `<name>=<value>`
    for each value that the event carries. For a budget transition in a
    [branch](workflow-files.md#node-runs-of-a-branch), `<node>` is the name of
    the node run without `#<n>`, such as `review/spec-review` or
    `review/spec-review/validate-spec-review`.
  - `<node>: <budget> reached, <next node> not started` for the `budget` event
    of a branch that stops, with `<node>` as for a budget transition in a branch.
    `<next node>` is the node that the branch was about to enter.
  - `<node run>: FALLBACK → fresh spawn  <error>` when a resumed spawn exits
    non-zero
  - `<node run>: OUTCOME REQUEST → same session  <error>` when a node run makes
    an [outcome request](workflow-files.md#agent-sessions)
  - `<gate>: <decision>`, or `resumed`; then `<name>=<value>`
    for each value that the resume changed, by an option or by the transition
    entry of the decision. The line reads `<gate>: <decision> → <target>` when
    the `resume` event carries `target`. The line `<gate>: <decision>` takes
    the color of the tone of the decision. A resume after a park at a steer node
    without `--outcome` prints `resumed`
  - `<node>: <outcome> → <target>` for a resume with `--outcome`, then
    `<name>=<value>` for each value that the resume changed, by an option or by
    the transition entry of the outcome. The text `<node>: <outcome> → <target>`
    takes the color of the tone of the outcome.
  - the stop line

  The first node of a [branch](workflow-files.md#branches) reads
  `<map>/<node run>`. Every other node of a branch reads
  `<map>/<first node>/<node run>`, such as
  `review/spec-review/validate-spec-review#1`. A fanned-out node run whose
  events carry no `branch`, from an older journal, reads as the first node of a
  branch. The first line of `show-node` and the origins of `--with-nodes` use
  the same names. The `FALLBACK` line and the `OUTCOME REQUEST` line of a
  fanned-out node run read `<node run>`.

  On a terminal, the event lines and the `outcome` section of `show-node`
  take the color of a [tone](workflow-files.md#outcome-entries-and-tones):
  green for `success`, yellow for `attention`, red for `failure`, and white
  for `neutral`. An `end` event with an outcome and no `tone`, and a `resume`
  event with a decision and no `tone`, read as `neutral`. The line
  `failure: <message>` is red.

  A run without a stop ends on an untimestamped line: the running line of
  `status`, which names the map node run during a fan-out, while the run is in
  progress, `interrupted at <node> · …` otherwise.
  `--with-nodes` prints a node run's stdout and stderr before its end line,
  the output of every node run in progress before the untimestamped last
  line, and prefixes every line with its origin, where `<node run>` is the name
  of the node run as above:
  - `[workgraph#] ` for a journal event
  - `[<node run>] ` for a stdout line
  - `[<node run> stderr] ` for a stderr line

  A node run that fell back prints the resumed spawn's stdout and stderr
  before its `FALLBACK → fresh spawn` line. A node run that made an outcome
  request prints the stdout and stderr of the spawn without outcome before its
  `OUTCOME REQUEST → same session` line. The output of the next spawn follows
  each of these lines. The lines and their order are the same with and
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
    event has no `start` or an `end` event holds `escalation`
  - `malformed run state at <path>: <reason>`, when the state is not a JSON
    object with string `workflow`, `node`, and `run_record`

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
  lines: one row per node run in journal order with its glyph, name,
  duration, and `$<cost>` for an agent node run, the outcome on an edge row
  `│ <outcome>`, and fan-outs to the right, one group of rows per
  [branch](workflow-files.md#node-runs-of-a-branch), with one row per node run
  in start order. `┬`, `├`, `└`, or `─` starts the first row of a group, and
  `│` or a space starts its other rows. The branches that keep their outcome
  come first, then the branches that wait, then the others in the order of
  their first start. A branch that keeps its outcome draws
  `<glyph> <first node>  kept from <map node run>  <outcome>`. A budget that a
  branch reaches draws `┆ <node> → <budget>` below the node run, with
  `<next node> not started` after it when the branch stops. A branch that waits
  draws only that last row. Node run rows
  and park rows pad their name to the name width: the length of the longest
  node name of `workflow.toml` in the run record plus 2. A longer node run
  name of the chain widens the name width to its length. Without
  `workflow.toml` in the run record, the name width is the length of the
  longest node run name of the chain. A fanned-out row carries no padding. An
  empty line follows the chain. The last line is the header line
  `run: <workflow> "<input>" · spent <t> · $<c> · <state>` (`$<c>` only when
  non-zero). A node run that ended with an outcome draws the glyph of the
  [tone](workflow-files.md#outcome-entries-and-tones) of its outcome on every
  node kind: `✓` for `success`, `!` for `attention`, `✗` for `failure`, and `·`
  for `neutral`. The glyph and the name of that row, its `│ <outcome>` row, and
  the outcome of a fanned-out row take the color of the tone: green, yellow,
  red, and white. The row of a resumed node run that ended draws the glyph of
  its tone too. The other glyphs: `✗` in red for a failure, `◇` for a cut node
  run, `◆` for a node run in progress, `↻` for a cut or in-progress node run
  that resumed an agent session, `⬡` park at a gate node or a steer node,
  `┆ <node> → <budget>` `budget` event outside a branch, `⚠` budget or
  interrupt. After a
  fallback the row draws `◆`, then the glyph of its tone at the node run's end.
  The row of a resumed node run carries
  `resumed <predecessor>`, a row that fell back carries `fallback`, and a row
  of a node run that made an
  [outcome request](workflow-files.md#agent-sessions) carries
  `outcome request`. These suffixes follow the duration and the cost in this
  order, and precede the outcome of a fanned-out row. A park row reads
  `⬡ <node>  parked <wait>` while the run waits and `⬡ <node>  <wait>` after
  the resume. After the resume of a park at a gate node, the park row and the
  `│ <decision>` row that follows take the color of the tone of the decision.
  The resume of a park at a steer node leaves the row without color, also with
  `--outcome`, and a `│ resumed` row follows a resume without `--outcome`.
  After every kind of stop, a resume with `--outcome` draws the row
  `│ <node>: <outcome>`, and `<node>: <outcome>` takes the color of the tone of
  the outcome. While the run waits, `<state>` of the header line is
  `parked at <gate> for <wait>: <question>` or
  `parked at <steer node> from <sender> for <wait>: <text>`. The chain ends on
  `END`, a park row, `✗ failure: <message>`, or `⚠ <reason> at <node>`. A cut
  node run draws `◇`, or `↻` when it resumed a session and did not fall back,
  with its duration up to the stop that cut it, no cost, and no edge row; a
  resume that cut it leaves no duration. The header lists under `running` only
  node runs that are neither ended nor cut. The header's spent time and cost
  are those of the last event that records them. While a process holds the
  lock, the spent time adds the elapsed time of the node run in progress. A
  record with no such event shows `spent 0s`.
  `--graph --follow` needs a terminal and does not clear the screen. A row is
  finished when no later event of the journal changes it. The follow prints
  each finished row once, as soon as every row above it is finished too. Every
  0.1 s, it redraws the rows that still change, an empty line, and the header
  line below the printed rows. The current glyph fades on a 2 s sine period.
  When the redrawn lines need more rows than the terminal has, the follow
  shows the first of them and `...` as the last line. A printed row keeps its
  text, also when a later row widens the name width or moves the fan-out
  column. The follow ends when the run stops, or at `END` under `--until-end`,
  and its last frame shows the final state. When the follow ends, also on
  Ctrl-C or on an error, the terminal and its scrollback hold each row of the
  graph once and the header line once.
- `workgraph viz <workflow>` — print the workflow graph. `--unicode`
  (default), `--ascii`, or `--mermaid` for the mermaid source. The graph draws
  one edge per transition entry of a list, labeled `<outcome>: <when>`, or
  `<outcome>: otherwise` for the last
  [transition entry](workflow-files.md#transition-entries). A steer node draws
  as a circle without an outgoing edge. The unicode and
  ascii styles widen the diagram to the terminal width. `--theme <name>` picks
  one of termaid's color themes; `--help` lists them.
- `workgraph list-workflows` — list every workflow `run` resolves, sorted by
  name. Each entry starts with a header line: `<name>  <label>  <path>`, the
  fields separated by two spaces. The body lines follow, indented by four
  spaces, and hold the workflow's `description` without its surrounding
  whitespace. The label is `target`, `invocation`, or `home` for the level that
  holds the file. The path is the real path of
  the file that `run` uses. On a terminal, the label and the path print in
  grey. A name appears once, and its entry describes the file `run` uses. A
  file that fails to load appears with the body line `error: <message>`. The
  command exits 0, including when an entry shows an error.
- `workgraph remove-run-records --older-than <duration>` — remove the run
  records whose run started before an age.
  - `--older-than` is required. It takes the durations of
    [Time budget](workflow-files.md#time-budget), and no key of `config.toml`
    sets it. Its value is the age.
  - `--include-stopped` also removes the run record of a stopped run.
  - `--dry-run` prints the run records that the command would remove, and
    removes none.
  - The command reads the [configuration files](configuration.md) of
    `--directory` to find the run records directory, and it applies no podman
    check.
  - The command looks at every repository folder of the run records directory.
    A run records directory that does not exist counts as empty.
  - A run record is a folder whose name is a run id. The command leaves every
    other entry and every repository folder in place, and prints no line for
    them.
  - The start of a run is the UTC time of its run id. The command decides for
    each run record whose run started before the current time minus the age,
    and keeps the others without a line.
  - The target directory of a run record is the `directory` of its `run`
    event, the first line of `journal.jsonl`. A run record has no `run` event
    when `journal.jsonl` is missing, or when its first line is not a JSON
    object whose `event` is `run` and whose `directory` is a string.
  - The state of the target directory names the run record when the real path
    of its `run_record` equals the real path of the run record.
  - A run is in progress when a process holds the lock of the target
    directory, and the state names the run record or does not exist. The
    command keeps its run record, with and without `--include-stopped`.
  - A run is stopped when no process holds the lock, the state names the run
    record, and its `node` is not `END`. The command keeps its run record.
    Only `--include-stopped` removes it.
  - The command removes every other run record older than the age:
    - a run record without a `run` event;
    - the run record of a run that reached `END`, also when the state still
      names it;
    - a run record that the state of its target directory does not name;
    - a run record whose target directory is removed or holds no state, while
      no process holds the lock.
  - The command never writes in a target directory. It creates no file and no
    folder, and a state that names a removed run record keeps its bytes.
  - The command prints one line on stdout per run record that it handles, in
    the order of the repository folder, then of the run id. `<path>` is
    `<run records directory>/<repository>/<run id>`, and `<directory>` is the
    target directory:
    - `removed <path>` after it removed the run record.
    - `would remove <path>` with `--dry-run`, for each run record that the
      same call without `--dry-run` removes.
    - `kept <path>: run stopped in <directory>` for the run record of a
      stopped run, without `--include-stopped`.
    - `kept <path>: run in progress in <directory>` for the run record of a
      run in progress.

    The `kept` lines are the same with and without `--dry-run`.
  - When the state of a target directory is malformed, the command prints
    `malformed run state at <path>: <reason>` on stderr, keeps the run record,
    prints no stdout line for it, and goes on with the other run records.
  - When the operating system refuses the read of `journal.jsonl`, the command
    prints `cannot read the journal <path>/journal.jsonl: <reason>` on stderr,
    keeps the run record, prints no stdout line for it, and goes on with the
    other run records.
  - When the operating system refuses a removal, the command prints
    `cannot remove the run record <path>: <reason>` on stderr and no stdout
    line for that run record, and it goes on with the other run records.
    `<reason>` is the `strerror` of the operating system error.
  - Exit codes: `0` when the command printed no message on stderr, also when it
    removed nothing; `1` for a refused removal, a refused read of
    `journal.jsonl`, a malformed state, or an invalid
    [configuration file](configuration.md#validation); `2` for a
    refused command line, such as a missing `--older-than` or an invalid
    duration.

A follow polls the run record every 0.5 s and never writes to it. For a
stopped run without `--until-end`, or for an ended node run, it prints the
same output as the command without `--follow`. It exits 0 at its end, and
130 on Ctrl-C. Two conditions end it with a message on stderr and exit 1:
- `the run stopped without a stop event`: the run's process exited between
  events.
- `the run was replaced`: the state is missing, or the state names another
  run record.

Every subcommand takes `--directory <dir>` ahead of it:
`workgraph --directory <dir> run <workflow> "<input>"`. The directory `<dir>`
is the target directory; without the flag, it is the current directory. The
flag names the directory that the run executes in, that holds its run state
directory, and that the commands resolve files from first:

- `run`, `resume`, `status`, `viz`, and `list-workflows` resolve a workflow, an
  agent definition, and a script from the strongest level that holds the file.
  The levels, strongest first:
  1. `target`: `<dir>/.workgraph/`.
  2. `invocation`: `<current directory>/.workgraph/`.
  3. `home`: `~/.workgraph/`.

  A directory whose real path equals the real path of a stronger level's
  directory counts once, under the label of the stronger level. Without the
  flag, the target level and the invocation level are one level with the label
  `target`.
- Nodes execute in `<dir>`. The run keeps its state in the run state
  directory `<dir>/.workgraph/run-state/`, and it writes its run record to
  `<run records directory>/<repository>/<run id>/`. The
  [configuration](configuration.md#run-records-directory) sets the run records
  directory.
- The run record holds the files whose path only the workgraph process uses:
  - `journal.jsonl`: the journal, one JSON event per line.
  - `workflow.toml`: a copy of the workflow file that the last `run` or
    `resume` loaded. `resume` replaces it right before the `resume` event. A
    refused `resume` leaves it unchanged.
  - `<node>#<n>.stdout` and `.stderr`: the output of every command and agent
    node run, `n` counting the node's node runs from 1.
  - `<node>#<n>.prompt`: the prompt that the last spawn of an agent node run
    reads on stdin.
  - `<node>#<n>.resume.stdout` and `.resume.stderr`: the output of a resumed
    spawn, present only after a fallback (see
    [Agent sessions](workflow-files.md#agent-sessions)).
  - `<node>#<n>.no-outcome.prompt`, `.no-outcome.stdout`, and
    `.no-outcome.stderr`: the prompt and the output of the spawn that reported
    no outcome, present only after an outcome request (see
    [Agent sessions](workflow-files.md#agent-sessions)).
- `<repository>` is the repository name: the last component of the URL of the
  remote `origin` of `<dir>`, without a trailing `.git`. The folder is
  `default` without the remote `origin`, outside git, and for an empty name,
  `.`, or `..`. `<run id>` is
  `<UTC start time>-<workflow>-<4 random hex characters>`, for example
  `20261126T164512Z-implement-3f9a`. Each `/` of the workflow name reads `_`.
  `run` never writes into an existing folder. When `run` cannot create the
  run record, an existing folder included, it prints
  `cannot create the run record <path>: <reason>` on stderr and exits 1.
  `<reason>` is the `strerror` of the operating system error. The run state
  directory stays unchanged.
- The run state directory holds the state and the files that the process of a
  node run reads by path:
  - `state.json`: the run state. Its key `run_record` holds the absolute path
    of the run record.
  - `<node>#<n>.schema.json`: the outcome schema that every spawn of a Codex
    agent node run reads through `--output-schema`, and every spawn of an
    Antigravity agent node run through `--json-schema`.
  - `<node>#<n>.agent`, `.home`, `.store`, `.handoff`, and `.instruction`: the
    agent file of a Copilot node run or the rule file of an Antigravity node
    run, the home directory of a node run in a container, and the files that `WORKGRAPH_STORE`, `WORKGRAPH_HANDOFF`, and
    `WORKGRAPH_INSTRUCTION` name.
  - `mounts/<name>`: the prepared directory of a prepared mount.
  - `<node>.take-over.<harness>`: the file of the agent prompt, and the agent
    directory for Copilot and Antigravity. The shell line of a
    [take-over](#take-over) reads it, and so does the harness that
    `resume --interactive` starts. An Amp node has none.
- `run` wipes the run state directory when its previous run reached `END`,
  when the directory holds no state, and with `--discard`. Each `run` creates
  a new run record. `resume` appends to the run record that the state names.
  When that run record is not a directory, `resume` prints
  `no run record at <path>; nothing to resume` on stderr, exits 1, and changes
  nothing. `<path>` is the `run_record` value of the state. Only
  `remove-run-records` removes a run record. `run` and `resume` remove none.
- The `.gitignore` of a project lists `.workgraph/run-state/`.
- The run holds a lock on `.workgraph/run.lock` while it is in progress.
  `resume --interactive` holds the same lock while its harness runs, and the
  run stays stopped. The file stays on disk after the run.
- `resume` reads the state from `<dir>` and re-resolves the workflow from the
  levels of `<dir>`.

With the flag, `workgraph` can run the workflows of the invocation level in
another directory.

A run prints one line per node run: `<node>: <outcome>` or `<node>: failure`.
A park at a steer node prints `<steer node>: parked`.
[`resume --outcome`](#outcome-of-an-agent-node) prints `<node>: <outcome>` for
the outcome.
A node run of a [branch](workflow-files.md#branches) prints as
`<map>/<node>: <outcome>` for the first node of the branch, and as
`<map>/<first node>/<node>: <outcome>` for every other node, in completion order.
A node run of a branch that fails prints `failure` in place of the outcome, and
its branch gives `FAILURE` to the conditions of the map node.
The output ends on the stop line:

- `END`, `parked at <gate>: <question>`,
  `parked at <steer node> from <sender>: <text>`, `failure at <node>`,
  `budget at <node>`, or `interrupted at <node>`;
- then ` · spent <t>`;
- then ` · $<c>` when the spent cost is non-zero.

The line is colored on a terminal and plain when piped. Exit codes:

- `0` — the run reached `END`, or the harness of a
  [take-over](#take-over) that workgraph started exited 0.
- `1` — invalid workflow, a node of a stopped run that the workflow file does
  not declare, an invalid
  [configuration file](configuration.md#validation), a
  [path placeholder](workflow-files.md#path-placeholders) without a value, a
  run already in progress, a failure of the
  [prepare command](configuration.md#prepare-command), a stopped run in the
  directory, nothing to resume, a malformed run state, or a failure of the
  harness of a [take-over](#end-of-the-take-over).
- `2` — usage error, or failure: a node run ended without an outcome, for a
  cause other than the hard limit. The error of a failure names the node and
  the failure kind.
- `4` — park: a gate node waits for a decision, or a steer node waits for the
  human. The output is the progress line `<node>: parked`, the stop line with
  the gate question or with the sender and the text of the steer node, then,
  at a gate node, the `decisions:` line, such as
  `decisions: plan, revise (--feedback), drop`, then the review material.
  ` (--feedback)` follows each decision with `feedback = true`.
- `5` — budget stop: a node run ended with the spent time or the spent cost at
  or past a limit, or with the visit count of its node at or past the visit
  budget, or the hard limit killed it, or a reached budget kept a
  [branch](workflow-files.md#node-runs-of-a-branch) from starting its next node,
  or [`resume --outcome`](#outcome-of-an-agent-node) found the visit count of the
  node at or past its visit budget. The output is the progress line
  `<node>: budget` and the stop line, which name the node that the resume
  enters. The error names the node that reached the budget, and the budget, such
  as `node '<node>': budget.time_soft of <n> s reached`. It has one such line per
  branch that waits for a visit budget.
- `130` — interrupted: Ctrl+C, SIGTERM, or SIGHUP during the
  [prepare command](configuration.md#prepare-command) or a node run, or
  SIGTERM or SIGHUP during a [take-over](#signals). A run started under
  `nohup` ignores SIGHUP. During a node run, the run kills the process group
  and every descendant of every spawn in progress. It records a stop with
  reason `interrupted` and adds the node run's time to the spent time.
  After a signal interrupts a node run, workgraph ignores each further
  SIGINT, SIGTERM, and SIGHUP until it exits. `resume` enters the node.

`workgraph resume` restarts a stopped run; a run that reached `END` cannot
be resumed. What the resume does depends on the stop:

- After a failure, a budget stop, or an interrupt, the run enters the node of
  the run state. With [`--outcome`](#outcome-of-an-agent-node), the run follows
  the transition of that outcome of the node instead.
- After an interrupt, a SIGKILL of workgraph, a hard limit kill, or a budget
  stop during a map node run, the map node goes on with its
  [fan-out](workflow-files.md#a-fan-out-over-several-map-node-runs). Each branch
  that gave an outcome keeps it, and every other branch starts at the node where
  it stopped.
- After a park at a gate node, `--decision <name>` prints
  `<gate>: <decision>` and follows the matching transition without re-running
  the gate. [Refusals of a decision](#refusals-of-a-decision) lists the
  refusals.
- After a park at a steer node, `resume` takes no decision. It refuses
  `--decision` with `the run is parked at steer node '<node>'; drop --decision`
  and `--feedback` with
  `the run is parked at steer node '<node>'; drop --feedback`. Each refusal
  exits 1 and changes neither the state file nor the journal. The resume counts
  one visit of the steer node and runs the sender again with the handoff that
  the sender received, and with the instruction. `--add`, `--sub`, `--set`, and
  the refusals at a reached limit apply as at every resume. The sender runs
  again in this way:
  - An agent node resumes its agent session. Its prompt holds the handoff
    block of that handoff, then the instruction block when there is an
    instruction.
  - A command node finds that handoff in the file that `WORKGRAPH_HANDOFF`
    names, and the instruction in the file that `WORKGRAPH_INSTRUCTION` names.
  - A map node runs only its failed branches after a park through an outcome
    entry whose condition is `any = "FAILURE"` or `any = ["FAILURE"]`, and each
    of them starts at the node that failed. After a park through any other
    outcome entry, it runs every branch from its first node. Each fanned-out
    agent node that runs resumes its agent session.
  - A gate node parks again with that handoff as its review material.

  With [`--outcome`](#outcome-of-an-agent-node), the resume gives the outcome of
  the sender and does not run the sender.

The resume delivers the instruction to the node run it starts. The run state
keeps the instruction until the run follows the transition of a node run's
outcome:

- A command node run passes the instruction to the next node run when its
  chosen [outcome entry](workflow-files.md#outcome-entries-and-tones) declares
  `handoff = "forward"` and its chosen target is not `END`.
- The run drops the instruction when it follows the transition of any other
  outcome, and when the chosen target of a command node run with
  `handoff = "forward"` is `END`.
- A failure, a budget stop, a park, an interrupt, and a
  [budget transition](workflow-files.md#budget-transitions) keep the
  instruction. The node run that the next resume or the budget transition starts
  receives it.

[`resume --outcome`](#outcome-of-an-agent-node) drops the stored instruction.
The `--instruction` of the same resume goes to the next node run that starts,
under the same rules.

In a [fan-out](workflow-files.md#node-runs-of-a-branch), each branch receives the
instruction of the run state and drops it on its own. A command node run with
`handoff = "forward"` whose chosen target is not `END` keeps it for the next node
of the branch, and any other node run with an outcome drops it for the branch.
The run state keeps the instruction until the map node run ends with an outcome.

When a resume enters a map node that
[goes on with its fan-out](workflow-files.md#a-fan-out-over-several-map-node-runs):

- A new `--instruction` goes to the first node run that starts in each branch
  that runs, also in a branch that dropped an earlier instruction. This also
  applies when the target of a budget transition forwards the new instruction to
  the map node.
- An instruction that the run state already held goes only to the branches that
  have not dropped it.
- A branch that already gave an outcome receives none.

A resume into an agent node resumes the node's latest agent session. A run at
or past a limit of a budget resumes only when `--add` or `--set` raises the
limit above the spent amount; otherwise `resume` refuses (exit 1) and changes
nothing. A decision or an outcome whose chosen target is `END` checks no limit.
After the budget stop of a [visit budget](workflow-files.md#visit-budget), the
run resumes only when the visit count is below the visit budget, or with an
outcome whose chosen target is `END`. `resume` refuses to go on with a
[fan-out](workflow-files.md#a-fan-out-over-several-map-node-runs) while a
[branch waits](workflow-files.md#node-runs-of-a-branch) for a visit budget:
after a budget stop, an interrupt, a kill, or a SIGKILL, and at a decision or an
outcome whose chosen target is `CONTINUE`.

## Refusals of a decision

At a park at a gate node, `resume` checks these cases in this order. Each
refusal prints its line on stderr, exits 1, and changes neither the state file
nor the journal.

| Case | Line |
| --- | --- |
| `--outcome` or `--interactive` | `the run is parked at gate '<gate>'; drop <option>` |
| The workflow file declares the node as another kind, with or without `--decision` | `node '<node>' is a <kind> node; restore the gate node in the workflow file`, with `an` for an agent node |
| No `--decision` | `the run is parked at gate '<gate>'; pass --decision <decisions>` |
| A name that the gate node does not offer, the empty text included | `gate '<gate>' has no decision '<name>'; pass one of <decisions>` |
| A decision with `feedback = true`, without `--feedback` or with an empty text | `--decision <name> requires --feedback` |
| Another decision with `--feedback`, an empty text included | `--decision <name> does not take --feedback` |

- `<decisions>` lists the names of the decisions in the order of the outcome
  entries, separated by `, `.
- The refusals of `--add`, `--sub`, `--set`, `--instruction`, a reached limit,
  and a branch that waits follow these cases.
- At another stop, `resume --decision <name>` prints one line for every name:
  `the run stopped at node '<node>', not at a gate; drop --decision`, or
  `the run is parked at steer node '<node>'; drop --decision`.

## Resume options

`workgraph resume --add <name>=<amount>`, `--sub <name>=<amount>`, and
`--set <name>=<amount>` change the current values that the run state holds.
`add` adds the amount, `sub` subtracts it, and `set` replaces the value with
it. Each option repeats, and `resume` applies the options in command-line
order. One command names a name once.

| Name | Value | Amount |
| --- | --- | --- |
| `budget.time_soft`, `budget.time_hard` | a time limit that the workflow declares | a number of seconds or a duration string |
| `budget.cost` | the cost limit that the workflow declares | a number of USD |
| `<node>.visits` | the visit count of a node | a whole number |
| `<node>.budget.visits` | the visit budget of a node that declares one, a fanned-out node included | a whole number |
| `<name>` | a variable of the workflow | a number or a duration string |

Each amount is finite and at least 0. A `sub` on a visit count stops at 0. A
limit, a visit budget, and a variable can go below 0.

`resume` keeps the current limits, visit budgets, and variables of the run state
before it applies the options. It adds a declared one that the run state lacks at its
declared value, and it drops one that the workflow file does not declare.

`resume` refuses each of these cases: it prints the message on stderr, exits
1, and changes nothing.

- `--<operation> <name>: <reason>`, for a name that the workflow does not
  declare or an amount that does not fit the name
- `--<operation> <name>: the options name <name> twice`
- One line per limit that the spent amount reaches after the options and, at a
  decision or with `--outcome`, after the chosen transition entry, except when
  the chosen target of that entry is `END`:
  - `the run is at or past its soft time limit of <n> s; pass --add budget.time_soft=<duration> to resume`
  - `the run is at or past its hard time limit of <n> s; pass --add budget.time_hard=<duration> to resume`
  - `the run is at or past its cost limit of <n> USD; pass --add budget.cost=<usd> to resume`
- `the visit count of node '<node>' is at or past its visit budget of <n>; pass --add <node>.budget.visits=<count> or --set <node>.visits=<count> to resume`,
  after the budget stop of that visit budget, except with an outcome whose
  chosen target is `END`
- The same line for each [branch that waits](workflow-files.md#node-runs-of-a-branch)
  in the fan-out that the resume goes on with, in `map` order, after the lines of
  the limits
- `the run state at <path> predates the current format; start a new run with workgraph run --discard`,
  when the run state holds no `budget`, no `variables`, or no `visit_budgets`,
  or holds `stopped = "escalation"`

A value without `=` is a usage error:
`invalid value '<value>': expected <name>=<amount>`.

## Outcome of an agent node

`workgraph resume --outcome <outcome>` gives the outcome of the agent node that
the resume would enter, and the run follows the transition of that outcome
without a node run of that node. `--handoff "<text>"` gives the handoff of the
outcome.

```sh
workgraph resume --outcome done --handoff "Implemented with the v2 API."
```

The options apply when `resume` would enter an agent node that no map node fans
out. This holds after an interrupt, a failure, a budget stop, a park at a steer
node, and a run that ended without a `stop` event. After a park at a steer node,
`--outcome` gives the outcome of the sender. The node needs no agent session,
and no [take-over](#take-over) needs to precede the command.

workgraph treats the node as if a node run had ended with the outcome and the
handoff. It starts no spawn, and it adds nothing to the spent time and the spent
cost. The resume runs these steps:

1. At a park at a steer node, workgraph counts one visit of the steer node.
2. workgraph counts one visit of the node that receives the outcome.
3. workgraph applies `--add`, `--sub`, and `--set`. With
   `--set <node>.visits=0`, the visit count of the node is 0 after this step.
4. workgraph chooses the
   [transition entry](workflow-files.md#transition-entries) of the outcome by
   its conditions and applies the `add`, `sub`, and `set` of that entry.
5. When the chosen target is not `END`, workgraph refuses the resume, with the
   lines of [every resume](#resume-options), in two cases:
   - a time limit or the cost limit is reached after these steps;
   - the stop is the budget stop of a
     [visit budget](workflow-files.md#visit-budget), and the visit count of the
     node of that budget is at or past the visit budget after these steps.

   When the chosen target is `CONTINUE` and the `CONTINUE` node is a map node,
   workgraph also refuses the resume while a
   [branch of its fan-out waits](workflow-files.md#node-runs-of-a-branch).
6. workgraph prints `<node>: <outcome>` and writes the `resume`
   [event](workflow-files.md#journal-events).
7. workgraph writes the handoff to the [slot](workflow-files.md#store) of the
   node when the node declares `store`. Without `--handoff`, or when the chosen
   target is a steer node, the slot keeps its value. The chosen targets `END`
   and `CONTINUE` do not prevent the write.
8. workgraph checks the visit budget of the node, unless the chosen target is
   `END` or a steer node. A reached visit budget takes its
   [budget transition](workflow-files.md#budget-transitions), and it gives the
   budget stop with exit code 5 without one. When the node is the target of the
   budget transition that the run follows, a reached visit budget always gives
   the budget stop.
9. The run enters the target. The target receives the text of `--handoff` as
   the handoff from the node, and no handoff without the option. When the chosen
   target is `CONTINUE`, the `CONTINUE` node receives the handoff of `continue`
   and not the text of `--handoff`.
10. The agent session of the node stays available. A later node run of the node
    resumes it, also when SIGKILL ended the run and only the run record holds
    the agent session.

The run state drops `continue`, unless the chosen target is a steer node. The
budget transition of step 8 then stores its own `continue`, as at the end of a
node run.

No node receives the handoff when the chosen target is `END` or `CONTINUE`: only
`journal.jsonl` holds its text, and the slot when the node declares `store`.

Some targets stop the run:

- A gate node parks the run with the text of `--handoff` as its review material.
- A steer node parks the run with the node as its sender and the text of
  `--handoff` as its review material. A later `resume` without `--outcome` runs
  the sender again with the handoff that the sender had received before.
- `END` ends the run with exit code 0. The `stop` event names the node that
  received the outcome.

### Usage errors of an outcome

`resume` checks these combinations in this order before it reads a file, prints
`workgraph resume: error: <message>` on stderr, and exits 2:

| Combination | Message |
| --- | --- |
| `--print-command` without `--interactive` | `--print-command requires --interactive` |
| `--handoff` without `--outcome` | `--handoff requires --outcome` |
| `--interactive` with `--add`, `--sub`, `--set`, `--instruction`, or `--outcome` | `--interactive does not take <option>` |

`<option>` is the first of `--add`, `--sub`, and `--set` in command-line order,
else `--instruction`, else `--outcome`.

### Refusals of an outcome

Each refusal prints its line on stderr, exits 1, and changes neither the state
file nor the journal. The errors that precede the check of the decision keep
their lines and their order: the lock, the
[prepare command](configuration.md#prepare-command), the configuration files,
the podman check, the run state, the run record, the workflow file, the nodes of
the run state, and the path placeholders. `resume --outcome` then checks these
cases in this order:

| Case | Line |
| --- | --- |
| The run is parked at a gate node, with or without `--decision` | `the run is parked at gate '<gate>'; drop --outcome` |
| `--decision` or `--feedback` that `resume` refuses at the stop | the line of `resume` |
| `resume` would enter a command, map, gate, or steer node | `node '<node>' is a <kind> node; drop --outcome` |
| The node does not declare the outcome | `node '<node>' declares no outcome '<outcome>'; pass one of <outcomes>` |
| A refused `--add`, `--sub`, or `--set` | the line of `resume` |
| A budget of step 5 is reached, or a branch waits | one line of `resume` per reached budget and per branch that waits |
| `--instruction`, when the chosen target is `END` | `the <outcome> transition of node '<node>' targets END; drop --instruction` |

- After a park at a steer node, the node of the table is the sender.
- `<outcomes>` lists the outcome names in the order of the outcome entries,
  separated by commas.
- With sandboxing `"podman"`, the start check, the removal of the leftover
  containers, and the build of the prepared mounts follow these refusals and
  precede step 6. Their failure also changes neither the state file nor the
  journal.

## Take-over

A take-over opens the agent session of a stopped run in an interactive harness
session that the human drives, and the run stays stopped. Two commands take
over a run:

- `workgraph resume --interactive [<node>]` starts the session in the terminal
  of the human.
- `workgraph resume --interactive [<node>] --print-command` prints the shell
  line that opens the session, and the human runs that line.

Neither command writes a journal event or changes the state file, and neither
checks a budget.

`--print-command` takes no lock and starts no process. It writes the file of the
agent prompt into the run state directory and nothing else. It exits 0 after it
prints the line. With sandboxing `"podman"`, it applies no podman check and no
start check, builds no prepared mount, and removes no leftover container.

[Usage errors of an outcome](#usage-errors-of-an-outcome) lists the usage errors
of `--interactive` and `--print-command`.

### Node and agent session

The take-over opens the agent session that `resume` would resume for one node.
Outside a fan-out, that node is the node that `resume` would enter, and after a
park at a steer node it is the sender. A name is valid outside a fan-out when it
is the node that `resume` would enter.
[Agent sessions](workflow-files.md#agent-sessions) states which agent session
`resume` resumes, also for a run that SIGKILL ended.

At a map node, `resume` can start several branches. The take-over accepts an
agent node where `resume` would start a branch, when that node has an agent
session. `--interactive <node>` names the node. The name can be left out when
one node qualifies.

The take-over does not accept an agent node that `resume` reaches later in a
branch. When a branch starts with a command node that decides whether a review
runs, and `resume` runs the whole branch again, the human cannot take over that
review.

`--instruction` on the hand-back goes to every branch that runs again. To
address one node only, write the text in its interactive session.

### Refusals

Both commands print the line of a refusal on stderr, print nothing on stdout,
and exit 1. A refusal starts no harness, removes no container, and changes
neither the run state directory nor the run record. `resume --interactive` tries
the lock as `resume` does and can create the lock file, and `--print-command`
changes no file. Both check the cases in this order:

| Case | Line |
| --- | --- |
| A process holds the lock | `a run is already in progress in <dir>` |
| Without `--print-command`, a failure of the [prepare command](configuration.md#prepare-command) | the line of `resume` |
| An invalid configuration file | the line of `resume` |
| No state, a malformed run state, a run that reached `END`, a run state that predates the current format, a missing run record, an invalid workflow file, or a node of the run state that the workflow file does not declare | the line of `resume` |
| The run is parked at a gate node, with or without `--decision` and `--feedback` | `the run is parked at gate '<gate>'; drop --interactive` |
| `--decision` or `--feedback` that `resume` refuses at another stop | the line of `resume` |
| `resume` would enter a map node, `--interactive` has no name, and not exactly one node qualifies | `node '<map node>' is a map node; <next step>` |
| `--interactive` names the map node that `resume` would enter | `node '<map node>' is a map node; <next step>` |
| `resume` would enter a command, gate, or steer node, and `--interactive` has no name or names that node | `node '<node>' is a <kind> node; <next step>` |
| `--interactive` names a command node where `resume` would start a branch | `node '<node>' is a command node; <next step>` |
| `resume` would enter an agent node that has no agent session, and `--interactive` has no name or names that node | `node '<node>' has no agent session; <next step>` |
| `--interactive` names an agent node where `resume` would start a branch, and that node has no agent session | `node '<node>' has no agent session; <next step>` |
| `--interactive` names any other node, a name that the workflow does not declare and the empty text included | `resume would not enter node '<node>'; <next step>` |
| With sandboxing `"podman"`, the access of the node holds no home mount of its harness | `<workflow>: node '<node>': harness <harness> has no home mount` |

`<next step>` is `pass --interactive with one of <nodes>` when at least one node
qualifies, else `drop --interactive`. An agent node qualifies when it has an
agent session and `resume` would enter it, or would start a branch at it.
`<nodes>` are the names of the nodes that qualify, in `map` order, separated by
`, `.

### Printed line

Both commands print one shell line. With sandboxing `"none"`, the line of each
harness is:

```sh
cd <target> && claude --agents "$(cat <file>)" --agent <agent> --model <model> --effort <effort> --resume <session>
cd <target> && codex resume --no-daemon --model <model> -c 'model_reasoning_effort="<effort>"' -c "developer_instructions=$(cat <file>)" <session>
cd <target> && pi --model <model> --thinking <effort> --system-prompt "$(cat <file>)" --session <session>
cd <target> && copilot --add-dir <agent directory> --agent <agent> --model <model> --reasoning-effort <effort> --resume=<session>
cd <target> && amp threads continue <session>
cd <target> && agy --add-dir <agent directory> --model <model> --effort <effort> --conversation <session>
```

- `<target>` is the real path of the target directory. `<agent>` is the name of
  the agent of the node. `<file>` and `<agent directory>` are absolute paths of
  the `<node>.take-over.<harness>` entry of the run state directory.
- The [harness command](configuration.md#harnesses), with its leading
  arguments, stands in the place of `claude`, `codex`, `pi`, `copilot`, `amp`,
  or `agy`.
- The line quotes each value for a POSIX shell.
- `$(cat <file>)` drops the newlines at the end of the file.
- The model and the effort are the values that a resumed spawn passes, from the
  current workflow file.
- The line holds no outcome schema, no outcome instruction, no prompt, no item
  of an argument list, and no variable that workgraph sets for every spawn.

With sandboxing `"podman"`, the interactive session runs on the host. Both
commands print
`the interactive session runs on the host: the access of node '<node>' does not apply`
on stdout before the shell line, and the shell line can set the harness home of
the node; see [Sandboxing](sandboxing.md#take-over).

The printed line stops working after the next `workgraph run` that empties
`.workgraph/run-state/`.

### Start of the harness

`workgraph resume --interactive` works in this order:

1. It takes the lock on `.workgraph/run.lock` with the retry of `resume`, and it
   holds the lock until it exits. While it holds the lock, `run`, `resume`, and
   another take-over print `a run is already in progress in <dir>` on stderr and
   exit 1.
2. It runs the [prepare command](configuration.md#prepare-command), then reads
   the [configuration files](configuration.md), as `resume` does.
3. It applies the [refusals](#refusals).
4. With sandboxing `"podman"`, it applies the
   [podman check](sandboxing.md#podman-check), then removes the
   [leftover containers](sandboxing.md#leftover-containers) of the target
   directory and prints one line per removed container. It runs no start check
   and builds no prepared mount. A missing `podman`, or a failed `podman ps` or
   `podman rm`, prints the message of `resume`, exits 1, and starts no harness.
5. It writes the file of the agent prompt and prints the lines of
   `--print-command`, which precede the output of the harness.
6. It starts the harness and waits for it to exit.
7. It [ends the take-over](#end-of-the-take-over).

### Harness process

- The harness gets the arguments that a POSIX shell gives the harness command of
  the printed line.
- It runs in the real path of the target directory. Its environment is the
  environment of workgraph plus the home variable of the printed line, when the
  line holds one.
- It inherits stdin, stdout, and stderr. It stays in the session and in the
  process group of workgraph, so it can use the terminal, and Ctrl+Z suspends
  both processes.
- workgraph starts it with no shell. A name without a slash resolves through the
  `PATH` of workgraph, and a relative path resolves against the target
  directory.
- workgraph passes no prompt.

### Signals

These rules apply from the moment before workgraph starts the harness until the
harness has exited.

- SIGINT does not end workgraph, and the harness starts with the default action
  for SIGINT.
- workgraph reads the terminal flag `ISIG` of stdin repeatedly from the start of
  the harness. The first SIGINT that arrives before the harness has cleared the
  flag starts a timeout of 5 s, and a later SIGINT does not restart it. When the
  harness still runs after the 5 s and has never cleared the flag, workgraph
  kills it with SIGKILL. After the harness has cleared the flag once, no SIGINT
  makes workgraph kill it, also when the flag is set again. Without a SIGINT, no
  timeout runs. When stdin has no terminal flags, workgraph treats the flag as
  not cleared.
- On SIGTERM or SIGHUP, workgraph sends SIGHUP to the harness, waits for it to
  exit without a timeout, and exits 130. It prints no failure line and no stop
  line. A SIGHUP that `nohup` ignores stays ignored.

### End of the take-over

When the harness exits 0, workgraph prints the stop line on stdout and exits 0.
After a failure, it prints one line on stderr, then the stop line on stdout, and
exits 1.

| Case | Line on stderr |
| --- | --- |
| The operating system refuses the start of the harness | `cannot start <executable>: <reason>`, with `<reason>` the `strerror` of the error |
| The harness exits non-zero | `<executable> exited with code <code>` |
| A signal ends the harness, the SIGKILL of workgraph included | `<executable> was ended by <signal>` |

`<executable>` is the executable of the
[harness command](configuration.md#harnesses) after the expansion of `~`,
without the leading arguments.

The stop line is the first line that `workgraph status` prints for the stopped
run. workgraph builds it before it starts the harness, from the state as the
state file holds it. After a park at a steer node, it is
`parked at <steer node> from <sender>: <text> · spent <t>`. For a run whose
journal ends on no `stop` event, it is `interrupted at <node> · spent <t>`.

### Hand-back

The human quits the interactive session, then runs a plain `workgraph resume`.
This resume is the hand-back. Copilot and Amp refuse a session that is still
open, and the node run then falls back to a fresh spawn. The prompt of the
hand-back does not mention the interactive session; `--instruction` is the way
to mention it. The fresh spawn of a
[fallback](workflow-files.md#agent-sessions) does not hold the interactive
turns.

A take-over does not reach a run in progress. The human first interrupts the
run with Ctrl+C, SIGINT, or SIGTERM.

### Limits of a take-over

- A node whose argument list restricts its tools can have more tools in the
  interactive session. An item that the node needs, such as `--mcp-config`, is
  absent.
- A command approval that the human saves in Claude Code or Copilot stays in
  force in every later spawn of that harness in the folder, the spawns of other
  nodes included.
- A saved trust makes later Codex spawns load the project `.codex/config.toml`,
  and later Copilot spawns load the repository hooks and the workspace MCP
  servers.
- `--disallowedTools` of Claude Code and `--deny-tool` of Copilot win over a
  saved approval.
- Codex and Amp do not restore the terminal after SIGHUP, so the terminal can
  need the `reset` command.
- A harness that hangs after it has cleared `ISIG` gets no timeout. The human
  ends it from another terminal.
- After a `kill -9` of the run, the journal has no `stop` event. During the
  take-over of such a run, `status`, `show-journal`, the graph, and `show-node`
  show the cut node run as running.

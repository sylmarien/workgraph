# Workflow files

A workflow lives in `.workgraph/workflows/<name>.toml`; the filename is the
workflow name. `workgraph` searches the target level, the invocation level, and
the home level, and takes the first match; [`--directory`](commands.md) names
the target directory. A workflow of a stronger level therefore shadows a
workflow of the same name at a weaker level.

## The workflows of this repository

The `.workgraph/` directory of the workgraph repository holds the workflows,
agent definitions, and scripts that the repository runs on itself. They are an
example for a user's own definitions. The workflows below declare the same
graph:

- `wg` runs every agent node on Claude Code. It requires `claude` on `PATH`,
  or the harness command that a
  [configuration file](configuration.md) sets for `claude`.
- `wg-eco` runs every agent node on Claude Code. It runs `claim`, `dispatch`,
  `implement`, `summary`, and `pr` on Sonnet and the other agent nodes on
  Opus.
- `wg-eco-pi` declares the same graph as `wg-eco`, with every agent node on
  Pi. Each Pi node declares the `pi` access group instead of `claude`. The
  nodes that `wg-eco` runs on Opus run on `anthropic/claude-opus-5-6`, and the
  nodes that it runs on Sonnet run on `anthropic/claude-sonnet-5-6`.
- `wg-ds` declares the same graph as `wg`, with every agent node on Pi with
  DeepSeek V4.1 Flash at `deepseek/deepseek-flash`.
- `wg-amp` declares the same graph as `wg`, with every agent node on Amp. It
  runs every agent node on Sonnet 5.5 at `medium` effort.

`acceptance-run` declares another graph. It runs an agent node, a command node,
a gate node, and a map node of two agent nodes on Pi with Haiku 5.5.

Each of the six workflows sets the `model` and the `effort` in the [harness
table](#harness-tables-and-argument-lists) of its harness. A node sets its own
`model` or `effort` where it differs from the table. `wg` and `wg-eco` name
their models `fable`, `opus`, and `sonnet`. Claude Code runs the latest model of
the family that its installed version knows. The workflows pass the tools and
the permissions of their agent nodes in argument lists:

- `wg` and `wg-eco` set these `arguments` in `[defaults.claude]`:
  `--permission-mode dontAsk`, `--disallowedTools ScheduleWakeup`, and
  `--settings` with
  `{"env": {"CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS": "1800000"}}`. Each agent
  node sets `arguments` with these three arguments. Each agent node except
  `summary` adds `--allowedTools` with the tools of its agent: `Bash` for
  `claim`, `Bash, Read, Edit, Write, Glob, Grep` for `diagnose`,
  `Bash, Read, Edit, Write, Glob, Grep, Agent` for `implement`, and
  `Bash, Read, Glob, Grep` for the other agent nodes. The `summary` node adds
  `--tools` with an empty string and `--strict-mcp-config`, so its spawn has
  `StructuredOutput` as its only tool. The four reviewers take their list from
  `[shared.review]`.
- `wg-eco-pi`, `wg-ds`, and `acceptance-run` set `arguments = ["--no-tools"]`
  in `[defaults.pi]`. In `wg-eco-pi` and `wg-ds`, each agent node except
  `summary` sets `arguments = ["--tools", "<tools>"]`: `<tools>` is
  `read,bash,edit,write,grep,find,ls` for `diagnose` and `implement`, and
  `read,bash,grep,find,ls` for the other agent nodes. The `summary` node takes
  the list of the harness table and runs with no tools. In `acceptance-run`,
  the `verify` node sets `arguments = ["--tools", "bash"]`, and the other agent
  nodes run with no tools. The four reviewers of `wg-eco-pi` and `wg-ds` take
  their list from `[shared.review]`.
- `wg-amp` sets `arguments = ["--no-ide"]` in `[defaults.amp]`, and no node
  sets `arguments`.
- A list of a node or of shared settings replaces the list of the harness
  table, so each such list of `wg` and `wg-eco` repeats the three arguments of
  the harness table.
- No workflow sets `resume_arguments`, so a resumed spawn takes the same items
  as a fresh spawn.

The `claim` node runs first in `wg`, `wg-eco`, `wg-eco-pi`, `wg-ds`, and
`wg-amp`. When the run input names an issue without an assignee, it assigns the
issue to the user of the `gh` token and sets the Status of the issue in the
Project "Workgraph Kanban" to `In progress`. It leaves the Agent field empty. It
changes nothing on an issue that has an assignee, and it skips a run input that
names no issue. A failed `gh` command routes `blocked` to `ask-human`, a steer
node of these workflows. The review material holds the failed command.

A defect without a diagnosis passes through `diagnose` before `design`. The
`reset-tree` node runs `git reset --hard && git clean -fd -e .workgraph/`
after `diagnose`. It discards every uncommitted change and untracked file,
including those present before the run started. It keeps ignored files,
untracked nested repositories, every commit, and every untracked file under
`.workgraph/`, the run state directory included. It restores a tracked file under
`.workgraph/` to its committed content.

The `test` node fails on an uncommitted change or an untracked file outside
`.workgraph/`. It prints its `git status --porcelain` lines before any `uv`
command, and its failure handoff carries those lines in the stdout tail.

The `acceptance` node installs the project into a temporary environment with
`uv sync --frozen`, runs the changed tool from a temporary directory, and
writes nothing inside the repository. The `pr` node posts the acceptance
evidence as a pull request comment headed `## Acceptance evidence`.

The `review` node fans out to `spec-review`, `standards-review`,
`overengineering-review`, and `test-review`. Each reviewer reads the slots
`design` and `reply` and reports findings, suggestions, and observations. A
reviewer reports `fail` for a finding or a suggestion with the status `new` or
`outstanding`. The `implement` node writes the `reply` slot. The slot lists each
finding and each suggestion that `implement` left, with its reason. A reviewer
reports such an item `resolved` when the reason holds. The slot also holds the
decisions of `implement`. A decision records a point that `implement` decided
itself, with its reason and what the human checks on the pull request. The
`acceptance` node also reads the `reply` slot. The `pr` node lists each
decision and each suggestion not taken with the reason of `implement` in the
pull request body.

The four reviewers take the [shared settings](#shared-settings) of
`[shared.review]`, which holds `arguments`, `read`, `outcomes`, and `access`.
Each reviewer sets its own `agent` and `store`, and `test-review` also sets its
own `access`. In `wg-amp`, the table holds no `arguments`. In `wg-ds`, it also
holds `effort = "max"`.

The `review` node takes the first of these outcomes whose condition holds:

- `stale`, when a reviewer reports `stale`.
- `broken`, when the node run of a reviewer fails.
- `pass`, when every reviewer reports `pass`. The run goes to `pr`.
- `fail`, in every other case. The run goes to `review-loop`.

`stale` and `broken` park the run at `ask-human`. A `resume` enters `review`
again. After `broken`, it runs only the failed reviews. After `stale`, it runs
the four reviews.

The `review-loop` node runs after a `review` that ends with `fail`. It writes
the output of `git rev-parse HEAD` to the file
`.workgraph/run-state/reviewed-head`, and the run goes to `implement`. The
`find-commit` node runs `find-commit.py` after each `done` of `implement`.
When the file holds the current HEAD, `implement` made no commit since the
review, and the run goes to `summary` and then to `pr`. Otherwise the run goes
to `test`. `review-loop` declares a [visit budget](#visit-budget) of 3. Its
third node run takes the budget transition to `summary`, which receives the
handoff of `review`. The review loop enters `review` at most 3 times: the first
entry and 2 entries after `review-loop`. Each `resume` after `ask-human` adds
one entry.

`validate-plan` and `validate-acceptance` declare a visit budget of 4, and
`test` and `acceptance` a visit budget of 6. The `pass` transition of each of
these nodes sets its visit count to 0. A reached visit budget of one of these
nodes gives the [budget stop](#time-budget).

The `pr` node squashes the branch onto `git merge-base origin/main HEAD` and
pushes it once with `--force-with-lease`. It never rebases, so the pushed tree
equals the tree that `test`, `acceptance`, and the reviewers checked. No node
watches CI. The human updates the branch when GitHub reports a conflict with
`main`. When a command of `pr` fails, such as the push, the lookup, the
creation or the edit of the pull request, or the acceptance comment, `pr`
reports `blocked`, which routes to `ask-human`. The review material holds the
failed command and its error output.

The `implement` node discards every uncommitted change and untracked
file outside `.workgraph/` on every entry, with the command of `reset-tree`. It
discards those present before the run started too.

## Reference

The `wg` workflow is a full example with the five node kinds; the reference
below uses two nodes.

```toml
description = "Implements a change."  # optional free text for list-workflows
start = "implement"          # entry node, required

[defaults]                   # the harness and the harness tables, overridable on each agent node
harness = "claude"           # "claude", "codex", "pi", "copilot", "amp", or "antigravity"

[defaults.claude]            # the harness table of Claude
model = "sonnet"
effort = "medium"

[nodes.implement]
agent = "implement"          # agent definition name (see agent-definitions.md)
outcomes = ["done"]          # closed set; the agent must report one of these
store = "summary"            # the slot keeps the node's last handoff

[nodes.implement.budget]
visits = 3                   # the third ended node run reaches the visit budget

[nodes.implement.budget.transitions]
visits = "END"               # the run takes it at the reached visit budget

[nodes.implement.transitions]
done = "test"                # every outcome needs a transition

[nodes.test]
command = "uv run pytest"    # the exit code selects the outcome
outcomes = [                 # exit 0 -> pass, anything else -> fail
  { name = "pass", exit = 0, tone = "success", handoff = "forward" },
  { name = "fail", exit = "catchall", tone = "failure" },
]
read = ["summary"]           # slots delivered on entry, in this order

[nodes.test.transitions]
pass = "END"
fail = "implement"
```

A third node kind fans out:

```toml
[nodes.checks]
map = ["lint", "typecheck"]  # nodes declared in this workflow, run in parallel
outcomes = [                 # pass iff every branch gives pass, else fail
  { name = "pass", all = "pass", tone = "success" },
  { name = "fail", tone = "failure" },
]

[nodes.checks.transitions]
pass = "END"
fail = "implement"
```

A fourth node kind parks the run for a human decision:

```toml
[nodes.approve]
gate = "Ship the plan?"      # the question the human is asked

[nodes.approve.transitions]
accept = "build"             # both decisions need a transition
reject = "implement"
```

A gate node may name its decisions with `outcomes`:

```toml
[nodes.approve-design]
gate = "Plan from this design?"
outcomes = [
  { name = "plan", tone = "success" },
  { name = "revise", tone = "attention", feedback = true },
  "drop",
]

[nodes.approve-design.transitions]
plan = "plan"
revise = "design"
drop = "END"
```

A gate node without `outcomes` has this list:

```toml
outcomes = [
  { name = "accept", tone = "success" },
  { name = "reject", tone = "attention", feedback = true },
]
```

A fifth node kind, the steer node, parks the run for the human:

```toml
[nodes.implement.transitions]
done = "find-commit"
blocked = "ask-human"

[nodes.pr.transitions]
done = "END"
blocked = "ask-human"

[nodes.ask-human]
steer = "A node is blocked. Remove the cause, then resume."
```

A command node may declare `script = "<file name>"` in place of `command`. A
script node declares `outcomes` as any command node does.

## Outcome entries and tones

The `outcomes` of an agent node is a non-empty list of outcome entries. An
outcome entry is a non-empty string or a table. The string `"x"` is short for
`{ name = "x" }`. A table holds `name`, a non-empty string, and may hold `tone`.
One list may mix both forms.

```toml
[nodes.implement]
agent = "implement"
outcomes = ["done", { name = "blocked", tone = "failure" }, { name = "stale", tone = "attention" }, { name = "skip" }]
```

`tone` takes one of four values:

| Tone | Meaning | Color | Glyph |
| --- | --- | --- | --- |
| `success` | The node did its job. | green | `✓` |
| `attention` | The run goes on, but something deserves a look. | yellow | `!` |
| `failure` | The node did not do its job. | red | `✗` |
| `neutral` | A routing choice with no verdict. | white | `·` |

`show-journal --graph` draws a node run that ended with an outcome with the
glyph and the color of the tone of its outcome. The `show-journal` event lines
and `show-node` use the color (see [Commands](commands.md)).

- An outcome entry without `tone` has the tone `neutral`.
- The default decisions have fixed tones. A gate node without `outcomes` has
  `accept`, which is `success`, and `reject`, which is `attention`.
- An outcome entry of an agent node, a command node, a map node, or a gate node
  has its own tone, also when its name is `pass`, `fail`, `accept`, or
  `reject`.
- The outcome schema and the prompt of an agent node run list the outcome names
  only, in the order of the outcome entries. workgraph checks the reported
  outcome against the names. The message
  `node '<node>': agent reported no outcome from [<outcomes>]` lists the names.

The `outcomes` of a gate node is a non-empty list of outcome entries, the
decisions of the gate node. An outcome entry is a name, or a table with `name`
and the optional keys `tone` and `feedback`. `feedback` is a boolean, and an
absent `feedback` equals `false`.

- The list is complete. A gate node with `outcomes` offers only the decisions of
  the list.
- Every decision needs a transition.
- A name has no special rule. A declared `reject` without `feedback = true`
  takes no feedback.

The `outcomes` of a command node, a script node included, is a non-empty list
of outcome entries. A command node declares each outcome entry as a table that
holds `name` and `exit`, and that may hold `tone` and `handoff`. `exit` selects
the outcome entry of a node run, and `handoff` selects the handoff of the node
run.

```toml
[nodes.review-tier]
script = "tier.py"
outcomes = [
  { name = "low", exit = 0 },
  { name = "standard", exit = 10 },
  { name = "high", exit = 11, tone = "attention" },
  { name = "error", exit = "catchall", tone = "failure" },
]
```

`exit` takes an integer from 0 to 255, a non-empty list of integers from 0 to
255, or the string `"catchall"`.

- An exit code appears at most once across the outcome entries of a node.
- Exactly one outcome entry declares `exit = "catchall"`. This outcome entry is
  the catch-all entry.
- A command node run ends with the outcome entry whose `exit` lists the exit
  code of the command. When no outcome entry lists the exit code, the node run
  ends with the catch-all entry.
- A command node run whose process a signal kills ends with the catch-all
  entry, when workgraph did not send the signal. Its exit code is `-<n>` for
  signal `<n>`.
- With sandboxing `"podman"`, the exit code is the exit code of the `podman`
  process (see [Sandboxing](sandboxing.md#container)).
- `tone` follows the rules of an agent node. An outcome entry without `tone`
  has the tone `neutral`.
- `END`, `CONTINUE`, and `FAILURE` cannot name an outcome of a command node.

In the example, `tier.py` exits with code 11, so the node run ends with `high`.
Its handoff holds the header with `exit 11 -> high`, then the last 100 lines of
stdout and of stderr. A crash with exit code 1 ends the node run with `error`.

The command writes no handoff. workgraph builds the handoff of the node run from
the node run output and the exit code, as the `handoff` of the chosen outcome
entry selects. An outcome entry without `handoff` has `"output"`.

| `handoff` | Handoff of the node run |
| --- | --- |
| `output` | the header, the `stdout:` section, and the `stderr:` section |
| `stdout` | the header and the `stdout:` section |
| `stderr` | the header and the `stderr:` section |
| `forward` | the handoff that the node run received, unchanged, with its original source |
| `none` | no handoff |

The header has four lines:

```
<command>
exit <code> -> <outcome>
<run record>/<node run>.stdout
<run record>/<node run>.stderr
```

- `<command>` is the node's `command` string as the workflow file declares it.
  For a script node, it is the resolved script path, shell-quoted.
- `<code>` is the exit code, and `<outcome>` is the name of the chosen outcome
  entry.
- Both paths are absolute and name the output files in the run record. A node
  run in a container reads these paths only through a mount that holds them.
- A section is the line `stdout:` or `stderr:`, then the last 100 lines of that
  output file. One blank line separates the header and each section. The text
  has no trailing newline.
- A section decodes the output file as UTF-8. An invalid byte reads as `�`.
- A section splits the output on `\n` only, drops the empty piece after a final
  newline, and keeps the last 100 lines. An output of 100 lines or fewer
  appears whole.
- An output file that holds zero bytes has no section. When both output files
  are empty, the text ends after the stderr path line.

The `outcomes` of a map node is a non-empty list of outcome entries. A map node
declares each outcome entry as a table that holds `name`, that may hold `tone`,
and that holds a condition, except on the last outcome entry.

```toml
[nodes.review]
map = ["spec-review", "standards-review", "overengineering-review", "test-review"]
outcomes = [
  { name = "stale", any = "stale", tone = "attention" },
  { name = "broken", any = "FAILURE", tone = "attention" },
  { name = "pass", all = "pass", tone = "success" },
  { name = "fail", tone = "failure" },
]
```

`map` lists the first node of each [branch](#branches).

- A condition is exactly one of `any` and `all`. Its value is one name or a
  non-empty list of names.
- `any` holds when at least one branch gives one of the names. `all` holds when
  every branch gives one of the names.
- `FAILURE` stands for a branch that a failure ended.
- The map node run ends with the first outcome entry whose condition holds,
  else with the last one. A list of one outcome entry is valid.
- A branch can give an outcome of one of its nodes when the transition of that
  outcome, or one of its transition entries, targets `END`. It can give every
  outcome of the only node of a branch without `transitions`, and every outcome
  of a node whose [budget transition](#budget-transitions), or one of its
  transition entries, targets `END`. It can also give `FAILURE`.
- Some branch can give each name of a condition. Each branch can give at least
  one name of an `all` condition.

In the example, the map node run ends with `stale` when a reviewer reports
`stale`, also when another reviewer fails.

The loader refuses the workflow with one of these messages, each after
`<workflow>: node '<node>': `. `<n>` counts the outcome entries from 1.

- `'outcomes' must be a non-empty list of non-empty strings and tables`, for a
  value that is not a list, for an empty list, and for a list with an item that
  is neither a non-empty string nor a table
- `a command node must declare a non-empty 'outcomes' list`, for a command node
  or a script node without `outcomes`
- `a map node must declare a non-empty 'outcomes' list`, for a map node without
  `outcomes`
- `'outcomes': outcome entry <n>: unknown key '<key>'`
- `'outcomes': outcome entry <n>: missing 'name'`
- `'outcomes': outcome entry <n>: 'name' must be a non-empty string`
- `'outcomes': outcome entry <n>: 'tone' must be "success", "attention", "failure", or "neutral"`
- `'outcomes': outcome entry <n>: outcome '<name>' is already declared`, for a
  name that an earlier outcome entry declares, in either form
- `'<name>' is reserved and cannot name an outcome`, for the name of both forms
- `'outcomes': outcome entry <n>: a command node declares each outcome entry as a table`,
  for a string entry
- `'outcomes': outcome entry <n>: a map node declares each outcome entry as a table`,
  for a string entry
- `'outcomes': outcome entry <n>: missing 'exit'`
- `'outcomes': outcome entry <n>: 'exit' must be an integer from 0 to 255, a non-empty list of integers from 0 to 255, or "catchall"`
- `'outcomes': outcome entry <n>: exit code <code> is already declared`, for a
  code that an earlier outcome entry or an earlier item of the same list
  declares
- `'outcomes': outcome entry <n>: exit = "catchall" is already declared`
- `'outcomes': no outcome entry declares exit = "catchall"`
- `'outcomes': outcome entry <n>: 'handoff' must be "output", "stdout", "stderr", "forward", or "none"`
- `'outcomes': outcome entry <n>: an agent node cannot declare 'exit'`, and the
  same message with `'handoff'`, `'feedback'`, `'any'`, or `'all'`
- `'outcomes': outcome entry <n>: a command node cannot declare 'feedback'`, and
  the same message with `'any'` or `'all'`, also for a script node
- `'outcomes': outcome entry <n>: a gate node cannot declare 'exit'`, and the
  same message with `'handoff'`, `'any'`, or `'all'`
- `'outcomes': outcome entry <n>: a map node cannot declare 'exit'`, and the
  same message with `'handoff'` or `'feedback'`
- `'outcomes': outcome entry <n>: 'feedback' must be a boolean`
- `'outcomes': outcome entry <n>: '<any or all>' must be a non-empty string or a non-empty list of non-empty strings`
- `'outcomes': outcome entry <n>: declare only one of 'any' and 'all'`
- `'outcomes': outcome entry <n>: every outcome entry but the last holds 'any' or 'all'`
- `'outcomes': outcome entry <n>: the last outcome entry holds no 'any' and no 'all'`
- `'outcomes': outcome entry <n>: '<any or all>': no branch gives the outcome '<name>'`.
  `<name>` is the first such name of the list.
- `'outcomes': outcome entry <n>: 'all': the branch '<first node>' gives none of the names`.
  `<first node>` names the first such branch in `map` order.
- `missing a transition for outcome '<name>'`, for an outcome or a decision
  without a transition
- `transition key '<key>' is not an outcome of the node`

## Branches

`map` lists the first node of each branch. A branch holds that node and every
node that transitions and [budget transitions](#budget-transitions) reach from
there.

```toml
[nodes.review]
map = ["spec-review", "test-review"]
outcomes = [
  { name = "stale", any = "stale", tone = "attention" },
  { name = "broken", any = "FAILURE", tone = "attention" },
  { name = "pass", all = "pass", tone = "success" },
  { name = "fail", tone = "failure" },
]
transitions = { stale = "END", broken = "END", pass = "END", fail = "END" }

[nodes.spec-review]
agent = "spec-review"
outcomes = ["pass", "fail", "stale"]
transitions = { pass = "validate-spec-review", fail = "END", stale = "END" }

[nodes.validate-spec-review]
script = "validate-spec-review.py"
outcomes = [
  { name = "pass", exit = 0, tone = "success", handoff = "forward" },
  { name = "fail", exit = "catchall", tone = "failure" },
]
transitions = { pass = "END", fail = "spec-review" }

[nodes.test-review]
agent = "test-review"
outcomes = ["pass", "fail"]
```

In the example, the branch of `spec-review` holds `spec-review` and
`validate-spec-review`, and the branch of `test-review` holds `test-review`.

- A branch holds agent nodes and command nodes, and it may go back to one of
  its nodes. A node belongs to at most one branch.
- A transition of a fanned-out node is a target string or a list of
  [transition entries](#transition-entries). A target is a node of the same
  branch, or `END`.
- The target `END` ends the branch, and the branch gives the outcome of its
  last node run.
- The `transitions` of a fanned-out node name every outcome. The only node of a
  branch may have no `transitions`, and each of its outcomes then ends the
  branch.
- A fanned-out node may declare `budget`, with the keys and the shapes of every
  other node.
- The budget transition of a fanned-out node targets `END` or a node of the same
  branch. A node that only a budget transition reaches belongs to the branch,
  and the rules of a branch apply to it.
- A budget transition that targets `END` adds every outcome of its node to the
  outcomes that the branch can give.
- A fanned-out node cannot transition to `CONTINUE`.
- A fanned-out node is not the start node, and no transition from outside its
  branch targets it.
- Nodes of one branch may declare the same [`store`](#store).

The branches of one map node run in parallel, so they share no value that one of
them changes:

- When one branch changes a value, no other branch of the map node changes it or
  reads it. The rule covers variables, visit counts, and visit budgets.
- A node run changes the visit count of its node. A transition entry changes
  each value of its [`add`, `sub`, and `set`](#add-sub-and-set). A `when` reads
  each value that it names, thresholds included. The transition entries of a
  budget transition follow the same rules.
- A node with a [visit budget](#visit-budget) reads its visit count and its
  visit budget.
- A node that is not fanned out may read and change every one of these values.
  A branch may read a value that no other branch changes, such as
  `review.visits`.
- A transition and a budget transition of a fanned-out node change no limit.
  Their `when` may read a limit.

The loader refuses the workflow with one of these messages, each after
`<workflow>: `. It reports the first four before the others.

- `node '<map>': fanned-out node '<node>' does not exist`
- `node '<map>': fanned-out node '<node>' is a <kind> node`, for a map, gate, or
  steer node in a branch
- `node '<map>': fanned-out node '<node>' is in the branches '<first node>' and '<first node>'`,
  with the branches in `map` order
- `node '<map>': fanned-out node '<node>' is already fanned out by map node '<map>'`,
  for a node in the branches of two map nodes
- `<place>: transition target '<node>' is fanned out by map node '<map>'`, for a
  transition or a budget transition from outside the branches
- `start node '<node>' is fanned out by map node '<map>'`
- `node '<node>': 'store': slot '<slot>' is already declared by node '<other>', and map node '<map>' runs both in parallel`,
  for one slot in two branches of one map node
- `node '<node>': missing a transition for outcome '<outcome>'`, for a later
  node of a branch, for a first node with `transitions`, and for a first node
  without `transitions` in a branch of several nodes
- `node '<node>': 'transitions.<key>': a fanned-out node cannot transition to 'CONTINUE'`,
  with `transition entry <n>: ` before the reason for an entry of a list
- `node '<node>': 'budget.transitions.visits': a budget transition cannot target 'CONTINUE'`,
  with `transition entry <n>: ` before the reason for an entry of a list
- `node '<node>': 'transitions.<key>': transition entry <n>: '<operation>.<limit>': a fanned-out node cannot change a limit`,
  also with `'budget.transitions.visits'` in place of `'transitions.<key>'`
- `node '<map>': branch '<first node>' changes '<value>', and branch '<first node>' reads or changes it`.
  The line names the branch that changes the value first. When both branches
  change it, the line names them in `map` order.

### Node runs of a branch

- The branches of a map node run run in parallel, and each branch runs its
  nodes one after the other. The map node run ends when every branch has ended.
- The first node of a branch receives the handoff that the map node received.
  Each later node receives the handoff that the previous node run of its branch
  passes on.
- At the end of each node run with an outcome, workgraph adds its cost to the
  spent cost, runs steps 1 to 4 of the
  [order at the end of a node run](#order-at-the-end-of-a-node-run), and, when
  the chosen target is not `END`, checks the budgets in the branch. It then
  stores the agent session, writes the slot, changes the entry of its branch in
  [`fan_out`](#journal-events), and saves all of them in the run state together.
  It checks the budgets of the map node after the map node run.
- A `when` in a branch reads `spent_cost` with the cost of every ended node run
  of every branch. It reads `spent_time` as the spent time at the start of the
  map node run plus the time since then.
- A node run that fails ends its branch, and the branch gives `FAILURE`,
  whatever an earlier node run gave. The other branches go on.
- Each branch receives the instruction of the run state and drops it on its
  own, by the rules of [`resume --instruction`](commands.md). The run state
  keeps it until the map node run ends with an outcome.

The check in a branch reads the spent time and the spent cost of the whole run
at that moment, and it takes the first reached budget in this order:
`budget.time_hard`, `budget.time_soft`, `budget.cost`, and the
[visit budget](#visit-budget) of the node.

- A reached limit stops the branch before its next node. Each other branch
  finishes its node run in progress. It then ends and keeps its result at the
  target `END`, and it stops at any other target.
- A visit budget with a budget transition takes the
  [budget transition in the branch](#budget-transitions), and the other branches
  go on.
- A visit budget without a budget transition stops the branch before its next
  node, and the other branches go on to their end.
- A node run that fails ends its branch, and workgraph checks no budget at its
  end.
- While the run state holds [`continue`](#budget-transitions), the map node is
  the target of a budget transition. workgraph then checks no limit in its
  branches. It still checks the visit budgets of the branch nodes.

A branch waits for a visit budget when its last node run with an outcome reached
a visit budget without a budget transition, also when a limit was the first
reached budget of that node run. It waits while the visit count is at or past the
current visit budget, and it does not wait for a visit budget that the workflow
file no longer declares. Its entry in [`fan_out`](#journal-events) names the
visit budget as `awaited_visit_budget`. A branch that waits starts no node run
and writes no event.

The first row that applies decides the result of the map node run. The check
reads the spent amounts at the end of the map node run.

| State at the end of the map node run | Result |
| --- | --- |
| The hard limit killed a node run of a branch, or left no time to start the next one | The [result of a kill](#time-budget) |
| Every branch gave an outcome or failed | The map node gives its outcome, and workgraph checks the budgets after it |
| The map node run started no fanned-out node run, because every branch that is left waits | The [budget stop](#time-budget) of the visit budgets, also at a reached limit |
| A limit is reached, and the run state holds no `continue` | The limit takes its [budget transition](#budget-transitions), with the map node as the `CONTINUE` node and the handoff that the map node received. Without a budget transition, it gives the budget stop |
| A limit is reached, and the run state holds `continue` | The budget stop of the limit |
| No limit is reached | The budget stop of the visit budgets |

In every row but the second, the map node run has no outcome and counts no
visit, and the run state keeps the fan-out, the instruction, and `continue`.
When a budget ends the map node run, its `end` event carries `failure` with the
message of the budget stop, such as `node 'review': budget.cost of 30 USD reached`
for a limit. Each budget stop is at the map node, with the handoff that the map
node received.

### A fan-out over several map node runs

A map node run goes on with the fan-out that the run state holds for its map
node under [`fan_out`](#journal-events). Without one, it starts a new fan-out.
An interrupt, a SIGKILL of workgraph, or a hard limit kill ends a map node run
and leaves the fan-out unfinished, and so does a reached budget that stops a
branch.

A map node run that ends with an outcome finishes its fan-out, with one
exception. When the condition of its outcome entry is `any = "FAILURE"` or
`any = ["FAILURE"]` and its chosen target is a steer node, the run state keeps
the fan-out. A resume at that park therefore runs only the failed branches.
After a park through any other outcome entry, the resume runs every branch from
its first node. The workflow file that the map node run read decides this, so a
change of the file during the park does not change it.

When a map node run goes on with a fan-out:

- A branch that gave an outcome keeps the outcome and its block. It starts no
  node run, so it adds no cost and no visit.
- Every other branch starts at the node where it stopped, with the handoff that
  this node had received or was about to receive. This applies to a branch that
  failed, that the interrupt or the kill cut, that had no time left for its
  next node, or that a reached budget stopped. An agent node resumes its
  [agent session](#agent-sessions). A
  [branch that waits](#node-runs-of-a-branch) starts no node run.
- The visit counts keep their values.
- A slot that a node of another branch writes has the value that it held at the
  start of the fan-out. Every other slot has its current value.
- The block of a branch whose node runs only forwarded the handoff of the map
  node, before and after the stop, is its first line alone.
- The outcome entries of the map node read the outcomes of all branches, and the
  handoff of the map node holds the blocks of all branches in `map` order.
- The `cost` of the map node run is the sum of the costs of the fanned-out node
  runs that it started.
- When no branch is left to run, the map node run starts no node run and takes
  its outcome at once. No node run receives the instruction, and the run drops
  it when the map node run ends.
- A new [`resume --instruction`](commands.md) goes to the first node run that
  starts in each branch that runs, also in a branch that dropped an earlier
  instruction. This also applies when the target of a budget transition forwards
  the new instruction to the map node. An instruction that the run state already
  held goes only to the branches that have not dropped it. A branch that gave an
  outcome receives none.

The map node run applies the workflow file that it reads to each branch:

| Branch | What the map node run does |
| --- | --- |
| It gave an outcome, and its first node is still in `map` | It keeps the outcome and the block |
| Its first node is no longer in `map` | It drops the entry, and the branch does not run |
| It gave no outcome, and its first node is still in `map` | It starts the branch at the node of its entry. When the branch no longer holds that node, it starts the branch at its first node with the handoff of the map node, and the entry keeps `awaited_visit_budget` |
| Its first node is new in `map` | It starts the branch at its first node with the handoff of the map node |

The outcome entries of that file read the kept outcomes, and the last entry
covers an outcome that no condition names. The branches of that file decide
which slots belong to another branch. `resume` and `status` do not check the
nodes that `fan_out` names.

### Loops in a branch

The loader accepts a loop without a bound. Each of these bounds a loop:

- a [visit budget](#visit-budget), with a budget transition such as
  `visits = "END"` or without one,
- a condition, such as `when = "spec-review.visits < 3"` on the transition that
  goes back,
- [`budget.cost`](#cost-budget), which does not stop a loop of command nodes
  alone, because they cost nothing,
- a time limit, [`budget.time_soft` or `budget.time_hard`](#time-budget).

A new fan-out keeps the visit counts, so a visit budget and a condition on a
visit count read the node runs of every fan-out of the run. A
[`set`](#add-sub-and-set) on a transition of the map node, such as
`set = { spec-review.visits = 0 }`, resets a visit count.

### A review that does not always run

The first node of such a branch is a command node that decides whether the rest
of the branch runs. It carries the name of the review, because the first node of
a branch names the block.

```toml
[nodes.review]
map = ["spec-review", "security-review"]
outcomes = [
  { name = "error", any = "error", tone = "attention" },
  { name = "broken", any = "FAILURE", tone = "attention" },
  { name = "pass", all = ["pass", "skipped"], tone = "success" },
  { name = "fail", tone = "failure" },
]
transitions = { error = "ask-human", broken = "ask-human", pass = "pr", fail = "implement" }

[nodes.security-review]
command = "sh .workgraph/scripts/needs-tier.sh standard"
outcomes = [
  { name = "needed", exit = 0, handoff = "forward" },
  { name = "skipped", exit = 10, handoff = "none" },
  { name = "error", exit = "catchall", tone = "failure" },
]
transitions = { needed = "security-review-agent", skipped = "END", error = "END" }

[nodes.security-review-agent]
agent = "security-review"
store = "security-review"
outcomes = ["pass", "fail"]
transitions = { pass = "END", fail = "END" }
```

`needs-tier.sh` stands for a script of the project that exits with 0 when the run
needs the review and with 10 when it does not.

- A skipped review starts no agent. Its block is the line
  `security-review: skipped`.
- `all = ["pass", "skipped"]` counts a skipped review as passed. With
  `all = "pass"` alone, the last outcome entry covers a skipped branch, and the
  loader does not report it.
- A skipped review writes no slot, so the slot keeps the review of an earlier
  round. To replace it, the command node declares the same
  [`store`](#store) as its agent node, and `skipped` takes `handoff = "stdout"`.
  The handoff of the command node run then replaces the slot and stands in the
  block.

## Harness tables and argument lists

A harness table is the table `[defaults.<harness>]` of one harness:
`[defaults.claude]`, `[defaults.codex]`, `[defaults.pi]`, `[defaults.copilot]`,
`[defaults.amp]`, or `[defaults.antigravity]`. It holds the `model`, the `effort`, and the argument lists
of that harness. `[defaults]` holds `harness`, `access`, and the harness
tables. Each harness table is optional, and each key of a harness table is
optional.

An agent node looks for its settings in three places, in this order: the node,
its [shared settings](#shared-settings), and the harness table.

- `harness` is the `harness` of the node, else of its shared settings, else of
  `[defaults]`.
- `model` and `effort` are the value of the node, else of its shared settings,
  else of the harness table of the node's harness. The harness table of another
  harness does not apply to the node.
- `model` and `effort` must resolve from one of the three places. The load fails
  otherwise.
- An argument list that no place sets is empty.

The workflow file sets no harness command. The `[harnesses]` table of the
[configuration files](configuration.md#harnesses) sets it.

`arguments` and `resume_arguments` are argument lists. Each is a list of
strings, and each item is one argument.

- `arguments` is the argument list of a fresh spawn. `resume_arguments` is the
  argument list of a resumed spawn.
- A list of a node replaces the list of its shared settings, and a list of
  shared settings replaces the list of the harness table. workgraph merges no
  list, so a node that needs an item of a replaced list repeats it.
- A fresh spawn takes the first `arguments` that is set in the node, its shared
  settings, and the harness table, in this order.
- A resumed spawn takes the first list that is set in the same order of places,
  and in each place `resume_arguments` comes before `arguments`. The
  `arguments` of a node therefore win over the `resume_arguments` of its shared
  settings and of the harness table.
- An empty list counts as set, and the lists after it in the order do not
  apply. A node with `resume_arguments = []` gives its resumed spawn no item.
  Without any list in the three places, a resumed spawn takes no item.
- workgraph passes no tool argument, no permission argument, no Codex sandbox
  argument, no web search override, and no `--trust` of its own. The author
  passes them in the argument lists, with the names and the syntax of the
  harness of the node. A node without them runs with the default tools and
  permissions of its harness.

This excerpt of a workflow file holds a harness table for Claude and for Codex
and a node that sets its own `arguments`:

```toml
[defaults]
harness = "claude"

[defaults.claude]
model = "opus"
effort = "high"
arguments = [
  "--permission-mode", "dontAsk",
  "--disallowedTools", "ScheduleWakeup",
  "--settings", '{"env": {"CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS": "1800000"}}',
]

[defaults.codex]
model = "gpt-6.2-sol"
effort = "high"
arguments = [
  "--skip-git-repo-check", "--sandbox", "workspace-write",
  "-c", 'sandbox_workspace_write.writable_roots=["{run_git_directory}", "{working_tree_git_directory}"]',
  "-c", "features.unbounded_connection_retries=false",
]

[nodes.review]
agent = "spec-review"
arguments = ["--permission-mode", "dontAsk", "--allowedTools", "Bash, Read, Glob, Grep"]
```

- The node `review` takes the model and the effort of `[defaults.claude]`. Its
  `arguments` replace the Claude list of the harness table, so a spawn of
  `review` passes `--permission-mode dontAsk` and `--allowedTools`, and passes
  neither `--disallowedTools` nor `--settings`.
- A Codex node that sets no list passes the `arguments` of `[defaults.codex]`
  on a fresh spawn and on a resumed spawn.
- The items `{run_git_directory}` and `{working_tree_git_directory}` are
  [path placeholders](#path-placeholders). workgraph replaces them with the run
  git directory and the working tree git directory.

Without `--allowedTools` in the argument lists, Claude's permission settings
apply. Under `--permission-mode dontAsk`, Claude denies a tool those settings do
not pre-approve.

Without `--allow-tool` in the argument lists, Copilot runs the tool calls that
read files and the shell commands that Copilot recognizes as read-only, such as
`git status`. Copilot denies every file edit and every other shell command. A
denial does not fail the spawn. The spawn ends with exit code 0, and the agent
reports its outcome. With the items `--allow-tool` and `shell(git:*)` in
`arguments`, Copilot runs every `git` shell command and still denies `touch`.
`copilot help permissions` prints the rule syntax.

Without `--dangerously-skip-permissions` in the argument lists of an Antigravity
node, a command that `agy` denies ends the turn without an outcome.

A Codex node whose argument list passes the `writable_roots` override with the
`{run_git_directory}` path placeholder can write the run git directory, its
hooks and its `config` included. A Codex node whose list passes the
`{working_tree_git_directory}` path placeholder in that override can run
`git add` and `git commit` in a linked worktree.

## Shared settings

A table `[shared.<name>]` of a workflow file holds settings for several agent
nodes or command nodes. The table is not a node. It never runs, and
[`workgraph viz`](commands.md) does not draw it. An agent node or a command
node, a script node included, takes the settings with `use = "<name>"`. `use`
holds one name of a table of the same workflow file.

This excerpt of a workflow file holds two tables and four nodes that take them:

```toml
[shared.review]
arguments = ["--permission-mode", "dontAsk", "--allowedTools", "Bash, Read, Glob, Grep"]
read = ["design", "reply"]
outcomes = ["pass", "fail", "stale"]
access = ["system", "claude", "tree-ro", "git-ro", "github-read"]

[shared.validate-review]
script = "validate-review.py"
access = ["system", "github-read"]
outcomes = [
  { name = "pass", exit = 0, tone = "success", handoff = "forward" },
  { name = "fail", exit = "catchall", tone = "failure" },
]

[nodes.spec-review]
use = "review"
agent = "spec-review"
store = "spec-review"
transitions = { pass = "validate-spec-review", fail = "END", stale = "END" }

[nodes.validate-spec-review]
use = "validate-review"
read = ["design", "spec-review"]
transitions = { pass = "END", fail = "spec-review" }

[nodes.test-review]
use = "review"
agent = "test-review"
store = "test-review"
access = ["system", "claude", "tree-ro", "git-ro", "github-read", "uv", "podman"]
transitions = { pass = "validate-test-review", fail = "END", stale = "END" }

[nodes.validate-test-review]
use = "validate-review"
read = ["design", "test-review"]
transitions = { pass = "END", fail = "test-review" }
```

- A key of the node replaces the whole value of the same key of the table.
  workgraph merges no list. In the example, `test-review` gets exactly the seven
  names of its own `access`.
- A node that sets `arguments` takes no `resume_arguments` of the table (see
  [Harness tables and argument lists](#harness-tables-and-argument-lists)).
- Every check of a node applies to the node with its shared settings. A node
  with `command` whose table holds `agent` therefore declares two kinds, and the
  loader refuses it.
- Nodes that take the same table share no state. Each node keeps its own
  [agent session](#agent-sessions), visit count, and node run names.
- The table accepts `agent`, `command`, `script`, `harness`, `model`, `effort`,
  `arguments`, `resume_arguments`, `outcomes`, `access`, `read`, and `store`.
  Each key has the shape that it has on a node. The table refuses every other
  key, `use`, `transitions`, and `budget` included.
- The loader checks the keys and the shapes of every table, also of a table that
  no node uses. It accepts a table that no node uses.
- The loader checks the `outcomes` of a table by the rules of the kind that the
  table declares: an agent node with `agent`, else a command node with `command`
  or `script`. A table without `agent`, `command`, and `script` gets only the
  checks that all kinds share. The check of a node that takes such a table
  refuses `any` and `all`.
- The loader looks for the agent definition and the script of a node only, never
  of a table.

The loader refuses the workflow with one of these messages:

- `<workflow>: 'shared' must be a table`
- `<workflow>: 'shared.<name>' must be a table`
- `<workflow>: [shared.<name>]: unknown key '<key>'`
- `<workflow>: [shared.<name>]: '<key>' must be <shape>`
- `<workflow>: [shared.<name>]: ` and the text that follows `node '<node>': ` for
  the same fault in the [`outcomes`](#outcome-entries-and-tones) of a node
- `<workflow>: node '<node>': 'use' must be a non-empty string`
- `<workflow>: node '<node>': 'use': the workflow declares no table [shared.<name>]`
- `<workflow>: node '<node>': a <kind> node cannot declare 'use'`, for a map
  node, a gate node, and a steer node

## The argv of a spawn

`<items>` is the argument list of the spawn, after the replacement of the path
placeholders. A fresh spawn takes its `arguments` list, and a resumed spawn
takes the list that the resume rule gives. The harness command of the
[configuration files](configuration.md#harnesses) replaces the first argv item.

| Harness | Fresh spawn | Resumed spawn |
| --- | --- | --- |
| Claude | `claude -p --output-format stream-json --verbose --forward-subagent-text --json-schema <schema> --agents <agents JSON> --agent <agent> --model <model> --effort <effort> <items>` | The fresh argv with `--resume <session>` before `<items>` |
| Codex | `codex exec --json --model <model> --effort <effort> -c developer_instructions=<prompt> --output-schema <path> <items> -` | The fresh argv with `-C . resume <session>` before `-` |
| Pi | `pi --mode json --model <model> --thinking <effort> --system-prompt <prompt> --append-system-prompt <instruction> <items>` | The fresh argv with `--session <session>` before `<items>` |
| Copilot | `copilot --output-format json --add-dir <agent directory> --agent <agent> --model <model> --reasoning-effort <effort> <items>` | The fresh argv with `--resume=<session>` before `<items>` |
| Amp | `amp --execute=<message> --stream-json --no-archive-after-execute --mode <model> <items>`, with `--effort <effort>` before `<items>` when the model holds `/` | `amp threads continue <session> --execute=<outcome instruction> --stream-json <items>` |
| Antigravity | `agy --output-format stream-json --disable-slash-commands --json-schema <path> --add-dir <agent directory> --model <model> --effort <effort> <items>` | The fresh argv with `--conversation <session>` before `<items>` |

- workgraph adds the items after its own arguments, in list order. A fresh
  Codex spawn passes the items before `-`. A resumed Codex spawn passes them
  before `-C . resume <session> -`. The argument `-` makes Codex read the prompt
  from stdin.
- workgraph checks nothing in an item. It does not check whether an item
  repeats or contradicts an argument that workgraph passes itself. The argv
  holds such an item unchanged.
- An author must not pass the arguments of the table above, because workgraph
  passes them itself.

The arguments below are highly recommended. A workflow passes them in its
argument lists, because workgraph passes none of them itself.

| Harness | Recommended arguments |
| --- | --- |
| Claude | `--permission-mode dontAsk`, `--disallowedTools ScheduleWakeup`, and `--settings` with `{"env": {"CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS": "1800000"}}` |
| Codex | In `arguments`: `--skip-git-repo-check`, `--sandbox workspace-write`, `-c sandbox_workspace_write.writable_roots=["{run_git_directory}", "{working_tree_git_directory}"]`, and `-c features.unbounded_connection_retries=false`. |
| Pi | None |
| Copilot | `--no-ask-user` and `--no-auto-update` |
| Amp | `--no-ide` |
| Antigravity | `--dangerously-skip-permissions` |

[Agent definitions](agent-definitions.md) describes the effect of the Claude
arguments on background work.

A resumed Codex spawn passes its argument list before `resume`. `--sandbox`,
`--approve-for-me`, `--add-dir`, and `--profile` therefore work in one
`arguments` list.

Codex refuses `--worktree`, `--subagents`, `--no-subagents`, `--service-tier`,
`--read-memories`, and `--no-read-memories` for a resumed session. A Codex node
with one of these options in `arguments` sets `resume_arguments` without that
option.

A resumed Codex spawn whose argument list sets no Codex sandbox does not keep
the Codex sandbox of its fresh spawn.

From Codex 0.175.0, `-c` and `--config` take only a key of the legacy list of
Codex. Codex fails the spawn on any other key, a nested key included, also
without `--strict-config`, with the error `unknown configuration field`. Such a
key goes in the `config.toml` of the [Codex home](configuration.md#mounts), or
in the profile file that `--profile` names.

## Path placeholders

A path placeholder is a text in an item of an argument list that workgraph
replaces with the absolute path of a git directory.

| Path placeholder | Replaced with |
| --- | --- |
| `{run_git_directory}` | the absolute path of the run git directory |
| `{working_tree_git_directory}` | the absolute path of the working tree git directory |

- workgraph replaces every occurrence of the exact text in an item, also when
  an item holds the text more than once.
- The rest of the item stays unchanged, other braces included, because an item
  can hold JSON or a TOML value.
- The path placeholders work in the argument lists of every harness, in a node
  list, in a list of [shared settings](#shared-settings), and in a harness table
  list, for a fresh spawn and for a resumed spawn.

In a linked worktree, the item
`{"a": "{run_git_directory}", "b": "{working_tree_git_directory}"} {other}`
becomes
`{"a": "<repository>/.git", "b": "<repository>/.git/worktrees/<name>"} {other}`.
The text `{other}` is no path placeholder, so it stays.

Two limits apply:

- workgraph inserts the path as it is. A path that holds a `"` therefore breaks
  a TOML value in an item, such as the `writable_roots` override.
- Outside a linked worktree, the run git directory and the working tree git
  directory are the same directory, so the two path placeholders give the same
  path.

A path placeholder has no value when the target directory is in no git
repository. Before the first node run, `workgraph run` and `workgraph resume`
check the argument lists of the agent nodes:

- The check reads the argument list of a fresh spawn, then the argument list of
  a resumed spawn, of every agent node, in the order of the workflow file.
- When such a list holds a path placeholder without a value, the command prints
  `<workflow>: node '<node>': '<placeholder>' has no value, because the target directory is in no git repository`
  on stderr and exits with code 1.
- The message names the first such node in the order of the workflow file. It
  names the first such path placeholder of the fresh list of that node, in item
  order and then in text order inside an item, else the first such path
  placeholder of its resume list.
- `run` exits before it creates the run record.
- `resume` exits before it appends the resume event. The journal holds no new
  resume event, and the state file stays unchanged.
- The check reads only the lists that an agent node takes. A list of shared
  settings or of a harness table that no agent node takes causes no failure,
  also when it holds a path placeholder.

## Access

A node declares `access = ["<name>", ...]` to list the catalog names that its
node runs receive. The `[mounts.<name>]` tables, the `[networks.<name>]`
tables, the `[variables.<name>]` tables, the `[containers.<name>]` tables, and
the `[groups]` table of the configuration files define the catalog; see
[Mounts](configuration.md#mounts),
[Network rules](configuration.md#network-rules),
[Variable entries](configuration.md#variable-entries),
[Container settings](configuration.md#container-settings), and
[Groups](configuration.md#groups). A name may be a group, and the node
gets every mount, network rule, variable entry, and container setting that the
group lists, through its nested groups too.

```toml
[defaults]
access = ["notes"]

[nodes.test]
command = "uv run pytest"
outcomes = [
  { name = "pass", exit = 0, tone = "success", handoff = "forward" },
  { name = "fail", exit = "catchall", tone = "failure" },
]
access = ["notes", "cache"]  # replaces the [defaults] value
```

- Each name is a non-empty string of ASCII letters, digits, `_`, and `-`. The
  list may be empty, and it may list a name twice.
- `access` may sit in `[defaults]`, in [shared settings](#shared-settings), and
  on a node. A node takes its own `access`, else the `access` of its shared
  settings, else the `[defaults]` value. A node with none of them has no access.
- A map node and a gate node cannot declare `access`. They ignore the
  `[defaults]` value.
- Every command that loads a workflow checks `access`, in both sandboxing
  modes.
- With `"podman"`, an agent node lists a home mount of its harness and a mount
  that holds the real path of the executable of its harness command.

The loader refuses the workflow with one of these messages:

- `<workflow>: node '<node>': 'access' must be a list of non-empty strings of ASCII letters, digits, '_', and '-'`
- `<workflow>: [defaults]: 'access' must be a list of non-empty strings of ASCII letters, digits, '_', and '-'`
- `<workflow>: node '<node>': a map node cannot declare 'access'`, and the
  same message for a gate node.

The workflow `wg` of this repository declares the access below on its agent nodes, command
nodes, and script nodes. `wg-eco` declares the same access as `wg`, `wg-eco-pi`
and `wg-ds` declare it with `pi` in place of `claude`, and the
[Documented catalog](sandboxing.md#documented-catalog) defines its names.

| Node | Access |
| --- | --- |
| `claim` | `system`, `claude`, `tree-ro`, `git-ro`, `github-claim` |
| `dispatch` | `system`, `claude`, `tree-ro`, `git-ro`, `github-read` |
| `diagnose` | `system`, `claude`, `tree-rw`, `git-ro`, `github-issues`, `uv`, `podman` |
| `reset-tree` | `system`, `tree-rw`, `git-rw` |
| `design`, `plan` | `system`, `claude`, `tree-ro`, `git-ro`, `github-issues` |
| `validate-plan` | `system`, `github-read` |
| `validate-acceptance` | `system`, `tree-ro`, `git-ro`, `github-read` |
| `implement` | `system`, `claude`, `tree-rw`, `git-rw`, `gitconfig`, `github-read`, `uv`, `podman` |
| `find-commit` | `system`, `tree-ro`, `git-ro` |
| `test` | `system`, `tree-rw`, `git-ro`, `uv`, `podman` |
| `acceptance` | `system`, `claude`, `pi`, `tree-ro`, `git-ro`, `github-read`, `uv`, `podman` |
| `review-loop` | `system`, `tree-rw`, `git-ro` |
| `spec-review`, `standards-review`, `overengineering-review` | `system`, `claude`, `tree-ro`, `git-ro`, `github-read` |
| `test-review` | `system`, `claude`, `tree-ro`, `git-ro`, `github-read`, `uv`, `podman` |
| `summary` | `claude` |
| `pr` | `system`, `claude`, `tree-ro`, `git-rw`, `gitconfig`, `github-pr` |

## Agent sessions

Every path back into an agent node resumes the agent session of the node's
latest node run in the run: a transition, in a branch too, a
[budget transition](#budget-transitions), a `CONTINUE`, a gate decision, a
fan-out, and a `workgraph resume`. A failed node run's session is resumed too.
[`resume --outcome`](commands.md#outcome-of-an-agent-node) starts no node
run of the node that receives the outcome, and a later node run of that node
resumes its agent session.

- A fresh spawn receives the run input, the slot blocks, then the handoff
  block, each part separated by one blank line.
- A resumed spawn receives the slot blocks, then the handoff block in the
  `Handoff from <source>:` form, without the run input. Without a handoff, the
  last part is the line `The run re-entered <node> with no handoff.`
- When a node run receives an instruction from `workgraph resume --instruction`,
  the instruction block is the last part of the prompt of a fresh spawn, a resumed
  spawn, and the fresh spawn of a fallback. The block is the line
  `Instruction from the human:`, then the text on the next lines, after one
  blank line.
- A resumed spawn takes the argument list of a resumed spawn, which the resume
  rule gives. The outcome request takes the same list.
- Every setting of a fresh spawn applies: the model, the effort, and the
  outcome schema. Claude resumes with `--resume <session>`
  and passes the agent definition again. The session keeps the definition of
  its first spawn, so an edited definition takes effect in a fresh session
  only. Codex runs
  `codex exec <arguments of a fresh spawn> -C . resume <session> -`. `-C .`
  makes the directory where the spawn starts, the target directory, the working
  directory of the resumed agent session. A resumed Codex spawn passes the
  prompt of the current agent definition. The agent session holds the prompt of
  its first spawn until Codex compacts it. At a compaction, Codex rebuilds the
  agent session with the prompt of the current spawn. An edited agent
  definition therefore takes effect in a resumed Codex agent session at its
  next compaction. A resumed Codex spawn passes the argument list of a resumed
  spawn before `-C . resume <session>`, and it passes no sandbox and no
  writable roots of workgraph. The argument list of a resumed spawn sets the
  Codex sandbox, with `--sandbox` as on a fresh spawn. Pi passes the arguments
  of workgraph of a fresh
  spawn again, `--system-prompt` included, then `--session <session>`, then the
  argument list of a resumed spawn. Copilot passes the arguments of workgraph of
  a fresh spawn again, `--agent` and `--add-dir` included, then
  `--resume=<session>`, then the argument list of a resumed spawn.
  Amp resumes with `amp threads continue <session>` and passes the outcome
  instruction alone in `--execute=<message>`, with `--stream-json`, then the
  argument list of a resumed spawn. It passes no `--mode`, no `--effort`, and no
  `--no-archive-after-execute`, because the agent session keeps the agent
  prompt, the model, and the effort of its fresh spawn. A fresh Amp spawn
  passes `--no-archive-after-execute`, which keeps the agent session
  resumable. Antigravity passes the arguments of workgraph of a fresh spawn
  again, `--add-dir` included, then `--conversation <session>`, then the
  argument list of a resumed spawn.
- A Copilot node run reads its agent session from the `sessionId` of the
  last `result` event, else from `data.sessionId` of the last `session.start`
  event. The `session.resume` event of a resumed spawn names no agent session.
- An Antigravity node run reads its agent session from the `conversation_id` of
  the last `init` event.
- The first node run of a node starts fresh. A new `run` wipes the run state
  directory and creates a new run record, so its first node run of each node
  starts fresh.
- A failed agent node run stores the agent session that its stdout names. When
  the stdout names none, it stores the agent session the node run resumed. A
  node run that fell back and made no outcome request stores only the agent
  session that the stdout of the fresh spawn names. A node run that made an
  outcome request stores the agent session that the stdout of the outcome
  request names, else the agent session that the outcome request resumed.
- An interruption during an agent node run that is not fanned out stores the
  session the node run's stdout names. When the stdout names none, it stores
  the session the node run resumed. An interruption during an outcome request
  stores the session that the stdout of the outcome request names, else the
  session that the outcome request resumed. The following `workgraph resume`
  resumes the stored session, under the message rules and the fallback of a
  resumed spawn.
- A cut node run that stores no session, such as one a SIGKILL ends, leaves
  the session in the run record. The entry of an agent node reads it when the
  run state stores no session for the node and the journal holds no `end`
  event for the node's latest node run.
  - The session comes from the stdout file of that node run. When the stdout
    names none, the session is the one in the node run's last `outcome_request`
    event. Without such an event, the session is the one in the node run's last
    `start` event, provided no `fallback` event of the node run follows that
    `start` event. Otherwise the spawn is fresh. The entry resumes a stored
    session before any session it reads.
  - The session in the node run's `start` event keeps its stored session cost,
    provided no `fallback` event of the node run follows that event. Every
    other session that the entry reads starts with no session cost.
  - The read covers fanned-out agent node runs on the re-entry of the map
    node.
  - A missing or unreadable stdout file names no session. A journal that is
    not valid JSONL leads to a fresh spawn.
- The `start` event carries `session` when the node run resumes one, the `end`
  event carries the session the node run ended with, and the run state keeps
  the latest session per node under `sessions`.
- The `start` and `end` events of a command or agent node run carry `head`,
  the output of `git rev-parse HEAD` in the run directory just before the
  event. The field is absent when the directory is not a git work tree, when
  the work tree has no commit, or when `git` is not on `PATH`. The `start` and
  `end` events of a map node run carry no `head`.

When a resumed spawn exits non-zero, the same node run spawns once more as a
fresh agent with the full prompt of a fresh spawn: the run input, the slot
blocks, the handoff, then the instruction block.

- The entry, the resumed spawn, and the fallback are one node run and one
  visit. The resumed spawn's cost and time count toward the run.
- The fresh spawn of the fallback takes the argument list of a fresh spawn, as
  the first spawn of the node run does.
- The `fallback` event carries `node`, the node run name, and `error`, the
  exit message of the resumed spawn.
- Before the fresh spawn, workgraph renames the resumed spawn's output files
  to `<node run>.resume.stdout` and `.resume.stderr`. The fresh spawn writes
  its prompt to `<node run>.prompt` again. The plain files `.prompt`,
  `.stdout`, and `.stderr` always hold the spawn that ended the node run.
- Amp refuses to continue an archived agent session. Amp writes the refusal to
  stderr, writes no stream output, and exits 1, so the node run falls back to a
  fresh spawn that passes the agent prompt and starts a new agent session.
- Amp exits 1 after an error `result` line. A resumed Amp spawn that ends on
  such a line therefore falls back to a fresh spawn, as any resumed spawn that
  exits non-zero does. The Amp error is the `error` field of that line, in the
  stdout file of the spawn. The stdout file is `<node run>.stdout`. For the
  resumed spawn of a node run that fell back, it is `<node run>.resume.stdout`.
- Only a non-zero exit of a resumed spawn causes a fallback. A first entry
  that exits non-zero, a spawn failure, a hard time limit, and a fresh spawn
  that exits non-zero after a fallback are node failures.
- A first spawn, or the fresh spawn of a fallback, that exits non-zero fails the
  node run with `node '<node>': agent exited with code <n>: <message>` when the
  harness reads an error message of the agent from the output, else with
  `node '<node>': agent exited with code <n>`. The `error` of the `fallback`
  event holds no error message of the agent.
- The suffix `: <message>` appears for every harness that reads an error message
  of the agent from the output:
  - Copilot, when the `exitCode` of the last `result` event is not 0, reads the
    `message` of the last `session.error` event whose `message` is a string.
  - Codex reads the `message` of the `error` object of the first `turn.failed`
    event, or that `error` when it is a string.
  - Pi reads the `errorMessage` of the last assistant `message_end` when its
    `stopReason` is `error` or `aborted`.
  - Amp reads the `error` of the last `result` line when its `is_error` is true,
    or its `subtype` when that `error` is not a string. Without a `result` line,
    Amp reads the `error` of the last `system` line that holds a non-empty
    string `error`.
  - Claude reads the `result` of the last `result` event when its `is_error` is
    true and that `result` is a string.
  - Antigravity reads the `error` of the last `result` event when its `status`
    is not `SUCCESS` and that `error` is a string.
- An observed case is a Copilot spawn that writes the `session.error` message
  `400 The response was filtered due to the prompt triggering the content management policy.`
  and exits with code 1.

When the first spawn, or the fresh spawn of a fallback, exits with code 0,
reports no outcome of the node, and names an agent session in its stdout, the
same node run makes one outcome request. The outcome request is a spawn that
resumes that agent session. Its prompt is this message and nothing else, with no
instruction block:

> workgraph received no outcome from your last run of this node. Either your
> last message was not the outcome report, or the harness stopped background
> work that still ran after your last message. Check the state of your work, and
> complete it when it is not complete. Wait until all your background work has
> ended. Then report your outcome.

- The outcome request applies to every harness and to fanned-out agent node
  runs. It takes the argument list of a resumed spawn and passes the settings
  of a resumed spawn.
- The node run keeps its name and counts one visit. A node run makes one
  outcome request at most. A later node run of the same node makes its own.
- The cost of the node run is the sum of the costs of its spawns, also when the
  node run fails. The cost of the outcome request excludes the cost that its
  agent session held before it. The hard time limit covers every spawn of the
  node run, so the outcome request starts with the time of the earlier spawns
  spent.
- Before the outcome request, workgraph renames the files `<node run>.prompt`,
  `.stdout`, and `.stderr` to `.no-outcome.prompt`, `.no-outcome.stdout`, and
  `.no-outcome.stderr`. The outcome request writes the plain files.
- The `outcome_request` event carries `node`, the node run name, `error`, the
  message `node '<node>': agent reported no outcome from [<outcomes>]`, and
  `session`, the agent session that the outcome request resumes.
- An outcome request that reports no outcome fails the node run with that
  message. An outcome request that exits non-zero fails the node run with
  `node '<node>': agent exited with code <n>: <message>` when the harness reads
  an error message of the agent from the output, else with
  `node '<node>': agent exited with code <n>`, and it causes no fallback.
- A spawn that exits with code 0, reports no outcome, and names no agent session
  fails the node run with the `reported no outcome` message, with no outcome
  request. A spawn that exits non-zero, a spawn failure, a hard time limit, and
  a failure that workgraph reads from the output, such as
  `node '<node>': agent reported an error`, lead to no outcome request.

## Scripts

A command node declares `script = "<file name>"` in place of `command`. The
value is the file name with its extension, such as `script = "check.sh"`.
workgraph looks for `scripts/<file name>` in the target level, the invocation
level, and the home level. The strongest level that holds the file wins.
workgraph adds no extension.
This repository holds the scripts `validate-plan.py`,
`validate-acceptance.py`, and `find-commit.py`. Its
workflows run `validate-plan.py` at their `validate-plan` node to check the
plan against the specification. They run `validate-acceptance.py` at their
`validate-acceptance` node to check the entries, the head, and the
specification hash of the acceptance evidence. They run `find-commit.py` at
their `find-commit` node to check whether `implement` made a commit since the
review.

The loader resolves the script of every script node, fanned-out nodes
included. It refuses the workflow when the user that runs workgraph cannot
execute the resolved file. The message is
`<workflow>: node '<node>': 'script': script file <resolved path> is not executable`.
The check applies to `.py` files too and reads only the file of the strongest
level. `run` exits 1 and creates no run record. `run` and `resume` resolve the
script again each time they load the workflow.

workgraph spawns the resolved file as the whole argv, with no stdin, in the
target directory. The shebang of the file selects the interpreter. A `.py` file
has no special case. The exit code of the script selects the outcome, by the
[outcome entries](#outcome-entries-and-tones) of the node.
`WORKGRAPH_STORE`, `WORKGRAPH_HANDOFF`, `WORKGRAPH_INSTRUCTION`, the output
files, the hard time limit, and interrupts follow the command node rules.

On the host, a file deleted after the load, a shebang that names a missing
interpreter, and a file with no shebang each end the node run with the node
failure `node '<node>': spawn failure: <error>`. The run stops and
`workgraph run` exits with code 2.

workgraph has no dependency feature. A script brings its dependencies through
its shebang. This shebang block declares the dependencies of a Python script:

```python
#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["<package>"]
# ///
```

uv reads the block, builds a cached environment with the dependencies, and runs
the script in it.

## Store

An agent node or a command node declares `store = "<slot>"` to name the slot it
writes. An agent node or a command node declares `read = ["<slot>", ...]` to
name the slots it receives, in delivery order. A slot name is a non-empty string of ASCII
letters, digits, `_`, and `-`.

A node may take `store` and `read` from its
[shared settings](#shared-settings). The `store` of a table counts only through a
node that takes it.

Several nodes may declare the same `store`. A later write replaces the value of
the slot, so a node that reads the slot receives the text of the latest write.
The loader refuses the same `store` on two nodes of different
[branches](#branches) of one map node,
with `<workflow>: node '<node>': 'store': slot '<slot>' is already declared by node '<other>', and map node '<map>' runs both in parallel`.
`<node>` is the later of the two nodes in the order of the workflow file. Nodes
of one branch may write one slot, so may nodes of two different map nodes, and
so may a fanned-out node and a node that is not fanned out.

- The run state keeps the store under `store`, an object from slot name to
  text.
- A node run writes the text of the handoff that it passes on to the slot of its
  node and replaces the previous value. The passed handoff is the handoff that
  the node run built, or the handoff that the node run received for a command
  node run whose outcome entry has `handoff = "forward"`. A node run that
  passes no handoff leaves the slot unchanged, and so does a node run that ends
  with a failure and a node run whose chosen target is a steer node. A
  fanned-out node run writes its slot by the same rules.
- [`resume --outcome`](commands.md#outcome-of-an-agent-node) writes the
  text of `--handoff` to the slot of the node that receives the outcome. Without
  `--handoff`, or when the chosen target is a steer node, the slot keeps its
  value.
- A new run starts with an empty store. `resume` keeps the store.
- The delivered slots of a node run are the `read` slots that hold a value, in
  `read` order. workgraph reads them when the node run starts. A slot that no
  node run and no `resume --outcome` has written is omitted.
- A slot that a node of another branch of the same map node writes has, for a
  fanned-out node run, the value that it held when the fan-out started.
  workgraph omits the slot when it held none. Every other slot has its current
  value, so a node run reads what an earlier node of its own branch wrote.
- A slot block is the line `Store <slot>:` followed by the slot text on the
  next lines.

A command node receives no run input. It receives the store, its incoming
handoff, and the instruction in files, fanned-out command nodes included:

- A command node with `read` finds one file per delivered slot, named after
  the slot, in the directory `<run state directory>/<node run>.store/`. The
  environment variable `WORKGRAPH_STORE` holds the directory path. The
  directory exists even when it holds no file.
- A command node with an incoming handoff finds the handoff text in the file
  `<run state directory>/<node run>.handoff`. The environment variable
  `WORKGRAPH_HANDOFF` holds the file path. This applies with or without
  `read`.
- A command node run that receives an instruction finds
  the text in the file `<run state directory>/<node run>.instruction`. The
  environment variable `WORKGRAPH_INSTRUCTION` holds the file path. This
  applies with or without `read` and with or without an incoming handoff.
- All paths are absolute. The run state directory is `.workgraph/run-state/`
  of the target directory. The files hold UTF-8 text.
- `WORKGRAPH_STORE` is unset for a node without `read`, `WORKGRAPH_HANDOFF` is
  unset when the node has no incoming handoff, and `WORKGRAPH_INSTRUCTION` is
  unset when the node run receives no instruction. In each case workgraph removes
  a value that its own environment sets. Without an instruction, workgraph
  creates no `.instruction` file.
- The file delivery changes neither the outcome nor the handoff the node run
  reports or forwards.

The `start` event of a node run that receives at least one slot carries
`store`, an object from slot name to delivered text, in `read` order. A
`start` event with no delivered slot carries no `store`.

## Variables

A workflow may name numbers in the `[variables]` table:

```toml
[variables]
max_rounds = 3
review_time = "1h"           # 3600
```

- A name is a non-empty string of ASCII letters, digits, and `_` that does not
  start with a digit. No variable is named `spent_time`, `spent_cost`, or `and`.
- A value is a finite number of at least 0, or a duration string of the grammar
  of the [time budget](#time-budget). A duration string becomes its number of
  seconds. A variable holds a plain number with no unit.
- `[variables]` sits at the top level. A node declares no `variables`.
- The run state holds the current value of each variable.
  [`workgraph resume`](commands.md) changes it with `--add`, `--sub`, and
  `--set`.

The loader refuses the workflow with one of these messages:

- `<workflow>: [variables]: must be a table`
- `<workflow>: [variables]: invalid name '<name>': expected a non-empty string of ASCII letters, digits, and '_' that does not start with a digit`
- `<workflow>: [variables]: invalid name '<name>': a condition reserves this name`
- `<workflow>: [variables]: <name>: <reason>`, such as
  `invalid duration -1: must not be negative`
- `<workflow>: node '<node>': unknown key 'variables'`

## Transition entries

`transitions.<key>` of an outcome holds a target string or a non-empty list of
transition entries:

```toml
[variables]
review_cost = 20
review_time = "1h"

[nodes.review.transitions]
approve = "pr"
changes = [
  { when = "implement.visits < 3", to = "implement" },
  { when = "spent_cost < review_cost and spent_time < review_time", to = "implement" },
  { to = "summary" },
]
```

- A transition entry holds `to`, and it may hold `add`, `sub`, and `set`
  (see [`add`, `sub`, and `set`](#add-sub-and-set)). Every transition entry but
  the last also holds `when`. The last one holds no `when`.
- `to` accepts the targets that a target string accepts for that node.
- An agent node, a command node, and a map node accept a list on every outcome.
  A gate node accepts a list on every decision.
- At the end of a node run, workgraph evaluates the conditions of the list in
  file order. It chooses the first transition entry whose condition holds, else
  the last one. At a [decision](commands.md), `workgraph resume` does the same
  for the transition of the decision, and with
  [`--outcome`](commands.md#outcome-of-an-agent-node) for the transition of the
  outcome.
- The handoff, the store, and the instruction follow the target of the chosen
  transition entry as they follow a target string.
- [`workgraph viz`](commands.md) labels the edge of a transition entry
  `<outcome>: <when>`, and the edge of the last one `<outcome>: otherwise`.

### Conditions

`when` holds one comparison, or several comparisons joined by `and`. A
comparison is `<value> <operator> <threshold>`. Whitespace separates every
token. A condition holds no `or`, no `not`, and no parentheses.

| Part | Form |
| --- | --- |
| value | `<node>.visits`, the visit count of a node; `spent_time`, the spent time in seconds; `spent_cost`, the spent cost in USD |
| operator | `<`, `<=`, `>`, or `>=` |
| threshold | a literal, a limit name, a visit budget, or a variable |

- A literal is a whole number for a visit count, a number of USD for
  `spent_cost`, and a duration of the grammar of the
  [time budget](#time-budget) for `spent_time`, such as `90`, `30m`, or `1h`.
  Each literal is finite and at least 0.
- A limit name is `budget.cost`, which compares only with `spent_cost`, or
  `budget.time_soft` or `budget.time_hard`, which compare only with
  `spent_time`. `[budget]` declares the limit.
- A visit budget is `<node>.budget.visits`, which compares only with a visit
  count, as in `test.visits < test.budget.visits`. It cannot stand on the left
  side. `[nodes.<node>.budget]` declares the [visit budget](#visit-budget).
- A variable is a name of [`[variables]`](#variables). Every value compares
  with a variable.
- A comparison reads the current value of a limit, a visit budget, or a
  variable in the run state.
- The visit count of a node without an ended node run is 0.
  [`resume --outcome`](commands.md#outcome-of-an-agent-node) counts one visit
  of the node that receives the outcome, without a node run.

### `add`, `sub`, and `set`

```toml
[nodes.test.transitions]
pass = [{ to = "acceptance", set = { test.visits = 0 } }]
fail = "implement"
```

- `add`, `sub`, and `set` each hold a table from a name to an amount.
- A name is a variable, a limit name that `[budget]` declares,
  `<node>.budget.visits` for a node that declares a visit budget, or
  `<node>.visits` for a node. The keys of nested tables join with `.`, so
  `test.visits = 0` names `test.visits`.
- An amount is a whole number for a visit count and a visit budget, a number of
  USD for `budget.cost`, a duration for `budget.time_soft` and
  `budget.time_hard`, and a number or a duration for a variable. Each amount is
  finite and at least 0.
- `add` adds the amount, `sub` subtracts it, and `set` replaces the value with
  it. A `sub` on a visit count stops at 0. A limit, a visit budget, and a
  variable can go below 0.
- One transition entry names a name at most once across the three keys.
- A transition entry can change the visit count of every node. The rules of
  [Branches](#branches) restrict a transition entry of a fanned-out node.

### Order at the end of a node run

1. The node run ends.
2. workgraph increments the visit count of the node.
3. When the transition of the outcome is a list, workgraph chooses a transition
   entry. A chosen target [`CONTINUE`](#budget-transitions) resolves to the
   `CONTINUE` node.
4. workgraph applies the `add`, `sub`, and `set` of that transition entry, then
   writes the `end` event.
5. When the chosen target is not `END` or a steer node, workgraph checks the
   budgets in this order: `budget.time_hard`, `budget.time_soft`, `budget.cost`,
   and the [visit budget](#visit-budget) of the node. A budget is reached when
   the spent time, the spent cost, or the visit count of the node is at or past
   it. The first reached budget acts:
   - At the end of the node run of the target of a budget transition, it gives
     the [budget stop](#time-budget).
   - At the end of any other node run, it takes its
     [budget transition](#budget-transitions), and it gives the budget stop
     without one.

workgraph then saves the run state and enters the node. The conditions and
step 5 read the spent amounts that include the node run that ended. workgraph
checks no budget before a node run. A node run of a
[branch](#node-runs-of-a-branch) runs steps 1 to 4, then workgraph checks the
budgets in the branch. It checks the budgets of the map node after the map node
run.

A gate node run ends when `workgraph resume --decision` delivers the decision.
That resume runs these steps:

1. workgraph increments the visit count of the gate.
2. workgraph applies the options `--add`, `--sub`, and `--set`.
3. workgraph chooses the transition entry of the decision. A chosen target
   `CONTINUE` resolves to the `CONTINUE` node.
4. workgraph applies the `add`, `sub`, and `set` of that transition entry.

A decision with `feedback = true` delivers the feedback to the target of that
transition entry, and every other decision forwards the pending handoff to it.
A chosen target `CONTINUE` enters the `CONTINUE` node with the handoff of
`continue`, for every decision. A decision drops `continue`, unless its chosen
target is a steer node.

[`resume --outcome`](commands.md#outcome-of-an-agent-node) chooses the
transition entry of the outcome after it applies `--add`, `--sub`, and `--set`.
[Outcome of an agent node](commands.md#outcome-of-an-agent-node) states its
steps.

### Refusals of transition entries

The loader refuses the workflow with one of these messages, each after
`<workflow>: node '<node>': `:

- `'transitions.<key>' must be a target string or a non-empty list of transition entries`
- `'transitions.<key>': transition entry <n>: <reason>`, where `<n>` counts
  from 1. The reason names an unknown key, a value of the wrong shape, a
  missing `to`, a missing or a surplus `when`, or a wrong target. For a refused
  condition, the reason is `'when': <reason>` and quotes the token that the
  loader refuses. For a refused `add`, `sub`, or `set`, the reason is
  `'<operation>.<name>': <reason>`: a name that the workflow does not declare,
  an amount that does not fit the name, or a name that the transition entry
  names twice.

## Journal events

The journal `journal.jsonl` of the run record holds the facts that
`show-node`, `show-journal`, and `show-journal --graph` render. These events carry them:

- `run` carries `start`, the start node of the workflow, and `directory`, the
  absolute path of the target directory. workgraph normalizes the path and
  resolves no symbolic link. `run` also carries `repository`, the repository name (see
  [Commands](commands.md)). The event has no `repository` when the
  repository folder is `default`.
- `mount_skipped` carries `mount`, the catalog name of a skipped optional
  mount, and `source`, its source after `~` expansion, or `@tree`,
  `@tree/<path>`, or `@git`.
  `run` writes one event per skipped mount after the `run` event, and `resume`
  writes them after the `resume` event. The events follow the order in which
  the start check first meets the mounts. The event prints no progress line.
- `variable_skipped` carries `entry`, the catalog name of a variable entry,
  `variable`, the name of a variable that the entry skips, and `source`, the
  name of its host variable. `run` writes one event per skipped variable after
  the `run` event and the `mount_skipped` events, and `resume` writes them after
  the `resume` event and the `mount_skipped` events. A variable that several
  nodes skip gets one event. The events follow the order in which the start
  check first meets the variables. The event prints no progress line.
- `container_removed` carries `container`, the name of a removed leftover
  container, and `node_run`, the value of its `workgraph.node-run` label, or
  `null` when the container has no such label. `run` and `resume` write one
  event per removed container, in removal order. `run` writes them after the
  `run` event, the `mount_skipped` events, and the `variable_skipped` events,
  and `resume` writes them after the `resume` event, the `mount_skipped`
  events, and the `variable_skipped` events. `show-journal` renders it as
  `leftover container <container> of <node_run> removed`, and as
  `leftover container <container> removed` when `node_run` is `null`. The event
  prints no progress line. `resume --interactive` writes no such event.
- `network_denied` carries `node`, the node run name, `host`, and `port`. `host`
  is the lowercase host of the request, or the IPv4 address of a denied direct
  connection. The proxy writes one event per distinct `host:port` per spawn.
  `show-journal` renders it as `node '<node>': network denied <host>:<port>`,
  with `<node>` the node name. The event prints no progress line.
- `start` carries `kind`, the node kind: `agent`, `command`, or `map`. On a
  node run of an agent node, it also carries `harness`, the harness that node
  run resolves. A fanned-out node run carries both as any other node run does.
  On a node run of a script node, `kind` is `command` and `start` also carries
  `script`, the absolute path of the resolved script. The `start` event of a
  map node run that [goes on with a fan-out](#a-fan-out-over-several-map-node-runs)
  carries `kept_branches`, an object from the first node of each branch that keeps
  its outcome to that outcome, in `map` order. It is `{}` when no branch keeps an
  outcome. The `start` event of a new fan-out carries no `kept_branches`.
- `stop` carries `spent_time` and `spent_cost`, the spent amounts of the run
  at the stop, on every stop.
- `stop` carries `message` for the reasons `failure`, `budget`, and
  `interrupted`. The message is the text the run state stores as `reason`. An
  interrupt stores no `reason`, so its message is `node '<node>': interrupted`.
- `stop` carries `question`, the question of the gate, for the reason `gate`.
- `stop` carries `sender`, the node whose node run, decision, or
  `resume --outcome` chose the steer node as its target, and `steer`, the text of
  the steer node, for the reason `steer`. Its `node` is the steer node.
- `budget` records a [budget transition](#budget-transitions), in a
  [branch](#node-runs-of-a-branch) included, or a branch that a reached budget
  stops. It carries `node`, the node whose node run reached the budget, or whose outcome
  `resume --outcome` gave, `budget`, the name of the budget, `target`, the target
  of the chosen transition entry, or `null` for a branch that stops, and
  `changed_values` when that transition entry changes a value. The `budget` event
  of a branch also carries `map` and `branch`, and it follows the `end` event of
  the node run, whose `target` names the node that the branch was about to enter.
  The event prints no progress line.
- The `end` event of a map node run that a budget ended carries `failure` with
  the message of the budget stop, and `"target": null`.
- `end` carries `tone`, the [tone](#outcome-entries-and-tones) of its
  `outcome`, on every node run that ends with an outcome: agent, command, and
  map node runs, fanned-out node runs included. An `end` that carries `failure`
  carries no `tone`.
- `resume` carries `tone`, the tone of the outcome entry of its `decision` or
  of its `outcome`. A `resume` without a decision and without an outcome carries
  no `tone`.
- `resume` carries `node`, `outcome`, and `handoff` for
  [`resume --outcome`](commands.md#outcome-of-an-agent-node). `node` is the
  agent node that receives the outcome, the sender after a park at a steer node.
  `handoff` is the text of `--handoff`, or `null` without it. The journal holds
  no `start` event and no `end` event for the outcome.
- `end` carries `target`, the node that the run enters, or `END`. A chosen
  target `CONTINUE` gives the `CONTINUE` node. For a fanned-out node run,
  `target` is the next node of its branch, or `END` when the branch ends.
  `target` is `null` after a failure.
- `start` and `end` of a fanned-out node run carry `map`, the map node, and
  `branch`, the first node of the [branch](#branches). The `end` event of a
  fanned-out node run carries no spent amounts.
- `resume` carries `target`, the `CONTINUE` node, for a decision whose chosen
  target is `CONTINUE`. With `outcome`, `resume` always carries `target`: the
  chosen target of the outcome, `END` included, or the `CONTINUE` node for
  `CONTINUE`. A budget transition that the resume takes does not change it.
- `end` carries `changed_values` when the chosen transition entry names a
  value in `add`, `sub`, or `set`. It is an object from value name to the value
  after the change. A value name is `budget.<limit>`, `<node>.budget.visits`,
  `<node>.visits`, or the name of a variable.
- `resume` carries `changed_values` when an option of `workgraph resume` or the
  transition entry of a decision or of an outcome names a value. The object holds
  each value after the resume applied both.

The run state holds `budget`, the current value of each limit, `variables`,
the current value of each variable, `visit_budgets`, the current value of each
visit budget, and `visits`, the visit count of each node. It holds
[`continue`](#budget-transitions) while the run follows a budget transition,
and `reached_budget` after a budget stop until the resume.

The run state holds `fan_out` while a [fan-out](#branches) is unfinished. It is
an object from the name of a map node to its fan-out:

- `store` is the store at the start of the fan-out.
- `branches` is an object from the first node of each branch to the entry of the
  branch.
- A branch that reached `END` holds `outcome` and `block`, its block of the
  handoff of the map node.
- Every other branch holds `node`, the node that it runs next, `handoff`,
  `[<source>, <text>]` or `null` for the handoff that this node receives, and
  `dropped_instruction`, whether the branch dropped the instruction of the run
  state. When the last node run of the branch with an outcome reached a visit
  budget without a budget transition, the entry also holds
  `awaited_visit_budget`, `<node>.budget.visits`.

The state file holds a new fan-out before its first node run starts. A node run
that fails or that is cut does not change the entry of its branch. When the run
follows the transition of an outcome, the run state drops each fan-out that
neither [`continue`](#budget-transitions) nor
[a park through `FAILURE`](#a-fan-out-over-several-map-node-runs) keeps. The
run state drops `fan_out` when no fan-out is left.

When the run state names a steer node, `handoff` holds the handoff of the
sender, which the run shows as the review material, and `steer` holds
`{"sender": "<sender>", "handoff": [<source>, <text>]}`. The `handoff` of
`steer` is the handoff that the sender received, or `null` for no handoff. The
park at a steer node sets `stopped = "steer"`. The run state keeps `continue`
through that park.

## Budget transitions

A budget transition routes the run at a reached budget: a limit of `[budget]`,
or the [visit budget](#visit-budget) of a node.

```toml
[budget]
cost = 30

[budget.transitions]
cost = "approve-more"

[nodes.approve-more]
gate = "The cost budget is reached. Add 10 USD?"

[nodes.approve-more.transitions]
accept = [{ to = "CONTINUE", add = { budget.cost = 10 } }]
reject = "summary"
```

- `[budget.transitions]` accepts the keys `cost`, `time_soft`, and
  `time_hard`. Each key is optional, and it needs its limit `budget.<key>` in
  `[budget]`.
- `[nodes.<node>.budget.transitions]` accepts the key `visits`, which needs
  `visits` in `[nodes.<node>.budget]`.
- A value has the form of the transition of an outcome: a target string, or a
  non-empty list of [transition entries](#transition-entries) with `when`,
  `to`, `add`, `sub`, and `set`. The rules of transition entries apply.
- A target is `END`, or a node that no map node fans out. The budget transition
  of a fanned-out node targets `END` or a node of the same
  [branch](#branches). A budget transition cannot target `CONTINUE` or a steer
  node.
- [`workgraph viz`](commands.md) draws each budget transition as a dotted
  edge. The edge of a limit starts at a box `budget.<key>`. The edge of a visit
  budget starts at its node, with the label `budget.visits`. The edge of a
  transition entry of a list carries its condition as its label, or `otherwise`
  for the last one.

workgraph takes a budget transition at
[step 5](#order-at-the-end-of-a-node-run) of the end of a node run. It also takes
the `time_hard` budget transition when the hard limit kills a node run, a
`visits` budget transition at the end of a node run in a branch, and a `visits`
budget transition at [`resume --outcome`](commands.md#outcome-of-an-agent-node).
At the end of a map node run in which a budget stopped a
[branch](#node-runs-of-a-branch), it takes the budget transition of a reached
limit, also when that limit stopped no branch. Each time:

1. It chooses the transition entry of the budget transition, and it applies its
   `add`, `sub`, and `set`.
2. It writes the `budget` event.
3. It enters the target of the transition entry, although the budget is still
   reached.

A budget transition in a [branch](#node-runs-of-a-branch) stays in the branch:

- At a target other than `END`, the branch runs that node with the handoff that
  the next node was about to receive. It is an ordinary node run of the branch:
  the run state holds no `continue`, the hard limit can kill it, and workgraph
  checks every budget at its end.
- At the target `END`, the branch gives the outcome of the node run that ended.
- The branch keeps the instruction by the same rule as after the transition of
  the outcome.
- One save of the run state holds the visit count, the values that both
  transition entries changed, and the entry of the branch. workgraph then writes
  the `end` event, whose `target` is the next node, and the `budget` event.

After every other budget transition, the run state holds `continue`:
`{"node": "<node>", "handoff": [<source>, <text>]}`, with `null` for no
handoff. `node` is the `CONTINUE` node.

- At the end of a node run, and at `resume --outcome`, the `CONTINUE` node is
  the node that the outcome chose, and its handoff is the handoff that this node
  was about to receive.
- After a hard limit kill, the `CONTINUE` node is the killed node, and its
  handoff is the handoff that the killed node run received. The node run of the
  `CONTINUE` node resumes the [agent session](#agent-sessions) of the killed
  node run. After the kill of a fanned-out node run, the `CONTINUE` node is the
  map node.
- When a limit stops a fan-out, the `CONTINUE` node is the map node, and its
  handoff is the handoff that the map node received.
- While the run state holds `continue`, workgraph checks no limit in a
  [branch](#node-runs-of-a-branch). It still checks the visit budgets of the
  branch nodes.
- The target of the budget transition receives the same handoff.
- The run state holds `continue` until the run follows a transition of the node
  run of that target, or of the outcome that `resume --outcome` gives for that
  target. A node run, a decision, and `resume --outcome` whose chosen target is a
  steer node keep `continue`. A failure, a park, and an interrupt of that node
  run keep `continue`, so a resume enters the target under the same rules.
- At the end of the node run of that target, a reached budget gives the budget
  stop, with the exception of the limit of the next item. At `resume --outcome`
  for that target, a reached visit budget gives the budget stop.
- The target can choose `CONTINUE` at a reached limit. When the `CONTINUE` node
  is a map node and every branch that is left
  [waits](#node-runs-of-a-branch), the limit does not stop the run there: the run
  enters the map node, and that map node run starts no fanned-out node run. The
  visit budget of the target still gives the budget stop.
- After a transition to `CONTINUE`, a branch that waits starts no node run, and
  the other branches of its fan-out go on.
- The hard limit kills no spawn of that node run.
- A budget transition keeps the instruction that the run state holds.
- When the `CONTINUE` node is a map node, the run state keeps its
  [fan-out](#a-fan-out-over-several-map-node-runs) as long as it keeps
  `continue`, with the exception of the next item. A transition to `CONTINUE`
  goes on with this fan-out. Every other transition that drops `continue` also
  drops the fan-out, including a transition that names the map node.
- When the budget transition targets the `CONTINUE` node itself, a map node run
  of that node that ends with an outcome drops the fan-out, also when a park at
  a steer node keeps `continue`. The one exception is a park through an outcome
  entry whose condition is `any = "FAILURE"` alone.
- The `CONTINUE` node and a map node that the budget transition targets can each
  have an unfinished fan-out. Each one goes on with its own fan-out.

`CONTINUE` is a reserved name. As a target string or as `to` of a transition
entry, it names the `CONTINUE` node of the run state. The `CONTINUE` node
receives the handoff of `continue`, whatever the target of the budget
transition reported. A decision with `feedback = true` to `CONTINUE` delivers
that handoff and not the feedback, and `resume --outcome` to `CONTINUE`
delivers it and not the text of `--handoff`.

- Only a node that a budget transition targets may name `CONTINUE` in its
  transitions. A fanned-out node cannot name it.
- No transition of an outcome and no gate decision may target a node that names
  `CONTINUE`. That node is not the start node.

The loader refuses the workflow with one of these messages:

- `<workflow>: [budget]: 'transitions' must be a table`
- `<workflow>: [budget.transitions]: unknown key '<key>'`
- `<workflow>: [budget.transitions]: '<key>' must be a target string or a non-empty list of transition entries`
- `<workflow>: [budget.transitions]: '<key>': the workflow declares no limit 'budget.<key>'`
- `<workflow>: [budget.transitions]: '<key>': <reason>`, and
  `<workflow>: [budget.transitions]: '<key>': transition entry <n>: <reason>`
  for a transition entry of a list. The reason is
  `a budget transition cannot target '<target>'` for `CONTINUE`, or a reason of
  the [transition entries](#refusals-of-transition-entries).
- `<workflow>: node '<node>': 'budget.transitions.visits': the node declares no visit budget`
- `<workflow>: node '<node>': 'budget.transitions.visits': <reason>`, and
  `<workflow>: node '<node>': 'budget.transitions.visits': transition entry <n>: <reason>`,
  with the reasons of `[budget.transitions]`
- `<workflow>: [budget.transitions]: '<key>': a budget transition cannot target steer node '<target>'`,
  the same after `transition entry <n>: ` for a transition entry, and
  `<workflow>: node '<node>': 'budget.transitions.visits': a budget transition cannot target steer node '<target>'`
  for a visit budget
- `<workflow>: node '<node>': 'transitions.<key>': only the target of a budget transition can transition to 'CONTINUE'`
- `<workflow>: node '<node>': 'transitions.<key>': a fanned-out node cannot transition to 'CONTINUE'`,
  and `<workflow>: node '<node>': 'transitions.<key>': transition entry <n>: a fanned-out node cannot transition to 'CONTINUE'`
  for a transition entry of a list
- `<workflow>: node '<node>': 'transitions.<key>': node '<target>' transitions to 'CONTINUE', so only a budget transition can target it`
- `<workflow>: start node '<node>' transitions to 'CONTINUE'`
- `<workflow>: node '<node>': 'CONTINUE' is reserved and cannot name a node`,
  and `'CONTINUE' is reserved and cannot name an outcome`

## Visit budget

A node may bound the number of its node runs:

```toml
[nodes.test.budget]
visits = 3

[nodes.test.budget.transitions]
visits = "summary"

[nodes.test.transitions]
pass = [{ to = "acceptance", set = { test.visits = 0 } }]
fail = "implement"
```

- An agent node, a command node, and a map node may declare `budget`, and so
  may a [fanned-out node](#branches). A gate node cannot.
- `visits` is an integer of at least 1, not a boolean. `transitions` holds the
  [budget transition](#budget-transitions) `visits`.
- The name of the visit budget is `<node>.budget.visits`.
  [Conditions](#conditions), [`add`, `sub`, and `set`](#add-sub-and-set), and
  the options of `workgraph resume` accept the name.
- workgraph checks the visit budget of a node at the end of a node run of that
  node, and at the end of no other node run: at
  [step 5](#order-at-the-end-of-a-node-run), and in a
  [branch](#node-runs-of-a-branch) for a fanned-out node. A node run that ends at
  the visit budget reaches it for every outcome, unless its transition entry
  lowers the visit count, as `set = { test.visits = 0 }` does.
- [`resume --outcome`](commands.md#outcome-of-an-agent-node) checks the visit
  budget of the node that receives the outcome, unless the chosen target is `END`
  or a steer node.
- A reached visit budget takes its budget transition, or gives the
  [budget stop](#time-budget). In a [branch](#node-runs-of-a-branch), a reached
  visit budget without a budget transition stops the branch, and the branch
  waits. After the budget stop of a visit budget, `resume` refuses, and records
  nothing, while the visit count is at or past the visit budget, except a resume
  with `--outcome` whose chosen target is `END`.
- `resume` also refuses, and records nothing, while a branch waits, at every stop
  where it would go on with the fan-out: a budget stop, an interrupt, a kill, a
  SIGKILL, and a decision or a `--outcome` whose chosen target is `CONTINUE`. It
  reads the values after `--add`, `--sub`, `--set`, and the transition entry.
- `workgraph run` copies the declared visit budgets into the run state.
  `resume` keeps the current value of each one. It adds a declared visit budget
  that the run state lacks at its declared value, and it drops one that the
  workflow file does not declare.

The loader refuses the workflow with one of these messages:

- `<workflow>: node '<node>': a gate node cannot declare 'budget'`
- `<workflow>: node '<node>': 'budget.visits' must be an integer of at least 1`
- `<workflow>: node '<node>': unknown key 'budget.<key>'`, and
  `unknown key 'budget.transitions.<key>'`

The reason of a refused condition, `add`, `sub`, or `set` is one of:

- `'<node>.budget.visits': this limit does not compare with '<value>'`
- `'<node>.budget.visits': a threshold cannot stand on the left side`
- `the workflow declares no visit budget '<node>.budget.visits'`

## Time budget

A workflow may bound the wall-clock time a run spends in node runs:

```toml
[budget]
time_soft = "30m"            # soft limit: stop at the end of a node run
time_hard = 2700             # hard limit: kill the node run in progress
```

- A duration is a bare number of seconds, or a string of a number with the
  unit `s`, `m`, `h`, or `d`: `90`, `"90s"`, `"1.5m"`, `"2h"`, `"1d"`. It must
  be positive and finite.
- Either key may be absent. `time_hard` must not be below `time_soft`.
- Spent time is the sum of the wall-clock durations of the run's node runs,
  carried across resumes. A map node run counts once, as its own wall-clock
  duration, and its fanned-out node runs add nothing. Time while the run is
  stopped does not count, so the spent time leaves out the interactive session
  of a [take-over](commands.md#take-over). The run state stores it as
  `spent_time`.
- Soft limit: at the end of a node run, when the spent time is at or past the
  soft limit, the run takes the `time_soft`
  [budget transition](#budget-transitions), or gets the budget stop. Every node
  run in progress finishes, and each [branch](#node-runs-of-a-branch) passes the
  limit by one node run at most.
- Hard limit: when the spent time reaches the hard limit, workgraph sends
  SIGINT to the process group of the node run's spawn and waits up to 5 s for
  the spawn to exit. workgraph then kills the process group and every
  descendant of the spawn. It also kills a descendant that the spawn started
  outside its process group before the SIGINT, even when the spawn exits on
  the SIGINT. The spent time includes the wait. All branches of a map node run
  share the end time that the hard limit sets, and each node run of a branch
  gets the time that is left when it starts. The `end` event of the killed node
  run carries `failure` with the message
  `node '<node>': budget.time_hard of <n> s reached`, and the run takes the
  `time_hard` budget transition. Without one, the run gets the budget stop at the
  killed node.
- A hard limit kill of a fanned-out node run ends the map node run without an
  outcome, once every branch has ended or stopped. The `end` event of the map
  node run carries `failure` with the message of the map node. No condition reads
  a kill, and a kill decides over a failure of another branch and over a branch
  that a budget stopped. The run takes the `time_hard` budget transition, or gets
  the budget stop at the map node. When the
  [fan-out goes on](#a-fan-out-over-several-map-node-runs), the branches that
  gave an outcome keep it, and every other branch starts at the node where it
  stopped.
- When no time is left, a branch does not start its next node. The journal gets
  no event for that node, the node keeps its agent session and its node run
  count, and the branch counts as killed. While the run state holds `continue`,
  the hard limit kills no node run of a branch and keeps no node from starting.
- After an interrupt, no branch starts its next node. That node keeps its agent
  session and its node run count, and `resume` goes on with the
  [fan-out](#a-fan-out-over-several-map-node-runs): the branches that gave an
  outcome keep it, and every other branch starts at the node where it stopped.
- Budget stop: the run stops with exit 5 and `stopped = "budget"`, and the run
  state holds `reached_budget`, the name of the reached budget. The run state
  names the node that the resume enters, with the handoff that this node was
  about to receive: the node that the outcome chose, the node that the hard
  limit killed, or the map node whose branch a budget stopped. The message names
  the node whose node run reached the budget, or the node whose outcome
  `resume --outcome` gave. For a limit that is reached at the end of a map node
  run in which a budget stopped a branch, it names the map node, also when that
  limit stopped no branch. `<n>` has the `g` format of Python:
  - `node '<node>': budget.time_hard of <n> s reached`
  - `node '<node>': budget.time_soft of <n> s reached`
  - `node '<node>': budget.cost of <n> USD reached`
  - `node '<node>': <node>.budget.visits of <n> reached`

  The budget stop of the visit budgets at a map node has one line of the last
  form per [branch that waits](#node-runs-of-a-branch), in `map` order. Each line
  names the node of the visit budget, and `reached_budget` names the first one.
- Every failure and budget stop stores its message in the run
  state as `reason`; `workgraph status` prints it.
- The run state holds the current value of each limit, and `workgraph run`
  copies the declared limits into it. `workgraph resume --add`, `--sub`, and
  `--set` change the current value of `budget.time_soft` and
  `budget.time_hard` (see [Commands](commands.md)). `resume` refuses, and
  records nothing, when the spent time is at or past a limit after the options
  and, at a decision or with `--outcome`, after the chosen transition entry. A
  decision or an outcome whose chosen target is `END` checks no limit.
- An edit of a limit in the workflow file applies to the next `workgraph run`.
  `resume` keeps the current value of each limit. It adds a declared limit
  that the run state lacks at its declared value, and it drops a limit that
  the workflow file does not declare.

## Cost budget

A workflow may bound the USD a run spends in agent node runs:

```toml
[budget]
cost = 5.0                   # stop at the end of the node run that reaches 5 USD
```

- `cost` is a positive, finite number of USD. It may appear with or without
  the time keys.
- Spent cost is the sum of the `total_cost_usd` values the harness reports
  for the run's agent node runs, fanned-out nodes included, carried across
  resumes. A command node adds nothing; a result without the field, or with
  a non-numeric, negative, non-finite, or too-large one, adds nothing; a
  failed agent run adds the cost it reported. The run state
  stores it as `spent_cost`.
- A fanned-out node run adds its cost to the spent cost when it ends, and the
  end of the map node run adds none. The cost of a map node run is the sum of
  the costs of the fanned-out node runs that it started. The spent cost keeps
  the ended node runs after an interrupt, so `resume` then refuses a run whose
  spent cost is at or past the limit.
- A Claude node run reports `total_cost_usd`, computed at list API prices.
  API-key users pay that amount; subscription users see an accounting figure.
- A Codex node run reports an estimate computed from its token usage at
  list API prices for the requested model. The login mode in `auth.json`
  selects the billing rules: a ChatGPT login pays nothing for cache writes;
  an API key, or no readable auth file, pays the listed rate. With
  `"podman"`, workgraph reads `auth.json` in the source of the Codex home
  mount of the node. With `"none"`, it reads `~/.codex/auth.json`. The
  estimate is not an invoice amount. A model without a
  known rate, usage the estimate cannot read, or a non-finite estimate adds
  nothing. A failed Codex node run adds its estimated cost.
- A Pi node run reports the sum of the costs Pi reports per model call,
  per compaction, and per cache warm. A model without rates in Pi costs 0. A
  negative, non-finite, or too-large cost of one model call, compaction, or
  cache warm counts as 0, and the other costs still count. A failed Pi node
  run adds its summed cost.
- A Copilot node run reports the session cost in AI credits, which workgraph
  converts at 1 AI credit = $0.01. The cost of a spawn is the last usage
  checkpoint of its session, minus the cost the session held before a resumed
  spawn. A failed Copilot node run adds its cost.
- An Amp node run adds the cost of each spawn, which is the Amp credits plus
  the list-price estimate of the inference that personal provider keys served.
  workgraph reads both from `amp threads usage` for the time window of the
  spawn, after the spawn exits. Amp records usage a few seconds late, so the
  read repeats until two reads five seconds apart agree, at most six reads. Amp does not bill the estimate. A spawn whose
  usage Amp reports as unavailable counts 0 and prints a warning. A `[budget]
  cost` limit counts these costs with the costs of the other harnesses.
- An Antigravity node run reports an estimate computed from the token usage of
  its `agent_response` steps at list API prices for the requested model. A
  model without a known rate, or a step with usage the estimate cannot read,
  adds nothing. A failed Antigravity node run adds its estimated cost.
  [Agent definitions](agent-definitions.md) states the limits of Antigravity.
- A node run that the hard limit kills adds the cost its harness reported
  before the kill. Pi reports it per model call, and Antigravity reports its
  usage per step. Claude Code and Copilot
  report it on the SIGINT. For Amp, workgraph reads `amp threads usage` for
  the window from the start of the spawn to the read after the kill. Codex
  reports none, and the next spawn that resumes the Codex agent session
  counts it.
- At the end of a node run, when the spent cost is at or past the limit, the
  run takes the `cost` [budget transition](#budget-transitions), or gets the
  [budget stop](#time-budget), as for a soft time limit.
  Every node run in progress finishes; there is no mid-node cost check. Each
  [branch](#node-runs-of-a-branch) of a map node passes the limit by one node
  run at most.
- A node run that never ends has no cost bound: declare `time_hard` with
  `cost`; the hard limit stops such a node run.
- A [take-over](commands.md#take-over) adds turns to an agent session. On Claude
  Code, Codex, and Copilot, the cost of the interactive turns arrives only when a
  later node run resumes the agent session: that spawn also reports it, so that
  node run can reach the cost limit. When the run never enters the node again, as
  can happen after [`resume --outcome`](commands.md#outcome-of-an-agent-node),
  workgraph normally never counts it. On Pi, Amp, and Antigravity, workgraph
  never counts the interactive turns.
- The run state holds the current value of the limit, and `workgraph run`
  copies the declared `cost` into it. `workgraph resume --add`, `--sub`, and
  `--set` change the current value of `budget.cost` (see
  [Commands](commands.md)). `resume` refuses, and records nothing, when the
  spent cost is at or past the limit, under the rule of the time limits.
- An edit of `cost` in the workflow file applies to the next `workgraph run`.
  `resume` keeps the current value of the limit. It adds a declared `cost`
  that the run state lacks at its declared value, and it drops a `cost` limit
  that the workflow file does not declare.

Rules, all validated at load time:

- `description` is optional. Its value is a string. `workgraph` does not
  interpret it.
- Every `[budget]` value is positive and finite. The loader refuses `nan`,
  `inf`, and a number too large for a float.
- Each table accepts a closed set of keys. The loader refuses an unknown key:
  - top level: `description`, `start`, `defaults`, `nodes`, `shared`, `budget`,
    `variables`;
  - `[defaults]`: `harness`, `access`, `claude`, `codex`, `pi`, `copilot`,
    `amp`, `antigravity`;
  - a harness table, `[defaults.<harness>]`: `model`, `effort`, `arguments`,
    `resume_arguments`;
  - a node: `agent`, `command`, `script`, `map`, `gate`, `steer`, `use`,
    `outcomes`, `store`, `read`, `transitions`, `budget`, `harness`, `model`,
    `effort`, `arguments`, `resume_arguments`, `access`;
  - a table of [shared settings](#shared-settings), `[shared.<name>]`: `agent`,
    `command`, `script`, `harness`, `model`, `effort`, `arguments`,
    `resume_arguments`, `outcomes`, `access`, `read`, `store`;
  - an [outcome entry](#outcome-entries-and-tones) table: `name`, `tone`,
    `exit`, `handoff`, `feedback`, `any`, `all`;
  - `[nodes.<node>.budget]`: `visits`, `transitions`;
  - `[nodes.<node>.budget.transitions]`: `visits`;
  - a [transition entry](#transition-entries): `to`, `when`, `add`, `sub`,
    `set`;
  - `[budget]`: `time_soft`, `time_hard`, `cost`, `transitions`;
  - `[budget.transitions]`: `cost`, `time_soft`, `time_hard`.

  The keys of `[variables]` are the names of the [variables](#variables).

  `[defaults]` holds no `model` and no `effort`. No key set above holds
  `allowed_tools`, `sandbox`, `web_search`, `trust`, or `tools`. Each of these
  keys fails with the unknown key message of its table.

  The keys of `transitions` are open. Each must be an outcome of the node.

  A node with the key `limits` fails with
  `<workflow>: node '<node>': 'limits': declare [nodes.<node>.budget] visits, and set = { <node>.visits = 0 } on the reset outcome`.
  A node with the key `resolve` fails with
  `<workflow>: node '<node>': 'resolve': declare 'outcomes' with the conditions 'any' and 'all'`.
- Each field holds a value of one shape:

  | Field | Accepted value |
  | --- | --- |
  | `start`, `agent`, `command`, `script`, `gate`, `steer`, `use` | non-empty string |
  | `description`, `harness`, `model`, `effort` | string |
  | `nodes`, `nodes.<node>`, `shared`, `shared.<name>`, `defaults`, `defaults.<harness>`, `nodes.<node>.budget`, `transitions`, `variables` | table |
  | `map` | non-empty list of distinct non-empty strings |
  | `outcomes` | non-empty list of non-empty strings and tables |
  | `name` of an outcome entry | non-empty string |
  | `tone` of an outcome entry | `"success"`, `"attention"`, `"failure"`, or `"neutral"` |
  | `exit` of an outcome entry | an integer from 0 to 255, a non-empty list of integers from 0 to 255, or `"catchall"` |
  | `handoff` of an outcome entry | `"output"`, `"stdout"`, `"stderr"`, `"forward"`, or `"none"` |
  | `feedback` of an outcome entry | boolean |
  | `any` and `all` of an outcome entry | non-empty string, or a non-empty list of non-empty strings |
  | `store` | non-empty string of ASCII letters, digits, `_`, and `-` |
  | `read` | non-empty list of distinct non-empty strings of ASCII letters, digits, `_`, and `-` |
  | `access` | list of non-empty strings of ASCII letters, digits, `_`, and `-` |
  | `arguments`, `resume_arguments` | list of strings: the empty list, an empty string item, and an item that holds braces load |
  | `transitions.<key>`, `budget.transitions.<key>` | string, or a non-empty list of tables |
  | `budget.transitions` | table |
  | `to` and `when` of a transition entry | non-empty string |
  | `add`, `sub`, and `set` of a transition entry | table |
  | `budget.visits` of a node | integer of at least 1, not a boolean |
  | `variables.<name>` | finite number of at least 0, not a boolean, or a duration string |

- The loader refuses the workflow with one of these messages for the harness
  tables, the argument lists, and the agent settings:
  - `<workflow>: [defaults]: unknown key '<key>'`, also for `[defaults.<name>]`
    with a name that is not a harness name
  - `<workflow>: [defaults]: '<harness>' must be a table`
  - `<workflow>: [defaults.<harness>]: unknown key '<key>'`
  - `<workflow>: [defaults.<harness>]: '<key>' must be a list of strings`, for
    `arguments` and `resume_arguments`
  - `<workflow>: node '<node>': unknown key '<key>'`
  - `<workflow>: node '<node>': '<key>' must be a list of strings`, for
    `arguments` and `resume_arguments`
  - `<workflow>: node '<node>': 'harness' is set neither on the node nor in [defaults]`
  - `<workflow>: node '<node>': harness '<harness>' is not supported; accepted: 'claude', 'codex', 'pi', 'copilot', 'amp', 'antigravity'`
  - `<workflow>: node '<node>': '<key>' is set neither on the node nor in [defaults.<harness>]`,
    for `model` and `effort`
  - `<workflow>: node '<node>': a <kind> node cannot declare '<key>'`, for
    `harness`, `model`, `effort`, `arguments`, and `resume_arguments` on a
    command, script, map, or gate node

- A node declares exactly one of `agent`, `command`, `script`, `map`, `gate`,
  or `steer`. A node with `script` is a command node. The loader refuses a node
  that declares none or several with
  `<workflow>: node '<node>': declare exactly one of 'agent', 'command', 'script', 'map', 'gate', or 'steer'`.
- The loader resolves the agent definition of every agent node, fanned-out
  nodes included, and refuses the workflow when one is missing.
- The loader refuses the workflow when the script of a script node is
  missing.
- The loader refuses the workflow when the user that runs workgraph cannot
  execute the script file of a script node.
- An agent node declares a non-empty `outcomes` list of
  [outcome entries](#outcome-entries-and-tones), in the string form or the
  table form, with no `exit`, `handoff`, `feedback`, `any`, or `all`. `harness`
  must resolve from the node, its [shared settings](#shared-settings), or
  `[defaults]`, and it is `claude`, `codex`, `pi`, `copilot`, `amp`, or
  `antigravity`. `model`
  and `effort` must each resolve from the node, its shared settings, or the
  harness table of its harness; the harness table of another harness does not
  resolve them. The agent settings are `harness`, `model`, `effort`,
  `arguments`, and `resume_arguments`.
- A command node declares a non-empty `outcomes` list of
  [outcome entries](#outcome-entries-and-tones), each with `exit` and none with
  `feedback`, `any`, or `all`. It declares no agent settings.
- A map node declares a non-empty `outcomes` list of
  [outcome entries](#outcome-entries-and-tones) with conditions. It declares no
  `use`, no `store`, no `read`, no `access`, and no agent settings. Each map
  node run that ends with an outcome counts one visit of the map node.
- A fanned-out node may declare any outcomes, and the loader accepts an outcome
  that no condition names. It may declare `budget`, and its `transitions` and its
  budget transition follow the rules of [Branches](#branches). It cannot be the
  start node, a map node, or a node of two branches. No transition from outside
  its branch can target it. A failure of its node run ends its branch, and the
  other branches go on.
- A map node's handoff holds one block per branch, in `map` order, separated by
  one blank line. A block opens with `<first node>: <outcome>`, the outcome of
  the last node run of the branch. The handoff that this node run passes on
  follows on the next lines. The block is its first line alone when the node run
  passes on no handoff, or when the branch only forwarded the handoff that the
  map node received. The block of a branch that a failure ended opens with
  `<first node>: FAILURE`, and its body is the failure string. The successor
  sees the map node as the handoff source. A map node never forwards the handoff
  it received. The first node of every branch receives the handoff delivered to
  the map node.
- A gate node may declare `outcomes`, its decisions, as
  [outcome entries](#outcome-entries-and-tones) with no `exit`, `handoff`,
  `any`, or `all`. `accept` and `reject` are the default decisions. `gate` is a
  non-empty question. It declares no `use`, `store`, `read`, `access`,
  `budget`, or agent settings, and cannot be fanned out. It may be the target of
  a budget transition.
- Reaching a gate parks the run (exit 4) with the pending handoff as the
  review material. A decision with `feedback = true`, such as the default
  `reject`, delivers a handoff from the gate whose text is JSON:
  `{"received": <pending handoff text or null>, "feedback": "<text>"}`.
  Every other decision, such as the default `accept`, forwards the pending
  handoff to the target unchanged.
- Entering a steer node parks the run (exit 4) with the handoff of the sender as
  the review material. The sender is the node whose node run, decision, or
  `resume --outcome` chose the steer node as its target. The run keeps or drops
  the instruction by the rules of every transition.
- `workgraph resume` at a steer node takes no decision. It counts one visit of
  the steer node and runs the sender again with the handoff that the sender
  received. When the run state holds `continue`, that node run of the sender
  follows the rules of the node run of the target of a
  [budget transition](#budget-transitions).
  With [`resume --outcome`](commands.md#outcome-of-an-agent-node), the resume
  gives the outcome of the sender in place of a node run of the sender.
- A node with `steer`, a non-empty string, is a steer node. It declares none of
  `use`, `outcomes`, `transitions`, `budget`, `store`, `read`, `access`,
  `harness`, `model`, `effort`, `arguments`, and `resume_arguments`. It is not
  the start node, and no map node fans it out. The transition of an outcome and
  the transition of a decision may target it, as a target string or as `to` of a
  [transition entry](#transition-entries). One steer node may serve several
  senders. The loader refuses the workflow with one of these messages:
  - `<workflow>: node '<node>': 'steer' must be a non-empty string`
  - `<workflow>: node '<node>': a steer node cannot declare '<key>'`
  - `<workflow>: start node '<node>' is a steer node`
  - `<workflow>: node '<map>': fanned-out node '<node>' is a steer node`
- An agent node and a command node declare `store` and `read`, fanned-out nodes
  included. Two nodes of different branches of one map node cannot declare one
  slot, and every `read` entry names a slot that some node declares.
- Transitions are total: every outcome maps to a target or to a list of
  [transition entries](#transition-entries). A target is a node name, `END`, or
  [`CONTINUE`](#budget-transitions). Only the only node of a branch may declare
  no `transitions`.
- `END`, `CONTINUE`, and `FAILURE` are reserved, and none of them names a node
  or an outcome. `END` as a transition target completes the run, or ends the
  branch for a fanned-out node. `FAILURE` is valid only in a condition of an
  outcome entry.
- The loader refuses a target that names no node. It prints these messages for
  one such target, and the first two name a steer node as its replacement:
  - `<workflow>: node '<node>': transition target 'ESCALATE' does not exist; declare a steer node and target it`
  - `<workflow>: node '<node>': 'transitions.<key>': transition entry <n>: transition target 'ESCALATE' does not exist; declare a steer node and target it`
  - `<workflow>: [budget.transitions]: '<key>': transition target 'ESCALATE' does not exist`
- The visit count of a node counts its node runs that ended since the start of
  the run. A node run ends with an outcome. A node run that
  fails, that the hard limit kills, or that an interrupt cuts counts no visit.
  A gate counts one visit for each decision, and a steer node counts one visit
  for each resume.
  [`resume --outcome`](commands.md#outcome-of-an-agent-node) counts one visit
  of the node that receives the outcome.
  [`add`, `sub`, and `set`](#add-sub-and-set) and the options of
  `workgraph resume` change a visit count.
- An agent node may report a free-text handoff with its outcome. workgraph
  delivers it to the next node's prompt after the run input and the slot
  blocks, then discards it. A node with `store` also keeps the text of its passed
  handoff in its slot. A command node receives its incoming handoff in the file
  `WORKGRAPH_HANDOFF` names.
- A command node run builds its handoff from its node run output, as the
  `handoff` of its chosen
  [outcome entry](#outcome-entries-and-tones) selects. For `output`, `stdout`,
  and `stderr`, the next node run receives the built handoff with the command
  node as its source.
- A command node run whose outcome entry has `handoff = "forward"` passes on the
  handoff that it received, unchanged, with its original source. It passes on no
  handoff when it received none. A command node run whose outcome entry has
  `handoff = "none"` passes on no handoff.
- A command node run whose chosen outcome entry has `handoff = "forward"` passes
  the instruction to the next node run, unless its chosen target is `END`. The
  run drops the instruction when it follows the transition of any other
  outcome. [`resume --outcome`](commands.md#outcome-of-an-agent-node) drops the
  stored instruction, and it keeps the `--instruction` of the same command for
  the next node run that starts.
- The `end` event of a command node run carries the handoff that workgraph built
  as `handoff`. It carries `"handoff": null` for `forward` and `none`.
- A spawn failure or a hard time limit is a node failure and reports no
  handoff.

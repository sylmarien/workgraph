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
- `wg-eco-opus` declares the same graph and models as `wg-eco`, except that
  `implement` runs on Opus at `high`.
- `wg-eco-pi` declares the same graph and models as `wg-eco`, with every agent
  node on Pi. Each Pi node names its tools in `tools`: `diagnose` and
  `implement` get `read,bash,edit,write,grep,find,ls`, the other agent nodes
  get `read,bash,grep,find,ls`, and `summary` gets no tools. Each Pi node
  declares the `pi` access group instead of `claude`, and the models carry the
  `anthropic/` provider prefix. The `implement` sub-agents run on the model and
  effort of `implement` in `wg-eco-pi`, Sonnet at `xhigh`, which the agent
  definition states.

The `claim` node runs first in `wg`, `wg-eco`, `wg-eco-opus`, `wg-eco-pi`, and
`wg-amp`. When the run input names an issue without an assignee, it assigns the
issue to the user of the `gh` token and sets the Status of the issue in the
Project "Workgraph Kanban" to `In progress`. It leaves the Agent field empty. It
changes nothing on an issue that has an assignee, and it skips a run input that
names no issue. A failed `gh` command routes `blocked` to `ESCALATE`.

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
finding or a suggestion with the status `new` or `outstanding` fails the
review. The `implement` node writes the `reply` slot. The slot lists each
finding and each suggestion that `implement` left, with its reason. A reviewer
reports such an item `resolved` when the reason holds. The slot also holds the
decisions of `implement`. A decision records a point that `implement` decided
itself, with its reason and what the human checks on the pull request. The
`acceptance` node also reads the `reply` slot. The `pr` node lists each
decision and each suggestion not taken with the reason of `implement` in the
pull request body.

The `review-loop` node runs after a `review` that ends with `fail`. It writes
the output of `git rev-parse HEAD` to the file
`.workgraph/run-state/reviewed-head`, and the run goes to `implement`. The
`find-commit` node runs `find-commit.py` after each `done` of `implement`.
When the file holds the current HEAD, `implement` made no commit since the
review, and the run goes to `summary` and then to `pr`. Otherwise the run goes
to `test`. One run enters `review` at most 3 times: the first entry and 2
entries after `review-loop`.

The `pr` node squashes the branch onto `git merge-base origin/main HEAD` and
pushes it once with `--force-with-lease`. It never rebases, so the pushed tree
equals the tree that `test`, `acceptance`, and the reviewers checked. No node
watches CI. The human updates the branch when GitHub reports a conflict with
`main`. When a command of `pr` fails, such as the push, the lookup, the
creation or the edit of the pull request, or the acceptance comment, `pr`
reports `blocked`, which routes to `ESCALATE`. The stop message holds the
failed command and its error output.

The `implement` node discards every uncommitted change and untracked
file outside `.workgraph/` on every entry, with the command of `reset-tree`. It
discards those present before the run started too.

## Reference

The `wg` workflow is a full example with the four node kinds; the reference
below uses two nodes.

```toml
description = "Implements a change."  # optional free text for list-workflows
start = "implement"          # entry node, required

[defaults]                   # per-node settings, overridable on each agent node
harness = "claude"           # "claude", "codex", "pi", "copilot", or "amp"
model = "sonnet"
effort = "medium"

[nodes.implement]
agent = "implement"          # agent definition name (see agent-definitions.md)
outcomes = ["done"]          # closed set; the agent must report one of these
store = "summary"            # the slot keeps the node's last handoff

[nodes.implement.limits]
visits = 3                   # max times a run may enter this node

[nodes.implement.transitions]
done = "test"                # every outcome needs a transition
LIMIT = "END"                # taken when the visit limit is reached

[nodes.test]
command = "uv run pytest"    # exit 0 -> pass, anything else -> fail
read = ["summary"]           # slots delivered on entry, in this order

[nodes.test.transitions]
pass = "END"
fail = "implement"
```

A third node kind fans out:

```toml
[nodes.checks]
map = ["lint", "typecheck"]  # nodes declared in this workflow, run in parallel
resolve = "all"              # pass iff every fanned-out node passes; "any": at least one
```

A fourth node kind parks the run for a human decision:

```toml
[nodes.approve]
gate = "Ship the plan?"      # the question the human is asked

[nodes.approve.transitions]
accept = "build"             # both decisions need a transition
reject = "implement"
```

A command node may declare `script = "<file name>"` in place of `command`.

## Harness settings

An agent node can declare these settings or inherit them from `[defaults]`:

| Setting | Harness | Argument | When unset |
| --- | --- | --- | --- |
| `allowed_tools` | Claude | `--allowedTools <string>` | No flag |
| `allowed_tools` | Copilot | `--allow-tool <string>` | No flag |
| `sandbox` | Codex | `--sandbox <string>`; under `workspace-write` also `-c sandbox_workspace_write.writable_roots=[<run git directory>]`; in a linked worktree the override is `[<run git directory>, <working tree git directory>]`, and the second writable root makes `git add` and `git commit` work there | `--sandbox workspace-write` and the `writable_roots` override |
| `web_search` | Codex | `false` or `"disabled"`: `-c web_search="disabled"`, then `-c apps.connector_openai_search_service.enabled=false`; `true`: `-c web_search="live"`; a table: `-c tools.web_search=<TOML inline table>`; any other value: `-c web_search=<TOML value>` | No override |
| `trust` | Codex | `--trust` when `true` | No flag |
| `tools` | Pi | `--tools <string>` | `--no-tools` |
| `tools` | Copilot | `--available-tools <string>` | No flag |

The node's value overrides `[defaults]`. The agent definition's `tools`
overrides `allowed_tools`; it does not apply to Pi, Copilot, or Amp. workgraph passes strings
unchanged. For `web_search`, workgraph passes `false` as the mode `"disabled"`,
`true` as the mode `"live"`, a table on `tools.web_search`, and any other value
on `web_search`, serialized as TOML. `web_search = false` and
`web_search = "disabled"` also disable the search app of the ChatGPT account.
Another mode keeps the search app. Codex validates the `web_search` value, and
a value that Codex rejects fails the node run. The harness validates the other
values. Under `workspace-write`, when the target directory is in a git
repository, workgraph passes
`-c sandbox_workspace_write.writable_roots=[<run git directory>]` on a fresh
and on a resumed spawn. The run git directory is the common git directory of
the repository, `<repository>/.git`, also for a linked worktree. When the
target directory is in a linked worktree, the override names a second
writable root, the working tree git directory
`<repository>/.git/worktrees/<name>`:
`-c sandbox_workspace_write.writable_roots=[<run git directory>, <working tree git directory>]`.
The second writable root makes `git add` and `git commit` work in a linked
worktree. A Codex agent node under `workspace-write` can write the run git
directory, its hooks and its `config` included.

A node can declare only settings owned by its resolved harness. A setting
in `[defaults]` applies only to nodes of its owning harness. A workflow can
therefore set `allowed_tools`, `sandbox`, and `tools` together in `[defaults]`
for Claude, Codex, Pi, and Copilot nodes. Amp owns no harness setting: an Amp
node declares none, and no `[defaults]` harness setting applies to it.
Command, map, and gate nodes cannot declare harness settings.

```toml
[defaults]
harness = "codex"
model = "gpt-5.6-sol"
effort = "high"
sandbox = "read-only"
web_search = false
```

Without `allowed_tools` or definition `tools`, Claude's permission settings
apply. Under `--permission-mode dontAsk`, Claude denies a tool those
settings do not pre-approve. Without `web_search`, Codex applies its own
configuration.

Without `allowed_tools`, Copilot runs the tool calls that read files and the
shell commands that Copilot recognizes as read-only, such as `git status`.
Copilot denies every file edit and every other shell command. A denial does
not fail the spawn. The spawn ends with exit code 0, and the agent reports its
outcome. With `allowed_tools = "shell(git:*)"`, Copilot runs every `git` shell
command and still denies `touch`. `copilot help permissions` prints the rule
syntax.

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
access = ["notes", "cache"]  # replaces the [defaults] value
```

- Each name is a non-empty string of ASCII letters, digits, `_`, and `-`. The
  list may be empty, and it may list a name twice.
- `access` may sit in `[defaults]`. A node's `access` replaces the
  `[defaults]` value. A node with neither has no access.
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
nodes, and script nodes. `wg-eco` declares the same access as `wg`, and the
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
latest node run in the run: a transition, a `LIMIT` diversion, a gate
decision, a fan-out, and the grace entry of a `workgraph resume`. A failed
node run's session is resumed too.

- A fresh spawn receives the run input, the slot blocks, then the handoff
  block, each part separated by one blank line.
- A resumed spawn receives the slot blocks, then the handoff block in the
  `Handoff from <source>:` form, without the run input. Without a handoff, the
  last part is the line `The run re-entered <node> with no handoff.`
- When the run holds an instruction from `workgraph resume --instruction`, the
  instruction block is the last part of the prompt of a fresh spawn, a resumed
  spawn, and the fresh spawn of a fallback. The block is the line
  `Instruction from the human:`, then the text on the next lines, after one
  blank line.
- Every setting of a fresh spawn applies: the model, the effort, the outcome
  schema, and the harness settings. Claude resumes with `--resume <session>`
  and passes the agent definition again. The session keeps the definition of
  its first spawn, so an edited definition takes effect in a fresh session
  only. Codex runs
  `codex exec -C . resume <session>`. `-C .` makes the directory where the
  spawn starts, the target directory, the working directory of the resumed
  agent session. A resumed Codex spawn passes the prompt of the current agent
  definition. The agent session holds the prompt of its first spawn until Codex
  compacts it. At a compaction, Codex rebuilds the agent session with the prompt
  of the current spawn. An edited agent definition therefore takes effect in a
  resumed Codex agent session at its next compaction. Codex passes
  `-c sandbox_mode=<value>` because `codex exec resume` has no `--sandbox`
  flag, then `-c developer_instructions=<prompt>`, then
  `-c sandbox_workspace_write.writable_roots=[<run git directory>]` under
  `workspace-write`. In a linked worktree, the override names the working tree
  git directory as a second writable root, which makes `git add` and
  `git commit` work there. Outside a git repository, a resumed spawn under
  `workspace-write` passes `-c sandbox_workspace_write.writable_roots=[]`. A
  fresh spawn outside a git repository passes no override. The writable roots of
  the user's Codex configuration therefore apply to the fresh spawn and not to
  the resumed spawn. Pi resumes with
  `--session <session>` and passes every flag of a fresh spawn again,
  `--system-prompt` included. Copilot resumes with `--resume=<session>` and
  passes every flag of a fresh spawn again, `--agent` and `--add-dir` included.
  Amp resumes with `amp threads continue <session>` and passes the outcome
  instruction alone in `--execute=<message>`, with `--stream-json` and
  `--no-ide`. It passes no `--mode`, no `--effort`, and no
  `--no-archive-after-execute`, because the agent session keeps the agent
  prompt, the model, and the effort of its fresh spawn. A fresh Amp spawn
  passes `--no-archive-after-execute`, which keeps the agent session
  resumable.
- A Copilot node run reads its agent session from the `sessionId` of the
  last `result` event, else from `data.sessionId` of the last `session.start`
  event. The `session.resume` event of a resumed spawn names no agent session.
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
  session that the outcome request resumed. The grace entry of the following
  `workgraph resume` resumes the stored session, under the message rules and
  the fallback of a resumed spawn.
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
  runs. It passes the arguments and the settings of a resumed spawn.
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
has no special case. Exit 0 is `pass` and any other exit is `fail`.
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

An agent node declares `store = "<slot>"` to name the slot it writes. An agent
or command node declares `read = ["<slot>", ...]` to name the slots it
receives, in delivery order. A slot name is a non-empty string of ASCII
letters, digits, `_`, and `-`.

- The run state keeps the store under `store`, an object from slot name to
  text.
- An agent node run that ends with a handoff writes the handoff text to the
  node's slot and replaces the previous value. A node run that ends with no
  handoff, with a failure, or with an outcome routed to `ESCALATE` leaves the
  slot unchanged. A fanned-out agent node run writes its slot the same way.
- A new run starts with an empty store. `resume` keeps the store.
- The delivered slots of a node run are the `read` slots that hold a value, in
  `read` order. workgraph reads them when the node run starts. A slot that no
  node run has written is omitted.
- A fanned-out node run receives the store as it stood when its map node run
  started. It never receives a write from a node of the same fan-out.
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
- A command node run that starts while the run state holds an instruction finds
  the text in the file `<run state directory>/<node run>.instruction`. The
  environment variable `WORKGRAPH_INSTRUCTION` holds the file path. This
  applies with or without `read` and with or without an incoming handoff.
- All paths are absolute. The run state directory is `.workgraph/run-state/`
  of the target directory. The files hold UTF-8 text.
- `WORKGRAPH_STORE` is unset for a node without `read`, `WORKGRAPH_HANDOFF` is
  unset when the node has no incoming handoff, and `WORKGRAPH_INSTRUCTION` is
  unset when the run state holds no instruction. In each case workgraph removes
  a value that its own environment sets. Without an instruction, workgraph
  creates no `.instruction` file.
- The file delivery changes neither the outcome nor the handoff the node run
  reports or forwards.

The `start` event of a node run that receives at least one slot carries
`store`, an object from slot name to delivered text, in `read` order. A
`start` event with no delivered slot carries no `store`.

## Escalation

An outcome routed to `ESCALATE` stops the run with the escalation stop. The
`end` event of the node run carries `target = "ESCALATE"`.

- The handoff of the node run is the stop message. Without a handoff, the
  message is `node '<node>': outcome '<outcome>' routes to ESCALATE`. A
  command node run that ends with `fail` reports a handoff, so that handoff is
  the stop message. A command node run that ends with `pass` reports none.
- `resume` enters the node as a grace entry with the handoff the node run
  received.

An outcome of a fanned-out node routes to `ESCALATE` through the `transitions`
of that node:

- Every fanned-out node run finishes and records its outcome and handoff.
- After the fan-out, the first fanned-out node in `map` order whose outcome
  routes to `ESCALATE` escalates. Its handoff is the stop message. The stop
  event and the stop line name that fanned-out node.
- A fanned-out failure never escalates, even when `fail` routes to
  `ESCALATE`.
- The map node run reports no outcome. Its `end` event carries
  `escalation = "<fanned-out node>"` in place of `outcome`.
- `resume` enters the map node and runs the whole fan-out again.

## Journal events

The journal `journal.jsonl` of the run record holds the facts that
`show-node`, `show-journal`, and `show-journal --graph` render. These events carry them:

- `run` carries `start`, the start node of the workflow, and `directory`, the
  absolute path of the target directory. workgraph normalizes the path and
  resolves no symbolic link. `run` also carries `repository`, the repository name (see
  [Commands](commands.md)). The event has no `repository` when the
  repository folder is `default`.
- `mount_skipped` carries `mount`, the catalog name of a skipped optional
  mount, and `source`, its source after `~` expansion, or `@tree` or `@git`.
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
  prints no progress line.
- `network_denied` carries `node`, the node run name, `host`, and `port`. `host`
  is the lowercase host of the request, or the IPv4 address of a denied direct
  connection. The proxy writes one event per distinct `host:port` per spawn.
  `show-journal` renders it as `node '<node>': network denied <host>:<port>`,
  with `<node>` the node name. The event prints no progress line.
- `start` carries `kind`, the node kind: `agent`, `command`, or `map`. On a
  node run of an agent node, it also carries `harness`, the harness that node
  run resolves. A fanned-out node run carries both as any other node run does.
  On a node run of a script node, `kind` is `command` and `start` also carries
  `script`, the absolute path of the resolved script.
- `stop` carries `spent_time` and `spent_cost`, the spent amounts of the run
  at the stop, on every stop.
- `stop` carries `message` for the reasons `failure`, `escalation`, `budget`,
  and `interrupted`. The message is the text the run state stores as `reason`.
  An interrupt stores no `reason`, so its message is
  `node '<node>': interrupted`.
- `stop` carries `question`, the question of the gate, for the reason `gate`.

## Time budget

A workflow may bound the wall-clock time a run spends in node runs:

```toml
[budget]
time_soft = "30m"            # soft limit: stop before the next node
time_hard = 2700             # hard limit: kill the node run in progress
```

- A duration is a bare number of seconds, or a string of a number with the
  unit `s`, `m`, `h`, or `d`: `90`, `"90s"`, `"1.5m"`, `"2h"`, `"1d"`. It must
  be positive and finite. The same grammar applies to `--add-time`.
- Either key may be absent. `time_hard` must not be below `time_soft`.
- Spent time is the sum of the wall-clock durations of the run's node runs,
  carried across resumes. A map node's run counts once, as the wall-clock of
  the fan-out. Time while the run is stopped does not count. The run state
  stores it as `spent_time`.
- Soft limit: before entering a node, when the spent time is at or past a
  limit, the run stops with exit 5 and `stopped = "budget"`. The pending
  handoff stays in the state; `workgraph resume --add-time <duration>`
  enters that node as a grace entry.
- Hard limit: when the spent time reaches the hard limit, workgraph sends
  SIGINT to the process group of the node run's spawn and waits up to 5 s for
  the spawn to exit. workgraph then kills the process group and every
  descendant of the spawn. It also kills a descendant that the spawn started
  outside its process group before the SIGINT, even when the spawn exits on
  the SIGINT. The spent time includes the wait. Each fanned-out node gets the
  time left at the start of the fan-out. A killed
  node run is a failure (exit 2, `stopped = "failure"`) whose message names
  the hard limit.
  `resume --add-time <duration>` re-enters it as a grace entry. A
  killed fanned-out node counts as not passing.
- Every failure, escalation, and budget stop stores its message in the run
  state as `reason`; `workgraph status` prints it.
- `workgraph resume --add-time <duration>` grants the run more time. A grant
  raises every declared limit by the amount, accumulates across resumes, and
  is stored in the run state as `added_time`. A grant never creates a limit
  the workflow did not declare. `resume` refuses, and records nothing, when
  the workflow declares no time limit and `--add-time` is passed, or when the
  spent time is still at or past a limit after the grant. Editing the
  workflow file is the other way to raise the budget: `run` and `resume`
  read it on each call.

## Cost budget

A workflow may bound the USD a run spends in agent node runs:

```toml
[budget]
cost = 5.0                   # stop before the next node once 5 USD are spent
```

- `cost` is a positive, finite number of USD. It may appear with or without
  the time keys.
- Spent cost is the sum of the `total_cost_usd` values the harness reports
  for the run's agent node runs, fanned-out nodes included, carried across
  resumes. A command node adds nothing; a result without the field, or with
  a non-numeric, negative, non-finite, or too-large one, adds nothing; a
  failed agent run adds the cost it reported. The run state
  stores it as `spent_cost`.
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
- A node run that the hard limit kills adds the cost its harness reported
  before the kill. Pi reports it per model call. Claude Code and Copilot
  report it on the SIGINT. For Amp, workgraph reads `amp threads usage` for
  the window from the start of the spawn to the read after the kill. Codex
  reports none, and the next spawn that resumes the Codex agent session
  counts it.
- Before entering a node, when the spent cost is at or past the limit, the
  run stops with exit 5 and `stopped = "budget"`, like a soft time limit.
  The node run in progress always finishes; there is no mid-node cost check.
  A map fan-out can therefore overshoot the limit by the cost of its
  fanned-out nodes.
- A node run that never ends has no cost bound: declare `time_hard` with
  `cost`; the hard limit stops such a node run.
- `workgraph resume --add-cost <usd>` grants the run more cost. A grant
  raises the limit, accumulates across resumes, and is stored in the run
  state as `added_cost`. `resume` refuses, and records nothing, when the
  workflow declares no `cost` and `--add-cost` is passed, or when the spent
  cost is still at or past the limit after the grant.

Rules, all validated at load time:

- `description` is optional. Its value is a string. `workgraph` does not
  interpret it.
- Every `[budget]` value is positive and finite. The loader refuses `nan`,
  `inf`, and a number too large for a float.
- Each table accepts a closed set of keys. The loader refuses an unknown key:
  - top level: `description`, `start`, `defaults`, `nodes`, `budget`;
  - `[defaults]`: `harness`, `model`, `effort`, `allowed_tools`, `sandbox`,
    `web_search`, `trust`, `tools`, `access`;
  - a node: `agent`, `command`, `script`, `map`, `gate`, `outcomes`, `store`, `read`,
    `transitions`, `limits`, `resolve`, and the nine keys of `[defaults]`;
  - `limits`: `visits`, `reset`;
  - `[budget]`: `time_soft`, `time_hard`, `cost`.

  The keys of `transitions` are open. Each must be an outcome of the node or
  `LIMIT`. On a fanned-out node, each must be an outcome of the node.
- Each field holds a value of one shape:

  | Field | Accepted value |
  | --- | --- |
  | `start`, `agent`, `command`, `script`, `gate` | non-empty string |
  | `description`, `resolve`, `harness`, `model`, `effort`, `allowed_tools`, `sandbox`, `tools`, `limits.reset` | string |
  | `nodes`, `nodes.<node>`, `defaults`, `limits`, `transitions` | table |
  | `outcomes`, `map` | non-empty list of distinct non-empty strings |
  | `store` | non-empty string of ASCII letters, digits, `_`, and `-` |
  | `read` | non-empty list of distinct non-empty strings of ASCII letters, digits, `_`, and `-` |
  | `access` | list of non-empty strings of ASCII letters, digits, `_`, and `-` |
  | `transitions.<key>` | string |
  | `limits.visits` | integer of at least 1, not a boolean |
  | `web_search` | any TOML value |
  | `trust` | boolean |

- A node declares exactly one of `agent`, `command`, `script`, `map`, or
  `gate`. A node with `script` is a command node.
- The loader resolves the agent definition of every agent node, fanned-out
  nodes included, and refuses the workflow when one is missing.
- The loader refuses the workflow when the script of a script node is
  missing.
- The loader refuses the workflow when the user that runs workgraph cannot
  execute the script file of a script node.
- An agent node declares a non-empty `outcomes` list; `harness`, `model`, and
  `effort` must each resolve from the node or `[defaults]`. `harness` is
  `claude`, `codex`, `pi`, `copilot`, or `amp`.
- A command node has the fixed outcomes `pass` and `fail`. It declares no
  `outcomes`, no `store`, and no agent settings.
- A map node also has the fixed outcomes `pass` and `fail`, resolved with
  `resolve` over the fanned-out nodes' outcomes. It declares no `outcomes`,
  no `store`, no `read`, no `access`, and no agent settings. One fan-out
  counts as one visit to the map node.
- A fanned-out node must have `pass` among its outcomes and declares no
  `limits`. It may declare `transitions` whose every target is `ESCALATE`.
  The table need not cover every outcome. It cannot be the start node, a
  transition target, a map node, or fanned out twice. Its failure counts as
  not passing and never stops the run.
- A map node's handoff holds one block per fanned-out node, in `map`
  order, separated by one blank line. A block opens with
  `<node>: <outcome>`. The node's handoff text follows on the next lines
  when there is any. A failed node's block opens with
  `<node>: failure`, and its body is the failure string. The successor sees
  the map node as the handoff source. A map node never forwards the handoff
  it received. A handoff delivered to the map node is forwarded to every
  fanned-out node. A fanned-out agent node run and a fanned-out command node
  run receive the instruction as any other node run does.
- A gate node has the fixed outcomes `accept` and `reject`. `gate` is a
  non-empty question. It declares no `outcomes`, `store`, `read`, `access`,
  `limits`, or agent settings, and cannot be fanned out. It may be a `LIMIT`
  transition target.
- Reaching a gate parks the run (exit 4) with the pending handoff as the
  review material. `accept` forwards that handoff to the target unchanged.
  `reject` delivers a handoff from the gate whose text is JSON:
  `{"received": <pending handoff text or null>, "feedback": "<text>"}`.
  The entry either decision causes is a grace entry.
- Only an agent node declares `store`. An agent or command node declares
  `read`, fanned-out nodes included. Two nodes cannot declare one slot, and
  every `read` entry names a slot that some node declares.
- Transitions are total: every outcome maps to a node name, `END`, or
  `ESCALATE`, except on a fanned-out node.
- `END`, `LIMIT`, and `ESCALATE` are reserved. `END` as a transition target
  completes the run. `ESCALATE` is valid only as a transition target. Neither
  a `LIMIT` transition nor a gate decision may target it. A `LIMIT`
  transition key routes the node when its visit limit is reached; without
  one, reaching the limit stops the run (escalation). The diversion happens
  on entry, before the node runs, and the target receives the handoff the
  node was about to receive.
- `limits.reset` names an outcome; a node run ending with it returns the
  node's visit count to zero, so `visits` bounds entries since the last
  reset. `reset` requires `visits` and must be one of the node's outcomes.
- An agent node may report a free-text handoff with its outcome. workgraph
  delivers it to the next node's prompt after the run input and the slot
  blocks, then discards it. A node with `store` also keeps its handoff in its
  slot. A command node receives its incoming handoff in the file
  `WORKGRAPH_HANDOFF` names.
- A command node run that ends with `pass` forwards the incoming handoff
  unchanged, with its original source, to its own successor.
- A command node run that ends with `fail` reports a handoff from the command
  node. The handoff has this layout:

  ```
  <command>
  exit <code>
  <run record>/<node run>.stdout
  <run record>/<node run>.stderr

  stdout:
  <last 100 lines of stdout>

  stderr:
  <last 100 lines of stderr>
  ```

  `<command>` is the node's `command` string as the workflow file declares it.
  For a script node, it is the resolved script path, shell-quoted.
  `<code>` is the exit code of the process. Both paths are absolute and name
  the output files in the run record. A node run in a container reads these
  paths only through a mount that holds them. The text has no trailing
  newline.
- A section decodes the output file as UTF-8. An invalid byte reads as `�`.
- A section splits the output on `\n` only, drops the empty piece after a final
  newline, and keeps the last 100 lines. An output of 100 lines or fewer
  appears whole.
- An output file that holds zero bytes has no section. When both output files
  are empty, the text ends after the stderr path line.
- A fanned-out command node's handoff fills its block in the map node handoff.
- A spawn failure or a hard time limit is a node failure and reports no
  handoff.

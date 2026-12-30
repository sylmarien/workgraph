# workgraph

Orchestrates development workflows declared as graphs. Nodes run agents or commands; a node's outcome selects the transition to follow.

## Language

**Workflow**:
A named directed graph of nodes with one start node. Loops are allowed.
_Avoid_: Pipeline, flow, DAG

**Node**:
A workflow-local binding of one agent definition, command, or list of branches to outcomes, transitions, and a budget.
_Avoid_: Step, stage, state

**Agent node**:
A node that runs an agent. It references an agent definition by name and declares its own outcome set.

**Command node**:
A node that runs a command and declares its outcomes as outcome entries, each with an `exit` that lists exit codes or is `"catchall"`. A node run ends with the outcome entry that lists the exit code of the command, else with the catch-all entry, the one outcome entry that declares `exit = "catchall"`. A command that a signal kills, when workgraph did not send the signal, has the exit code `-<n>` for signal `<n>` and takes the catch-all entry. With sandboxing `"podman"`, the exit code is the exit code of the `podman` process.
_Avoid_: Check node, deterministic check

**Script**:
An executable file that a command node runs in place of a command, resolved by file name from the levels.
_Avoid_: Hook, checker

**Script node**:
A command node that declares a script in place of a command.

**Map node**:
A node that runs its branches in parallel. It waits for all of them, then takes the first outcome entry whose condition holds, else the last one.
_Avoid_: MapReduce node, parallel node

**Branch**:
One of the parallel parts of a map node. It holds the first node, which `map` lists, and every node that transitions and budget transitions reach from there. Its nodes are agent nodes and command nodes, and they run one at a time. A branch gives the map node the outcome of its last node run. A failure of a node run ends the branch without an outcome. A node belongs to at most one branch.
_Avoid_: Lane, path, track

**Fanned-out node**:
A node of a branch.
_Avoid_: Child node, mapped node

**Fan-out**:
One execution of the branches of a map node. It can last over several node runs of the map node. A map node run goes on with the previous fan-out in two cases. In the first case, the previous map node run gave no outcome, and the run comes back by a resume, by `CONTINUE`, or by a budget transition that targets the map node. In the second case, the run parked at a steer node through an outcome entry whose condition is `any = "FAILURE"` alone. Every other map node run starts a new fan-out. When a fan-out goes on, a branch that gave an outcome keeps it, and every other branch starts at the node where it stopped.

**Gate node**:
A node that parks the run and waits for a human decision. It declares its decisions as outcome entries, and `accept` and `reject` are the default.
_Avoid_: Approval node, checkpoint, human-in-the-loop

**Steer node**:
A node that declares `steer`, a non-empty text, and parks the run for the human.
_Avoid_: Human node

**Sender**:
The node whose node run or decision chose the steer node as its target. A node whose outcome a resume gives is the sender when the transition of that outcome chooses the steer node.

**Park**:
Stopping a run at a gate node to wait for a decision, or at a steer node to wait for the human. A park is not a failure.
_Avoid_: Pause, suspend, block

**Decision**:
The outcome a human gives a run parked at a gate node. A decision with feedback delivers the feedback to the target node, and every other decision forwards the pending handoff. A decision counts one visit of the gate. The resume then takes the transition of the decision, so a condition reads the visit count and the values that the resume changed.
_Avoid_: Approval, verdict

**Review material**:
The pending handoff a gate node shows the human. At a steer node, it is the handoff of the sender.
_Avoid_: Artifact, payload

**Feedback**:
Free text a human attaches to a decision that requires it. The gate node delivers it as its handoff.
_Avoid_: Comment, note

**Instruction**:
Free text a human attaches to a resume. Every node run that starts while the run state holds an instruction receives it: an agent node run as the last part of its prompt, in the block that starts with the line `Instruction from the human:`, and a command node run in the file that `WORKGRAPH_INSTRUCTION` names. The handoff and the feedback stay unchanged. The run drops the instruction when it follows the transition of a node run's outcome. A resume that gives the outcome of a node drops the stored instruction, and the instruction of that resume goes to the next node run that starts. A command node run whose chosen outcome entry has `handoff = "forward"` keeps it for the next node run, unless its chosen target is `END`. In a fan-out, each branch that runs receives the instruction, and each branch drops it on its own.
_Avoid_: Note, comment, message

**Defect**:
A change whose issue reports behavior that differs from the intended behavior.
_Avoid_: Bug, fix

**Diagnosis**:
The issue comment under the heading `## Diagnosis` that states a defect's reproduction with command and output, the minimized scenario, the hypotheses considered, the supported cause, and the experiment that distinguished it. The `diagnose` node writes it and the `design` node reads it.

**Specification**:
The design of a change: the issue body or issue comment under the heading `## Specification` that states the change's category, semver category, summary, current behavior, desired behavior, key interfaces, acceptance criteria, open choices, and out-of-scope items. The `design` node finds, writes, or revises it; the `plan` node plans from it.
_Avoid_: Agent brief, design doc, spec, PRD

**Semver category**:
The kind of version bump a change causes: `major`, `minor`, or `patch`. The `design` node writes it on the `Semver category:` line of the specification. The `pr` node writes it as the Conventional Commits prefix of the commit summary.

**Implementation plan**:
The ordered tasks that implement a specification: the issue comment under the heading `## Implementation Plan` that states the goal, the approach, the files, and the tasks, each with its files, interfaces, tests, and commit summary. The `plan` node finds, writes, or revises it; the `implement` node follows it task by task.
_Avoid_: Task list, roadmap, work breakdown

**Task cycle**:
The red-green-refactor sequence the `implement` node runs for one test that a plan task lists. The test is written from the task's behavior and fails, the production change makes it pass, and the code that the change touched is refactored while the tests pass. The last task cycle of a plan task ends with one commit.

**Evidence validation**:
A command node run that checks an agent node's report against the specification for presence, shape, and matching ids and hashes, never for the truth of the reported results.
_Avoid_: Evidence check, verification

**Acceptance check**:
The node run that runs the changed tool against every acceptance criterion of the specification and reports what the tool printed.
_Avoid_: Verification, smoke test, QA

**Acceptance evidence**:
The report of an acceptance check: one entry per criterion, holding the command, the exit code, and the output, or the reason the criterion is not observable. An entry is never called an observation, which is a reviewer's term.
_Avoid_: Observation, proof, test report

**Acceptance run**:
A run that an acceptance check starts to exercise a changed workgraph; its agent nodes run on Haiku 5.5 through Pi.
_Avoid_: Inner run, nested run, self-check run

**Finding**:
A request for a change that a reviewer or an acceptance check reports. The node run that reports it ends with `fail` while one finding is `new` or `outstanding`.
_Avoid_: Blocker, violation, must-fix

**Suggestion**:
A reviewer's proposal of a change that would improve the code. The node run that reports it ends with `fail` while one suggestion is `new` or `outstanding`. The `implement` node takes the suggestion, or leaves it with a reason that the reviewer checks.
_Avoid_: Nit, optional finding

**Observation**:
A reviewer's statement about the change or the code that asks for nothing, such as behavior beyond the specification or a follow-up refactoring.
_Avoid_: Note, remark

**Agent definition**:
The specification of the agent an agent node runs, written in the harness's native format and shared across workflows.
_Avoid_: Agent spec, agent config

**Definition**:
A workflow file or an agent definition: one file under `workflows/` or `agents/`. It resolves from the target level, the invocation level, and the home level.
_Avoid_: Asset, resource, artifact

**Level**:
One of the three `.workgraph` directories that workgraph resolves files from, in order of strength: the target level (`<target directory>/.workgraph/`), the invocation level (`<current directory>/.workgraph/`), and the home level (`~/.workgraph/`). A stronger level shadows a weaker one.
_Avoid_: Scope, layer, tier

**Plugin bundle**:
One version of the workgraph plugin, as the harness's plugin manager cached it. It supplies the skills and no definition.
_Avoid_: Package, distribution, plugin copy

**Home definitions**:
The home level, `~/.workgraph`, holding a user's own definitions. A definition there yields to one of the same name at the target level or the invocation level.
_Avoid_: Global config, user install, home installation

**Configuration file**:
The `config.toml` of a level. The target configuration file, the invocation configuration file, and the home configuration file hold the settings of a run. `run` and `resume` read, merge, and validate the configuration files before the first node run.
_Avoid_: Global config, settings file

**Prepare command**:
The command that `prepare` of the home configuration file names, which `run` and `resume` run on the host before they read the configuration files.

**Harness**:
The runtime that executes an agent: `claude` (Claude Code), `codex` (the Codex CLI), `pi` (Pi), `copilot` (the GitHub Copilot CLI), `amp` (the Amp CLI), or `antigravity` (the Antigravity CLI), selected by the `harness` setting. Claude reports the cost of a node run; Codex reports token usage, from which workgraph estimates the cost. Pi reports the cost of each model call, and workgraph sums them. Copilot reports the session cost in AI credits, and workgraph converts it to USD. Amp reports no cost in its output, so workgraph adds the Amp credits and the list-price estimate that `amp threads usage` reports for each spawn's time window. Antigravity reports token usage, from which workgraph estimates the cost, as for Codex.

**Harness table**:
The table `[defaults.<harness>]` of a workflow file, one for each harness. It holds the `model`, the `effort`, and the argument lists of that harness. An agent node takes each of them from its own value, else from its shared settings, else from the harness table of its harness. The harness table of another harness does not apply to it.
_Avoid_: Harness settings, harness defaults

**Shared settings**:
A table `[shared.<name>]` of a workflow file that holds settings for several agent nodes or command nodes. A node takes them with `use`, and a key of the node replaces the same key of the shared settings.

**Argument list**:
A list of strings that a node, shared settings, or a harness table sets as `arguments` for a fresh spawn or as `resume_arguments` for a resumed spawn. Each item is one argument that workgraph adds to the argv of the spawn. workgraph looks for a list in the node, then in its shared settings, then in the harness table. A fresh spawn takes the first `arguments` that is set. A resumed spawn takes the first list that is set, and in each place `resume_arguments` comes before `arguments`. An empty list counts as set.
_Avoid_: Flags, extra arguments

**Path placeholder**:
The text `{run_git_directory}` or `{working_tree_git_directory}` in an item of an argument list. workgraph replaces every occurrence of it in the item with the absolute path of the run git directory or of the working tree git directory, and leaves the rest of the item unchanged.
_Avoid_: Template variable, argument variable

**Harness command**:
The executable and the leading arguments that every spawn of a harness runs before the harness arguments. The configuration files set it under `[harnesses]`. It defaults to the harness name, and to `agy` for `antigravity`.
_Avoid_: Launch command, harness executable

**Sandboxing**:
workgraph's isolation of every spawn of a run, selected by `sandboxing` in the configuration files: `"podman"` runs each spawn in a container, `"none"` runs it on the host.
_Avoid_: Sandbox, containerization

**Codex sandbox**:
The isolation Codex applies to its own commands, set by `--sandbox` in the argument list of a fresh or a resumed spawn. It nests inside sandboxing.
_Avoid_: Sandbox

**Catalog**:
The catalog entries of the configuration files. Mounts, network rules, variable entries, container settings, and groups share one name space.
_Avoid_: Container definition, environment, profile

**Catalog entry**:
One named item of the catalog: a mount, a network rule, a variable entry, a container setting, or a group.
_Avoid_: Grant, permission

**Access**:
The catalog names a node lists in its `access` setting. With sandboxing on, a node run gets only its access and what workgraph provides.
_Avoid_: Selection, grants, permissions

**Mount**:
A catalog entry that places a host directory or file at a destination path in a node run's container: a bound mount or a prepared mount.

**Bound mount**:
A mount of its source as it is.

**Prepared mount**:
A mount of a directory workgraph builds per run from the entries of a source that `include` selects and `exclude` does not. Each entry is bound or copied; no write to a copied entry reaches the source.
_Avoid_: Filtered mount

**Read-only path**:
A path below the source of a read-write bound mount that the mount lists in `readonly`. With sandboxing `"podman"`, a node run reads it and cannot write, create, remove, or rename it or anything inside it.

**Home mount**:
A mount with `home` that holds the harness home of one harness.

**Run working tree**:
The top level of the git working tree that holds the target directory. A mount names it with the source `@tree`, and a path relative to it with the source `@tree/<path>`.
_Avoid_: Workspace, checkout

**Run git directory**:
The common git directory of the run working tree. A mount names it with the source `@git`.

**Working tree git directory**:
The git directory of the run working tree. It equals the run git directory in a main working tree, and it is `<run git directory>/worktrees/<name>` in a linked worktree.

**Network rule**:
A catalog entry that gives a node network destinations: hosts through workgraph's proxy, host loopback ports, or the open network.
_Avoid_: Allowlist, firewall rule

**Blocked host**:
A host that a network rule with `open` lists in `blocked_hosts`. A node run cannot connect to it by its name.

**Pinned address**:
The IPv4 address that workgraph resolves at the spawn for a host of a node run with hosts. The container finds it in `/etc/hosts`.

**Variable entry**:
A catalog entry that sets environment variables in a node run, each to a literal or to the value of a host variable.
_Avoid_: Environment entry, env

**Container setting**:
A catalog entry that adds an option to the `podman run` command of a node run: `unmask_proc` unmasks `/proc`, so the node run can start a nested container.
_Avoid_: Container option, podman flag

**Group**:
A catalog entry that lists other catalog names. A node that lists a group gets every entry it lists.
_Avoid_: Alias, role, bundle

**Leftover container**:
A container of a node run that outlives the `run` or `resume` that started it. The next `run` or `resume` in the same directory removes it when sandboxing is `"podman"`.
_Avoid_: Orphan, stale container

**Start check**:
The checks `run` and `resume` apply before the first spawn when sandboxing is `"podman"`: they check the image, read the default seccomp profile of podman, and resolve the access of every spawning node against the catalog to check its sources, host variables, destinations, home mounts, and harness executable.
_Avoid_: Preflight, start validation

**Run**:
One execution of a workflow, from its start node until `END`, a failure, a park, a budget stop, or an interrupt.
_Avoid_: Execution, instance, job

**Node run**:
One entry of a node by a run, from its start to its outcome or failure. Named `<node>#<n>`, where `n` counts the node's node runs in the run, starting at 1 and never reset.
_Avoid_: Visit, execution, attempt

**Agent session**:
The conversation a harness keeps for an agent node run, named by Claude's session ID, Codex's thread ID, Pi's session ID, Copilot's session ID, Amp's thread ID, or Antigravity's conversation ID. A node run resumes the session of the node's latest node run in the run. The first node run of a node starts fresh. An outcome request resumes the session of the spawn that reported no outcome. An interruption during an agent node run that is not fanned out stores the session the node run named or resumed, and the node run that follows resumes it. When the run state stores no session, the entry of the node resumes the session that the stdout file of a cut node run names. When the stdout file names no session, the entry resumes the session that the outcome request of the cut node run resumed. Without an outcome request, it resumes the session the cut node run resumed, unless that node run fell back. The rules for a cut node run cover fanned-out agent node runs.
_Avoid_: Conversation, thread, context

**Spawn**:
One harness process a node run launches. A node run has one spawn. A fallback adds a fresh spawn after the resumed spawn, and an outcome request adds a spawn after a spawn that reports no outcome.
_Avoid_: Attempt, process, launch

**Background wait limit**:
The idle time after the last turn of the main agent at which Claude Code and Copilot stop the background work of a spawn: 1800 s.
_Avoid_: Timeout

**Fallback**:
The fresh spawn a node run makes after its resumed spawn exits non-zero. The node run keeps its name and counts one visit; the resumed spawn's output moves to `<node run>.resume.stdout` and `.resume.stderr`.
_Avoid_: Retry, restart

**Outcome request**:
The spawn that a node run makes after a spawn that exits with code 0 and reports no outcome. It resumes the agent session of that spawn with a fixed message that asks for the outcome. A node run makes one at most.
_Avoid_: Retry, resume, nudge

**Predecessor**:
The node run whose end event carried the agent session a node run resumed. A view names it in the suffix `resumed <predecessor>`. When no end event carries that session, the session identifier stands in for the predecessor.
_Avoid_: Parent, previous run, source session

**Fallback marker**:
The `FALLBACK → fresh spawn` text a view draws where a node run fell back. It carries the error in the journal and in a `stdout` section; a `stderr` section draws it alone.
_Avoid_: Fallback line, fallback row

**Outcome request marker**:
The `OUTCOME REQUEST → same session` text that a view draws where a node run made an outcome request.

**Run record**:
The folder of a run in the run records directory. It holds the journal, every node run output, the prompt file of every agent node run, and the copy of the workflow file. `run` creates it, `resume` appends to it, and only `remove-run-records` removes it.
_Avoid_: Logs, artifacts, history

**Run state directory**:
The directory `.workgraph/run-state/` of the target directory. It holds the state and the files that a node process reads by path. The state is not a part of the run record.

**Node run output**:
The stdout and stderr the process of a node run writes. workgraph keeps them for observation. A map node run and a gate node run have none.
_Avoid_: Logs, capture

**Transcript**:
The rendered view of an agent node run's stdout. A Claude node run renders its text blocks and one `▸ <tool>: <summary>` line per tool call; each row of a sub-agent starts with two spaces, at any depth. show-node and show-journal `--with-nodes` drop thinking, the StructuredOutput call, tool results, and the system, rate-limit, and result lines. A Codex node run renders the narration of its agent messages and one `▸ <item type>: <summary>` line per command execution, file change, web search, and MCP tool call. Reasoning and every other item are dropped. A Pi node run renders the text blocks of its assistant messages and one `▸ <tool>: <summary>` line per tool execution; a text block that is a JSON object with a `handoff` key renders as that handoff. A Copilot node run renders the content of its assistant messages and one `▸ <tool>: <summary>` line per tool execution. An Amp node run renders its text blocks and one `▸ <tool>: <summary>` line per tool call; a text block that is a JSON object with a `handoff` key renders as that handoff, and each row of a sub-agent starts with two spaces. An Antigravity node run renders the text of its messages, one `▸ <tool>: <summary>` line per tool call, and one `▸ <tool>: <role>` line per sub-agent; a message that is a JSON object with a `handoff` key renders as that handoff.
_Avoid_: Log, conversation

**Permission denial**:
A tool call that Claude Code denied. show-node lists each one in the `permission denials` section of a Claude agent node run.

**Journal**:
The append-only record of a run's events, written as they happen.
_Avoid_: Log, history, trace

**Origin**:
The prefix show-journal `--with-nodes` puts on every line to name its source: `[<node run>] ` for stdout, `[<node run> stderr] ` for stderr, `[workgraph#] ` for a journal event.
_Avoid_: Tag, label, source column

**Observe**:
Reading the state and the run record while or after a run: `status`, `show-node`, `show-journal`, and the follows. Observing never writes the state or the run record.
_Avoid_: Inspect, monitor

**Follow**:
Keeping an observed view current while the run writes. A follow ends when the run stops or the followed node run ends.
_Avoid_: Tail, watch, attach

**In progress**:
A run whose process is running its nodes. The run holds the lock on the lock file while it is in progress. A take-over that workgraph starts also holds the lock, and the run stays stopped. The file stays on disk after the run.
_Avoid_: Live, active, alive

**Interrupted**:
A run stopped by a signal workgraph handled, or whose process exited between events. A handled signal records the stop and adds the cut node run's time to the spent time; an exit leaves no stop. It resumes at the node it was entering.
_Avoid_: Crashed, killed, aborted

**Cut node run**:
A node run that has no `end` event in the journal once the run's process has exited. A node run that a `stop` or `resume` event follows without its `end` event is also cut. An interrupted run leaves one for each node run that was in progress.
_Avoid_: Aborted node run, unfinished node run

**Cancellation**:
workgraph killing the process group and every descendant of every spawn in progress and reaping the spawn, on a hard limit or an interrupt, before it writes the stop and releases the lock. With sandboxing `"podman"`, it then removes the container of each spawn. On a hard limit, workgraph first sends SIGINT to the process group and waits up to 5 s for the spawn to exit.
_Avoid_: Teardown, shutdown, cleanup

**Stop line**:
The one line that reports a stop: `END`, or the stop reason and the node, then the spent amounts. `run`, `resume`, and `show-journal` end on it; `status` prints it first.
_Avoid_: Summary, footer, banner

**Running line**:
The line that reports a run in progress: the node run in progress and its elapsed time, then the spent amounts. `status` prints it first; `show-journal` ends on it, untimestamped.
_Avoid_: Progress bar, spinner, live line

**Failure**:
A node run ending without an outcome. The failure of a fanned-out node run ends its branch, and the other branches go on, unless the hard limit killed the node run. Every other failure stops the run, except when a budget transition follows.
_Avoid_: Crash

**Resume**:
Restarting a stopped run at the node where it stopped, from the run's saved state. Resuming a run parked at a gate node delivers a decision to the gate node instead of re-running it. Resuming a run parked at a steer node takes no decision and runs the sender again with the handoff that the sender received. A resume that enters a map node goes on with its fan-out or starts a new one. A resume can give the outcome of the agent node that it would enter, the sender after a park at a steer node; the run then follows the transition of that outcome, and the node does not run again. A decision whose chosen target is `CONTINUE` enters the node that a budget transition routed the run away from. A resume at the target of a budget transition keeps the rules of that node run. A resume changes the limits, the variables, the visit counts, and the visit budgets of the run as its options state. A run at or past a limit resumes only when the resume raises the limit above the spent amount, or when the chosen target of its decision or outcome is `END`. After the budget stop of a visit budget, a run resumes only when each visit count that reached its visit budget is below it, or when the resume gives an outcome whose chosen target is `END`.

**Take-over**:
Opening the agent session of an agent node of a stopped run in an interactive harness session that the human drives. The agent node is the node that a resume would enter, or a node where a resume would start a branch. The run stays stopped.

**Hand-back**:
The resume that follows a take-over.

**Outcome**:
One value from a node's closed set of possible results. A node declares its outcomes as outcome entries. A gate node that declares none has the default ones, and a steer node has no outcome.
_Avoid_: Result, status, exit state

**Outcome entry**:
One item of the `outcomes` of a node: an outcome name, or a table with a name and optionally a tone. The table of a command node also has an `exit`, and optionally a `handoff`. The table of a gate node can have `feedback`. A command node and a map node declare every outcome entry as a table. An outcome entry of a map node has a condition, except the last one.
_Avoid_: Rule

**Tone**:
The verdict of an outcome: `success`, `attention`, `failure`, or `neutral`. An outcome entry without a tone has `neutral`. The default decisions of a gate node, `accept` and `reject`, have `success` and `attention`. Every outcome entry has its own tone, whatever its name. The journal records the tone of each outcome and decision, and the views draw a node run that ended with an outcome by its tone.
_Avoid_: Severity, level, status

**Handoff**:
Optional free text a node run reports alongside its outcome. workgraph delivers it to the node the taken transition targets, then discards it. A resume that gives the outcome of a node can give the handoff of that outcome. A command node writes no handoff. workgraph builds one from the node run output, as the `handoff` of the chosen outcome entry selects: `output` selects the header, the `stdout:` section, and the `stderr:` section, `stdout` and `stderr` select the header and one section, `forward` passes on the handoff that the node run received, unchanged, with its original source, and `none` passes on no handoff. The header holds the command, the line `exit <code> -> <outcome>`, and the absolute paths of the stdout file and the stderr file. A section holds the last 100 lines of its output file. A map node composes its handoff from one block per branch. The first line of a block is `<first node>: <outcome>`, or `<first node>: FAILURE` for a branch that a failure ended. The handoff that the last node run of the branch passes on follows, or the failure message. The block is its first line alone when that node run passes on no handoff, or when the branch only forwarded the handoff that the map node received. A gate node shows it to the human. A node with a slot also keeps the text of its passed handoff there. A command node receives the handoff in the file `WORKGRAPH_HANDOFF` names.
_Avoid_: Payload, message, artifact

**Store**:
The named values a run keeps in its state across node runs and resumes. A node with a slot, an agent node or a command node, writes the text of the handoff that its node run passes on there: the handoff that the node run built, or the handoff that it received for a command node run with `handoff = "forward"`. The slot stays unchanged when the node run passes no handoff, after a failure, and when the chosen target is a steer node. A resume that gives the outcome of a node with a slot writes the handoff of that outcome there, unless it gives no handoff or the chosen target is a steer node. A node that reads a slot receives its value on entry: an agent node in its prompt, a command node in a file. When a node of another branch of the same map node writes the slot, a fanned-out node receives the value that the slot held at the start of the fan-out.

**Slot**:
One named value of the store. Several nodes may write it, except nodes in different branches of one map node.

**Transition**:
The routing from an outcome of a node run to a target node, `END`, or `CONTINUE`. A transition is a target or a list of transition entries. The transitions of a node are total: every outcome has one. The only node of a branch may declare no transitions, and each of its outcomes then ends the branch. No transition enters or leaves a branch. A reached budget can route the run through a budget transition before it enters the target.
_Avoid_: Edge (in prose; fine in graph rendering), route

**Budget transition**:
The routing that a workflow declares for a budget: a target string or a list of transition entries in `[budget.transitions]` or in `[nodes.<node>.budget.transitions]`. Its target is a node or `END`. The run takes it when the budget is reached at the end of a node run, or when the hard limit kills a node run. A resume that gives the outcome of a node whose visit budget is reached takes it too. The transitions of its target may name `CONTINUE`, the node that the run was about to enter or the killed node. The budget transition of a fanned-out node targets `END` or a node of the same branch. When a budget stops a fan-out, `CONTINUE` names the map node.
_Avoid_: Limit transition, budget route

**Transition entry**:
One table of a transition list: a target, a condition on each but the last one, and optional changes of variables, limits, visit counts, and visit budgets. workgraph takes the first transition entry whose condition holds, else the last one, and applies its changes.
_Avoid_: Branch, case, rule

**Condition**:
The test that selects a transition entry or an outcome entry of a map node. In a transition entry, it is the `when` text: one comparison, or several comparisons joined by `and`. A comparison compares a visit count, the spent time, or the spent cost with a literal, a limit name, a visit budget, or a variable. In an outcome entry, it is `any` or `all` with one outcome name or a list of names. `any` holds when at least one branch gave one of the names, and `all` holds when every branch did. The name `FAILURE` stands for a branch that a failure ended.
_Avoid_: Guard, predicate, expression

**Reserved name**:
`END`, `CONTINUE`, and `FAILURE`. A reserved name cannot name a node or an outcome. A transition target of `END` marks workflow completion, or the end of the branch in a branch. `FAILURE` is valid only in the condition of an outcome entry. A transition target of `CONTINUE` names the node that a budget transition routed the run away from, and only the target of a budget transition may name it.

**Visit count**:
The number of node runs of a node that ended since the start of the run. A node run that ends without an outcome or that is cut counts no visit. A gate counts one visit for each decision, and a steer node counts one visit for each resume. A resume that gives the outcome of a node counts one visit of that node. A transition entry and a resume can change a visit count.
_Avoid_: Entry count

**Budget**:
A bound that the run state holds: the soft limit, the hard limit, the cost limit, or the visit budget of a node. A budget is reached when its amount is at or past its current value. The amount is the spent time for a time limit, the spent cost for the cost limit, and the visit count of the node for a visit budget.
_Avoid_: Quota

**Visit budget**:
The budget of a node on its visit count: `visits` of `[nodes.<node>.budget]`. workgraph checks it at the end of a node run of the node, and when a resume gives the outcome of the node. A reached visit budget takes its budget transition, else gives the budget stop.
_Avoid_: Max visits, iteration cap

**Variable**:
A named number that the `[variables]` table of a workflow file declares. The run state holds its current value, which a transition entry and a resume change.
_Avoid_: Parameter, constant

**Time budget**:
The wall-clock bound a workflow declares for a run: a soft limit, a hard limit, or both, measured against spent time.
_Avoid_: Timeout, deadline, time limit

**Soft limit**:
The spent time at which a run takes a budget transition, else gets the budget stop, at the end of a node run: the current value of `budget.time_soft` in the run state. Every node run in progress finishes.
_Avoid_: Warning threshold, grace limit

**Hard limit**:
The spent time at which workgraph kills every node run in progress: the current value of `budget.time_hard` in the run state. The killed node run counts no visit, and the kill takes the budget transition of the hard limit, else gives the budget stop. A kill in a branch ends the map node run without an outcome. The hard limit kills no spawn of the node run of the target of a budget transition.
_Avoid_: Timeout, kill limit

**Spent time**:
The sum of the wall-clock durations of a run's node runs, carried across resumes. A map node run counts once, as its own wall-clock duration, and its fanned-out node runs add nothing. Time while the run is stopped does not count.
_Avoid_: Elapsed time, runtime, duration

**Cost budget**:
The USD bound a workflow declares for a run, measured against spent cost. A run takes a budget transition, else gets the budget stop, at the end of a node run that leaves the spent cost at or past its cost limit; every node run in progress finishes.
_Avoid_: Usage budget, money budget, spend limit

**Cost limit**:
The spent cost at which a run takes a budget transition, else gets the budget stop, at the end of a node run: the current value of `budget.cost` in the run state.
_Avoid_: Cap, ceiling, spend limit

**Spent cost**:
The sum of the USD costs the harness reports for a run's agent node runs, carried across resumes. A command node adds nothing.
_Avoid_: Usage, spend, burn

**Budget stop**:
Stopping a run because it reached a budget and no budget transition applies, or because it reached a budget at the end of the node run of the target of a budget transition, or when a resume gave the outcome of that target. workgraph checks the budgets at the end of a node run and at a hard limit kill, and it checks the visit budget of a node also when a resume gives the outcome of that node. When a reached budget keeps a branch from starting its next node, the run gets the budget stop at the map node once the other branches have stopped, unless a budget transition applies.
_Avoid_: Timeout, abort

**Test interface**:
The boundary a test drives, either the CLI boundary or a public module function.

**Unit test**:
A test that drives a public module function with controlled inputs.

**Functional test**:
A test that drives the CLI boundary with real files, processes, and deterministic fake agents.

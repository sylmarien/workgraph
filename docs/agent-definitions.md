# Agent definitions

An agent node references an agent definition by name: a file in the Claude
Code subagent format at `.workgraph/agents/<name>.md` in the target level, the
invocation level, or the home level, in that order. Every harness reads
the same format. The file carries no workflow contract.

```markdown
---
name: implement
description: Implements a GitHub issue in the current repository.
---
The run input names a GitHub issue. Read it, implement it, write tests.
```

- The body is the agent's prompt. Claude receives it as the subagent prompt
  through `--agents`; Codex receives it as `developer_instructions`; Pi
  receives it as `--system-prompt`; Copilot receives it as the body of an
  agent file that `--agent` loads from the directory
  `.workgraph/run-state/<node run>.agent/` of the run state directory; Amp
  receives it in the argument `--execute=<message>` of a fresh spawn, where
  `<message>` is
  the body, a blank line, then the outcome instruction; Antigravity receives it
  in the rule file `.agents/rules/agent.md` of the agent directory, which
  `--add-dir` names. The run input, plus any handoff,
  arrives on stdin as the user message of a fresh session; a resumed session
  receives the handoff alone on stdin. The instruction block, when the run
  holds an instruction, arrives on stdin as the last part of the user message
  of a fresh and a resumed session. An outcome request receives only its fixed
  message on stdin (see
  [Agent sessions](workflow-files.md#agent-sessions)). Amp builds one user
  message from the prompt on stdin, then `<message>`.
- A Claude agent receives the agent name as its description when the agent
  definition has no `description` or an empty one.
- Every agent definition of this repository carries the section
  `## The instruction`. It tells the agent to follow the instruction over the
  rest of its prompt, including the directions of the agent definition.
- workgraph ignores the frontmatter `tools` on every harness and writes no
  message about it. The
  [argument lists](workflow-files.md#harness-tables-and-argument-lists) of the
  workflow set the tools of an agent node.
- workgraph passes no tool argument and no permission argument to Claude. The
  workflow passes `--allowedTools` in its argument lists, with the tool names
  as the next item. The recommended argument `--permission-mode dontAsk` makes
  Claude deny a tool that its permission settings do not pre-approve. Without
  `--allowedTools`, the permission settings of Claude apply.
- A Claude agent node runs with background work on. The recommended arguments
  `--disallowedTools ScheduleWakeup` and `--settings` with
  `{"env": {"CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS": "1800000"}}` go in the
  argument lists of the workflow, in the list of a fresh spawn and in the list
  of a resumed spawn.
  - Claude Code runs an `Agent` call in the background unless the model passes
    `run_in_background` false. It runs a `Bash` call in the background when the
    call passes `run_in_background` true.
  - A Claude agent can call the Monitor tool. With
    `--disallowedTools ScheduleWakeup`, it cannot call `ScheduleWakeup`. A
    pending wakeup keeps a `claude -p` spawn running past the background wait
    limit.
  - With the `--settings` value, the background wait limit is 1800 s. Claude
    Code stops the background agents and the Monitor watches that still run
    1800 s after the last turn of the main agent. The count starts over at each
    turn.
  - Claude Code makes the model report an outcome at the end of each turn. It
    writes the last `result` event after the background work ends, and
    workgraph reads the outcome from that event.
  - A Claude spawn in which Claude Code stopped a background agent after the
    last turn of the main agent reports no outcome, so the node run makes an
    [outcome request](workflow-files.md#agent-sessions).
- Background work of a Claude agent node has these limits:
  - Every event of a Monitor watch starts a turn of the main agent. A watch
    that keeps printing holds the spawn open until the watch times out.
  - A background command of the main Claude agent gets 10 minutes, or the
    `timeout` that the model passes. No variable shortens it.
  - An agent that acts before the notice of a sub-agent arrives acts on the
    state before that sub-agent ended.
- workgraph passes no sandbox argument, no writable roots override, no web
  search override, and no `--trust` to Codex. The
  [argument lists](workflow-files.md#harness-tables-and-argument-lists) of the
  workflow set the Codex sandbox, the writable roots, the web search, and
  `--trust`. The recommended arguments of Codex are in
  [The argv of a spawn](workflow-files.md#the-argv-of-a-spawn). Without a
  sandbox argument, the sandbox settings of Codex apply. Without a web search
  override, Codex applies its own web search configuration.
- A Codex agent node loads the project `.codex/config.toml` and its MCP
  servers only in a trusted target directory. A workflow that lists `--trust`
  in `arguments` and sets no `resume_arguments` passes it on a fresh and on a
  resumed spawn. `--trust` saves trust for the repository root of the target
  directory in `~/.codex/config.toml`, and the entry persists after the run.
  Trust allows the project MCP commands outside the Codex sandbox.
- The recommended `writable_roots` override of a Codex agent node names the
  [path placeholders](workflow-files.md#path-placeholders):
  `-c sandbox_workspace_write.writable_roots=["{run_git_directory}", "{working_tree_git_directory}"]`.
  The run git directory is the common git directory of the repository,
  `<repository>/.git`, also for a linked worktree. In a linked worktree, the
  working tree git directory is `<repository>/.git/worktrees/<name>`, and it
  makes `git add` and `git commit` work there. A Codex agent node under
  `workspace-write` whose override names the run git directory can write the
  run git directory, its hooks and its `config` included.
- workgraph passes no connection retry override to Codex. Without one, Codex
  retries a dropped connection to the model without a limit, and the spawn
  does not exit while the network stays down. The recommended override
  `-c features.unbounded_connection_retries=false` in `arguments` bounds the
  retries of a fresh and of a resumed spawn when the workflow sets no
  `resume_arguments`. A connection drop longer than about 30 s then fails the
  Codex node run with `agent exited with code 1`. A shorter connection drop
  does not fail the node run.
- Copilot ignores the frontmatter `tools`, because workgraph writes the agent
  file without a `tools` key. workgraph passes no `--allow-tool` and no
  `--available-tools`. The workflow sets the tools of a Copilot node run with
  `--allow-tool` and `--available-tools` in its
  [argument lists](workflow-files.md#harness-tables-and-argument-lists). The
  values use Copilot's tool names and rule syntax, such as `bash`, `view`, or
  `shell(git:*)`. The same section states which tool calls a Copilot agent
  node runs without `--allow-tool`.
- Every Copilot spawn receives `COPILOT_TASK_WAIT_TIMEOUT_SECONDS=1800`, the
  background wait limit. Copilot counts the limit as idle waiting after the
  last turn of the main agent, and the count starts over at each turn. On the
  host, the value replaces a value of the environment of workgraph.
  - A Copilot spawn in which Copilot stopped a background agent at the
    background wait limit reports no outcome, so the node run makes an
    [outcome request](workflow-files.md#agent-sessions).
  - A Copilot agent that leaves an async command running ends its node run at
    the background wait limit with its outcome.
- Copilot loads the repository hooks (`.github/hooks`) and the workspace MCP
  servers (`.mcp.json`, `.github/mcp.json`) only in a trusted folder.
  workgraph passes no trust flag to Copilot. In a folder without the trust,
  the node run works and skips the hooks and the servers. Copilot writes a
  warning to stderr, and workgraph keeps it in the file
  `<node run>.stderr` of the run record. The user saves the trust once:
  1. The user starts `copilot` in a terminal in the main working tree of the
     repository, with the Copilot home that the runs use.
     [Copilot login](sandboxing.md#copilot-login) states the command under
     sandboxing `"podman"`.
  2. At the prompt `Confirm folder trust`, the user chooses
     `Yes, and remember this folder for future sessions`.
  3. Copilot adds the folder to `trustedFolders` in `config.json` of that
     home.
  4. The entry of `trustedFolders` covers the subfolders and the linked
     worktrees of the repository.
  5. The same choice in a linked worktree saves the folder of the main
     working tree.
- Pi ignores the frontmatter `tools` and `description`. workgraph passes no
  `--tools` and no `--no-tools`. The workflow sets the tools of a Pi node run
  with `--tools` or `--no-tools` in its
  [argument lists](workflow-files.md#harness-tables-and-argument-lists). A Pi
  node run without them runs with the default tools of Pi. Pi tools run with
  the caller's permissions. Isolation is a container or a Pi extension that
  the user installs.
- Amp ignores the frontmatter `tools` and `description`. workgraph passes no
  `--no-ide` to Amp. The recommended argument `--no-ide` goes in the
  [argument lists](workflow-files.md#harness-tables-and-argument-lists) of the
  workflow, in the list of a fresh spawn and in the list of a resumed spawn.
- workgraph sets no constraint on the tools of an Amp node run, and Amp runs
  tools without asking. Amp's permission rules are deprecated and Amp removes
  them on November 29, 2026, so workgraph does not depend on them.
  Sandboxing `"podman"` is the only containment of an Amp node run.
- `agy` reads at most 24,000 bytes of the Antigravity rule file, which holds
  the front matter `trigger: always_on` and the body. A node run and a take-over
  with a larger file fail with
  `agent '<agent>': the rule file has <size> bytes, and agy reads at most 24000`.
- Antigravity has these limits:
  - The cost is an estimate from list prices, without the tokens of sub-agents.
  - `agy` has no background wait limit. A background command that never ends
    keeps the node run open until the hard limit.
  - The transcript shows the call of a sub-agent and none of its messages.
- The `model` and `effort` of an agent node always apply; frontmatter never
  overrides them. They map to Claude's `--model` and `--effort`, to
  Codex's `--model` and `--effort`, to Pi's `--model` and `--thinking`, to
  Copilot's `--model` and `--reasoning-effort`, to Amp's `--mode` and
  `--effort`, and to Antigravity's `--model` and `--effort`. A fresh Amp spawn
  passes `--effort` only when `model` is a `provider/name` model; under any other mode, the mode decides
  the effort. A resumed Amp spawn passes neither flag, because the agent
  session keeps its model and effort. Amp accepts a model only when the active
  model provider connection maps it. workgraph checks neither `model`,
  `effort`, nor an item of an argument list at load. Pi warns on stderr and
  continues on an invalid thinking level or an unknown model id under a known
  provider. Pi runs with no tools on an unknown tool name in `--tools`. Pi exits 1 on an
  unknown provider.
- workgraph requires the agent to report an outcome from the node's
  `outcomes` via an injected JSON schema. The schema goes to Claude as
  `--json-schema`, to Codex as `--output-schema` with the run state directory
  file `.workgraph/run-state/<node run>.schema.json`, to Pi in the instruction
  of `--append-system-prompt`, to Copilot in the agent file body, to Amp in
  the `--execute` message, and to Antigravity as `--json-schema` with the schema
  file; the final Codex agent message, the final Pi assistant message, the
  final Copilot assistant message, the `result` line of Amp, and the
  `structured_output` of the last `result` event of Antigravity carry the JSON.
  A malformed outcome report counts as no outcome
  and never routes the run (see
  [Agent sessions](workflow-files.md#agent-sessions)).

## The /workflow skill

The plugin ships this skill as `skills/workflow/SKILL.md`. The skill starts
runs and reports their stops in a Claude Code session. Without the plugin,
copy that file to `~/.claude/skills/workflow/SKILL.md`.

The plugin also ships `skills/workflow-orca/SKILL.md`. The skill takes the
arguments of `/workflow` and opens one viewer that runs
`workgraph show-journal --graph --follow --until-end`. The skill reads
`ORCA_STRUCTURED_SESSION` and `ORCA_TERMINAL_HANDLE`, and an empty variable
counts as unset. With `ORCA_STRUCTURED_SESSION` set, the session is an Orca
chat. The skill then runs `orca terminal create` in the run directory, and
Orca opens the viewer in a new terminal tab of the workspace that contains
the run directory, or of the chat's workspace. With only
`ORCA_TERMINAL_HANDLE` set, the skill opens the viewer in an Orca split pane
of the session's terminal. With neither set, the skill runs as `/workflow`.

The plugin also ships `skills/workflow-tmux/SKILL.md`. Invoke
`/workflow-tmux <workflow> "<input>"` in Claude Code or `$workflow-tmux` with
the same arguments in Codex. It takes the optional directory argument of
`/workflow` and opens one detached horizontal tmux split running
`workgraph show-journal --graph --follow --until-end`. The pane stays
through parks and resumes and keeps its final frame after END. Outside
tmux, the skill prints a notice and runs as `/workflow`. Viewer failures
get no retry, and resumes open no new pane. Neither skill relays progress
lines to the chat.

The plugin also ships `skills/workflow-view/SKILL.md`. Invoke
`/workflow-view <workflow> "<input>"` in Claude Code or `$workflow-view` with
the same arguments in Codex. It takes the optional directory argument of
`/workflow`. The skill reads `ORCA_STRUCTURED_SESSION`,
`ORCA_TERMINAL_HANDLE`, and `TMUX`, and an empty variable counts as unset.
With `ORCA_STRUCTURED_SESSION` or `ORCA_TERMINAL_HANDLE` set, also inside
tmux, it follows `workflow-orca`. With `TMUX` set and both Orca variables
unset, it follows `workflow-tmux`. With none set, it prints `This session is
not running in Orca or tmux; proceeding without a viewer pane.` and runs as
`/workflow`. The viewer gets no recovery: a failed Orca viewer opens no tmux
pane, and the skill does not retry it. The skill relays no progress lines to
the chat.

The plugin also ships `skills/workflow-wt-orca/SKILL.md`. Invoke
`/workflow-wt-orca <workflow> "<input>"` in Claude Code or `$workflow-wt-orca`
with the same arguments in Codex. The first argument is the workflow name,
and the rest is the run input. The skill takes no directory argument, because
the run executes in the new worktree. The skill reads
`ORCA_STRUCTURED_SESSION` and `ORCA_TERMINAL_HANDLE`. When both are unset or
empty, it prints `This session is not running in Orca; no worktree was
created.` and runs no `orca` command. Otherwise it
runs `orca worktree create --name <name> --agent claude --surface terminal
--prompt <prompt> --json` once. The skill derives the name: it joins the
workflow name and the run input with one space, lowercases the result,
replaces each run of characters other than `a` to `z` and `0` to `9` with one
`-`, removes leading and trailing `-`, cuts the name to 40 characters, and
removes a trailing `-` again. The prompt is `/workflow-orca <workflow>
<run input>`, quoted as one shell argument. On success, the skill prints the
lines `Worktree: <name>`, `Path: <path>`, and `Agent: <handle>`, and it also
prints `The prompt did not reach the agent: <outcome>` when the prompt
outcome is neither `journaled` nor `handed-to-terminal`. On a non-zero exit,
it prints `orca worktree create failed: <error message of orca>` and does
not retry. The skill then ends. The new agent runs `/workflow-orca` and opens
its own viewer pane.

Without the plugin, copy `skills/workflow/SKILL.md`,
`skills/workflow-orca/SKILL.md`, `skills/workflow-tmux/SKILL.md`,
`skills/workflow-view/SKILL.md`, and `skills/workflow-wt-orca/SKILL.md` to
`~/.claude/skills/<skill>/SKILL.md`. The `workflow-orca` and `workflow-tmux`
skills read `../workflow/SKILL.md` for launch, stop, and question handling.
The `workflow-view` skill reads the other three by relative path. The new
agent of `workflow-wt-orca` needs the `workflow-orca` and `workflow` skills.

There are no per-workflow skills; for a `/wg` shorthand, write a personal
one-line skill that invokes `/workflow` with the workflow name filled in.

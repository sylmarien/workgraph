# Agent definitions

An agent node references an agent definition by name: a file in the Claude
Code subagent format at `.workgraph/agents/<name>.md` in the invocation
directory or the home directory, or a `<name>.md` bundled in the package, in
that order. The bundled agents carry the `wg_` prefix. Both harnesses read
the same format. The file carries no workflow contract.

```markdown
---
name: implement
description: Implements a GitHub issue in the current repository.
tools: Bash, Read, Edit, Write, Glob, Grep
---
The run input names a GitHub issue. Read it, implement it, write tests.
```

- The body is the agent's prompt. Claude receives it as the subagent prompt
  through `--agents`; Codex receives it as `developer_instructions`. The run
  input, plus any handoff, arrives as the user message of a fresh session; a
  resumed session receives the handoff alone (see
  [Agent sessions](workflow-files.md#agent-sessions)).
- `tools` becomes Claude's `--allowedTools` and overrides the workflow's
  `allowed_tools`. Without either setting, workgraph passes no
  `--allowedTools`. Claude agents run with `--permission-mode dontAsk`;
  Claude denies tools its permission settings do not pre-approve.
- Codex takes its restrictions from the workflow's `sandbox` and
  `web_search` harness settings. Without `sandbox`, workgraph passes
  `--sandbox workspace-write`. Without `web_search`, Codex applies its
  own web search configuration.
- The workflow's `model` and `effort` always apply; frontmatter never
  overrides them. They map to Claude's `--model` and `--effort`, and to
  Codex's `--model` and `model_reasoning_effort`.
- workgraph requires the agent to report an outcome from the node's
  `outcomes` via an injected JSON schema. The schema goes to Claude as
  `--json-schema` and to Codex as `--output-schema`; the final Codex agent
  message carries the JSON. A malformed outcome report is a failure, not a
  misroute.

## The /workflow skill

The plugin ships this skill as `skills/workflow/SKILL.md`. The skill starts
runs and reports their stops in a Claude Code session. Without the plugin,
copy that file to `~/.claude/skills/workflow/SKILL.md`.

The plugin also ships `skills/workflow-orca/SKILL.md`. The skill takes the
arguments of `/workflow` and opens one Orca split pane that runs
`workgraph show-journal --graph --follow --until-end`. Outside an Orca
terminal, the skill runs as `/workflow`. Without the plugin, copy
`skills/workflow/SKILL.md` to `~/.claude/skills/workflow/SKILL.md` and
`skills/workflow-orca/SKILL.md` to `~/.claude/skills/workflow-orca/SKILL.md`.
The second file reads the first by the path `../workflow/SKILL.md`.

The plugin also ships `skills/workflow-tmux/SKILL.md`. Invoke
`/workflow-tmux <workflow> "<input>"` in Claude Code or `$workflow-tmux` with
the same arguments in Codex. It takes the optional directory argument of
`/workflow` and opens one detached horizontal tmux split running
`workgraph show-journal --graph --follow --until-end`. The pane stays
through parks and resumes and keeps its final frame after END. Outside
tmux, the skill prints a notice and runs as `/workflow`. Viewer failures
get no retry, and resumes open no new pane. Neither skill relays progress
lines to the chat.

Without the plugin, copy `skills/workflow-tmux/SKILL.md` to
`~/.claude/skills/workflow-tmux/SKILL.md` alongside the `workflow` skill.
It reads `../workflow/SKILL.md` for launch, stop, and question handling.

There are no per-workflow skills; for a `/wg` shorthand, write a personal
one-line skill that invokes `/workflow` with the workflow name filled in.

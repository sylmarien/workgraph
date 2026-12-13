---
name: workflow-view
description: >
  Start a workgraph run, report its stops, and follow the run in one Orca or
  tmux split pane, or in one Orca terminal tab from an Orca chat. Use when the user invokes /workflow-view in Claude Code or
  $workflow-view in Codex with a workflow name, an optional directory, and
  run input.
---
The arguments are the arguments of the `workflow` skill.

Before the launch, read `ORCA_STRUCTURED_SESSION`, `ORCA_TERMINAL_HANDLE`,
and `TMUX`. An empty variable counts as unset. Take the first case that holds. Every path is relative to
the directory of this skill.

1. `ORCA_STRUCTURED_SESSION` or `ORCA_TERMINAL_HANDLE` is set, also when
   `TMUX` is set: read `../workflow-orca/SKILL.md` and follow it. Run no
   `tmux` command.
2. `TMUX` is set: read `../workflow-tmux/SKILL.md` and follow it. Run no
   `orca` command.
3. Neither is set: print
   `This session is not running in Orca or tmux; proceeding without a viewer pane.`
   Then read `../workflow/SKILL.md` and follow it unchanged. Run no `orca`
   or `tmux` command.

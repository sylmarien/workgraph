---
name: workflow-wt-orca
description: >
  Create an Orca worktree and start a Claude Code agent in it that runs
  /workflow-orca. Use when the user invokes /workflow-wt-orca in Claude Code
  or $workflow-wt-orca in Codex with a workflow name and run input.
---
The first argument is the workflow name. Everything remaining is the run
input, taken verbatim. The skill takes no directory argument, because the run
executes in the new worktree. `$workflow-wt-orca` in Codex behaves the same
and also starts a `claude` agent.

1. Read `ORCA_STRUCTURED_SESSION` and `ORCA_TERMINAL_HANDLE`. An empty
   variable counts as unset. When both are unset, print
   `This session is not running in Orca; no worktree was created.` and stop.
   Run no `orca` command.
2. Derive the worktree name:
   - Join the workflow name and the run input with one space and lowercase
     the result.
   - Replace each run of characters other than `a` to `z` and `0` to `9`
     with one `-`.
   - Remove leading and trailing `-`.
   - Cut the name to 40 characters and remove a trailing `-` again.

   The input `wg #999` gives `wg-999`.
3. Run this one command:

   ```sh
   orca worktree create --name <name> --agent claude --surface terminal --prompt <prompt> --json
   ```

   `<prompt>` is `/workflow-orca <workflow> <run input>`, written as one
   single-quoted shell argument in which each `'` of the text becomes `'\''`.
   This quoting keeps `#`, `$`, quotes, and spaces of the run input
   unchanged. The input `wg Fix it's $HOME bug` gives the argument
   `'/workflow-orca wg Fix it'\''s $HOME bug'`.
4. When the command exits non-zero, print
   `orca worktree create failed: <error message of orca>` and stop. Do not
   retry, and do not pass `--retry-launch`.
5. When the command succeeds, print three lines:

   ```text
   Worktree: <result.worktree.displayName>
   Path: <result.worktree.path>
   Agent: <result.launch.outcome.handle>
   ```

   When `result.launch.prompt.outcome` is neither `journaled` nor
   `handed-to-terminal`, also print
   `The prompt did not reach the agent: <result.launch.prompt.outcome>`.

After step 5, run no further command. Do not read, wait for, or send input to
the new agent's terminal, and do not follow the run. The new agent runs
`/workflow-orca`, which opens its viewer pane next to the new agent's
terminal.

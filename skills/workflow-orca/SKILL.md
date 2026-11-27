---
name: workflow-orca
description: >
  Start a workgraph run, report its stops, and follow the run in one Orca
  split pane. Use when the user invokes /workflow-orca in Claude Code or
  $workflow-orca in Codex with a workflow name, an optional directory, and
  run input.
---
Read `../workflow/SKILL.md`, relative to the directory of this skill, and
follow it with the additions below. The arguments are the arguments of that
skill.

The run directory is the directory argument, or the session's working
directory without one. Use its absolute path.

1. Before the launch step of the `workflow` skill, read
   `ORCA_TERMINAL_HANDLE`. When the variable is unset or empty, print
   `This session is not running in Orca; proceeding without a viewer pane.`
   Then follow the `workflow` skill unchanged. Run no `orca` command.
2. When the variable is set, read the launch time with
   `date -u +%Y-%m-%dT%H:%M:%S+00:00` right before the launch.
3. Launch the run and print the follow line as the `workflow` skill states.
4. Wait until one of two conditions holds:
   - `<run directory>/.workgraph/run-state/state.json` holds `run_record`,
     and the first line of `<run_record>/journal.jsonl`, read with
     `head -n 1`, is a `run` event whose `time` is not earlier than the launch
     time. Both values have the same format, so compare them as strings.
   - The background command has stopped.
5. When the background command has stopped with exit code 1, open no pane.
   In every other case, open the pane with this one command:

   ```sh
   orca terminal split --terminal "$ORCA_TERMINAL_HANDLE" --direction vertical --command "workgraph --directory '<absolute run directory>' show-journal --graph --follow --until-end"
   ```

   The viewer command always carries `--directory`, because the pane's
   shell starts in a directory Orca chooses. The viewer command has no
   trailing `exit`, so the pane keeps the final frame after the follow ends.
6. When `orca terminal split` exits non-zero, print
   `The viewer pane did not open: <error line of orca>` and continue
   without a viewer pane.

A `workgraph run --discard` is a new run. It repeats steps 2 to 6: a new
launch time, the journal wait, and one pane. A `resume` chosen after the
stopped-run refusal opens no pane, as for every resume.

Run `orca terminal split` at most once per run. Do not retry it, do not
open a second pane, and do not read or close the pane. A resume opens no
pane, because the pane of the run follows through the resume.

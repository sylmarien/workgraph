---
name: workflow-orca
description: >
  Start a workgraph run, report its stops, and follow the run in one Orca
  split pane, or in one Orca terminal tab from an Orca chat. Use when the
  user invokes /workflow-orca in Claude Code or $workflow-orca in Codex with
  a workflow name, an optional directory, and run input.
---
Read `../workflow/SKILL.md`, relative to the directory of this skill, and
follow it with the additions below. The arguments are the arguments of that
skill.

The run directory is the directory argument, or the session's working
directory without one. Use its absolute path.

1. Before the launch step of the `workflow` skill, read
   `ORCA_STRUCTURED_SESSION` and `ORCA_TERMINAL_HANDLE`. An empty variable
   counts as unset. Take the first case that holds:
   - `ORCA_STRUCTURED_SESSION` is set: the session is an Orca chat, and the
     viewer opens in a new terminal tab. An Orca chat can also set
     `ORCA_TERMINAL_HANDLE`, to a handle that names no terminal.
   - `ORCA_TERMINAL_HANDLE` is set: the session runs in an Orca terminal,
     and the viewer opens in a split pane of that terminal.
   - Neither is set: print
     `This session is not running in Orca; proceeding without a viewer pane.`
     Then follow the `workflow` skill unchanged. Run no `orca` command.
2. In an Orca chat or an Orca terminal, read the launch time with
   `date -u +%Y-%m-%dT%H:%M:%S+00:00` right before the launch.
3. Launch the run and print the follow line as the `workflow` skill states.
4. Wait until one of two conditions holds:
   - `<run directory>/.workgraph/run-state/state.json` holds `run_record`,
     and the first line of `<run_record>/journal.jsonl`, read with
     `head -n 1`, is a `run` event whose `time` is not earlier than the launch
     time. Both values have the same format, so compare them as strings.
   - The background command has stopped.
5. When the background command has stopped with exit code 1, open no viewer.
   In every other case, open the viewer with one command. In an Orca
   terminal, run:

   ```sh
   orca terminal split --terminal "$ORCA_TERMINAL_HANDLE" --direction vertical --command "workgraph --directory '<absolute run directory>' show-journal --graph --follow --until-end"
   ```

   In an Orca chat, run:

   ```sh
   (cd '<absolute run directory>' && orca terminal create --title graph --command "workgraph --directory '<absolute run directory>' show-journal --graph --follow --until-end")
   ```

   Orca opens the tab in the workspace that contains the working directory
   of `orca`, so the subshell runs it in the run directory. When no Orca
   workspace contains the run directory, Orca opens the tab in the
   workspace of the chat.

   The viewer command always carries `--directory`, because the shell of
   the pane or tab starts in a directory Orca chooses. The viewer command
   has no trailing `exit`, so the pane or tab keeps the final frame after
   the follow ends.
6. When the `orca` command exits non-zero, print
   `The viewer pane did not open: <error line of orca>` and continue
   without a viewer.

A `workgraph run --discard` is a new run. It repeats steps 2 to 6: a new
launch time, the journal wait, and one viewer. A `resume` chosen after the
stopped-run refusal opens no viewer, as for every resume.

Run the `orca` command of step 5 at most once per run. Do not retry it, do
not open a second pane or tab, and do not read or close the viewer. A resume
opens no viewer, because the viewer of the run follows through the resume.

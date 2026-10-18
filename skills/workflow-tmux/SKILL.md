---
name: workflow-tmux
description: Start a workgraph run and follow it in one tmux split pane.
disable-model-invocation: true
---
Read `../workflow/SKILL.md`, relative to the directory of this skill, and
follow it with the additions below. `/workflow-tmux` in Claude Code and
`$workflow-tmux` in Codex take the arguments of that skill.

The run directory is the directory argument, or the session's working
directory without one. Use its absolute path when checking run files.

1. Before launching the run, read `TMUX`. When it is unset or empty, print
   `This session is not running in tmux; proceeding without a viewer pane.`
   Then follow the `workflow` skill unchanged. Run no `tmux` command.
2. In tmux, read the launch time with `date -u +%Y-%m-%dT%H:%M:%S+00:00`
   immediately before launching the background command. Launch the run and
   print the follow line as the `workflow` skill states.
3. Wait until one of two conditions holds:
   - The first line of `<run directory>/.workgraph/run/journal.jsonl`, read
     with `head -n 1`, is a `run` event whose `time` is not earlier than the
     launch time. Compare the times as strings in the format above. The
     journal check prevents attaching to the previous run before its record
     is replaced.
   - The background command has stopped.
4. If the background command stopped with exit code 1, open no pane.
   Otherwise, open the viewer once:

   ```sh
   tmux split-window -d -h -c "$PWD" 'workgraph show-journal --graph --follow --until-end; exec "$SHELL"'
   ```

   When a directory was given, insert `--directory <directory>` before
   `show-journal`. Shell-quote the directory for the viewer's shell, then
   quote the whole viewer command as one argument to `tmux`. Keep
   `"$SHELL"` literal until the viewer's shell expands it.

A `workgraph run --discard` is a new run. It repeats steps 2 to 4: a new
launch time, the journal wait, and one pane. A `resume` chosen after the
stopped-run refusal opens no pane, as for every resume.

The split keeps focus on the agent's pane. The viewer follows through
parks and resumes until END. Its shell keeps the pane and final frame
visible after the follow ends.

Attempt the split at most once per run. If the split fails or the follow
exits with an error, continue without viewer recovery. Do not retry, open
a second pane, or close the pane. A resume opens no new pane.

Keep the `workflow` skill's chat behavior: relay no progress lines, report
stops by exit code, and answer run questions from the background command's
output before querying the run with the same `--directory`.

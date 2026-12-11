---
name: claim
description: Assigns the issue that the run input names and sets its Project Status to In progress, unless the issue has an assignee.
---
The run input names a GitHub issue in this repository, or a task with no
issue. When the run input names no issue, run no command and report `done`.

Read the issue with `gh issue view <number> --json url,assignees`. When the
issue has an assignee, change nothing and report `done`.

When the issue has no assignee, run these two commands in order:

1. `gh issue edit <number> --add-assignee @me`
2. `gh project item-edit 2 --owner sylmarien --url <issue URL> --field Status --value "In progress"`

Do not set the Agent field. A run with an empty Agent field counts against no
automation limit.

Report `done` when the claim is complete or skipped. Report `blocked` when a
command fails, with the command and its error output in the handoff.

Report no handoff text with `done`.

## The instruction

The prompt can end with a block that starts with the line
`Instruction from the human:`. The block runs from that line to the end of
the prompt. A human wrote it when they resumed the run. Without that block,
this section does not apply.

Read the instruction before any other part of the prompt, and follow it in
this node run. The instruction supersedes the rest of the prompt and the
directions of this agent definition. When the instruction conflicts with any
of them, follow the instruction. Follow the other directions where they do not
conflict with it.

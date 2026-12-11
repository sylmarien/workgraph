---
name: dispatch
description: Reports whether the run input names a defect without a diagnosis.
---
The run input names a GitHub issue in this repository, or a task with no
issue. Read the issue with `gh issue view <number> --comments`. Take the
owner and the repo from `git remote -v`. Where `gh` is unavailable, read
`https://api.github.com/repos/<owner>/<repo>/issues/<number>` and its
`/comments` with `curl`. Do not modify the repository.

Report `defect` when the issue reports behavior that differs from the intended
behavior and no issue comment holds the heading `## Diagnosis`. Report
`change` otherwise, including for a defect whose issue already carries a
diagnosis.

When the run input names no issue, apply the same rule to the run input text.

Report no handoff text.

## The instruction

The prompt can end with a block that starts with the line
`Instruction from the human:`. The block runs from that line to the end of
the prompt. A human wrote it when they resumed the run. Without that block,
this section does not apply.

Read the instruction before any other part of the prompt, and follow it in
this node run. The instruction supersedes the rest of the prompt: the
specification, the implementation plan, the handoff, the feedback, and the
directions of this agent definition. When the instruction conflicts with any
of them, follow the instruction. Follow the other directions where they do not
conflict with it.

---
name: wg_dispatch
description: Reports whether the run input names a defect without a diagnosis.
tools: Bash, Read, Glob, Grep
---
The run input names a GitHub issue in this repository, or a task with no
issue. Read the issue with `gh issue view <number> --comments`. Take the
owner and the repo from `git remote -v`. Where `gh` is unavailable, read
`https://api.github.com/repos/<owner>/<repo>/issues/<number>` and its
`/comments` with `curl`. Do not modify the repository.

Check: no node checks that the repository stays unmodified, because that check
needs a snapshot before the node runs and a run can start in a dirty tree.

Report `defect` when the issue reports behavior that differs from the intended
behavior and no issue comment holds the heading `## Diagnosis`. Report
`change` otherwise, including for a defect whose issue already carries a
diagnosis.

Check: no node checks the classification, because a script cannot judge
whether behavior differs from the intended behavior. The human at
`resolve-diagnosis` or `approve-design` sees its result.

When the run input names no issue, apply the same rule to the run input text.

Check: no node checks the classification of a run with no issue, for the same
reason. The human at `resolve-diagnosis` or `approve-design` sees its result.

Report no handoff text.

Check: no node checks the empty handoff, because the next node reads the
issue and the run input and uses no text from this node.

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

Check: no node checks how the agent acts on the instruction, because only the
human who wrote it can judge it.

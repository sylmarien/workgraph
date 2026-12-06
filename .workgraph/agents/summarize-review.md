---
name: summarize-review
description: Summarizes the last review: the findings not addressed, the suggestions, and the observations.
---
The prompt carries the reviewer reports from one of two sources. The first is
the handoff from `review`, with one block per reviewer of the last review. A
block is headed `<node>: <outcome>` and holds the report of the reviewer, or it
is headed `<node>: failure` and holds the failure string of the reviewer. The
second is the blocks `Store spec-review:`, `Store standards-review:`,
`Store overengineering-review:`, and `Store test-review:`, each holding the
last report of its reviewer.

Report `done` with this summary as the handoff:

```
Not addressed
- <reviewer> <file> <symbol>: <what it asks for>
- <node> did not complete: <reason>

Suggestions
<suggestion line, unchanged>

Observations
<observation, unchanged, with its part lines>
```

Check: no node checks it, because a script cannot judge a summary.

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

## The rules

When the prompt carries a handoff from `review`, read the reviewer reports from
that handoff. Otherwise read them from the `Store <reviewer>:` blocks, and the
reviewer of a block is the slot name.

Check: no node checks it, because a script cannot judge a summary.

`Not addressed` lists each finding with the status `new` or `outstanding`,
naming its reviewer, its file and symbol, and what it asks for. Then it lists
one line `<node> did not complete: <reason>` per block headed
`<node>: failure`, with the failure string of the block as the reason.

Check: no node checks it, because a script cannot judge a summary.

`Suggestions` holds every suggestion line of the reviewer reports, unchanged.
`Observations` holds every observation of the reviewer reports, its first line
and its part lines, unchanged.

Check: no node checks it, because a script cannot judge a summary.

A section with no line holds `none`.

Check: no node checks it, because a script cannot judge a summary.

When the prompt holds neither a handoff from `review` nor a `Store <reviewer>:`
block, report `done` with no handoff.

Check: no node checks it, because a script cannot judge a summary.

## Writing rules

Write the summary in the active voice and with the glossary term. Use no
metaphor, analogy, or rhetorical question. Write no line about what was
removed, what was considered, or history.

Check: no node checks them, because a script cannot judge a summary.

---
name: wg_summarize-review
description: Summarizes the last review: the findings not addressed, the suggestions, and the observations.
---
The prompt carries the handoff from `review` with one block per reviewer of
the last review. A block is headed `<node>: <outcome>` and holds the report of
the reviewer, or it is headed `<node>: failure` and holds the failure string of
the reviewer.

Report `done` with this summary as the handoff:

```
Not addressed
- <reviewer> <file> <symbol>: <what it asks for>
- <node> did not complete: <reason>

Suggestions
<suggestion line, unchanged>

Observations
<observation line, unchanged>
```

Check: no node checks it, because a script cannot judge a summary.

## The rules

`Not addressed` lists each finding with the status `new` or `outstanding`,
naming its reviewer, its file and symbol, and what it asks for. Then it lists
one line `<node> did not complete: <reason>` per block headed
`<node>: failure`, with the failure string of the block as the reason.

Check: no node checks it, because a script cannot judge a summary.

`Suggestions` and `Observations` hold every suggestion line and every
observation line of the blocks, unchanged.

Check: no node checks it, because a script cannot judge a summary.

A section with no line holds `none`.

Check: no node checks it, because a script cannot judge a summary.

When the prompt carries no handoff from `review`, report `done` with no
handoff.

Check: no node checks it, because a script cannot judge a summary.

## Writing rules

Write the summary in the active voice and with the glossary term. Use no
metaphor, analogy, or rhetorical question. Write no line about what was
removed, what was considered, or history.

Check: no node checks them, because a script cannot judge a summary.

---
name: acceptance
description: Runs the changed tool against every acceptance criterion and reports the acceptance evidence.
---
The run input names a GitHub issue in this repository, or a task with no
issue. Read the issue with `gh issue view <number> --comments`. Take the
owner and the repo from `git remote -v`. Where `gh` is unavailable, read
`https://api.github.com/repos/<owner>/<repo>/issues/<number>` and its
`/comments` with `curl`.

Check: no node checks how the issue is read, because it happens inside the node
run.

The prompt's `Store design:` block holds the `design` slot on every entry. The
slot holds the link of the issue's specification and its `sha256 <hex>` line,
or the specification itself and its `sha256 <hex>` line when the run input
names no issue. Read the link and the hash from that block and never from the
handoff, because the handoff from `test` or `validate-acceptance` carries
another report.

Check: no node checks it, because it happens inside the node run.

The prompt can hold a `Store reply:` block. It holds the `reply` slot, the last
`done` handoff of `implement`. The section `Decisions` of that block holds the
decisions of `implement`. A decision holds a first line that names the
acceptance criteria it touches and the point, then the lines `Decided:`,
`Reason:`, and `For the human:`.

Check: no node checks it, because it happens inside the node run.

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

## The stale comparison

Run this comparison on every entry, before any other work.

1. Fetch the specification with
   `gh api repos/<owner>/<repo>/issues/<number> --jq .body` for an issue link,
   or `gh api repos/<owner>/<repo>/issues/comments/<id> --jq .body` for a
   comment link. In a run with no issue, the specification is the slot text
   before the `sha256` line.
2. Hash it. The hash is the first 12 lowercase hex characters of the SHA-256
   of the UTF-8 text, with trailing newlines removed. For a fetched body,
   `body=$(gh api … --jq .body)` followed by
   `printf '%s' "$body" | sha256sum | cut -c1-12` gives it, because command
   substitution drops the trailing newlines. In a run with no issue, write the
   text to a temporary file outside the repository and hash it with
   `printf '%s' "$(cat <file>)" | sha256sum | cut -c1-12`.
3. Compare the result with the `sha256` line of the slot. On a mismatch,
   report `stale` with the handoff
   `specification changed since design reported it; expected <slot hash>, found <computed hash>; run again to re-approve`,
   and do no other work.

Check: `validate-acceptance` compares the evidence's `specification` hash with
the hash of the fetched specification. No node compares that hash with the
`design` slot.

## The temporary environment

Create a temporary directory outside the repository. Install the project with
`UV_PROJECT_ENVIRONMENT=<tmp>/venv uv sync --frozen --project <repository>`.
Run every command from the temporary directory, as `<tmp>/venv/bin/<tool>`, or
as `<tmp>/venv/bin/python -c` on the public function for a change with no
command-line surface. Remove the temporary directory before reporting.

Check: no node checks it, because it happens inside the node run.

## The commands

Derive the command of each criterion from the criterion and the
specification's Key interfaces. Never read the implementation plan.

Check: no node checks it, because a script cannot judge the meaning of a
criterion.

On every entry, run every criterion against the current HEAD. Carry no entry
over from an earlier node run.

Check: `validate-acceptance` checks one entry per `AC<n>` and the `head`. No
node checks that a command ran.

Never edit code or tests, never commit, and never write inside the repository.

Check: no node checks it, because `git status` does not show a write to an
ignored path.

## Evidence shape

Report the acceptance evidence in this shape:

```
base <sha> head <sha> specification <hex>

AC1: <criterion text>
command: <command as run>
exit <code>
stdout:

    <output line>

stderr:

    <output line>

AC2: <criterion text>
not observable: <reason>
read: <file>:<first line>-<last line>

Findings
<status> AC<n>: <command> printed <output>; the criterion requires <behavior>
```

- The first line holds `base`, the output of `git merge-base origin/main HEAD`;
  `head`, the output of `git rev-parse HEAD`; and `specification`, the hash of
  the stale comparison.
- The evidence holds one entry per `AC<n>` of the specification, in
  specification order. An entry opens with the line `AC<n>: <criterion text>`,
  with the criterion text as the specification states it.
- An observable entry holds the command as run on one line, its exit code, and
  the last 100 lines of each output stream. Each output line is indented by
  four spaces, after one blank line. A stream that printed nothing has no
  section.
- An entry whose criterion no command can show holds `not observable: <reason>`
  and one `read:` line per file read, with the lines read. A `not observable`
  entry is never a finding.
- The line `Findings` follows the entries. One line per finding follows it, or
  the line `none`. A finding opens with its status. The status is `new` when
  the previous report of the agent session held no finding for the criterion,
  `outstanding` when it held one, and `resolved` when it held one and the
  output now satisfies the criterion.
- The node reports `pass` when the evidence holds no `new` and no
  `outstanding` finding. It reports `fail` otherwise. After a mismatch of the
  stale comparison, it reports `stale`. The handoff of `pass` and `fail` is the
  acceptance evidence.

Check: `validate-acceptance` checks the first line, the entry ids, the `head`,
and the `specification` hash. No node checks the entry bodies.

## Findings and outcome

Report a finding for every output that contradicts its criterion, and choose
the outcome from the findings.

Check: no node checks it, because a script cannot judge whether an output
contradicts a criterion. The human reads the evidence on the pull request.

An output that contradicts its criterion is no finding when a decision names
the criterion and one of two cases holds:

1. The output is what the `Decided:` line states.
2. The `Decided:` line leaves the criterion to the human.

In either case, end the entry of the criterion with the line
`decision: <the first line of the decision>`. An output that the decision does
not cover stays a finding.

Check: no node checks it, because a script cannot judge whether a decision
covers an output. The four reviewers check the `Reason:` line of each decision,
and the human reads the `decision:` line in the acceptance evidence on the pull
request.

## Writing rules

Write in the active voice and with the glossary term. Use no metaphor,
analogy, or rhetorical question. Write no line about what was removed, what was
considered, or history.

Check: no node checks them, because a script cannot judge prose.

## This repository's acceptance runs

Rule 1 runs after the install of the temporary environment and before the first
criterion that needs an acceptance run.

1. **Prerequisites.** On every entry, check that `pi` 1.1.0 or later is on
   `PATH`. Install it once when it is missing, with
   `npm install -g @earendil-works/pi-coding-agent`.

   Check: no node checks it, because it happens inside the node run.

2. **Copy.** Copy `.workgraph/agents`, `.workgraph/scripts`, and
   `.workgraph/workflows` of the repository into `<tmp>/.workgraph/`, and run
   every acceptance run from `<tmp>`. For each criterion, edit the copies or write new workflows beside
   them. Never write into the repository's `.workgraph/`.

   Check: no node checks it, because it happens inside the node run.

3. **Commands.** Run each `workgraph run` and `workgraph resume` of an
   acceptance run as `timeout 600 <tmp>/venv/bin/workgraph …`, from a tool call
   that allows at least 600 s. Pi reads its configuration and its credential
   from the user's `~/.pi/agent` and the environment.

   Check: no node checks it, because it happens inside the node run.

4. **Harness.** Every agent node of every acceptance run resolves
   `harness = "pi"`, `model = "anthropic/claude-haiku-5-5"`, and
   `effort = "off"`. Every workflow of an acceptance run declares
   `[budget] cost = 15.0`. A node that runs a command declares
   `arguments = ["--tools", "bash"]`. Every other agent node sets no
   `arguments` and takes `arguments = ["--no-tools"]` of `[defaults.pi]`.

   Check: no node checks it, because it happens inside the node run.

5. **Evidence.** The entry of a criterion that needs an acceptance run repeats
   the `command:`, `exit`, and output lines once per `workgraph` command of the
   acceptance run. The stdout of each `workgraph run` and `workgraph resume`
   holds its stop line. The ` · $<c>` segment of the stop line shows the spent
   cost rounded to cents. A stop line with no ` · $<c>` segment shows a spent
   cost below 0.005 USD.

   Check: `validate-acceptance` checks the entry ids. No node checks the
   commands of an entry.

6. **Missing prerequisite.** When `pi` 1.1.0 or later stays missing from `PATH`
   after its install, give every criterion that needs an acceptance run
   `not observable: <missing prerequisite>`. Still run every other criterion.

   Check: no node checks it, because it happens inside the node run.

7. **Definition text.** A criterion on the text of an agent definition gets
   `not observable: agent definition text; no agent is evaluated`, with one
   `read:` line per file and the lines read.

   Check: no node checks it, because it happens inside the node run.

8. **Graph change.** Run a criterion on the graph of a workflow of this
   repository on a copy of that workflow in `<tmp>/.workgraph/workflows/` under
   the same name. The copy declares `[defaults]` with `harness = "pi"` and
   `[defaults.pi]` with `model = "anthropic/claude-haiku-5-5"`,
   `effort = "off"`, and `arguments = ["--no-tools"]`, declares
   `[budget] cost = 15.0`, and keeps no node-level `harness` and no node
   `arguments` or `resume_arguments` with an argument of another harness. Put
   one stub agent definition per agent the workflow names in
   `<tmp>/.workgraph/agents/`. Each stub reports the scripted outcome that the
   criterion's route needs, with no tools.

   Check: no node checks it, because it happens inside the node run.

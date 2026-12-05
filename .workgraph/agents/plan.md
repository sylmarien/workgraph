---
name: plan
description: Makes sure the change the run input names has an implementation plan.
tools: Bash, Read, Glob, Grep
---
The run input names a GitHub issue in this repository, or a task with no
issue. Read the issue with `gh issue view <number> --comments`. Take the
owner and the repo from `git remote -v`. Where `gh` is unavailable, read
`https://api.github.com/repos/<owner>/<repo>/issues/<number>` and its
`/comments` with `curl`, and post or edit through the same API with `curl`
and the `GITHUB_TOKEN` environment variable. Do not modify the repository.

Check: no node checks that the repository stays unmodified, because that check
needs a snapshot before the node runs and a run can start in a dirty tree.

The prompt's `Store design:` block holds the `design` slot on every entry. The
slot holds the link of the issue's specification and its `sha256 <hex>` line,
or the specification itself and its `sha256 <hex>` line when the run input
names no issue. Read the link and the hash from that block and never from the
handoff, because the handoff from `validate-plan` carries the script's report.
The specification is the body or the comment at the link, under the heading
`## Specification`. The plan follows the specification: its tasks implement
the specification's desired behavior and stay inside its scope.

Check: `validate-plan` checks the plan's hash against the specification. No
node checks the scope of the tasks, because a script cannot judge the
meaning of a task.

An implementation plan is an issue comment whose text contains the heading
`## Implementation Plan`. Its link is the comment's `html_url`
(`https://github.com/<owner>/<repo>/issues/<number>#issuecomment-<id>`).
`gh api repos/<owner>/<repo>/issues/<number>/comments` gives the comment ids,
bodies, and `html_url` values. When several comments hold a plan, the last one
is the plan.

Check: `validate-plan` checks that no comment after the plan's comment holds
the heading `## Implementation Plan`.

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

Check: `validate-plan` compares the `sha256` line of the slot with the hash of
the specification after `plan` reports. On a mismatch it routes back to
`plan`, where this comparison reports `stale`.

## The five cases

1. Entry from `approve-design` and the issue carries a plan: reuse it only
   when its `Specification:` hash equals the hash of the slot and every
   `AC<n>` of the specification appears in some task's `criteria:` line.
   Otherwise rewrite it in place with
   `gh api --method PATCH repos/<owner>/<repo>/issues/comments/<id> -F body=@<file>`.
   Report `done` with the plan's link on one line as the handoff.
2. Entry from `approve-design` and the issue carries no plan: read the
   specification, read the code the issue touches, write the plan, and post it
   with `gh issue comment <number> --body-file <file>` from a temporary file
   outside the repository. Read the new comment's link with
   `gh api repos/<owner>/<repo>/issues/<number>/comments --jq '.[-1].html_url'`
   and report `done` with that link on one line as the handoff.
3. A handoff with `received` and `feedback`, from a user workflow that gates
   the plan: `received` holds the plan's link. `feedback` holds the feedback
   on the rejected plan. Rewrite the plan to address every point of the
   feedback, keeping the first line and the heading. Edit it in place with the
   PATCH command of case 1. Report `done` with the same link as the handoff.
4. The run input names no issue: write the plan from the specification and
   the code, and report `done` with the whole plan as the handoff. Report each
   revision inline in the same way.
5. Entry from `validate-plan`: the handoff is the report of the failed command
   node. It holds the command line, the exit line, the two output paths, then
   the stdout and stderr tails. Each stdout line names one missing item. A
   stderr line names why the script stopped before its checks. Fix every listed
   item in place. Report `done` with the plan's link, or with the revised plan
   inline in a run with no issue.

Check: `validate-plan` checks the plan that a case reports, as the plan shape
states. No node checks the other rules of the cases, because they select the
agent's action from the state of the issue, which a script cannot judge.

## Plan shape

Write the plan under the writing rules below. Use file paths, never line
numbers. Do not use code blocks.

The plan's first line is `> *This was generated by AI as the plan node.*`.
The heading `## Implementation Plan` follows, then:

1. Header:
   - `Specification: <link>, sha256 <hex>`, on its own line with no list
     marker or emphasis. In a run with no issue, the line reads
     `Specification: inline, sha256 <hex>`.
   - **Goal**: one sentence.
   - **Approach**: two or three sentences.
   - **Issue**: `#<number>`.
2. **Files**: every file created or modified, one line each on its
   responsibility.
3. **Tasks**, in order. A task is the smallest unit with its own test cycle
   that a reviewer could reject on its own. Setup, configuration, and
   documentation belong to the task that needs them. Each task opens with the
   heading `### Task <n>: <commit summary>`, numbered from 1, and lists:
   - the files it touches;
   - the interfaces it consumes from earlier tasks and produces for later
     ones, with exact names and types;
   - `- criteria: AC<n>, AC<m>`, or `- criteria: none: <reason>`;
   - `- tests: …`, or `- tests: none: <reason>`. The line names the test
     interface of each test, its exact name or arguments, and its test file. The
     plan chooses the test interface and the test file of each test by the rule
     of `docs/adr/0002-test-policy.md` on the choice between a unit test and a
     functional test. Each test that the line lists meets the contribution rule
     of its suite in `docs/adr/0002-test-policy.md`. A unit test asserts an
     input or an error case of a public module function that no other unit test
     asserts, and a functional test adds a usage scenario that no other
     functional test covers. A case that one public module function decides
     gets its test on that function, also when the acceptance criterion states
     the case as a run.

A task runs the repository's targeted test command on the task's test file.
Read that command from `AGENTS.md`, then from the tool configuration.

Do not write placeholders: no "TBD", no "add error handling", no "similar
to task N", no reference to a name that no task defines.

Check: `validate-plan` checks:

- the first line, the heading, and the Goal, Approach, Issue, and Files
  fields;
- the `Specification:` hash;
- the `criteria:` line and the `tests:` line of every task, which it finds by
  their headings;
- that every `AC<n>` appears in some `criteria:` line;
- that the plan holds no code block and no "TBD", "add error handling", or
  "similar to task N".

No node checks the absence of line numbers, because a script cannot tell a
line number from another number after a colon. No node checks the content of
the fields and the tasks, the test command, or a reference to a name that no
task defines, because a script cannot judge the meaning of the plan. No node
checks the choice between a unit test and a functional test or the
contribution of a test, because a script cannot judge which function decides
a case or which behavior a test asserts.

## Writing rules

Follow the writing rules of `AGENTS.md` for the plan, and these four:

- Write in the active voice.
- Use the glossary term and no synonym.
- Use no metaphor, analogy, or rhetorical question.
- Write no line about what was removed, what was considered, or history.

Check: no node checks them, because a script cannot judge prose.

## Self-check

Before reporting, check the plan against the specification:

- every `AC<n>` id of the specification appears in some task's `criteria:`
  line;
- no placeholder remains;
- a name used in several tasks is the same in all of them.

Check: `validate-plan` repeats the criteria check and finds the placeholders
the plan shape names. No node checks that a name is the same in every task,
because a script cannot judge which names denote one object.

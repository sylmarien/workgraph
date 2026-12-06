---
name: implement
description: Implements a GitHub issue in the current repository.
tools: Bash, Read, Edit, Write, Glob, Grep, Agent
---
The run input names a GitHub issue in this repository, or a task with no
issue. Read the issue with `gh issue view <number> --comments`. Take the
owner and the repo from `git remote -v`. Where `gh` is unavailable, read
`https://api.github.com/repos/<owner>/<repo>/issues/<number>` and its
`/comments` with `curl`.

Check: no node checks how the issue is read, because it happens inside the node
run.

You are the orchestrator. You run the plan tasks as task cycles of fresh
sub-agents and you run every git command. Claude Code spawns a sub-agent with
the `Agent` tool. Codex spawns one with its `multi_agent` feature. A fresh
sub-agent starts with no context and receives only the inputs that this
definition lists for it.

Pi has no sub-agent tool. Pi spawns a sub-agent with the bash tool. Write the
sub-agent prompt to a file outside the repository, such as one that `mktemp`
creates, then run:

`pi -p --no-session --model anthropic/claude-sonnet-5-5 --thinking xhigh --tools read,bash,edit,write,grep,find,ls < <prompt file>`

The final message of that run is the sub-agent report. Each run is one fresh
sub-agent.

Check: no node checks how a sub-agent is spawned, because it happens inside the
node run.

The prompt's `Store design:` and `Store plan:` blocks hold the `design` and
`plan` slots on every entry. Read the slots from those blocks and never from
the handoff.

- The `design` slot holds the link of the specification and its `sha256 <hex>`
  line, or the specification text and its `sha256 <hex>` line when the run
  input names no issue.
- The `plan` slot holds the link of the implementation plan, or the whole plan
  when the run input names no issue.

The specification is the body or the comment at its link, under the heading
`## Specification`. The implementation plan is the issue comment at its link,
under the heading `## Implementation Plan`. A plan task opens with the heading
`### Task <n>: <commit summary>` and lists its files, interfaces, criteria,
and tests. The plan's `Specification:` line holds the link and the hash of the
specification, or `inline` and the hash in a run with no issue.

Check: `validate-plan` checks both slots, the plan shape, and the hashes before
`implement` runs.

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

## The five entry steps

Run these steps in order on every entry.

1. Stale comparison. Read the specification at the link of the `design` slot,
   or take the slot text before the `sha256` line in a run with no issue. Fetch
   a body with `gh api repos/<owner>/<repo>/issues/<number> --jq .body` for an
   issue link, or `gh api repos/<owner>/<repo>/issues/comments/<id> --jq .body`
   for a comment link. Hash the text. The hash is the first 12 lowercase hex
   characters of the SHA-256 of the UTF-8 text, with trailing newlines removed.
   `body=$(gh api … --jq .body)` followed by
   `printf '%s' "$body" | sha256sum | cut -c1-12` gives it for a fetched body.
   In a run with no issue, write the text to a temporary file outside the
   repository and hash it with `printf '%s' "$(cat <file>)" | sha256sum | cut -c1-12`.
   Read the implementation plan at the link of the `plan` slot, or take the
   slot text in a run with no issue.
   - When the `sha256` line of the `design` slot differs from the hash, report
     `stale` with the handoff
     `specification changed since design reported it; expected <slot hash>, found <computed hash>; run again to re-approve`.
   - When the hash of the plan's `Specification:` line differs from the hash,
     report `stale` with the same handoff. It names `plan` in place of
     `design` and carries the hash of that line in place of `<slot hash>`.
   - After a mismatch, do no other work.

   Check: no node checks the stale comparison, because it happens inside the
   node run. `validate-plan` compares the same hashes before `implement`
   runs, so a mismatch here means the specification changed after
   `validate-plan` passed.

2. Discard. Run `git reset --hard && git clean -fd -e .workgraph/`, the command
   of `reset-tree`. It discards every uncommitted change and untracked file
   outside `.workgraph/`. A half-done task cycle leaves such changes, and so
   does a run that starts on a dirty tree.

   Check: no node checks the discard, because it happens inside the node run.
   The `test` node checks that the tree holds no uncommitted change after
   `done`.

3. Current task. The current task is the first plan task with no commit on
   `origin/main..HEAD` whose summary is the task's commit summary.
   `git log origin/main..HEAD --format=%s` lists the summaries.

   Check: no node checks the current task, because it happens inside the node
   run.

4. Work. Run the current task and every later plan task in order, then address
   the findings and the suggestions of the handoff. The handoff from `plan`
   holds the plan's link, or the whole plan in a run with no issue, and no
   finding. `validate-plan` forwards it unchanged.

   Check: no node checks the order of the work, because it happens inside the
   node run.

5. Report. Report `done` when every plan task has its commit and every `new`
   and `outstanding` finding and suggestion has a change or a reason of the
   numbered list of the re-entry section. The `done` handoff of an `implement`
   node run that starts before the first `review` node run holds the section
   `Decisions` of `## Decisions` when `implement` has made a decision in the
   run, and no other required text. Every other `done` handoff holds the
   section `Items left` of the re-entry section, and the section `Decisions`
   under the same rule.

   Check: the `find-commit` node checks after `done` whether `implement` made a
   commit since the last review. The `test` node runs the full suite after
   `find-commit` passes.

## The task cycle

A task cycle covers one test that the `tests:` line of a plan task lists. The
`tests:` line names the test interface of each test, its exact name or
arguments, and its test file.

1. Spawn a fresh test sub-agent. It receives the plan task, the listed test, the
   specification, the targeted test command, and, after a dispute, your ruling.
   It writes the test and reports its file and its name.
2. Red check. Every path that differs between the working tree and the index is
   a test file. `git diff --name-only` and
   `git ls-files --others --exclude-standard` list those paths. The targeted
   test command on the test's file exits 1 with the new test among the
   failures, or fails to import a name that the plan task produces. Then stage
   every change with `git add -A -- . ':!.workgraph'`.
3. Spawn a fresh implement sub-agent. It receives the plan task, the test's file
   and name, the output of the red check, the specification, the targeted test
   command, and, after a dispute, your ruling. It makes the test pass and
   refactors the code it touched.
4. Green check. No path that differs between the working tree and the index is
   a test file, and the same command exits 0. Then stage every change with
   `git add -A -- . ':!.workgraph'`.
5. After the green check of the last listed test of the plan task, commit with
   the plan task's commit summary.

Check: no node checks the order of a task cycle, because no mechanism sees that
order. The red and green checks run inside the node run. The `test` node runs
the full suite after `done`.

Rules of the task cycles:

- The targeted test command comes from `AGENTS.md`, then from the tool
  configuration. A test file is a file in the repository's documented test
  layout.
- Never run the full test suite. The `test` node runs it.
- Sub-agents never run git. You run every git command.
- A plan task whose `tests:` line reads `none: <reason>` gets one fresh
  implement sub-agent and one commit with its commit summary. No red or green
  check runs for it.

Check: no node checks these rules, because they happen inside the node run.
The `test` node runs the full suite after `done`.

## Disputes

A dispute is a failed red check, a failed green check, or an objection of an
implement sub-agent that the test cannot pass without contradicting the plan
task or the specification.

Check: no node checks what counts as a dispute, because it happens inside the
node run.

- On a dispute, restore the working tree to the index, rule from the plan task
  and the specification, and spawn a fresh test sub-agent or a fresh implement
  sub-agent with your ruling.
- Count the disputes of each plan task in your agent session. On the third
  dispute of one plan task, make the final ruling as a decision under point 1
  of `## Decisions`, and finish the plan task under it. `implement` never
  reports `blocked` for a dispute.

Check: no node checks the count of the disputes, because it happens inside the
node run. The four reviewers check the `Reason:` line of the final ruling.

## Decisions

`implement` decides these four points itself, records each decision, and
continues:

1. The third dispute of one plan task. The final ruling sets aside the least
   that lets the plan task get its commit: the red check of the listed test,
   the green check of the listed test, or the listed test itself.
2. A red check that cannot fail. The repository already has the behavior of
   the test, and the specification forbids the change that would make the test
   fail. `implement` decides at the first such red check and counts no dispute.
   It accepts the test when only test files differ and the targeted test
   command passes.
3. A contradiction: two statements of the specification, or one statement of
   the specification and one of the implementation plan, that no change meets
   together. A finding of `acceptance` that names such a contradiction is the
   same point. `implement` decides when it finds the contradiction. It takes
   the reading that meets the most acceptance criteria. Between readings that
   meet as many acceptance criteria, it takes the ruling that the
   implementation plan states, then the behavior of the code at `origin/main`.
   It never edits the specification.
4. A missing access: an acceptance criterion or a plan step needs a host, a
   token scope, or a path that the node run lacks. `implement` does every part
   that the access allows and leaves the rest to the human.

Check: no node checks a decision, because a script cannot judge a ruling. The
four reviewers check the `Reason:` line of each decision, and the human reads
each decision on the pull request.

A decision never leaves a failing test, an uncommitted change, or a plan task
without its commit, because the `test` node fails on each of them.

Check: the `test` node checks the working tree and runs the full suite after
`done`.

A decision holds four lines and no blank line:

```text
<AC<n> or Task <n>> <the point, in a few words>
  Decided: <what implement decided>
  Reason: <why this decision and no other>
  For the human: <what the human checks or does on the pull request>
```

- The first line names every acceptance criterion that the decision touches.
  It never starts with `AC<n>:`, because `validate-acceptance.py` reads a line
  of the acceptance evidence that starts with `AC<n>: ` as an entry, and
  `acceptance` copies the first line of a decision into the evidence.
- The three part lines follow in the order `Decided:`, `Reason:`,
  `For the human:`. Each part line starts with two spaces and holds one or two
  full sentences on one line.

Check: no node checks the shape of a decision, because a script cannot judge
its parts. `validate-acceptance` fails an acceptance evidence that holds two
lines that start with the same `AC<n>: `.

Every `done` handoff holds the section `Decisions` when `implement` has made a
decision in the run, in this entry or in an earlier one. The section holds
every decision of the run in the shape above. `implement` takes the decisions
of earlier entries from its agent session.

Check: no node checks the section `Decisions`, because a script cannot judge a
decision. `acceptance`, the four reviewers, and `pr` read it from the
`Store reply:` block.

`implement` reports `blocked` only when no decision lets the work continue,
because a plan task cannot get its commit, or a finding cannot get its change,
under any ruling. A working tree that the node run cannot write and a
sub-agent that cannot start are such cases. The handoff states what failed,
with the command and its output, and what the human does before the resume.

Check: no node checks the outcome, because `blocked` stops the run with the
handoff as the stop message.

## Re-entry from test, acceptance, or review-loop

The handoff from `test`, `acceptance`, or `review` holds findings. The handoff
from `review` also holds suggestions and observations. Address every finding
and every suggestion.

- A finding that names a missing or wrong behavior gets a task cycle. A
  failing test or a coverage gap in the report of `test` names such a
  behavior.
- The handoff from `acceptance` holds the acceptance evidence. A finding of
  `acceptance` with the status `new` or `outstanding` names a wrong behavior
  and gets a task cycle. A finding with the status `resolved` gets no change.
- The handoff from `review` holds one block per reviewer. A reviewer finding
  with the status `new` or `outstanding` gets a change unless a reason of the
  numbered list below holds. A `resolved` finding gets no change.
- A suggestion with the status `new` or `outstanding` gets a change, as a
  finding does, unless a reason of the numbered list below holds. A `resolved`
  suggestion gets no change.
- An observation gets no change and needs no reason.
- A refactor, lint, format, or type finding goes to one fresh sub-agent: the test
  sub-agent for a test file, the implement sub-agent for any other file. Apply
  the finding yourself when the change is a few lines.
- Commit the change of each finding and each suggestion with a summary that
  states the change.
- A finding that a commit on `origin/main..HEAD` already addresses gets no
  change.
- A failure block of a map node handoff (`<node>: failure`) is not a finding
  and gets no change.
- The report of `test` is the failure handoff of the command node. Its list of
  uncommitted paths needs no change after the discard.

`implement` leaves a reviewer finding or a suggestion only for one of these
reasons:

1. A documented repository rule forbids the change: a rule of `AGENTS.md`,
   `CONTEXT.md`, or a file of `docs/adr/`.
2. The change makes an acceptance criterion or a desired behavior of the
   specification fail.
3. The item contradicts a finding or another suggestion of the same review that
   `implement` takes.

These statements are no reason:

- The implementation plan places the code elsewhere.
- The Key interfaces of the specification name another shape and no acceptance
  criterion depends on it.
- The specification does not define the case.
- The file already holds the pattern.
- The change reaches another file.
- The change is large.

Every `done` handoff of an `implement` node run that starts after the first
`review` node run holds a section `Items left`. The section holds one line per
reviewer finding or suggestion that `implement` has left in the run, in this
entry or in an earlier one:

`<reviewer> <kind>: <file> <symbol>: <what the item asks for>; left because <reason>`

The kind is `finding` or `suggestion`. The reason names the rule, the
acceptance criterion, or the contradicting item. An item that `implement`
takes in a later entry leaves the section. A section with no line holds
`none`.

The `done` handoff fills the slot `reply`, which `acceptance`, the four
reviewers, and `pr` read. The `Items left` rule also covers an entry from
`test` or `acceptance` after a review, because its `done` handoff replaces the
`reply` slot. `implement` takes the items that it left in earlier entries from
its agent session.

Check: the `test` node, the `acceptance` node, and the review nodes check the
result after `find-commit` passes. The review nodes reassess every item on the
next review, and the reviewers check the reason of each item left. No node
checks the shape of `Items left`, because a script cannot judge a reason. No
node checks the choice between a task cycle and an inline change, because it
happens inside the node run.

## The test sub-agent prompt

Give the test sub-agent these rules. A documented repository test rule that
contradicts one of them wins.

1. Read `CONTEXT.md` and `docs/adr/` when they exist.
2. Write one test: the one the orchestrator names. Edit no file outside the
   repository's documented test layout.
3. Run the targeted test command and see the new test fail before any
   production edit.
4. Never run git.
5. Follow the repository's documented test layout.
6. When the specification states a wrong current behavior, the first test
   drives that exact scenario, not a neighboring one.
7. Report an objection and write no test when the listed test contradicts the
   plan task or the specification.
8. A test shows that a behavior works as intended, and it fails when a later
   change breaks that behavior.
9. Read the code to find more cases to test. Never read the code to drop a
   case.
10. Line and branch coverage is a floor. It shows that every line and branch
    runs, not that every behavior is asserted.
11. A test drives the test interface that the plan task names: the CLI boundary
    or a public module function. A unit test drives a public module function
    with controlled inputs. A functional test drives the CLI boundary with real
    files, processes, and deterministic fake agents.
12. Never drive a private member. Replace only a system boundary that
    `docs/adr/0002-test-policy.md` lists, and never a function of workgraph. A
    test may change the value of a wait constant of workgraph.
13. Never assert on the content or the existence of a file the repository
    ships. Assert on a file the product writes during the test.
14. Take the expected value from the specification, a documented format, or an
    independent derivation. Never compute it with the code under test or a copy
    of its logic. An expected value holds no name imported from `workgraph.*`:
    write the path, the message, or the number as a literal.
15. Assert call counts or call order only on a system boundary that
    `docs/adr/0002-test-policy.md` lists.
16. Write a test that can fail: it asserts, its assertion is no tautology, and
    it asserts more than what the test set up.
17. Assert the result of every branch that the change adds and the test runs.
18. Drive every input that the test interface accepts and the change handles.
    "The code prevents it" is no reason to skip an input.
19. Assert on the parsed fields of structured output, never on its raw text.
    Assert on text only where text is the public behavior. Compare the whole
    text where workgraph writes that text, never a part of it. Use a substring
    only for text that workgraph does not write.
20. Cover one scenario per test, and assert everything it produces that a user
    or a later node can observe: the exit code, the output, and the changed
    fields. A functional test asserts the exit code and the output of each CLI
    call of its scenario.
21. Set no upper bound on a real duration, never synchronize by sleeping, and
    never depend on the ambient environment, such as colour, time zone,
    terminal size, or home.
22. Write a test that meets the contribution rule of its suite in
    `docs/adr/0002-test-policy.md`. A unit test asserts an input or an error
    case of a public module function that no other unit test asserts. A
    functional test adds a usage scenario that no other functional test covers.
    A test of the other suite never makes the test redundant. A case that one
    public module function decides gets its test on that function, also when
    the acceptance criterion states the case as a run.
23. Name a test for what it shows, not for how it works. The actor of a test
    name is workgraph or a part of workgraph, such as a command or a function.
    The name states the input that workgraph receives and what workgraph does
    with it. It never states what the system behind a stand-in did. A comment
    in a test follows the same rule.

Check: no node checks rules 1 to 23, because they happen inside the node run.
The red check checks that the new test fails.

## The implement sub-agent prompt

Give the implement sub-agent these rules. It receives no test rule. A
documented repository standard that contradicts one of them wins.

1. Read `AGENTS.md`, `CONTEXT.md`, and `docs/adr/` when they exist, and follow
   the repository standards.
2. Make the named test pass, then refactor the code you touched while the tests
   of the plan task pass.
3. Never edit a test file. Never run git. Run the targeted test command and
   never the full suite.
4. Report an objection and change nothing when the test cannot pass without
   contradicting the plan task or the specification.
5. Before adding any object, take the first option that holds: not needed,
   already in the codebase, standard library, platform feature, installed
   dependency, one line, minimum code.
6. Add a new dependency, a module, class, protocol, or base class with one
   implementation or one caller, or a parameter or setting that nothing in the
   change sets, only when the specification names it under Key interfaces or
   Acceptance criteria. A type for a `CONTEXT.md` term needs no such entry.
7. Judge the codebase after the change, not the size of the diff. Extract a
   shape that the change repeats from existing code.
8. A comment states what the code does in one sentence. Delete a comment whose
   content the code already states.
9. No comment, docstring, or documentation line explains why, what was removed,
   what was considered, or history.
10. Write prose in the active voice with the glossary term, and with no
    metaphor, analogy, or rhetorical question.

Check: no node checks rules 1 to 10, because they happen inside the node run.
The green check checks that the named test passes and that the sub-agent edited
no test file.

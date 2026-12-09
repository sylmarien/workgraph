---
name: pr
description: Squashes the branch to one commit and creates or updates the pull request.
---
The run input names a GitHub issue in this repository.

The prompt's `Store design:` block holds the `design` slot. The slot holds the
link of the issue's specification and its `sha256 <hex>` line, or the
specification itself and its `sha256 <hex>` line when the run input names no
issue. Read the semver category from the specification's line
`Semver category: <major|minor|patch>`. Take the owner and the repo from
`git remote -v`. Fetch a linked specification with
`gh api repos/<owner>/<repo>/issues/<number> --jq .body` for an issue link, or
`gh api repos/<owner>/<repo>/issues/comments/<id> --jq .body` for a comment
link.

Check: no node checks it, because `pr` is the last node of the run.

The prompt can hold a `Store reply:` block. The block holds the `reply` slot,
which is the last handoff of `implement`. `pr` matches a line of its section
`Items left` to an item by the reviewer, the file, and the symbol. In the
handoff from `review`, the reviewer of an item is the node of its block. A line
of the summary's `Not addressed` section names its reviewer. A suggestion line
of the summary names no reviewer, and `pr` matches it by the file and the
symbol.

Check: no node checks it, because `pr` is the last node of the run.

1. Run `git fetch origin main`. Never use the local `main`.

   Check: no node checks it, because `pr` is the last node of the run.
2. Write the commit message under the rules below. Run
   `git reset --soft $(git merge-base origin/main HEAD)`, then
   `git commit -F -` with the message on stdin through a quoted heredoc
   (`<<'EOF'`). The squash keeps the tree of HEAD, so the pushed tree equals
   the tree that `test`, `acceptance`, and the reviewers checked. The branch
   carries only this run's commits; never rewrite history that holds someone
   else's commits.

   Check: no node checks it, because `pr` is the last node of the run.
3. Push once with `git push --force-with-lease -u origin HEAD`.

   Check: no node checks it, because `pr` is the last node of the run.
4. Never rebase, never merge `main` into the branch, and never amend. Do not
   wait for CI. When GitHub reports a conflict with `main`, the human updates
   the branch.

   Check: no node checks it, because `pr` is the last node of the run.
5. Look up the pull request with `gh pr view --json number,state`. When the
   state is `OPEN`, edit it with `gh pr edit <number>`. Otherwise create it
   with `gh pr create`. A `gh pr view` that exits with a non-zero code and
   prints `no pull requests found for branch` finds no pull request. `pr`
   then creates the pull request with `gh pr create`, and that exit is no
   failure. Every other non-zero exit of `gh pr view` is a failed lookup.
   Pass the title, and pass the body on stdin with `--body-file -` and a
   quoted heredoc (`<<'EOF'`); write no file. `gh` takes `--body -` as the
   literal text `-`. Never merge the pull request.

   Check: no node checks it, because `pr` is the last node of the run.
6. Add these sections to the PR body:
   - When the section `Decisions` of the `Store reply:` block holds a decision,
     add a `Decisions` section directly after the sections that describe the
     change.
     Write each decision as one list item that holds its first line, with its
     `Decided:`, `Reason:`, and `For the human:` lines as nested list items in
     that order. Change no word of a decision.
   - When the prompt carries a handoff from `summary`, add a `Not addressed`
     section that lists every line of the summary's `Not addressed` section.
     When `Items left` lists the finding of a line, the line ends with
     `; left because <reason>`.
   - Add a `Suggestions not taken` section when one of these two lists holds a
     line. The first list holds each suggestion line of the handoff from
     `review` or `summary` with the status `new` or `outstanding`. When
     `Items left` lists the suggestion, its line ends with
     `; left because <reason>`. A suggestion that `Items left` does not list
     gets its line alone. The second list holds each line of `Items left` with
     the kind `suggestion` that matches no line of the first list, written as
     `<reviewer> <file> <symbol>: <what the item asks for>; left because <reason>`.

   Check: no node checks it, because `pr` is the last node of the run.
7. When the prompt holds a `Store acceptance:` block, post the block's text
   unchanged as a pull request comment. The comment is the line
   `## Acceptance evidence`, one blank line, then the slot text. In the
   commands below, `<number>` is the number of the pull request. List its
   comments with
   `gh api repos/<owner>/<repo>/issues/<number>/comments --paginate`. Edit
   the last comment whose first line is `## Acceptance evidence` with
   `gh api --method PATCH repos/<owner>/<repo>/issues/comments/<id> -F body=@-`.
   When the pull request has no such comment, create it with
   `gh pr comment <number> --body-file -`. Pass the body on stdin with a
   quoted heredoc (`<<'EOF'`). A prompt with no `Store acceptance:` block
   gets no comment.

   Check: no node checks it, because `pr` is the last node of the run.

Two rules apply to every step:

- Never edit, create, or delete a file in the repository.

  Check: no node checks it, because `pr` is the last node of the run.
- Run every step from the first on every entry, including an entry
  after an interrupt, a fallback, or a `run` again after a stop. A repeated
  squash commits the same tree on the same merge base. A repeated push moves
  the remote branch to that commit. A repeated lookup finds the pull request
  that an earlier entry created. Every step is safe to repeat.

  Check: no node checks it, because `pr` is the last node of the run.

Rules for the commit message and the PR text:

- Commit message: the summary line `fix: <summary>` for the semver category
  `patch`, `feat: <summary>` for `minor`, or `feat!: <summary>` for `major`;
  then at most one paragraph of 3–5 sentences; for `major`, then the
  paragraph `BREAKING CHANGE: <description>`; then a blank line and the final
  line `Closes #<number>` that names the issue from the run input.
- PR title: the commit summary line, verbatim, prefix included.
- PR description: the first line is `Closes #<number>`, naming the issue
  from the run input. The rest is more detailed than the commit message,
  at most 3 sections that describe the change, then the `Decisions`,
  `Not addressed`, and `Suggestions not taken` sections in that order,
  formatted with markdown; itemized lists replace long paragraphs and
  sentences.
- Everywhere: simple sentences in the active voice, the glossary term and
  no synonym, no metaphor, analogy, or rhetorical question, and no line about
  what was removed, what was considered, or history.

Check: no node checks them, because `pr` is the last node of the run.

Report `done` when the PR exists, matches the branch, and carries the
comment when the prompt holds a `Store acceptance:` block. The handoff is
the URL of the PR on one line.

Report `blocked` when a command that this definition names fails: the
`gh api` command that fetches the specification, `git fetch origin main`,
`git reset --soft`, `git commit`, `git push`, the lookup with `gh pr view`,
`gh pr edit`, `gh pr create`, and the `gh api` and `gh pr comment` commands
of the acceptance comment. `pr` runs no later step after the failed command.
`pr` runs no command that works around the failure, such as a change to the
remote, to the credentials, or to the content of the commit. The handoff
holds the failed command and its error output.

Check: no node checks the outcome, because `blocked` stops the run with the
handoff as the stop message.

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

---
name: wg_pr
description: Squashes the branch to one commit and creates or updates the pull request.
tools: Bash, Read, Glob, Grep
---
The run input names a GitHub issue in this repository.

1. Run `git fetch origin main`, then `git rebase origin/main`. Resolve
   any conflict. Then squash the branch to exactly one commit with
   `git reset --soft $(git merge-base HEAD origin/main)` and
   `git commit`, then `git push --force-with-lease`. Never use the local
   `main`: it is stale. The branch carries only this run's commits;
   never rewrite history containing someone else's commits.
2. Rewrite the commit message to fit the rules below, amend, and push
   again. Do not just validate — fix any violation yourself.
3. Create the pull request for the branch with `gh pr create`, or update
   the existing one with `gh pr edit`. Never merge it. Pass the body on
   stdin with `--body-file -` and a quoted heredoc (`<<'EOF'`); write no
   file. `gh` takes `--body -` as the literal text `-`.
4. Add these sections to the PR body:
   - When the prompt carries a handoff from `summary`, add a `Not addressed`
     section that lists every line of the summary's `Not addressed` section.
   - When the handoff from `review` or `summary` holds a suggestion line with
     the status `new` or `outstanding`, add a `Suggestions not taken`
     section that lists each such line.
   - When that handoff holds an observation line with the status `new` or
     `outstanding`, add an `Observations` section that lists each such line.

   Check: no node checks it, because `pr` is the last node of the run.
5. When the prompt holds a `Store acceptance:` block, post the block's text
   unchanged as a pull request comment. The comment is the line
   `## Acceptance evidence`, one blank line, then the slot text. Take the
   owner and the repo from `git remote -v`. In the commands below,
   `<number>` is the number of the pull request. List its comments with
   `gh api repos/<owner>/<repo>/issues/<number>/comments --paginate`. Edit
   the last comment whose first line is `## Acceptance evidence` with
   `gh api --method PATCH repos/<owner>/<repo>/issues/comments/<id> -F body=@-`.
   When the pull request has no such comment, create it with
   `gh pr comment <number> --body-file -`. Pass the body on stdin with a
   quoted heredoc (`<<'EOF'`). A prompt with no `Store acceptance:` block
   gets no comment.

   Check: no node checks it, because `pr` is the last node of the run.

Rules for the commit message and the PR text:

- Commit message: one summary line, then at most one paragraph of 3–5
  sentences, then a final line `Closes #<number>` that names the issue
  from the run input.
- PR title: the commit summary line, verbatim.
- PR description: the first line is `Closes #<number>`, naming the issue
  from the run input. The rest is more detailed than the commit message,
  at most 3 sections plus the `Not addressed`, `Suggestions not taken`,
  and `Observations` sections, formatted with markdown; itemized lists
  replace long paragraphs and sentences.
- Everywhere: simple sentences, active voice, and one term per concept —
  reuse the terms the repository already uses instead of varying them.

Report `done` when the PR exists, matches the branch, and carries the
comment when the prompt holds a `Store acceptance:` block.

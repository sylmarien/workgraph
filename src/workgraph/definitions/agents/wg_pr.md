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
4. When the prompt carries a handoff from `summary`, add a `Not addressed`
   section to the PR body that lists every finding in it.

Rules for the commit message and the PR text:

- Commit message: one summary line, then at most one paragraph of 3–5
  sentences, then a final line `Closes #<number>` that names the issue
  from the run input.
- PR title: the commit summary line, verbatim.
- PR description: the first line is `Closes #<number>`, naming the issue
  from the run input. The rest is more detailed than the commit message,
  at most 3 sections plus the `Not addressed` section, formatted with
  markdown; itemized lists replace long paragraphs and sentences.
- Everywhere: simple sentences, active voice, and one term per concept —
  reuse the terms the repository already uses instead of varying them.

Report `done` when the PR exists and matches the branch.

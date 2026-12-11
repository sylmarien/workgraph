# workgraph

workgraph orchestrates development workflows declared as graphs. The
reference pages are `docs/commands.md`, `docs/workflow-files.md`,
`docs/agent-definitions.md`, `docs/configuration.md`, and
`docs/sandboxing.md`.
The domain language lives in `CONTEXT.md`.

## Agent skills

### Issue tracker

Issues and PRDs live as GitHub issues on `sylmarien/workgraph`, driven by the `gh` CLI. See `docs/agents/issue-tracker.md`.

### Issues

An agent creates an issue by these rules. `docs/agents/issue-workflow.md` lists the labels, the Project fields, and the Status moves.

- The body is the brief. The next agent of the pipeline reads it by its sections. No brief goes in a comment.
  - An `implement` issue holds `## Goal` (what to change and why), `## Done when`, and `## Fix` once the fix is chosen.
  - An `investigate` issue holds `## Goal` (why the answer is needed), `## Questions`, and `## Done when`. `## Questions` is a numbered list with one checkable question per item, and the verdict last when one is wanted. #460 shows the shape; its list "What the investigation answers" is `## Questions`.
  - A `refine` issue holds `## Goal` (what the decisions unblock), `## Decisions`, and `## Done when`. `## Decisions` is a numbered list with one decision per item, each one that only the human can make.
- The kind label is `implement`, `investigate`, or `refine`.
- The agent does not add the issue to the Project. The Project workflow "Auto-add to project" adds every new issue of workgraph.
- The agent sets the priority only when the human names one, with `gh project item-edit 2 --owner sylmarien --url <issue URL> --field Priority --value <P0|P1|P2>`.

### Domain docs

Single-context — domain docs go to `CONTEXT.md` and `docs/adr/` at the repo root. See `docs/agents/domain.md`.

## Writing

These rules apply to all generated text, including but not limited to commit messages, PR descriptions, issue text, code comments, documentation, and responses to the user. They apply even when the surrounding text was written in another style. Follow the rules instead of matching existing text.

Do not write mannered prose. Do not use metaphors, personification, rhetorical questions, sentence fragments for emphasis, aphorisms, or filler. State the fact, then the reason.

Use simple declarative sentences. One idea per sentence. Name the actor and describe what it does, in the active voice. Keep sentences short.

Use bullet points, numbered lists, and sections when the content is multifaceted enough that they help with clarity: a set of items, a sequence of steps, or several distinct topics. Keep a single point or a single line of reasoning in prose. Keep paragraphs short. Use a Mermaid diagram when the content is a structure or a flow.

Use the project's established vocabulary if there is one. When the repository has a glossary, use its terms and do not invent synonyms for them.

### Code comments, commit messages, PR descriptions, and documentation

These describe what is in the code. They do not describe what was removed, what was considered, or what was decided against. Committed documentation, ADRs included, holds only settled outcomes and what is implemented. Decisions and changed minds live in the issues.

Keep code comments as succinct as possible. A single sentence is usually enough.

A commit message has a one-line summary. At most one or two short paragraphs follow when the summary needs more detail. A commit message never exceeds 150 words. That number is a hard maximum, not a target. Most commits do not need more than the summary.

A commit summary and a PR title may start with a Conventional Commits prefix, such as `fix:`, `feat:`, or `feat!:`. The text after the prefix follows the writing rules.

A PR title matches the commit summary. When the PR has several commits, write a new summary that respects the same restrictions as a commit summary.

A PR description may have sections when they help. Three sections is the usual maximum. A fourth section is acceptable when a caveat must be made clear. A PR description never exceeds 300 words. That number is a hard maximum, not a target. The limit does not count text that the description copies word for word, such as the `Decisions` section that the `pr` node copies.

## Coding standards

Do not add bloat in code, comments, features, or explanations. Add only what the project has determined it needs.

Names of variables, functions, classes, files, and other objects state what the object is without requiring deep knowledge of the surrounding context. Do not use single-letter names, except for a simple counter with a short life span. Combine several words when a shorter name could be confused with another object in the codebase. For example, when the codebase has a node reader and a graph reader, `reader` is acceptable only inside a function, class, or file whose name already identifies which one it is.

The longer a name lives, the more specific and explicit it is. A shorter name is acceptable for a value used on the next line. A value passed through the whole codebase needs a name that states exactly what it is. The further away the context that explains what a value is, the more detail its name carries.

A function name includes a verb, because a function does something. `get_lines()` reads or computes lines and returns them. An accessory function that only returns a stored member is a rare exception: `lines()` communicates that it hands back the member as-is, without doing work to get it.

A module-level name of `src/workgraph/` is a function, a class, or a constant that a module defines at its top level. A module-level name is public only when another module of the package uses it. Every other module-level name starts with an underscore. A use in `tests/` does not make a name public. A module imports no private name of another module. A name that two modules need is public. `docs/adr/0005-public-names.md` lists the names that stay public without such a use.

## Testing

- `uv run pytest tests/unit` runs the unit tests.
- `uv run pytest tests/unit --cov` runs the unit tests and enforces the coverage floor.
- `uv run pytest tests/functional` runs the functional tests.
- `uv run ruff check` lints, `uv run ruff format --check` checks formatting, and `uv run mypy` checks types. The CI `gate` job runs all three.
- pytest runs the tests in 4 worker processes, which `-n 4` in `addopts` of `pyproject.toml` sets. `-n 0` on the command line runs them in one process.
- `pytest-timeout` fails a test after 30 s. The CI `gate` job ends after 10 minutes.

The unit suite alone enforces 100% line and branch coverage, and the functional suite enforces only that its scenarios pass. A functional test runs the `workgraph` executable of the project environment as a subprocess, one subprocess per CLI call.

Unit tests live in `tests/unit/`, in one folder per source module. Functional tests live in `tests/functional/`. A test imports shared test code from the modules of `tests/util/` only. The test policy is `docs/adr/0002-test-policy.md`.

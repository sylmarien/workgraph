# workgraph

workgraph orchestrates development workflows declared as graphs. Nodes run
agents or commands; a node's outcome selects the transition to follow. The
developer writes the workflow once and starts a run from a harness session
with `/workflow`. The run prints one progress line per node. One command
resumes a stopped run.

The CLI holds no workflow and no agent definition. A user writes them under a
`.workgraph/` directory; [Workflow files](docs/workflow-files.md) describes
them. This repository runs the `wg` workflow of its own
[`.workgraph/`](.workgraph/) on itself:

```mermaid
flowchart TD
    claim([claim])
    claim -->|done| dispatch
    claim -->|blocked| ESCALATE
    dispatch -->|defect| diagnose
    dispatch -->|change| design
    diagnose -->|done| reset-tree
    diagnose -->|blocked| resolve-diagnosis
    resolve-diagnosis -->|accept| reset-tree
    resolve-diagnosis -->|reject| diagnose
    reset-tree -->|pass| design
    reset-tree -->|fail| design
    design -->|done| approve-design
    approve-design -->|accept| plan
    approve-design -->|reject| design
    plan -->|done| validate-plan
    plan -->|stale| ESCALATE
    validate-plan -->|pass| implement
    validate-plan -->|fail| plan
    implement -->|done| find-commit
    implement -->|blocked| resolve-dispute
    implement -->|stale| ESCALATE
    resolve-dispute -->|accept| implement
    resolve-dispute -->|reject| implement
    find-commit -->|pass| test
    find-commit -->|fail| summary
    test -->|pass| acceptance
    test -->|fail| implement
    acceptance -->|pass| validate-acceptance
    acceptance -->|fail| implement
    acceptance -->|stale| ESCALATE
    validate-acceptance -->|pass| review
    validate-acceptance -->|fail| acceptance
    review --> spec-review
    review --> standards-review
    review --> overengineering-review
    review --> test-review
    review -->|pass| pr
    review -->|fail| review-loop
    review-loop -->|pass| implement
    review-loop -->|fail| implement
    review-loop -->|LIMIT| summary
    spec-review -->|stale| ESCALATE
    standards-review -->|stale| ESCALATE
    overengineering-review -->|stale| ESCALATE
    test-review -->|stale| ESCALATE
    summary -->|done| pr
    pr -->|done| END
    pr -->|blocked| ESCALATE
```

## Install

As a Claude Code plugin, with Claude Code 2.1.292 or later:

```sh
claude plugin install workgraph --marketplace sylmarien/workgraph
```

Installing the plugin adds `/workflow`, `/workflow-orca`, `/workflow-tmux`,
`/workflow-view`, and `/workflow-wt-orca`. `/workflow-orca` and
`/workflow-tmux` run a workflow as `/workflow` does and open one viewer
split pane in Orca or tmux, respectively. Outside their terminal
environment, they run without a viewer. `/workflow-view` opens the Orca pane
in an Orca terminal, the tmux pane in tmux outside Orca, and no pane
elsewhere. The tmux pane keeps focus on the agent and stays open through
resumes and after END. `/workflow-wt-orca` creates an Orca worktree and
starts a `claude` agent there that runs `/workflow-orca` with the same
workflow name and run input. It takes no directory argument and creates
nothing outside Orca.
The plugin's `install` skill installs the CLI with `uv`, and its `update`
skill upgrades it. Both check that `uv` is on `PATH` and install nothing else.

In a sandboxed Claude Code session, the workflow skill runs `workgraph` outside
the sandbox.

The CLI resolves a workflow and an agent definition from the levels; see
[Workflow files](docs/workflow-files.md) for the resolution order. The
[`.workgraph/`](.workgraph/) directory of this repository is an example.

As a Codex plugin:

```sh
codex plugin marketplace add sylmarien/workgraph
codex plugin add workgraph@workgraph
```

Start a new Codex session and invoke `$workflow <workflow> "#<issue>"`.
`$workflow-orca`, `$workflow-tmux`, and `$workflow-view` take the arguments
of `$workflow`. `$workflow-wt-orca` takes a workflow name and run input and
also starts a `claude` agent.
In a sandboxed Codex session, the workflow skill requests permission to run
`workgraph` outside the sandbox. You may need to allow the `workgraph`
command in your [Codex command rules](https://learn.chatgpt.com/docs/agent-configuration/rules)
and restart Codex.
The plugin shares the `install`, `update`, `workflow`, `workflow-orca`,
`workflow-tmux`, `workflow-view`, and `workflow-wt-orca` skills with the Claude Code plugin. The workflows of this repository run nodes on the Claude harness, so they
require `claude` and `uv` on `PATH` in Codex too.

Codex reads the repository's existing marketplace at
`.claude-plugin/marketplace.json` and its manifest at
`.codex-plugin/plugin.json`. Both plugins ship in the same Git release.
The `release.yml` workflow updates both manifests and the CLI to the
same version. See the
[Codex packaging documentation](https://developers.openai.com/plugins/build/plugins).

Without the plugin:

```sh
git ls-remote --refs --tags --sort=-v:refname ssh://git@github.com/sylmarien/workgraph.git 'v*'
uv tool install git+ssh://git@github.com/sylmarien/workgraph.git@<tag>
```

`<tag>` is the tag on the first line of the output of the first command,
after `refs/tags/`. The same two commands upgrade the CLI.
Requires Python 3.12+. An agent node additionally requires the CLI of its
harness on `PATH`: `claude` for `harness = "claude"`, `codex` for
`harness = "codex"`, `pi` for `harness = "pi"`, `copilot` for
`harness = "copilot"`, `amp` for `harness = "amp"`. Alternatively, it
requires the harness command that a
[configuration file](docs/configuration.md) sets.

workgraph requires Claude Code 2.1.280 or later, Codex CLI 0.156.1 or
later, Pi 0.84.3 or later, GitHub Copilot CLI 1.0.114 or later, and Amp CLI
0.0.1795478457 or later.

`sandboxing = "podman"` in a [configuration file](docs/configuration.md)
additionally requires rootless podman on `PATH`. The tests ran on podman 5.7.0.

## Example

From this repository, whose `.workgraph/` holds the `wg` workflow:

```sh
workgraph run wg "#12"
```

```
claim: done
dispatch: change
design: done
approve-design: parked
parked at approve-design: Plan from this design? · spent 1m20s · $0.15
Review material from design:
https://github.com/sylmarien/workgraph/issues/12#issuecomment-5550441682
sha256 3f9a1c7e5b20
```

```sh
workgraph resume --decision accept
```

```
approve-design: accept
plan: done
validate-plan: pass
implement: done
find-commit: pass
test: pass
acceptance: pass
validate-acceptance: pass
review/spec-review: pass
review/standards-review: pass
review/overengineering-review: pass
review/test-review: pass
review: pass
pr: done
END · spent 24m10s · $3.85
```

`workgraph resume --decision accept` delivers the decision and resumes the
run.

## Reference

- [Commands](docs/commands.md)
- [Workflow files](docs/workflow-files.md)
- [Agent definitions](docs/agent-definitions.md)
- [Configuration files](docs/configuration.md)
- [Sandboxing](docs/sandboxing.md)

## Development

```sh
uv sync
uv run ruff check && uv run ruff format --check && uv run mypy && uv run pytest --cov
```

The dogfood workflow runs the same gate: `workgraph run wg "#<issue>"`.

`release.yml` runs every Monday at 06:17 UTC and on a manual trigger.
`gh workflow run release.yml` or the Actions page starts a manual run. A
`fix:` commit bumps the patch version, a `feat:` commit bumps the minor
version, and a `feat!:` commit bumps the major version. The highest bump
among the commits since the last release wins. A commit with no recognized
prefix makes no release.

`release.yml` first runs the steps of the `gate` job through `ci.yml`, on the
commit it releases. It makes no release commit, no tag, and no GitHub release
when a step fails.

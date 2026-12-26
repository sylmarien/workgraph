---
name: workflow
description: >
  Start a workgraph run and report its stops. Use when the user invokes
  /workflow in Claude Code or $workflow in Codex with a workflow name,
  an optional directory, and run input.
---
If `workgraph` is not on `PATH`, tell the user to install it with
`uv tool install workgraph-cli` and stop.

Arguments: the first is the workflow name. If the second names an existing
directory, pass it as `--directory`. Everything remaining is the run input,
passed verbatim as one argument.

1. Launch the run in the background:
   `workgraph run <workflow> "<input>"`, with
   `--directory <directory>` before `run` when a directory was given.
   In Claude Code, set `dangerouslyDisableSandbox: true` on the Bash tool
   call. In Codex, request that the shell tool run outside the sandbox so
   nested agent harnesses can write to their homes. Make both requests for
   every resume too.
   Keep the shell tool's session ID and poll it for output and the exit code
   until the process stops.
   Never cd: `--directory` keeps workflow and agent file resolution in the
   session's directory while the run executes in the target.
2. Print `Follow from another terminal: workgraph --directory <directory>
   show-journal --follow`, without `--directory <directory>` when no
   directory was given.
3. On stop, report by exit code:
   - 0: the run reached END. Run `workgraph show-node <node>` for the node
     of the last progress line, with the same `--directory`, and relay its
     `handoff` section when it has one.
   - 2 (failure): the stopped node and the error line; then run
     `workgraph show-node <node>` with the same `--directory` and relay the
     stopped node's `stderr` section and the last lines of its `stdout`
     section; offer to run `workgraph resume` with the same `--directory`.
   - 4 (park): a stop line `parked at <node> from <sender>: <text>` marks the
     park of a steer node. Report the text, the sender, and the review
     material, then offer to run `workgraph resume` with the same
     `--directory`, and ask for no decision. Add `--instruction` when the user
     gives one. Every other park is the park of a gate node: report the gate
     question, the decisions of the `decisions:` line, and the review material,
     then ask the user for one of these decisions. When
     the first line of the review material is a
     GitHub issue link (`https://github.com/<owner>/<repo>/issues/<number>`)
     or issue comment link (the same with `#issuecomment-<id>`), and its
     optional second line is `sha256 <hex>`, it points at a specification or
     an implementation plan. The heading of the linked text identifies which
     one it is: `## Specification` or `## Implementation Plan`. Read the
     linked text with `gh api repos/<owner>/<repo>/issues/<number> --jq .body`
     for an issue link, and
     `gh api repos/<owner>/<repo>/issues/comments/<id> --jq .body` for a
     comment link. For a specification, print the link, then:

     - its `Semver category` line;
     - its `Summary` line;
     - its `Desired behavior` in full;
     - every `Acceptance criteria` line;
     - its `Open choices`;
     - every `Out of scope` item.

     For a plan, print the link, then:

     - its `Goal` line;
     - its `Approach` sentences;
     - its `Specification:` line;
     - per task, the commit summary from the `### Task <n>:` heading, the
       `criteria:` line, and the `tests:` line.

     After a decision marked `(--feedback)`, print the same fields of the
     revision again in full, not a diff.

     The user may discuss the review material over several turns; never
     decide in their place. For a decision marked `(--feedback)`, draft the
     feedback from the changes the user asked for, show the draft, and wait for
     the user's confirmation before running
     `workgraph resume --decision <name> --feedback "<text>"`. For every other
     decision, run `workgraph resume --decision <name>` and draft no feedback.
     Use the same `--directory`.
   - 5 (budget stop): the stop line `budget at <node>` and the error line
     that names the budget. For a limit, offer to run `workgraph resume` with
     `--add budget.<limit>=<amount>`. For a visit budget, offer
     `workgraph resume --add <node>.budget.visits=<count>` or
     `workgraph resume --set <node>.visits=0`. Use the same `--directory`.
   - 130 (interrupted): report the interrupted node and offer to run
     `workgraph resume` with the same `--directory`.
   - 1: the error line. A resume can exit 1 with one error line per budget,
     `the run is at or past its <soft time|hard time|cost> limit of <n>
     <s|USD>; pass --add budget.<limit>=<duration|usd> to resume` or
     `the visit count of node '<node>' is at or past its visit budget of <n>;
     pass --add <node>.budget.visits=<count> or --set <node>.visits=<count> to
     resume`. Report each error line and offer to run `workgraph resume` with
     one option per line and the same `--directory`:
     `--add budget.<limit>=<amount>` for a limit, and
     `--add <node>.budget.visits=<count>` or `--set <node>.visits=0` for a
     visit budget.
     When the error line is `a run is stopped at <node>; resume it, or pass
     --discard to start a new run`, relay it. Offer
     `workgraph run --discard <workflow> "<input>"` or `workgraph resume`,
     both with the same `--directory`. Run the chosen command as step 1 or
     step 4 states. When `workgraph run` prints a `malformed run state at
     <path>: <reason>` error line, relay it and offer
     `workgraph run --discard <workflow> "<input>"`, with the same
     `--directory`. Run it as step 1 states.
     When the error line is `<workflow>: the workflow declares no node
     '<node>', which the stopped run needs; restore the node in the workflow
     file`, the run is resumable after the user restores the node. Relay the
     line and offer `workgraph resume` with the same `--directory` after the
     restore. Run it as step 4 states.
     Every other error line means nothing is resumable.

   At exit codes 2, 4, 5, and 130, tell the user that the resume you
   offer or ask for can carry an instruction to the node the resume enters.
   When the user gives an instruction, draft the text, show the draft, and
   wait for the user's confirmation. Then add `--instruction "<text>"` to
   the resume command, every decision command included. When the user gives
   no instruction, run the resume command as the exit code states.
4. Run every resume like the run: launch it in the background, poll the
   shell session in Codex, relay no progress lines, and report its stop by
   exit code as step 3 states.

After the follow line, write to the chat only when the run stops or the
user asks a question about the run.

Answer a question about the run from the background command's output. When
that output does not answer it, run `workgraph status`,
`workgraph show-journal`, or `workgraph show-node <node>` with the same
`--directory`.

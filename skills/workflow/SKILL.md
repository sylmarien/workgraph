---
name: workflow
description: >
  Start a workgraph run and report its stops. Use when the user invokes
  /workflow in Claude Code or $workflow in Codex with a workflow name,
  an optional directory, and run input.
---
If `workgraph` is not on `PATH`, run the plugin's `install` skill first.

Arguments: the first is the workflow name. If the second names an existing
directory, pass it as `--directory`. Everything remaining is the run input,
passed verbatim as one argument.

1. Launch the run in the background:
   `workgraph run <workflow> "<input>"`, with
   `--directory <directory>` before `run` when a directory was given.
   In Claude Code, set the Bash tool's `timeout` to its maximum,
   `7200000`. Claude Code stops a background command at its `timeout`.
   In Codex, request that the shell tool run outside the sandbox so nested
   agent harnesses can write to their homes. Do this for every resume too.
   Keep the shell tool's session ID and poll it for output and the exit code
   until the process stops.
   Never cd: `--directory` keeps workflow and agent file resolution in the
   session's directory while the run executes in the target.
2. Print `Follow from another terminal: workgraph --directory <directory>
   show-journal --follow`, without `--directory <directory>` when no
   directory was given.
3. On stop, report by exit code:
   - 0: the run reached END.
   - 2 (failure) or 3 (escalation): the stopped node and the error line;
     then run `workgraph show-node <node>` with the same `--directory` and
     relay, on failure, the stopped node's `stderr` section and the last
     lines of its `stdout` section, or, on escalation, the `outcome` and
     `handoff` sections of the node of the last progress line; offer to run
     `workgraph resume` with the same `--directory`.
   - 4 (park): the gate question and the review material, then ask the
     user for a decision. When the first line of the review material is a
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

     After a reject, print the same fields of the revision again in full, not
     a diff.

     The user may discuss the review material over several turns; never
     decide in their place. On accept, run
     `workgraph resume --decision accept`. On reject, draft the feedback
     from the changes the user asked for, show the draft, and wait for the
     user's confirmation before running
     `workgraph resume --decision reject --feedback "<text>"`. Use the same
     `--directory`.
   - 5 (budget stop): the stop line `budget at <node>` and the error line
     that names the limit; offer to run `workgraph resume` with a grant,
     `--add-time <duration>` or `--add-cost <usd>`, and the same
     `--directory`.
   - 130 (interrupted): when Claude Code reports that it stopped the
     command at its background time limit, run `workgraph resume` with the
     same `--directory` without asking, as step 4 states. The resume
     continues the run, so the notice's advice against a restart does not
     apply. Otherwise, report the interrupted node and offer to run
     `workgraph resume` with the same `--directory`.
   - 1: the error line. A resume can exit 1 with the error line
     `the run is at or past its <soft|hard> time limit of <n> s; pass
     --add-time to resume`, including the automatic resume after a
     background time limit. Report the error line and offer to run
     `workgraph resume --add-time <duration>` with the same `--directory`.
     When the error line is `a run is stopped at <node>; resume it, or pass
     --discard to start a new run`, relay it. Offer
     `workgraph run --discard <workflow> "<input>"` or `workgraph resume`,
     both with the same `--directory`. Run the chosen command as step 1 or
     step 4 states. When `workgraph run` prints a `malformed run state at
     <path>: <reason>` error line, relay it and offer
     `workgraph run --discard <workflow> "<input>"`, with the same
     `--directory`. Run it as step 1 states.
     Every other error line means nothing is resumable.

   At exit codes 2, 3, 4, 5, and 130, tell the user that the resume you
   offer or ask for can carry an instruction to the node the resume enters.
   When the user gives an instruction, draft the text, show the draft, and
   wait for the user's confirmation. Then add `--instruction "<text>"` to
   the resume command, `--decision accept` and
   `--decision reject --feedback "<text>"` included. The automatic resume
   after a background time limit carries no instruction. When the user gives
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

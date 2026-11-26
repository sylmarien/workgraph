# Take-over of a Claude Code agent session

This file answers the questions of issue #491. It states how the Claude Code
CLI opens an interactive session on the agent session of a workgraph spawn, and
what a later `claude -p --resume <session>` gets.

## Method

- Date of the research: 2026-11-26.
- Installed CLI: `claude --version` prints `2.1.332 (Claude Code)`.
- Sources: the official documentation at `code.claude.com/docs`, the official
  changelog, and the output of `claude --help` and of the `--help` of its
  subcommands.
- The research started no agent session and sent no prompt.
- The section "Observed on disk" of question 6 lists file names and key names
  under `~/.claude`. It quotes no conversation content.
- A statement marked **Open** has no answer in the sources. Question 8 lists
  every open fact as one question for a live check.

The spawn argv that this file refers to is the argv of `build_argv` in
`src/workgraph/harness/claude.py`:

```
claude -p --output-format stream-json --verbose --forward-subagent-text
  --json-schema <schema> --agents <json> --agent <name>
  --permission-mode dontAsk --disallowedTools ScheduleWakeup,Monitor
  --model <model> --effort <effort> --settings <json>
  [--allowedTools <tools>] [--resume <session>]
```

## 1. The command, and the spawn arguments it accepts

`claude --resume <session-id>` without `-p` opens an interactive session on a
stored session. `-r` is the short form.

- The table of [Resume a session][sessions-resume] lists
  `claude --resume <session-id>`. `claude --help` prints
  `-r, --resume [value]  Resume a conversation by session ID or name, or pick
  from a list`.
- A session that `claude -p` created is absent from the session picker and from
  `claude --continue`. The documentation states: "You can still resume one by
  passing its session ID to `claude --resume <session-id>`"
  ([sessions][sessions-picker]).
- The changelog names this path. Version 2.1.267 "Fixed a prompt-cache break
  when a print-mode (`-p`) conversation is resumed interactively"
  ([changelog][changelog]).
- `claude --resume <transcript-path>` takes the absolute path of the `.jsonl`
  transcript file in place of the ID ([sessions][sessions-resume]).
- The command works from any directory. Claude Code searches the current
  project directory and its git worktrees first, then every other project on
  the machine. It reports `No conversation found with session ID: <session-id>`
  when no stored session matches ([sessions][sessions-by-id]).
- An interactive session shows the workspace trust dialog for a directory that
  is not trusted. A `claude -p` session never shows it
  ([permissions][permissions-trust]).

The spawn must end before the interactive session starts. Two processes that
resume one session write to one transcript, and "messages from one of them can
be missing" at a later resume ([sessions][sessions-branch]). The sources
describe no lock for a plain `claude --resume`.

A spawn that SIGTERM stops exits with code 143 and leaves its turn unfinished.
SIGINT ends the turn in progress instead. On resume, "Claude Code leaves the
interrupted turn as it is, and your next prompt drives the conversation"
([headless][headless-sigterm]). `CLAUDE_CODE_RESUME_INTERRUPTED_TURN=1` makes a
resume continue the interrupted turn. The documentation describes that
variable for SDK mode ([env-vars][env-vars]).

The interactive session accepts these arguments of the spawn. The source of
each row is `claude --help` unless the row names another one.

| Argument of the spawn | Interactive session |
| :- | :- |
| `-p` | Removed. It selects the non-interactive run. |
| `--output-format stream-json` | Print only: "only works with --print". |
| `--forward-subagent-text` | Print only: "only works with --print and --output-format=stream-json". |
| `--json-schema <schema>` | Print only: "only works with --print". |
| `--verbose` | Accepted. It overrides the verbose setting. |
| `--agents <json>` | Accepted as inline JSON. An interactive session refuses a file path ([sub-agents][subagents-scope]). |
| `--agent <name>` | Accepted. |
| `--permission-mode <mode>` | Accepted. |
| `--model <model>`, `--effort <effort>` | Accepted. |
| `--allowedTools`, `--disallowedTools` | Accepted. |
| `--settings <json>` | Accepted. |
| `--resume <session>` | Accepted. |

**Open:** the sources do not say whether an interactive `claude` rejects or
ignores a print-only flag.

## 2. The session ID

The interactive session keeps the session ID.

- `claude --help` describes `--fork-session` as "When resuming, create a new
  session ID instead of reusing the original (use with --resume or
  --continue)". A resume without that flag reuses the original ID.
- "Sessions created with `/branch` or `--fork-session` get their own session
  IDs" ([sessions][sessions-picker-keys]).

Three commands inside the interactive session leave the session. The turns
that follow them land in another session, and a later
`claude -p --resume <session>` does not hold them.

- `/clear` starts a new session and saves the previous one
  ([sessions][sessions-context]).
- `/branch` copies the transcript and switches the process to the copy. The
  copy has a new session ID ([sessions][sessions-branch]).
- `/resume` switches to another session ([sessions][sessions-resume]).

`/cd` moves the session to the project storage of the new directory
([sessions][sessions-other-projects]). A resume by ID still finds it
([sessions][sessions-by-id]).

No sentence of the sources states the ID rule for the specific case of a `-p`
session that an interactive session resumes. Question 8 keeps a confirmation.

## 3. What the interactive session keeps from the spawn

[What a resumed session restores][sessions-restores] and
[Flags to pass again when you resume][sessions-flags] hold the rules.

| Setting | Interactive session without the spawn's flag | Override |
| :- | :- | :- |
| Agent | Restored when Claude Code finds an agent of that name. An agent from `--agents` is not stored, so Claude Code does not find it. | `--agents <json> --agent <name>` |
| Model | Restored from the session, with exceptions. | `--model`, `ANTHROPIC_MODEL` |
| Effort | Not restored. The user's configuration applies. | `--effort` |
| Permission mode | Restored: `dontAsk`. | `--permission-mode` |
| Allowed and disallowed tools | Not restored. The settings files apply. | `--allowedTools`, `--disallowedTools` |
| `--settings` value | Not restored. | `--settings` |

### Agent

"A session started with `--agent` or the `agent` setting continues as that
agent, keeping its tool restrictions and model." Claude Code looks for the
agent in the original directory of the session, when that workspace is
trusted, and then in the directory of the resume
([sessions][sessions-restores]).

An agent that `--agents` defines exists "only for that session" and is not
"saved to disk" ([sub-agents][subagents-scope]). workgraph defines the agent
of every spawn with `--agents`. An interactive resume without `--agents`
therefore finds no agent of that name. The session then "resumes with the
default tools" and shows the warning
[Session agent no longer available][errors-agent]. The warning repeats on each
resume.

The system prompt has its own rule. Claude Code builds the system prompt on
the first request of a conversation and records it in the session. "Until the
conversation is compacted, every later request uses that recorded prompt,
including after you return to the conversation with `--resume` or
`--continue`" ([cli-reference][cli-system-prompt]). The prompt of the agent
replaces the default system prompt in a session that runs with `--agent`
([sub-agents][subagents-agent-flag]). The interactive session therefore keeps
the agent prompt of the first spawn until a compaction.

**Open:** the warning text says "Continuing with the default tools and system
prompt". The recorded-prompt rule says the recorded prompt stays. The sources
do not reconcile the two for an agent that Claude Code does not find.

**Open:** the sources do not say whether `--agents <json>` alone, without
`--agent <name>`, restores the agent of the session.

### Model

"A session you resume with `claude --resume` or `--continue` keeps the model it
was saved on." The exceptions follow the priority order of a new session: an
alias variable such as `ANTHROPIC_DEFAULT_OPUS_MODEL`, `ANTHROPIC_DEFAULT_MODEL`
under its conditions, a retired or excluded model, a provider with deployment
IDs, and a `model` setting of `haiku` or `opusplan`. `--model` and
`ANTHROPIC_MODEL` select another model ([model-config][model-resume]).

### Effort

The list of restored state holds no effort level
([sessions][sessions-restores]). `--effort` "doesn't persist"
([cli-reference][cli-flags]). Claude Code resolves the effort level in this
order: the `CLAUDE_CODE_EFFORT_LEVEL` variable, a level picked in the session,
`--effort`, the settings (`modelSettings`, `effortLevel`), and the default of
the model ([model-config][model-effort]). An interactive session without
`--effort` therefore runs at the level of the user's configuration.

**Open:** no sentence states this for a resumed session. Question 8 keeps a
confirmation.

### Permission mode

A terminal resume by session ID "restores the permission mode the session was
in", except in the cases of a table ([sessions][sessions-permission-mode]).
The table has rows for `bypassPermissions`, `plan`, `auto`, and Manual. It has
no row for `dontAsk`, so the general rule applies and the session starts in
`dontAsk`.

In `dontAsk`, "Claude Code auto-denies every tool call that would otherwise
prompt you", and it denies `AskUserQuestion`
([permission-modes][modes-dontask]). `dontAsk` "never appears in the cycle" of
`Shift+Tab` ([permission-modes][modes-switch]). A take-over session that keeps
`dontAsk` denies calls instead of asking the human.

### Allowed tools and the other flags

Claude Code does not restore `--tools`, `--allowedTools`, `--disallowedTools`,
`--settings`, `--mcp-config`, `--plugin-dir`, `--add-dir`, and
`--fallback-model` ([sessions][sessions-flags]). An interactive session without
them has these differences from the spawn:

- The allow rules of `--allowedTools` are absent. The permission rules of the
  settings files apply.
- `ScheduleWakeup` and `Monitor` are available again.
- `CLAUDE_CODE_DISABLE_BACKGROUND_TASKS` is unset, so background tasks are on.

### Which configuration "the user's configuration" is

`CLAUDE_CONFIG_DIR` overrides the configuration directory. "All settings,
session history, and plugins are stored under this path"
([env-vars][env-vars]). An interactive session that runs with the harness home
of the spawn in `CLAUDE_CONFIG_DIR` reads the settings of that harness home,
not the settings of `~/.claude`.

Two commands of the interactive session write to the user settings of that
configuration directory. `/model` writes `model` to `settings.json` unless the
human picks the model for one session ([model-config][model-new-session]).
`/effort` saves the level per model under `modelSettings` when the human
confirms with `Enter` ([model-config][model-effort]). A workgraph spawn passes
`--model` and `--effort`, and both flags override these settings.

## 4. The permission mode of the interactive session

`--permission-mode <mode>` gives the interactive session another permission
mode.

- A new session takes its mode from the first of these that applies: the flag
  `--permission-mode` or `--dangerously-skip-permissions`, then
  `permissions.defaultMode` in a settings file, then the built-in default
  ([permission-modes][modes-start]).
- The built-in default of an interactive terminal session is `auto` from
  version 2.1.283. Version 2.1.284 extends it to every plan and provider, and
  "`permissions.defaultMode` still overrides it" ([changelog][changelog]). The
  built-in default of `claude -p` is `default`.
- A session resumed by ID does not start as a new session. It starts in the
  restored mode, which is `dontAsk` for a workgraph spawn (question 3).
- "Pass `--permission-mode` or `--dangerously-skip-permissions` to override the
  restored mode" ([sessions][sessions-permission-mode]).
- `claude --help` lists the values `acceptEdits`, `auto`, `bypassPermissions`,
  `manual`, `dontAsk`, and `plan`. `default` is accepted too, and `manual` is
  its alias ([cli-reference][cli-flags]).
- `permissions.defaultMode` may sit in a settings file or in a `--settings`
  value. The values `auto` and `bypassPermissions` do not take effect in the
  project files `.claude/settings.json` and `.claude/settings.local.json`
  ([permission-modes][modes-start]).
- A mode that selects `auto` falls back to Manual when auto mode is not
  available to the session ([permission-modes][modes-start]).
- Inside the session, `Shift+Tab` cycles `default`, `acceptEdits`, and `plan`,
  then the optional modes ([permission-modes][modes-switch]).

**Open:** the sources state that `defaultMode` replaces a restored Manual mode.
They do not state whether `defaultMode` replaces a restored `dontAsk`. The flag
is the only documented override for that case.

## 5. The headless resume after the interactive session

The documentation says that the headless resume holds the turns of the
interactive session, under three conditions.

- Claude Code saves a session "continuously to local transcript files as you
  work" ([sessions][sessions-resume]).
- A resumed session restores the "Conversation history: the messages, tool
  calls, and results" ([sessions][sessions-restores]).
- `claude -p --resume <session-id>` sends a follow-up prompt to "an existing
  session" ([sessions][sessions-scripts]). The text sets no condition on how
  the session was created or last used.

The conditions:

1. The interactive session stayed in the session. `/clear`, `/branch`,
   `/resume`, and `--fork-session` leave it (question 2).
2. The interactive process ended before the headless resume starts. Two
   processes on one session lose messages ([sessions][sessions-branch]).
3. The installed version holds the fixes. Version 2.1.312 "Fixed a rare case
   where the first reply after resuming a session in the terminal could be
   missing the next time the session was resumed". Version 2.1.325 "Fixed
   recent turns sometimes going missing from a resumed session after Claude
   Code stopped without a clean exit" ([changelog][changelog]). The installed
   2.1.332 holds both.

After a compaction in the interactive session, the resume loads the summary of
the last compaction, the messages that the compaction left, and every later
message ([sessions][sessions-restores]).

The headless resume takes its settings as follows.

- Permission mode: "the permission mode a new `claude -p` run would start in"
  ([sessions][sessions-permission-mode]). The spawn passes
  `--permission-mode dontAsk`, so the mode of the interactive session has no
  effect. A session that ended in plan mode does not resume in plan mode when
  the run passes `--permission-mode`.
- Model: the model of the session, unless the run passes `--model`
  ([model-config][model-resume]). The spawn passes `--model`, so a model that
  the human picked with `/model` does not carry over.
- Agent, tools, and settings: the spawn passes them again.
- System prompt: the recorded prompt, until a compaction
  ([cli-reference][cli-system-prompt]).
- Cost: a resumed run "reports the conversation's whole total, earlier runs'
  spend included" in `total_cost_usd` ([headless][headless-pipe]). Claude Code
  "saves the session's totals to its transcript when the process exits
  normally and restores them when a later call resumes"
  ([cost-tracking][cost-accumulate]).

**Open:** the sources do not say whether the restored totals include the spend
of an interactive session. The cost that `read_result` computes for the
resumed spawn depends on it.

## 6. Where Claude Code stores the session

Claude Code stores the transcript as JSONL at
`<configuration directory>/projects/<project>/<session-id>.jsonl`
([sessions][sessions-stored]).

- The configuration directory is `~/.claude`, or the value of
  `CLAUDE_CONFIG_DIR` ([env-vars][env-vars]).
- `<project>` is the working directory path "with non-alphanumeric characters
  replaced by `-`". A name longer than 200 characters is cut to 200 characters
  and gets a hash of the full path.
- `CLAUDE_CODE_PROJECT_DIR_NAME`, set beside `CLAUDE_CONFIG_DIR`, replaces the
  derived name ([sessions][sessions-project-name]).
- The entry format "is internal to Claude Code and changes between versions".
- The retention is 30 days. `cleanupPeriodDays` changes it.

The session has more files under the same configuration directory
([claude-directory][claude-directory-cleanup]):

| Path | Content |
| :- | :- |
| `projects/<project>/<session>/subagents/` | Sub-agent transcripts |
| `projects/<project>/<session>/tool-results/` | Large tool outputs |
| `projects/<project>/<session>/mcp-tasks/` | State of running MCP tasks |
| `file-history/<session>/` | Snapshots of files before an edit |
| `sessions/` | One file per running session, removed when the session exits |
| `session-env/`, `tasks/` | Environment metadata and task lists |

### What a harness on the host must read

A spawn under sandboxing `"podman"` works in the real path of the target
directory, and its harness home is the destination of the home mount
(`docs/sandboxing.md`). The transcript therefore lies on the host at
`<source of the home mount>/projects/<project>/<session-id>.jsonl`, and
`<project>` derives from the real path of the target directory.

A `claude` process on the host finds that session when two things hold:

1. `CLAUDE_CONFIG_DIR` names the source of the home mount. No variable is
   needed when that source is `~/.claude`.
2. The process resumes by session ID. The documentation places every stored
   session under the `projects/` directory of the configuration directory in
   use ([agent-sdk sessions][sdk-across-hosts]). `docs/sandboxing.md` records
   that a resume in another harness home finds no session.

A process that runs in the real path of the target directory derives the same
`<project>` name as the spawn. The lookup then matches in its first step.

With `CLAUDE_CONFIG_DIR` set, the interactive session also takes these from
that harness home:

- The settings and the plugins ([env-vars][env-vars]).
- The login. On Linux, Claude Code keeps `.credentials.json` under the
  directory that `CLAUDE_CONFIG_DIR` names ([authentication][auth-credentials]).
- `.claude.json`, which Claude Code writes when the human trusts a project
  folder ([claude-directory][claude-directory]).

The documentation gives two other ways to reach a session file.

- `claude --resume <transcript-path>` resumes "the session stored in the
  `.jsonl` transcript file at that absolute path"
  ([sessions][sessions-resume]).
- A copy of the file "inside any directory under `~/.claude/projects/`" makes
  the session resumable in that configuration directory
  ([agent-sdk sessions][sdk-across-hosts]). A hand-back then needs the copy in
  the other direction.

**Open:** the sources do not say where a session that `--resume
<transcript-path>` opens from another configuration directory writes its new
turns.

### Observed on disk

`~/.claude` of this machine, written by versions up to 2.1.332, matches the
documentation.

- `projects/<project>/` holds `<session-id>.jsonl` files, `<session-id>/`
  directories, and `memory/`.
- `sessions/` holds `<pid>.json` files with the keys `pid`, `sessionId`, `cwd`,
  `kind`, `entrypoint`, `status`, `version`, and `messagingSocketPath`.
- A transcript holds message entries of the types `user`, `assistant`,
  `system`, and `attachment`. Each one carries `sessionId`, `cwd`, `entrypoint`,
  and `version`.
- A transcript also holds metadata entries. Their types include
  `permission-mode`, `agent-setting`, `agent-name`, `mode`, `cost-state`,
  `custom-title`, and `ai-title`.
- The `permissionMode` values found are `auto`, `default`, and `dontAsk`. The
  `entrypoint` values found are `cli`, `sdk-cli`, and `orca`.

These names are not documented, and they can change with any release.

## 7. Steering a headless session while it runs

Claude Code documents three ways to send a message to a running `claude -p`
process. None of them attaches an interactive terminal to that process.

### Streaming input

`--input-format stream-json` makes a `-p` run read user messages from stdin
while it runs. `claude --help` describes the value as "realtime streaming
input" and marks the flag "only works with --print". `--replay-user-messages`
echoes the messages on stdout.

The Agent SDK documentation describes the behavior
([streaming input][sdk-streaming]):

- "Streaming input keeps an Agent SDK session open so your application can
  send it more than one message while it runs."
- "A message you send during tool calls reaches Claude after those tool calls
  finish." When the turn ends first, Claude starts a new turn for the message.
- `interrupt()` stops a response and keeps the session open. The interrupted
  response ends with an `error_during_execution` result.
- A session with streaming input can switch the model or the permission mode
  while it runs.

Only the process that holds the stdin of the spawn can send. That process is
workgraph. The spawn must start with the flag, and today workgraph writes the
prompt as text on stdin.

**Open:** the CLI documentation gives no line format for stdin. The SDK
reference types the message as `SDKUserMessage`.

### Cross-session messaging

Another Claude Code session of the same operating-system user sends a message
with its `SendMessage` tool. The feature requires version 2.1.224 or later
([cross-session messaging][xsession-availability]).

- "Claude Code binds an inbox socket for a `claude -p` session like an
  interactive one, so a long-running `-p` worker can receive messages". A
  session in bare mode binds none ([cross-session messaging][xsession-p]).
- "A session inside a container and a session on the host can't reach each
  other" ([cross-session messaging][xsession-machines]). This rules out a spawn
  under sandboxing `"podman"`.
- The receiving Claude learns that the message "came from another session, not
  from you". The message cannot approve anything, and a command in its text
  does not run ([cross-session messaging][xsession-treats]).
- `crossSessionInbound` selects `accept`, `hold`, or `refuse`. Without a value,
  a receiving session in `dontAsk` gets each message, unless the sender
  bypasses permission prompts. A `-p` session drops a held message after five
  minutes by default ([cross-session messaging][xsession-inbound]).
- Claude Code exports the socket path as `CLAUDE_CODE_MESSAGING_SOCKET`. The
  documentation describes a script that posts to the socket of its own session
  ([cross-session messaging][xsession-socket]).

**Open:** the documentation gives the auth line of the socket protocol and no
format for the message line.

### Channels

A channel is an MCP server that pushes events into a running session. The
session opts in with `--channels` ([channels][channels]).

- Channels run with `-p`: "When you run channels in non-interactive mode with
  `-p`, tools that need terminal input, such as multiple-choice questions and
  plan mode approval, are disabled".
- Channels are a research preview. They need a claude.ai login or a Console API
  key. `--channels` accepts only plugins of an allowlist, and
  `--dangerously-load-development-channels` loads another server.
- `claude --help` of 2.1.332 lists neither flag. The documentation states that
  the flags work without being listed.

### What does not apply to a `-p` spawn

- Background sessions. `claude attach <id>` opens a running background session
  in a terminal, and `claude --resume <session> "<prompt>"` sends a prompt to
  it ([sessions][sessions-background]). Claude Code "rejects `--bg` combined
  with `-p`" ([agent view][agent-view-shell]), so a background session has no
  stream-json output and no `--json-schema` result.
- Remote Control. It starts with `claude remote-control`,
  `claude --remote-control`, or `/remote-control`
  ([remote control][remote-control]). `claude --help` describes
  `--remote-control` as "Start an interactive session with Remote Control
  enabled". The sources name no `-p` form.
- Signals. SIGINT ends the turn in progress, and SIGTERM ends the process
  ([headless][headless-sigterm]). Neither sends a message.

## 8. Facts that a live check must answer

Each question needs a running harness. The spawn in each question is a
`claude -p` run with the argv of `build_argv`.

1. Does `claude --resume <session>` in a terminal keep the session ID of the
   spawn, so that a following `claude -p --resume <session>
   --output-format stream-json` reports the same `session_id` and appends to
   the same transcript file? The documentation says yes (question 2).
2. In which permission mode does `claude --resume <session>` start without
   `--permission-mode`, given that the spawn ran with
   `--permission-mode dontAsk`?
3. Does `permissions.defaultMode`, in a settings file or in `--settings`,
   replace a restored `dontAsk`?
4. Without `--agents`, does `claude --resume <session>` show the warning
   `This session was running agent '<name>', which is no longer available`,
   and which system prompt does the session send: the recorded agent prompt or
   the default one?
5. Does `claude --resume <session> --agents <json>` restore the agent of the
   session without `--agent <name>`?
6. At which effort level does `claude --resume <session>` run without
   `--effort`: the level of the spawn or the level of the configuration?
7. Does an interactive `claude` reject or ignore the print-only flags
   `--output-format`, `--json-schema`, and `--forward-subagent-text`?
8. Does `claude -p --resume <session>` after the interactive session hold
   every interactive turn, the first reply included, and does it still hold
   them after a `/compact` in the interactive session? The documentation says
   yes (question 5).
9. Does `total_cost_usd` of the first headless result after the interactive
   session include the spend of the interactive session?
10. Does `claude --resume <session>` refuse, warn, or start while the spawn of
    that session still runs?
11. After SIGINT or SIGTERM stops a spawn in the middle of a turn, what does
    the interactive session show for that turn, and does it wait for the
    prompt of the human?
12. With `CLAUDE_CONFIG_DIR` set to the source of the home mount, does a
    `claude --resume <session>` on the host find the session that a spawn in a
    container wrote, and can it append to that transcript file?
13. Does `claude --resume <transcript-path>` from another configuration
    directory write its new turns to the file at that path?
14. Does the interactive session show the workspace trust dialog when the
    harness home has no trust record for the target directory?
15. Which line format does `claude -p --input-format stream-json` read on
    stdin, does a `--json-schema` run emit one result per turn, and when does
    the process exit?
16. Does a message from another session reach a spawn that runs with the argv
    of `build_argv`, and which stream-json event shows it?

[sessions-resume]: https://code.claude.com/docs/en/sessions#resume-a-session
[sessions-background]: https://code.claude.com/docs/en/sessions#resume-a-running-background-session
[sessions-restores]: https://code.claude.com/docs/en/sessions#what-a-resumed-session-restores
[sessions-flags]: https://code.claude.com/docs/en/sessions#flags-to-pass-again-when-you-resume
[sessions-permission-mode]: https://code.claude.com/docs/en/sessions#permission-mode-on-resume
[sessions-picker]: https://code.claude.com/docs/en/sessions#where-the-session-picker-looks
[sessions-other-projects]: https://code.claude.com/docs/en/sessions#sessions-in-other-worktrees-and-projects
[sessions-by-id]: https://code.claude.com/docs/en/sessions#resume-by-session-id-or-name
[sessions-picker-keys]: https://code.claude.com/docs/en/sessions#use-the-session-picker
[sessions-branch]: https://code.claude.com/docs/en/sessions#branch-a-session
[sessions-context]: https://code.claude.com/docs/en/sessions#manage-context-within-a-session
[sessions-scripts]: https://code.claude.com/docs/en/sessions#access-conversations-from-scripts
[sessions-stored]: https://code.claude.com/docs/en/sessions#where-transcripts-are-stored
[sessions-project-name]: https://code.claude.com/docs/en/sessions#name-the-project-directory-yourself
[cli-flags]: https://code.claude.com/docs/en/cli-reference#cli-flags
[cli-system-prompt]: https://code.claude.com/docs/en/cli-reference#system-prompt-flags-in-resumed-conversations
[model-resume]: https://code.claude.com/docs/en/model-config#which-model-a-resumed-session-uses
[model-new-session]: https://code.claude.com/docs/en/model-config#a-new-session-starts-on-a-different-model-than-you-picked
[model-effort]: https://code.claude.com/docs/en/model-config#adjust-effort-level
[modes-start]: https://code.claude.com/docs/en/permission-modes#which-mode-a-session-starts-in
[modes-switch]: https://code.claude.com/docs/en/permission-modes#switch-permission-modes
[modes-dontask]: https://code.claude.com/docs/en/permission-modes#allow-only-pre-approved-tools-with-dontask-mode
[permissions-trust]: https://code.claude.com/docs/en/permissions#project-allow-rules-and-workspace-trust
[subagents-scope]: https://code.claude.com/docs/en/sub-agents#choose-the-subagent-scope
[subagents-agent-flag]: https://code.claude.com/docs/en/sub-agents#invoke-subagents-explicitly
[errors-agent]: https://code.claude.com/docs/en/errors#session-agent-no-longer-available
[headless-sigterm]: https://code.claude.com/docs/en/headless#stop-a-run-with-sigterm
[headless-pipe]: https://code.claude.com/docs/en/headless#pipe-data-through-claude
[cost-accumulate]: https://code.claude.com/docs/en/agent-sdk/cost-tracking#accumulate-costs-across-multiple-calls
[env-vars]: https://code.claude.com/docs/en/env-vars
[auth-credentials]: https://code.claude.com/docs/en/authentication#credential-management
[claude-directory]: https://code.claude.com/docs/en/claude-directory
[claude-directory-cleanup]: https://code.claude.com/docs/en/claude-directory#cleaned-up-automatically
[sdk-across-hosts]: https://code.claude.com/docs/en/agent-sdk/sessions#resume-across-hosts
[sdk-streaming]: https://code.claude.com/docs/en/agent-sdk/streaming-vs-single-mode
[xsession-availability]: https://code.claude.com/docs/en/cross-session-messaging#availability
[xsession-p]: https://code.claude.com/docs/en/cross-session-messaging#non-interactive-sessions
[xsession-machines]: https://code.claude.com/docs/en/cross-session-messaging#message-sessions-on-other-machines
[xsession-treats]: https://code.claude.com/docs/en/cross-session-messaging#how-a-session-treats-an-incoming-message
[xsession-inbound]: https://code.claude.com/docs/en/cross-session-messaging#control-inbound-messages
[xsession-socket]: https://code.claude.com/docs/en/cross-session-messaging#the-sessions-inbox-socket
[channels]: https://code.claude.com/docs/en/channels
[agent-view-shell]: https://code.claude.com/docs/en/agent-view#dispatch-an-agent-from-your-shell
[remote-control]: https://code.claude.com/docs/en/remote-control
[changelog]: https://github.com/anthropics/claude-code/blob/main/CHANGELOG.md

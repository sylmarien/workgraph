# Take-over of a Pi agent session

Research for issue #493, part of the wayfinder map #490. The note answers how
the Pi CLI opens an interactive session on the agent session of a workgraph
spawn, and what a later headless resume of that session gets.

## Sources and method

- Installed CLI: `pi --version` prints `1.6.0`. The package is
  `@earendil-works/pi-coding-agent` 1.6.0, installed under
  `~/.pi/agent/install/releases/1.6.0/node_modules/@earendil-works/pi-coding-agent/`
  (named `<package>` below). Its `package.json` names the repository
  `https://github.com/earendil-works/pi`, directory `packages/coding-agent`.
- Documentation: the files under `<package>/docs/`. The same files are in the
  repository at the tag `v1.6.0` under
  `https://github.com/earendil-works/pi/blob/v1.6.0/packages/coding-agent/docs/`.
  The note cites them as `docs/<file>`.
- Source: the TypeScript files of the tag `v1.6.0` under
  `https://github.com/earendil-works/pi/blob/v1.6.0/packages/coding-agent/src/`.
  The note cites them as `src/<file>` with line numbers of that tag. The
  compiled files under `<package>/dist/` hold the same logic.
- Changelog: `<package>/CHANGELOG.md`.
- CLI output: `pi --help`, and the `--help` of `pi auth`, `pi mcp`,
  `pi update`, and `pi config`.
- Disk: the directory names and file names under `~/.pi/agent/sessions/` and
  `~/.workgraph/pi-home/sessions/`, and the entry types and key names of one
  session file. The note quotes no conversation content.

No agent session was started and no prompt was sent. Each answer states whether
it comes from the documentation or from the source. An answer that comes from
the source alone is not observed behavior. Section 7 lists what a live check
must confirm.

## 1. The command that opens an interactive session

`pi --session <session>` opens the interactive terminal UI on an existing
session when all of these hold:

- stdin and stdout are terminals;
- the argv holds no `--print`, no `--mode json`, and no `--mode rpc`.

Sources: `pi --help` ("`--session <path|id>` Open a session by file path or
full/partial ID"), `docs/cli.md` section "Invocation and output", and
`resolveAppMode` in `src/main.ts` line 109.

Pi has no subcommand for a resume. The session flags are the only entry points
(`docs/cli.md` section "Sessions"):

| Flag | Behavior | Fit for a take-over |
|---|---|---|
| `--session <path\|id>` | Opens the session with that ID or file path. Exits with `No session found matching '<arg>'` when none matches. | Yes |
| `--session-id <id>` | Opens the session of the current directory with that exact ID. Creates a new session with that ID when none exists, with a warning on stderr. | It can create an empty session silently. |
| `--resume`, `-r` | Opens the session picker. | The human must pick the session. |
| `--continue`, `-c` | Opens the most recent session of the current directory. | It names no session ID. |
| `--fork <path\|id>` | Copies the session into a new session with a new ID. | No. It leaves the agent session. |

### How `--session <id>` finds the session

`resolveSessionPath` in `src/main.ts` line 293 applies these steps in order:

1. An argument that holds `/` or `\`, or that ends with `.jsonl`, is a file
   path. Pi opens that file.
2. Pi looks for the exact ID in the session directory of the current working
   directory.
3. Pi looks for an ID with that prefix in the same directory.
4. Pi looks in every session directory under `<harness home>/sessions/`. A
   match there is a session of another working directory. Pi prints
   `Session found in different project: <cwd>` and asks
   `Fork this session into current directory? [y/N]`. The answer `y` creates a
   new session with a new ID. Any other answer exits with status 0.
   (`createSessionManager` in `src/main.ts` lines 440 to 448.)

The interactive Pi process must therefore start in the working directory of the
spawn, or it must receive the path of the session file. Otherwise Pi does not
open the agent session itself.

Pi runs an opened session in the working directory that the session header
stores, not in the current directory (`docs/sessions.md` section "Continue or
switch sessions"; `src/main.ts` line 942). When that directory does not exist,
interactive mode asks for `Continue`, `Fork`, or `Cancel`, and the other modes
exit with an error (`docs/sessions.md`; `src/main.ts` line 739).

### Which arguments of the spawn it accepts

Pi parses the same options in every mode. `docs/cli-integration.md` states:
"CLI options still select the working directory, model, tools, resources, and
session persistence independently of the mode." `src/main.ts` passes the parsed
flags to the session before it selects the mode (lines 857 and 1029 to 1048).

| Argument of the spawn | Interactive session |
|---|---|
| `--mode json` | Must be dropped. It selects the JSON event stream. |
| `--model <model>` | Accepted. |
| `--thinking <effort>` | Accepted. |
| `--system-prompt <prompt>` | Accepted. |
| `--append-system-prompt <text>` | Accepted. |
| `--no-tools`, `--tools <tools>` | Accepted. |
| `--session <session>` | Accepted. It selects the session. |
| Prompt on stdin | Must be dropped. Piped stdin selects print mode. A positional argument is the first prompt of the interactive session. Without one, the terminal UI waits for input. |

## 2. The session ID

The interactive session keeps the session ID. This comes from the source.
`SessionManager.open` loads the file, and `_loadEntries` takes the ID from the
session header (`src/core/session-manager.ts` lines 1784 and 1098). Each new
entry is appended to the same file (`_persist`, line 1180).

The session continues under a new ID in these cases:

- The human answers `y` to the fork question of section 1, step 4.
- The human chooses `Fork` when the stored working directory is missing
  (`docs/sessions.md`).
- The human runs `/new`, `/fork`, `/clone`, `/resume`, or `/import` inside the
  interactive session. Each one leaves the session or creates another one
  (`docs/slash-commands.md`; `docs/sessions.md` section "Choose how to
  branch").

`/tree` stays in the same session file and keeps the ID (`docs/sessions.md`).
`/session` shows the session file and the ID of the running interactive session
(`docs/sessions.md`).

## 3. The settings of the interactive session

The session file stores the system prompt, the tool declarations, the model,
and the thinking level. Pi restores only the model and the thinking level from
it. It takes the system prompt and the tools from the flags and the
configuration of the interactive process.

| Setting | With the flag | Without the flag |
|---|---|---|
| System prompt | The flags of the interactive process. | The default coding assistant prompt of Pi, or `SYSTEM.md` and `APPEND_SYSTEM.md` of the harness home or of a trusted project. The prompt of the spawn is replaced. |
| Model | The flag. | The model that the session recorded, when the interactive process has credentials for its provider. Otherwise the default model of the settings or of a provider, with the warning `Could not restore model <provider>/<id>. Using <provider>/<id>`. |
| Thinking level | The flag. | The latest thinking level that the session recorded, clamped to the model. |
| Tools | The flags. | The `defaultTools` setting, or `read`, `bash`, `edit`, and `write`. The tool selection of the spawn is not restored. |

### System prompt

Pi builds the prompt of a process from its own inputs: `--system-prompt` or a
discovered `SYSTEM.md`, `--append-system-prompt` or a discovered
`APPEND_SYSTEM.md`, the context files, the skills, the tools, and the working
directory (`_rebuildSystemPrompt` in `src/core/agent-session.ts` line 1798;
`buildSystemPromptSections` in `src/core/system-prompt.ts` line 128;
`docs/configuration.md`).

The session file records the prompt as system messages with named sections.
`docs/session-format.md` section "SessionMessageEntry" states: "the first
request of a session persists one with every prompt section and tool
declaration, and later changes persist as system messages that patch
`sections` by name (`null` removes one) and list
`toolsAdded`/`toolsRemoved`." A session file of a workgraph spawn under
`~/.workgraph/pi-home/sessions/` holds one leading system message with the
sections `preamble`, `addendum`, `project_context`, and `cwd`. `preamble`
holds the text of `--system-prompt`, and `addendum` holds the text of
`--append-system-prompt` (`src/core/system-prompt.ts` lines 153 and 171).

At the start of each run, Pi compares the sections of the process with the
sections that the session currently holds. It appends a system message with the
difference when they differ (`_prepareRun` and `_preparePromptAndToolLoadout`
in `src/core/agent-session.ts` lines 2011 and 1836; `diffSystemPromptSections`
in `src/core/system-prompt.ts` line 216). Two consequences follow from the
source:

- An interactive process with the `--system-prompt` and
  `--append-system-prompt` of the spawn changes no `preamble` and no
  `addendum`. The `addendum` is the outcome instruction of workgraph, so the
  model keeps the instruction to end with the outcome JSON during the
  interactive session.
- An interactive process without these flags appends a system message at the
  first prompt of the human. It replaces `preamble` with the default prompt of
  Pi, adds the sections `tools`, `rules`, and `docs`, and removes `addendum`.
  The later resumed spawn of workgraph passes the flags again, so Pi appends a
  system message that restores `preamble` and `addendum`.

The section `project_context` holds the context files that Pi discovers from
the working directory and the harness home. It can differ when the interactive
process uses another harness home.

### Model and thinking level

A new session records its model as a `model_change` entry and its thinking
level as a `thinking_level_change` entry (`src/core/sdk.ts` lines 443 to 452;
`docs/session-format.md`). On an existing session, `createAgentSession` uses
the flag when it is given. Otherwise it restores the recorded model when
`modelRuntime.hasConfiguredAuth` accepts its provider, and it restores the
recorded thinking level (`src/core/sdk.ts` lines 223 to 257).

`/model` and `/thinking` in the interactive session append new entries. The
resumed spawn of workgraph passes `--model` and `--thinking`, so its flags
apply again.

### Tools

`createAgentSession` selects the tools from `--no-tools`, `--tools`, and the
`defaultTools` setting (`src/core/sdk.ts` line 282; `docs/settings.md`). It
reads no tool selection from the session.

Pi asks for no approval before a tool call and has no sandbox
(`docs/security.md`). An interactive session on the host therefore runs its
tools with the permissions of the human, also when the spawn ran in a
container.

### Project trust

Interactive mode can show a project-trust prompt when the working directory
holds `.pi/settings.json`, `.pi/mcp.json`, or another protected resource and no
saved decision applies. JSON mode never shows it and skips these resources by
default. `--approve` and `--no-approve` set the decision for one process
(`docs/security.md` section "Understand project trust").

## 4. The turns of the interactive session in a later headless resume

By the documentation and the source, `pi --mode json --session <session>`
after the interactive session holds its turns. No run confirmed it for this
note.

- Every mode uses the same session mechanism (`docs/how-pi-works.md` section
  "Interfaces": "All interfaces use the same agent and session mechanisms").
- Pi appends each finished message to the session file (`src/core/agent-session.ts`
  line 1234; `src/core/session-manager.ts` line 1195).
- A resume loads every entry of the file. "The active branch of that session
  supplies conversation history for the next model request"
  (`docs/sessions.md`).
- The JSON output starts with the session header of the opened session, so
  `read_session` of workgraph reads the same ID (`docs/json.md` section
  "Session header"; `src/modes/print-mode.ts` line 132).

Three limits come from the source and the documentation:

- The active branch on load ends at the last entry of the file
  (`_buildIndex`, `src/core/session-manager.ts` line 1111). `/tree` moves the
  position in memory only (`branch`, line 1597). A branch that the human starts
  with `/tree` is the active branch of the resume when the human sent a message
  on it. A `/tree` move without a later entry is lost on exit.
- A compaction in the interactive session replaces older messages with a
  summary in the context of the resume. The entries stay in the file
  (`docs/sessions.md` section "Manage conversation context").
- The session manager takes no lock on the session file. The command
  `grep -n -i -E "\b(lock|locks|locked|flock|lockfile)\b|\.lock" <package>/dist/core/session-manager.js`
  finds nothing. Pi documents no behavior for two processes that write one
  session file. The interactive session must end before the resumed spawn
  starts.

## 5. Where Pi stores the session

The session is one JSONL file (`docs/session-format.md` section "File
Location"):

```
<harness home>/sessions/--<path>--/<timestamp>_<session id>.jsonl
```

- `<harness home>` is the value of `PI_CODING_AGENT_DIR`, or `~/.pi/agent`
  (`docs/environment-variables.md`).
- `<path>` is the working directory of the spawn without its leading `/`, with
  every `/`, `\`, and `:` replaced by `-` (`getDefaultSessionDirPath`,
  `src/core/session-manager.ts` line 590). The working directory
  `/home/user/.cache/x` gives the directory `--home-user-.cache-x--`.
- `<timestamp>` is the creation time of the session in ISO 8601 form with `:`
  and `.` replaced by `-` (`src/core/session-manager.ts` line 1088).
- The first line is the session header with `id` and `cwd`. Pi finds a session
  by the `id` of the header, not by the file name (`findById`, line 1897).

`--session-dir`, `PI_CODING_AGENT_SESSION_DIR`, and the `sessionDir` setting
move the session directory (`docs/sessions.md` section "Control session
storage"). workgraph passes none of them.

### A session that a spawn in a container wrote

Under sandboxing `"podman"`, the container sets `PI_CODING_AGENT_DIR` to the
destination of the Pi home mount, and it works in the real path of the target
directory (`docs/sandboxing.md` of workgraph). The session file is on the host
at:

```
<source of the Pi home mount>/sessions/--<real path of the target directory>--/<timestamp>_<session id>.jsonl
```

The documented catalog uses the source `~/.workgraph/pi-home`. The newest
session file there belongs to the host user and has mode 644 (`stat` on that
file). `docs/sandboxing.md` of workgraph states that `--userns=keep-id` keeps
the uid and the gid of the user inside the container. This note did not check
which spawn wrote that file.

A Pi process on the host finds the session in one of two ways. Both come from
the lookup of section 1.

1. By ID: the process runs with `PI_CODING_AGENT_DIR=<source of the Pi home
   mount>` and starts in the real path of the target directory. It then uses
   the login, the settings, and the extensions of that harness home.
2. By path: the process receives `--session <path of the session file>`. The
   harness home can then be any home, such as `~/.pi/agent` with the login of
   the human. Pi appends to the given file, so the next spawn in the container
   reads the new entries.

In both cases the `cwd` of the session header is the real path of the target
directory. It is the same path on the host and in the container, so Pi finds
the working directory.

workgraph needs to read nothing from the session file to build either command.
It knows the session ID, the target directory, and the source of the home
mount. For the path form, it must find the one file in the session directory
whose name ends with `_<session id>.jsonl`.

Each assistant message entry of the file carries `usage`, whose `cost` object
holds the cost of that model call (`docs/message-types.md`; key names of a
session file on disk). A harness on the host can read the cost of the interactive turns from
the entries that the interactive session appended.

## 6. Steering a headless session while it runs

Pi offers no way to send input to a running `pi --mode json` process from
outside, and no way to attach an interactive session to it.

- JSON mode: "All prompts are supplied when the process starts. The process
  streams events for that run and then exits; it does not accept later
  commands" (`docs/cli-integration.md` section "Stream JSON events").
- The documentation names no attach command, no server mode, and no socket
  for a running session. The command
  `grep -rn -i -E "attach|daemon|socket" <package>/docs/` matches 11 lines.
  They concern the clipboard, image attachments, branch summaries, the
  WebSocket transport of a provider, and the resources of an extension.

Pi offers two other mechanisms. Each one changes how workgraph spawns Pi.

1. RPC mode. `pi --mode rpc` stays alive, reads JSONL commands on stdin, and
   writes responses and the same session events on stdout (`docs/rpc.md`).
   - `steer` queues a message. Pi delivers it "after the current assistant turn
     finishes executing its tool calls, before the next LLM call".
   - `follow_up` queues a message for the time when the agent has finished.
   - `prompt` during a run needs `streamingBehavior` `"steer"` or `"followUp"`.
   - `abort` stops the current run and keeps the process.
   - RPC mode accepts the CLI options of the spawn, `--session` included.
   - RPC mode emits no session header. `get_state` returns `sessionId` and
     `sessionFile`.
   - Source: `docs/rpc-commands.md`; `src/modes/rpc/rpc-mode.ts` lines 440 to
     447.
2. An extension in the spawn. Extensions load in JSON mode
   (`docs/extensions.md` section "Mode Behavior"). An extension can call
   `pi.sendUserMessage(text, { deliverAs: "steer" })` during a run
   (`docs/extensions.md` section "pi.sendUserMessage"). The package ships
   `examples/extensions/file-trigger.ts`, which watches a file and sends its
   content to the agent. workgraph would pass such an extension with
   `--extension <path>` and write the steering text to the watched file.

Both mechanisms deliver text to the agent. Neither one gives the human an
interactive session on the running spawn.

In the interactive terminal UI, the human steers a running task with `Enter`,
queues a follow-up with `Alt+Enter`, and stops the task with `Escape`
(`docs/usage.md` section "Change direction").

## 7. What a live check must answer

The documentation and the source leave these facts unobserved. Each one needs a
run of the real harness.

1. Does `pi --session <session>` with the flags of the spawn and without
   `--mode json`, started in a terminal in the working directory of the spawn,
   open the terminal UI on the agent session of a headless spawn and show its
   earlier turns?
2. Does `/session` in that interactive session show the session ID of the
   spawn, and does the session file keep its name?
3. After the interactive session exits, does
   `pi --mode json --session <session>` print a session header with the same
   ID, and does the model recall a fact that only an interactive turn held?
4. When the interactive process passes the `--system-prompt` and
   `--append-system-prompt` of the spawn, does the session file gain no system
   message?
5. When the interactive process passes neither flag, does the session file
   gain a system message that replaces `preamble` and removes `addendum`? Does
   the next resumed spawn with the flags append a system message that restores
   both, and does the model then follow the agent definition and the outcome
   instruction?
6. When the interactive process passes no `--model` and no `--thinking`, does
   it start with the model and the thinking level of the spawn?
7. What does the session file hold after SIGTERM, after SIGINT, and after
   SIGKILL stop a headless spawn in the middle of a turn? Does
   `pi --session <session>` open that session in the terminal UI, and does the
   next prompt of the human get a response?
8. Under sandboxing `"podman"`, does
   `PI_CODING_AGENT_DIR=<source of the Pi home mount> pi --session <session>`,
   started on the host in the real path of the target directory, open the
   session without the fork question? Does the next spawn in the container
   hold the interactive turns?
9. Does `pi --session <path of the session file>` on the host, with the
   default harness home `~/.pi/agent`, append to that file, and does the next
   spawn in the container hold the interactive turns?
10. Do the assistant message entries that the interactive session appends
    carry `usage.cost.total`, so that workgraph can sum the cost of the
    interactive turns from the session file?
11. Does a message that an extension sends with
    `pi.sendUserMessage(text, { deliverAs: "steer" })` reach a running
    `pi --mode json` spawn, and does the JSON event stream show it?
12. Does `pi --mode rpc --session <session>` with the flags of the spawn
    accept a `steer` command during a run, and does it emit the `message_end`,
    `compaction_end`, and `entry_appended` events that `read_result` of
    workgraph reads?

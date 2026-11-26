# Take-over of an Amp agent session

This file answers the questions of issue
[#495](https://github.com/sylmarien/workgraph/issues/495): how the Amp CLI
opens an interactive session on the agent session of a spawn, and what a later
headless continuation gets. The agent session of an Amp node run is an Amp
thread, named by its thread ID `T-<uuid>`.

The research ran on 2026-11-26. It started no agent session and sent no prompt.
Every answer comes from the sources below. A fact that the sources do not state
is marked **open** and listed again in [answer 8](#8-facts-for-a-live-check).

## Sources

Installed CLI: `amp --version` prints
`0.0.1795550436-g3454f1 (released 2026-11-24T20:00:36.000Z, 2d ago)`.

| Label | Source |
|---|---|
| help | `amp --help` |
| help-continue | `amp threads continue --help` |
| help-last | `amp last --help` |
| help-archive | `amp threads archive --help` |
| help-top | `amp top --help` |
| doc-threads | https://ampcode.com/docs/markdown/threads |
| doc-cli | https://ampcode.com/docs/markdown/cli |
| doc-execute | https://ampcode.com/docs/markdown/cli/execute-mode |
| doc-stream | https://ampcode.com/docs/markdown/cli/streaming-json |
| doc-orbs | https://ampcode.com/docs/markdown/cli/spawning-orbs |
| doc-settings | https://ampcode.com/docs/markdown/cli/settings |
| doc-keys | https://ampcode.com/docs/markdown/cli/keybindings |
| doc-cross | https://ampcode.com/docs/markdown/cli/remote-control |
| doc-model | https://ampcode.com/docs/markdown/model-selector |
| doc-prompting | https://ampcode.com/docs/markdown/prompting |
| doc-sdk | https://ampcode.com/docs/markdown/sdk/typescript |
| news-neo | https://ampcode.com/news/neo |
| news-everywhere | https://ampcode.com/news/agents-everywhere |
| disk | The file names under `~/.local/share/amp` and `~/.config/amp` on the research machine |
| #465 | [Issue #465](https://github.com/sylmarien/workgraph/issues/465), the specification of the Amp harness, which holds facts from runs of the Amp CLI |

The index of the documentation is https://ampcode.com/manual.md. Each
`docs/markdown/<page>` URL is the Markdown rendition of
`https://ampcode.com/docs/<page>`.

## 1. The command and the arguments of the spawn

`amp threads continue <thread>` opens an interactive session on an existing
thread. `<thread>` is a thread ID or a thread URL. The command runs without
`--execute` and with stdout on a terminal.

- help-continue: "Continue an existing thread by resuming the conversation.
  Each thread can be a thread URL or ID. By default, interactive mode shows a
  picker."
- doc-threads, section "Continue a Thread Anywhere": "Run
  `amp threads continue T-…` to attach the CLI to a thread."
- help, option `-x, --execute`: execute mode is "Enabled automatically when
  redirecting stdout." An interactive session therefore needs stdout on a
  terminal.

The command accepts these arguments of the spawn:

| Argument of the spawn | In the interactive command |
|---|---|
| `--execute=<message>` | Left out. The flag selects execute mode (help). |
| `--stream-json` | Left out. doc-stream: "The `--stream-json` flag requires `--execute` mode." |
| `--no-archive-after-execute` | Left out. help: the flag applies "with --execute on a new thread or with the review command". |
| `--no-ide` | **Open.** help lists `--no-ide` as a top-level option, and the IDE connection is on by default. help-continue does not list it. help-continue does not list `--execute` either, and doc-stream documents `amp threads continue --execute "…" --stream-json`, so the list of help-continue is not complete. |
| `--mode <model>` | **Open.** help-continue lists `-m, --mode`. doc-orbs states for `amp threads continue T-… -ox`: "`--mode`, `--project`, `--orb-size`, `--orb-provider`, and `--profile` are ignored because the thread keeps its existing mode". No source states the effect on an interactive continuation of a local thread. |
| `--effort <effort>` | Left out. help: "Set the reasoning effort for a new thread". #465 observed on a headless `threads continue`: `The --effort flag is only supported when creating a new thread.` |

doc-cli states that input piped to `amp` becomes the first user message of an
interactive session. No source states whether `amp threads continue <thread>`
does the same.

## 2. The thread ID

The documentation describes a continuation as the same thread. No source shows
the `session_id` of a continuation after an interactive session, so the proof
is **open**.

- doc-threads: "Every thread has a URL like `https://ampcode.com/threads/T-…`.
  The same thread opens in the web app, the CLI, and the Amp apps".
- doc-threads: "A thread is not tied to the device you started it on."
- news-neo: when the context window fills up, "Amp now compacts the thread: it
  summarizes the current context, starts a fresh window with that summary, and
  keeps going." A compaction keeps the thread.

The human can leave the thread inside the interactive session. workgraph then
holds a thread ID that the human no longer worked on:

- doc-keys: Ctrl+C Ctrl+N "archives the current thread and starts a new one".
- doc-threads, section "Start a Thread": "ask the agent to "Handoff and …" and
  it starts a fresh thread with the context that matters."
- doc-prompting, section "Edit": the human can edit a prior message. No source
  states what the edit does to the later turns of the thread.

## 3. The settings that the interactive session keeps

**The agent prompt.** Amp has no system prompt flag (#465). `build_argv` in
`src/workgraph/harness/amp.py` puts the agent prompt in the `--execute` message
of the fresh spawn, so the agent prompt is the first user message of the
thread. The interactive session continues the same conversation, so it holds
that message. After a compaction, the context holds a summary instead of the
original messages (news-neo).

**The mode and the model.** The thread keeps its model.

- doc-model, section "Staff Pick": "A thread that has already started keeps its
  model when the pick changes."
- doc-model, section "If You Used the Dial": "A thread you started in `high`
  continues on the model it ran."
- doc-model: "Each model in the selector has its own system prompt and tools,
  and both change when you change the model."

**The effort.** The effort is a property of the thread: doc-model states "You
can change the model and the effort of a thread at any time." #465 observed
that the export of a thread shows the same model and `reasoningEffort` after a
headless continuation. No source shows the effort after an interactive
continuation, so this is **open**.

**Changes by the human.** The human can switch the model and the effort inside
the interactive session.

- doc-model, section "Switch Models in a Thread": "In the CLI, press Ctrl+S in
  the thread, pick a model, and use ← and → to change the effort. Only the
  thread's owner can switch." The new model answers the next message.
- doc-keys: Alt+R "toggles fast mode for the active model."
- doc-model: "A thread that runs an agent from a plugin or Claude Code keeps
  that agent."

No source states that a later headless `amp threads continue` runs on the
switched model and effort. This is **open**.

**Settings outside the thread.** The interactive session reads the settings of
the process that runs it, not the settings of the spawn.

- doc-settings: Amp reads the user settings from `~/.config/amp/settings.json`
  and the workspace settings from the nearest `.amp/settings.json`. "workspace
  settings override user settings."
- With sandboxing `"podman"`, the home mount binds `~/.local/share/amp` only
  (`docs/sandboxing.md`). A spawn in a container reads no
  `~/.config/amp/settings.json` of the host. An interactive session on the host
  reads it.
- disk: `~/.config/amp/plugins` exists on the research machine and holds one
  plugin file.

## 4. Archiving at the end of the interactive session

The end of an interactive session does not archive the thread by default. The
setting `amp.thread.autoArchiveOnQuit` and two key chords archive it.

- doc-settings: `amp.thread.autoArchiveOnQuit`, type `boolean`, default
  `false`. "Automatically archive open CLI threads when quitting Amp. This
  applies to the active thread and any background threads connected in the
  current CLI session."
- doc-keys: Ctrl+C Ctrl+C "quits". Ctrl+C Ctrl+E "archives the current thread
  and quits". Ctrl+C Ctrl+N "archives the current thread and starts a new one".
- doc-prompting, section "Archiving Threads": the command palette entry
  `thread: archive` archives the thread.

What prevents the archiving:

- `amp.thread.autoArchiveOnQuit` stays `false`. A workspace settings file
  `.amp/settings.json` in the target directory overrides the user settings
  file, and managed settings override both (doc-settings). `--settings-file
  <path>` and `AMP_SETTINGS_FILE` name another user settings file (help).
- The human quits with Ctrl+C Ctrl+C.
- `amp.keymap` can unbind a command: "Set a command's entry to `null` to unbind
  its default" (doc-keys).

What restores an archived thread: `amp threads archive <thread> --unarchive`
(help-archive). doc-threads: "You can unarchive a thread at any time, unless
its project was deleted".

`--no-archive-after-execute` does not apply. It covers execute mode on a new
thread (help).

No source confirms that `amp threads continue <thread> --execute=<message>`
succeeds after a quit with Ctrl+C Ctrl+C, or after an unarchive. Both are
**open**.

## 5. The turns of the interactive session in a later headless continuation

The documentation implies that the continuation holds the turns. No source
states it for an interactive session followed by a headless continuation, so
the proof is **open**.

- doc-threads: "A thread is one conversation with the agent: your prompts, the
  agent's replies, every tool call it made, and the files it changed."
- help-continue: the command continues "an existing thread by resuming the
  conversation".
- news-neo: a compaction replaces the context by a summary. The continuation
  then holds the summary of the turns.

One documented behavior affects the output of the continuation. doc-stream,
section "Streaming JSON Input": "Output before that `user` message belongs to
earlier work, such as a turn that Amp resumes when you continue a thread." A
continuation can therefore resume a turn that the interactive session left
unfinished. No source states whether a plain `--execute=<message>` continuation
does this, and what its `result` line then holds. This is **open**.

## 6. Where Amp stores the thread

Amp stores the thread on the Amp server. The documentation names no copy on
disk, and the data directory of the research machine holds none.

- doc-threads: every thread has a URL on `ampcode.com`, and "The same thread
  opens in the web app, the CLI, and the Amp apps". "Where the agent runs is
  separate from where you look at it: a thread can run in an orb, on a runner,
  or in a local CLI session."
- doc-threads: "A thread you started in the CLI stays open on the web too."
- news-everywhere: "Amp is now a distributed system with durable execution for
  the agent loop".
- disk: `~/.local/share/amp` holds `accounts.json`, `secrets.json`,
  `device-id.json`, `session.json`, `history.jsonl`,
  `.legacy-state-owner.json`, and the directory `last-threads`. `last-threads`
  holds files named `<hex>-execute-session.json`,
  `<hex>-<hex>-execute-session.json`, and the same two forms with
  `interactive-session.json`. Each file holds one thread ID and nothing else.
  No file holds the messages of a thread.
- help-continue: `--last` continues "the last thread in this checkout for the
  current mode, preferring this terminal". The files of `last-threads` match
  this selection. This link is an inference from the file names.

What a harness on the host needs to find a thread that a spawn in a container
wrote:

1. The thread ID. workgraph reads it from the `session_id` of the stdout file
   of the node run and stores it in the run record. The host reads no file of
   the harness home for it.
2. A login of the Amp account that owns the thread. doc-threads: "Contributors
   can prompt the agent while multiplayer is on; viewers can only read the
   thread", and "Only non-private threads in an orb or on a shared runner can
   be made multiplayer". A thread of a local spawn is neither, so only its
   owner can prompt it. The credentials of
   the spawn are in `secrets.json` in the source of the Amp home mount. An
   `amp` process on the host reads them when `XDG_DATA_HOME` names the parent
   of that source. `read_usage_cost` in `src/workgraph/harness/amp.py` runs
   `amp threads usage` this way. An access token in `AMP_API_KEY` of the same
   account works too: it "takes precedence over saved accounts" (doc-cli).

The official documentation and the help text do not mention `XDG_DATA_HOME` or
`~/.local/share/amp`. The help text shows that Amp follows `XDG_CACHE_HOME`:
`XDG_CACHE_HOME=<directory> amp --help` prints the default log file as
`<directory>/amp/logs/cli.log`.

Two facts are **open**:

- Whether an `amp` process on the host can attach to a thread that an `amp`
  process in a container created, with the same account.
- In which working directory the tools of the interactive session run. doc-sdk
  states for a runner thread: "Continuing a thread ignores this option and
  keeps its existing directory." No source states it for a local thread. The
  tools of an interactive session on the host run outside the container.

## 7. Steering a headless thread while it runs

Amp documents one way to steer a headless spawn without stopping it, and
describes two more for other kinds of threads.

**Stream JSON input, documented.** `--stream-json-input` makes an execute-mode
process read user messages from stdin as JSON lines while it runs.

- help: `--stream-json-input` "Read JSON Lines user messages from stdin.
  Requires both --execute and --stream-json."
- doc-stream: "If you send a message while the agent is busy, Amp queues it."
  "Set the top-level `steer` field to `true` if Amp should handle a queued
  message at the next interruption point while the agent is busy."
- doc-stream: "Amp exits only after the assistant is done and stdin has
  closed."
- help-continue lists `--stream-json-input` among the options of
  `threads continue`.

This way needs a spawn that workgraph starts with `--stream-json-input` and
whose stdin workgraph keeps open. The spawn of `build_argv` does not pass the
flag, and its stdin carries the prompt as plain text. A spawn that already
runs without the flag cannot be steered this way.

**Cross-Client Access, not documented for execute mode.** doc-cross:
"Cross-client access lets you continue a running Amp CLI thread from
ampcode.com." news-neo: from ampcode.com "you can also send messages, queue
and dequeue them, or cancel what the agent is currently doing". doc-threads: a
message sent while the agent works "is steered: it is sent after the current
step". Both sources describe a thread started in the interactive CLI. No
source states that a thread of an execute-mode process accepts messages from
ampcode.com. A workspace admin can disable the access (doc-cross). This is
**open**.

**A second CLI process, not documented for a local thread.** doc-orbs:
`amp threads continue T-… -ox "<message>"` sends one message to an existing
thread, and "The message runs on that thread's own orb; the CLI does not
attach as the executor." help, option `-ox`: with `threads continue`, the
message runs on the remote executor of the thread. No source states what
this command does on a thread that a local execute-mode process runs. No
source states what an interactive `amp threads continue <thread>` does while
another process runs the thread. Both are **open**.

`amp top` shows "a live list of active threads across all repositories"
(help-top). It reads and does not steer.

## 8. Facts for a live check

The documentation leaves these facts open. Each one needs a run of the real
harness.

1. Does `amp threads continue <thread>` on a terminal, without `--execute`,
   open the interactive session on a thread that a spawn with `--execute` and
   `--no-archive-after-execute` created? Does it accept `--no-ide`?
2. What does `--mode <model>` do on that interactive command: does Amp ignore
   it, refuse it, or switch the model of the thread?
3. Does the `session_id` of a headless `amp threads continue <thread>
   --execute=<message> --stream-json` after the interactive session equal the
   thread ID of the spawn?
4. Does that headless continuation hold the turns of the interactive session?
5. Does the export of the thread show the model and the effort of the spawn
   after the interactive session? After a switch with Ctrl+S in the interactive
   session, does the headless continuation run on the switched model and
   effort?
6. After a quit with Ctrl+C Ctrl+C under the default settings, does the
   headless continuation succeed? After a quit with Ctrl+C Ctrl+E and
   `amp threads archive <thread> --unarchive`, does it succeed?
7. When the human quits the interactive session during a turn, does the
   headless continuation resume that turn, and does its last `result` line
   answer the `--execute` message?
8. With sandboxing `"podman"`: does
   `XDG_DATA_HOME=<parent of the Amp home mount source> amp threads continue
   <thread>` on the host open the thread that a spawn in a container created?
   In which working directory do its tools run?
9. Does a spawn with `--execute --stream-json --stream-json-input` accept a
   line with `"steer": true` during a turn, on a fresh thread and on
   `threads continue`? How does such a spawn receive the agent prompt and the
   prompt of the node run, given that stdin then carries JSON lines?
10. Does a running execute-mode thread accept a message from ampcode.com
    through Cross-Client Access?
11. What does `amp threads continue <thread>`, interactive or with
    `-ox "<message>"`, do while a local execute-mode process runs the thread?

## Finding outside the questions

doc-execute, section "Exit Status", last modified 2026-11-25: execute mode
"exits with status 1 when the run fails", and the cases include an agent that
stops on an error and a process that receives SIGINT or SIGTERM. #465 recorded
that a run that ends with an error `result` line exits 0. The two statements
differ. A live check on the installed version settles which one holds.

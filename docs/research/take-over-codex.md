# Take-over of a Codex agent session

This file answers the questions of issue
[#492](https://github.com/sylmarien/workgraph/issues/492): how the Codex CLI
opens an interactive session on the agent session of a spawn, and what a later
headless resume gets. The agent session of a Codex node run is a Codex thread,
named by its thread ID, a UUID.

The research ran on 2026-11-26. It started no agent session, started no app
server, and sent no prompt. Every answer comes from the sources below. A fact
that the sources do not state, or that only the source code states, is marked
**open** and listed again in [answer 9](#9-facts-for-a-live-check).

## Sources

Installed CLI: `codex --version` prints `codex-cli 0.172.0`. Release
`rust-v0.172.0` was published on 2026-11-24.

The official documentation at `developers.openai.com/codex/...` redirects with
HTTP 308 to `learn.chatgpt.com/docs/...`. The table gives the final address.

| Label | Source |
|---|---|
| help | `codex --help` |
| help-exec | `codex exec --help` |
| help-exec-resume | `codex exec resume --help` |
| help-resume | `codex resume --help` |
| help-app-server | `codex app-server --help` |
| help-daemon | `codex app-server daemon --help` |
| help-queue | `codex queue --help` |
| doc-cli | https://learn.chatgpt.com/docs/developer-commands?surface=cli |
| doc-exec | https://learn.chatgpt.com/docs/non-interactive-mode |
| doc-app-server | https://learn.chatgpt.com/docs/app-server |
| rel-161 | https://github.com/openai/codex/releases/tag/rust-v0.161.0 |
| rel-171 | https://github.com/openai/codex/releases/tag/rust-v0.171.0 |
| rel-172 | https://github.com/openai/codex/releases/tag/rust-v0.172.0 |
| pr-49799 | https://github.com/openai/codex/pull/49799 |
| pr-61707 | https://github.com/openai/codex/pull/61707 |
| pr-62065 | https://github.com/openai/codex/pull/62065 |
| pr-62194 | https://github.com/openai/codex/pull/62194 |
| src | The `openai/codex` repository at tag `rust-v0.172.0`, commit `3d86e43`. Each link names the file and the lines. |
| disk | The file and directory names under `~/.codex` and `~/.workgraph/codex-home` on the research machine |

A claim with the label **src** was read in the source code and was not run.
Answer 9 lists each such claim that the take-over depends on.

## 1. The command that opens an interactive session on a thread ID

`codex resume <SESSION_ID>` opens the terminal interface on an existing thread.
`SESSION_ID` is the thread UUID or a session name (help-resume, doc-cli).

The documentation describes `codex resume` as a command for interactive
sessions. `--include-non-interactive` adds non-interactive sessions to the
picker and to the `--last` selection only (help-resume, doc-cli). The
documentation does not state that a thread ID of `codex exec` is accepted.
The source resolves a UUID with a `thread/read` request that has no filter on
the session source, so a thread of `codex exec` resolves
([src: `tui/src/lib.rs` L749-L784][src-tui-lookup]). **Open**: no run confirmed
it.

`codex resume` reads the thread from the harness home of its own process. A
thread that a spawn wrote under another harness home needs `CODEX_HOME` set to
that harness home; see [answer 6](#6-where-codex-stores-the-thread).

Arguments of the spawn that `codex resume` accepts (help-resume):

| Argument of `build_argv` | `codex resume` |
|---|---|
| `--model <model>` | Accepted as `-m`, `--model` |
| `-c <key>=<value>` | Accepted by the parser. Answer 3 states which keys reach the thread. |
| `--sandbox <mode>` | Accepted as `-s`, `--sandbox` |
| `--json` | Not accepted |
| `--skip-git-repo-check` | Not accepted |
| `--output-schema <file>` | Not accepted |
| `--trust` | Not accepted |
| The prompt `-` on stdin | Not accepted. `[PROMPT]` is an optional first user prompt. |

`codex resume` has arguments that `codex exec resume` lacks: `-a`,
`--ask-for-approval`, `-C`, `--cd`, `--add-dir`, `--search`, `-p`, `--profile`,
`--remote`, and `--no-daemon` (help-resume, help-exec-resume).

Three facts of the source constrain the command:

- An interactive session of Codex 0.172.0 connects to a shared background app
  server, the daemon, when the feature `daemon_auto_start` is on. The feature
  is stable and on by default. `--no-daemon` makes the session run its own
  embedded app server ([src: `features/src/lib.rs` L1172-L1177][src-feature-daemon],
  [src: `tui/src/startup_orchestration.rs` L572-L576][src-tui-daemon], help-resume).
- A thread has one writer per harness home. The writer holds an exclusive file
  lock on `<harness home>/thread-writer-locks/<thread ID>.lock` while the
  thread is loaded ([src: `rollout/src/writer_lock.rs` L45-L86][src-writer-lock],
  [src: `thread-store/src/local/live_writer.rs` L86-L92][src-live-writer]).
  When the lock is taken, `codex resume` opens the thread read-only
  ([src: `tui/src/app/startup.rs` L731-L747][src-tui-readonly]). A spawn that
  still runs holds the lock, so `codex resume` on its thread gives a read-only
  view. **Open**.
- When the working directory of the thread differs from the current directory,
  the terminal interface asks which directory to use
  ([src: `tui/src/session_resume.rs` L84-L135][src-tui-cwd]).

## 2. The thread ID after an interactive resume

The interactive session keeps the thread ID.

- The app server documentation describes `thread/resume` as reopening an
  existing thread by ID so that later turns append to it (doc-app-server).
  The terminal interface resumes a thread through `thread/resume`
  ([src: `tui/src/app_server_session.rs` L2907-L2997][src-tui-resume-params]).
- The thread store resumes the recorder on the existing rollout file of the
  thread ([src: `thread-store/src/local/live_writer.rs` L86-L180][src-live-writer]).
- `codex fork` is the command that creates a new thread from an existing one
  (help, doc-cli).

The documentation does not state in one sentence that the ID stays the same.
**Open**: a run must compare the thread ID before and after.

## 3. The settings of the interactive session

The rollout file of the thread stores the settings of the spawn. `thread/resume`
restores a stored setting when the request of the client does not override it.
The terminal interface sends an override only for a setting that a command-line
flag, a `-c` override, or a selected profile (`-p`) sets. A value of the user's
`config.toml` alone does not override a stored setting
([src: `tui/src/resume_permissions.rs` L16-L45][src-tui-resume-perms],
[src: `tui/src/app/config_persistence.rs` L31-L55][src-tui-model-settings],
[src: `app-server/.../thread_processor.rs` L4772-L4807][src-server-restore]).

All rows below are **src** and **open** until a run confirms them. The second
column is the result of `codex resume <thread>` with no other argument.

| Setting | Without a flag | What overrides it |
|---|---|---|
| Model | The model of the spawn, from the `threads` table of the state database ([src: L306-L333][src-server-merge]) | `-m`, `-c model=`, `-c model_provider=`, `-c model_reasoning_effort=`, or a profile that sets one of them |
| Effort | The effort of the spawn, from the same table | The same flags. With `-m` alone, the effort comes from the configuration of the user. |
| Approval policy | The approval policy of the spawn. `codex exec` runs with `never`, so the interactive session asks for no approval. ([src: `persisted_resume_settings.rs` L11-L58][src-server-persisted]) | `-a`, `-c approval_policy=` |
| Codex sandbox | The permission profile of the spawn ([src: L386-L409][src-server-perms]) | `-s`, `--add-dir`, `-c sandbox_mode=`, `-c sandbox_workspace_write.…=`, `-c default_permissions=`, `-c permissions.…=` |
| Writable roots | The writable roots of the spawn: they are part of the stored permission profile, and the stored workspace roots are restored ([src: L4331-L4381][src-server-roots]) | `--add-dir`, `-C`, `-c sandbox_workspace_write.writable_roots=` |
| Developer instructions | The thread history holds them as a developer message. The session reads the history, so the model still receives them. The session itself holds the `developer_instructions` of the user's configuration, usually none. | See below |
| Web search | Not stored in the thread. See [answer 4](#4-the-web-search-setting). | See answer 4 |

Details on the developer instructions:

- The session metadata of a thread stores the base instructions. It stores no
  developer instructions ([src: `protocol/src/protocol.rs` L3543-L3608][src-session-meta]).
- Codex writes the developer instructions into the initial context of the
  thread as a developer message ([src: `core/src/session/mod.rs` L5271-L5281][src-initial-context]).
- A compaction rebuilds the initial context from the developer instructions
  that the current session holds ([src: `core/src/compact.rs` L90-L98][src-compact]).
  After a compaction in a resumed session, the model context may no longer
  hold the agent prompt of the spawn. This applies to an interactive resume
  and to `codex exec resume`, which passes no `developer_instructions`.
  **Open**.
- The terminal interface forwards `-c developer_instructions=` to the app
  server only under the feature `terminal_visualization_instructions`, which
  is under development and off by default
  ([src: `tui/src/terminal_visualization_instructions.rs` L10-L29][src-tui-viz]).

The human can change the model, the effort, and the permissions inside the
interactive session. Codex stores these changes in the thread as thread
settings ([src: `protocol/src/protocol.rs` L2563-L2596][src-thread-settings]).

Under `--remote`, the terminal interface sends no approval policy, no sandbox,
and no workspace roots, and it refuses a permission override on a resume with
`Permission overrides are not supported when resuming a remote task.`
([src: `tui/src/app/startup.rs` L691-L707][src-tui-remote-perms]).

## 4. The web search setting

The interactive session does not keep the `tools.web_search` value of the
spawn. The thread stores no web search setting.

- The session metadata, the turn context, the thread settings, and the
  `threads` table hold no web search field ([src: L3543-L3608][src-session-meta],
  [src: L2563-L2596][src-thread-settings], disk).
- The `-c` overrides of `codex exec` configure the process of the spawn. They
  are not written to the thread.
- The web search mode of the interactive session comes from the configuration
  of the app server that loads the thread: the `config.toml` of the harness
  home and the defaults of Codex.
- Since Codex 0.161.0, the terminal interface forwards `web_search` on a thread
  start, resume, and fork only when a session flag or a selected profile sets
  it (pr-49799, rel-161,
  [src: `tui/src/app_server_session/web_search.rs` L10-L98][src-tui-web-search]).
  A human who wants a given mode passes `--search` or `-c web_search="<mode>"`
  to `codex resume`.
- The key that the terminal interface forwards is the top-level `web_search`.
  It does not forward the `tools` table
  ([src: `tui/src/app_server_session.rs` L2570-L2653][src-tui-overrides]).

One more fact concerns `build_argv` itself. In 0.172.0 the top-level key
`web_search` selects the mode: `disabled`, `cached`, `indexed`, or `live`. The
key `tools.web_search` holds the options of the tool. A Boolean value of
`tools.web_search` is parsed and discarded
([src: `config/src/config_toml.rs` L494-L495, L722-L729, L780-L796][src-config-web-search],
[src: `core/src/config/mod.rs` L2853-L2873][src-core-web-search]). The override
`-c tools.web_search=false` of `build_argv` may therefore not disable the web
search. **Open**.

## 5. A headless resume after the interactive session

`codex exec resume <thread>` after the interactive session holds the turns of
the interactive session.

- Both commands load the thread from the same rollout file, and the interactive
  session appends its turns to that file ([src: L86-L180][src-live-writer]).
- The release notes of 0.161.0 state that a thread resume includes the latest
  committed history (rel-161).

The spawn settings win on the headless resume, because `build_argv` passes them
again:

- `--model` and `-c model_reasoning_effort=` override the model and the effort
  that the thread stores ([src: L306-L333][src-server-merge]).
- `codex exec resume` always sends its approval policy
  ([src: `exec/src/lib.rs` L1664-L1726][src-exec-resume-params]).
- `-c sandbox_mode=` and `-c sandbox_workspace_write.writable_roots=` count as
  explicit permissions. Without them, `codex exec resume` of 0.172.0 restores
  the stored sandbox permissions, working directory, and workspace roots
  (pr-62194, rel-172, doc-exec).

Two constraints apply to the headless resume:

- The interactive session must have released the writer lock of the thread. An
  embedded app server (`--no-daemon`) ends with the session. A daemon unloads a
  thread 60 seconds after its last subscriber left and its last turn ended;
  `thread_unload_delay_secs` sets the delay (doc-app-server,
  [src: `app-server/.../thread_lifecycle.rs` L62-L69][src-unload]). Until then,
  a resume from another process fails with
  `thread <id> already has an active writer`. **Open**.
- The `usage` of the `turn.completed` event is the total token usage of the
  thread ([src: `exec/src/event_processor_with_jsonl_output.rs` L120-L131][src-usage]).
  The headless resume after the interactive session reports a total that
  includes the interactive turns. **Open**.

## 6. Where Codex stores the thread

Codex stores a thread under the harness home, `~/.codex` or the directory that
`CODEX_HOME` names (src, disk):

| Path under the harness home | Content |
|---|---|
| `sessions/YYYY/MM/DD/rollout-<timestamp>-<thread ID>.jsonl` | The rollout file: session metadata, turns, items, turn contexts, and thread settings ([src: `rollout/src/rollout_file_name.rs` L67][src-rollout-name]) |
| `archived_sessions/` | The rollout file of an archived thread (doc-app-server) |
| `state_5.sqlite` | The state database. The table `threads` has one row per thread: `id`, `rollout_path`, `source`, `cwd`, `model`, `reasoning_effort`, `approval_mode`, `sandbox_policy`, `history_mode`, and more ([src: `state/src/sqlite.rs` L53-L54][src-state-db]). |
| `thread_history_1.sqlite` | The paginated history of the threads |
| `thread-writer-locks/<thread ID>.lock` | The writer lock of a thread |
| `session_index.jsonl` | The index of session names |

`--ephemeral` writes no rollout file (help-exec, doc-exec). `sqlite_home` and
`CODEX_SQLITE_HOME` move the databases out of the harness home
([src: `config/src/config_toml.rs` L388-L389][src-sqlite-home]).

A spawn of `codex exec` writes `"source":"exec"` and `"originator":"codex_exec"`
in the session metadata of its thread (disk).

What a harness on the host must read to find a thread that a spawn in a
container wrote:

1. The harness on the host runs with `CODEX_HOME` set to the source of the home
   mount, the directory that the container used as its harness home. Codex
   resolves a thread ID inside one harness home only.
2. Codex resolves the thread ID in this order: the live writer, the
   `rollout_path` of the `threads` row, then a search of `sessions/` by ID
   ([src: `thread-store/src/local/thread_rollout_resolver.rs` L67-L113][src-resolver]).
3. `rollout_path` is an absolute path as the spawn saw it (disk). `codex exec`
   creates its threads with paginated history (disk). For such a thread, a
   `rollout_path` that does not exist ends the lookup without the search. The
   home mount of the catalog has no `destination`, so its destination is its
   source and the path is the same in the container and on the host. A home
   mount with another destination stores a container path that the host does
   not have. **Open**.
4. The writer lock is a file lock inside the harness home. The home mount
   shares it between the container and the host, so the host sees a spawn that
   still runs as the active writer.

## 7. `codex exec --remote <ADDR>` with the arguments of `build_argv`

`codex exec --remote <ADDR>` refuses most arguments of `build_argv`. It
connects to an existing app server and runs one turn with the configuration
and the credentials of that server (help-exec, pr-61707, rel-171).

The command exits with the error `--remote currently supports only prompt,
resume by UUID, and output options; configure the agent on the server` when one
of these arguments is present ([src: `exec/src/remote.rs` L9-L32][src-exec-remote]):

| Argument of `build_argv` | `codex exec --remote` |
|---|---|
| `--json` | Accepted |
| `--skip-git-repo-check` | Accepted |
| The prompt `-` on stdin | Accepted |
| `resume <thread>` | Accepted with a thread UUID only |
| `--model <model>` | Refused |
| `-c model_reasoning_effort=`, `-c developer_instructions=`, `-c sandbox_mode=`, `-c sandbox_workspace_write.writable_roots=`, `-c tools.web_search=` | Refused: every `-c` override is refused |
| `--sandbox <mode>` | Refused |
| `--output-schema <file>` | Refused |
| `--trust` | Refused |

The three parts of the question:

- **The `--json` events.** The remote path uses the same JSON event processor
  as the local path and prints `thread.started` with the thread ID
  ([src: `exec/src/remote.rs` L53-L66, L112][src-exec-remote]). PR 61707 names
  JSON completion events in its tests (pr-61707). **Open**: no run compared
  the two event streams.
- **The outcome report under `--output-schema`.** Not kept. The flag is
  refused, and the remote turn start sends no output schema
  ([src: `exec/src/remote.rs` L119-L133][src-exec-remote]). The app server
  protocol accepts an `outputSchema` on `turn/start` for one turn
  (doc-app-server), but `codex exec --remote` does not expose it.
- **The exit code.** The remote path shares the end of the local path. The
  command exits with 1 when the server reports an error for the turn, or when
  the turn ends failed or interrupted. A lost connection ends the command with
  the error `app-server disconnected before turn completion`
  ([src: `exec/src/lib.rs` L1471-L1605][src-exec-finish]). The documentation
  lists no exit codes (doc-exec).

The remote path starts a thread with the approval policy `never` and with no
other setting. The model, the effort, the developer instructions, the Codex
sandbox, and the web search come from the app server
([src: `exec/src/remote.rs` L81-L104][src-exec-remote]).

`--remote` given both before and after `exec` with two different addresses is
refused; the same holds for `resume` and `fork` (pr-61707, pr-62065).

## 8. A terminal session on the thread of a running `codex exec --remote`

The protocol allows it. No source states that the terminal interface does it.
**Open**.

What the sources state:

- `codex resume <thread> --remote <ADDR>` connects the terminal interface to
  the app server at `<ADDR>` and resumes a thread there (help-resume, doc-cli).
- A `thread/resume` on a thread that the app server already runs joins that
  thread. The server ignores the setting overrides of the request
  ([src: `app-server-protocol/.../thread.rs` L366-L379][src-proto-resume],
  [src: `app-server/.../thread_processor.rs` L4900-L4955][src-server-rejoin]).
- `turn/steer` appends user input to the active turn of a thread. It needs the
  ID of the active turn, starts no new turn, and accepts no model, working
  directory, sandbox, or output schema (doc-app-server). The server does not
  restrict `turn/steer` to the client that started the turn
  ([src: `app-server/.../turn_processor.rs` L1121-L1160][src-steer]).
- `turn/interrupt` ends the active turn with the status `interrupted`
  (doc-app-server). `codex exec --remote` then exits with 1.
- The order matters. `codex exec --remote resume <thread>` refuses a thread
  that has an active turn with `remote thread already has an active turn`
  ([src: `exec/src/remote.rs` L105-L111][src-exec-remote]). The headless turn
  must start first.
- `codex queue --thread <thread> --message <text>` queues a message for an
  existing session, on the daemon or on a `--remote` server (help-queue).

What starts the app server:

- `codex exec --remote` and `codex --remote` start no server. They connect to
  an existing one (help-exec, help).
- `codex app-server --listen <URL>` runs an app server in the foreground. The
  URL is `unix://`, `unix://PATH`, or `ws://IP:PORT`. The documentation calls
  the WebSocket listener experimental and unsupported, and names
  `--ws-auth capability-token --ws-token-file <path>` as one way to protect it
  (help-app-server, doc-app-server, doc-cli).
- `codex app-server daemon start` starts a detached daemon with a pid file
  under `<harness home>/app-server-daemon/`. Its socket is
  `<harness home>/app-server-control/app-server-control.sock`, the address
  that `unix://` names (help-daemon,
  [src: `app-server-daemon/README.md`][src-daemon-readme],
  [src: `app-server-transport/src/transport/mod.rs` L56-L73][src-socket]).
- An interactive `codex` session starts the daemon by itself under the feature
  `daemon_auto_start` ([src: L572-L576][src-tui-daemon]).

What ends the app server:

- `codex app-server daemon stop` ends the daemon. A managed shutdown waits up
  to `shutdownGraceSeconds`, 60 by default, for a graceful exit
  (help-daemon, [src: `app-server-daemon/README.md`][src-daemon-readme]).
- The sources name no command that ends a foreground `codex app-server
  --listen` and no idle exit of it. **Open**.
- The end of a client does not end the server. The server unloads a thread
  after the unload delay of answer 5.

The daemon serves every client with the environment and the configuration of
its own start ([src: `app-server-daemon/README.md`][src-daemon-readme]). With
`codex exec --remote` refusing every agent setting, one app server gives one
agent configuration.

## 9. Facts for a live check

The documentation leaves these facts open. Each one is a question for a run of
the real harness.

Reopen after the spawn ended:

1. Does `CODEX_HOME=<harness home> codex resume <thread ID>` open a thread that
   `codex exec` created, without `--include-non-interactive`?
2. Does the `thread.started` event of a `codex exec resume <thread ID>` after
   the interactive session carry the same thread ID, and does the thread keep
   one rollout file?
3. Which model, effort, approval policy, Codex sandbox, and writable roots does
   `/status` show after `codex resume <thread ID>` with no other argument: the
   values of the spawn or the values of the user's `config.toml`?
4. Does the model of the interactive session still follow the developer
   instructions of the spawn, and does it still follow them after `/compact`?
5. Which web search mode does the interactive session have when the spawn set
   `-c tools.web_search=false`, and does that override disable the web search
   of a `codex exec` spawn at all in 0.172.0?
6. Does the agent of a `codex exec resume <thread ID>` after the interactive
   session recall a fact that only an interactive turn stated?
7. How long after the terminal session ends does `codex exec resume
   <thread ID>` fail with `already has an active writer`: with the daemon, and
   with `--no-daemon`?
8. Does `codex resume` with `CODEX_HOME` set to a harness home that holds no
   Codex installation start a daemon in that harness home, or does it run an
   embedded app server?
9. Does the `usage` of the `turn.completed` event of the headless resume
   include the tokens of the interactive turns?
10. Does a host `codex resume <thread ID>` find a thread that a container wrote
    through a home mount whose destination differs from its source?

Open while the spawn runs:

11. Does `codex resume <thread ID>` during a running `codex exec` spawn of that
    thread open a read-only view, and can the human send input in it?

App server:

12. Are the `--json` events of `codex exec --remote <ADDR>` the same events,
    with the same fields, as those of a local `codex exec`, `thread.started`
    and `turn.completed` with `usage` included?
13. Does `codex resume <thread ID> --remote <ADDR>` attach to the turn that a
    running `codex exec --remote <ADDR>` started, and does a message typed
    there steer that turn?
14. What does `codex exec --remote` print and return after a steered turn, and
    after a turn that the terminal session interrupted?
15. Which signal ends a foreground `codex app-server --listen`, what happens to
    a running turn then, and does the server ever exit by itself?
16. Does an app server started with `-c developer_instructions=…`, `-c
    model=…`, and `-c sandbox_mode=…` apply these settings to the thread that
    `codex exec --remote` starts?

[src-tui-lookup]: https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/tui/src/lib.rs#L749-L784
[src-feature-daemon]: https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/features/src/lib.rs#L1172-L1177
[src-tui-daemon]: https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/tui/src/startup_orchestration.rs#L572-L576
[src-writer-lock]: https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/rollout/src/writer_lock.rs#L45-L86
[src-live-writer]: https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/thread-store/src/local/live_writer.rs#L86-L180
[src-tui-readonly]: https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/tui/src/app/startup.rs#L731-L747
[src-tui-cwd]: https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/tui/src/session_resume.rs#L84-L135
[src-tui-resume-params]: https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/tui/src/app_server_session.rs#L2907-L2997
[src-tui-resume-perms]: https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/tui/src/resume_permissions.rs#L16-L45
[src-tui-model-settings]: https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/tui/src/app/config_persistence.rs#L31-L55
[src-server-restore]: https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/app-server/src/request_processors/thread_processor.rs#L4772-L4807
[src-server-merge]: https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/app-server/src/request_processors/thread_processor.rs#L306-L333
[src-server-perms]: https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/app-server/src/request_processors/thread_processor.rs#L386-L409
[src-server-roots]: https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/app-server/src/request_processors/thread_processor.rs#L4331-L4381
[src-server-rejoin]: https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/app-server/src/request_processors/thread_processor.rs#L4900-L4955
[src-server-persisted]: https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/app-server/src/request_processors/persisted_resume_settings.rs#L11-L58
[src-session-meta]: https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/protocol/src/protocol.rs#L3543-L3608
[src-thread-settings]: https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/protocol/src/protocol.rs#L2563-L2596
[src-initial-context]: https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/core/src/session/mod.rs#L5271-L5281
[src-compact]: https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/core/src/compact.rs#L90-L98
[src-tui-viz]: https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/tui/src/terminal_visualization_instructions.rs#L10-L29
[src-tui-remote-perms]: https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/tui/src/app/startup.rs#L691-L707
[src-tui-web-search]: https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/tui/src/app_server_session/web_search.rs#L10-L98
[src-tui-overrides]: https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/tui/src/app_server_session.rs#L2570-L2653
[src-config-web-search]: https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/config/src/config_toml.rs#L780-L796
[src-core-web-search]: https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/core/src/config/mod.rs#L2853-L2873
[src-exec-resume-params]: https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/exec/src/lib.rs#L1664-L1726
[src-exec-finish]: https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/exec/src/lib.rs#L1471-L1605
[src-exec-remote]: https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/exec/src/remote.rs#L9-L133
[src-unload]: https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/app-server/src/request_processors/thread_lifecycle.rs#L62-L69
[src-usage]: https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/exec/src/event_processor_with_jsonl_output.rs#L120-L131
[src-rollout-name]: https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/rollout/src/rollout_file_name.rs#L67
[src-state-db]: https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/state/src/sqlite.rs#L53-L54
[src-sqlite-home]: https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/config/src/config_toml.rs#L388-L389
[src-resolver]: https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/thread-store/src/local/thread_rollout_resolver.rs#L67-L113
[src-proto-resume]: https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/app-server-protocol/src/protocol/v2/thread.rs#L366-L379
[src-steer]: https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/app-server/src/request_processors/turn_processor.rs#L1121-L1160
[src-daemon-readme]: https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/app-server-daemon/README.md
[src-socket]: https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/app-server-transport/src/transport/mod.rs#L56-L73

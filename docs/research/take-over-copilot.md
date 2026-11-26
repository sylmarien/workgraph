# How Copilot opens an interactive session on the agent session of a spawn

Research note for [issue #494](https://github.com/sylmarien/workgraph/issues/494), part of the wayfinder map [#490](https://github.com/sylmarien/workgraph/issues/490).

## Method

- Installed CLI: `copilot --version` prints `GitHub Copilot CLI 1.0.114.` The latest release on 2026-11-26 is 1.0.116.
- Sources: the official documentation on docs.github.com, the changelog and the README of `github/copilot-cli`, and the `--help` and `help <topic>` output of the installed CLI.
- The documentation describes the latest release. A changelog entry of 1.0.115 or 1.0.116 is not in the installed CLI. This note marks each such entry.
- On-disk observations: file names, key names, and event type names under `~/.copilot` and `~/.workgraph/copilot-home`. No conversation content was read out.
- No agent session was started and no prompt was sent. A fact that needs a running harness is in [question 7](#7-what-a-live-check-must-answer).

Short names for the sources:

| Name | Source |
| --- | --- |
| help | `copilot --help` |
| help sessions, help input, help permissions, help config, help environment, help billing, help acp | `copilot --no-auto-update help <topic>` |
| command reference | [GitHub Copilot CLI command reference](https://docs.github.com/en/copilot/reference/copilot-cli-reference/cli-command-reference) |
| programmatic reference | [GitHub Copilot CLI programmatic reference](https://docs.github.com/en/copilot/reference/copilot-cli-reference/cli-programmatic-reference) |
| configuration directory reference | [GitHub Copilot CLI configuration directory](https://docs.github.com/en/copilot/reference/copilot-cli-reference/cli-config-dir-reference) |
| session data how-to | [Using GitHub Copilot CLI session data](https://docs.github.com/en/copilot/how-tos/copilot-cli/use-copilot-cli/chronicle) |
| session data concept | [About GitHub Copilot session data](https://docs.github.com/en/copilot/concepts/security-governance-and-network-settings/session-data) |
| steering page | [Steering agents in GitHub Copilot CLI](https://docs.github.com/en/copilot/how-tos/copilot-cli/use-copilot-cli/steer-agents) |
| remote control page | [Steering a GitHub Copilot CLI session from another device](https://docs.github.com/en/copilot/how-tos/copilot-cli/use-copilot-cli/steer-remotely) |
| ACP page | [Copilot CLI ACP server](https://docs.github.com/en/copilot/reference/copilot-cli-reference/acp-server) |
| changelog | [`changelog.md` of `github/copilot-cli`](https://github.com/github/copilot-cli/blob/main/changelog.md) |

## Summary

- `copilot --resume=<session ID>`, run in a terminal without `-p` and without piped stdin, opens an interactive session on the agent session of a spawn.
- The sources describe one stored session per session ID that every resume loads and extends. No source states in one sentence that the session ID stays the same across a headless spawn, an interactive session, and a headless resume. A live check must confirm it.
- A resumed session keeps its conversation, its model, its agent mode, its allow-all state, and the approvals the human granted for the session. `--allow-tool` rules last for one run. `--trust-folder` covers one new non-interactive session and cannot be combined with `--resume`.
- A session that is open in one Copilot process is marked in use. A headless resume of it reports an error. The interactive session must end before the hand-back.
- Copilot documents no way to steer a headless spawn while it runs. Steering by Enter, queueing by Ctrl+Q, and remote control all belong to the interactive session.

## 1. The command and the spawn arguments it accepts

The command is `copilot --resume=<session ID>`. The session ID is the `sessionId` of the `result` event that `read_session` in `src/workgraph/harness/copilot.py` reads.

- help: `-r, --resume [<value>]` "Resume from a previous session (optionally specify existing session ID, task ID, ID prefix, or name; name matching is exact, case-insensitive)".
- Programmatic reference, row `-p`: "The exit summary includes a `copilot --resume=SESSION-ID` hint for continuing the session." The documentation therefore names this command as the way to continue a session that a non-interactive run created.
- Session data how-to, "Resuming a previous session": "if you know the session ID of the session you want to resume, you can run `copilot --resume SESSION-ID` to jump straight into it."
- `--session-id <id>` is the exact-match form. Command reference, row `--session-id`: "If the ID matches an existing session or task, that session or task is resumed. If nothing matches, a new session is created only when the value is a valid UUID." The same row says not to combine it with `--resume`.
- `/resume <session ID>` does the same from inside a running interactive session (help sessions).

The session is interactive when the command has no `-p` and stdin is a terminal. help describes the CLI as "Start an interactive session to chat with Copilot, or use -p/--prompt for non-interactive scripting." The command reference treats "`-p` or piped standard input" as the non-interactive forms (row `--trust-folder`). The spawn of workgraph pipes the prompt on stdin, so the take-over command must not pipe stdin. `-i <prompt>` starts the interactive session and runs a first prompt (help).

A resume switches to the working directory that the session recorded. help environment: "`COPILOT_DISABLE_RESUME_AUTO_CD`: set to "1" or "true" so that --resume does not switch to the working directory recorded for the resumed session."

| Spawn argument | Interactive `copilot --resume=<session ID>` | Source |
| --- | --- | --- |
| `--resume=<session>` | Accepted. It selects the agent session. | help |
| `--add-dir <agent directory>` | Accepted. Directory approvals are not restored on a resume, so the flag is needed again. | help; command reference, ["Session approvals on resume"](https://docs.github.com/en/copilot/reference/copilot-cli-reference/cli-command-reference#session-approvals-on-resume) |
| `--agent <name>` | Accepted. "The `--agent` flag now works in interactive mode." | changelog 0.0.380 |
| `--model <model>` | Accepted. "--model, --mode, --plan, --autopilot and --allow-all still apply when given". | help sessions |
| `--reasoning-effort <effort>` | Accepted as a general option. No source describes it for a resume. | help |
| `--allow-tool <rules>` | Accepted. "Rules last for this run." | help |
| `--available-tools <tools>` | Accepted as a general option. | help |
| `--no-ask-user` | Accepted. It disables the question form of the `ask_user` tool. A take-over has a human present, so the flag is not needed. | help |
| `--no-auto-update` | Accepted. | help |
| `--output-format json` | The changelog introduces it "to emit JSONL in prompt mode". No source describes its effect on an interactive session. | changelog 0.0.422 |
| `--trust-folder` | Not accepted. It trusts the folder "for one new non-interactive session (`-p` or piped standard input)" and "Cannot be combined with `--resume`, `--continue`, or `--session-id`." | command reference, row `--trust-folder` |
| Prompt on stdin | Not applicable. Piped stdin makes the run non-interactive. | command reference, row `--trust-folder` |

The `--trust-folder` rule also concerns the spawn that workgraph makes today. `build_argv` adds `--trust-folder` and `--resume=<session>` to the same argv when a node sets `trust` and the node run resumes an agent session. The command reference says that the two flags cannot be combined. No source shows what the installed CLI does with them.

Open:

- No source says what `copilot --resume=<UUID>` does when no session has that ID. The changelog of 0.0.407 says "`--resume` creates new sessions with provided UUID". The command reference documents the creation of a new session only for `--session-id`.

## 2. The session ID

The sources describe a resume as the continuation of the stored session. None of them states in one sentence that the interactive session keeps the session ID of the headless spawn.

Evidence that the session ID stays the same:

- help sessions: "Every conversation is a session with an ID, saved as you work." and "A resumed session keeps its conversation, model, agent mode and allow-all state."
- help sessions: "Each local session is a directory, ~/.copilot/session-state/<session-id>/ (under $COPILOT_HOME when set), with its event log (events.jsonl)".
- Command reference, row `--session-id`: "If the ID matches an existing session or task, that session or task is resumed."
- Changelog 1.0.110: "A session reopened with `copilot --resume` is marked in use as soon as it opens, so `copilot -p --resume` and a second window no longer write into it while it sits idle". An interactive resume and a `-p` resume write into the same session.
- On disk: each of the 89 session directories has one `events.jsonl`. The 9 stored sessions that were resumed hold one `session.start` event and one `session.resume` event per resume in that same file. The `sessionId` of `session.start` and the `id` of `workspace.yaml` equal the directory name. The files do not show whether a resume was interactive.

The human can leave the session from inside the interactive session. Each of these commands moves the human to another session ID, and the original session does not receive the later turns (help sessions, `copilot --no-auto-update help commands`):

- `/new` starts a new session and keeps the current one running in the background.
- `/clear` abandons the session and starts a fresh one.
- `/fork [name]` copies the session into a new one and switches to it.
- `/resume [value]` switches to another session.
- `/session delete` with no ID deletes the current session.

## 3. Settings the interactive session keeps

A resumed session reads three places: the stored session, the flags of the command, and the harness home that `COPILOT_HOME` names.

| Setting | What the sources say | Source |
| --- | --- | --- |
| Agent | The session restores its custom agent. "Resume session restores the previously selected custom agent" (1.0.12). "Resuming a session now restores its selected custom agent in /resume and prompt mode." (1.0.109). `--agent` selects an agent explicitly. | changelog |
| Model | The session keeps its model. `--model` overrides it when given. `COPILOT_MODEL` and the `model` setting rank below `--model`. | help sessions; programmatic reference, ["Model precedence"](https://docs.github.com/en/copilot/reference/copilot-cli-reference/cli-programmatic-reference#model-precedence) |
| Reasoning effort | No source lists it among the kept settings. The `session.start` and `session.resume` events hold a `reasoningEffort` key next to `selectedModel`. The `effortLevel` setting of `settings.json` is the default of the harness home. `--reasoning-effort` sets it explicitly. | on-disk key names; help config |
| Allowed tools | Not kept. `--allow-tool` rules "last for this run". The session does restore the approvals that a human granted for the rest of the session, and its denials. The allow-all state is kept. | help; help permissions; command reference, "Session approvals on resume"; help sessions |
| Available tools | No source says that the session stores the `--available-tools` list. The flag decides "which tools the model can see at all". | help permissions |
| Folder trust | Not kept. `--trust-folder` "is not saved to `trustedFolders`". An interactive session in a folder that is not trusted shows the folder trust prompt. The trusted folders are in `config.json` of the harness home. | command reference, row `--trust-folder`; help permissions, "Folder trust"; help config, `trustedFolders` |
| Agent mode | Kept. "Resumed sessions keep their own persisted mode". `defaultMode` and `defaultPermissionMode` affect new sessions only. | help config; help sessions |
| Directory approvals | Not kept. "Directory approvals and approvals granted automatically by the safety review or a policy are not restored." | command reference, "Session approvals on resume" |

Two consequences follow from these sources:

- The take-over command must pass `--add-dir`, `--allow-tool`, and `--available-tools` again when the interactive session must have the limits of the spawn.
- The interactive session uses the `settings.json` and the `config.json` of the harness home it runs with. Under sandboxing `"podman"` that is the source directory of the home mount, not `~/.copilot` of the human.

The agent file needs attention. workgraph writes it to `<agent directory>/.github/agents/<name>.agent.md`, and `--add-dir` loads it "as trusted configuration" (help). No source says whether a restored agent needs that file at resume time.

`COPILOT_ALLOW_ALL` set to exactly `true` trusts the working directory without a prompt (help environment). It also approves every tool, so it is not a substitute for `--trust-folder`.

## 4. The headless resume after the interactive session

The sources describe one event log per session that every resume loads. They do not describe the sequence headless, interactive, headless in one statement.

Evidence that the headless resume holds the interactive turns:

- Session data how-to: "When you resume a session, Copilot loads the full conversation history, so you can continue exactly where you left off."
- Configuration directory reference, `session-state/`: "Each session directory stores an event log (`events.jsonl`) and workspace artifacts". "This data enables session resume (`--resume` or `--continue`)."
- Changelog 1.0.107: "Resuming a session with `copilot -p` now compacts its history before the new prompt when it is over the compaction threshold, so repeated prompt-mode runs keep the session compacted". A prompt-mode resume loads the stored history of the session.
- Changelog 1.0.83: "Exporting a resumed session with --share or --share-gist writes the whole transcript instead of only the latest run".

What the headless resume also gets from the interactive session:

- The approvals and denials that the human granted "for the rest of the session" (command reference, "Session approvals on resume").
- The allow-all state and the agent mode (help sessions). A human who turns on `/allow-all` or autopilot during the take-over changes the stored session.
- A changed model or agent. The resumed spawn of workgraph passes `--model` and `--agent`, and `--model` wins "when given" (help sessions).
- A `/rewind` removes turns: "once rewound, the later turns are gone from the session" (`copilot --no-auto-update help commands`).

The interactive session must end before the headless resume:

- Changelog 1.0.108: "Headless runs now report an error when resuming a session in use by another Copilot process, keeping its history intact."
- Changelog 1.0.110: "A session reopened with `copilot --resume` is marked in use as soon as it opens".
- Changelog 1.0.107: "Resuming a session no longer gets stuck as in use after a crashed process PID is reused." The entry shows that the in-use mark records a process ID.

The cost needs a live check. `read_result` computes the cost of a resumed spawn as the last `session.usage_checkpoint` total minus the cost that workgraph stored before. The docstring of `_read_total_cost` says that the checkpoint "counts the whole session". The sources do not say whether that total includes the interactive turns. Two documented outputs report the usage of an interactive session: the `session.shutdown` event in `events.jsonl` holds a `totalNanoAiu` key (on-disk key names), and `--usage-output-file <file>` writes "final usage statistics as JSON to the specified file when the session ends, also for -p and --silent runs" (help).

## 5. Where Copilot stores the session

Copilot stores every local session under the harness home:

- help environment: "`COPILOT_HOME`: override the directory where configuration and state files are stored; defaults to `$HOME/.copilot`."
- help config, "Files and directories": "`session-state/<session-id>/`: one directory per local session, holding its event log (`events.jsonl`), metadata (`workspace.yaml`), plan (`plan.md`), session database (`session.db`), `checkpoints/` and `files/`." and "`session-store.db`: an index of local sessions used to search and list them."
- Configuration directory reference: "`COPILOT_HOME` replaces the entire `~/.copilot` path."
- help environment: `XDG_CONFIG_HOME` and `XDG_STATE_HOME` do not move these files. `COPILOT_CACHE_HOME` holds only disposable data.

Files of a session directory that a spawn of workgraph wrote, by name:

- `events.jsonl`: the event log. Event types include `session.start`, `session.resume`, `user.message`, `assistant.message`, `tool.execution_start`, `session.usage_checkpoint`, and `session.shutdown`.
- `workspace.yaml`: the keys `id`, `cwd`, `git_root`, `branch`, `client_name`, `last_client_name`, `name`, `user_named`, `summary_count`, `fork_count`, `created_at`, `updated_at`.
- `checkpoints/index.md`, `files/`, `research/`, `rewind-file-snapshots/`, `.workspace-fork.lock`.

What a harness on the host must read for a session that a container spawn wrote:

1. The source directory of the home mount. Under sandboxing `"podman"`, the container sets `COPILOT_HOME` to the destination of the home mount (`docs/sandboxing.md`, "Environment"). The entry `copilot-home` of this repository has the source `~/.workgraph/copilot-home`.
2. `COPILOT_HOME=<that source directory>` in the environment of the host process. The session is then at `<source>/session-state/<session ID>/`.
3. `config.json` and `settings.json` of that directory. They hold the login token of the container login (`docs/sandboxing.md`, "Copilot login"), the trusted folders, and the settings.
4. The working directory in `workspace.yaml`. The container works in the real path of the target directory (map #490, "Notes"), so the recorded `cwd` exists on the host. A resume switches to it.

The index `session-store.db` lies in the same directory. The session data concept page says that `/chronicle reindex` "rebuilds the session store from the files under `~/.copilot/session-state/`" when session files were moved. No source says whether a resume by full session ID needs the index.

`~/.copilot` of this machine also holds `open-sessions-state.json`, keyed by session ID with the keys `openedAt`, `refreshedAt`, and `working`. `~/.workgraph/copilot-home` has no such file. No source documents the file.

## 6. Steering a headless session while it runs

Copilot documents no way to steer a headless spawn while it runs. Every documented steering path belongs to another kind of session:

- Interactive input. help input: "Enter steers: the message joins the running turn, and the agent reads it before its next model request. ctrl+q (ctrl+enter in terminals with the kitty keyboard protocol) queues it instead". The steering page describes the same for a prompt entered "While Copilot is working on a task". Both describe the prompt box of the interactive session.
- Remote control. The remote control page lists the ways to enable it: a slash command "during an interactive session", a default for "new interactive sessions", and a JetBrains setting. Command reference, row `--remote`: "Not supported for interactive startup or with `-p`." help, `--sync-session`: "does not enable incoming control". Changelog 1.0.110: "Remove legacy remote steering; cloud sessions and remote connections now require an AHP environment".
- A second process on the same session. A session in use rejects a headless resume (changelog 1.0.108), and `--continue` "skips sessions open in another Copilot process" (changelog 1.0.115, later than the installed CLI).
- `--connect [<sessionId>]` connects "to a remote session" (help). It does not attach to a local headless spawn.
- Session management tools. help config: "`sessionManagementTools.message`: Allow send_session_message to deliver peer text to another opted-in session." These are tools of an agent in another session, off by default. No source says whether a `-p` or piped-stdin session can opt in.

Two other spawn forms accept prompts from a client process. Both replace the headless spawn that `build_argv` makes:

- `copilot --acp` starts an Agent Client Protocol server. A client sends `session/prompt` requests over stdio or TCP (ACP page; help acp). The ACP page documents no request that adds a message to a running prompt.
- The SDK server. The README of `github/copilot-cli` describes a container image "that runs the CLI as a headless server for Copilot SDK clients". The options `--server`, `--headless`, and `--ui-server` are not in the help of the installed CLI. Changelog 1.0.115, later than the installed CLI: "Clients using `--ui-server` can attach to the resumed CLI session as soon as the server starts listening."

## 7. What a live check must answer

The documentation leaves these questions open. Each needs a running harness.

1. Does `copilot --resume=<session ID>` on the agent session of a headless spawn keep the session ID: do `/session id` and the exit summary show the same ID, and does `session-state/` hold no new directory after one interactive prompt?
2. Does a headless `copilot --output-format json ... --resume=<session ID>` after the interactive session name the same `sessionId` in its `result` event, and does the agent recall a fact that only an interactive turn stated?
3. Does the interactive session show the agent, the model, and the reasoning effort of the spawn when the command passes none of `--agent`, `--model`, and `--reasoning-effort`?
4. Does the restored agent need `--add-dir <agent directory>` and the agent file on disk, and what does the interactive session do when the file is missing?
5. Does the interactive session apply the `--allow-tool` rules and the `--available-tools` list of the spawn when the command does not pass them?
6. Does the interactive resume show the folder trust prompt for a folder that is absent from `trustedFolders` after a spawn that ran with `--trust-folder`?
7. Does the installed CLI reject `--trust-folder` together with `--resume=<session ID>` in a piped-stdin run, which is the argv of a resumed spawn of a node with `trust = true`?
8. What does an interactive `copilot --resume=<session ID>` do with `--output-format json` and with `--no-ask-user`?
9. Does `COPILOT_HOME=<source of the home mount> copilot --resume=<session ID>` on the host open a session that a container spawn wrote, given the file ownership, the index `session-store.db`, and the different path of the harness home inside the container?
10. Does a headless resume fail while the interactive session is open, with which exit code and which `result` event, and is the session free as soon as the interactive process exits or is killed?
11. Does the in-use mark work between a process on the host and a process in a container, which have different process ID namespaces?
12. Does the `totalNanoAiu` of the `session.usage_checkpoint` event of the headless resume include the cost of the interactive turns, and does `--usage-output-file` write the usage of an interactive session?
13. Do an allow-all state and an agent mode that the human set during the interactive session stay in force in the following headless resume?
14. Does `copilot --resume=<UUID>` fail or create a new session when no session has that ID in the harness home?
15. Can a `-p` or piped-stdin session receive a `send_session_message` from another local session when `sessionManagementTools` is enabled?

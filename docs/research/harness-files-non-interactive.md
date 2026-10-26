# Files the harnesses read and write in a non-interactive run

Research note for [issue #291](https://github.com/sylmarien/workgraph/issues/291), part of the design map [#289](https://github.com/sylmarien/workgraph/issues/289).

## Method

- Host: Ubuntu 26.04.1, Linux 7.0.0. Claude Code 2.1.310, Codex CLI 0.162.0, Pi 1.4.0. All three harnesses were logged in.
- Probes: one trivial prompt per harness under `strace -f -e trace=%file,connect,flock,fcntl -y`, from a fresh empty working directory. Claude Code ran twice: once with the default home, once with `CLAUDE_CONFIG_DIR` set to an empty directory that held only a copy of `.credentials.json`.
- Commands: `claude -p "..." --output-format json --model haiku`, `codex exec --skip-git-repo-check --json --model gpt-5.6-luna -- "..."`, `pi --mode json --provider anthropic --model haiku --no-tools -- "..."`. These are the non-interactive forms workgraph spawns in `src/workgraph/claude.py`, `codex.py`, and `pi.py`.
- Sources: official documentation, the installed binaries' `--help`, the Codex and Pi source code, and the traces. Each claim names its source. A claim that no source confirms is marked **unverified**.
- A path written as `<home>` is the harness home. `<cwd-key>` is the working directory path with every non-alphanumeric character replaced by `-`.

## Summary

| Harness | Harness home variable | Default home | Credentials file | Refresh in a non-interactive run | Credentials write mode |
| --- | --- | --- | --- | --- | --- |
| Claude Code | `CLAUDE_CONFIG_DIR` | `~/.claude` | `<home>/.credentials.json`, mode 0600 | Automatic while the login is valid; the login itself expires and needs `/login` | **Unverified.** Birth time equals mtime, which matches the temp-file-plus-rename pattern the harness uses for `.claude.json` |
| Codex CLI | `CODEX_HOME` | `~/.codex` | `$CODEX_HOME/auth.json` | Automatic: before a request when the access token expires within 5 minutes, or when `last_refresh` is older than 8 days; on a 401 | In place: truncate and write, no rename (source) |
| Pi | `PI_CODING_AGENT_DIR` | `~/.pi/agent` | `<home>/auth.json`, mode 0600 | Automatic when `Date.now() >= credential.expires` | In place: `writeFileSync` under a `auth.json.lock` directory (source) |

No harness contacted the D-Bus secret service in the traces. The only Unix socket any of them connected to was `/var/run/nscd/socket`.

## Claude Code: `claude -p`

### Harness home

`CLAUDE_CONFIG_DIR` overrides the configuration directory, default `~/.claude`. "All settings, session history, and plugins are stored under this path." ([Environment variables](https://code.claude.com/docs/en/env-vars)). The credentials file moves with it ([Authentication, Credential management](https://code.claude.com/docs/en/authentication#credential-management)). The second probe confirmed that `.claude.json` and its `backups/` directory move with it too: both landed inside the configuration directory and `~/.claude.json` was not opened.

### Files

| Path | Access in the probe | Relocated by `CLAUDE_CONFIG_DIR` | Source |
| --- | --- | --- | --- |
| `<home>/.credentials.json` | Read, 37 opens. Not written. | Yes | Trace; [Authentication](https://code.claude.com/docs/en/authentication#credential-management) |
| `<home>/.claude.json` | Read, then rewritten 3 times (19 times in the clean home). Each rewrite creates `.claude.json.tmp.<pid>.<rand>` with `O_EXCL`, mode 0600, then renames it over `.claude.json`, inside a `mkdir`-based lock `.claude.json.lock`. A copy goes to `<home>/backups/.claude.json.backup.<ms>` first. | Yes, probe 2 | Trace; [Settings](https://code.claude.com/docs/en/settings) |
| `<home>/settings.json` | Read | Yes | Trace; [Settings](https://code.claude.com/docs/en/settings) |
| `<home>/projects/<cwd-key>/<session>.jsonl` | Created, then appended: the transcript | Yes | Trace; [Claude directory](https://code.claude.com/docs/en/claude-directory) |
| `<home>/projects/<cwd-key>/memory/` | Read | Yes | Trace |
| `<home>/sessions/<pid>.json`, `<home>/sessions/<pid>.<hash>.key` | Written at start (the key through a temp file and rename), unlinked at exit | Yes | Trace; [Claude directory](https://code.claude.com/docs/en/claude-directory) |
| `<home>/session-env/<session>/` | Created | Yes | Trace |
| `<home>/plugins/**` | Read: `installed_plugins.json`, `known_marketplaces*.json`, marketplaces, cached plugin versions and their skills. Written: `.in_use/<pid>` marker per cached plugin (temp file and rename) and `.orphaned_at` cleanup. In the clean home the run downloaded the claude.ai synced plugins and skills into `plugins/synced/` and `skills/synced/` through `/tmp/claude-plugin-<pid>-<rand>.zip` and `/tmp/claude-skill-<pid>-<rand>.zip`. | Yes | Trace; [Claude directory](https://code.claude.com/docs/en/claude-directory) |
| `<home>/skills/` | Read | Yes | Trace |
| `<home>/cache/model-catalog/<id>.json` | Written through a temp file and rename | Yes | Trace |
| `<home>/state/mcp-discover-verdicts.json` | Read | Yes | Trace, probe 2 |
| `~/.claude/state/unattended-serving-consent.json` | Read at the literal `~/.claude` path in both probes | **No** | Trace, probe 2 |
| `~/.cache/claude-cli-nodejs/<cwd-key>/mcp-logs-<server>/<ts>.jsonl` | Appended: one log per configured MCP server | **No** | Trace, both probes |
| `~/.local/state/claude/locks/<version>.lock` | Read | **No** | Trace, both probes |
| `$TMPDIR/claude-<uid>/fswatch-probe-<rand>/probe` | Created and removed | `CLAUDE_CODE_TMPDIR` | Trace; [Environment variables](https://code.claude.com/docs/en/env-vars) |
| `<home>/history.jsonl` | Not opened in either `-p` run | Yes | Trace |
| `<home>/.last-cleanup`, `<home>/file-history/`, `<home>/tasks/` | Not opened in either `-p` run | Yes | Trace |
| Working directory: `.claude/settings.json`, `.claude/settings.local.json`, `CLAUDE.md`, `.mcp.json` | Read | n/a | [Settings](https://code.claude.com/docs/en/settings) |
| `~/.gitconfig`, `~/.config/git/ignore` | Read | n/a | Trace |

The user's own plugin hooks also wrote `<home>/.ponytail-active` and `<home>/ponytail-modes/<hash>`. These belong to the plugin, not to the harness.

Temp directory: `CLAUDE_CODE_TMPDIR` overrides the temp directory. "Claude Code appends `/claude-{uid}/` to this path on Unix." Default: `os.tmpdir()` on Linux ([Environment variables](https://code.claude.com/docs/en/env-vars)). Whether the synced-plugin zip files under `/tmp/` follow this variable is **unverified**.

Network and telemetry switches: `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC` disables auto-updates, telemetry, error reporting, and the feedback survey. `DISABLE_TELEMETRY`, `DISABLE_ERROR_REPORTING`, and `DISABLE_AUTOUPDATER` disable one each ([Environment variables](https://code.claude.com/docs/en/env-vars)). `CLAUDE_CODE_SKIP_PROMPT_HISTORY=1` skips the transcript and prompt history; `--no-session-persistence` does the same for `-p` ([Claude directory](https://code.claude.com/docs/en/claude-directory#plaintext-storage)).

Keychain: on Linux the credentials live in `<home>/.credentials.json` with mode 0600 ([Authentication](https://code.claude.com/docs/en/authentication#credential-management)). The binary holds the strings `libsecret`, `libsecret not available`, and `secret-tool`. Neither probe connected to the D-Bus session bus.

### Token refresh

- Docs: Claude Code refreshes a claude.ai login automatically. When the login is within three days of expiring it prints a warning. "Once the stored login expires and can't be refreshed, each model request fails" until `/login` ([Authentication, Renew an expiring login](https://code.claude.com/docs/en/authentication#renew-an-expiring-login)). The docs give no refresh interval.
- Probes: no refresh happened. The credentials file kept its mtime in both runs.
- Write mode: **unverified** by trace. `~/.claude/.credentials.json` has birth time 2026-10-25 18:45:39, equal to its mtime, while the harness home dates from 2026-09-28. The last write therefore created a new inode. This matches the temp-file-plus-rename pattern the harness uses for every other state file in the trace (`.claude.json`, session keys, plugin markers, model catalog). A single-file bind mount of `.credentials.json` would make such a rename fail.
- Alternative without the file: `CLAUDE_CODE_OAUTH_TOKEN` holds a one-year token from `claude setup-token` and ranks above the stored login ([Authentication, precedence](https://code.claude.com/docs/en/authentication#authentication-precedence)). Bare mode does not read it, and workgraph does not use bare mode.

## Codex CLI: `codex exec`

### Harness home

`CODEX_HOME` relocates the home. "`file` stores credentials in `auth.json` under `CODEX_HOME` (defaults to `~/.codex`)." ([Codex authentication](https://learn.chatgpt.com/docs/auth)). `codex exec --help`: `--ignore-user-config` does "not load `$CODEX_HOME/config.toml`; auth still uses `CODEX_HOME`". `log_dir` defaults to `$CODEX_HOME/log` ([Config reference](https://learn.chatgpt.com/docs/config-file/config-reference)).

workgraph's `codex.py` reads `Path.home() / ".codex" / "auth.json"` to detect the ChatGPT login mode. It does not consult `CODEX_HOME`.

### Files

Every path below is under `$CODEX_HOME` unless stated otherwise, and every one of them is relocated by `CODEX_HOME`.

| Path | Access in the probe | Source |
| --- | --- | --- |
| `auth.json` | Read, 4 opens, `O_RDONLY`. Not written. | Trace |
| `config.toml` | Read | Trace; [Config reference](https://learn.chatgpt.com/docs/config-file/config-reference) |
| `sessions/YYYY/MM/DD/rollout-<ts>-<thread>.jsonl` | Created, appended: the transcript | Trace |
| `state_5.sqlite`, `logs_2.sqlite`, `queue_1.sqlite`, `goals_1.sqlite`, `memories_1.sqlite`, `thread_history_1.sqlite`, each with `-wal` and `-shm` | Opened read-write, mode 0644 | Trace; `sqlite_home` in [Config reference](https://learn.chatgpt.com/docs/config-file/config-reference) |
| `thread-writer-locks/.coordination.lock`, `thread-writer-locks/<thread>.lock` | Created, locked, unlinked | Trace |
| `tmp/arg0/codex-arg0<rand>/` | Created at start with the helper executables `codex-linux-sandbox`, `codex-execve-wrapper`, `apply_patch`, `applypatch`, and a `.lock`; removed at exit | Trace |
| `.tmp/git-<rand>/` | Three temporary git directories, created and removed | Trace |
| `shell_snapshots/<thread>.tmp-<ns>` | Written | Trace |
| `models_cache.json` | Rewritten in place with `O_TRUNC` | Trace |
| `installation_id` | Opened `O_RDWR\|O_CREAT` | Trace |
| `cache/codex_apps_tools/.tmp<rand>`, `cache/codex_apps_server_info/.tmp<rand>`, `plugins/cache/openai-curated-remote/<plugin>/.tmp<rand>` | Written | Trace |
| `skills/` | `mkdir` attempted, read | Trace |
| `hooks.json` | Read | Trace |
| `log/` | Not created in the probe. Default of `log_dir`. | Trace; [Config reference](https://learn.chatgpt.com/docs/config-file/config-reference) |
| `history.jsonl` | Not opened in the probe. `history.persistence` controls it. | Trace; [Config reference](https://learn.chatgpt.com/docs/config-file/config-reference) |
| `~/.gitconfig`, `~/.curlrc`, `~/.config/curlrc`, `~/.netrc`, `~/.ssh/known_hosts` | Read, outside the home | Trace |
| `~/.bashrc`, `~/.profile`, `~/.bash_profile`, `~/.cargo/env` | Read by the login shell that builds the shell snapshot, outside the home | Trace |

The SQLite WAL files and the extracted helper executables under `tmp/arg0/` mean the home must be writable for the run to start. The `.tmp/` directory and `TMPDIR` are separate: the config keys `sandbox_workspace_write.exclude_tmpdir_env_var` and `exclude_slash_tmp` only shape the nested sandbox ([Config reference](https://learn.chatgpt.com/docs/config-file/config-reference)).

Keyring: `cli_auth_credentials_store` takes `file`, `keyring`, `auto`, or `ephemeral`. The default is `file`: `#[default] File` in `codex-rs/config/src/types.rs`. The Linux keyring backend is the `keyring` crate with the `linux-native-async-persistent` feature plus `secret-service` 4 (`codex-rs/keyring-store/Cargo.toml`). The probe connected to no D-Bus socket.

### Token refresh

Source: `codex-rs/login/src/auth/manager.rs` and `storage.rs` on `main`.

- Before a request, `AuthManager::auth()` calls `proactive_refresh_reason`. It refreshes when the access token's JWT `exp` is at or before `now + CHATGPT_ACCESS_TOKEN_REFRESH_WINDOW_MINUTES` (5 minutes). When no `exp` parses, it refreshes when `last_refresh < now - Duration::days(TOKEN_REFRESH_INTERVAL)` (8 days).
- On a 401, `UnauthorizedRecovery` reloads `auth.json`, then refreshes.
- `refresh_and_persist_chatgpt_token` calls `persist_tokens`, which sets `last_refresh = Utc::now()` and calls `storage.save`.
- `FileAuthStorage::save` opens `auth.json` with `truncate(true).write(true).create(true)`, mode 0600 on creation, then `write_all` and `flush`. There is no temp file and no rename.
- Docs agree: "Codex refreshes tokens automatically during use before they expire" ([Codex authentication](https://learn.chatgpt.com/docs/auth)).
- This machine confirms the in-place write: `~/.codex/auth.json` has birth time 2026-09-28 and mtime 2026-10-25 19:22:55, equal to its `last_refresh` field. No refresh happened in the probe.

## Pi: `pi --mode json`

### Harness home

`PI_CODING_AGENT_DIR` overrides the agent directory, default `~/.pi/agent`. `PI_CODING_AGENT_SESSION_DIR` overrides session storage and `--session-dir` overrides both; the `sessionDir` setting ranks below them. `PI_PACKAGE_DIR` overrides the package directory ([Environment variables](https://github.com/badlogic/pi-mono/blob/main/packages/coding-agent/docs/environment-variables.md), shipped in the package as `docs/environment-variables.md`; [Configuration](https://github.com/badlogic/pi-mono/blob/main/packages/coding-agent/docs/configuration.md); [Sessions](https://github.com/badlogic/pi-mono/blob/main/packages/coding-agent/docs/sessions.md)). The name is built in `dist/config.js`: `` `${APP_NAME.toUpperCase()}_CODING_AGENT_DIR` ``.

`--mode json` runs the supplied prompts, writes JSONL events, and exits; `-p` is not needed for that ([CLI](https://github.com/badlogic/pi-mono/blob/main/packages/coding-agent/docs/cli.md)).

### Files

Every path under `<home>` is relocated by `PI_CODING_AGENT_DIR`; the session file follows `PI_CODING_AGENT_SESSION_DIR` as well.

| Path | Access in the probe | Source |
| --- | --- | --- |
| `<home>/auth.json` | Read once. The read took the lock: `mkdir auth.json.lock`, then `rmdir`. Not written. | Trace; `dist/core/auth-storage.js` |
| `<home>/settings.json` | Read; `settings.json.lock` created and removed 4 times | Trace |
| `<home>/models.json`, `<home>/models-store.json` | Read; `models-store.json.lock` created and removed | Trace |
| `<home>/sessions/<cwd-key>/<ts>_<uuid>.jsonl` | Created with `O_EXCL`, then appended: the session | Trace; [Sessions](https://github.com/badlogic/pi-mono/blob/main/packages/coding-agent/docs/sessions.md) |
| `<home>/extensions/*.ts` | Read | Trace |
| `<home>/skills/`, `<home>/prompts/`, `<home>/themes/`, `<home>/mcp.json`, `<home>/AGENTS.md` | Read when present | [Configuration](https://github.com/badlogic/pi-mono/blob/main/packages/coding-agent/docs/configuration.md) |
| `<home>/install/update.lock` | Created and removed; `install/managed-install.json` and `install/staging` read | Trace |
| `~/.agents/skills` | Existence checked | Trace |
| `~/.config/gcloud/application_default_credentials.json` | `stat` 8 times by the Google provider SDK | Trace |
| `/tmp/node-compile-cache/<node-version>/` | Node's compile cache, written through temp files and rename | Trace |
| `/tmp/jiti` | `mkdir` by the extension loader | Trace |
| Working directory and every parent up to `/`: `AGENTS.md`, `AGENTS.override.md`, `CLAUDE.md`, `.agents/skills`, `.pi/` | Existence checked | Trace |

Every lock is a `proper-lockfile` directory named `<file>.lock` next to the file, created with `mkdir` and removed with `rmdir`. `AuthStorage.reload()` runs inside `withLock`, and `withLock` calls `ensureFileExists`, which writes `{}` when `auth.json` is missing. The agent directory therefore needs `mkdir` permission for a plain read of the credentials. `dist/main.js` selects the lock-free `ReadOnlyAuthStorage` only for `pi auth <command> --no-refresh`; a run always uses the locking storage.

Network switches: `PI_OFFLINE` disables automatic network activity including the model catalog refresh, `PI_SKIP_VERSION_CHECK` disables the `pi.dev` latest-version request, `PI_TELEMETRY=0` disables install and update telemetry ([Environment variables](https://github.com/badlogic/pi-mono/blob/main/packages/coding-agent/docs/environment-variables.md)). The probe opened no connection to `pi.dev`.

### Token refresh

- `pi-ai/dist/models.js` refreshes a stored OAuth credential when `Date.now() >= stored.expires`. The Anthropic OAuth provider stores `expires = now + expires_in - 5 minutes` (`pi-ai/dist/auth/oauth/anthropic.js`).
- The refreshed credential goes through `AuthStorage.withLock`: `mkdir auth.json.lock`, `writeFileSync(authPath, next, { mode: 0o600 })`, `rmdir`. The write is in place; there is no rename (`dist/core/auth-storage.js`).
- This machine holds an Anthropic API key in `auth.json`, so no refresh could be probed. The file's birth time 2026-09-28 and mtime 2026-10-19 confirm that its last write was in place.
- A `!command` value in `auth.json` makes Pi fetch the key from a command at use time, without writing it to disk ([Providers](https://github.com/badlogic/pi-mono/blob/main/packages/coding-agent/docs/providers.md#load-an-api-key-from-a-command)).

## What each harness needs writable to run

| Harness | Needs writable | Evidence |
| --- | --- | --- |
| Claude Code | The whole `<home>`: `.claude.json` is renamed into place several times per run, `sessions/`, `projects/`, `plugins/*/.in_use/`, `cache/`, `backups/`. `~/.cache/claude-cli-nodejs/` for MCP logs. `$CLAUDE_CODE_TMPDIR/claude-<uid>/`. | Trace |
| Codex CLI | The whole `$CODEX_HOME`: SQLite files with WAL, `tmp/arg0/` helper executables, `thread-writer-locks/`, `sessions/`, `shell_snapshots/`, `.tmp/`. | Trace |
| Pi | `<home>` for the `*.lock` directories, `<home>/sessions/` or the session directory, `/tmp` for Node's compile cache. | Trace; `auth-storage.js` |

Whether any harness tolerates a read-only home, with the writes above failing, was not probed.

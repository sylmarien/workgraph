# Harness files in a non-interactive run

Research for [#291](https://github.com/sylmarien/workgraph/issues/291), part of the map [#289](https://github.com/sylmarien/workgraph/issues/289).

This note lists the files that `claude -p`, `codex exec`, and `pi` read and write during a non-interactive run. It covers credential refresh, refresh token rotation, and the files that a session resume needs.

## Method and sources

- Versions: Claude Code 2.1.310, Codex CLI 0.162.0, Pi 1.4.0 (`@earendil-works/pi-coding-agent`).
- Probes ran on 2026-10-26 on this host. Each probe ran the harness under `strace -f -e trace=%file,rename,renameat2`, with `env -i`, a scratch `HOME`, and a scratch harness home that held a copy of the credentials file. The argv matched `src/workgraph/claude.py`, `codex.py`, and `pi.py` closely, with a cheap model and a one-line prompt.
- No probe triggered a token refresh. The Claude access token had 2.5 h left, the Codex access token had 9 days left, and the Pi credential is an API key. Every credentials file had the same SHA-256 after the probes as before.
- A forced refresh was not run. A refresh from a copy would rotate the refresh token and could leave the real file stale. The refresh behaviour below therefore comes from documentation and source code.
- Claude Code is closed source. Its facts come from the official docs, the probes, and the minified JavaScript in the installed binary (`~/.local/share/claude/versions/2.1.310`). Codex facts come from the docs and `openai/codex` at tag `rust-v0.162.0`. Pi facts come from its bundled docs and the `dist/` JavaScript of the installed package.

Trust labels used below: **doc** (official documentation), **src** (source code, readable or minified), **probe** (observed on this host).

## Summary

| | Claude Code | Codex CLI | Pi |
| --- | --- | --- | --- |
| Home variable | `CLAUDE_CONFIG_DIR` (default `~/.claude`) | `CODEX_HOME` (default `~/.codex`) | `PI_CODING_AGENT_DIR` (default `~/.pi/agent`) |
| Credentials file | `<home>/.credentials.json` | `<home>/auth.json` | `<home>/auth.json` |
| Refresh in a non-interactive run | Yes, when the access token expires within 5 min | Yes, when the access token expires within 5 min, or after a 401 | Yes, for OAuth credentials, when the token expires within 5 min |
| Credentials write | Temp file and rename. In-place rewrite when the rename fails with `EBUSY`, `EXDEV`, `EPERM`, or `EEXIST` | In place: `open(O_TRUNC)` and write | In place: `writeFileSync` |
| Lock next to the credentials | `<home>/.oauth_refresh.lock` and `<realpath(home)>.lock` in the parent directory | None | `<home>/auth.json.lock` directory |
| Refresh token rotates | A refresh response can carry a new refresh token, and the client stores it | Yes. The server rejects a reused refresh token | A refresh stores the `refresh_token` of the response |
| Resume needs | Credentials and `<home>/projects/<cwd-slug>/<session>.jsonl` | Credentials and `<home>/sessions/YYYY/MM/DD/rollout-*-<id>.jsonl` | Credentials and `<home>/sessions/<cwd-slug>/<ts>_<id>.jsonl` |

The installed binaries live under the default homes: Codex in `~/.codex/packages/`, Pi in `~/.pi/agent/install/` and `~/.pi/agent/bin/`, Claude in `~/.local/share/claude/`. A mount over the default home path hides the Codex and Pi binaries (probe).

## Claude Code

### Home and file locations

- `CLAUDE_CONFIG_DIR` moves every `~/.claude` path, including `.credentials.json`, settings, session history, and plugins (doc: [authentication](https://code.claude.com/docs/en/authentication#credential-management), [claude-directory](https://code.claude.com/docs/en/claude-directory)).
- With `CLAUDE_CONFIG_DIR` set, `.claude.json` lives at `$CLAUDE_CONFIG_DIR/.claude.json`, not at `~/.claude.json` (probe). The docs name the file `~/.claude.json` and do not state its location under `CLAUDE_CONFIG_DIR`.
- Without `CLAUDE_CONFIG_DIR`, the files are `~/.claude.json` and `~/.claude/` (probe).
- `HOME` stays in use with `CLAUDE_CONFIG_DIR` set (probe):
  - `~/.cache/claude-cli-nodejs/<cwd-slug>/mcp-logs-<server>/<timestamp>.jsonl` is written for each claude.ai connector.
  - `~/.config/anthropic/active_config` and `~/.config/anthropic/configs/default.json` are read (Anthropic profiles, doc).
  - `~/.gitconfig` and `~/.config/git/config` are read.
- Outside both homes, the run writes `/tmp/claude-<uid>/` (scratchpad and an fswatch probe) and a socket under `/tmp/cc-socks/<pid>.sock` (probe). `CLAUDE_CODE_TMPDIR` moves the temp tree (doc).
- The run reads `CLAUDE.md`, `CLAUDE.local.md`, `AGENTS.md`, and `.claude/settings*.json` in the working directory and its parents (probe).

### Files written during one `claude -p` run (probe)

| Path under the home | Write pattern |
| --- | --- |
| `.claude.json` | About 15 rewrites per run. Each writes `.claude.json.tmp.<pid>.<hex>` and renames it over the target. A `.claude.json.lock` directory is created and removed around each write |
| `backups/.claude.json.backup.<ms>` | One copy before the first rewrite. Five newest are kept (doc) |
| `projects/<cwd-slug>/<session>.jsonl` | The transcript, appended |
| `projects/<cwd-slug>/memory/` | Created empty |
| `sessions/<pid>.json` | Created at start and unlinked at exit |
| `sessions/<pid>.<hash>.key` | Written through `.key.tmp.<hex>` and a rename |
| `.credentials.json` | Read about 23 times. Not written when no refresh is due |

The run also probes for `settings.json`, `plugins/*.json`, `skills/`, `cache/model-catalog/masked-ids.json`, `mcp-needs-auth-cache.json`, and `state/*.json`. They were absent in the scratch home.

### Token refresh (src)

- The refresh check is `now + 300000 >= expiresAt`. The CLI refreshes when the access token expires within 5 minutes. The observed `expiresAt` is about 8 h after the last refresh. A run of more than 8 h, or a run that starts within 5 minutes of expiry, refreshes in the middle of a non-interactive run.
- Before a refresh, the CLI takes two locks: `<home>/.oauth_refresh.lock` and a legacy lock `<realpath(home)>.lock`. The legacy lock is a sibling of the home directory, in its parent. A failure to take the legacy lock is logged and does not stop the refresh. Contention on either lock (`ELOCKED`) makes the CLI retry up to 5 times.
- The refresh posts `grant_type=refresh_token` and stores `refresh_token` from the response. When the response omits it, the CLI keeps the old one (`refresh_token: j = e`).
- The plaintext credential store writes through a helper that creates `<target>.tmp.<8 hex>`, writes it, and renames it over the target. When the rename fails with `EXDEV`, `EPERM`, `EEXIST`, or `EBUSY`, the helper reopens the target and rewrites it in place with truncate and write. A rename over a single-file bind mount fails with `EBUSY`, so the credentials file reaches the in-place path.
- The temp file is created in the directory of the target. The credentials writer does not set the option that falls back to an in-place write when the temp file cannot be created. A read-only parent directory therefore makes the credentials write fail (src, not observed).

### Single-file bind mounts (probe)

A rootless podman container mounted `.claude.json` and `.credentials.json` as two single-file bind mounts into a container `CLAUDE_CONFIG_DIR` on a tmpfs. `claude -p` answered. The host `.claude.json` kept its inode and grew from 57,536 to 62,544 bytes, so the rewrites reached the host file in place. The mount-point directory was owned by root inside the container.

### Resume (probe)

A fresh `CLAUDE_CONFIG_DIR` with only `.credentials.json` and `projects/<cwd-slug>/<session>.jsonl` resumed the session with `--resume <id>` from the same working directory. The answer used the earlier turn. `.claude.json` is not needed for a resume. `<cwd-slug>` is the working directory path with every non-alphanumeric character replaced by `-`, so a resume must run from the same path.

## Codex CLI

### Home and file locations

- `CODEX_HOME` sets the home. The default is `~/.codex`. A `CODEX_HOME` that does not exist or is not a directory is a fatal error (src: `codex-rs/utils/home-dir/src/lib.rs:13`).
- `cli_auth_credentials_store` selects `file` (default, `$CODEX_HOME/auth.json`), `keyring`, `auto`, or `ephemeral` (doc: [auth](https://learn.chatgpt.com/docs/auth), src: `codex-rs/config/src/types.rs:136`).
- With `HOME` and `CODEX_HOME` both set to scratch directories, the run touched nothing under the real home except the binary in `~/.codex/packages/` (probe). It read `$HOME/.profile` and `$HOME/.bashrc` for the shell snapshot.
- `codex` refuses to create its PATH helper binaries under `/tmp` and prints a warning. The run continues (probe).

### Files written during one `codex exec` run (probe)

| Path under `CODEX_HOME` | Write pattern |
| --- | --- |
| `sessions/YYYY/MM/DD/rollout-<ts>-<thread-id>.jsonl` | The rollout, opened with `O_APPEND` |
| `state_5.sqlite`, `logs_2.sqlite`, `goals_1.sqlite`, `memories_1.sqlite`, `queue_1.sqlite`, `thread_history_1.sqlite` | SQLite databases with `-journal`, `-wal`, and `-shm` files created and removed next to them |
| `models_cache.json` | `open(O_TRUNC)` and write |
| `cache/codex_apps_server_info/*.json`, `cache/codex_apps_tools/*.json` | Temp file `.tmpXXXX` and a rename |
| `plugins/cache/openai-curated-remote/...` | Remote plugins downloaded through `plugins/.remote-plugin-install-staging/` |
| `skills/.system/...` | Bundled system skills extracted |
| `shell_snapshots/<thread-id>.<n>.sh` | Temp file and a rename |
| `thread-writer-locks/.coordination.lock`, `thread-writer-locks/<thread-id>.lock` | Lock files |
| `.sandbox_migration`, `installation_id` | Written once, `.sandbox_migration` through a temp file and a rename |
| `auth.json` | Read 4 times. Not written when no refresh is due |

The run reads `config.toml`, `hooks.json`, `environments.toml`, `rules/default.rules`, `AGENTS.md`, `AGENTS.override.md`, `agents/`, and `.env` under `CODEX_HOME` when they exist.

### Token refresh

- Codex refreshes ChatGPT tokens during a normal run before they expire (doc: [auth](https://learn.chatgpt.com/docs/auth)). "Any normal Codex run can refresh the session." A 401 triggers a refresh and a retry (doc: [CI/CD auth](https://learn.chatgpt.com/docs/auth/ci-cd-auth)).
- Every call to `AuthManager::auth()` checks `should_refresh_proactively`. It refreshes when the access token JWT expires within 5 minutes. When the token has no readable expiry, it refreshes when `last_refresh` is older than 8 days (src: `codex-rs/login/src/auth/manager.rs:203-204`, `2391-2400`, `3001-3023`). The observed access token lives 10 days from `last_refresh`.
- `persist_tokens` loads `auth.json`, replaces the tokens the response carries, sets `last_refresh`, and saves (src: `manager.rs:1599-1622`).
- The file backend saves with `OpenOptions::truncate(true).write(true).create(true)`, mode `0600`, then `write_all`. The write is in place. There is no temp file, no rename, and no lock file (src: `codex-rs/login/src/auth/storage.rs:214-231`).
- Before a refresh, Codex reloads `auth.json` from disk and skips the refresh when the file changed under the same account (src: `manager.rs:2841-2870`).

### Refresh token rotation

- The refresh response carries an optional `refresh_token`, and Codex stores it when present (src: `manager.rs:1599-1622`, `1710-1715`).
- The server answers a reused refresh token with the error code `refresh_token_reused`. Codex reports it as a permanent failure: "Your access token could not be refreshed because your refresh token was already used. Please log out and sign in again." (src: `manager.rs:207`, `1680-1705`).
- The docs tell CI users to keep one `auth.json` per runner or serialized stream, not to share one file across concurrent jobs or machines, and to reseed when "another machine or concurrent job rotated the token first" (doc: [CI/CD auth](https://learn.chatgpt.com/docs/auth/ci-cd-auth)).
- A stale copy of `auth.json` therefore fails at its next refresh once another copy has refreshed.

### Resume (probe)

A fresh `CODEX_HOME` with only `auth.json` and the rollout file resumed the thread with `codex exec resume <id>`. The answer used the earlier turn. The SQLite databases are not needed for a resume.

## Pi

### Home and file locations

- `PI_CODING_AGENT_DIR` overrides the agent directory. The default is `~/.pi/agent` (doc: `docs/environment-variables.md`, src: `dist/config.js` `getAgentDir`).
- `PI_CODING_AGENT_SESSION_DIR` and `--session-dir` move session storage only (doc).
- With `HOME` and `PI_CODING_AGENT_DIR` both scratch, the run read only `$HOME/.agents/skills` and `$HOME/.config/gcloud/application_default_credentials.json` under `HOME`. Both were absent (probe).
- Pi's own containerization guide says that mounting `~/.pi/agent` exposes credentials, settings, extensions, and sessions (doc: `docs/containerization.md`).

### Files written during one `pi --mode json` run (probe)

| Path under the agent dir | Write pattern |
| --- | --- |
| `sessions/--<cwd-slug>--/<ts>_<session-id>.jsonl` | The session file, written in place |
| `models-store.json` | `open(O_TRUNC)` and write under a `models-store.json.lock` directory |
| `auth.json.lock` | Directory created and removed around the credential read |
| `auth.json` | Read. Not written for an API key |

The run probes `settings.json`, `models.json`, `mcp.json`, `keybindings.json`, `extensions/`, `skills/`, `prompts/`, `themes/`, `tools/`, `SYSTEM.md`, and `APPEND_SYSTEM.md` in the agent dir.

### Token refresh (src)

- The credential on this host is an Anthropic API key (`"type": "api_key"`), so no refresh applies. The facts below cover OAuth credentials, such as `/login` with a Claude subscription.
- Pi refreshes an OAuth credential when it expires within 5 minutes (`DEFAULT_OAUTH_MINIMUM_VALIDITY_MS`, `pi-ai/dist/auth/resolve.js`). The check runs for each request, in every mode.
- The refresh runs inside `credentials.modify`, under a `proper-lockfile` lock. The lock is the directory `auth.json.lock` next to `auth.json`. Under the lock, Pi re-reads the file and skips the refresh when another process already refreshed.
- The write is `writeFileSync(authPath, next, { mode: 0o600 })`, in place, with no rename (src: `dist/core/auth-storage.js`).
- The Anthropic refresh stores `data.refresh_token` from the response as the new refresh token (src: `pi-ai/dist/auth/oauth/anthropic.js` `refreshAnthropicToken`).

### Resume (probe)

A fresh agent dir with only `auth.json` and the session file resumed with `--session <id>` from the same working directory. The answer used the earlier turn. `models-store.json` is not needed. Pi groups sessions by working directory (doc: `docs/sessions.md`).

## Consequences for a bind-mounted harness home

These follow from the facts above.

- A single-file bind mount of a credentials file survives a Claude refresh only through the in-place fallback. The Claude refresh also needs a writable home directory for the temp file and `.oauth_refresh.lock`, and a writable parent for the legacy lock.
- Codex writes `auth.json` in place, so a single-file bind mount of it receives a refresh.
- Pi writes `auth.json` in place, but it creates `auth.json.lock` next to the file. The directory that holds the bind-mounted file must be writable.
- `.claude.json` is rewritten through rename on every run. A single-file bind mount of it works through the same in-place fallback (probe).
- A prepared copy of a credentials file is a second holder of the same refresh token. Codex rejects the older copy after the other copy refreshes. Claude and Pi store a new refresh token on each refresh. Whether Anthropic invalidates the old refresh token is not established.

## Not established

- Whether Anthropic invalidates the previous refresh token after a refresh. No Anthropic document states it, and a forced refresh from a copy was not run.
- The Claude credentials write path under a real refresh. The rename and in-place fallback come from the minified code and from the `.claude.json` probe, which uses a separate writer with the same fallback set.
- Pi OAuth refresh in practice. This host holds only an API key for Pi.

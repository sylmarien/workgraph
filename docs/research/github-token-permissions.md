# GitHub token permissions per bundled node

Research for issue #301, part of the container support design map (#289).

## Question

Which fine-grained GitHub token permission does each `gh` and `git` command of
the bundled agents need, and are the permission categories precise enough to
give each node only the writes its scenario allows?

## Sources

- [S1] GitHub Docs, "Permissions required for fine-grained personal access tokens",
  <https://docs.github.com/en/rest/authentication/permissions-required-for-fine-grained-personal-access-tokens>.
  The tables under "Repository permissions for Issues / Pull requests / Contents / Metadata".
- [S2] GitHub Docs, REST reference pages, "Fine-grained access tokens" note under each endpoint:
  <https://docs.github.com/en/rest/issues/comments>, <https://docs.github.com/en/rest/issues/issues>,
  <https://docs.github.com/en/rest/pulls/pulls>.
- [S3] GitHub Docs, "Choosing permissions for a GitHub App", section "Choosing permissions for Git access",
  <https://docs.github.com/en/apps/creating-github-apps/registering-a-github-app/choosing-permissions-for-a-github-app>.
- [S4] GitHub Docs, "Forming calls with GraphQL", section "Authenticating with GraphQL",
  <https://docs.github.com/en/graphql/guides/forming-calls-with-graphql>.
- [S5] gh CLI source, `cli/cli` at `trunk` (downloaded 2026-10-26):
  `pkg/cmd/issue/shared/lookup.go`, `pkg/cmd/pr/shared/finder.go`,
  `pkg/cmd/pr/shared/commentable.go`, `api/queries_comments.go`,
  `pkg/cmd/pr/shared/editable_http.go`, `api/queries_pr.go`,
  `pkg/cmd/pr/create/create.go`, `api/queries_repo.go`, `api/queries_user.go`,
  `pkg/cmdutil/auth_check.go`, `internal/update/update.go`,
  `internal/telemetry/telemetry.go`, `internal/config/config.go`.
- [S6] `gh help environment` of gh 2.103.2.
- [S7] Local probe with gh 2.103.2 on 2026-10-26, described under "Probe".

## Commands the bundled agents run

`grep -n 'gh \|git push\|git fetch' src/workgraph/definitions/agents/*.md` gives these commands.

| Agent definitions | Command |
|---|---|
| every `wg_*` agent | `gh issue view <number> --comments` |
| implement, acceptance, every reviewer, plan, design | `gh api repos/<o>/<r>/issues/<n> --jq .body` |
| implement, acceptance, every reviewer, plan, design | `gh api repos/<o>/<r>/issues/comments/<id> --jq .body` |
| design, plan, diagnose, pr | `gh api repos/<o>/<r>/issues/<n>/comments [--paginate]` |
| design, plan, pr | `gh api --method PATCH repos/<o>/<r>/issues/comments/<id> -F body=@-` |
| design, plan, diagnose | `gh issue comment <n> --body-file <file>` |
| design | `gh issue edit <n> --body-file <file>` |
| pr | `gh pr view --json number,state` |
| pr | `gh pr create --title ... --body-file -` |
| pr | `gh pr edit <n>` |
| pr | `gh pr comment <n> --body-file -` |
| pr, every reviewer | `git fetch origin main` |
| pr | `git push --force-with-lease -u origin HEAD` |

design, plan, and diagnose also name `curl` against
`https://api.github.com/repos/<o>/<r>/issues/<n>` and `/comments` with
`GITHUB_TOKEN` as the fallback when `gh` is unavailable. That fallback hits the
same REST endpoints as the `gh api` rows.

## Permission per command

"Level" is the access level of the fine-grained token's repository permission.
"Either" means the endpoint accepts any one of the listed permissions.

| Command | Endpoint | Permission | Level | Source |
|---|---|---|---|---|
| `gh issue view` | GraphQL `repository.issueOrPullRequest` | Issues | read | S5 lookup.go; S4 |
| `gh api repos/../issues/<n>` | `GET /repos/{o}/{r}/issues/{n}` | Issues | read | S1, S2 |
| `gh api repos/../issues/<n>/comments` | `GET /repos/{o}/{r}/issues/{n}/comments` | Issues or Pull requests | read | S1, S2 |
| `gh api repos/../issues/comments/<id>` | `GET /repos/{o}/{r}/issues/comments/{id}` | Issues or Pull requests | read | S1, S2 |
| `gh api --method PATCH repos/../issues/comments/<id>` | `PATCH /repos/{o}/{r}/issues/comments/{id}` | Issues or Pull requests | write | S1, S2 |
| `gh issue comment` | GraphQL mutation `addComment` (REST equivalent `POST /repos/{o}/{r}/issues/{n}/comments`) | Issues or Pull requests | write | S5 commentable.go, queries_comments.go; S1, S2 |
| `gh issue edit --body-file` | GraphQL mutation `updateIssue` (REST equivalent `PATCH /repos/{o}/{r}/issues/{n}`) | Issues or Pull requests | write | S5 editable_http.go; S1, S2 |
| `gh pr view` | GraphQL `repository.pullRequest` or `repository.pullRequests(headRefName:)` | Pull requests | read | S5 finder.go; S1 |
| `gh pr create` | GraphQL `viewer.login`, `repository` with `viewerPermission`, mutation `createPullRequest` (REST equivalent `POST /repos/{o}/{r}/pulls`) | Pull requests | write | S5 create.go, queries_pr.go, queries_user.go; S1, S2 |
| `gh pr edit` | GraphQL mutation `updatePullRequest` (REST equivalent `PATCH /repos/{o}/{r}/pulls/{n}`) | Pull requests | write | S5 edit.go; S1, S2 |
| `gh pr comment` | GraphQL mutation `addComment` on the pull request node (REST equivalent `POST /repos/{o}/{r}/issues/{n}/comments`) | Issues or Pull requests | write | S5 commentable.go; S1, S2 |
| `git fetch origin main` over HTTPS | Git smart HTTP | Contents | read | S3 |
| `git push` over HTTPS | Git smart HTTP | Contents | write | S3 |
| every command | implicit | Metadata | read | S1 (mandatory on every fine-grained token) |

Notes on the table:

- The REST tables of S1 mark `GET /issues/{n}` and `GET /pulls/{n}` differently.
  `GET /repos/{o}/{r}/issues/{n}` appears only under Issues (read).
  `GET /repos/{o}/{r}/pulls/{n}` appears under Pull requests (read) and under Contents (read).
- GitHub documents fine-grained permissions per REST endpoint only. The GraphQL
  rows map each `gh` mutation to the REST endpoint that performs the same write.
  S4 states that the GraphQL API accepts a fine-grained personal access token and
  that the token's permissions decide what the query may read, with
  `issues:read` as the example. A probe with a scoped token did not run (see
  "Not verified").
- `gh pr create` with a branch that is already pushed makes no `git push`.
  `create.go` pushes only when the branch is not on any remote (`handlePush`,
  comment at line 1333). The `pr` node pushes before it calls `gh pr create`.
- A push that changes a file under `.github/workflows/` needs the Workflows
  permission in addition to Contents write (S3).

## Answers to the ticket

### Permission and level per command

The table above gives it. In summary:

- Reads of issues and comments: Issues read. Comment reads also accept Pull requests read.
- `gh issue comment`, `gh issue edit`, `PATCH .../issues/comments/<id>`: Issues write. Pull requests write also works.
- `gh pr view`: Pull requests read.
- `gh pr create`, `gh pr edit`: Pull requests write.
- `gh pr comment`: Issues write or Pull requests write.
- `git fetch`: Contents read. `git push`: Contents write.

### A comment on a pull request: Issues write or Pull requests write

Either one. S2, "Create an issue comment": "The fine-grained token must have at
least one of the following permission sets: Issues repository permissions
(write), Pull requests repository permissions (write)". S1 lists
`POST /repos/{o}/{r}/issues/{n}/comments` under both Issues and Pull requests
with the "multiple or alternative permissions" marker. The docs do not
condition the choice on whether the number is an issue or a pull request. A
token with Pull requests write and no Issues permission therefore also grants
comments on issues according to the docs. This cross-grant is not probed.

### `gh issue comment` without `gh issue edit`

Not possible with fine-grained permissions. Both `POST .../issues/{n}/comments`
and `PATCH .../issues/{n}` sit in the same cell: Issues write (or Pull requests
write) (S1, S2). Fine-grained tokens have no permission below the category
level. The same holds for `PATCH .../issues/comments/{id}`, which edits any
comment the token's owner may edit, and for `POST .../issues` (create an
issue), `PUT .../issues/{n}/labels`, and closing an issue through
`PATCH .../issues/{n}`. A token that may post a comment may also rewrite the
issue body, change labels, and close the issue.

### `gh` on a public repository without a token

`gh` refuses. With no token in the environment and no host in the
configuration directory, `gh issue view 1 -R cli/cli` and
`gh api repos/cli/cli/issues/1` exit with code 4 and print
"To get started with GitHub CLI, please run: gh auth login / Alternatively,
populate the GH_TOKEN environment variable with a GitHub API authentication
token." (S7). The check is `cmdutil.CheckAuth` in `auth_check.go`: it returns
true only when an environment token exists or the config lists at least one
host; only `help`, completion, and commands annotated `skipAuthCheck`
(`version`, `config`, `auth`, `alias`, `completion`, `extension`,
`release download`, `attestation`, and a few others) bypass it (S5). `issue`,
`pr`, and `api` are not annotated.

The REST endpoints themselves accept unauthenticated reads of public resources
(S2: "This endpoint can be used without authentication ... if only public
resources are requested"), and every fine-grained token includes read access to
public repositories (S4). The `curl` fallback in design, plan, and diagnose
therefore reads a public issue without a token. `gh` does not.

### Read-only configuration directory and files written

`gh` tolerates a read-only configuration directory and a read-only state
directory for a non-interactive command. Probe (S7), `gh issue view 301` with
`GH_TOKEN` set:

| Setup | Exit | Files written |
|---|---|---|
| `GH_CONFIG_DIR` empty directory, `XDG_STATE_HOME` empty directory | 0 | `$XDG_STATE_HOME/gh/device-id` (36 bytes) |
| `GH_CONFIG_DIR` read-only copy of `~/.config/gh`, `XDG_STATE_HOME` read-only directory | 0 | none; one `mkdirat(.../gh)` fails with `EACCES`, gh ignores it |
| same as the previous row, `gh api repos/.../issues/301` | 0 | none; same ignored `EACCES` |
| `GH_TOKEN`, `GH_TELEMETRY=false`, empty directories | 0 | none |

Details:

- `gh` writes nothing into `GH_CONFIG_DIR` when the token comes from `GH_TOKEN`.
  It writes `config.yml`/`hosts.yml` only on `gh auth login` and on a config
  format migration (`config.go`, `Migrate` calls `Write`).
- The only file a non-interactive command writes is the telemetry device id in
  the state directory (`internal/telemetry/telemetry.go`, `stateDirFunc` +
  `os.CreateTemp(stateDir, "device-id.tmp.*")`). `GH_TELEMETRY=false` or
  `DO_NOT_TRACK=1` disables it (S6). The strace of the run that wrote
  `device-id` shows no `send-telemetry` child process.
- The update checker writes `state.yml` into the state directory, but only when
  stdout and stderr are terminals and `CI` is unset (`update.go`,
  `shouldCheckForUpdate`). `GH_NO_UPDATE_NOTIFIER=1` disables it (S6). A node
  run with piped output never triggers it.
- The state directory is `$XDG_STATE_HOME/gh`, falling back to
  `~/.local/state/gh`. The config directory is `GH_CONFIG_DIR`, falling back to
  `$XDG_CONFIG_HOME/gh` and `~/.config/gh` (S6).

A container that mounts `~/.config/gh` read-only or mounts nothing and passes
`GH_TOKEN` works for every command in the table. Setting `GH_TELEMETRY=false`
and `GH_NO_UPDATE_NOTIFIER=1` removes every file write.

## Recommended permission set per node

Every fine-grained token carries Metadata read. The repository access of the
token is the project repository only.

| Node group | Nodes | Permissions |
|---|---|---|
| read-only | implement, test-review, spec-review, standards-review, overengineering-review, acceptance, dispatch | Issues read, Contents read |
| issue writers | design, plan, diagnose | Issues write, Contents read |
| pr | pr | Contents write, Pull requests write |

Reasons:

- Contents read is needed only for `git fetch origin main` over HTTPS in the
  reviewers and `pr`. With an SSH remote or a mounted `.git` that already holds
  `origin/main`, the read-only nodes need Contents read only for the fetch.
  On a public repository the fine-grained token reads contents without the
  permission (S4).
- The `pr` node posts the acceptance comment through `gh pr comment` and edits
  it through `PATCH .../issues/comments/{id}`. Both accept Pull requests write,
  so the `pr` token needs no Issues permission.
- Issues write for design, plan, and diagnose also grants label changes,
  issue creation, and closing. The category has no finer split. A node with
  Issues write can edit any comment its token owner may edit, on any issue of
  the repository.
- Two tokens cover the three groups when the read-only nodes receive the issue
  writers' token with the understanding that they then hold Issues write. The
  scenario in #290 asks for read-only implementers and reviewers, so three
  tokens match the scenarios: `read` (Issues read, Contents read),
  `issues` (Issues write, Contents read), `pr` (Contents write, Pull requests
  write).

## Not verified

- No run with a scoped fine-grained token happened. Every permission claim comes
  from S1, S2, S3, and S4. The GraphQL mutations `addComment`, `updateIssue`,
  `createPullRequest`, and `updatePullRequest` are mapped to their REST
  equivalents; GitHub does not publish a per-mutation permission table.
- The claim that Pull requests write alone allows `gh pr comment` and the
  `PATCH .../issues/comments/{id}` on the pull request comes from S1 and S2 and
  was not probed.
- `gh pr create` queries `viewer { login }`. Any fine-grained token answers that
  query for its owner; this was not probed with a token that has no user
  permissions.
- The probe used gh 2.103.2 on Linux. Older gh versions without telemetry write
  no `device-id`.

## Probe

Script: a temporary copy of `~/.config/gh` and `~/.local/state/gh`, `chmod -R
a-w`, then

```
strace -f -o <log> -e trace=openat,open,creat,mkdir,mkdirat,rename,renameat,renameat2,unlink,unlinkat,chmod,fchmodat \
  env -u GITHUB_TOKEN GH_TOKEN=<token> GH_CONFIG_DIR=<dir> XDG_STATE_HOME=<dir> HOME=<empty dir> \
  gh issue view 301
```

filtered to calls with `O_WRONLY|O_RDWR|O_CREAT|O_TRUNC`, `mkdir*`, `rename*`,
`unlink*`, or `chmod*` outside `/proc`, `/sys`, `/dev`, `/etc`, `/usr`,
`/lib`, `/snap`, `/run`, and `.git/`. The unauthenticated run used
`env -u GH_TOKEN -u GITHUB_TOKEN GH_CONFIG_DIR=<empty dir> gh issue view 1 -R cli/cli`.
The user's real `~/.config/gh` was not modified.

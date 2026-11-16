# User configuration file

The user configuration file `~/.workgraph/config.toml` holds the settings of
a user for every run. `~` is the home directory.

The file holds the keys `harnesses`, `sandboxing`, `podman`, `mounts`,
`groups`, and `spawn_holder`. `harnesses`, `podman`, `mounts`, and `groups` are
tables. The keys of `harnesses` are `claude`, `codex`, and `pi`. `spawn_holder`
is `"none"` or `"tmux"`, and it defaults to `"none"`.

`workgraph run` and `workgraph resume` read the file once, before they take
the lock. No other command reads it.

## Harnesses

The `[harnesses]` table sets the harness command of each harness. The harness
command is the executable and the leading arguments that every spawn of the
harness runs before the harness arguments.

```toml
[harnesses]
claude = "special-claude.sh"
codex = ["/opt/tools/codex", "--profile", "work"]
pi = "~/bin/pi"
```

A value is a string or a list of strings:

- A string is the executable. workgraph does not split it.
- A list holds the executable, then the leading arguments. workgraph passes
  the items unchanged.
- workgraph expands a leading `~` in the executable. It leaves every later
  list item unchanged.

A missing file, or a `[harnesses]` table that omits a harness, gives the
harness name: `claude`, `codex`, or `pi`.

## Spawns

Every spawn of an agent node runs the harness command of the node's harness,
followed by the harness arguments. This covers the first spawn, the resumed
spawn, the fresh spawn of a fallback, and fanned-out agent node runs. The
harness arguments are the same as without the file.

The stdin of every spawn holds the prompt. A harness command that wraps the
harness forwards its stdin to the harness.

A list that ends with `--` places `--` right before the harness arguments,
for a wrapper that forwards the remaining arguments:

```toml
[harnesses]
claude = ["wrapper", "--"]
```

This setting runs `wrapper`, then `--`, then the Claude arguments, which
start with `-p`.

## Executable resolution

- An executable name without a slash resolves through `PATH`.
- An executable path runs directly. A relative path resolves against the
  target directory, which is the directory that `--directory` names, or the
  current directory without the flag.
- workgraph passes the harness command to the process with no shell. Quotes,
  variables, and pipes have no effect.

workgraph does not check that the executable exists. A missing executable
fails the node run that spawns it. The run prints the following line on
stderr and exits 2:

```
node '<node>': spawn failure: [Errno 2] No such file or directory: '<executable>'
```

With `spawn_holder = "tmux"`, a missing harness executable ends the spawn with
exit code 127 in place of the `spawn failure` line. The stderr file of the node
run holds the message of `/bin/sh`. See [Spawn holder](#spawn-holder).

## Spawn holder

The key `spawn_holder` selects where the spawn of an agent node runs:

```toml
spawn_holder = "tmux"
```

- `"none"` runs every spawn as a child process of workgraph. This is the
  default.
- `"tmux"` runs each agent node spawn in a tmux pane.

With `"tmux"`, the pane holds the first spawn, the resumed spawn, the fresh spawn
of a fallback, and every fanned-out agent node run. The panes of one `run` or `resume` process
share windows; see [Session, window, and pane](#session-window-and-pane). A
command node spawn stays a child process, in a container or on the host as
`sandboxing` selects. The setting applies with both `sandboxing`
values. The spawn holder changes only where the spawn runs.

### Session, window, and pane

- workgraph runs `tmux` from its own `PATH`. It removes `TMUX` from the
  environment of every tmux command, so every command reaches the default
  server of `TMUX_TMPDIR`.
- workgraph uses the tmux session `workgraph`.
- A `run` or `resume` process has a window named
  `<target directory name>-<pid>` for its panes. `<target directory name>` is
  the last component of the real path of the target directory. `<pid>` is the
  process ID of the `run` or `resume` process. Parallel processes get distinct
  windows, because the window name carries the process ID.
- workgraph creates a window in the session `workgraph` when the session
  exists. Otherwise, it creates the session with the window as its first
  window. It creates the session and the window detached.
- A `duplicate session: workgraph` error from tmux means that another process
  created the session first. workgraph then creates its window in that session.
- A `can't find session: workgraph` error from tmux means that the session
  closed between the check and the window creation. workgraph then starts again
  from the check.
- workgraph makes at most 5 attempts to create a window, 0.1 s apart. After the
  last attempt, the node run fails with
  `node '<node>': spawn failure: can't find session: workgraph`.
- workgraph targets windows and panes by the IDs that tmux prints at creation.
- A window is open while it holds a pane that workgraph has not closed.
- At a spawn, workgraph creates the window when the process has no open window.
  Otherwise, it splits the most recently created open window of the process and
  applies the `tiled` layout to that window.
- When tmux refuses a split with `no space for new pane`, workgraph creates
  another window for the process and puts the pane there. The name of that
  window is `<window name>-<k>`, where `<window name>` is
  `<target directory name>-<pid>`. `k` starts at 2 and grows by 1 with each such
  window of the process.
- When the window of a split closed after workgraph chose it, workgraph forgets
  that window and chooses again by the same rule. It creates a window for the
  pane when the process has no other open window.
- The pane title is the node run name `<node>#<n>`, or `<node>#<n>.resume` for
  a resumed spawn.

### Spawn in the pane

- The launch file `<node run>.launch` in `.workgraph/run/` holds the commands
  of the pane. It exists only while the spawn runs.
- The pane starts in the target directory.
- The spawn gets the environment of the tmux server, not the environment of
  workgraph. The harness command resolves through the `PATH` of that
  environment.
- The pane displays nothing. The stdin of the spawn is the prompt file. Its
  stdout and stderr go to the node run output files.

### End of the spawn

workgraph waits for the pane's process to exit and reads the exit status from
tmux. A process that a signal `N` ends gives the exit code `-N`, as a child
process does. workgraph then closes the pane and removes the launch file. tmux
closes the window with its last pane and the session with its last window.

### Cancellation

The hard time limit, an interrupt, and the cancellation of a fan-out each cancel
a spawn in a pane. The cancellation:

1. kills the process group and every descendant of the pane's process with
   SIGKILL,
2. waits for the exit of the pane's process,
3. closes the pane,
4. removes the launch file.

The messages and the exit codes are the same as for a child process. The hard
time limit prints `node '<node>': hard time limit of <n> s reached` on stderr
and exits 2. An interrupt exits 130 and records the stop reason `interrupted`.

### Failures

A failing spawn fails the node run, and the run prints one line on stderr and
exits 2. The lines are:

- `node '<node>': agent exited with code 127` for a harness executable that
  does not exist. The stderr file of the node run holds the message of
  `/bin/sh`.
- `node '<node>': spawn failure: [Errno 2] No such file or directory: 'tmux'`
  for a `PATH` without `tmux`.
- `node '<node>': spawn failure: <reason>` for a tmux command that fails,
  including a split that fails for a reason other than `no space for new pane`
  or a closed window. `<reason>` is the last line that tmux printed on stderr.
- `node '<node>': spawn failure: tmux pane closed` for a pane that closes
  before workgraph reads the exit status.

## Sandboxing

The key `sandboxing` selects the sandboxing mode of a run:

```toml
sandboxing = "podman"
```

- `"podman"` runs each command node run and each script node run in a
  rootless podman container. The container holds the access of the node and
  what workgraph provides.
- `"none"` runs every spawn on the host. This is the default.

`[podman]`, `[mounts.<name>]`, and `[groups]` have no effect with `"none"`.
workgraph validates them in both modes.

## Podman

The `[podman]` table sets the container image and the SELinux setting:

```toml
[podman]
image = "docker.io/library/debian:bookworm-slim"
selinux = "confined"
```

- `image` is a non-empty string. It is required when `sandboxing` is
  `"podman"`.
- `selinux` is `"confined"` or `"disabled"`. It defaults to `"confined"`.
  `"confined"` keeps the SELinux label separation of podman. `"disabled"`
  turns it off.

## Mounts

Each `[mounts.<name>]` table defines a bound mount, a catalog entry that
places a host directory or file at a destination path in the container. A
node lists the name in its `access` setting. The name is a non-empty string of
ASCII letters, digits, `_`, and `-`.

```toml
[mounts.notes]
source = "~/notes"
mode = "ro"

[mounts.cache]
source = "/var/cache/tools"
mode = "rw"
destination = "~/.cache/tools"
```

A mount holds these keys:

- `source` is required. It is an absolute path, `~`, a path that starts with
  `~/`, `"@tree"`, or `"@git"`. A path source is a directory or a file.
  `"@tree"` is the run working tree, the git working tree of the target
  directory. `"@git"` is the run git directory, the common git directory of
  the target directory.
- `mode` is required. It is `"ro"` for a read-only mount or `"rw"` for a
  read-write mount.
- `destination` is optional. It is an absolute path, `~`, or a path that
  starts with `~/`. It is the path of the mount in the container. It defaults
  to the source. A mount with `source = "@tree"` or `source = "@git"` takes no
  `destination`. Its destination is the resolved source.
- `optional` is optional. It is `true` or `false` and defaults to `false`. With
  sandboxing `"podman"`, a missing source of a mount with `optional = true`
  skips the mount; see [Sandboxing](sandboxing.md#access-check).

workgraph expands `~` to the home directory in `source` and `destination`. It
normalizes `destination` lexically, so a trailing `/` has no effect.

## Groups

The `[groups]` table defines groups. A group is a catalog entry that lists
other catalog names, its members. The group name is a non-empty string of
ASCII letters, digits, `_`, and `-`. The value is a non-empty list of members.

```toml
[groups]
system = ["usr", "etc-ssl", "etc-alternatives"]
base = ["system", "notes"]
```

- A member is a mount name or a group name. A group can list another group.
- `[mounts]` and `[groups]` share one name space, so a name defines either a
  mount or a group.
- A group can list a member twice.
- The start check expands the groups of the `access` of each node in place. It
  replaces each group name with its members in list order, and it expands each
  nested group the same way. A name that the expansion meets twice counts once,
  at its first place. See [Sandboxing](sandboxing.md#access-check).

## Validation

`run` and `resume` validate every configured harness, whether the run has an
agent node of that harness or not. They validate `sandboxing`,
`spawn_holder`, `[podman]`, every `[mounts.<name>]`, and `[groups]` in both
sandboxing modes. They validate every group, whether a node lists it or not.

An invalid file makes `run` or `resume` print one message on stderr and exit
with code 1. No node runs. The run record and the lock file stay unchanged.

`<path>` in a message is the absolute path of the file. The messages are:

- `<path>: invalid TOML: <reason>` for a file that is not valid TOML.
- `<path>: unknown key '<key>'` for a top-level key other than `harnesses`,
  `sandboxing`, `podman`, `mounts`, `groups`, and `spawn_holder`.
- `<path>: unknown key 'harnesses.<key>'` for a key of `harnesses` other than
  `claude`, `codex`, and `pi`.
- `<path>: 'harnesses' must be a table` for a `harnesses` value that is not a
  table.
- `<path>: 'harnesses.<harness>' must be a non-empty string or a non-empty list of non-empty strings`
  for a harness value that is neither.
- `<path>: 'sandboxing' must be "podman" or "none"` for a `sandboxing` value
  that is neither.
- `<path>: 'spawn_holder' must be "none" or "tmux"` for a `spawn_holder` value
  that is neither.
- `<path>: 'podman' must be a table` for a `podman` value that is not a table.
- `<path>: unknown key 'podman.<key>'` for a key of `podman` other than
  `image` and `selinux`.
- `<path>: 'podman.image' must be a non-empty string` for an `image` value
  that is not a non-empty string.
- `<path>: 'podman.selinux' must be "confined" or "disabled"` for a `selinux`
  value that is neither.
- `<path>: 'mounts' must be a table` for a `mounts` value that is not a table.
- `<path>: catalog name '<name>' must be a non-empty string of ASCII letters, digits, '_', and '-'`
  for a mount name that is empty or holds another character.
- `<path>: 'mounts.<name>' must be a table` for a mount value that is not a
  table.
- `<path>: unknown key 'mounts.<name>.<key>'` for a key of a mount other than
  `source`, `mode`, `destination`, and `optional`.
- `<path>: 'mounts.<name>.source' is required` for a mount without `source`.
  The same message form covers `mode`.
- `<path>: 'mounts.<name>.source' must be an absolute path, ~, a path that starts with ~/, "@tree", or "@git"`
  for a `source` value of another shape.
- `<path>: 'mounts.<name>.destination' must be an absolute path, ~, or a path that starts with ~/`
  for a `destination` value of another shape.
- `<path>: 'mounts.<name>.destination' is not allowed when 'mounts.<name>.source' is "@tree"`
  for a mount with `source = "@tree"` and a `destination`. The same message
  form covers `"@git"`. workgraph reports this message after the shape
  messages and the required-key messages of the same mount.
- `<path>: 'mounts.<name>.mode' must be "ro" or "rw"` for a `mode` value that
  is neither.
- `<path>: 'mounts.<name>.optional' must be a boolean` for an `optional` value
  that is neither `true` nor `false`.
- `<path>: 'groups' must be a table` for a `groups` value that is not a table.
- `<path>: catalog name '<name>' must be a non-empty string of ASCII letters, digits, '_', and '-'`
  for a group name of another shape.
- `<path>: 'groups.<name>' must be a non-empty list of non-empty strings of ASCII letters, digits, '_', and '-'`
  for a group value of another shape.
- `<path>: catalog name '<name>' is defined in 'mounts' and 'groups'` for a
  name that both tables define.
- `<path>: group '<group>' lists '<name>', which is not in the catalog` for a
  member that neither table defines.
- `<path>: groups form a cycle: <g1> → <g2> → … → <g1>` for a group that
  reaches itself through its members.
- `<path>: 'podman.image' is required when 'sandboxing' is "podman"` for
  sandboxing `"podman"` without `image`. workgraph reports this message only
  after every other message.
- `<path>: <reason>` for a file that exists and cannot be read. The reason is
  the error of the operating system, such as `Is a directory`.

workgraph reports `'groups' must be a table` with the other top-level key
messages, as it does for `mounts`. It then checks the groups in file order. For
each group, it checks the name, the value, the name space, and then each member
in list order. After the last group, it checks the cycles. It reports the group
messages after the messages of `[mounts]` and before the `'podman.image' is
required` message.

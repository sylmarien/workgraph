# User configuration file

The user configuration file `~/.workgraph/config.toml` holds the settings of
a user for every run. `~` is the home directory.

The file holds the keys `harnesses`, `sandboxing`, `podman`, `mounts`,
`networks`, `groups`, and `spawn_holder`. `harnesses`, `podman`, `mounts`,
`networks`, and `groups` are tables. The keys of `harnesses` are `claude`, `codex`, and `pi`.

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

With `"podman"`, the start check resolves the executable of each harness that an
agent node uses once per `run` or `resume`. A name without a slash resolves
through the `PATH` of workgraph's environment. A path with a slash resolves
against the real path of the target directory. An executable that does not
resolve to an executable file fails the start check with the following message
on stderr, and `run` or `resume` exits 1:

```
<workflow>: node '<node>': harness <harness> executable <executable> is missing
```

`<executable>` is the executable after `~` expansion.

The start check then takes the real path of the resolved executable. The real
path must be equal to or inside the destination of a kept mount of the access of
every agent node that uses the harness. Otherwise the start check fails with the
following message on stderr, and `run` or `resume` exits 1:

```
<workflow>: node '<node>': harness <harness> executable <real path> is in no mount
```

Every agent node spawn of that `run` or `resume` runs the real path, then the
leading arguments of the harness command.

With `"none"`, workgraph does not check that the executable exists. A missing
executable fails the node run that spawns it. The run prints the following line
on stderr and exits 2:

```
node '<node>': spawn failure: [Errno 2] No such file or directory: '<executable>'
```

With sandboxing `"none"` and `spawn_holder = "tmux"`, a missing executable ends
the spawn with exit code 127. See [Spawn holder](#spawn-holder).

## Spawn holder

The key `spawn_holder` selects where the spawns of agent nodes run:

```toml
spawn_holder = "tmux"
```

- `"none"` runs every spawn as a child process of workgraph. This is the
  default.
- `"tmux"` runs each agent node spawn in a pane of the tmux session
  `workgraph`.

`"tmux"` covers the first spawn, the resumed spawn, the fresh spawn of a
fallback, and fanned-out agent node runs. Command node spawns stay child
processes of workgraph. `"tmux"` applies with both sandboxing values:

- With sandboxing `"none"`, the pane's process runs the harness command.
- With sandboxing `"podman"`, the pane's process runs the `podman run` command,
  and the container runs the harness command. workgraph sets the home variables
  and the proxy variables of the container for `podman run`. `HOME` and `PATH`
  of the container come from the environment of the tmux server.

A spawn in a pane has these properties:

- workgraph runs the `tmux` executable that it finds on its `PATH`, with `TMUX`
  removed from the environment. Every tmux command reaches the default server of
  `TMUX_TMPDIR`.
- The tmux session is `workgraph`. When it exists, workgraph creates the window
  in it. Otherwise workgraph creates the session with the window as its first
  window.
- A `duplicate session: workgraph` error means that another process created the
  session first. workgraph then creates its window in that session. A
  `can't find session: workgraph` error means that the session closed between
  the check and the window creation. workgraph then starts again from the check.
  workgraph makes at most 5 attempts, 0.1 s apart.
- The window name `<window name>` is `<target directory name>-<pid>`.
  `<target directory name>` is the last component of the real path of the target
  directory. `<pid>` is the process ID of the `run` or `resume` process. Parallel
  runs get distinct window names.
- workgraph creates the window when the `run` or `resume` process has no open
  window. Otherwise it splits the most recently created open window of the
  process and applies the `tiled` layout to it.
- When tmux refuses a split with `no space for new pane`, workgraph creates
  another window for the process and puts the pane there. workgraph names the
  window `<window name>-<k>`. `k` starts at 2 and grows by 1 with each such
  window of the process.
- When the window of a split closed after workgraph chose it, workgraph creates
  a new window named `<window name>` for the pane.
- workgraph creates every session, window, and pane detached, so an attached
  client keeps its current window and pane.
- workgraph targets windows and panes by the IDs that tmux prints at creation.
- The pane title is the node run name `<node>#<n>`. A resumed spawn gets the
  pane title `<node>#<n>.resume`.
- The launch file `.workgraph/run/<node run>.launch` holds the commands of the
  pane. The pane runs `/bin/sh` on it. The file exists while the spawn runs.
- The pane starts in the target directory.
- The spawn gets the environment of the tmux server, not the environment of
  workgraph. With sandboxing `"none"`, the harness command resolves through the
  `PATH` of that environment. With sandboxing `"podman"`, `env` and `podman`
  resolve through it.
- The pane is blank. The spawn writes its stdout and stderr to the node run
  output files.
- workgraph waits for the pane's process to exit, then reads its exit status
  from tmux. A process that a signal `N` ends gives the exit code `-N`, as a
  child process does. workgraph then closes the pane and removes the launch file.
  tmux closes the window with its last pane, and the session with its last
  window.
- The hard limit, an interrupt, and the cancellation of a fan-out each cancel a
  spawn in a pane. workgraph kills the process group and every descendant of the
  pane's process with SIGKILL, waits for the exit of the pane's process, closes
  the pane, and removes the launch file. With sandboxing `"podman"`, workgraph
  then removes the container. The messages and the exit codes are the
  same as with `spawn_holder = "none"`. The hard limit prints
  `node '<node>': hard time limit of <n> s reached` and exits 2. An interrupt
  exits 130 and records the stop reason `interrupted`.

A node run that fails in a pane prints one of these messages on stderr, and the
run exits 2:

- `node '<node>': agent exited with code 127` for a harness executable that does
  not exist, with sandboxing `"none"`. `/bin/sh` exits 127, and the stderr file
  of the node run holds its message.
- `node '<node>': spawn failure: [Errno 2] No such file or directory: 'tmux'` for
  a `PATH` without `tmux`.
- `node '<node>': spawn failure: <last line of tmux stderr>` for a tmux command
  that fails.
- `node '<node>': spawn failure: can't find session: workgraph` for a session
  that closes before the window creation of each of the 5 attempts.
- `node '<node>': spawn failure: tmux pane closed` for a pane that closes before
  workgraph reads the exit status.

## Sandboxing

The key `sandboxing` selects the sandboxing mode of a run:

```toml
sandboxing = "podman"
```

- `"podman"` runs every spawn in a rootless podman container: each spawn of an
  agent node run, each command node run, and each script node run. The
  container holds the access of the node and what workgraph provides.
- `"none"` runs every spawn on the host. This is the default.

`[podman]`, `[mounts.<name>]`, `[networks.<name>]`, and `[groups]` have no
effect with `"none"`. workgraph validates them in both modes.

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

Each `[mounts.<name>]` table defines a mount, a catalog entry that places a
host directory or file at a destination path in the container. A node lists
the name in its `access` setting. The name is a non-empty string of ASCII
letters, digits, `_`, and `-`.

A mount is a bound mount or a prepared mount:

- A bound mount mounts its source as it is. A mount that holds none of
  `include`, `exclude`, and `copy` is a bound mount.
- A prepared mount mounts a directory that workgraph builds for each run from
  the entries of its source. The patterns of `include` match the entries, and
  `exclude` removes entries. Each entry is bound or copied. A mount that holds
  `include`, `exclude`, or `copy` is a prepared mount.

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
- `home` is optional. It is `"claude"`, `"codex"`, or `"pi"`. A mount with
  `home` is a home mount of that harness. It holds the harness home, the
  directory that `CLAUDE_CONFIG_DIR`, `CODEX_HOME`, or `PI_CODING_AGENT_DIR`
  names. The default harness homes are `~/.claude`, `~/.codex`, and
  `~/.pi/agent`. `home` is not allowed with `mode = "ro"`.
- `include` is optional. It is a non-empty list. Its items match the entries of
  a prepared mount. Each item is a pattern, or a table
  `{ pattern = "<pattern>", copy = <boolean> }` that holds exactly these two
  keys. A mount without `include` includes the children of the source, as
  `include = ["*"]` does.
- `exclude` is optional. It is a non-empty list of patterns. A path that a
  pattern matches, and everything inside it, is absent from the prepared
  directory. `exclude` wins over `include`.
- `copy` is optional. It is `true` or `false` and defaults to `false`. `true`
  copies an entry instead of binding it, so no write to the entry reaches the
  source. `copy` is the copy of every plain pattern item of `include` and of
  every entry that no `include` item decides. The `copy` of a table item of
  `include` is the copy of the entries that the item matches.

A pattern is a glob in Python's syntax (`*`, `?`, `[...]`, and `**`) relative to
the source. It matches hidden names. It is a non-empty string, and none of its
`/`-separated components is empty, `.`, or `..`, so a pattern has no leading
`/`.

```toml
[mounts.claude-home]
source = "~/.workgraph/claude-home"
mode = "rw"
home = "claude"

[mounts.tools]
source = "~/tools"
mode = "rw"
include = ["bin", { pattern = "config/*", copy = true }]
exclude = ["bin/cache"]
```

With sandboxing `"none"`, `home` has no effect. A prepared mount has no effect
either, and workgraph builds nothing.

workgraph expands `~` to the home directory in `source` and `destination`. It
normalizes `destination` lexically, so a trailing `/` has no effect.

## Network rules

Each `[networks.<name>]` table defines a network rule, a catalog entry that
gives a node hosts, host loopback ports, or the open network. A node lists the
name in its `access` setting. The name is a non-empty string of ASCII letters,
digits, `_`, and `-`.

```toml
[networks.web]
hosts = ["example.com", "api.example.com:8443"]

[networks.ollama]
loopback_ports = [11434]

[networks.internet]
open = true
```

A network rule holds `hosts`, `loopback_ports`, `open`, or a combination. It
holds at least one of the three keys.

- `hosts` is a non-empty list of host entries. A host entry is `host` or
  `host:port`.
  - `host` is a non-empty string of ASCII letters, digits, `.`, and `-`.
  - `port` is a decimal integer from 1 to 65535. It defaults to 443.
  - workgraph stores each host entry as the lowercase host and the port, so
    `Example.COM` and `example.com:443` are the same host entry.
  - A host entry listed twice counts once.
  - `hosts` does not list `localhost` or `127.0.0.1`, in any case of letters.
- `loopback_ports` is a non-empty list of integers from 1 to 65535. A boolean is
  no integer. A port listed twice counts once.
- `open` is `true`. No other value is valid.
- `open` and `hosts` do not appear in the same network rule.

With sandboxing `"none"`, `loopback_ports` and `open` get the check of the user
configuration file and have no effect.

## Groups

The `[groups]` table defines groups. A group is a catalog entry that lists
other catalog names, its members. The group name is a non-empty string of
ASCII letters, digits, `_`, and `-`. The value is a non-empty list of members.

```toml
[groups]
system = ["usr", "etc-ssl", "etc-alternatives"]
base = ["system", "notes"]
```

- A member is a mount name, a network rule name, or a group name. A group can
  list another group.
- `[mounts]`, `[networks]`, and `[groups]` share one name space, so a name
  defines a mount, a network rule, or a group.
- A group can list a member twice.
- The start check expands the groups of the `access` of each node in place. It
  replaces each group name with its members in list order, and it expands each
  nested group the same way. A name that the expansion meets twice counts once,
  at its first place. See [Sandboxing](sandboxing.md#access-check).

## Validation

`run` and `resume` validate every configured harness, whether the run has an
agent node of that harness or not. They validate `sandboxing`, `spawn_holder`,
`[podman]`, every `[mounts.<name>]`, every `[networks.<name>]`, and `[groups]`
in both sandboxing modes. They validate every group, whether a node lists it or not.

An invalid file makes `run` or `resume` print one message on stderr and exit
with code 1. No node runs. The run record and the lock file stay unchanged.

`<path>` in a message is the absolute path of the file. The messages are:

- `<path>: invalid TOML: <reason>` for a file that is not valid TOML.
- `<path>: unknown key '<key>'` for a top-level key other than `harnesses`,
  `sandboxing`, `podman`, `mounts`, `networks`, `groups`, and `spawn_holder`.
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
  `source`, `mode`, `destination`, `optional`, `home`, `include`, `exclude`,
  and `copy`.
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
- `<path>: 'mounts.<name>.home' must be "claude", "codex", or "pi"` for a
  `home` value of another shape.
- `<path>: 'mounts.<name>.include' must be a non-empty list of relative globs with no empty, '.', or '..' component and of { pattern, copy } tables that hold such a glob and a boolean`
  for an `include` value of another shape.
- `<path>: 'mounts.<name>.exclude' must be a non-empty list of relative globs with no empty, '.', or '..' component`
  for an `exclude` value of another shape.
- `<path>: 'mounts.<name>.copy' must be a boolean` for a `copy` value that is
  neither `true` nor `false`.
- `<path>: 'mounts.<name>.home' is not allowed when 'mounts.<name>.mode' is "ro"`
  for a home mount with `mode = "ro"`. workgraph reports this message after the
  shape messages, the required-key messages, and the `destination` message of
  `"@tree"` and `"@git"` of the same mount.
- `<path>: 'networks' must be a table` for a `networks` value that is not a
  table.
- `<path>: catalog name '<name>' must be a non-empty string of ASCII letters, digits, '_', and '-'`
  for a network rule name of another shape.
- `<path>: 'networks.<name>' must be a table` for a network rule value that is
  not a table.
- `<path>: unknown key 'networks.<name>.<key>'` for a key of a network rule
  other than `hosts`, `loopback_ports`, and `open`.
- `<path>: 'networks.<name>' must hold 'hosts', 'loopback_ports', or 'open'` for
  a network rule with none of the three keys.
- `<path>: 'networks.<name>.hosts' must be a non-empty list of host or host:port strings, with host of ASCII letters, digits, '.', and '-', and port from 1 to 65535`
  for a `hosts` value of another shape.
- `<path>: 'networks.<name>.loopback_ports' must be a non-empty list of integers from 1 to 65535`
  for a `loopback_ports` value of another shape.
- `<path>: 'networks.<name>.open' must be true` for an `open` value other than
  `true`.
- `<path>: 'networks.<name>.open' is not allowed when 'networks.<name>.hosts' is set`
  for a network rule with both keys.
- `<path>: 'networks.<name>.hosts' must not list localhost or 127.0.0.1` for a
  `hosts` value that lists either host.
- `<path>: catalog name '<name>' is defined in 'mounts' and 'networks'` for a
  name that both tables define.
- `<path>: 'groups' must be a table` for a `groups` value that is not a table.
- `<path>: catalog name '<name>' must be a non-empty string of ASCII letters, digits, '_', and '-'`
  for a group name of another shape.
- `<path>: 'groups.<name>' must be a non-empty list of non-empty strings of ASCII letters, digits, '_', and '-'`
  for a group value of another shape.
- `<path>: catalog name '<name>' is defined in 'mounts' and 'groups'` for a
  name that both tables define. The same message form covers `'networks' and
  'groups'`.
- `<path>: group '<group>' lists '<name>', which is not in the catalog` for a
  member that no table of the catalog defines.
- `<path>: groups form a cycle: <g1> → <g2> → … → <g1>` for a group that
  reaches itself through its members.
- `<path>: 'podman.image' is required when 'sandboxing' is "podman"` for
  sandboxing `"podman"` without `image`. workgraph reports this message only
  after every other message.
- `<path>: <reason>` for a file that exists and cannot be read. The reason is
  the error of the operating system, such as `Is a directory`.

workgraph reports `'networks' must be a table`, `'groups' must be a table`,
and the `'spawn_holder'` message with the other top-level key messages in file
order, as it does for `mounts`.

workgraph checks the network rules in file order. For each network rule, it
checks the following in this order:

1. the name
2. the value
3. the keys and their shapes in table order
4. the presence of one of the three keys
5. `open` with `hosts`
6. the refusal of `localhost` and `127.0.0.1`
7. the name space

It reports the network rule messages after the messages of `[mounts]` and before
the messages of `[groups]`.

workgraph then checks the groups in file order. For each group, it checks the
name, the value, the name space with `[mounts]`, the name space with
`[networks]`, and then each member in list order. After the last group, it
checks the cycles. It reports the group messages after the messages of
`[networks]` and before the `'podman.image' is required` message.

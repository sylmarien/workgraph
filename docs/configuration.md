# Configuration files

The configuration file of a level is its `config.toml`. The three configuration
files are:

- The target configuration file, `<target directory>/.workgraph/config.toml`.
- The invocation configuration file, `<current directory>/.workgraph/config.toml`.
- The home configuration file, `~/.workgraph/config.toml`. `~` is the home
  directory.

The files hold the settings of a run. A file holds the keys `prepare`,
`harnesses`, `sandboxing`, `podman`, `run_records_directory`, `mounts`,
`networks`, `variables`, `containers`, and `groups`. `harnesses`, `podman`,
`mounts`, `networks`, `variables`, `containers`, and `groups` are tables. The
keys of `harnesses` are `claude`, `codex`, `pi`, `copilot`, `amp`, and
`antigravity`.

`workgraph run` and `workgraph resume` read the settings of the run once, after
they take the lock and run the [prepare command](#prepare-command).
`workgraph remove-run-records` reads the files to find the run records
directory. No other command reads them.

## Levels and merge

The levels, strongest first:

1. `target`: `<target directory>/.workgraph/`. The target directory is the
   directory that `--directory` names, or the current directory without the
   flag; see [Commands](commands.md).
2. `invocation`: `<current directory>/.workgraph/`.
3. `home`: `~/.workgraph/`.

A directory whose real path equals the real path of a stronger level's directory
counts once, under the label of the stronger level. Without `--directory`, the
target level and the invocation level are one level.

A configuration file at any level may set any key except `prepare`, which only
the home configuration file may set. A missing file sets no key. The files merge
as follows:

- `sandboxing` takes the value of the strongest file that sets it. Without a
  value, it is `"none"`.
- `run_records_directory` takes the value of the strongest file that sets it.
  Without a value, it is `~/.workgraph/run-records`.
- `[harnesses]` and `[podman]` merge key by key. Each key takes the value of the
  strongest file that sets it. A key that no file sets takes its default.
- `[mounts]`, `[networks]`, `[variables]`, `[containers]`, and `[groups]` merge
  entry by name. An entry of a stronger file replaces the entry of the same name
  in the same table as a whole. A key that the stronger entry omits takes its
  default.

A merged table lists the entries of the strongest file in file order, then the
entries of each weaker file that no stronger file names, in file order. The
order of a merged table sets the order of the merged checks; see
[Validation](#validation).

The merged tables share one name space across the levels. A group of one file
lists the catalog entries of any file.

A node run with an `rw` mount of the run working tree can write the target
configuration file and the definitions of the target level. The next `run` or
`resume` reads them. The target configuration file may set any key except
`prepare`, so such a node run can change the settings of the next run. A mount
of the run working tree whose [read-only paths](#mounts) hold `.workgraph` of
the target directory keeps a node run from writing the target level; see
[Limits](sandboxing.md#limits).

## Harnesses

The `[harnesses]` table sets the harness command of each harness. The harness
command is the executable and the leading arguments that every spawn of the
harness runs before the harness arguments.

```toml
[harnesses]
claude = "special-claude.sh"
codex = ["/opt/tools/codex", "--profile", "work"]
pi = "~/bin/pi"
copilot = "~/bin/copilot"
amp = "~/bin/amp"
antigravity = "~/bin/agy"
```

A value is a string or a list of strings:

- A string is the executable. workgraph does not split it.
- A list holds the executable, then the leading arguments. workgraph passes
  the items unchanged.
- workgraph expands a leading `~` in the executable. It leaves every later
  list item unchanged.

A harness that no configuration file sets gives the harness name: `claude`,
`codex`, `pi`, `copilot`, or `amp`. The harness `antigravity` gives `agy`.

## Spawns

Every spawn of an agent node runs the harness command of the node's harness,
followed by the harness arguments. This covers the first spawn, the resumed
spawn, the fresh spawn of a fallback, the
[outcome request](workflow-files.md#agent-sessions), and fanned-out agent node
runs. The harness arguments are the same as without a configuration file.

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

## Sandboxing

The key `sandboxing` selects the sandboxing mode of a run:

```toml
sandboxing = "podman"
```

- `"podman"` runs every spawn in a rootless podman container: each spawn of an
  agent node run, each command node run, and each script node run. The
  container holds the access of the node and what workgraph provides.
- `"none"` runs every spawn on the host. This is the default.

`[podman]`, `[mounts.<name>]`, `[networks.<name>]`, `[variables.<name>]`,
`[containers.<name>]`, and `[groups]` have no effect with `"none"`. workgraph validates them in both
modes.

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

## Run records directory

The key `run_records_directory` sets the run records directory:

```toml
run_records_directory = "~/records"
```

- The value is an absolute path, `~`, or a path that starts with `~/`.
- workgraph expands a leading `~` in the value.
- The default is `~/.workgraph/run-records`.
- The run record of a run is `<run records directory>/<repository>/<run id>/`.

## Prepare command

```toml
prepare = "~/bin/workgraph-prepare"
```

The key `prepare` names the command that `run` and `resume` run first, with the
absolute path of the target directory as its last argument and the target
directory as its working directory. workgraph reads the configuration files
after the prepare command. The value is a string or a list of strings, and
workgraph uses no shell and expands a leading `~` of the executable. Only the
home configuration file may set `prepare`, because a node run can write the
target configuration file and the prepare command runs on the host. The output
of the prepare command goes to stderr, and a failure of the prepare command
stops `run` and `resume`.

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
  `~/`, `"@tree"`, `"@tree/<path>"` for `<path>` relative to the run working
  tree, or `"@git"`. A path source is a directory or a file.
  `"@tree"` is the run working tree, the git working tree of the target
  directory. `"@git"` is the run git directory, the common git directory of
  the target directory.
- `mode` is required. It is `"ro"` for a read-only mount or `"rw"` for a
  read-write mount.
- `destination` is optional. It is an absolute path, `~`, or a path that
  starts with `~/`. It is the path of the mount in the container. It defaults
  to the source. A mount with `source = "@tree"`, `source = "@tree/<path>"`, or
  `source = "@git"` takes no `destination`. Its destination is the resolved
  source.
- `optional` is optional. It is `true` or `false` and defaults to `false`. With
  sandboxing `"podman"`, a missing source of a mount with `optional = true`
  skips the mount; see [Sandboxing](sandboxing.md#access-check).
- `home` is optional. It is `"claude"`, `"codex"`, `"pi"`, `"copilot"`,
  `"amp"`, or `"antigravity"`. A mount with `home` is a home mount of that harness. It holds the
  harness home, the directory that `CLAUDE_CONFIG_DIR`, `CODEX_HOME`,
  `PI_CODING_AGENT_DIR`, or `COPILOT_HOME` names. No variable names the Amp
  home or the Antigravity home, so an Amp home mount must have the destination
  `~/.local/share/amp`, and an Antigravity home mount the destination
  `~/.gemini`. The default harness homes are `~/.claude`, `~/.codex`,
  `~/.pi/agent`, `~/.copilot`, `~/.local/share/amp`, and `~/.gemini`. `home` is
  not allowed with `mode = "ro"`.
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
- `readonly` is optional. It is a non-empty list of relative paths. A path is a
  string without a NUL character that holds one or more components separated
  by `/`. No component is empty, `.`, or `..`. Each path is a read-only path of
  the mount: the path `<source>/<path>`, a directory or a file.
  - A mount without `readonly` has no read-only path. A path listed twice
    counts once.
  - A path inside another read-only path of the same mount belongs to the
    outer path. workgraph mounts, checks, and creates nothing for it.
  - The ancestors of a read-only path are the directories between the source
    and the path. The path `a/b/c` has the ancestors `a` and `a/b`. A path of
    one component has no ancestor.
  - A mount with `readonly` is a read-write bound mount with a directory
    source. Its `mode` is `"rw"`. It holds none of `include`, `exclude`, and
    `copy`. Its source is not a file. It may hold `destination`, `optional`,
    and `home`.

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

[mounts.tree-rw-guarded]
source = "@tree"
mode = "rw"
readonly = [".workgraph", ".github/workflows"]
```

A node whose access lists `tree-rw-guarded` writes the run working tree. It
cannot write `.workgraph` and `.github/workflows` of the run working tree, and it
cannot rename or remove `.github`. See
[What workgraph provides](sandboxing.md#what-workgraph-provides).

With sandboxing `"none"`, `home` has no effect. A prepared mount has no effect
either, and workgraph builds nothing. `readonly` has no effect either:
workgraph mounts nothing, checks no read-only path, and creates no directory.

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
blocked_hosts = ["example.com", "www.example.com"]
```

A network rule holds `hosts`, `loopback_ports`, `open`, or a combination. It
holds at least one of these three keys. Only a network rule with `open` may also
hold `blocked_hosts`.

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
- `blocked_hosts` lists the hosts that a node run on the open network cannot
  reach by name; see [Network](sandboxing.md#network). It is a non-empty list of
  non-empty strings of ASCII letters, digits, `.`, and `-`, and workgraph stores
  them in lowercase.

With sandboxing `"none"`, `loopback_ports`, `open`, and `blocked_hosts` get the
checks of the configuration files and have no effect.

## Variable entries

Each `[variables.<name>]` table defines a variable entry, a catalog entry that
sets environment variables in a node run, each to a literal or to the value of
a host variable. A host variable is a variable of workgraph's environment. A
node lists the name in its `access` setting. The name is a non-empty string of
ASCII letters, digits, `_`, and `-`.

```toml
[variables.github-read-token]
optional = false

[variables.github-read-token.set]
GH_TOKEN = { source = "WG_GH_READ_TOKEN" }
GH_TELEMETRY = "false"
```

A variable entry holds these keys:

- `set` is required. It is a non-empty table. Each key is a variable name, and
  each value gives the value of that variable.
  - A variable name is a non-empty string of ASCII letters, digits, and `_`
    that does not start with a digit. A reserved name is not valid.
  - A value is a literal string without a NUL character, the empty string
    included, or a table `{ source = "<host variable>" }` that holds no other
    key. A literal sets the variable to the string. A source sets the variable
    to the value of the host variable.
  - A host variable name is a non-empty string of ASCII letters, digits, and
    `_` that does not start with a digit.
- `optional` is optional. It is `true` or `false` and defaults to `false`. It
  applies to the host variables of the entry with sandboxing `"podman"`; see
  [Sandboxing](sandboxing.md#access-check).

These variable names are reserved, because workgraph sets each of them in some
node run: `HOME`, `CLAUDE_CONFIG_DIR`, `CODEX_HOME`, `PI_CODING_AGENT_DIR`,
`HTTPS_PROXY`, `https_proxy`, `NO_PROXY`, `no_proxy`,
`CLAUDE_CODE_PROXY_RESOLVES_HOSTS`, `WORKGRAPH_STORE`, `WORKGRAPH_HANDOFF`, and
`WORKGRAPH_INSTRUCTION`. `PATH` is not reserved.

## Container settings

Each `[containers.<name>]` table defines a container setting, a catalog entry
that sets an option of the `podman run` command of a node run. A node lists the
name in its `access` setting. The name is a non-empty string of ASCII letters,
digits, `_`, and `-`.

```toml
[containers.nested]
unmask_proc = true
```

- `unmask_proc` is required. It is `true` or `false`. With `true`, the container
  runs with `--security-opt unmask=/proc/*`: podman masks no path of `/proc` and
  mounts no path of `/proc` read-only. A container needs it to run containers
  of its own, because the kernel refuses a new `proc` mount while parts of
  `/proc` are masked. See [Sandboxing](sandboxing.md#nested-containers).

## Groups

The `[groups]` table defines groups. A group is a catalog entry that lists
other catalog names, its members. The group name is a non-empty string of
ASCII letters, digits, `_`, and `-`. The value is a non-empty list of members.

```toml
[groups]
system = ["usr", "etc-ssl", "etc-alternatives"]
base = ["system", "notes"]
```

- A member is a mount name, a network rule name, a variable entry name, a
  container setting name, or a group name. A group can list another group.
- `[mounts]`, `[networks]`, `[variables]`, `[containers]`, and `[groups]` share
  one name space, so a name defines a mount, a network rule, a variable entry,
  a container setting, or a group. The name space spans the merged tables of
  every level.
- A group can list a member twice.
- The start check expands the groups of the `access` of each node in place. It
  replaces each group name with its members in list order, and it expands each
  nested group the same way. A name that the expansion meets twice counts once,
  at its first place. See [Sandboxing](sandboxing.md#access-check).

## Validation

`run` and `resume` validate every configured harness, whether the run has an
agent node of that harness or not. They validate `prepare`, `sandboxing`,
`[podman]`, `run_records_directory`, every `[mounts.<name>]`, every
`[networks.<name>]`, every `[variables.<name>]`, every `[containers.<name>]`,
and `[groups]` in both sandboxing modes. They validate every group, whether a
node lists it or not.

An invalid configuration file or an invalid merged result makes `run`,
`resume`, or `remove-run-records` print one message on stderr and exit with
code 1. No node runs. `run` creates no run record. `remove-run-records` removes
no run record. The run state directory stays unchanged.

workgraph validates in two phases and reports the first error:

1. The [file checks](#file-checks) run on each configuration file on its own,
   in level order: the target configuration file, the invocation configuration
   file, then the home configuration file.
2. The [merged checks](#merged-checks) run on the merged result.

`<path>` in a message is the absolute path of the file.

### File checks

The file checks cover the read and TOML errors, the top-level keys and their
shapes, the level of `prepare`, `[harnesses]`, `[podman]`, and every entry of
`[mounts]`, `[networks]`, `[variables]`, `[containers]`, and `[groups]`, except
the name space and the group members. A message names the file that holds the key. The messages are:

- `<path>: invalid TOML: <reason>` for a file that is not valid TOML.
- `<path>: unknown key '<key>'` for a top-level key other than `prepare`,
  `harnesses`, `sandboxing`, `podman`, `run_records_directory`, `mounts`,
  `networks`, `variables`, `containers`, and `groups`.
- `<path>: 'prepare' is allowed only in ~/.workgraph/config.toml` for a
  `prepare` key in the file of another level.
- `<path>: 'prepare' must be a non-empty string or a non-empty list of non-empty strings`
  for a `prepare` value of another shape in the home configuration file.
- `<path>: unknown key 'harnesses.<key>'` for a key of `harnesses` other than
  `claude`, `codex`, `pi`, `copilot`, `amp`, and `antigravity`.
- `<path>: 'harnesses' must be a table` for a `harnesses` value that is not a
  table.
- `<path>: 'harnesses.<harness>' must be a non-empty string or a non-empty list of non-empty strings`
  for a harness value that is neither.
- `<path>: 'sandboxing' must be "podman" or "none"` for a `sandboxing` value
  that is neither.
- `<path>: 'podman' must be a table` for a `podman` value that is not a table.
- `<path>: unknown key 'podman.<key>'` for a key of `podman` other than
  `image` and `selinux`.
- `<path>: 'podman.image' must be a non-empty string` for an `image` value
  that is not a non-empty string.
- `<path>: 'podman.selinux' must be "confined" or "disabled"` for a `selinux`
  value that is neither.
- `<path>: 'run_records_directory' must be an absolute path, ~, or a path that starts with ~/`
  for a `run_records_directory` value that is not of that shape.
- `<path>: 'mounts' must be a table` for a `mounts` value that is not a table.
- `<path>: catalog name '<name>' must be a non-empty string of ASCII letters, digits, '_', and '-'`
  for a mount name that is empty or holds another character.
- `<path>: 'mounts.<name>' must be a table` for a mount value that is not a
  table.
- `<path>: unknown key 'mounts.<name>.<key>'` for a key of a mount other than
  `source`, `mode`, `destination`, `optional`, `home`, `include`, `exclude`,
  `copy`, and `readonly`.
- `<path>: 'mounts.<name>.source' is required` for a mount without `source`.
  The same message form covers `mode`.
- `<path>: 'mounts.<name>.source' must be an absolute path, ~, a path that starts with ~/, "@tree", a path that starts with @tree/, or "@git"`
  for a `source` value of another shape.
- `<path>: 'mounts.<name>.destination' must be an absolute path, ~, or a path that starts with ~/`
  for a `destination` value of another shape.
- `<path>: 'mounts.<name>.destination' is not allowed when 'mounts.<name>.source' is "@tree"`
  for a mount with `source = "@tree"` and a `destination`. The same message
  form covers `"@tree/<path>"`, with the source as the file gives it, and
  `"@git"`. workgraph reports this message after the shape messages and the
  required-key messages of the same mount.
- `<path>: 'mounts.<name>.mode' must be "ro" or "rw"` for a `mode` value that
  is neither.
- `<path>: 'mounts.<name>.optional' must be a boolean` for an `optional` value
  that is neither `true` nor `false`.
- `<path>: 'mounts.<name>.home' must be "claude", "codex", "pi", "copilot", "amp", or "antigravity"`
  for a `home` value of another shape.
- `<path>: 'mounts.<name>.include' must be a non-empty list of relative globs with no empty, '.', or '..' component and of { pattern, copy } tables that hold such a glob and a boolean`
  for an `include` value of another shape.
- `<path>: 'mounts.<name>.exclude' must be a non-empty list of relative globs with no empty, '.', or '..' component`
  for an `exclude` value of another shape.
- `<path>: 'mounts.<name>.copy' must be a boolean` for a `copy` value that is
  neither `true` nor `false`.
- `<path>: 'mounts.<name>.readonly' must be a non-empty list of relative paths with no NUL character and no empty, '.', or '..' component`
  for a `readonly` value of another shape. workgraph reports it with the other
  shape messages of the mount, in table order.
- `<path>: 'mounts.<name>.home' is not allowed when 'mounts.<name>.mode' is "ro"`
  for a home mount with `mode = "ro"`. workgraph reports this message after the
  shape messages, the required-key messages, and the `destination` message of
  `"@tree"` and `"@git"` of the same mount.
- `<path>: 'mounts.<name>.destination' must be "~/.local/share/amp" when 'mounts.<name>.home' is "amp"`
  for an Amp home mount whose `destination` is another path, or whose `source`
  is another path when the mount has no `destination`. A trailing `/` and `~`
  expansion have no effect on the comparison. workgraph reports this message
  after the message of `home` with `mode = "ro"` of the same mount.
- `<path>: 'mounts.<name>.destination' must be "~/.gemini" when 'mounts.<name>.home' is "antigravity"`
  for an Antigravity home mount, under the rules of the message above.
- `<path>: 'mounts.<name>.readonly' is not allowed when 'mounts.<name>.mode' is "ro"`
  for a mount with `readonly` and `mode = "ro"`. workgraph reports this
  message and the two below after every other message of the same mount, in
  this order: `mode`, `include`, `exclude`, `copy`, then the source.
- `<path>: 'mounts.<name>.readonly' is not allowed when 'mounts.<name>.include' is set`
  for a mount with `readonly` and `include`. The same message form covers
  `exclude` and `copy`.
- `<path>: 'mounts.<name>.readonly' needs a directory source; <source> is a file; for a file, use mode = "ro"`
  for a mount with `readonly` whose path source exists and is not a directory.
  `<source>` is the source after `~` expansion. The test follows symbolic
  links, and a missing source passes it.
- `<path>: 'networks' must be a table` for a `networks` value that is not a
  table.
- `<path>: catalog name '<name>' must be a non-empty string of ASCII letters, digits, '_', and '-'`
  for a network rule name of another shape.
- `<path>: 'networks.<name>' must be a table` for a network rule value that is
  not a table.
- `<path>: unknown key 'networks.<name>.<key>'` for a key of a network rule
  other than `hosts`, `loopback_ports`, `open`, and `blocked_hosts`.
- `<path>: 'networks.<name>' must hold 'hosts', 'loopback_ports', or 'open'` for
  a network rule with no key.
- `<path>: 'networks.<name>.hosts' must be a non-empty list of host or host:port strings, with host of ASCII letters, digits, '.', and '-', and port from 1 to 65535`
  for a `hosts` value of another shape.
- `<path>: 'networks.<name>.loopback_ports' must be a non-empty list of integers from 1 to 65535`
  for a `loopback_ports` value of another shape.
- `<path>: 'networks.<name>.open' must be true` for an `open` value other than
  `true`.
- `<path>: 'networks.<name>.blocked_hosts' must be a non-empty list of non-empty strings of ASCII letters, digits, '.', and '-'`
  for a `blocked_hosts` value of another shape.
- `<path>: 'networks.<name>.open' is not allowed when 'networks.<name>.hosts' is set`
  for a network rule with both keys.
- `<path>: 'networks.<name>.blocked_hosts' is not allowed when 'networks.<name>.open' is not set`
  for a network rule with `blocked_hosts` and without `open`.
- `<path>: 'networks.<name>.hosts' must not list localhost or 127.0.0.1` for a
  `hosts` value that lists either host.
- `<path>: 'variables' must be a table` for a `variables` value that is not a
  table.
- `<path>: catalog name '<name>' must be a non-empty string of ASCII letters, digits, '_', and '-'`
  for a variable entry name of another shape.
- `<path>: 'variables.<name>' must be a table` for a variable entry value that
  is not a table.
- `<path>: unknown key 'variables.<name>.<key>'` for a key of a variable entry
  other than `set` and `optional`.
- `<path>: 'variables.<name>.set' must be a non-empty table` for a `set` value
  that is not a non-empty table.
- `<path>: 'variables.<name>.optional' must be a boolean` for an `optional`
  value that is neither `true` nor `false`.
- `<path>: 'variables.<name>.set' is required` for a variable entry without
  `set`.
- `<path>: variable name '<variable>' in 'variables.<name>.set' must be a non-empty string of ASCII letters, digits, and '_' that does not start with a digit`
  for a variable name of another shape.
- `<path>: variable name '<variable>' in 'variables.<name>.set' is reserved by workgraph`
  for a reserved variable name.
- `<path>: 'variables.<name>.set.<variable>' must be a string without a NUL character or a { source } table whose source is a non-empty string of ASCII letters, digits, and '_' that does not start with a digit`
  for a value of another shape.
- `<path>: 'containers' must be a table` for a `containers` value that is not a
  table.
- `<path>: catalog name '<name>' must be a non-empty string of ASCII letters, digits, '_', and '-'`
  for a container setting name of another shape.
- `<path>: 'containers.<name>' must be a table` for a container setting value
  that is not a table.
- `<path>: unknown key 'containers.<name>.<key>'` for a key other than
  `unmask_proc`.
- `<path>: 'containers.<name>.unmask_proc' must be a boolean` for an
  `unmask_proc` value of another shape.
- `<path>: 'containers.<name>.unmask_proc' is required` for a container setting
  without `unmask_proc`.
- `<path>: 'groups' must be a table` for a `groups` value that is not a table.
- `<path>: catalog name '<name>' must be a non-empty string of ASCII letters, digits, '_', and '-'`
  for a group name of another shape.
- `<path>: 'groups.<name>' must be a non-empty list of non-empty strings of ASCII letters, digits, '_', and '-'`
  for a group value of another shape.
- `<path>: <reason>` for a file that exists and cannot be read. The reason is
  the error of the operating system, such as `Is a directory`.

workgraph reports `'networks' must be a table`, `'variables' must be a table`,
`'containers' must be a table`, and `'groups' must be a table` with the other
top-level key messages, as it does for `mounts`.

workgraph checks the network rules in file order. For each network rule, it
checks the following in this order:

1. the name
2. the value
3. the keys and their shapes in table order
4. the presence of a key
5. `open` with `hosts`
6. `blocked_hosts` without `open`
7. the refusal of `localhost` and `127.0.0.1`

It reports the network rule messages after the messages of `[mounts]` and before
the messages of `[variables]`.

workgraph then checks the variable entries in file order. For each variable
entry, it checks the following in this order:

1. the name
2. the value
3. the keys and their shapes in table order
4. the presence of `set`
5. each variable of `set` in table order: its name, its reservation, then its
   value

It reports the variable entry messages after the messages of `[networks]` and
before the messages of `[containers]`.

workgraph then checks the container settings in file order. For each container
setting, it checks the name, the value, the keys and their shapes in table
order, and the presence of `unmask_proc`. It reports the container setting
messages after the messages of `[variables]` and before the messages of
`[groups]`.

workgraph then checks the groups in file order. For each group, it checks the
name and the value. It reports the group messages after the messages of
`[containers]`.

### Merged checks

The merged checks run on the merged tables, in merged order, after the file
checks of every file pass. They run in this order:

1. The name space of each network rule: the name is not a mount.
2. The name space of each variable entry: the name is not a mount, then not a
   network rule.
3. The name space of each container setting: the name is not a mount, a network
   rule, or a variable entry.
4. For each group, its name space: the name is not a mount, a network rule, a
   variable entry, or a container setting. Then each member in list order: a
   member is a mount, a network rule, a variable entry, a container setting, or a
   group.
5. The cycles of the groups.
6. The `podman.image` requirement.

The messages are:

- `<path>: catalog name '<name>' is defined in 'mounts' and 'networks'` for a
  name that both tables define. The same message form covers `'mounts' and
  'variables'`, `'networks' and 'variables'`, `'mounts' and 'containers'`,
  `'networks' and 'containers'`, `'variables' and 'containers'`, and each pair
  of one of these tables with `'groups'`.
- `<path>: group '<group>' lists '<name>', which is not in the catalog` for a
  member that no merged table defines.
- `<path>: groups form a cycle: <g1> → <g2> → … → <g1>` for a group that
  reaches itself through its members.
- `<path>: 'podman.image' is required when 'sandboxing' is "podman"` for
  sandboxing `"podman"` without `image` in any file.

A merged check names one file:

- For a name that two tables define, the file of the entry of the stronger
  level, or the one file that holds both entries.
- For a group member that no table defines, the file of the group.
- For a cycle, the file of the first group of the reported cycle.
- For a missing `podman.image`, the file whose `sandboxing` value applies.

# User configuration file

The user configuration file `~/.workgraph/config.toml` holds the settings of
a user for every run. `~` is the home directory.

The file holds the keys `harnesses`, `sandboxing`, `podman`, and `mounts`.
`harnesses`, `podman`, and `mounts` are tables. The keys of `harnesses` are
`claude`, `codex`, and `pi`.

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

## Sandboxing

The key `sandboxing` selects the sandboxing mode of a run:

```toml
sandboxing = "podman"
```

- `"podman"` runs each command node run and each script node run in a
  rootless podman container. The container holds the access of the node and
  what workgraph provides.
- `"none"` runs every spawn on the host. This is the default.

`[podman]` and `[mounts.<name>]` have no effect with `"none"`. workgraph
validates them in both modes.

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

## Validation

`run` and `resume` validate every configured harness, whether the run has an
agent node of that harness or not. They validate `sandboxing`, `[podman]`, and
every `[mounts.<name>]` in both sandboxing modes.

An invalid file makes `run` or `resume` print one message on stderr and exit
with code 1. No node runs. The run record and the lock file stay unchanged.

`<path>` in a message is the absolute path of the file. The messages are:

- `<path>: invalid TOML: <reason>` for a file that is not valid TOML.
- `<path>: unknown key '<key>'` for a top-level key other than `harnesses`,
  `sandboxing`, `podman`, and `mounts`.
- `<path>: unknown key 'harnesses.<key>'` for a key of `harnesses` other than
  `claude`, `codex`, and `pi`.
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
- `<path>: 'podman.image' is required when 'sandboxing' is "podman"` for
  sandboxing `"podman"` without `image`. workgraph reports this message only
  after every other message.
- `<path>: <reason>` for a file that exists and cannot be read. The reason is
  the error of the operating system, such as `Is a directory`.

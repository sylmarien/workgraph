# Sandboxing

Sandboxing isolates the spawns of a run. The key `sandboxing` of the
[user configuration file](user-configuration.md#sandboxing) selects it:
`"podman"` runs every spawn in a rootless podman container, and `"none"` runs
every spawn on the host. A node lists the mounts and the groups of the catalog
in its `access` setting, and its container receives every mount that the access
reaches.

## Container

With sandboxing `"podman"`, every spawn of an agent node, a command node, and a
script node runs in a container: the first spawn, the resumed spawn, the fresh
spawn of a fallback, and the spawns of fanned-out node runs. Each spawn gets its
own container and its own home directory of the node run. workgraph deletes the
home directory of a resumed spawn before the fresh spawn of its fallback starts.
The spawn runs the following command.

```
podman run --rm --init --interactive --userns=keep-id --pull never
  --name workgraph-<16 random lowercase hex digits>
  --label workgraph.directory=<real path of the target directory>
  --label workgraph.node-run=<node>#<n>
  [--security-opt label=disable] --network none
  --workdir <real path of the target directory>
  <mounts> <--env NAME for each variable> <image> <argv>
```

- `--rm` removes the container when its process exits.
- `--init` runs an init process as process 1 of the container.
- `--interactive` passes the stdin of the `podman run` process, the prompt, to
  the harness. A command node run and a script node run keep their command
  without `--interactive`.
- `--userns=keep-id` keeps the uid and the gid of the user inside the
  container.
- `--pull never` pulls no image. The image must be in the image store.
- `--name` is `workgraph-` followed by 16 random lowercase hexadecimal digits.
- `--label workgraph.directory` holds the real path of the target directory.
  `--label workgraph.node-run` holds the name of the node run, such as
  `check#1`.
- `--security-opt label=disable` appears only when `selinux` in `[podman]` is
  `"disabled"`.
- `--network none` gives the container no network.
- `--workdir` sets the working directory to the real path of the target
  directory.
- `<mounts>` are the mounts of [What workgraph provides](#what-workgraph-provides).
- `<--env NAME for each variable>` are the variables of
  [Environment](#environment).
- `<image>` is `image` in `[podman]`.
- `<argv>` is, for an agent node, the real path of the harness executable, the
  leading arguments of the harness command, and the harness arguments. For a
  command node, it is the `shlex.split` of the command of the node. For a
  script node, it is the interpreter that runs workgraph, then the resolved
  script path.

An agent node run keeps the rules of an agent node run on the host: the output
files, the agent session that stdout names, the fallback after a resumed spawn
that exits non-zero, the cost, and the hard time limit. podman exits with a code
from 125 to 127 on its own errors and writes them to the stderr file. The node
run treats that exit as any other non-zero exit of the harness. The cancellation
of an agent node spawn works as for a command node run; see
[Cancellation](#cancellation).

A command node run and a script node run keep the rules of a command node run on
the host: the output files, no stdin, the hard time limit, exit 0 for `pass`,
and any other exit for `fail`. podman exits with a code from 125 to 127 on its
own errors and writes them to the stderr file, so the node run ends with
`fail`. The handoff of a failed node run names the node's command, not the
podman command.

The `podman` process runs with the environment of workgraph. For a command node
run and a script node run, workgraph sets or removes the variables
`WORKGRAPH_STORE`, `WORKGRAPH_HANDOFF`, and `WORKGRAPH_INSTRUCTION` under the
rules of a command node run on the host. An agent node run receives none of
them, even when the environment of workgraph holds them.

A map node run and a gate node run spawn no container. Each fanned-out node run
of a map node runs in its own container.

## What workgraph provides

The container receives these mounts, each at its destination, in this order:

1. Each mount of the expanded access, in the order of the expanded access and in
   its mode. The [access check](#access-check) expands the groups. A mount
   whose destination lies inside the destination of another mount of the
   container mounts after that mount, whatever the order of the access.
   workgraph passes the `--mount` options in the order above, and podman mounts
   a destination after every destination that contains it.
2. The home directory of the node run, read-write, at the host home path. A
   mount of the access with the host home path as destination replaces it.
3. For a command node run and a script node run, the store directory, the
   handoff file, and the instruction file of the node run, read-only, at the
   paths that `WORKGRAPH_STORE`, `WORKGRAPH_HANDOFF`, and
   `WORKGRAPH_INSTRUCTION` name. The container receives only the ones that the
   node run receives.
4. For a script node, the interpreter paths, then the resolved script file,
   read-only, at their paths. The interpreter paths are `sys.prefix`,
   `sys.base_prefix`, and `sys.base_exec_prefix` of the interpreter that runs
   workgraph. A path that appears more than once mounts once.
5. For a Codex agent node run, the outcome schema file
   `<run dir>/<node run>.schema.json`, read-only, at its host path.
6. An empty tmpfs owned by the user at the target directory, under the tmpfs
   rule below.

The container of an agent node run receives the mounts of items 1, 2, and 6, and
of item 5 for a Codex agent node run. It receives no store directory, no handoff
file, and no instruction file, because the prompt holds their content.

A mount is `--mount type=bind,source=<source>,destination=<destination>`. A
read-only mount adds `,ro=true`. The tmpfs is
`--mount type=tmpfs,destination=<target directory>,U=true`.

The tmpfs rule:

- The tmpfs mounts unless a mount of the access has the target directory or one
  of its ancestors as destination.
- The tmpfs does not mount when the target directory is the host home path. The
  home directory of the node run, or the mount of the access that replaces it,
  holds that path.

### Home directory

workgraph creates the home directory `<run dir>/<node run>.home/` before each
spawn. Inside it, workgraph creates every mount point of the container that
lies under the host home path, with its parent directories:

- A mount point is a directory for a directory source and for the tmpfs.
- A mount point is an empty file for a file source.

The user owns these directories and files, and podman creates no mount point in
the home directory.

workgraph deletes the home directory when its spawn ends, after a failure and
after a cancellation too. A command node run and a script node run have one
spawn, so workgraph deletes their home directory when the node run ends. An
agent node run deletes the home directory of each spawn when that spawn ends, so
the home directory of a resumed spawn is gone before the fresh spawn of its
fallback starts. When a mount of the access has the host home path as
destination, workgraph creates no home directory.

## Environment

The container of an agent node run, a command node run, or a script node run
receives only these variables:

- `HOME` and `PATH`, with the values of the environment of workgraph.
- The home variable of each kept home mount of the expanded access, set to the
  destination of the mount. The home variable is `CLAUDE_CONFIG_DIR` for a
  Claude home mount, `CODEX_HOME` for a Codex home mount, and
  `PI_CODING_AGENT_DIR` for a Pi home mount. A home mount whose destination is
  the default harness home of its harness sets no variable. The default
  harness homes are `~/.claude`, `~/.codex`, and `~/.pi/agent`. A home mount
  of another harness than the harness of the node sets its variable too.
- For a command node run and a script node run, `WORKGRAPH_STORE`,
  `WORKGRAPH_HANDOFF`, and `WORKGRAPH_INSTRUCTION`, under the rules of a command
  node run on the host. See [Store](workflow-files.md#store). An agent node run
  receives none of the three, even when the environment of workgraph holds them.
- The variables that the image sets with `ENV`. A variable that workgraph
  passes replaces an image variable of the same name.

podman also sets `container` and `HOSTNAME`. No other variable of the
environment of workgraph reaches the container.

workgraph passes each variable as `--env NAME` with no value. The `podman`
process holds the value in its environment.

## Cancellation

The hard time limit, an interrupt, and the cancellation of a fan-out each
cancel a spawn. For the spawn of a `podman run` command, the cancellation kills
the process group and the descendants of the `podman run` process and reaps it,
as on the host. Then it runs `podman rm -f -t0 <name>`, with `<name>` the name of
the container, which removes the container.

A failed `podman rm` raises no error.

## Start check

With sandboxing `"podman"`, `run` and `resume` check the podman installation and
the workflow before the first spawn. With `"none"`, they run no check.

A failed check prints one message on stderr and exits with code 1. It starts no
spawn and leaves the run record unchanged.

### Podman check

The podman check tests that `podman` resolves through `PATH`. It runs after
`run` or `resume` reads the user configuration file and before it takes the
lock. When `podman` does not resolve, the command prints the following message
and creates no lock file:

```
sandboxing "podman" needs podman on PATH
```

### Image check

The image check runs `podman image exists <image>`, with `<image>` the value of
`image` in `[podman]`. When the command exits with a non-zero code, the check
prints the following message. It pulls no image.

```
image <image> is not present; pull it with podman pull <image>
```

### Access check

The access check resolves the access of every agent node, command node, and
script node of the workflow, whether the run reaches the node or not. It
includes fanned-out nodes. It skips map nodes and gate nodes.

The check expands the groups of the access of each node in place. It replaces
each group name with its members in list order, and it expands each nested
group the same way. A name that the expansion meets twice counts once, at its
first place. The rules below apply to the expanded access, and the access order
is the order of the expanded access.

The check visits the nodes in file order and the names of each expanded access
in list order. Each message starts with `<workflow>: node '<node>': `.

A mount with the source `@tree` or `@git` resolves before the rules apply. The
check runs two git commands in the real path of the target directory, once per
`run` or `resume`:

- `@tree`, the run working tree, is the output of `git rev-parse --show-toplevel`.
- `@git`, the run git directory, is the output of
  `git rev-parse --path-format=absolute --git-common-dir`.

The source and the destination of the mount are the resolved path after
`os.path.normpath`, and every container of the `run` or `resume` receives them.
A failed git command, including a target directory outside a git working tree
and a host without git, makes the source missing.

The rules and messages are:

- A name that neither `[mounts]` nor `[groups]` defines fails with
  `access name '<name>' is not in the catalog`. The message covers a name that
  `access` lists directly.
- A path source that does not exist after `~` expansion fails with
  `mount '<name>': source <path> is missing`. A symbolic link to a missing
  target counts as missing.
- A missing source `@tree` fails with
  `mount '<name>': source @tree: <real path of the target directory> is in no git working tree`.
  A missing source `@git` fails with the same message and `source @git`.
- A missing source of a mount with `optional = true` skips the mount instead of
  failing. No container of the `run` or `resume` receives a skipped mount, and
  the rules below ignore it. A skipped mount counts once across all nodes. The
  kept mounts of a node are the mounts of its expanded access that the check
  does not skip.
- Two mounts with one destination fail with
  `mounts '<a>' and '<b>' have the same destination <path>`. `<a>` comes first
  in the access. The check compares the destinations after `~` expansion and
  `os.path.normpath`, and it follows no symbolic link.
- A destination that workgraph provides fails with
  `mount '<name>': destination <path> is provided by workgraph`. A destination
  equal to the run record directory `.workgraph/run/` of the target directory,
  or inside it, fails. For a script node, a destination equal to `sys.prefix`,
  `sys.base_prefix`, `sys.base_exec_prefix`, or the resolved script path fails
  too. A destination equal to the host home path or to the target directory
  passes.

For each name, the check applies these rules in this order: the name is in the
catalog, the source exists or the mount is skipped, no other mount has the same
destination, and workgraph does not provide the destination.

After these four rules, the check applies a fifth rule to the name, for every
kind of node. A kept mount whose `home` names the harness of an earlier kept
mount of the access fails with
`mounts '<a>' and '<b>' are both the <harness> home`. `<a>` comes first in the
access. A skipped mount is no home mount.

Each message names the mount at fault, not the group that reaches it. With
`pair = ["beta"]`, the mounts `alpha` and `beta` at one destination, and
`access = ["alpha", "pair"]`, the message is
`mounts 'alpha' and 'beta' have the same destination <path>`.

A mount that the expanded access reaches twice, directly or through groups,
mounts once and passes the same-destination rule.

After the rules of the names of a node, the check applies the mount point rule
to the node. It covers the mounts of the access that the check keeps, in access
order, and leaves out the skipped mounts. For each mount `<a>` and each mount
`<b>` whose destination contains the destination of `<a>`, it tests the host
path `<source of b>/<destination of a relative to the destination of b>` with
`os.path.exists`. The check compares the destinations after `~` expansion and
`os.path.normpath`, and it follows no symbolic link. A missing path fails with
one of these messages:

- `mount '<a>': mount point <host path> does not exist inside read-write mount '<b>'`
  when `<b>` is read-write.
- `mount '<a>': mount point <host path> does not exist inside read-only mount '<b>'`
  when `<b>` is read-only.

The first missing path in access order of `<a>`, then of `<b>`, names the
message. The rule checks the mounts of the access only, not the mounts that
workgraph provides.

After the mount point rule, the check applies these rules to an agent node, in
this order. `<harness>` is the `harness` setting of the node after `[defaults]`.

1. A node whose kept mounts hold no home mount of `<harness>` fails with
   `harness <harness> has no home mount`.
2. The check resolves the executable of the harness command with `shutil.which`.
   A name without a slash resolves through the `PATH` of workgraph's
   environment. A path with a slash resolves against the real path of the target
   directory. An executable that does not resolve to an executable file fails
   with `harness <harness> executable <executable> is missing`, with
   `<executable>` after `~` expansion.
3. The check takes the real path of the resolved executable with
   `os.path.realpath`. A real path that is not equal to or inside the
   destination of a kept mount of the node fails with
   `harness <harness> executable <real path> is in no mount`. The check
   compares the real path with the destinations after `~` expansion and
   `os.path.normpath`, and it follows no symbolic link in a destination.

The check resolves the executable of each harness once per `run` or `resume`.
Every agent node of that harness reuses the real path for rule 3. Every agent
node spawn of that `run` or `resume` runs the real path, then the leading
arguments of the harness command, then the harness arguments.

`run` appends one `mount_skipped` event to the journal for each skipped mount,
after the `run` event. `resume` appends them after the `resume` event. The
event holds `mount`, the name of the mount, and `source`, the source of the
mount. A skipped mount that groups reach gets one event, which names the
mount. `show-journal` renders it. The event prints no progress line. With
sandboxing `"none"`, workgraph runs no start check and writes no event.

### Place of the checks

- `run` applies the podman check before the lock. Inside the lock, it applies
  the image check and the access check after the stopped-run check and before
  it wipes the run record.
- `resume` applies the podman check before the lock. Inside the lock, it
  applies the image check and the access check after the decision check and
  the instruction check, and before it writes the `resume` event.

## Limits

A source or a destination path that holds a comma breaks the `--mount` value.
The start check does not refuse such a path.

A container has no network, so a harness in a container reaches no model
provider.

A bound harness home shares the locks inside it with every container and with
the user's interactive session. Claude also writes the legacy lock `<home>.lock`
in the parent directory of its home. That lock coordinates only the spawns that
share that directory.

A home mount at `~/.claude` leaves `~/.claude.json` in the home directory of the
node run. workgraph deletes the home directory after the node run.

workgraph records no sandboxing mode in the run record. A `resume` under another
sandboxing mode than the `run` resumes an agent session in another harness home
when the home mount source differs from the harness home of the earlier spawn.
The harness then finds no session, the resumed spawn exits non-zero, and the
fallback starts a fresh session. workgraph does not detect the switch.

### SELinux

With `selinux = "confined"`, a mounted source needs a type that `container_t`
can use:

- `container_file_t` for a read-write source.
- `container_ro_file_t` or a system type for a read-only source.

The paths that workgraph provides need these types too:

- `.workgraph/` of the target directory needs `container_file_t`. It holds the
  run record directory `.workgraph/run/`, with the home directory, the store
  directory, the handoff file, and the instruction file of each node run.
  `run` recreates `.workgraph/run/`, and the new directory takes the type of
  `.workgraph/`.
- For a script node, the interpreter paths and the resolved script file need
  `container_ro_file_t` or a system type. A `uv tool install` of workgraph
  places `sys.prefix` under `~/.local/share/uv/tools/workgraph`.

workgraph does not relabel a source or a provided path and does not inspect
its label. To label a directory, run these commands as root, with `<type>` one
of the types above and `<dir>` the directory:

```
semanage fcontext -a -t <type> "<dir>(/.*)?"
restorecon -R <dir>
```

A mount of `/etc/ssl` needs this command:

```
setsebool -P container_read_certs on
```

The boolean `container_read_certs` applies to every container on the host.

With `selinux = "disabled"`, the containers run without SELinux confinement.
Namespaces, seccomp, and capabilities still apply.

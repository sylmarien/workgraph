# Sandboxing

Sandboxing isolates the spawns of a run. The key `sandboxing` of the
configuration files of the target level, the invocation level, and the home level
selects it; see [Levels and merge](configuration.md#levels-and-merge) and
[Sandboxing](configuration.md#sandboxing). `"podman"` runs every spawn in a
rootless podman container, and `"none"` runs every spawn on the host. A node
lists the mounts, the network rules, the variable entries, and the groups of the
catalog in its `access` setting, and its container receives every mount that the
access reaches.

## Container

With sandboxing `"podman"`, every spawn of an agent node, a command node, and a
script node runs in a container: the first spawn, the resumed spawn, the fresh
spawn of a fallback, the [outcome request](workflow-files.md#agent-sessions),
and the spawns of fanned-out node runs. Each spawn gets its own container and its
own home directory of the node run. workgraph deletes the home directory of a
resumed spawn before the fresh spawn of its fallback starts. The spawn runs the
following command.

```
podman [--hooks-dir <directory>] run --rm --init --interactive --userns=keep-id --pull never
  --name workgraph-<16 random lowercase hex digits>
  --label workgraph.directory=<real path of the target directory>
  --label workgraph.node-run=<node>#<n>
  --security-opt seccomp=/dev/fd/<n>
  [--security-opt label=disable] [--security-opt unmask=/proc/*]
  --network <network> --http-proxy=false [--add-host <host>:<address>]…
  --workdir <real path of the target directory>
  <mounts> <--env NAME for each variable> [--env-file /dev/fd/<n>] <image> <argv>
```

- `--hooks-dir <directory>` appears only for a node run with hosts. `<directory>`
  is the hook directory of the spawn; see
  [Direct connections](#direct-connections).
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
- `--security-opt seccomp=/dev/fd/<n>` appears for every node run. `<n>` is the
  descriptor of a memfd that holds the seccomp profile, and each spawn gets its
  own memfd. The containers refuse `keyctl` with `ENOSYS`, and every other system
  call follows the default seccomp profile of podman; see
  [Seccomp profile check](#seccomp-profile-check).
- `--security-opt label=disable` appears only when `selinux` in `[podman]` is
  `"disabled"`.
- `--security-opt unmask=/proc/*` appears only when a container setting of the
  expanded access has `unmask_proc = true`; see
  [Nested containers](#nested-containers).
- `<network>` is `none`, a pasta network, or the open network; see
  [Network](#network).
- `--http-proxy=false` makes podman copy no proxy variable of the environment of
  the `podman` process into the container.
- `--add-host <host>:<address>` appears once for each pinned host of a node run
  with hosts, in ascending host order. podman writes the entry to `/etc/hosts` of
  the container; see [Direct connections](#direct-connections).
  For each [blocked host](#network), the option appears as `<host>:0.0.0.0` and
  then as `<host>:::`, in ascending host order.
- `--workdir` sets the working directory to the real path of the target
  directory.
- `<mounts>` are the mounts of [What workgraph provides](#what-workgraph-provides).
- `<--env NAME for each variable>` are the variables of
  [Environment](#environment) other than the variables of the variable entries.
- `--env-file /dev/fd/<n>` appears only for a node run that receives at least
  one variable from its variable entries. `<n>` is the descriptor of the memfd
  that holds the variables of the variable entries; see
  [Environment](#environment).
- `<image>` is `image` in `[podman]`.
- `<argv>` is, for an agent node, the real path of the harness executable, the
  leading arguments of the harness command, and the harness arguments. For a
  command node, it is the `shlex.split` of the command of the node. For a
  script node, it is the resolved script path.

An agent node run keeps the rules of an agent node run on the host: the output
files, the agent session that stdout names, the fallback after a resumed spawn
that exits non-zero, the outcome request after a spawn that reports no outcome,
the cost, and the hard time limit. podman exits with a code from 125 to 127 on
its own errors and writes them to the stderr file. The node run treats that exit
as any other non-zero exit of the harness. The cancellation of an agent node
spawn works as for a command node run; see [Cancellation](#cancellation).

A command node run and a script node run keep the rules of a command node run on
the host: the output files, no stdin, the hard time limit, and the choice of
the outcome by the exit code. When the container cannot start the command,
catatonit, the init process that `--init` runs, exits with code 1 and writes
`ERROR (catatonit:<number>): failed to exec pid1: <reason>` as the first line of
the stderr file. The node run then ends with the failure
`node '<node>': spawn failure: <reason>`, as a spawn failure on the host does.
The run stops, and `workgraph run` exits with code 2. The container cannot start
the command in these cases: a path that the container lacks, a shebang
interpreter that the container lacks, and a file without the executable bit.

podman exits with a code from 125 to 127 on its own errors, such as a mount that
it cannot make, and writes `Error: <reason>` as the first line of the stderr
file. The node run then ends with the same failure,
`node '<node>': spawn failure: <reason>`.

After these spawn failure checks, the exit code of the `podman` process selects
the outcome of the node run. The node run ends with the outcome entry that lists
the exit code, else with the catch-all entry; see
[Outcome entries and tones](workflow-files.md#outcome-entries-and-tones). The
handoff of the node run names the node's command, not the podman command.

The `podman` process runs with the environment of workgraph, the home
variables, and the proxy variables. For a Copilot agent node run, it also holds
`COPILOT_TASK_WAIT_TIMEOUT_SECONDS=1800`, and for an Antigravity agent node
run, `AGY_CLI_DISABLE_AUTO_UPDATE=true`. No value of a variable entry reaches
it. For a command node run and a script node run, workgraph sets or removes the
variables `WORKGRAPH_STORE`, `WORKGRAPH_HANDOFF`, and `WORKGRAPH_INSTRUCTION`
under the rules of a command node run on the host. An agent node run receives
none of them, even when the environment of workgraph holds them.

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
4. For a script node, the resolved script file, read-only, at its path.
5. For a Codex agent node run, the outcome schema file
   `<run state directory>/<node run>.schema.json`, read-only, at its host path.
   For a Copilot agent node run, the agent directory
   `<run state directory>/<node run>.agent`, read-write, at its host path.
   For an Antigravity agent node run, the outcome schema file and the agent
   directory, read-only, at their host paths.
6. An empty tmpfs owned by the user at the target directory, under the tmpfs
   rule below.

The container of an agent node run receives the mounts of items 1, 2, and 6, and
of item 5 for a Codex, a Copilot, or an Antigravity agent node run. It receives no store
directory, no handoff file, and no instruction file, because the prompt holds
their content.

The image, or a mount of the access of the node, provides the shebang
interpreter of a script. The start check does not check it. A script whose
interpreter the container lacks ends its node run with the failure
`node '<node>': spawn failure: No such file or directory`; see
[Container](#container).

A script with the uv shebang of [Scripts](workflow-files.md#scripts) needs `uv`
in the access of the node, such as the `uv` group of
[catalog.toml](catalog.toml). It also needs either a network rule for the
package index or a mount of a filled uv cache. The home directory of a node run
is a fresh directory, so `~/.cache/uv` is empty unless a mount provides it.

workgraph mounts no path of the run record in a container. The
workgraph process writes the output files and the prompt file of a node run in
the run record, and the spawn receives them as open files.

A [prepared mount](#prepared-mounts) of item 1 mounts these, in this order, each
in the mode of the prepared mount:

1. Its prepared directory, at its destination.
2. Each bound entry, from `<source>/<entry>` to `<destination>/<entry>`, in the
   sorted order of the entry paths.

A copied entry has no mount of its own, because the prepared directory holds its
copy. The mounts of a prepared mount follow these rules:

- A mount of the access at the destination of a bound entry takes the place of
  that entry. workgraph leaves the entry out.
- A write inside a bound entry reaches the source.
- A file that a node run creates in the prepared directory outside every bound
  entry stays in the prepared directory. It survives a `resume`, and
  `run --discard` drops it with the run state directory.
- A prepared mount with a file source is one mount at its destination. It mounts
  the copy in the prepared directory when `copy = true` and the source when
  `copy = false`.

A kept mount with [read-only paths](configuration.md#mounts) of item 1 mounts as
a bound mount. Directly after it, the container receives these mounts for each
read-only path, in list order. `<source>` and `<destination>` are those of the
kept mount.

1. One read-write mount for each ancestor that the container does not hold yet,
   the outermost first:
   `--mount type=bind,source=<source>/<ancestor>,destination=<destination>/<ancestor>`.
2. One read-only mount of the path:
   `--mount type=bind,source=<source>/<path>,destination=<destination>/<path>,ro=true`.

Inside the container, the read-only paths and their ancestors have these
properties:

- The node run reads a read-only path and everything inside it.
- A change of a read-only path, and a creation, a change, a removal, or a rename
  of an entry inside it, fail with `Read-only file system`.
- A removal or a rename of a read-only path or of an ancestor, and a rename of
  another path onto one of them, fail with `Device or resource busy`, because
  each of them is a mount point of the container.
- A write inside an ancestor and outside the read-only paths reaches the source.
  Every path of the mount outside the read-only paths stays read-write.

The mount of a read-only path or of an ancestor yields to two kinds of mounts of
the container:

- Another mount of the expanded access lies inside the destination of its
  mount, and the destination of the path or the ancestor is at or inside the
  destination of that other mount. The other mount holds its destination and
  everything inside it, in its own mode. workgraph leaves the mount of the path
  or the ancestor out, and the [step before each spawn](#read-only-paths-before-each-spawn)
  skips it.
- A mount that workgraph provides has the same destination. workgraph leaves
  the mount of the path or the ancestor out.

The mounts of items 3, 4, and 5 inside a read-only path or inside an ancestor
mount after it. The home directory of the node run stays read-write at the host
home path. A skipped mount gives its container no mount of a read-only path and
no mount of an ancestor.

A mount is `--mount type=bind,source=<source>,destination=<destination>`. A
read-only mount adds `,ro=true`. The tmpfs is
`--mount type=tmpfs,destination=<target directory>,U=true`.

A field that holds a comma or a double quote goes in double quotes. The quotes
hold the whole `key=value` text, such as `"source=/a,b"`. workgraph doubles
each double quote inside the quotes.

The tmpfs rule:

- The tmpfs mounts unless a mount of the access has the target directory or one
  of its ancestors as destination.
- The tmpfs does not mount when the target directory is the host home path. The
  home directory of the node run, or the mount of the access that replaces it,
  holds that path.

### Read-only paths before each spawn

Before each spawn in a container, workgraph visits the kept mounts with
read-only paths of the expanded access, in access order, and the read-only
paths of each mount, in list order. For each read-only path, it visits the
ancestors from the outermost to the innermost, then the path, without a
component that another mount of the access holds. It applies these rules to
each visited component. `<name>` is the name of the mount, `<path>` is the
read-only path as `readonly` lists it, and `<component>` is the host path of
the component under the source.

- A component that is a symbolic link ends the node run with the failure
  `node '<node>': spawn failure: mount '<name>': read-only path <path>: <component> is a symbolic link`.
- workgraph creates a missing component as an empty directory, an ancestor and a
  read-only path alike. The user owns the directory, and workgraph leaves it in
  place after the spawn. The node run reads an empty directory at a created
  read-only path and cannot create an entry in it.
- A failed creation ends the node run with the failure
  `node '<node>': spawn failure: mount '<name>': read-only path <path>: cannot create <component>: <reason>`.
  `<reason>` is the `strerror` of the operating system error.

The step runs before the checks of a node run with hosts. After a failure of the
step, no container starts. The start check applies no rule to a read-only path
and creates no directory.

### Home directory

workgraph creates the home directory `<run state directory>/<node run>.home/` before each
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

## Prepared mounts

A mount with `include`, `exclude`, or `copy` is a prepared mount; see
[Mounts](configuration.md#mounts). With sandboxing `"podman"`, the
[access check](#access-check) computes the entries of each kept prepared
mount and its created directories, the directories that workgraph creates in
its prepared directory. The prepared directory of the mount `<name>` is
`.workgraph/run-state/mounts/<name>` in the target directory.

### Patterns

A pattern is a glob relative to the source. workgraph matches it with
`glob.glob(pattern, root_dir=<source>, recursive=True, include_hidden=True)` and
normalizes each match with `os.path.normpath`. A pattern matches hidden names,
such as `.credentials.json`, and `**` matches zero or more directories.

### Entries

1. An `include` item includes each path that its pattern matches and that
   exists. A mount without `include` has the single item `*`, which includes
   every child of the source. A symbolic link to a missing target does not
   exist, so no item includes it.
2. An `exclude` pattern excludes each path that it matches. An included path at
   or inside an excluded path is absent. `exclude` wins over `include`, also for
   a path that both list.
3. An included path inside another included path belongs to the outer path. Each
   outermost included path is an entry.
4. An entry that is a directory and holds an excluded path expands. The
   directory is a created directory, and each child of it that is neither
   excluded nor a symbolic link to a missing target becomes an entry. The
   expansion repeats for each child that holds an excluded path.
5. Every parent directory of an entry is a created directory.

A source that holds `CLAUDE.md`, `projects/other/`, and `projects/secret/`, with
`exclude = ["projects/secret"]`, gives the entries `CLAUDE.md` and
`projects/other` and the created directory `projects`.

A prepared mount with a file source has one entry, `.`, with the `copy` of the
mount.

### Copy of an entry

Each entry has a copy, `true` or `false`:

- The copy of an entry is the copy of the last `include` item that matches the
  entry.
- A plain pattern item carries the `copy` of the mount, which defaults to
  `false`. The item `*` of a mount without `include` carries it too.
- An entry that no `include` item matches takes the copy of the directory it
  expands from.

### Build

workgraph builds the prepared directory of each kept prepared mount, in the
order of the mounts. It builds nothing with sandboxing `"none"`. The build
creates these paths, in this order:

1. The prepared directory, with its parent directories.
2. Each created directory.
3. Each entry that the prepared directory does not hold yet.

The build of an entry depends on its copy:

- A bound entry gets a mount point that workgraph creates: a directory when
  `<source>/<entry>` is a directory after workgraph follows symbolic links, and
  an empty file otherwise.
- A copied file entry is a `shutil.copy2` of `<source>/<entry>`.
- A copied directory entry is a `shutil.copytree` of `<source>/<entry>`. It
  follows symbolic links and keeps the mode bits. It leaves out each symbolic
  link to a missing target.

With `copy = true`, the build of a prepared mount with a file source is a
`shutil.copy2` of the source to the prepared directory path, and that copy is
the prepared mount. With `copy = false`, the build creates nothing, and the file
mounts as a bound mount mounts it.

`run` builds the prepared mounts after it wipes the run state directory and before it
writes the `run` event. `resume` keeps every path that the prepared directory
holds and creates each missing path, before it writes the `resume` event. A
`resume` of a run that started under sandboxing `"none"` builds the whole
prepared directory.

`run` discards every prepared directory with the run state directory, also a copied
directory that lacks the owner write bit. workgraph copies no write back to the
source.

A failed build prints one message on stderr and exits with code 1. No node runs.

```
mount '<name>': cannot build <path>: <reason>
```

- `<path>` is the path in the prepared directory that the failed step creates.
- `<reason>` is the `strerror` of the operating system error.

A failed build at `run` happens after the wipe of the run state directory, so
the run state directory holds no state, and the run record holds only
`workflow.toml`. A failed build at `resume` writes no `resume` event.

## Environment

The container of an agent node run, a command node run, or a script node run
receives only these variables:

- `HOME` and `PATH`, with the values of the environment of workgraph. A variable
  entry that sets `PATH` replaces the `PATH` of the container.
- The home variable of each kept home mount of the expanded access, set to the
  destination of the mount. The home variable is `CLAUDE_CONFIG_DIR` for a
  Claude home mount, `CODEX_HOME` for a Codex home mount,
  `PI_CODING_AGENT_DIR` for a Pi home mount, and `COPILOT_HOME` for a Copilot
  home mount. A home mount whose destination is the default harness home of its
  harness sets no variable. The default harness homes are `~/.claude`,
  `~/.codex`, `~/.pi/agent`, `~/.copilot`, `~/.local/share/amp`, and
  `~/.gemini`. An Amp home mount sets no variable and has the destination
  `~/.local/share/amp`, and an Antigravity home mount sets no variable and has
  the destination `~/.gemini`. A
  home mount of another harness than the harness of the node sets its variable
  too.
- Only a node run with hosts receives the proxy variables; see
  [Network](#network):
  - `HTTPS_PROXY` and `https_proxy`, set to `http://127.0.0.1:<port>`.
  - `NO_PROXY` and `no_proxy`, set to `localhost,127.0.0.1,::1`.
  - For a Claude agent node run, `CLAUDE_CODE_PROXY_RESOLVES_HOSTS`, set to `1`.
- For a Copilot agent node run, `COPILOT_TASK_WAIT_TIMEOUT_SECONDS`, set to
  `1800`.
- For an Antigravity agent node run, `AGY_CLI_DISABLE_AUTO_UPDATE`, set to
  `true`.
- For a command node run and a script node run, `WORKGRAPH_STORE`,
  `WORKGRAPH_HANDOFF`, and `WORKGRAPH_INSTRUCTION`, under the rules of a command
  node run on the host. See [Store](workflow-files.md#store). An agent node run
  receives none of the three, even when the environment of workgraph holds them.
- The variables of each variable entry of the expanded access, in access order
  and `set` order:
  - A literal gives its value.
  - A source gives the value that the host variable has in the environment of
    workgraph at the start check.
  - workgraph does not pass a skipped variable, so an image variable of the
    same name keeps its value; see [Access check](#access-check). A skipped
    `PATH` is the exception: the container receives the `PATH` of the
    environment of workgraph.
- The variables that the image sets with `ENV`. A variable that workgraph
  passes replaces an image variable of the same name.

podman also sets `container` and `HOSTNAME`. No other variable of the
environment of workgraph reaches the container.

workgraph passes `HOME`, `PATH`, the home variables, the proxy variables, and
the variables `COPILOT_TASK_WAIT_TIMEOUT_SECONDS`,
`AGY_CLI_DISABLE_AUTO_UPDATE`, `WORKGRAPH_STORE`,
`WORKGRAPH_HANDOFF`, and `WORKGRAPH_INSTRUCTION` that the node run receives as
`--env NAME` with no value. The `podman` process holds their values in its
environment.

workgraph passes the variables of the variable entries in an env file. The env
file is a memfd that the `podman run` command reads with
`--env-file /dev/fd/<n>`. It holds one line `<variable>=<value>` per variable,
in access order and `set` order, and each line ends with a newline. A node run
that receives no variable from its variable entries gets no env file.

workgraph omits `--env PATH` when a variable entry sets `PATH`, so the
container gets the `PATH` of the entry. Otherwise it passes `--env PATH`, and a
skipped `PATH` gives the container the `PATH` of the environment of workgraph.

No value of a variable entry appears in the podman argv, the journal, or the run
record.

With sandboxing `"none"`, every spawn inherits the environment of workgraph, and
a variable entry has no effect. A Copilot spawn receives
`COPILOT_TASK_WAIT_TIMEOUT_SECONDS=1800`, and an Antigravity spawn receives
`AGY_CLI_DISABLE_AUTO_UPDATE=true`. Each replaces a value of the environment of
workgraph.

## Network

The allowlist of a node run is the union of the `host:port` pairs of the
[network rules](configuration.md#network-rules) of its expanded access. The
loopback ports of a node run are the union of the `loopback_ports` of the
network rules of its expanded access. An open rule is a network rule with
`open = true`. A node run with hosts is a node run whose expanded access reaches
hosts and no open rule.

| Expanded access | `<network>` | Proxy |
|---|---|---|
| reaches no network rule | `none` | none |
| reaches an open rule, no loopback port | `pasta` | none |
| reaches an open rule and loopback ports | `pasta:-T,<port>,-T,<port>…` | none |
| reaches hosts and no open rule | `pasta:--splice-only,-T,<proxy port>,-T,<port>…` | one listener on `127.0.0.1:<proxy port>` |
| reaches loopback ports only | `pasta:--splice-only,-T,<port>,-T,<port>…` | none |

`-T,<proxy port>` comes first when the node run has a proxy, and `-T,<port>`
follows for each loopback port in ascending order. A loopback port equal to the
proxy port appears once, because pasta refuses a repeated `-T` port. With
`-T,<port>`, a connection from the container to `127.0.0.1:<port>` reaches
`127.0.0.1:<port>` of the host. A host loopback port without `-T` stays
unreachable.

The open network reaches the internet and the services of the host on its
non-loopback addresses through `host.containers.internal`, and it has DNS. A
node run whose expanded access reaches an open rule gets no listener, no proxy
variable, and no `network_denied` event, also when its expanded access reaches
hosts. Every spawn keeps `--http-proxy=false`, also on the open network.

The blocked hosts of a node run are the union of the `blocked_hosts` of the
network rules of its expanded access. A blocked host stays blocked when another
of these network rules lists it in `hosts` or opens the network without
`blocked_hosts`. The block has these limits:

- It covers the exact name: `example.com` covers neither `www.example.com` nor
  `example.com.`.
- It covers names, not addresses: a program that has the address, or gets it
  without `/etc/hosts`, connects, and an IPv4 address in `blocked_hosts` has no
  effect.
- It does not cover a name that `/etc/hosts` of the host defines: the node run
  connects to the address in that file.
- The journal shows no denial.

workgraph checks each spawn of a node run with hosts before it starts the
container, in this order:

1. Before it binds the proxy listener, it checks that `ip` resolves through
   `PATH`. The failure is
   `node '<node>': spawn failure: a node run with hosts needs ip on PATH`.
2. It checks that no port of a host entry equals a loopback port of the node
   run. The failure names the lowest equal port:
   `node '<node>': spawn failure: host entry port <port> is a loopback port of the node run`.
3. It checks that no port of a host entry equals the proxy port. The failure is
   `node '<node>': spawn failure: host entry port <port> is the proxy port`.

A failed check ends the node run with its failure, and no container starts.

For a node run with hosts, workgraph binds a listener on `127.0.0.1` with an
ephemeral port before it builds the `podman run` command. `-T,<proxy port>`
forwards that loopback port of the container to the listener. Each spawn gets
its own listener and its own allowlist, so two fanned-out node runs get two
listeners. The proxy closes when the spawn ends, also after a cancellation and
after a spawn failure. The close ends every listener and every open relay of the
proxy, those of the [direct connections](#direct-connections) included. A node
run with loopback ports only gets no listener and no proxy variable.

The proxy runs in the `workgraph run` process. It handles each connection to
`<proxy port>` with these rules, in this order:

1. It reads the request line and the headers up to the first empty line, and it
   ignores the headers. A client that closes first, or sends 64 KiB without an
   empty line, gets no response.
2. A request line without a target gets `400 Bad Request`.
3. A method other than `CONNECT` gets `405 Method Not Allowed`.
4. A target `<host>:<port>` without a decimal port gets `400 Bad Request`.
5. A target whose lowercase host and port are not in the allowlist gets
   `403 Forbidden`.
6. The proxy resolves the host with `socket.getaddrinfo` in the `workgraph run`
   process. A host that does not resolve gets `502 Bad Gateway`.
7. A host with any resolved address that is loopback, link-local, unspecified,
   or multicast gets `403 Forbidden`.
8. The proxy connects to the resolved addresses in order. When no address
   accepts, the client gets `502 Bad Gateway`.
9. The proxy answers `200 Connection Established` and relays bytes in both
   directions. A side that closes ends its direction, and the proxy shuts down
   the write side of the other side.

A `403 Forbidden` is a denial, and so is a
[direct connection](#direct-connections) that the proxy closes because its
destination is not a pinned pair. The proxy appends one `network_denied` event to
the journal for each distinct `host:port` that it denies in a spawn. The event
holds `node`, the node run name, `host`, and `port`. `host` is the lowercase host
of the request, or the IPv4 address of a denied direct connection.
`show-journal` renders the event as
`node '<node>': network denied <host>:<port>`, with `<node>` the node name. The
event prints no progress line. A fresh spawn of a fallback gets a new proxy, so
a target that both spawns deny writes two events.

The container of a node run with hosts and the container of a node run with
loopback ports only have no DNS and send no packet to another machine. In both, a
connection to a loopback port without `-T` fails with `Connection refused` and
writes no journal line. The port of a pinned pair is an exception; see
[Direct connections](#direct-connections). A direct TCP connection from a node
run with loopback ports only to a non-loopback address fails with
`Network is unreachable` and writes no journal line.

### Direct connections

A direct connection is a TCP connection that a program in the container opens to
its destination without a `CONNECT` request. The proxy relays a direct
connection of a node run with hosts when its destination is a pinned pair.

After the three checks, workgraph looks up the IPv4 addresses of each host of the
host entries once, in the `workgraph run` process. The first address of the
result is the pinned address of the host. A host has no pinned address when its
lookup fails, or when its first address is loopback, link-local, unspecified, or
multicast. A pinned host is a host with a pinned address. A pinned pair is the
pinned address of a host and the port of one host entry of that host. A program
in the container finds a pinned host in `/etc/hosts`.

For each spawn of a node run with hosts, workgraph creates a hook directory with
`tempfile.mkdtemp(prefix="workgraph-hooks-")`. The directory holds the Unix
socket `listeners.sock` and the hook file `network.json`. The hook file makes
podman run the network hook of workgraph at the `createRuntime` stage, on the
host, with the Python interpreter of workgraph. workgraph removes the hook
directory when the spawn ends, also after a cancellation and after a spawn
failure.

The network hook does these steps:

1. It enters the network namespace of the container.
2. It sets `lo` up and adds the route `local default dev lo` with the `ip` of the
   first check. With this route, the kernel delivers every IPv4 connection of the
   container inside the container.
3. It opens one listener on `0.0.0.0:<port>` for each distinct port of the pinned
   pairs. A spawn without a pinned host gets the route and no listener.
4. It sends the listeners to the `workgraph run` process over `listeners.sock`.

When the network hook fails, podman does not start the container. A command node
run and a script node run then end with the spawn failure of a podman error, and
an agent node run treats the exit as any other non-zero exit of the harness; see
[Container](#container).

The proxy accepts the connections of these listeners. The destination of a
connection is the address and the port that the program connected to.

- For a pinned pair, the proxy connects to that address and port from the host
  and relays bytes in both directions. It sends no HTTP line. When the connection
  from the host fails, the proxy closes the connection of the container and
  writes no journal event.
- For any other destination, a loopback address included, the proxy closes the
  connection, relays no byte, and denies the address and the port.

A direct IPv4 connection from a node run with hosts to a port with no listener
fails with `Connection refused` and writes no journal event. pasta listens on the
proxy port and on each loopback port of the node run. pasta accepts a connection
to a non-loopback address on one of these ports and relays no byte of it. Such a
connection writes no journal event.

## Cancellation

The hard time limit, an interrupt, and the cancellation of a fan-out each
cancel a spawn. For the spawn of a `podman run` command, the cancellation kills
the process group and the descendants of the `podman run` process and reaps it,
as on the host. Then it runs `podman rm -f -t0 <name>`, with `<name>` the name of
the container, which removes the container. `podman rm` runs in the environment
of the `podman run` process.

At the hard time limit, workgraph first sends SIGINT to the process group of the
`podman run` process and waits up to 5 s for it to exit. `podman run` passes the
SIGINT to the process in the container before the cancellation.

A failed `podman rm` raises no error.

## Leftover containers

A leftover container is a container of a node run that outlives the `run` or
`resume` that started it, for example after a `kill -9` of the `workgraph run`
process. With sandboxing `"podman"`, `run` and `resume` remove every leftover
container of the target directory before the first spawn, and
`resume --interactive` removes them before it starts the harness. With
`"none"`, they run no `podman ps` and remove no container.

The removal runs two podman commands in the environment of workgraph:

1. `podman ps --all --filter label=workgraph.directory=<real path of the target directory> --format json`
   lists the containers, stopped ones included, with no stdin. The filter
   matches the label value exactly, so a container of another directory stays.
2. `podman rm -f -t0 <container>` removes each listed container, in listing
   order. `<container>` is the first entry of the `Names` field.

The lock rules out a live run in the directory, so every listed container is a
leftover container, also a container without the label `workgraph.node-run`.
workgraph runs no other liveness check.

The removal has this place:

- `run` removes the leftover containers after the start check and before it
  creates the run record and wipes the run state directory.
- `resume` removes them after the start check and after it applies `--add`,
  `--sub`, and `--set`, and before it builds the prepared mounts and writes the
  `resume` event. A `resume` that a limit refuses removes no container.
- `resume --interactive` removes them inside the lock, after its refusals and
  its podman check, and before it starts the harness. It prints one line on
  stdout for each removed container,
  `leftover container <container> of <node_run> removed`, or
  `leftover container <container> removed` for a container without the label
  `workgraph.node-run`. It writes no `container_removed` event.
- `resume --interactive --print-command` takes no lock and removes no
  container.

`run` and `resume` append one `container_removed` event to the journal for each
removed container, in removal order. `run` appends them after the `run` event,
the `mount_skipped` events, and the `variable_skipped` events. `resume` appends
them after the `resume` event, the `mount_skipped` events, and the
`variable_skipped` events. The event holds `container`, the name of the
container, and `node_run`, the value of its `workgraph.node-run` label, or
`null` when the container has no such label. `show-journal` renders it as
`leftover container <container> of <node_run> removed`, and as
`leftover container <container> removed` when `node_run` is `null`. The event
prints no progress line.

When `podman ps` exits with a non-zero code, the command prints the following
message on stderr and exits with code 1, with `<code>` the exit code of
`podman ps`:

```
cannot list leftover containers: podman ps exited with code <code>
```

When `podman rm` exits with a non-zero code, the command prints the following
message on stderr and exits with code 1, with `<container>` the name of the
container and `<code>` the exit code of `podman rm`. workgraph removes no
further container.

```
cannot remove leftover container <container>: podman rm exited with code <code>
```

`podman rm -f` exits with code 0 for a container that no longer exists, so a
container that exits between the listing and its removal causes no failure.

After either failure, the command starts no spawn and writes no
`container_removed` event, also for a container that it removed before the
failure. `run` creates no run record. `resume` leaves the run record unchanged.
Both leave the run state directory unchanged. `resume --interactive` prints the
same message, exits with code 1, prints no line for a removed container, and
starts no harness.

## Start check

With sandboxing `"podman"`, `run` and `resume` check the podman installation and
the workflow before the first spawn. With `"none"`, they run no check.

A failed check prints one message on stderr and exits with code 1. It starts no
spawn and leaves the run state directory unchanged. `run` creates no run record.
`resume` leaves the run record unchanged.

### Podman check

The podman check tests that `podman` resolves through `PATH`. It runs inside
the lock, after `run` or `resume` reads the configuration files. When `podman`
does not resolve, the command prints the following message.
`resume --interactive` runs the check after its refusals and prints the same
message:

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

### Seccomp profile check

The seccomp profile check builds the seccomp profile of the containers from the
default seccomp profile of podman. It runs the following command in the
environment of workgraph.

```
podman info --format '{{.Host.Security.SECCOMPProfilePath}}'
```

The command prints the path of the default profile. The path is the value of
`seccomp_profile` when the `containers.conf` of podman sets the key. The check
reads the JSON object of the file at that path and builds the profile by these
rules:

- It removes `keyctl` from the `names` of every rule in `syscalls`. It leaves out
  a rule that names no other system call, also a rule with `"name": "keyctl"`.
- It appends the rule
  `{"names": ["keyctl"], "action": "SCMP_ACT_ERRNO", "errnoRet": 38}` to
  `syscalls`. A default profile without `syscalls` gets this single rule.
- It keeps every other key, rule, and name, in their order.

The check runs once per `run` or `resume`. It fails in these cases, each with one
message:

- `podman info` exits with a non-zero code:
  `cannot find the default seccomp profile: podman info exited with code <code>`.
- `podman info` prints an empty path or `unconfined`:
  `podman has no default seccomp profile file; set seccomp_profile in containers.conf to a profile file`.
- workgraph cannot read the file:
  `cannot read the default seccomp profile <path>: <reason>`. `<reason>` is the
  `strerror` of the operating system error.
- The file is not a JSON object:
  `cannot read the default seccomp profile <path>: not a JSON object`.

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

A mount with the source `@tree`, `@tree/<path>`, or `@git` resolves before the
rules apply. The check runs two git commands in the real path of the target
directory, once per `run` or `resume`:

- `@tree`, the run working tree, is the output of `git rev-parse --show-toplevel`.
  `@tree/<path>` is `<path>` relative to it.
- `@git`, the run git directory, is the output of
  `git rev-parse --path-format=absolute --git-common-dir`.

The source and the destination of the mount are the resolved path after
`os.path.normpath`, and every container of the `run` or `resume` receives them.
A failed git command, including a target directory outside a git working tree
and a host without git, makes the source missing.

The rules and messages are:

- A name that none of `[mounts]`, `[networks]`, `[variables]`, `[containers]`,
  and `[groups]` defines fails with `access name '<name>' is not in the catalog`. The message
  covers a name that `access` lists directly.
- A path source that does not exist after `~` expansion fails with
  `mount '<name>': source <path> is missing`. A symbolic link to a missing
  target counts as missing.
- A missing source `@tree` fails with
  `mount '<name>': source @tree: <real path of the target directory> is in no git working tree`.
  A missing source `@git` fails with the same message and `source @git`. A
  missing source `@tree/<path>` fails with the same message and
  `source @tree/<path>`. A resolved path of `@tree/<path>` that does not exist
  fails with `mount '<name>': source <resolved path> is missing`.
- A missing source of a mount with `optional = true` skips the mount instead of
  failing. No container of the `run` or `resume` receives a skipped mount, and
  the rules below ignore it. A skipped mount counts once across all nodes. The
  kept mounts of a node are the mounts of its expanded access that the check
  does not skip.
- A kept prepared mount with `include` or `exclude` whose source is not a
  directory fails with
  `mount '<name>': include and exclude need a directory source; <path> is a file`.
  `<path>` is the source.
- A kept mount with `readonly` whose source is not a directory fails with
  `mount '<name>': readonly needs a directory source; <path> is a file; for a file, use mode = "ro"`.
  `<path>` is the source. The rule has the place of the rule above in the order
  of the rules.
- An `include` pattern with no `*`, `?`, or `[` whose path under the source does
  not exist fails with
  `mount '<name>': include entry <pattern> is missing in <source>`. A symbolic
  link to a missing target counts as missing. The first such pattern in
  `include` order names the message. A mount with `optional = true` fails this
  rule too. A wildcard pattern of `include` and an `exclude` pattern may match
  nothing.
- Two mounts with one destination fail with
  `mounts '<a>' and '<b>' have the same destination <path>`. `<a>` comes first
  in the access. The check compares the destinations after `~` expansion and
  `os.path.normpath`, and it follows no symbolic link.
- A destination that workgraph provides fails with
  `mount '<name>': destination <path> is provided by workgraph`. A destination
  equal to the run state directory `.workgraph/run-state/` of the target
  directory, or inside it, fails. For a script node, a destination equal to the
  resolved script path fails too. A destination equal to the host home path or
  to the target directory passes.

For each name, the check applies these rules in this order: the name is in the
catalog, the source exists or the mount is skipped, a prepared mount with
`include` or `exclude` has a directory source, every `include` pattern without
a wildcard names an existing path, no other mount has the same destination, and
workgraph does not provide the destination.

After these six rules, the check applies a seventh rule to the name, for every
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

A network rule or a variable entry of the expanded access passes the rules of a
name. Neither is a kept mount or a skipped mount, and neither gets a
`mount_skipped` event.

After the rules of the names of a node, the check applies the mount point rule
to the node. It covers the mounts of the access that the check keeps, in access
order, and leaves out the skipped mounts. For each mount `<a>` and each mount
`<b>` whose destination contains the destination of `<a>`, it tests the host
path `<source of b>/<destination of a relative to the destination of b>` with
`os.path.exists`. The check compares the destinations after `~` expansion and
`os.path.normpath`, and it follows no symbolic link. A prepared mount `<b>` also
needs its prepared directory to hold the mount point: the path of `<a>` relative
to `<b>` must be at or inside an entry of `<b>`, or be a created directory of
`<b>`; see [Prepared mounts](#prepared-mounts). A path that the host lacks, or
that the prepared directory does not hold, fails with one of these messages:

- `mount '<a>': mount point <host path> does not exist inside read-write mount '<b>'`
  when `<b>` is read-write.
- `mount '<a>': mount point <host path> does not exist inside read-only mount '<b>'`
  when `<b>` is read-only.

The first failing mount point in access order of `<a>`, then of `<b>`, names the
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

After the mount point rule, and after the harness rules for an agent node, the
check applies the variable rules to the node. It visits the variable entries of
the expanded access in access order and the variables of each entry in `set`
order. It applies these rules to each variable, in this order:

1. A variable that an earlier variable entry of the expanded access sets fails
   with `variable <variable> is set by '<a>' and '<b>'`. `<a>` and `<b>` are
   variable entries, and `<a>` comes first in the access. The rule compares
   every variable of `set`, also a variable that rule 2 skips.
2. A `source` whose host variable is absent from the environment of workgraph
   fails with `host variable <host variable> is not set`. A variable entry with
   `optional = true` skips that variable instead and keeps its other variables.
   A host variable set to the empty string counts as set.
3. The check applies this rule to the resolved value of the variable, a literal
   or the value of its host variable. A value that holds a line feed or a
   carriage return fails with
   `variable <variable> of '<entry>' holds a line break`. Otherwise, a line
   `<variable>=<value>` longer than 65535 bytes fails with
   `variable <variable> of '<entry>' is longer than 65535 bytes`. The check
   counts the bytes of `os.fsencode` of `<variable>=<value>`, which is the UTF-8
   length of a valid text. A variable that rule 2 skips has no value and passes
   rule 3.

A variable entry that the expanded access reaches twice, directly or through
groups, passes rule 1. The check reads the host variables from the environment
of workgraph at each `run` and each `resume`.

`run` appends one `mount_skipped` event to the journal for each skipped mount,
after the `run` event. `resume` appends them after the `resume` event. The
event holds `mount`, the name of the mount, and `source`, the source of the
mount. A skipped mount that groups reach gets one event, which names the
mount. `show-journal` renders it. The event prints no progress line.

`run` appends one `variable_skipped` event to the journal for each skipped
variable, after the `run` event and the `mount_skipped` events. `resume`
appends them after the `resume` event and the `mount_skipped` events. The event
holds `entry`, the name of the variable entry, `variable`, the name of the
skipped variable, and `source`, the name of its host variable. A variable that
several nodes skip gets one event. `show-journal` renders it as
`variable <variable> of '<entry>' skipped: host variable <source> is not set`.
The event prints no progress line.

With sandboxing `"none"`, workgraph runs no start check and writes no event.

### Place of the checks

- `run` applies the podman check inside the lock, before the stopped-run check.
  It applies the image check, the seccomp profile check, and the access check,
  in this order, after the stopped-run check and before it creates the run
  record.
- `resume` applies the podman check inside the lock, before it reads the run
  state. It applies the image check, the seccomp profile check, and the access
  check, in this order, after the decision check and the instruction check, and
  before it writes the `resume` event.
- `resume --interactive` applies the podman check inside the lock, after its
  refusals, and applies no other check.

## Nested containers

A node run that runs podman, such as the test suite of workgraph, runs
containers inside its own container. A nested container runs with the same
rootless podman and the image store of the host, read-only. It needs these
parts of the access:

- A container setting with `unmask_proc = true`. A nested container mounts a new
  `proc`, and the kernel refuses that mount while parts of `/proc` are masked.
- `/dev/net/tun`, because pasta creates its tap device with it.
- `/etc/containers`, read-only, for `policy.json` and `registries.conf`.
- The image store of the host, read-only, at
  `/var/lib/host-containers-storage`, so that a nested container finds the
  image without a pull.
- `~/.config/containers` with `storage.conf` and `containers.conf` from
  [nested-podman](nested-podman/), read-only.

`storage.conf` adds the image store of the host as an additional image store.
It sets `ignore_chown_errors`, because the container has no subordinate ids
for the user, so podman maps only the uid of the user into a nested container.
The nested image store lies in the home directory of the node run.

`containers.conf` sets these keys:

- `utsns = "host"`, because the seccomp profile of the container refuses
  `sethostname`. Each nested container shares the host name of the container
  of the node run.
- `default_sysctls = []`, because `/proc/sys` of the container is read-only to
  the user.
- `cgroup_manager = "cgroupfs"` and `events_logger = "file"`, because the
  container has no systemd.

A nested container also refuses `keyctl`, because the seccomp profile of the
container of the node run applies to it. The user of nested containers changes no
file of [nested-podman](nested-podman/), no access, and no other setting.

## Documented catalog

[catalog.toml](catalog.toml) defines the catalog entries of the workflows of
this repository and the entries of the Copilot, Amp, and Antigravity harnesses.
The workflows of this repository list every name of the table except `codex`,
`copilot`, `amp`, and `antigravity` in their `access` settings. No workflow of
this repository uses a Copilot node, an Amp node, or an Antigravity node. An
agent node with `harness = "copilot"` also needs `system`, which provides the
`node` that the Copilot launcher runs:

| Name | Entries that it reaches |
|---|---|
| `system` | group: `usr` (`/usr`, `ro`), `etc-ssl` (`/etc/ssl`, `ro`), `etc-alternatives` (`/etc/alternatives`, `ro`) |
| `claude` | group: `claude-home` (`~/.workgraph/claude-home`, `rw`, Claude home), `claude-install` (`~/.local/share/claude/versions`, `ro`), `claude-hosts` (`api.anthropic.com`, `platform.claude.com`) |
| `codex` | group: `codex-home` (`~/.workgraph/codex-home`, `rw`, Codex home), `codex-install` (`~/.codex/packages/standalone/releases`, `ro`), `codex-hosts` (`chatgpt.com`, `auth.openai.com`) |
| `pi` | group: `pi-home` (`~/.workgraph/pi-home`, `rw`, Pi home), `pi-bin` (`~/.pi/agent/bin`, `ro`), `pi-install` (`~/.pi/agent/install`, `ro`), `local-bin` (`~/.local/bin`, `ro`), `pi-hosts` (`api.anthropic.com`, `console.anthropic.com`, `api.deepseek.com`) |
| `copilot` | group: `copilot-home` (`~/.workgraph/copilot-home`, `rw`, Copilot home), `copilot-install` (`~/.local/lib/node_modules/@github`, `ro`), `local-bin` (`~/.local/bin`, `ro`), `copilot-hosts` (`api.github.com`, `api.individual.githubcopilot.com`, `telemetry.individual.githubcopilot.com`, `exp.individual.githubcopilot.com`, `cafe.github.com`) |
| `amp` | group: `amp-home` (`~/.workgraph/amp-home/amp` at `~/.local/share/amp`, `rw`, Amp home), `amp-install` (`~/.amp/bin`, `ro`), `amp-hosts` (`ampcode.com`, `authapi.ampcode.com`), `local-bin` (`~/.local/bin`, `ro`) |
| `antigravity` | group: `agy-home` (`~/.workgraph/agy-home` at `~/.gemini`, `rw`, Antigravity home), `agy-hosts` (`aicode.googleapis.com`, `daily-cloudcode-pa.googleapis.com`, `oauth2.googleapis.com`, `www.googleapis.com`), `local-bin` (`~/.local/bin`, `ro`) |
| `tree-ro` | mount: `@tree`, `ro` |
| `tree-rw` | mount: `@tree`, `rw` |
| `git-ro` | mount: `@git`, `ro` |
| `git-rw` | mount: `@git`, `rw` |
| `gitconfig` | mount: `~/.gitconfig`, `ro` |
| `github-read` | group: `github-read-token` (`GH_TOKEN` from `WG_GH_READ_TOKEN`, `GH_TELEMETRY`), `github-api` (`api.github.com`) |
| `github-issues` | group: `github-issues-token` (`GH_TOKEN` from `WG_GH_ISSUES_TOKEN`, `GH_TELEMETRY`), `github-api` (`api.github.com`) |
| `github-claim` | group: `github-claim-token` (`GH_TOKEN` from `WG_GH_CLAIM_TOKEN`, `GH_TELEMETRY`), `github-api` (`api.github.com`) |
| `github-pr` | group: `github-pr-token` (`GH_TOKEN` from `WG_GH_PR_TOKEN`, `GH_TELEMETRY`, and the nine `GIT_CONFIG_*` variables), `github-api` (`api.github.com`), `github-web` (`github.com`) |
| `uv` | group: `local-bin` (`~/.local/bin`, `ro`), `uv-python` (`~/.local/share/uv/python`, `ro`), `uv-cache` (`~/.cache/uv`, `rw`), `pypi` (`pypi.org`, `files.pythonhosted.org`) |
| `podman` | group: `nested` (`unmask_proc = true`), `dev-tun` (`/dev/net/tun`, `rw`), `etc-containers` (`/etc/containers`, `ro`), `host-image-store` (`~/.local/share/containers/storage` at `/var/lib/host-containers-storage`, `ro`), `nested-podman-config` (`~/.workgraph/nested-podman` at `~/.config/containers`, `ro`) |

To run these workflows under sandboxing `"podman"`:

1. Copy the five tables of `catalog.toml` into a configuration file, such as the
   home configuration file `~/.workgraph/config.toml`.
2. Set `sandboxing = "podman"` and the `[podman]` table with `image` in a
   configuration file.
3. Create and log in to each harness home, with the commands in the comment
   above `claude-home`, `codex-home`, `pi-home`, `copilot-home`, `amp-home`,
   and `agy-home`. The sections below describe the Copilot login, the Amp login,
   and the Antigravity login.
4. Set the host variables `WG_GH_READ_TOKEN`, `WG_GH_ISSUES_TOKEN`, and
   `WG_GH_PR_TOKEN` in the environment of workgraph. Each holds a fine-grained
   GitHub token with these repository permissions:

   | Host variable | Group | Nodes | Use | Permissions |
   |---|---|---|---|---|
   | `WG_GH_READ_TOKEN` | `github-read` | `dispatch`, `validate-plan`, `implement`, `acceptance`, `validate-acceptance`, and the four reviews | read the issue and its comments | Issues read, Contents read |
   | `WG_GH_ISSUES_TOKEN` | `github-issues` | `diagnose`, `design`, `plan` | read the issue, post and edit its comments, and edit its body | Issues write, Contents read |
   | `WG_GH_PR_TOKEN` | `github-pr` | `pr` | read the issue, push the branch, open or edit the pull request, and post or edit its acceptance comment | Contents write, Pull requests write, Issues read |

   A push that changes a file under `.github/workflows/` also needs Workflows
   write on `WG_GH_PR_TOKEN`.

   Set `WG_GH_CLAIM_TOKEN` for the `claim` node, in the group `github-claim`.
   It holds a classic token with the `repo`, `project`, and `read:org`
   scopes. A fine-grained token cannot edit a Project that a user owns.
   `gh project` needs `read:org` to tell a user owner from an organization
   owner.
5. Copy the files of [nested-podman](nested-podman/) into
   `~/.workgraph/nested-podman`.

### Copilot login

A container cannot read a system credential store, so the Copilot token must be
in `config.json` of the Copilot home. The login stores the token there when
`storeTokenPlaintext` is `true` in the `settings.json` of that home:

```sh
mkdir -p ~/.workgraph/copilot-home
echo '{"storeTokenPlaintext": true}' > ~/.workgraph/copilot-home/settings.json
gh auth token | env -u DBUS_SESSION_BUS_ADDRESS COPILOT_HOME=~/.workgraph/copilot-home copilot login --with-token
```

This was tested on Linux with `DBUS_SESSION_BUS_ADDRESS` unset, so the login found
no credential store. Other hosts are not tested.

Under sandboxing `"podman"`, the Copilot home of the runs is the source of the
`copilot-home` mount. The command of the step that saves the folder trust is
therefore `COPILOT_HOME=~/.workgraph/copilot-home copilot`.
[Agent definitions](agent-definitions.md) states the step.

A node run in a linked worktree needs `git-ro` or `git-rw` in its access.
Without the mount of the run git directory, Copilot does not treat the linked
worktree as a part of the trusted repository.

### Copilot with `--sandbox`

A Copilot node with `--sandbox` in its `arguments` also needs `nested` and
`dev-tun` in its `access`. With a read-only working tree, add this to
`~/.workgraph/copilot-home/settings.json`, because Copilot otherwise asks for
write access to the working directory:

```json
{"sandbox": {"addCurrentWorkingDirectory": false, "userPolicy": {"filesystem": {"readonlyPaths": ["."]}}}}
```

### Amp login

The login saves the credentials in `secrets.json` in the source of `amp-home`.
Amp reads its data directory from `$XDG_DATA_HOME/amp`, so the login sets
`XDG_DATA_HOME` to the parent of the source:

```sh
mkdir -p ~/.workgraph/amp-home/amp
XDG_DATA_HOME=~/.workgraph/amp-home amp login
```

An Amp node can authenticate with an access token instead. A variable entry
sets `AMP_API_KEY` from a host variable, and the `access` of the Amp node lists
the entry:

```toml
[variables.amp-api-key.set]
AMP_API_KEY = { source = "WG_AMP_API_KEY" }
```

### Antigravity login

The login is the file `antigravity-cli/antigravity-oauth-token-unified` in the
harness home. A container cannot read a login that is only in a keyring. In a
container, `agy` reads the file only when the empty file of the `touch` line
exists:

```sh
mkdir -p ~/.workgraph/agy-home
agy --gemini_dir="$HOME/.workgraph/agy-home" login
touch ~/.workgraph/agy-home/antigravity-cli/antigravity-oauth-token-unified-session
```

Afterwards, the everyday `agy` of the host may need one normal `agy login`.

## Take-over

A [take-over](commands.md#take-over) opens the agent session of a stopped run in
an interactive harness session. That session runs on the host, so the access of
the node does not apply. It uses the harness home of the node: the source of the
home mount of the node's harness. The shell line sets one variable after
`cd <target> &&`, or passes one argument to `agy`, and the harness that
`resume --interactive` starts has the same variable in its environment, or
gets the same argument:

| Harness | Assignment or argument | Default harness home |
| --- | --- | --- |
| Claude Code | `CLAUDE_CONFIG_DIR=<source>` | `~/.claude` |
| Codex | `CODEX_HOME=<source>` | `~/.codex` |
| Pi | `PI_CODING_AGENT_DIR=<source>` | `~/.pi/agent` |
| Copilot | `COPILOT_HOME=<source>` | `~/.copilot` |
| Amp | `XDG_DATA_HOME=<parent directory of the source>` | `~/.local/share/amp` |
| Antigravity | `--gemini_dir=<source>`, no variable | `~/.gemini` |

- The line holds no assignment and no `--gemini_dir` when the normalized source
  is the default harness home.
- The line sets no variable of a [variable entry](configuration.md#variable-entries).
- The command refuses no home mount. It prints the line also for a prepared home
  mount and for a missing source.
- workgraph does nothing about a file that the interactive session writes
  outside the mounts.

The agent session does not open with these home mounts:

- a Codex home mount whose destination differs from its source;
- a prepared home mount;
- an Amp home mount whose source is not named `amp`.

## Limits

- A node run with an `rw` mount of the run working tree can write the target
  configuration file and the definitions of the target level. The next `run` or
  `resume` reads them; see
  [Levels and merge](configuration.md#levels-and-merge). A mount of the run
  working tree whose read-only paths hold `.workgraph` of the target directory
  keeps a node run from writing the target level; see
  [What workgraph provides](#what-workgraph-provides).
- A read-only path is relative to the source of its mount. On a mount of the
  run working tree, `.workgraph` names the target level only when the target
  directory is the run working tree. For a target directory at `<sub>` of the
  run working tree, the path of the target level is `<sub>/.workgraph`.
- A node run whose access lists another mount that reaches a read-only path at
  another destination writes the path in the mode of that mount.
- A node run whose access lists a mount of the same source without read-only
  paths writes every path of the source.
- A node run with a read-write mount of the run git directory can commit a
  change of a read-only path of the run working tree. The commit shows the
  change, and a later checkout of the commit writes it to the run working tree.
- Each ancestor of a read-only path is a mount of its own. A rename or a hard
  link between two paths that lie in different mounts of the container fails
  with `Invalid cross-device link`.
- workgraph creates a missing read-only path as a directory, whatever its name.
  A path that a program reads as a file must exist before the spawn.
- workgraph leaves the directories that it creates for missing read-only paths
  and missing ancestors in the source.
- A `resume` keeps the paths that a prepared directory holds. An `exclude` that
  the user adds before a `resume` takes effect at the next `run`.
- The [network](#network) of a node run with hosts has these limits:
  - For a `CONNECT` request, the allowlist limits destinations by name and port,
    not by content. workgraph inspects no TLS.
  - workgraph checks a [direct connection](#direct-connections) by address and
    port, not by name. Another site on the same address and port is reachable.
  - The pinned address of a host stays the same for the whole spawn.
  - A direct connection works over IPv4 and TCP only.
  - workgraph sets no `HTTP_PROXY`, and the proxy answers no method other than
    `CONNECT`. A plain HTTP client reaches a pinned pair over a direct
    connection.
  - A client that ignores `HTTPS_PROXY` reaches only the forwarded loopback
    ports and the pinned pairs.
  - A program in the container cannot bind the port of a pinned pair on an IPv4
    address.
  - podman runs the network hook and no hook of its default hook directories.
  - An SSH remote needs a `github.com:22` host entry. ssh reaches the pinned
    pair of that host entry directly. A host without a pinned address needs a
    `ProxyCommand` that tunnels through `$HTTPS_PROXY`. This command node reaches
    GitHub over SSH through the proxy with the host entry `github.com:22` and a
    mount of `/usr` of a Debian host:

    ```
    ssh -o 'ProxyCommand=nc.openbsd -X connect -x ${HTTPS_PROXY#http://} %h %p' git@github.com
    ```

    `nc.openbsd` is the OpenBSD netcat of the `/usr` mount. The shell removes
    `http://` from the value of `HTTPS_PROXY`.
  - A host entry port equal to a loopback port or to the proxy port ends the
    node run with a spawn failure.
- A bound harness home shares the locks inside it with every container and with
  the user's interactive session. Claude also writes the legacy lock
  `<home>.lock` in the parent directory of its home. That lock coordinates only
  the spawns that share that directory.
- A home mount at `~/.claude` leaves `~/.claude.json` in the home directory of
  the node run. workgraph deletes the home directory after the node run.
- workgraph passes no tool argument on any harness. The
  [argument lists](workflow-files.md#harness-tables-and-argument-lists) of the
  workflow set the tools and the Codex sandbox of a node run. A node run
  without them runs with the default tools and permissions of its harness.
- workgraph sets no constraint on the tools of an Amp node run, so sandboxing
  `"podman"` is the only containment of an Amp node run.
- workgraph records no sandboxing mode in the state or the run record. A `resume` under
  another sandboxing mode than the `run` resumes an agent session in another
  harness home when the home mount source differs from the harness home of the
  earlier spawn. The harness then finds no session, the resumed spawn exits
  non-zero, and the fallback starts a fresh session. workgraph does not detect
  the switch.
- The label `workgraph.directory` holds the real path of the target directory at
  the spawn. A `run` or `resume` in a directory that moved after a kill does not
  find the [leftover containers](#leftover-containers) of the old path.
  `podman rm -f -t0 --filter label=workgraph.directory=<old real path>` removes
  them.
- The spawn failure of a command that the [container](#container) cannot start
  has these limits:
  - The rule depends on the message text of catatonit. With another init
    program, which `init_path` in `containers.conf` selects, the exit code of
    the `podman` process selects the outcome of a command that cannot start.
  - A command that starts, writes the line
    `ERROR (catatonit:<number>): failed to exec pid1: <reason>` as the first
    line of its stderr, and exits with code 1 ends its node run with the
    failure.
  - An executable file with no shebang ends its node run with the failure
    `node '<node>': spawn failure: [Errno 8] Exec format error: '<path>'` on the
    host. In the container, catatonit runs it with `/bin/sh`, and the exit code
    of `/bin/sh` selects the outcome.
- The spawn failure of a podman error in a [container](#container) has these
  limits:
  - The rule depends on the message text of podman. When podman writes another
    line before the `Error: ` line, such as a warning, the exit code of the
    `podman` process selects the outcome of the node run.
  - A command that starts, writes a line that starts with `Error: ` as the first
    line of its stderr, and exits with a code from 125 to 127 ends its node run
    with the failure.

### SELinux

With `selinux = "confined"`, a mounted source needs a type that `container_t`
can use:

- `container_file_t` for a read-write source.
- `container_ro_file_t` or a system type for a read-only source.

The paths that workgraph provides need these types too:

- `.workgraph/` of the target directory needs `container_file_t`. It holds the
  run state directory `.workgraph/run-state/`, with the home directory, the
  store directory, the handoff file, and the instruction file of each node run,
  and the prepared directories in `.workgraph/run-state/mounts/`.
  `run` recreates `.workgraph/run-state/`, and the new directory takes the type
  of `.workgraph/`.
- For a script node, the resolved script file needs `container_ro_file_t` or a
  system type.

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

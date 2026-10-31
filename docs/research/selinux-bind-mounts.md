# Podman bind mounts on an SELinux-enforcing host

Research for issue #313, part of the container support design map (#289).

## Question

On an SELinux-enforcing host with rootless podman and `--userns=keep-id`, what
does each label option do to a bind mount: no option, `:z`, `:Z`, and
`--security-opt label=disable`?

## Method

This host runs Ubuntu without SELinux. No probe was run. The answers come from
the podman documentation, the podman and go-selinux source, and the SELinux
policy source. The policy answers come from reading the policy rules. They were
not checked with `sesearch` on a running Fedora or RHEL host.

## Sources

- [P1] podman `docs/source/markdown/options/volume.md`, section "Labeling Volume Mounts",
  containers/podman `main` at d727bf2 (2026-10-30).
- [P2] podman `docs/source/markdown/options/security-opt.md`, same commit.
- [P3] podman `docs/source/markdown/options/mount.md`, `relabel` option, same commit.
- [P4] podman `troubleshooting.md`, items "Permission denied when running Podman commands"
  and 45 "lsetxattr ... operation not permitted", same commit.
- [P5] podman `libpod/container_internal_common.go`, functions `generateSpec` (bind mount
  options `z` and `Z`) and `(*Container).relabel`, same commit.
- [P6] podman `test/system/410-selinux.bats`, tests "container with label=disable" and
  "check relabel", same commit.
- [P7] podman `docs/source/markdown/podman-run.1.md.in`, the SELinux note after the
  `--mount` examples, same commit.
- [G1] opencontainers/selinux `go-selinux/selinux_linux.go`, functions `chcon` and `rchcon`,
  `main` at 1ee8c10 (2026-07-19).
- [G2] opencontainers/selinux `go-selinux/label/label_linux.go`, functions `InitLabels` and
  `Relabel`, same commit.
- [G3] containers/container-libs `storage/store.go`, `CreateContainer` calls
  `label.InitLabels(options.LabelOpts)`, `main` at 8785764 (2026-10-29).
- [C1] containers/container-selinux `container.te`, `container.if`, `container.fc`,
  `main` at 464dd16 (2026-09-08).
- [F1] fedora-selinux/selinux-policy `rawhide` at 8a22f44 (2026-10-23):
  `policy/modules/kernel/domain.te`, `kernel/files.te`, `kernel/files.if`,
  `kernel/corecommands.if`, `contrib/virt.te`, `contrib/virt.if`,
  `system/miscfiles.fc`, `system/userdomain.fc`, `system/userdomain.te`,
  `contrib/gnome.fc`, `contrib/gnome.te`.
- [R1] Red Hat, "runc - Malicious container escape - CVE-2019-5736",
  <https://access.redhat.com/security/vulnerabilities/runcescape>.

## How the label applies

Podman starts a confined container process as `container_t` with a random MCS
pair such as `s0:c45,c745` [P6]. The policy lets `container_t` manage files
labeled `container_file_t` and read files labeled `container_ro_file_t` [C1].
Any other host type is readable only when a rule grants it.

SELinux checks run independently of the user namespace. `--userns=keep-id`
makes the container UID equal the host UID, so the DAC check passes for the
user's files. The SELinux check still applies on top of it.

## No option

Podman does not change the labels set by the OS [P1]. The container process
sees each file with its host label.

| Host path | Fedora default type [F1] | Access from `container_t` |
|---|---|---|
| `/usr/bin`, `/usr/libexec` | `bin_t`, `*_exec_t` | Read and execute. `corecmd_exec_all_executables(svirt_sandbox_domain)` [F1 virt.te]. |
| `/usr/lib`, `/usr/lib64` | `lib_t`, `ld_so_t` | Read and map. `domain.te` grants `libs_use_ld_so`, `libs_use_shared_libs`, `libs_read_lib_files` to every domain [F1]. |
| `/usr/share` | `usr_t` | Read. `domain.te` grants `files_read_all_base_ro_files` to every domain, and `usr_t` is a base read-only type [F1]. [P4] gives `-v /usr/share:/dir` as a mount that works without relabel. |
| `/etc` | `etc_t` | Read, by the same base read-only rule [F1]. |
| `/etc/ssl`, `/etc/pki`, `/usr/share/pki/ca-trust-source` | `cert_t` | Denied. Read needs the boolean `container_read_certs`, which defaults to `false` [C1]. |
| `~/.local/bin` | `home_bin_t` | Denied. `home_bin_t` is not an executable type [F1 userdomain.te]. |
| `~/.local/share`, `~/.config`, `~/.cache` | `data_home_t`, `config_home_t`, `cache_home_t` | Denied. No rule grants a container domain access [C1, F1]. |
| Other files under `$HOME`, such as a run working tree | `user_home_t` | Denied. `virt.te` has only `dontaudit` rules for admin home files [F1]. |

A read-write bind mount without a relabel is not writable unless its files are
already `container_file_t`. The policy grants write access only to
`container_file_t` among these types [C1, F1]. The `podman run` man page gives
the same result for a host `/var/db` mount [P7].

A harness install under `$HOME` is therefore unreadable without a label
option. The run working tree under `$HOME` is neither readable nor writable.

## `:z` and `:Z`

`:z` and `:Z` relabel the source path of that one mount [P1]. Podman walks the
tree under the source and sets the label on each file [P1, G1]. `--mount` takes
the same behavior as `relabel=shared` and `relabel=private` [P3].

- `:z` sets `container_file_t:s0`. Every container can read and write the
  content [P1, G2, P6].
- `:Z` sets `container_file_t` with the MCS pair of this container. Only this
  container can use the content [P1, P6]. With `--rm`, each run gets a new MCS
  pair. A second container that mounts the same path with `:Z` relabels it to
  its own pair, and the first container loses access.
- The relabel persists on the host after the container exits.
  `restorecon -R` restores the default types.
- Podman relabels at container creation [P5]. When the top directory already
  carries the target label, go-selinux skips each file that also carries it [G1].
  The walk itself still runs once per new container [P1, G1].
- `container_file_t` carries the `user_home_type` attribute [C1]. A user login
  domain that manages home content keeps access to relabeled files.

### What podman refuses

go-selinux refuses to relabel these exact paths with the error
`SELinux relabeling of <path> is not allowed` [G1]:
`/`, `/bin`, `/boot`, `/dev`, `/etc`, `/etc/passwd`, `/etc/pki`, `/etc/shadow`,
`/home`, `/lib`, `/lib64`, `/media`, `/opt`, `/proc`, `/root`, `/run`, `/sbin`,
`/srv`, `/sys`, `/tmp`, `/usr`, `/var`, `/var/lib`, `/var/log`, `$HOME`, and the
home of `$SUDO_USER`.

The check matches the exact path only. A subdirectory such as `/usr/share` or
`/etc/ssl` passes it [G1].

Rootless podman can relabel only files the user may set extended attributes on.
A root-owned path fails with `lsetxattr(...) operation not permitted` [P4]. Podman
reports `EPERM` as "insufficient permissions, possibly due to a file owned by
another user" and does not start the container [P5]. Rootless `:z` on `/usr` or
`/etc/ssl` therefore fails. A filesystem without xattr support returns `ENOTSUP`,
and podman skips the relabel silently [P5].

Podman does not check whether another program uses the path. A relabel of a
directory that a confined host service reads breaks that service. The podman
documentation says: "Do not relabel system files and directories. Relabeling
system content might cause other confined services on the machine to fail" [P1].

## `--security-opt label=disable`

The container process runs as `spc_t` with the user's own SELinux user and role
[P6]. The policy marks `spc_t` as an unconfined domain
(`unconfined_domain_noaudit(spc_t)`) [C1].

`label=disable` removes two protections:

- Type enforcement. The process can access any host file that DAC allows and
  that is mounted into the container.
- MCS separation between containers.

`label=disable` does not change the mount namespace, the user namespace,
seccomp, capabilities, or masked paths. Those have separate options in
`--security-opt` [P2]. The container still sees only what is mounted into it.

The removed layer matters after a container escape. A `container_t` process
that escapes can touch only container types. An escaped `spc_t` process with
`keep-id` has the user's UID and no SELinux confinement. Red Hat states that
SELinux in targeted enforcing mode completely prevented the runc escape
CVE-2019-5736 [R1].

`label=disable` does not turn off `:z` and `:Z`. Podman gets a privileged mount
label from `InitLabels` and still relabels [G2, G3]. The podman test
"check relabel" asserts that `:z` with `label=disable` sets
`container_file_t:s0` [P6].

`containers.conf` setting `label=false` disables labeling for all containers [P2].

## What the documentation recommends

- Private content for one container: `:Z` [P1, P4].
- Content shared by several containers: `:z` [P1].
- System files and directories: do not relabel. Disable SELinux separation with
  `label=disable` instead [P1, P4]. The example mounts the whole home directory
  with `label=disable` [P1, P4].
- A root-owned directory under rootless podman [P4]:
  1. Mount it with `:O`, so container writes go to a discarded overlay.
  2. `chcon -R system_u:object_r:container_file_t:s0 <dir>` as root.
  3. `semanage fcontext -a -t container_file_t "<dir>(/.*)?"` and
     `restorecon -R -F <dir>`, which persists across relabels of the host.
  4. `label=disable`.
- Host certificates: no documentation recommends a relabel. The policy offers
  `setsebool -P container_read_certs on`, which applies to every container [C1].

`container_ro_file_t` is another persistent target for `semanage fcontext`.
`container_t` can read and execute it but not write it [C1].
Container storage under `~/.local/share/containers/storage` uses this type [C1].

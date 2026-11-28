# ADR 0004: Restricted egress goes through a CONNECT proxy

Status: Accepted

## Rule

Restricted egress goes through a CONNECT proxy in the `workgraph run` process
over pasta `--splice-only`. A direct connection to a pinned pair goes through a
relay in the same process. The container has no firewall and no DNS.

## Container

- pasta `--splice-only` with `-T <port>` gives the container no resolver and no
  path to another machine.
- `-T` forwards the loopback port of the container to the same loopback port of
  the host.
- In a node run with loopback ports only, a direct connection to a non-loopback
  address fails with `Network is unreachable`.
- In a node run with hosts, `/etc/hosts` of the container maps each host that has
  a pinned address to that address. A pinned pair is the pinned address of a host
  and the port of one host entry of that host.
- In a node run with hosts, podman runs the network hook, an OCI `createRuntime`
  hook. The network hook adds a local default route on `lo` in the network
  namespace of the container, so the kernel delivers every IPv4 connection of the
  container inside the container.
- The network hook opens one listener per port of the pinned pairs. The
  `workgraph run` process receives these listeners and holds them.

## Proxy

- Each spawn gets one listener on a loopback port of the host.
- On the proxy port, the proxy accepts `CONNECT` only.
- The allowlist matches the lowercase host and the port.
- The proxy resolves names on the host. It refuses an address that is loopback,
  link-local, unspecified, or multicast.
- The proxy inspects no TLS.

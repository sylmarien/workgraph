# ADR 0004: Restricted egress goes through a CONNECT proxy

Status: Accepted

## Rule

Restricted egress goes through a CONNECT proxy in the `workgraph run` process
over pasta `--splice-only`. The container has no firewall and no DNS.

## Container

- pasta `--splice-only` with `-T <port>` gives the container no route and no
  resolver.
- A direct connection from the container fails with `Network is unreachable`.
- `-T` forwards the loopback port of the container to the same loopback port of
  the host.

## Proxy

- Each spawn gets one listener on a loopback port of the host.
- The proxy accepts `CONNECT` only.
- The allowlist matches the lowercase host and the port.
- The proxy resolves names on the host. It refuses an address that is loopback,
  link-local, unspecified, or multicast.
- The proxy inspects no TLS.

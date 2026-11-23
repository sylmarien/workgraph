"""The CONNECT proxy that relays the allowed TCP connections of a node run."""

import ipaddress
import signal
import socket
import threading
from collections.abc import Callable
from contextlib import suppress

MAX_REQUEST_HEAD_BYTES = 64 * 1024
RECEIVE_CHUNK_BYTES = 64 * 1024
BAD_GATEWAY_RESPONSE = b"HTTP/1.1 502 Bad Gateway\r\n\r\n"
BAD_REQUEST_RESPONSE = b"HTTP/1.1 400 Bad Request\r\n\r\n"
FORBIDDEN_RESPONSE = b"HTTP/1.1 403 Forbidden\r\n\r\n"
METHOD_NOT_ALLOWED_RESPONSE = b"HTTP/1.1 405 Method Not Allowed\r\n\r\n"


class ConnectProxy:
    """A listener on a loopback port that answers CONNECT requests, each in its own thread."""

    def __init__(
        self,
        listener: socket.socket,
        allowed_hosts: frozenset[tuple[str, int]],
        report_denial: Callable[[str, int], None],
    ) -> None:
        self.port: int = listener.getsockname()[1]
        self._listener = listener
        self._allowed_hosts = allowed_hosts
        self._report_denial = report_denial
        self._denied_hosts: set[tuple[str, int]] = set()
        self._denied_hosts_lock = threading.Lock()
        self._relay_sockets: set[socket.socket] = set()
        self._relay_sockets_lock = threading.Lock()
        self._accept_thread = threading.Thread(
            target=self._accept_connections, name=f"connect-proxy-{self.port}", daemon=True
        )
        self._accept_thread.start()

    def close(self) -> None:
        """Close the listener, shut down every open relay socket, and return once the accept thread ends."""
        with suppress(OSError):
            self._listener.shutdown(socket.SHUT_RDWR)
        self._listener.close()
        with self._relay_sockets_lock:
            for relay_socket in self._relay_sockets:
                with suppress(OSError):
                    relay_socket.shutdown(socket.SHUT_RDWR)
        self._accept_thread.join()

    def _accept_connections(self) -> None:
        # A signal delivered to a proxy thread does not interrupt the wait of the main thread.
        # The threads that this thread starts inherit the mask.
        signal.pthread_sigmask(signal.SIG_BLOCK, signal.valid_signals())
        while True:
            try:
                client, _ = self._listener.accept()
            except OSError:
                return
            threading.Thread(target=self._handle_connection, args=(client,), daemon=True).start()

    def _handle_connection(self, client: socket.socket) -> None:
        with client:
            received = read_request_head(client)
            if received is None:
                return
            request_head, _, early_tunnel_bytes = received.partition(b"\r\n\r\n")
            request_line = request_head.split(b"\r\n", 1)[0].decode("ascii", "replace")
            request_words = request_line.split()
            if len(request_words) < 2:
                client.sendall(BAD_REQUEST_RESPONSE)
                return
            method, target = request_words[:2]
            if method != "CONNECT":
                client.sendall(METHOD_NOT_ALLOWED_RESPONSE)
                return
            host, _, port_text = target.rpartition(":")
            if not port_text.isdecimal():
                client.sendall(BAD_REQUEST_RESPONSE)
                return
            host = host.lower()
            port = int(port_text)
            if (host, port) not in self._allowed_hosts:
                self._deny(client, host, port)
                return
            try:
                resolved_addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            except socket.gaierror:
                client.sendall(BAD_GATEWAY_RESPONSE)
                return
            if any(is_refused_address(address[0]) for *_, address in resolved_addresses):
                self._deny(client, host, port)
                return
            for family, kind, protocol, _, address in resolved_addresses:
                upstream = socket.socket(family, kind, protocol)
                try:
                    upstream.connect(address)
                    break
                except OSError:
                    upstream.close()
            else:
                client.sendall(BAD_GATEWAY_RESPONSE)
                return
            with upstream:
                self._relay(client, upstream, early_tunnel_bytes)

    def _relay(
        self, client: socket.socket, upstream: socket.socket, early_tunnel_bytes: bytes
    ) -> None:
        """Register both sockets for `close()`, answer `200`, and relay bytes in both directions."""
        relay_sockets = (client, upstream)
        with self._relay_sockets_lock:
            self._relay_sockets.update(relay_sockets)
        try:
            client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            upstream.sendall(early_tunnel_bytes)
            upstream_to_client = threading.Thread(
                target=relay_bytes, args=(upstream, client), daemon=True
            )
            upstream_to_client.start()
            relay_bytes(client, upstream)
            upstream_to_client.join()
        finally:
            with self._relay_sockets_lock:
                self._relay_sockets.difference_update(relay_sockets)

    def _deny(self, client: socket.socket, host: str, port: int) -> None:
        """Report the first denial of `host` and `port`, then send `403 Forbidden` to `client`."""
        with self._denied_hosts_lock:
            first_denial = (host, port) not in self._denied_hosts
            self._denied_hosts.add((host, port))
        if first_denial:
            self._report_denial(host, port)
        client.sendall(FORBIDDEN_RESPONSE)


def is_refused_address(resolved_ip: str | int) -> bool:
    """Return whether `resolved_ip` is a loopback, link-local, unspecified, or multicast address."""
    ip = ipaddress.ip_address(resolved_ip)
    return ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast


def read_request_head(client: socket.socket) -> bytes | None:
    """Return the bytes received once they hold an empty line, or None when the client closes or exceeds the limit."""
    received = b""
    while b"\r\n\r\n" not in received:
        if len(received) >= MAX_REQUEST_HEAD_BYTES:
            return None
        chunk = client.recv(RECEIVE_CHUNK_BYTES)
        if not chunk:
            return None
        received += chunk
    return received


def relay_bytes(source: socket.socket, destination: socket.socket) -> None:
    """Copy bytes from `source` to `destination` until end of file, then shut down the write side of `destination`."""
    with suppress(OSError):
        while chunk := source.recv(RECEIVE_CHUNK_BYTES):
            destination.sendall(chunk)
    with suppress(OSError):
        destination.shutdown(socket.SHUT_WR)


def start_connect_proxy(
    allowed_hosts: frozenset[tuple[str, int]], report_denial: Callable[[str, int], None]
) -> ConnectProxy:
    """Bind a listener on an ephemeral port of 127.0.0.1 and start its accept thread."""
    listener = socket.create_server(("127.0.0.1", 0))
    return ConnectProxy(listener, allowed_hosts, report_denial)

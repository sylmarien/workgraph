"""The CONNECT proxy that relays the allowed TCP connections of a node run."""

import ipaddress
import signal
import socket
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress

_MAX_REQUEST_HEAD_BYTES = 64 * 1024
_RECEIVE_CHUNK_BYTES = 64 * 1024
_BAD_GATEWAY_RESPONSE = b"HTTP/1.1 502 Bad Gateway\r\n\r\n"
_BAD_REQUEST_RESPONSE = b"HTTP/1.1 400 Bad Request\r\n\r\n"
_CONNECTION_ESTABLISHED_RESPONSE = b"HTTP/1.1 200 Connection Established\r\n\r\n"
_FORBIDDEN_RESPONSE = b"HTTP/1.1 403 Forbidden\r\n\r\n"
_METHOD_NOT_ALLOWED_RESPONSE = b"HTTP/1.1 405 Method Not Allowed\r\n\r\n"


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
        self._denied_pairs: set[tuple[str, int]] = set()
        self._denied_pairs_lock = threading.Lock()
        self._relay_sockets: set[socket.socket] = set()
        self._relay_sockets_lock = threading.Lock()
        self._pinned_pairs: frozenset[tuple[str, int]] = frozenset()
        self._descriptor_listener: socket.socket | None = None
        self._direct_listeners_thread: threading.Thread | None = None
        self._direct_listeners: list[socket.socket] = []
        self._direct_accept_threads: list[threading.Thread] = []
        self._is_closed = False
        self._direct_path_lock = threading.Lock()
        self._accept_thread = threading.Thread(
            target=self._accept_proxy_connections, name=f"connect-proxy-{self.port}", daemon=True
        )
        self._accept_thread.start()

    def relay_direct_connections(
        self, descriptor_listener: socket.socket, pinned_pairs: frozenset[tuple[str, int]]
    ) -> None:
        """Start the thread that receives listeners on `descriptor_listener` and serves them."""
        self._pinned_pairs = pinned_pairs
        self._descriptor_listener = descriptor_listener
        self._direct_listeners_thread = threading.Thread(
            target=self._receive_direct_listeners,
            args=(descriptor_listener,),
            name=f"connect-proxy-{self.port}-direct",
            daemon=True,
        )
        self._direct_listeners_thread.start()

    def close(self) -> None:
        """Close every listener, shut down every relay socket, and join the threads of the listeners."""
        _close_listener(self._listener)
        with self._direct_path_lock:
            self._is_closed = True
            if self._descriptor_listener is not None:
                _close_listener(self._descriptor_listener)
            for direct_listener in self._direct_listeners:
                _close_listener(direct_listener)
        with self._relay_sockets_lock:
            for relay_socket in self._relay_sockets:
                with suppress(OSError):
                    relay_socket.shutdown(socket.SHUT_RDWR)
        self._accept_thread.join()
        if self._direct_listeners_thread is not None:
            self._direct_listeners_thread.join()
        for direct_accept_thread in self._direct_accept_threads:
            direct_accept_thread.join()

    def _accept_proxy_connections(self) -> None:
        _block_all_signals()
        _accept_connections(self._listener, self._handle_connection)

    def _receive_direct_listeners(self, descriptor_listener: socket.socket) -> None:
        _block_all_signals()
        try:
            connection, _ = descriptor_listener.accept()
        except OSError:
            return
        port_count = len(list_pinned_ports(self._pinned_pairs))
        with connection, self._register_relay_sockets(connection):
            # Return if `close()` ran before the registration of `connection`.
            with self._direct_path_lock:
                if self._is_closed:
                    return
            _, descriptors, _, _ = socket.recv_fds(connection, 1, port_count)
        direct_listeners = [socket.socket(fileno=descriptor) for descriptor in descriptors]
        with self._direct_path_lock:
            if self._is_closed:
                for direct_listener in direct_listeners:
                    direct_listener.close()
                return
            for direct_listener in direct_listeners:
                direct_accept_thread = threading.Thread(
                    target=_accept_connections,
                    args=(direct_listener, self._handle_direct_connection),
                    name=f"connect-proxy-{self.port}-direct-{direct_listener.getsockname()[1]}",
                    daemon=True,
                )
                direct_accept_thread.start()
                self._direct_listeners.append(direct_listener)
                self._direct_accept_threads.append(direct_accept_thread)

    def _handle_direct_connection(self, client: socket.socket) -> None:
        with client:
            destination = client.getsockname()
            if destination in self._pinned_pairs:
                with suppress(OSError), socket.create_connection(destination) as upstream:
                    self._relay(client, upstream, client_greeting=b"", early_tunnel_bytes=b"")
            else:
                self._report_first_denial(*destination)

    def _handle_connection(self, client: socket.socket) -> None:
        with client:
            received = _read_request_head(client)
            if received is None:
                return
            request_head, _, early_tunnel_bytes = received.partition(b"\r\n\r\n")
            request_line = request_head.split(b"\r\n", 1)[0].decode("ascii", "replace")
            request_words = request_line.split()
            if len(request_words) < 2:
                client.sendall(_BAD_REQUEST_RESPONSE)
                return
            method, target = request_words[:2]
            if method != "CONNECT":
                client.sendall(_METHOD_NOT_ALLOWED_RESPONSE)
                return
            host, _, port_text = target.rpartition(":")
            if not port_text.isdecimal():
                client.sendall(_BAD_REQUEST_RESPONSE)
                return
            host = host.lower()
            port = int(port_text)
            if (host, port) not in self._allowed_hosts:
                self._deny(client, host, port)
                return
            try:
                resolved_addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            except socket.gaierror:
                client.sendall(_BAD_GATEWAY_RESPONSE)
                return
            if any(_is_refused_address(address[0]) for *_, address in resolved_addresses):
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
                client.sendall(_BAD_GATEWAY_RESPONSE)
                return
            with upstream:
                self._relay(client, upstream, _CONNECTION_ESTABLISHED_RESPONSE, early_tunnel_bytes)

    def _relay(
        self,
        client: socket.socket,
        upstream: socket.socket,
        client_greeting: bytes,
        early_tunnel_bytes: bytes,
    ) -> None:
        """Register both sockets for `close()`, send the initial bytes, and relay in both directions.

        It returns without a relay when a send of the initial bytes raises `OSError`.
        """
        with self._register_relay_sockets(client, upstream):
            try:
                client.sendall(client_greeting)
                upstream.sendall(early_tunnel_bytes)
            except OSError:
                return
            upstream_to_client = threading.Thread(
                target=_relay_bytes, args=(upstream, client), daemon=True
            )
            upstream_to_client.start()
            _relay_bytes(client, upstream)
            upstream_to_client.join()

    @contextmanager
    def _register_relay_sockets(self, *relay_sockets: socket.socket) -> Iterator[None]:
        """Keep `relay_sockets` in the set that `close()` shuts down while the block runs."""
        with self._relay_sockets_lock:
            self._relay_sockets.update(relay_sockets)
        try:
            yield
        finally:
            with self._relay_sockets_lock:
                self._relay_sockets.difference_update(relay_sockets)

    def _deny(self, client: socket.socket, host: str, port: int) -> None:
        """Report the first denial of `host` and `port`, then send `403 Forbidden` to `client`."""
        self._report_first_denial(host, port)
        client.sendall(_FORBIDDEN_RESPONSE)

    def _report_first_denial(self, host: str, port: int) -> None:
        """Report the denial of `host` and `port` if no earlier call named this pair."""
        with self._denied_pairs_lock:
            first_denial = (host, port) not in self._denied_pairs
            self._denied_pairs.add((host, port))
        if first_denial:
            self._report_denial(host, port)


def _block_all_signals() -> None:
    """Block every signal in the calling thread and in the threads that it starts."""
    signal.pthread_sigmask(signal.SIG_BLOCK, signal.valid_signals())


def _close_listener(listener: socket.socket) -> None:
    """Shut down `listener`, which ends a blocked `accept`, and close it."""
    with suppress(OSError):
        listener.shutdown(socket.SHUT_RDWR)
    listener.close()


def _is_refused_address(resolved_ip: str | int) -> bool:
    """Return whether `resolved_ip` is a loopback, link-local, unspecified, or multicast address."""
    ip = ipaddress.ip_address(resolved_ip)
    return ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast


def resolve_pinned_addresses(hosts: frozenset[tuple[str, int]]) -> dict[str, str]:
    """Map each host of `hosts` to its first IPv4 address, if the lookup finds one that is not refused."""
    pinned_addresses = {}
    for host in {host for host, _ in hosts}:
        with suppress(socket.gaierror, UnicodeError):
            first_result, *_ = socket.getaddrinfo(host, None, socket.AF_INET, socket.SOCK_STREAM)
            first_address = str(first_result[-1][0])
            if not _is_refused_address(first_address):
                pinned_addresses[host] = first_address
    return pinned_addresses


def list_pinned_ports(pinned_pairs: frozenset[tuple[str, int]]) -> list[int]:
    """Return the distinct ports of `pinned_pairs` in ascending order."""
    return sorted({port for _, port in pinned_pairs})


def _read_request_head(client: socket.socket) -> bytes | None:
    """Return the bytes received once they hold an empty line, or None when the client closes or exceeds the limit."""
    received = b""
    while b"\r\n\r\n" not in received:
        if len(received) >= _MAX_REQUEST_HEAD_BYTES:
            return None
        chunk = client.recv(_RECEIVE_CHUNK_BYTES)
        if not chunk:
            return None
        received += chunk
    return received


def _accept_connections(
    listener: socket.socket, handle_connection: Callable[[socket.socket], None]
) -> None:
    """Handle each connection of `listener` in its own thread until `accept` raises `OSError`."""
    while True:
        try:
            client, _ = listener.accept()
        except OSError:
            return
        threading.Thread(target=handle_connection, args=(client,), daemon=True).start()


def _relay_bytes(source: socket.socket, destination: socket.socket) -> None:
    """Copy bytes from `source` to `destination` until end of file, then shut down the write side of `destination`."""
    with suppress(OSError):
        while chunk := source.recv(_RECEIVE_CHUNK_BYTES):
            destination.sendall(chunk)
    with suppress(OSError):
        destination.shutdown(socket.SHUT_WR)


def start_connect_proxy(
    allowed_hosts: frozenset[tuple[str, int]], report_denial: Callable[[str, int], None]
) -> ConnectProxy:
    """Bind a listener on an ephemeral port of 127.0.0.1 and start its accept thread."""
    listener = socket.create_server(("127.0.0.1", 0))
    return ConnectProxy(listener, allowed_hosts, report_denial)

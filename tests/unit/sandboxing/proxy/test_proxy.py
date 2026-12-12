"""Tests for the CONNECT proxy, called through `start_connect_proxy` and `list_pinned_ports`."""

import signal
import socket
import threading
from collections.abc import Iterator

import pytest

from workgraph.sandboxing.proxy import list_pinned_ports, start_connect_proxy

SOCKET_TIMEOUT_SECONDS = 5
UPSTREAM_HOST = "name.invalid"
PUBLIC_ADDRESS = "93.184.216.34"

ResolvedAddress = tuple[str, int] | tuple[str, int, int, int]
AddressInfo = tuple[
    socket.AddressFamily, socket.SocketKind, int, str, ResolvedAddress | tuple[int, bytes]
]


def open_tunnel(
    port: int, request_line: str, early_tunnel_bytes: bytes = b""
) -> tuple[socket.socket, str]:
    """Send a request to the proxy on `port`, and return the open connection and the status line.

    The early tunnel bytes go out with the request head. The read stops at the empty line of the
    response, so the connection still holds every tunnel byte.
    """
    client = socket.create_connection(("127.0.0.1", port), timeout=SOCKET_TIMEOUT_SECONDS)
    request_head = f"{request_line}\r\nHost: 127.0.0.1:{port}\r\n\r\n".encode()
    client.sendall(request_head + early_tunnel_bytes)
    response = b""
    while not response.endswith(b"\r\n\r\n"):
        received_byte = client.recv(1)
        if not received_byte:
            break
        response += received_byte
    return client, response.split(b"\r\n")[0].decode()


def send_connect(port: int, request_line: str) -> str:
    """Send a request to the proxy on `port`, and return the status line."""
    client, status_line = open_tunnel(port, request_line)
    client.close()
    return status_line


def replace_upstream_lookup(
    monkeypatch: pytest.MonkeyPatch, resolved_address: str, upstream_listener: socket.socket | None
) -> None:
    """Resolve `UPSTREAM_HOST` to `resolved_address`, and send its connections to `upstream_listener`.

    A connection to `resolved_address` gets `ConnectionRefusedError` when `upstream_listener` is
    None. Every other host and address goes to the standard library.
    """
    standard_getaddrinfo = socket.getaddrinfo
    standard_connect = socket.socket.connect

    def resolve_upstream_host(
        host: str | None, port: str | int | None, *args: int, **kwargs: int
    ) -> list[AddressInfo]:
        if host != UPSTREAM_HOST:
            return standard_getaddrinfo(host, port, *args, **kwargs)
        assert isinstance(port, int)
        if ":" in resolved_address:
            ipv6_address = (resolved_address, port, 0, 0)
            return [(socket.AF_INET6, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ipv6_address)]
        ipv4_address = (resolved_address, port)
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ipv4_address)]

    def connect_to_upstream_listener(
        connecting_socket: socket.socket, address: ResolvedAddress
    ) -> None:
        if address[0] != resolved_address:
            standard_connect(connecting_socket, address)
        elif upstream_listener is None:
            raise ConnectionRefusedError
        else:
            standard_connect(connecting_socket, upstream_listener.getsockname())

    monkeypatch.setattr(socket, "getaddrinfo", resolve_upstream_host)
    monkeypatch.setattr(socket.socket, "connect", connect_to_upstream_listener)


@pytest.fixture
def loopback_upstream(monkeypatch: pytest.MonkeyPatch) -> Iterator[socket.socket]:
    """Yield a loopback listener that receives the connections to `UPSTREAM_HOST`."""
    with socket.create_server(("127.0.0.1", 0)) as listener:
        replace_upstream_lookup(monkeypatch, PUBLIC_ADDRESS, listener)
        yield listener


@pytest.mark.parametrize(
    "sends_bytes_with_the_request_head",
    [False, True],
    ids=["bytes-after-the-200", "bytes-with-the-request-head"],
)
def test_a_connect_to_an_allowed_address_gets_200_and_relays_bytes_in_both_directions(
    loopback_upstream: socket.socket, sends_bytes_with_the_request_head: bool
) -> None:
    echo_server = loopback_upstream
    echo_server.settimeout(SOCKET_TIMEOUT_SECONDS)

    def echo_four_bytes_then_close() -> None:
        connection, _ = echo_server.accept()
        with connection:
            connection.settimeout(SOCKET_TIMEOUT_SECONDS)
            connection.sendall(connection.recv(4, socket.MSG_WAITALL))

    echo_thread = threading.Thread(target=echo_four_bytes_then_close, daemon=True)
    echo_thread.start()
    denials: list[tuple[str, int]] = []
    proxy = start_connect_proxy(
        frozenset({(UPSTREAM_HOST, 443)}), lambda host, port: denials.append((host, port))
    )
    try:
        tunnel, status_line = open_tunnel(
            proxy.port,
            "CONNECT name.invalid:443 HTTP/1.1",
            b"ping" if sends_bytes_with_the_request_head else b"",
        )
        with tunnel:
            assert status_line == "HTTP/1.1 200 Connection Established"
            if not sends_bytes_with_the_request_head:
                tunnel.sendall(b"ping")
            assert tunnel.recv(4, socket.MSG_WAITALL) == b"ping"
            assert tunnel.recv(4096) == b""
        assert denials == []
    finally:
        proxy.close()
        echo_thread.join()


def test_close_ends_every_tunnel_and_refuses_new_connections(
    loopback_upstream: socket.socket,
) -> None:
    echo_server = loopback_upstream
    echo_server.settimeout(SOCKET_TIMEOUT_SECONDS)
    proxy = start_connect_proxy(frozenset({(UPSTREAM_HOST, 443)}), lambda host, port: None)
    try:
        tunnel, status_line = open_tunnel(proxy.port, "CONNECT name.invalid:443 HTTP/1.1")
        # The test holds the echo connection open, so only close() can end the relay.
        echo_connection, _ = echo_server.accept()
        with tunnel, echo_connection:
            echo_connection.settimeout(SOCKET_TIMEOUT_SECONDS)
            assert status_line == "HTTP/1.1 200 Connection Established"
            tunnel.sendall(b"ping")
            echo_connection.sendall(echo_connection.recv(4, socket.MSG_WAITALL))
            assert tunnel.recv(4, socket.MSG_WAITALL) == b"ping"
            proxy.close()
            assert tunnel.recv(4096) == b""
        with pytest.raises(ConnectionRefusedError):
            socket.create_connection(("127.0.0.1", proxy.port), timeout=SOCKET_TIMEOUT_SECONDS)
    finally:
        proxy.close()


@pytest.mark.parametrize("close_moment", ["before-the-200", "after-the-200"])
def test_a_close_around_the_200_ends_the_connection_thread_without_an_exception(
    loopback_upstream: socket.socket, monkeypatch: pytest.MonkeyPatch, close_moment: str
) -> None:
    thread_exceptions: list[BaseException | None] = []
    monkeypatch.setattr(
        threading, "excepthook", lambda hook_args: thread_exceptions.append(hook_args.exc_value)
    )
    proxy = start_connect_proxy(frozenset({(UPSTREAM_HOST, 443)}), lambda host, port: None)
    connection_threads: list[threading.Thread] = []
    standard_sendall = socket.socket.sendall

    def close_proxy_around_the_200(sending_socket: socket.socket, data: bytes, *args: int) -> None:
        sends_the_200 = bytes(data).startswith(b"HTTP/1.1 200")
        if sends_the_200:
            connection_threads.append(threading.current_thread())
            if close_moment == "before-the-200":
                proxy.close()
        standard_sendall(sending_socket, data, *args)
        if sends_the_200 and close_moment == "after-the-200":
            proxy.close()

    monkeypatch.setattr(socket.socket, "sendall", close_proxy_around_the_200)
    try:
        tunnel, status_line = open_tunnel(proxy.port, "CONNECT name.invalid:443 HTTP/1.1")
        tunnel.close()
        [connection_thread] = connection_threads
        connection_thread.join(SOCKET_TIMEOUT_SECONDS)
        assert status_line == (
            "HTTP/1.1 200 Connection Established" if close_moment == "after-the-200" else ""
        )
        assert not connection_thread.is_alive()
        assert thread_exceptions == []
    finally:
        proxy.close()


@pytest.mark.parametrize(
    "resolved_address", [PUBLIC_ADDRESS, "192.168.1.10", "2606:2800:21f:cb07:6820:80da:af6b:8b2c"]
)
def test_an_allowed_public_or_private_address_that_accepts_no_connection_gets_502(
    monkeypatch: pytest.MonkeyPatch, resolved_address: str
) -> None:
    replace_upstream_lookup(monkeypatch, resolved_address, None)
    denials: list[tuple[str, int]] = []
    proxy = start_connect_proxy(
        frozenset({("name.invalid", 443)}), lambda host, port: denials.append((host, port))
    )
    try:
        status_line = send_connect(proxy.port, "CONNECT name.invalid:443 HTTP/1.1")
        assert status_line == "HTTP/1.1 502 Bad Gateway"
        assert denials == []
    finally:
        proxy.close()


def test_the_allowlist_matches_the_lowercase_host(loopback_upstream: socket.socket) -> None:
    denials: list[tuple[str, int]] = []
    proxy = start_connect_proxy(
        frozenset({("name.invalid", 443)}), lambda host, port: denials.append((host, port))
    )
    try:
        status_line = send_connect(proxy.port, "CONNECT NAME.INVALID:443 HTTP/1.1")
        assert status_line == "HTTP/1.1 200 Connection Established"
        assert denials == []
    finally:
        proxy.close()


def test_an_unresolvable_host_gets_502(monkeypatch: pytest.MonkeyPatch) -> None:
    standard_getaddrinfo = socket.getaddrinfo

    def fail_to_resolve_upstream_host(
        host: str | None, port: str | int | None, *args: int, **kwargs: int
    ) -> list[AddressInfo]:
        if host == UPSTREAM_HOST:
            raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")
        return standard_getaddrinfo(host, port, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", fail_to_resolve_upstream_host)
    denials: list[tuple[str, int]] = []
    proxy = start_connect_proxy(
        frozenset({("name.invalid", 443)}), lambda host, port: denials.append((host, port))
    )
    try:
        status_line = send_connect(proxy.port, "CONNECT name.invalid:443 HTTP/1.1")
        assert status_line == "HTTP/1.1 502 Bad Gateway"
        assert denials == []
    finally:
        proxy.close()


def test_a_target_outside_the_allowlist_gets_403_and_one_denial_per_distinct_target() -> None:
    denials: list[tuple[str, int]] = []
    proxy = start_connect_proxy(
        frozenset({("allowed.example", 443)}), lambda host, port: denials.append((host, port))
    )
    try:
        status_lines = [
            send_connect(proxy.port, f"CONNECT {target} HTTP/1.1")
            for target in ["Denied.Example:443", "denied.example:443", "denied.example:8443"]
        ]
        assert status_lines == ["HTTP/1.1 403 Forbidden"] * 3
        assert denials == [("denied.example", 443), ("denied.example", 8443)]
    finally:
        proxy.close()


def test_a_proxy_thread_blocks_the_signals_that_interrupt_a_run() -> None:
    blocked_signals: set[int] = set()

    def read_blocked_signals(host: str, port: int) -> None:
        # The proxy calls `report_denial` from the thread that handles the connection.
        blocked_signals.update(signal.pthread_sigmask(signal.SIG_BLOCK, []))

    proxy = start_connect_proxy(frozenset(), read_blocked_signals)
    try:
        assert send_connect(proxy.port, "CONNECT denied.example:443 HTTP/1.1") == (
            "HTTP/1.1 403 Forbidden"
        )
        assert {signal.SIGINT, signal.SIGTERM, signal.SIGHUP} <= blocked_signals
        assert signal.SIGINT not in signal.pthread_sigmask(signal.SIG_BLOCK, [])
    finally:
        proxy.close()


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "0.0.0.0", "169.254.1.1", "224.0.0.1"])
def test_an_allowed_host_that_resolves_to_a_refused_address_gets_403_and_one_denial(
    host: str,
) -> None:
    denials: list[tuple[str, int]] = []
    proxy = start_connect_proxy(
        frozenset({(host, 443)}), lambda denied_host, port: denials.append((denied_host, port))
    )
    try:
        status_lines = [send_connect(proxy.port, f"CONNECT {host}:443 HTTP/1.1") for _ in range(2)]
        assert status_lines == ["HTTP/1.1 403 Forbidden"] * 2
        assert denials == [(host, 443)]
    finally:
        proxy.close()


def test_a_method_other_than_connect_gets_405() -> None:
    denials: list[tuple[str, int]] = []
    proxy = start_connect_proxy(frozenset(), lambda host, port: denials.append((host, port)))
    try:
        status_line = send_connect(proxy.port, "GET http://example.com/ HTTP/1.1")
        assert status_line == "HTTP/1.1 405 Method Not Allowed"
        assert denials == []
    finally:
        proxy.close()


@pytest.mark.parametrize(
    "request_line",
    [
        "CONNECT example.com HTTP/1.1",
        "CONNECT example.com:abc HTTP/1.1",
        "CONNECT HTTP/1.1",
        "CONNECT",
    ],
)
def test_a_malformed_target_gets_400(request_line: str) -> None:
    denials: list[tuple[str, int]] = []
    proxy = start_connect_proxy(frozenset(), lambda host, port: denials.append((host, port)))
    try:
        status_line = send_connect(proxy.port, request_line)
        assert status_line == "HTTP/1.1 400 Bad Request"
        assert denials == []
    finally:
        proxy.close()


def test_a_client_that_closes_before_the_empty_line_gets_no_response() -> None:
    denials: list[tuple[str, int]] = []
    proxy = start_connect_proxy(frozenset(), lambda host, port: denials.append((host, port)))
    try:
        with socket.create_connection(
            ("127.0.0.1", proxy.port), timeout=SOCKET_TIMEOUT_SECONDS
        ) as client:
            client.sendall(b"CONNECT example.com:443 HTTP/1.1\r\n")
            client.shutdown(socket.SHUT_WR)
            assert client.recv(4096) == b""
        assert denials == []
    finally:
        proxy.close()


def test_a_client_that_sends_64_kib_without_an_empty_line_gets_no_response() -> None:
    denials: list[tuple[str, int]] = []
    proxy = start_connect_proxy(frozenset(), lambda host, port: denials.append((host, port)))
    try:
        with socket.create_connection(
            ("127.0.0.1", proxy.port), timeout=SOCKET_TIMEOUT_SECONDS
        ) as client:
            client.sendall(b"a" * 65536)
            # The kernel may reset the connection when the proxy closes with unread bytes.
            try:
                response = client.recv(4096)
            except ConnectionResetError:
                response = b""
            assert response == b""
        assert denials == []
    finally:
        proxy.close()


@pytest.mark.parametrize(
    ("pinned_pairs", "expected_ports"),
    [
        (frozenset(), []),
        (
            frozenset({("192.0.2.10", 8443), ("192.0.2.11", 587), ("192.0.2.12", 8443)}),
            [587, 8443],
        ),
    ],
    ids=["no-pairs", "three-pairs-on-two-ports"],
)
def test_list_pinned_ports_returns_the_distinct_ports_in_ascending_order(
    pinned_pairs: frozenset[tuple[str, int]], expected_ports: list[int]
) -> None:
    assert list_pinned_ports(pinned_pairs) == expected_ports

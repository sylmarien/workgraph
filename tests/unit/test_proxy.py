"""Tests for the CONNECT proxy, called through `start_connect_proxy`."""

import signal
import socket
import threading

import pytest

from workgraph.sandboxing.proxy import _is_refused_address, start_connect_proxy

SOCKET_TIMEOUT_SECONDS = 5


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


@pytest.fixture
def loopback_upstream(monkeypatch: pytest.MonkeyPatch) -> str:
    """Make the proxy accept a loopback upstream, the one address that every test host has."""
    monkeypatch.setattr("workgraph.sandboxing.proxy._is_refused_address", lambda resolved_ip: False)
    return "127.0.0.1"


@pytest.mark.parametrize(
    "resolved_ip", ["93.184.216.34", "192.168.1.10", "2606:2800:21f:cb07:6820:80da:af6b:8b2c"]
)
def test_a_public_or_private_address_is_not_refused(resolved_ip: str) -> None:
    assert _is_refused_address(resolved_ip) is False


@pytest.mark.parametrize(
    "sends_bytes_with_the_request_head",
    [False, True],
    ids=["bytes-after-the-200", "bytes-with-the-request-head"],
)
def test_a_connect_to_an_allowed_address_gets_200_and_relays_bytes_in_both_directions(
    loopback_upstream: str, sends_bytes_with_the_request_head: bool
) -> None:
    address = loopback_upstream
    echo_server = socket.create_server((address, 0))
    echo_server.settimeout(SOCKET_TIMEOUT_SECONDS)
    echo_port = echo_server.getsockname()[1]

    def echo_four_bytes_then_close() -> None:
        connection, _ = echo_server.accept()
        with connection:
            connection.settimeout(SOCKET_TIMEOUT_SECONDS)
            connection.sendall(connection.recv(4, socket.MSG_WAITALL))

    echo_thread = threading.Thread(target=echo_four_bytes_then_close, daemon=True)
    echo_thread.start()
    denials: list[tuple[str, int]] = []
    proxy = start_connect_proxy(
        frozenset({(address, echo_port)}), lambda host, port: denials.append((host, port))
    )
    try:
        tunnel, status_line = open_tunnel(
            proxy.port,
            f"CONNECT {address}:{echo_port} HTTP/1.1",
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
        echo_server.close()


def test_close_ends_the_accept_thread_and_closes_every_relay(loopback_upstream: str) -> None:
    address = loopback_upstream
    echo_server = socket.create_server((address, 0))
    echo_server.settimeout(SOCKET_TIMEOUT_SECONDS)
    echo_port = echo_server.getsockname()[1]
    proxy = start_connect_proxy(frozenset({(address, echo_port)}), lambda host, port: None)
    try:
        tunnel, status_line = open_tunnel(proxy.port, f"CONNECT {address}:{echo_port} HTTP/1.1")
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
        thread_names = [thread.name for thread in threading.enumerate()]
        assert f"connect-proxy-{proxy.port}" not in thread_names
    finally:
        proxy.close()
        echo_server.close()


def test_the_allowlist_matches_the_lowercase_host_and_an_unresolvable_host_gets_502() -> None:
    denials: list[tuple[str, int]] = []
    proxy = start_connect_proxy(
        frozenset({("name.invalid", 443)}), lambda host, port: denials.append((host, port))
    )
    try:
        status_line = send_connect(proxy.port, "CONNECT Name.INVALID:443 HTTP/1.1")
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


def test_an_allowed_address_that_accepts_no_connection_gets_502(loopback_upstream: str) -> None:
    address = loopback_upstream
    with socket.create_server((address, 0)) as closed_server:
        closed_port = closed_server.getsockname()[1]
    denials: list[tuple[str, int]] = []
    proxy = start_connect_proxy(
        frozenset({(address, closed_port)}), lambda host, port: denials.append((host, port))
    )
    try:
        status_line = send_connect(proxy.port, f"CONNECT {address}:{closed_port} HTTP/1.1")
        assert status_line == "HTTP/1.1 502 Bad Gateway"
        assert denials == []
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

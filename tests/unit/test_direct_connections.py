"""Tests for the direct connections of a node run with hosts."""

import signal
import socket
import threading
from collections.abc import Iterator
from typing import Any

import pytest

from workgraph.sandboxing.proxy import ConnectProxy, resolve_pinned_addresses, start_connect_proxy

SOCKET_TIMEOUT_SECONDS = 5


@pytest.fixture
def stand_in_listener() -> Iterator[socket.socket]:
    """Listen on a loopback port, in place of a listener that the network hook opens in the container."""
    # No timeout: it would make the descriptor that the proxy receives non-blocking.
    with socket.create_server(("127.0.0.1", 0)) as listener:
        yield listener


def send_stand_in_listener(
    descriptor_listener: socket.socket, stand_in_listener: socket.socket
) -> None:
    """Send the stand-in listener to the proxy, then close it, as the network hook does on exit."""
    with socket.socket(socket.AF_UNIX) as hook_socket, stand_in_listener:
        hook_socket.settimeout(SOCKET_TIMEOUT_SECONDS)
        hook_socket.connect(descriptor_listener.getsockname())
        socket.send_fds(hook_socket, [b"\0"], [stand_in_listener.fileno()])


def redirect_upstream_connections(
    monkeypatch: pytest.MonkeyPatch, server_address: tuple[str, int]
) -> list[tuple[str, int]]:
    """Make `socket.create_connection` connect to `server_address`, and return the requested pairs."""
    requested_pairs: list[tuple[str, int]] = []
    create_connection = socket.create_connection

    def record_and_redirect(address: tuple[str, int]) -> socket.socket:
        requested_pairs.append(address)
        return create_connection(server_address, timeout=SOCKET_TIMEOUT_SECONDS)

    monkeypatch.setattr(socket, "create_connection", record_and_redirect)
    return requested_pairs


@pytest.fixture
def redirected_upstream(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[tuple[str, int]]]:
    """Redirect `socket.create_connection` to an echo server, and return the requested pairs.

    The echo server sends `bye` when it reads end of file.
    """
    with socket.create_server(("127.0.0.1", 0)) as echo_server:
        echo_server.settimeout(SOCKET_TIMEOUT_SECONDS)

        def echo_one_connection() -> None:
            echo_connection, _ = echo_server.accept()
            with echo_connection:
                echo_connection.settimeout(SOCKET_TIMEOUT_SECONDS)
                while chunk := echo_connection.recv(4096):
                    echo_connection.sendall(chunk)
                echo_connection.sendall(b"bye")

        echo_thread = threading.Thread(target=echo_one_connection, daemon=True)
        echo_thread.start()
        yield redirect_upstream_connections(monkeypatch, echo_server.getsockname())
        echo_thread.join()


def connect_client(address: tuple[str, int]) -> socket.socket:
    """Connect to `address` without `socket.create_connection`, which a test replaces."""
    client = socket.socket()
    client.settimeout(SOCKET_TIMEOUT_SECONDS)
    client.connect(address)
    return client


def wait_for_handled_connections(earlier_threads: set[threading.Thread]) -> None:
    """Wait until the proxy handled every connection, so that every report of a denial is done."""
    for thread in set(threading.enumerate()) - earlier_threads:
        thread.join()


def signal_when_close_waits_for_the_caller(monkeypatch: pytest.MonkeyPatch) -> threading.Event:
    """Return an event that is set when `close()` starts to wait for the end of the calling proxy code.

    `close()` waits with a join of the thread of the caller, after it shut down every listener
    and relay socket.
    """
    thread_of_the_caller = threading.current_thread()
    close_waits = threading.Event()
    join_thread = threading.Thread.join

    def signal_then_join(thread: threading.Thread, timeout: float | None = None) -> None:
        if thread is thread_of_the_caller:
            close_waits.set()
        join_thread(thread, timeout)

    monkeypatch.setattr(threading.Thread, "join", signal_then_join)
    return close_waits


def close_proxy_within_timeout(proxy: ConnectProxy) -> None:
    """Run `close()` in another thread, so that a `close()` that does not return fails the test."""
    close_thread = threading.Thread(target=proxy.close, daemon=True)
    close_thread.start()
    close_thread.join(SOCKET_TIMEOUT_SECONDS)
    assert not close_thread.is_alive()


class AcceptPausingListener(socket.socket):
    """A listener whose `accept` returns the connection only after `close()` waits for its caller."""

    def __init__(self, fileno: int, monkeypatch: pytest.MonkeyPatch) -> None:
        super().__init__(fileno=fileno)
        self.connection_accepted = threading.Event()
        self.monkeypatch = monkeypatch

    def accept(self) -> tuple[socket.socket, Any]:
        accepted = super().accept()
        close_waits = signal_when_close_waits_for_the_caller(self.monkeypatch)
        self.connection_accepted.set()
        close_waits.wait(SOCKET_TIMEOUT_SECONDS)
        return accepted


def build_lookup_result(*addresses: str) -> list[tuple[Any, ...]]:
    """Return what `socket.getaddrinfo` returns for an IPv4 TCP lookup that finds `addresses`."""
    return [
        (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (address, 0))
        for address in addresses
    ]


def test_resolve_pinned_addresses_maps_a_host_to_its_first_ipv4_address_and_resolves_a_host_of_two_host_entries_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded_lookups: list[tuple[str, int | None, int, int]] = []

    def record_lookup(
        host: str, port: int | None, family: int = 0, type: int = 0, proto: int = 0, flags: int = 0
    ) -> list[tuple[Any, ...]]:
        recorded_lookups.append((host, port, family, type))
        return build_lookup_result("192.0.2.10", "192.0.2.11")

    monkeypatch.setattr(socket, "getaddrinfo", record_lookup)

    pinned_addresses = resolve_pinned_addresses(
        frozenset({("alpha.example", 443), ("alpha.example", 587)})
    )

    assert pinned_addresses == {"alpha.example": "192.0.2.10"}
    assert recorded_lookups == [("alpha.example", None, socket.AF_INET, socket.SOCK_STREAM)]


@pytest.mark.parametrize("lookup_error", [socket.gaierror, UnicodeError])
def test_resolve_pinned_addresses_leaves_out_a_host_whose_lookup_fails(
    monkeypatch: pytest.MonkeyPatch, lookup_error: type[Exception]
) -> None:
    recorded_lookups: list[tuple[str, int | None, int, int]] = []

    # The first lookup fails, so another lookup follows the failure in any order of the hosts.
    def fail_first_lookup(
        host: str, port: int | None, family: int = 0, type: int = 0, proto: int = 0, flags: int = 0
    ) -> list[tuple[Any, ...]]:
        recorded_lookups.append((host, port, family, type))
        if len(recorded_lookups) == 1:
            raise lookup_error
        return build_lookup_result("192.0.2.10")

    monkeypatch.setattr(socket, "getaddrinfo", fail_first_lookup)

    pinned_addresses = resolve_pinned_addresses(
        frozenset({("alpha.example", 443), ("beta.example", 443)})
    )

    assert sorted(recorded_lookups) == [
        (host, None, socket.AF_INET, socket.SOCK_STREAM)
        for host in ("alpha.example", "beta.example")
    ]
    resolved_host = recorded_lookups[1][0]
    assert pinned_addresses == {resolved_host: "192.0.2.10"}


@pytest.mark.parametrize("refused_address", ["127.0.0.1", "0.0.0.0", "169.254.1.1", "224.0.0.1"])
def test_resolve_pinned_addresses_leaves_out_a_host_whose_first_address_is_refused(
    monkeypatch: pytest.MonkeyPatch, refused_address: str
) -> None:
    recorded_lookups: list[tuple[str, int | None, int, int]] = []

    # The first lookup finds the refused address, so another lookup follows it in any order of the hosts.
    def find_refused_address_first(
        host: str, port: int | None, family: int = 0, type: int = 0, proto: int = 0, flags: int = 0
    ) -> list[tuple[Any, ...]]:
        recorded_lookups.append((host, port, family, type))
        if len(recorded_lookups) == 1:
            return build_lookup_result(refused_address, "192.0.2.10")
        return build_lookup_result("192.0.2.10")

    monkeypatch.setattr(socket, "getaddrinfo", find_refused_address_first)

    pinned_addresses = resolve_pinned_addresses(
        frozenset({("alpha.example", 443), ("beta.example", 443)})
    )

    assert sorted(recorded_lookups) == [
        (host, None, socket.AF_INET, socket.SOCK_STREAM)
        for host in ("alpha.example", "beta.example")
    ]
    accepted_host = recorded_lookups[1][0]
    assert pinned_addresses == {accepted_host: "192.0.2.10"}


def test_a_direct_connection_to_a_pinned_pair_relays_bytes_in_both_directions(
    redirected_upstream: list[tuple[str, int]],
    descriptor_listener: socket.socket,
    stand_in_listener: socket.socket,
) -> None:
    # In one network namespace, the pinned pair is the stand-in listener itself.
    pinned_pair = stand_in_listener.getsockname()
    denials: list[tuple[str, int]] = []
    earlier_threads = set(threading.enumerate())
    proxy = start_connect_proxy(frozenset(), lambda host, port: denials.append((host, port)))
    try:
        proxy.relay_direct_connections(descriptor_listener, frozenset({pinned_pair}))
        send_stand_in_listener(descriptor_listener, stand_in_listener)
        with connect_client(pinned_pair) as client, client.makefile("rb") as client_stream:
            client.sendall(b"ping")
            # The first bytes are the echo, so the proxy sends no HTTP line.
            assert client_stream.read(4) == b"ping"
            client.sendall(b"pong")
            client.shutdown(socket.SHUT_WR)
            # `bye` shows that the end of file of the client reached the upstream.
            assert client_stream.read() == b"pongbye"
    finally:
        proxy.close()
    wait_for_handled_connections(earlier_threads)
    assert redirected_upstream == [pinned_pair]
    assert denials == []


def test_a_direct_connection_to_a_pinned_pair_that_refuses_is_closed_without_a_denial(
    monkeypatch: pytest.MonkeyPatch,
    descriptor_listener: socket.socket,
    stand_in_listener: socket.socket,
) -> None:
    # In one network namespace, the pinned pair is the stand-in listener itself.
    pinned_pair = stand_in_listener.getsockname()
    denials: list[tuple[str, int]] = []
    with socket.socket() as refusing_server:
        # A bound socket that does not listen keeps its port and refuses every connection.
        refusing_server.bind(("127.0.0.1", 0))
        requested_pairs = redirect_upstream_connections(monkeypatch, refusing_server.getsockname())
        earlier_threads = set(threading.enumerate())
        proxy = start_connect_proxy(frozenset(), lambda host, port: denials.append((host, port)))
        try:
            proxy.relay_direct_connections(descriptor_listener, frozenset({pinned_pair}))
            send_stand_in_listener(descriptor_listener, stand_in_listener)
            with connect_client(pinned_pair) as client:
                assert client.recv(4096) == b""
        finally:
            proxy.close()
        wait_for_handled_connections(earlier_threads)
    assert requested_pairs == [pinned_pair]
    assert denials == []


def test_direct_connections_to_an_unpinned_pair_are_closed_with_one_denial(
    monkeypatch: pytest.MonkeyPatch,
    descriptor_listener: socket.socket,
    stand_in_listener: socket.socket,
) -> None:
    listener_address = stand_in_listener.getsockname()
    listener_port = listener_address[1]
    denials: list[tuple[str, int]] = []
    with socket.socket() as refusing_server:
        # A bound socket that does not listen keeps its port and refuses every connection.
        refusing_server.bind(("127.0.0.1", 0))
        requested_pairs = redirect_upstream_connections(monkeypatch, refusing_server.getsockname())
        earlier_threads = set(threading.enumerate())
        proxy = start_connect_proxy(frozenset(), lambda host, port: denials.append((host, port)))
        try:
            # The pinned pair has the port of the listener and another address.
            proxy.relay_direct_connections(
                descriptor_listener, frozenset({("192.0.2.10", listener_port)})
            )
            send_stand_in_listener(descriptor_listener, stand_in_listener)
            for _ in range(2):
                with connect_client(listener_address) as client:
                    assert client.recv(4096) == b""
        finally:
            proxy.close()
        wait_for_handled_connections(earlier_threads)
    assert requested_pairs == []
    assert denials == [("127.0.0.1", listener_port)]


def test_the_direct_path_and_the_connect_path_report_a_denied_pair_once(
    descriptor_listener: socket.socket,
    stand_in_listener: socket.socket,
) -> None:
    listener_address = stand_in_listener.getsockname()
    listener_port = listener_address[1]
    denials: list[tuple[str, int]] = []
    denial_reported = threading.Event()

    def record_denial(host: str, port: int) -> None:
        denials.append((host, port))
        denial_reported.set()

    earlier_threads = set(threading.enumerate())
    proxy = start_connect_proxy(frozenset(), record_denial)
    try:
        # The pinned pair has the port of the listener and another address.
        proxy.relay_direct_connections(
            descriptor_listener, frozenset({("192.0.2.10", listener_port)})
        )
        send_stand_in_listener(descriptor_listener, stand_in_listener)
        with connect_client(listener_address) as direct_client:
            assert direct_client.recv(4096) == b""
        # The end of file of the direct client does not show that the proxy reported the denial.
        assert denial_reported.wait(SOCKET_TIMEOUT_SECONDS)
        with (
            connect_client(("127.0.0.1", proxy.port)) as connect_path_client,
            connect_path_client.makefile("rb") as response_stream,
        ):
            request_head = f"CONNECT 127.0.0.1:{listener_port} HTTP/1.1\r\n\r\n"
            connect_path_client.sendall(request_head.encode())
            assert response_stream.read() == b"HTTP/1.1 403 Forbidden\r\n\r\n"
    finally:
        proxy.close()
    wait_for_handled_connections(earlier_threads)
    assert denials == [("127.0.0.1", listener_port)]


def test_a_direct_path_thread_blocks_the_signals_that_interrupt_a_run(
    descriptor_listener: socket.socket,
    stand_in_listener: socket.socket,
) -> None:
    listener_address = stand_in_listener.getsockname()
    listener_port = listener_address[1]
    blocked_signals: set[int] = set()
    denial_reported = threading.Event()

    def read_blocked_signals(host: str, port: int) -> None:
        # The proxy calls `report_denial` from the thread that handles the connection.
        blocked_signals.update(signal.pthread_sigmask(signal.SIG_BLOCK, []))
        denial_reported.set()

    caller_blocked_signals = signal.pthread_sigmask(signal.SIG_BLOCK, [])
    proxy = start_connect_proxy(frozenset(), read_blocked_signals)
    try:
        # The pinned pair has the port of the listener and another address.
        proxy.relay_direct_connections(
            descriptor_listener, frozenset({("192.0.2.10", listener_port)})
        )
        send_stand_in_listener(descriptor_listener, stand_in_listener)
        with connect_client(listener_address) as client:
            assert client.recv(4096) == b""
        # The end of file of the client does not show that the proxy reported the denial.
        assert denial_reported.wait(SOCKET_TIMEOUT_SECONDS)
        assert {signal.SIGINT, signal.SIGTERM, signal.SIGHUP} <= blocked_signals
        assert signal.SIGINT not in caller_blocked_signals
        assert signal.pthread_sigmask(signal.SIG_BLOCK, []) == caller_blocked_signals
    finally:
        proxy.close()


def test_close_ends_the_direct_path_after_the_network_hook_sent_its_listeners(
    monkeypatch: pytest.MonkeyPatch,
    descriptor_listener: socket.socket,
    stand_in_listener: socket.socket,
) -> None:
    # In one network namespace, the pinned pair is the stand-in listener itself.
    pinned_pair = stand_in_listener.getsockname()
    denials: list[tuple[str, int]] = []
    with socket.create_server(("127.0.0.1", 0)) as upstream_server:
        upstream_server.settimeout(SOCKET_TIMEOUT_SECONDS)
        redirect_upstream_connections(monkeypatch, upstream_server.getsockname())
        proxy = start_connect_proxy(frozenset(), lambda host, port: denials.append((host, port)))
        try:
            proxy.relay_direct_connections(descriptor_listener, frozenset({pinned_pair}))
            send_stand_in_listener(descriptor_listener, stand_in_listener)
            with connect_client(pinned_pair) as client, client.makefile("rb") as client_stream:
                # The test holds the upstream connection open, so only `close()` can end the relay.
                upstream_connection, _ = upstream_server.accept()
                with upstream_connection, upstream_connection.makefile("rb") as upstream_stream:
                    upstream_connection.settimeout(SOCKET_TIMEOUT_SECONDS)
                    client.sendall(b"ping")
                    assert upstream_stream.read(4) == b"ping"
                    upstream_connection.sendall(b"pong")
                    assert client_stream.read(4) == b"pong"

                    proxy.close()

                    assert client_stream.read() == b""
                    assert upstream_stream.read() == b""
            with socket.socket() as late_client:
                late_client.settimeout(SOCKET_TIMEOUT_SECONDS)
                with pytest.raises(ConnectionRefusedError):
                    late_client.connect(pinned_pair)
            assert descriptor_listener.fileno() == -1
            assert denials == []
        finally:
            # After a passing body, this is the second call of `close()`.
            proxy.close()


def test_close_ends_the_direct_path_when_the_network_hook_never_connected(
    descriptor_listener: socket.socket,
) -> None:
    # A closed socket has no name, so the test reads the path before `close()`.
    descriptor_socket_path = descriptor_listener.getsockname()
    proxy = start_connect_proxy(frozenset(), lambda host, port: None)
    proxy.relay_direct_connections(descriptor_listener, frozenset({("192.0.2.10", 443)}))

    proxy.close()

    assert descriptor_listener.fileno() == -1
    # The path exists until the fixture removes its directory, so the listener causes the refusal.
    with socket.socket(socket.AF_UNIX) as late_hook_socket:
        late_hook_socket.settimeout(SOCKET_TIMEOUT_SECONDS)
        with pytest.raises(ConnectionRefusedError):
            late_hook_socket.connect(descriptor_socket_path)


def test_close_before_the_proxy_accepts_on_the_received_listeners_closes_them(
    monkeypatch: pytest.MonkeyPatch,
    descriptor_listener: socket.socket,
    stand_in_listener: socket.socket,
) -> None:
    stand_in_address = stand_in_listener.getsockname()
    proxy = start_connect_proxy(frozenset(), lambda host, port: None)
    listeners_received = threading.Event()
    receive_descriptors = socket.recv_fds

    def receive_then_wait_for_close(
        connection: socket.socket, buffer_size: int, descriptor_count: int
    ) -> tuple[bytes, list[int], int, Any]:
        received = receive_descriptors(connection, buffer_size, descriptor_count)
        close_waits = signal_when_close_waits_for_the_caller(monkeypatch)
        listeners_received.set()
        close_waits.wait(SOCKET_TIMEOUT_SECONDS)
        return received

    monkeypatch.setattr(socket, "recv_fds", receive_then_wait_for_close)
    proxy.relay_direct_connections(descriptor_listener, frozenset({stand_in_address}))
    send_stand_in_listener(descriptor_listener, stand_in_listener)
    assert listeners_received.wait(SOCKET_TIMEOUT_SECONDS)

    close_proxy_within_timeout(proxy)

    # The test closed its own descriptor, so only the proxy can keep the port open.
    with socket.socket() as late_client:
        late_client.settimeout(SOCKET_TIMEOUT_SECONDS)
        with pytest.raises(ConnectionRefusedError):
            late_client.connect(stand_in_address)
    assert descriptor_listener.fileno() == -1


def test_close_before_the_proxy_reads_the_connection_of_the_network_hook_ends_the_direct_path(
    monkeypatch: pytest.MonkeyPatch,
    descriptor_listener: socket.socket,
) -> None:
    # A closed socket has no name, so the test reads the path before `close()`.
    descriptor_socket_path = descriptor_listener.getsockname()
    proxy = start_connect_proxy(frozenset(), lambda host, port: None)
    # The proxy gets the accepted connection after `close()` shut down every relay socket.
    with (
        AcceptPausingListener(descriptor_listener.detach(), monkeypatch) as pausing_listener,
        socket.socket(socket.AF_UNIX) as silent_hook_socket,
    ):
        proxy.relay_direct_connections(pausing_listener, frozenset({("192.0.2.10", 443)}))
        silent_hook_socket.settimeout(SOCKET_TIMEOUT_SECONDS)
        silent_hook_socket.connect(descriptor_socket_path)
        assert pausing_listener.connection_accepted.wait(SOCKET_TIMEOUT_SECONDS)

        close_proxy_within_timeout(proxy)

        assert silent_hook_socket.recv(1) == b""
        assert pausing_listener.fileno() == -1


def test_close_ends_the_wait_for_the_listeners_of_a_network_hook_that_sends_nothing(
    monkeypatch: pytest.MonkeyPatch,
    descriptor_listener: socket.socket,
) -> None:
    # A closed socket has no name, so the test reads the path before `close()`.
    descriptor_socket_path = descriptor_listener.getsockname()
    receive_started = threading.Event()
    receive_descriptors = socket.recv_fds

    def signal_then_receive(
        connection: socket.socket, buffer_size: int, descriptor_count: int
    ) -> tuple[bytes, list[int], int, Any]:
        receive_started.set()
        return receive_descriptors(connection, buffer_size, descriptor_count)

    monkeypatch.setattr(socket, "recv_fds", signal_then_receive)
    proxy = start_connect_proxy(frozenset(), lambda host, port: None)
    proxy.relay_direct_connections(descriptor_listener, frozenset({("192.0.2.10", 443)}))
    with socket.socket(socket.AF_UNIX) as silent_hook_socket:
        silent_hook_socket.settimeout(SOCKET_TIMEOUT_SECONDS)
        silent_hook_socket.connect(descriptor_socket_path)
        assert receive_started.wait(SOCKET_TIMEOUT_SECONDS)

        close_proxy_within_timeout(proxy)

        assert silent_hook_socket.recv(1) == b""
    assert descriptor_listener.fileno() == -1

"""Tests for the network hook of a node run with hosts."""

import io
import json
import os
import runpy
import socket
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest

from workgraph import sandboxing

NETWORK_HOOK_PATH = Path(sandboxing.__file__).with_name("network_hook.py")


def write_fake_ip(directory: Path, shell_command: str) -> Path:
    """Write a fake `ip` that runs the shell command, and return its path."""
    fake_ip_path = directory / "ip"
    fake_ip_path.write_text(f"#!/bin/sh\n{shell_command}\n")
    fake_ip_path.chmod(0o755)
    return fake_ip_path


def find_free_ports(port_count: int) -> list[int]:
    """Return distinct free TCP ports in ascending order."""
    # The sockets stay open until every port is read, so no two ports are equal.
    port_holders = [socket.create_server(("0.0.0.0", 0)) for _ in range(port_count)]
    free_ports = sorted(port_holder.getsockname()[1] for port_holder in port_holders)
    for port_holder in port_holders:
        port_holder.close()
    return free_ports


def run_network_hook(
    monkeypatch: pytest.MonkeyPatch,
    descriptor_socket_path: str,
    ip_path: Path,
    ports: Sequence[int] = (),
    record_setns: Callable[[int, int], None] = lambda descriptor, namespace_type: None,
) -> None:
    """Run the network hook in the test process, which stands in for the container process."""
    # The real `os.setns` would move the test process to another network namespace.
    monkeypatch.setattr(os, "setns", record_setns)
    port_arguments = [str(port) for port in ports]
    monkeypatch.setattr(
        sys,
        "argv",
        [str(NETWORK_HOOK_PATH), descriptor_socket_path, str(ip_path), *port_arguments],
    )
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"pid": os.getpid()})))
    # Coverage traces the script only under a module name of the workgraph package.
    runpy.run_path(str(NETWORK_HOOK_PATH), run_name="workgraph.sandboxing.network_hook")


@pytest.mark.parametrize("port_count", [0, 2], ids=["no-port", "two-ports"])
def test_the_network_hook_enters_the_network_namespace_adds_the_route_and_sends_one_listener_per_port(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    descriptor_listener: socket.socket,
    port_count: int,
) -> None:
    ip_log_path = tmp_path / "ip-calls.txt"
    fake_ip_path = write_fake_ip(tmp_path, f"printf '%s\\n' \"$*\" >> {ip_log_path}")
    ports = find_free_ports(port_count)
    entered_namespaces: list[tuple[str, int, bool]] = []

    def record_setns(descriptor: int, namespace_type: int) -> None:
        # The recorder reads the link now, because the network hook may close the descriptor.
        namespace_link = os.readlink(f"/proc/self/fd/{descriptor}")
        entered_namespaces.append((namespace_link, namespace_type, ip_log_path.exists()))

    run_network_hook(
        monkeypatch, descriptor_listener.getsockname(), fake_ip_path, ports, record_setns
    )

    # `False`: no `ip` ran before the network hook entered the namespace.
    own_namespace_link = os.readlink(f"/proc/{os.getpid()}/ns/net")
    assert entered_namespaces == [(own_namespace_link, os.CLONE_NEWNET, False)]
    assert ip_log_path.read_text().splitlines() == [
        "link set lo up",
        "route add local default dev lo",
    ]
    descriptor_listener.settimeout(5)
    connection, _ = descriptor_listener.accept()
    with connection:
        connection.settimeout(5)
        # Room for more bytes and descriptors than expected, so an extra one shows up.
        message, descriptors, _, _ = socket.recv_fds(connection, 16, port_count + 1)
    received_listeners = []
    for descriptor in descriptors:
        with socket.socket(fileno=descriptor) as received_socket:
            is_listening = received_socket.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN)
            received_listeners.append((received_socket.getsockname(), is_listening))
    assert message == b"\0"
    assert received_listeners == [(("0.0.0.0", port), 1) for port in ports]


def test_the_network_hook_raises_when_ip_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, descriptor_listener: socket.socket
) -> None:
    fake_ip_path = write_fake_ip(tmp_path, "exit 1")

    with pytest.raises(subprocess.CalledProcessError) as error:
        run_network_hook(monkeypatch, descriptor_listener.getsockname(), fake_ip_path)

    assert error.value.returncode == 1
    assert error.value.cmd == [str(fake_ip_path), "link", "set", "lo", "up"]
    # No connection waits on the Unix socket, so the network hook sent no listener.
    descriptor_listener.setblocking(False)
    with pytest.raises(BlockingIOError):
        descriptor_listener.accept()

"""Network hook, run as `network_hook.py <socket path> <ip path> [<port>…]` with the container state on stdin.

It adds the local default route in the network namespace of the container, opens one listener per
port, and sends the listener descriptors to the Unix socket.
"""

import json
import os
import socket
import subprocess
import sys

descriptor_socket_path, ip_path, *port_arguments = sys.argv[1:]
container_pid = json.load(sys.stdin)["pid"]
with open(f"/proc/{container_pid}/ns/net", "rb") as network_namespace:
    os.setns(network_namespace.fileno(), os.CLONE_NEWNET)
subprocess.run([ip_path, "link", "set", "lo", "up"], check=True)
subprocess.run([ip_path, "route", "add", "local", "default", "dev", "lo"], check=True)
listeners = [socket.create_server(("0.0.0.0", int(port))) for port in port_arguments]
with socket.socket(socket.AF_UNIX) as descriptor_connection:
    descriptor_connection.connect(descriptor_socket_path)
    socket.send_fds(descriptor_connection, [b"\0"], [listener.fileno() for listener in listeners])
for listener in listeners:
    listener.close()

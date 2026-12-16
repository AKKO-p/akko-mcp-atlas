"""On POSIX the health port is taken with SO_REUSEADDR, so that a restart does not wait for
the sockets of the last process to leave TIME_WAIT; elsewhere it would share a port in use."""

import socket

from akko_mcp_atlas import shutdown


def test_on_posix_the_port_is_taken_with_reuseaddr(monkeypatch):
    monkeypatch.setattr(shutdown.os, "name", "posix")
    taken = shutdown.reserve_port(0)
    try:
        assert taken.getsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR) != 0
    finally:
        taken.close()

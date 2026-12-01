"""Dual-stack IPv6+IPv4 Uvicorn launcher for Fly.io 6PN private networking (`*.internal`) + external HTTP."""

from __future__ import annotations

import os
import socket

import uvicorn


def _bind_dual_stack_socket(port: int) -> socket.socket:
    """Bind `[::]:port` with `IPV6_V6ONLY=0` so both IPv4 and Fly 6PN IPv6 (`*.internal`) connect."""
    try:
        sock = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        sock.bind(("::", port))
        sock.listen(2048)
        return sock
    except OSError:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("0.0.0.0", port))
        sock.listen(2048)
        return sock


def main() -> None:
    port = int(os.environ.get("PORT", "8080"))
    log_level = os.environ.get("LOG_LEVEL", "info").strip().lower() or "info"
    sock = _bind_dual_stack_socket(port)
    config = uvicorn.Config(
        "hearthguard_backend.app:create_app",
        factory=True,
        host="::" if sock.family == socket.AF_INET6 else "0.0.0.0",
        port=port,
        log_level=log_level,
    )
    server = uvicorn.Server(config)
    try:
        server.run(sockets=[sock])
    finally:
        sock.close()


if __name__ == "__main__":
    main()

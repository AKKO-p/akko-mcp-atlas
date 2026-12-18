"""A relay between the servers and an Atlas outside the compose network: a sidecar of theirs.

The servers refuse a password over plain http to another host, and accept it to a loopback
address, which never leaves the host. They run in this relay's network namespace, as a sidecar
would in a pod, and reach Atlas at http://localhost:<port>; the relay forwards each connection
to ATLAS_TARGET (host:port), byte for byte.

Each port of RELAY_PORTS (``port`` or ``port:delay``, comma-separated) is a door of its own: its
requests wait ``delay`` seconds before they leave, so that calls last long enough to overlap
(the limits' checks), and they are logged apart. One line per request, on stdout:

    relay t=1765000000.123 port=21001 GET /api/atlas/v2/search/basic x-request-id=<id>

the method and the path, never the query (it holds what the caller searched), and never a
header but X-Request-Id: the Authorization header holds the server's account.

    python relay.py
"""

from __future__ import annotations

import asyncio
import os
import re
import sys
import time

HEADER_END = b"\r\n\r\n"
REQUEST_ID = re.compile(rb"^x-request-id:[ \t]*(\S*)", re.IGNORECASE | re.MULTILINE)
LENGTH = re.compile(rb"^content-length:[ \t]*(\d+)", re.IGNORECASE | re.MULTILINE)


def log(line: str) -> None:
    print(line, flush=True)


async def pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
    except (ConnectionError, asyncio.IncompleteReadError):
        pass
    finally:
        writer.close()


async def requests(
    port: int, delay: float, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
) -> None:
    """Forward the client's requests one by one, each after ``delay``, logging each."""
    buffer = b""
    try:
        while True:
            while HEADER_END not in buffer:
                data = await reader.read(65536)
                if not data:
                    return
                buffer += data
            head, _, buffer = buffer.partition(HEADER_END)
            method, path = (head.split(b"\r\n", 1)[0].split(b" ") + [b"", b""])[:2]
            rid = REQUEST_ID.search(head)
            log(
                f"relay t={time.time():.3f} port={port} {method.decode(errors='replace')} "
                f"{path.split(b'?', 1)[0].decode(errors='replace')} "
                f"x-request-id={rid.group(1).decode(errors='replace') if rid else '-'}"
            )
            length = LENGTH.search(head)
            size = int(length.group(1)) if length else 0
            while len(buffer) < size:
                data = await reader.read(65536)
                if not data:
                    return
                buffer += data
            body, buffer = buffer[:size], buffer[size:]
            if delay:
                await asyncio.sleep(delay)
            writer.write(head + HEADER_END + body)
            await writer.drain()
    except (ConnectionError, asyncio.IncompleteReadError):
        pass
    finally:
        writer.close()


def door(host: str, target_port: int, port: int, delay: float):
    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            up_reader, up_writer = await asyncio.open_connection(host, target_port)
        except OSError as exc:
            log(f"relay port={port} upstream unreachable: {type(exc).__name__}")
            writer.close()
            return
        await asyncio.gather(requests(port, delay, reader, up_writer), pipe(up_reader, writer))

    return serve


async def main() -> None:
    host, _, target_port = os.environ["ATLAS_TARGET"].rpartition(":")
    servers = []
    for item in os.environ.get("RELAY_PORTS", "21000").split(","):
        port, _, delay = item.strip().partition(":")
        server = await asyncio.start_server(
            door(host, int(target_port), int(port), float(delay or 0)), "127.0.0.1", int(port)
        )
        servers.append(server)
        log(f"relay port={port} delay={float(delay or 0)} listening")
    await asyncio.gather(*(s.serve_forever() for s in servers))


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        sys.exit(0)

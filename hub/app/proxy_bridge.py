"""Minimal local-only TCP bridge for WSL2 mirrored networking.

When `proxy-manager` runs on Windows listening only on `127.0.0.1:8090` / `127.0.0.1:1080`, Docker bridge containers
cannot connect to Windows loopback directly even with `hostAddressLoopback=true`. Running this tiny forwarder with
`network_mode: host` binds strictly to the internal `docker0` interface (never LAN/0.0.0.0) and forwards container
traffic to `127.0.0.1`.
"""

from __future__ import annotations

import asyncio
import fcntl
import logging
import os
import signal
import socket
import struct
from contextlib import suppress

log = logging.getLogger("proxy_bridge")

DEFAULT_FORWARDS = "18090=127.0.0.1:8090,11080=127.0.0.1:1080"
CHUNK_SIZE = 65536


def _iface_ipv4(iface: str) -> str | None:
    """Resolve IPv4 address of a Linux network interface (e.g. `docker0`) via SIOCGIFADDR."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        res = fcntl.ioctl(sock.fileno(), 0x8915, struct.pack("256s", iface[:15].encode("ascii")))
        return socket.inet_ntoa(res[20:24])
    except OSError:
        return None
    finally:
        sock.close()


def _parse_forwards(spec: str) -> list[tuple[int, str, int]]:
    out: list[tuple[int, str, int]] = []
    for raw in spec.split(","):
        item = raw.strip()
        if not item:
            continue
        listen_s, _, target = item.partition("=")
        host, _, port_s = target.rpartition(":")
        out.append((int(listen_s.strip()), host.strip(), int(port_s.strip())))
    return out


async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while data := await reader.read(CHUNK_SIZE):
            writer.write(data)
            await writer.drain()
    except (OSError, ConnectionError) as e:
        log.debug("proxy_bridge: pipe closed: %r", e)
    finally:
        with suppress(OSError):
            if writer.can_write_eof():
                writer.write_eof()


def _nodelay(writer: asyncio.StreamWriter) -> None:
    sock = writer.get_extra_info("socket")
    if sock is not None:
        with suppress(OSError):
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)


async def _handle(client_r: asyncio.StreamReader, client_w: asyncio.StreamWriter, target_host: str, target_port: int) -> None:
    _nodelay(client_w)
    upstream_w: asyncio.StreamWriter | None = None
    try:
        upstream_r, upstream_w = await asyncio.wait_for(asyncio.open_connection(target_host, target_port), timeout=10.0)
        _nodelay(upstream_w)
        t1 = asyncio.create_task(_pipe(client_r, upstream_w))
        t2 = asyncio.create_task(_pipe(upstream_r, client_w))
        await asyncio.gather(t1, t2, return_exceptions=True)
    except (OSError, TimeoutError) as e:
        log.debug("proxy_bridge: upstream %s:%d failed: %r", target_host, target_port, e)
    finally:
        for w in (client_w, upstream_w):
            if w is not None:
                w.close()
                with suppress(OSError):
                    await w.wait_closed()


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    bind_host = os.environ.get("PROXY_BRIDGE_BIND_HOST", "").strip() or _iface_ipv4("docker0") or "172.17.0.1"
    forwards = _parse_forwards(os.environ.get("PROXY_BRIDGE_FORWARDS", DEFAULT_FORWARDS))
    if not forwards:
        raise RuntimeError("PROXY_BRIDGE_FORWARDS is empty")

    servers: list[asyncio.Server] = []
    for listen_port, target_host, target_port in forwards:
        srv = await asyncio.start_server(
            lambda r, w, h=target_host, p=target_port: _handle(r, w, h, p),
            host=bind_host,
            port=listen_port,
            reuse_address=True,
        )
        servers.append(srv)
        log.info("forwarding %s:%d -> %s:%d", bind_host, listen_port, target_host, target_port)

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop.set)

    await stop.wait()
    for srv in servers:
        srv.close()
        await srv.wait_closed()


if __name__ == "__main__":
    asyncio.run(main())

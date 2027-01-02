"""YouTube's media servers (googlevideo): which of a format's mirrors answer, and waiting out the ad
before a format is available."""

from __future__ import annotations

import logging
import socket
import ssl
import threading
import time
from urllib.parse import parse_qs, urlsplit
from urllib.request import ProxyHandler, Request, build_opener

from app import outbound

log = logging.getLogger(__name__)


MEDIA_HOST_SUFFIX = ".googlevideo.com"


MEDIA_PROBE_TIMEOUT_S = 5.0


MEDIA_PROBE_TTL_S = 10 * 60  # how long a media server's probe result is trusted


_media_hosts: dict[str, tuple[float, bool]] = {}  # googlevideo host -> (monotonic time, answers)


_media_lock = threading.Lock()


def _media_host_answers(host: str) -> bool:
    """A TLS handshake with the media server within `MEDIA_PROBE_TIMEOUT_S` (remembered a while)."""
    now = time.monotonic()
    with _media_lock:
        hit = _media_hosts.get(host)
    if hit and now - hit[0] < MEDIA_PROBE_TTL_S:
        return hit[1]
    try:
        with socket.create_connection((host, 443), timeout=MEDIA_PROBE_TIMEOUT_S) as sock, \
                ssl.create_default_context().wrap_socket(sock, server_hostname=host):
            ok = True
    except OSError:
        ok = False
    with _media_lock:
        _media_hosts[host] = (now, ok)
    return ok


def media_mirrors(url: str) -> list[str]:
    """The same googlevideo file on the video's other cache servers (`mn`, YouTube's own list, in its order)."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    if not host.endswith(MEDIA_HOST_SUFFIX):
        return []
    qs = parse_qs(parts.query)
    fvip = (qs.get("fvip") or ["1"])[0]
    servers = [s for s in (qs.get("mn") or [""])[0].split(",") if s and f"---{s}." not in host]
    # the other cluster may know the file only as rr1, whatever `fvip` says of the one the client was sent to
    return [parts._replace(netloc=f"rr{n}---{s}{MEDIA_HOST_SUFFIX}").geturl()
            for s in servers for n in dict.fromkeys(("1", fvip))]


def _media_url_answers(url: str, headers: dict | None = None) -> bool:
    """The mirror serves this very file: its first byte comes. A guessed host may complete TLS and still answer 403
    to the signed URL."""
    try:
        request = Request(url, headers={**(headers or {}), "Range": "bytes=0-0"})
        with build_opener(ProxyHandler({})).open(request, timeout=MEDIA_PROBE_TIMEOUT_S) as response:
            return response.status in (200, 206) and bool(response.read(1))
    except (OSError, ValueError):
        return False


def _has_youtube_proxy() -> bool:
    return bool(outbound.proxy_url("youtube")[1])


def answering_url(url: str, *, headers: dict | None = None, avoid_hosts: set[str] | None = None) -> str:
    """`url`, or the same file on another of the video's cache servers when its own doesn't answer. YouTube may
    send a client to a cache inside its ISP that hangs on the TLS handshake for some videos; yt-dlp has no
    fallback and gives up after its retries. `avoid_hosts`: servers a download has just failed on — they answer
    the probe and still don't give the file."""
    if _has_youtube_proxy():
        return url
    avoid = avoid_hosts or set()
    host = urlsplit(url).hostname or ""
    if not host.endswith(MEDIA_HOST_SUFFIX) or (host not in avoid and _media_host_answers(host)):
        return url
    return next((alt for alt in media_mirrors(url)
                 if (h := urlsplit(alt).hostname or "") not in avoid and _media_host_answers(h)
                 and _media_url_answers(alt, headers)), url)


def ad_wait_s(fmt: dict, now: float) -> float:
    """Seconds until the format's URL serves the file (0: it does already)."""
    available_at = fmt.get("available_at")
    return max(float(available_at) - now, 0.0) if isinstance(available_at, (int, float)) else 0.0


def log_switch(old: str, new: str) -> None:
    if urlsplit(old).hostname != urlsplit(new).hostname:
        log.info("youtube media server %s doesn't answer, using %s", urlsplit(old).hostname, urlsplit(new).hostname)


def on_answering_servers(info: dict, *, avoid_hosts: set[str] | None = None) -> dict:
    """An extraction whose formats on a media server that doesn't answer point to one that does."""
    if _has_youtube_proxy():
        return info
    formats = info.get("formats") or []
    audio_formats = [f for f in formats if f.get("acodec") != "none" and f.get("vcodec") in (None, "none")]
    targets = audio_formats or formats
    switched: dict[str | None, str] = {}
    for f in targets:
        if isinstance(url := f.get("url"), str):
            f["url"] = answering_url(url, headers=info.get("http_headers"), avoid_hosts=avoid_hosts)
            switched.setdefault(urlsplit(url).hostname, f["url"])
    for host, url in switched.items():
        log_switch(f"https://{host}/", url)
    return info

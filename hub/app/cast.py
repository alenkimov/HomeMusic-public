"""Short-lived HMAC-signed stream and cover tokens + CORS headers for Chromecast receivers.

Google Cast Default Media Receiver (`CC1AD845`) downloads audio and artwork directly without
browser cookies, so authenticated clients exchange a track ref for short-lived signed HTTPS URLs.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from dataclasses import dataclass
from typing import Literal

from app.config import get_settings

CastKind = Literal["audio", "cover"]

DEFAULT_TTL_S = 3 * 3600  # 3 hours

# Google Default Media Receiver plays MP3, AAC/M4A, FLAC, WAV, and Opus-in-MP4 natively;
# OGG and WebM are transcoded to M4A/AAC on the fly via `listen.open_media(..., cant=CAST_CANT)`.
CAST_CANT: frozenset[str] = frozenset({"ogg", "webm"})

CAST_CORS_HEADERS: dict[str, str] = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET, HEAD, OPTIONS",
    "Access-Control-Allow-Headers": "Range, Content-Type, Accept",
    "Access-Control-Expose-Headers": "Content-Length, Content-Range, Accept-Ranges, Content-Type",
}


@dataclass(slots=True)
class CastGrant:
    user_id: int
    kind: CastKind
    target: str
    track_id: int | None
    exp: int


def _signing_key() -> bytes:
    secret = (get_settings().hub_secret_key or "").strip()
    if not secret:
        # Fallback for local tests without HUB_SECRET_KEY; production always sets HUB_SECRET_KEY.
        secret = "homemusic-dev-cast-key"
    return hashlib.sha256(f"homemusic:cast:v1:{secret}".encode()).digest()


def _b64_enc(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _b64_dec(text: str) -> bytes | None:
    try:
        pad = "=" * (-len(text) % 4)
        return base64.urlsafe_b64decode(text + pad)
    except ValueError:
        return None


def sign_token(
    user_id: int,
    kind: CastKind,
    target: str,
    *,
    track_id: int | None = None,
    ttl_s: int = DEFAULT_TTL_S,
    now_s: int | None = None,
) -> str:
    """Create a compact URL-safe HMAC-SHA256 signed token bound to `(user_id, kind, target)`."""
    exp = int(now_s if now_s is not None else time.time()) + max(60, int(ttl_s))
    payload_obj: dict[str, object] = {"u": user_id, "k": kind, "t": target, "e": exp}
    if track_id is not None:
        payload_obj["id"] = track_id
    raw = json.dumps(payload_obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    body = _b64_enc(raw)
    sig = hmac.new(_signing_key(), body.encode("ascii"), hashlib.sha256).digest()
    return f"{body}.{_b64_enc(sig)}"


def verify_token(token: str, expected_kind: CastKind, *, now_s: int | None = None) -> CastGrant | None:
    """Verify HMAC signature, expiry, and kind; return the decoded `CastGrant` or None."""
    if not token or "." not in token or len(token) > 2048:
        return None
    body, sig_part = token.rsplit(".", 1)
    got_sig = _b64_dec(sig_part)
    if got_sig is None:
        return None
    expected_sig = hmac.new(_signing_key(), body.encode("ascii"), hashlib.sha256).digest()
    if not hmac.compare_digest(got_sig, expected_sig):
        return None
    raw = _b64_dec(body)
    if raw is None:
        return None
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    uid = data.get("u")
    kind = data.get("k")
    target = data.get("t")
    exp = data.get("e")
    tid = data.get("id")
    if not isinstance(uid, int) or kind != expected_kind or not isinstance(target, str) or not isinstance(exp, int):
        return None
    now = int(now_s if now_s is not None else time.time())
    if exp <= now:
        return None
    track_id = tid if isinstance(tid, int) and tid > 0 else None
    return CastGrant(user_id=uid, kind=expected_kind, target=target, track_id=track_id, exp=exp)


def content_type_for_choice(path_or_ext: str | None) -> str:
    """Best-effort MIME type for Google Cast MediaInfo before the stream is opened."""
    lower = (path_or_ext or "").lower()
    if lower.endswith(".flac") or lower == "flac":
        return "audio/flac"
    if lower.endswith((".m4a", ".mp4", ".aac")) or lower in ("m4a", "aac", "mp4"):
        return "audio/mp4"
    if lower.endswith(".wav") or lower == "wav":
        return "audio/wav"
    if lower.endswith((".ogg", ".opus", ".webm")) or lower in ("ogg", "opus", "webm"):
        # Will be transcoded to m4a/aac by `CAST_CANT`
        return "audio/mp4"
    return "audio/mpeg"

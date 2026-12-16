"""Unit tests for Chromecast HMAC signing, expiry, tampering rejection, and MIME mapping."""

from __future__ import annotations

from app import cast


def test_cast_token_sign_verify_and_tamper():
    tok = cast.sign_token(42, "audio", "lib:123", now_s=1_700_000_000, ttl_s=7200)
    grant = cast.verify_token(tok, "audio", now_s=1_700_001_000)
    assert grant is not None
    assert grant.user_id == 42
    assert grant.kind == "audio"
    assert grant.target == "lib:123"
    assert grant.track_id is None

    # Wrong kind rejected
    assert cast.verify_token(tok, "cover", now_s=1_700_001_000) is None

    # Expired token rejected
    assert cast.verify_token(tok, "audio", now_s=1_700_007_201) is None

    # Tampered signature rejected
    body, sig = tok.rsplit(".", 1)
    bad_sig = ("A" if sig[0] != "A" else "B") + sig[1:]
    assert cast.verify_token(f"{body}.{bad_sig}", "audio", now_s=1_700_001_000) is None


def test_cast_cover_token_carries_track_id_and_mime_mapping():
    tok = cast.sign_token(5, "cover", "/api/library/albums/9/cover", track_id=99, now_s=1_700_000_000)
    grant = cast.verify_token(tok, "cover", now_s=1_700_000_100)
    assert grant is not None
    assert grant.track_id == 99
    assert grant.target == "/api/library/albums/9/cover"

    assert cast.content_type_for_choice("/music/song.flac") == "audio/flac"
    assert cast.content_type_for_choice("/music/song.mp3") == "audio/mpeg"
    assert cast.content_type_for_choice("/music/song.m4a") == "audio/mp4"
    assert cast.content_type_for_choice("/music/song.ogg") == "audio/mp4"
    assert cast.content_type_for_choice("/music/song.webm") == "audio/mp4"
    assert cast.CAST_CORS_HEADERS["Access-Control-Allow-Origin"] == "*"
    assert "Content-Range" in cast.CAST_CORS_HEADERS["Access-Control-Expose-Headers"]

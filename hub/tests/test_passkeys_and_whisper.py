"""End-to-end tests for WebAuthn Passkeys, sliding 365-day sessions, iOS handoff, and Whisper lyrics suppression."""

from __future__ import annotations

import hashlib
import json
import struct
import uuid
from datetime import timedelta

import cbor2
import httpx
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from sqlalchemy import select
from webauthn.helpers import bytes_to_base64url


def _make_virtual_attestation(
    *,
    rp_id: str,
    origin: str,
    challenge_b64: str,
    cred_id: bytes,
    private_key: ec.EllipticCurvePrivateKey,
    aaguid_hex: str = "fbfc3007-154e-4ecc-8c0b-6e020557d7bd",
) -> dict[str, object]:
    """Build a genuine W3C WebAuthn `none`-attestation RegistrationResponseJSON signed with ES256 (P-256)."""
    pub_numbers = private_key.public_key().public_numbers()
    x_bytes = pub_numbers.x.to_bytes(32, "big")
    y_bytes = pub_numbers.y.to_bytes(32, "big")
    # COSE_Key map for EC2 / ES256 / P-256: {1: 2 (EC2), 3: -7 (ES256), -1: 1 (P-256), -2: x, -3: y}
    cose_key = cbor2.dumps({1: 2, 3: -7, -1: 1, -2: x_bytes, -3: y_bytes})

    rp_id_hash = hashlib.sha256(rp_id.encode("utf-8")).digest()
    # flags: UP (0x01) | UV (0x04) | BE (0x08) | BS (0x10) | AT (0x40) = 0x5D
    flags = 0x5D
    sign_count = struct.pack(">I", 0)
    aaguid_bytes = uuid.UUID(aaguid_hex).bytes
    cred_len = struct.pack(">H", len(cred_id))
    auth_data = rp_id_hash + bytes([flags]) + sign_count + aaguid_bytes + cred_len + cred_id + cose_key
    att_obj = cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": auth_data})

    client_data = json.dumps(
        {"type": "webauthn.create", "challenge": challenge_b64, "origin": origin, "crossOrigin": False}
    ).encode("utf-8")

    cred_b64 = bytes_to_base64url(cred_id)
    return {
        "id": cred_b64,
        "rawId": cred_b64,
        "type": "public-key",
        "authenticatorAttachment": "platform",
        "clientExtensionResults": {},
        "response": {
            "clientDataJSON": bytes_to_base64url(client_data),
            "attestationObject": bytes_to_base64url(att_obj),
            "transports": ["internal", "hybrid"],
        },
    }


def _make_virtual_assertion(
    *,
    rp_id: str,
    origin: str,
    challenge_b64: str,
    cred_id: bytes,
    private_key: ec.EllipticCurvePrivateKey,
    sign_count: int = 1,
) -> dict[str, object]:
    """Build a genuine W3C WebAuthn AuthenticationResponseJSON signed with ES256 (P-256)."""
    rp_id_hash = hashlib.sha256(rp_id.encode("utf-8")).digest()
    # flags: UP (0x01) | UV (0x04) | BE (0x08) | BS (0x10) = 0x1D
    auth_data = rp_id_hash + bytes([0x1D]) + struct.pack(">I", sign_count)
    client_data = json.dumps(
        {"type": "webauthn.get", "challenge": challenge_b64, "origin": origin, "crossOrigin": False}
    ).encode("utf-8")
    client_data_hash = hashlib.sha256(client_data).digest()
    signature = private_key.sign(auth_data + client_data_hash, ec.ECDSA(hashes.SHA256()))

    cred_b64 = bytes_to_base64url(cred_id)
    return {
        "id": cred_b64,
        "rawId": cred_b64,
        "type": "public-key",
        "authenticatorAttachment": "platform",
        "clientExtensionResults": {},
        "response": {
            "clientDataJSON": bytes_to_base64url(client_data),
            "authenticatorData": bytes_to_base64url(auth_data),
            "signature": bytes_to_base64url(signature),
        },
    }


async def test_passkey_lifecycle_sliding_365d_session_and_ios_handoff(hub_env):
    from app import auth, db
    from app.main import create_app
    from app.models.accounts import Session
    from app.models.base import utcnow
    from app.security import hash_token
    from tests.support import ND, app_client, offline_respx

    with offline_respx() as router:
        router.get(f"{ND}/rest/ping").mock(
            return_value=httpx.Response(200, json={"subsonic-response": {"status": "ok"}})
        )
        router.get(f"{ND}/rest/getUser").mock(
            return_value=httpx.Response(
                200,
                json={"subsonic-response": {"status": "ok", "user": {"username": "admin", "adminRole": True}}},
            )
        )

        app = create_app()
        await db.init_engine_async() if hasattr(db, "init_engine_async") else db.init_engine()
        try:
            priv_key = ec.generate_private_key(ec.SECP256R1())
            cred_id = b"homemusic-icloud-passkey-001"

            async with app_client(app, login=("admin", "adminpw")) as authed:
                # 1. Register iCloud Keychain Passkey
                reg_opts_res = await authed.post("/api/auth/passkeys/register/options")
                assert reg_opts_res.status_code == 200, reg_opts_res.text
                reg_opts = reg_opts_res.json()
                assert reg_opts["rp"]["id"] == "hub.test"
                assert reg_opts["authenticatorSelection"]["residentKey"] == "required"

                att_payload = _make_virtual_attestation(
                    rp_id="hub.test",
                    origin="http://hub.test",
                    challenge_b64=reg_opts["challenge"],
                    cred_id=cred_id,
                    private_key=priv_key,
                )
                reg_ver_res = await authed.post("/api/auth/passkeys/register/verify", json=att_payload)
                assert reg_ver_res.status_code == 200, reg_ver_res.text
                pk_out = reg_ver_res.json()
                assert pk_out["name"] == "Связка ключей iCloud"
                assert pk_out["backed_up"] is True

                # Replaying the exact same registration challenge MUST fail (single-use challenge)
                replay_res = await authed.post("/api/auth/passkeys/register/verify", json=att_payload)
                assert replay_res.status_code == 400

                # List & rename Passkey
                list_res = await authed.get("/api/auth/passkeys")
                assert list_res.status_code == 200
                assert len(list_res.json()["credentials"]) == 1

                ren_res = await authed.patch(
                    f"/api/auth/passkeys/{pk_out['id']}",
                    json={"name": "Мой iPhone 16 Pro"},
                )
                assert ren_res.status_code == 200
                assert ren_res.json()["name"] == "Мой iPhone 16 Pro"

                # 2. Native iOS ASWebAuthenticationSession single-use handoff
                handoff_res = await authed.post("/api/auth/ios-handoff")
                assert handoff_res.status_code == 200
                handoff_code = handoff_res.json()["code"]
                assert handoff_res.json()["redirect_url"] == f"homemusic://auth?code={handoff_code}"

            # 3. Passwordless Passkey login from a brand-new unauthenticated client
            async with app_client(app, login=None) as anon:
                login_opts_res = await anon.post("/api/auth/passkeys/login/options")
                assert login_opts_res.status_code == 200
                login_opts = login_opts_res.json()
                assert login_opts["allowCredentials"] == []

                assertion = _make_virtual_assertion(
                    rp_id="hub.test",
                    origin="http://hub.test",
                    challenge_b64=login_opts["challenge"],
                    cred_id=cred_id,
                    private_key=priv_key,
                    sign_count=1,
                )
                login_ver_res = await anon.post("/api/auth/passkeys/login/verify", json=assertion)
                assert login_ver_res.status_code == 200, login_ver_res.text
                assert login_ver_res.json()["username"] == "admin"
                set_cookie_hdr = login_ver_res.headers.get("set-cookie", "")
                assert "Max-Age=31536000" in set_cookie_hdr or "max-age=31536000" in set_cookie_hdr

                # 4. Sliding 365-day session renewal when remaining TTL drops below 364 days
                session_token = anon.cookies.get(auth.COOKIE)
                assert session_token
                async with db.session_scope() as s:
                    sess_row = await s.get(Session, hash_token(session_token))
                    assert sess_row is not None
                    sess_row.expires_at = utcnow() + timedelta(days=200)

                me_res = await anon.get("/api/auth/me")
                assert me_res.status_code == 200
                renew_hdr = me_res.headers.get("set-cookie", "")
                assert "hm_session=" in renew_hdr and "31536000" in renew_hdr
                async with db.session_scope() as s:
                    refreshed_sess = await s.get(Session, hash_token(session_token))
                    assert refreshed_sess is not None
                    assert (refreshed_sess.expires_at - utcnow()) > timedelta(days=364)

                # Delete the passkey while signed in
                del_res = await anon.delete(f"/api/auth/passkeys/{pk_out['id']}")
                assert del_res.status_code == 200

            # 5. Deleted / unknown passkey returns HTTP 404 on login/verify (for Signal API `signalUnknownCredential`)
            async with app_client(app, login=None) as anon2:
                opts2 = (await anon2.post("/api/auth/passkeys/login/options")).json()
                orphan_assertion = _make_virtual_assertion(
                    rp_id="hub.test",
                    origin="http://hub.test",
                    challenge_b64=opts2["challenge"],
                    cred_id=cred_id,
                    private_key=priv_key,
                    sign_count=2,
                )
                orphan_res = await anon2.post("/api/auth/passkeys/login/verify", json=orphan_assertion)
                assert orphan_res.status_code == 404

                # Exchange the single-use iOS handoff code once -> succeeds; second exchange -> rejected (400)
                ex_ok = await anon2.post("/api/auth/ios-exchange", json={"code": handoff_code})
                assert ex_ok.status_code == 200
                assert ex_ok.json()["username"] == "admin"

                ex_replay = await anon2.post("/api/auth/ios-exchange", json={"code": handoff_code})
                assert ex_replay.status_code == 400
        finally:
            await db.dispose()


async def test_raw_whisper_never_shown_as_lyrics_while_manual_text_gets_gpu_karaoke(hub_env):
    from app import db, vocal
    from app.lyrics import service as lyrics_service
    from app.mixes import embedder
    from app.models.accounts import User
    from app.models.library import Track, TrackAudioAnalysis, TrackFile
    from app.models.lyrics import Lyrics
    from app.models.tidy import TidyProposal
    from app.tidy import kind_files, kinds

    class FakeEmbedder(embedder.EmbedderClient):
        def __init__(self, mapping: dict[str, embedder.VocalAnalysis]):
            self.mapping = mapping

        async def analyze_vocal(self, path: str, **_kwargs) -> embedder.VocalAnalysis:
            return self.mapping[path]

    db.init_engine()
    try:
        async with db.session_scope() as s:
            admin = User(nd_username="admin", nd_password_enc="enc", is_admin=True, role="admin")
            t_no_lyr = Track(artist="NoText", title="Vocal Only", fingerprint="notext|vocal only")
            t_wrong = Track(artist="WrongSrc", title="Mismatched", fingerprint="wrongsrc|mismatched")
            t_manual = Track(artist="Listener", title="Custom Paste", fingerprint="listener|custom paste")
            s.add_all([admin, t_no_lyr, t_wrong, t_manual])
            await s.flush()

            f_no_lyr = TrackFile(track_id=t_no_lyr.id, path="nolyr.mp3", uid="uid-nw-1", main=True)
            f_wrong = TrackFile(track_id=t_wrong.id, path="wrong.mp3", uid="uid-nw-2", main=True)
            f_manual = TrackFile(track_id=t_manual.id, path="manual.mp3", uid="uid-nw-3", main=True)
            s.add_all([f_no_lyr, f_wrong, f_manual])
            s.add(
                Lyrics(
                    track_id=t_wrong.id,
                    kind="plain",
                    source="genius",
                    plain="completely different song words from wrong entry",
                    search_text="completely different song words from wrong entry",
                )
            )
            await s.flush()

            many_words = [embedder.VocalWord(w=f"слово{i}", start_ms=i * 350, end_ms=i * 350 + 260) for i in range(30)]
            client = FakeEmbedder(
                {
                    "nolyr.mp3": embedder.VocalAnalysis(vocal_ratio=0.61, language="ru", words=many_words),
                    "wrong.mp3": embedder.VocalAnalysis(
                        vocal_ratio=0.58,
                        language="ru",
                        words=many_words,
                        match_ratio=0.04,
                    ),
                    "manual.mp3": embedder.VocalAnalysis(
                        vocal_ratio=0.65,
                        language="ru",
                        words=[
                            embedder.VocalWord(w="ночь", start_ms=1000, end_ms=1400),
                            embedder.VocalWord(w="огни", start_ms=1500, end_ms=1900),
                        ],
                        match_ratio=0.82,
                        forced_aligned=True,
                        aligned_lines=[
                            {
                                "t": 1000,
                                "text": "Ночь и огни",
                                "words": [
                                    {"t": 1000, "end": 1400, "text": "Ночь "},
                                    {"t": 1420, "end": 1480, "text": "и "},
                                    {"t": 1500, "end": 1900, "text": "огни"},
                                ],
                            }
                        ],
                    ),
                }
            )

            # 1. Track without external lyrics keeps `Lyrics` empty (no `source="whisper"`!), while saving TrackAudioAnalysis
            await vocal.analyze_track_file(s, t_no_lyr, f_no_lyr, client=client)
            lyr_none = await s.get(Lyrics, t_no_lyr.id)
            assert lyr_none is None or (lyr_none.kind == "none" and lyr_none.source != "whisper")
            ana = await s.get(TrackAudioAnalysis, "uid-nw-1")
            assert ana is not None and len(ana.transcript_json) > 0

            # 2. Wrong external lyrics offer `to={"clear": True}`, and applying clears them instead of showing Whisper
            await vocal.analyze_track_file(s, t_wrong, f_wrong, client=client)
            prop = (
                await s.scalars(
                    select(TidyProposal).where(
                        TidyProposal.kind == "wrong_lyrics",
                        TidyProposal.subject_id == t_wrong.id,
                    )
                )
            ).one()
            assert prop.to_json == {"clear": True}
            await kind_files.wrong_lyrics_apply(s, admin, prop, kinds.After(set()), frozenset())
            lyr_cleared = await s.get(Lyrics, t_wrong.id)
            assert lyr_cleared is not None and lyr_cleared.kind == "none" and lyr_cleared.source is None

            # 3. User pastes manual plain text -> GPU aligns it into word-by-word karaoke keeping user's exact words
            saved_manual = await lyrics_service.save_manual(s, t_manual, "Ночь и огни", user_id=admin.id)
            assert saved_manual.kind == "plain" and saved_manual.source == "manual" and saved_manual.text_pinned is True

            await vocal.analyze_track_file(s, t_manual, f_manual, client=client)
            lyr_aligned = await s.get(Lyrics, t_manual.id)
            assert lyr_aligned is not None
            assert lyr_aligned.kind == "word"
            assert lyr_aligned.pinned is True and lyr_aligned.text_pinned is True
            assert lyr_aligned.lines_json is not None
            assert lyr_aligned.lines_json[0]["text"] == "Ночь и огни"
    finally:
        await db.dispose()

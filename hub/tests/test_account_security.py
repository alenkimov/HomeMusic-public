"""Comprehensive tests for account security: auth cache, email binding, password sync/reset,
anti-phishing 1-tap Telegram login, session revocation, and admin password reset."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import timedelta
from itertools import count
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import respx
from aiogram.types import Update
from sqlalchemy import select

from tests.support import app_client

TG_TOKEN = "987654321:made-up-security-test-token"
TG_BOT_ID = 987654321
TG_BOT_USERNAME = "hm_sec_bot"
UPDATES = count(1)


class _FakeBot:
    def __init__(self, token: str, state: dict):
        self.token, self.state = token, state
        self.session = SimpleNamespace(close=self._close)

    async def _close(self) -> None:
        return None

    async def get_me(self):
        return SimpleNamespace(id=TG_BOT_ID, username=TG_BOT_USERNAME, first_name="HomeMusic")

    async def get_updates(self, **kw):
        return [item for item in self.state.get("updates", []) if item.update_id >= (kw.get("offset") or 0)]

    async def send_message(self, **kw):
        self.state.setdefault("messages", []).append(kw)
        return SimpleNamespace(message_id=100 + len(self.state["messages"]))

    async def edit_message_text(self, **kw):
        self.state.setdefault("edits", []).append(kw)
        return SimpleNamespace(message_id=kw.get("message_id"))

    async def answer_callback_query(self, **kw):
        self.state.setdefault("callback_answers", []).append(kw)

    async def get_user_profile_photos(self, user_id, **kw):
        return SimpleNamespace(photos=[])

    async def get_chat(self, chat_id, **kw):
        return SimpleNamespace(username="alen", photo=None)


def _tg_msg(chat_id: int, text: str):
    return SimpleNamespace(
        update_id=next(UPDATES),
        my_chat_member=None,
        callback_query=None,
        message=SimpleNamespace(
            chat=SimpleNamespace(id=chat_id, type="private", first_name="Алён", last_name=None, username="alen"),
            from_user=SimpleNamespace(id=chat_id, is_bot=False),
            text=text,
            migrate_to_chat_id=None,
        ),
    )


def _code_of(text: str) -> str:
    m = re.search(r"\b(\d{6})\b", text)
    assert m is not None, f"no 6-digit code in: {text}"
    return m.group(1)


def _other_code(code: str) -> str:
    return "000000" if code != "000000" else "111111"


@pytest.fixture
async def sec_env(hub_env, monkeypatch):
    from app import account_security, auth, config, guard, mailer, telegram, telegram_chats
    from app.library.navidrome import NavidromeAdmin, NavidromeHistory
    from app.main import create_app

    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TG_TOKEN)
    monkeypatch.setenv("SMTP_HOST", "smtp.test")
    monkeypatch.setenv("SMTP_USER", "homemusic@mail.test")
    monkeypatch.delenv("PUBLIC_DOMAIN", raising=False)
    monkeypatch.delenv("PUBLIC_HUB_URL", raising=False)
    config.get_settings.cache_clear()
    auth.clear_auth_cache()
    account_security.clear_telegram_bot_cache()
    NavidromeAdmin.reset_admin_override()
    NavidromeHistory.forget_tokens()
    guard._wrong.clear()
    monkeypatch.setattr(telegram, "_shared", None)
    monkeypatch.setattr(telegram_chats, "_offsets", {})
    monkeypatch.setattr(telegram_chats, "_group_access", {})

    tg_state: dict = {"dms": [], "updates": [], "messages": [], "edits": [], "callback_answers": []}
    monkeypatch.setattr(telegram, "make_bot", lambda token, wait_s=30: _FakeBot(token, tg_state))

    sent_emails: list = []

    def deliver(msg):
        sent_emails.append(msg)

    monkeypatch.setattr(mailer, "_deliver", deliver)

    nd = {
        "users": {
            "admin": {"id": "nd-admin", "password": "adminpw", "isAdmin": True, "name": "Admin"},
            "alice": {"id": "nd-alice", "password": "alicepw", "isAdmin": False, "name": "Alice"},
        },
        "jwt_pw": {},
        "pw_updates": [],
    }

    def subsonic(request: httpx.Request) -> httpx.Response:
        p = request.url.params
        ok = {"status": "ok", "version": "1.16.1"}
        canonical = next((n for n in nd["users"] if n.lower() == p.get("u", "").lower()), None)
        u = nd["users"].get(canonical)
        if u is None or hashlib.md5((u["password"] + p.get("s", "")).encode()).hexdigest() != p.get("t"):
            return httpx.Response(
                200,
                json={"subsonic-response": {"status": "failed", "error": {"code": 40, "message": "Wrong password"}}},
            )
        ep = request.url.path.rsplit("/", 1)[-1]
        if ep == "getUser":
            return httpx.Response(
                200,
                json={"subsonic-response": {**ok, "user": {"username": canonical, "adminRole": u["isAdmin"]}}},
            )
        return httpx.Response(200, json={"subsonic-response": ok})

    def nd_native(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/auth/login":
            body = json.loads(request.content)
            u = nd["users"].get(body["username"])
            if u is None or u["password"] != body["password"]:
                return httpx.Response(401, json={"error": "Invalid username or password"})
            tok = f"jwt-{body['username']}-{body['password']}"
            nd["jwt_pw"][tok] = body["username"]
            return httpx.Response(200, json={"token": tok, "id": u["id"]})
        auth_hdr = request.headers.get("x-nd-authorization", "")
        tok = auth_hdr.removeprefix("Bearer ")
        if tok not in nd["jwt_pw"] or not nd["users"][nd["jwt_pw"][tok]]["isAdmin"]:
            return httpx.Response(401)
        if request.method == "GET" and request.url.path == "/api/user":
            return httpx.Response(
                200,
                json=[
                    {"id": u["id"], "userName": name, "name": u["name"], "isAdmin": u["isAdmin"], "email": ""}
                    for name, u in nd["users"].items()
                ],
            )
        if request.method == "PUT" and request.url.path.startswith("/api/user/"):
            target_id = request.url.path.rsplit("/", 1)[-1]
            body = json.loads(request.content)
            name = next((n for n, u in nd["users"].items() if u["id"] == target_id), None)
            if name is None:
                return httpx.Response(404)
            assert body.get("changePassword") is True and body.get("password")
            nd["users"][name]["password"] = body["password"]
            nd["pw_updates"].append((name, body["password"]))
            return httpx.Response(200, json={"id": target_id})
        return httpx.Response(404)

    def tg_http(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/getMe"):
            return httpx.Response(200, json={"ok": True, "result": {"id": TG_BOT_ID, "username": TG_BOT_USERNAME}})
        if path.endswith("/sendMessage"):
            tg_state["dms"].append(json.loads(request.content))
            return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})
        return httpx.Response(404)

    app = create_app()
    async with app.router.lifespan_context(app):
        with respx.mock(assert_all_called=False) as router:
            router.route(host="navidrome.test", path__startswith="/rest/").mock(side_effect=subsonic)
            router.route(host="navidrome.test").mock(side_effect=nd_native)
            router.route(host="api.telegram.org").mock(side_effect=tg_http)
            try:
                yield {"app": app, "nd": nd, "emails": sent_emails, "tg": tg_state}
            finally:
                auth.clear_auth_cache()
                account_security.clear_telegram_bot_cache()
                NavidromeAdmin.reset_admin_override()
                NavidromeHistory.forget_tokens()
                guard._wrong.clear()


async def _link_telegram(client: httpx.AsyncClient, tg_state: dict, chat_id: int) -> None:
    link = await client.post("/api/telegram/link")
    assert link.status_code == 200, link.text
    code = parse_qs(urlsplit(link.json()["start_url"]).query)["start"][0]
    tg_state["updates"].append(_tg_msg(chat_id, f"/start {code}"))
    chk = await client.post("/api/telegram/check")
    assert chk.status_code == 200 and chk.json()["ready"] is True


async def test_auth_session_cache_skips_db_reads_and_invalidates_on_logout_and_admin_update(sec_env, monkeypatch):
    from app import auth, db
    from app.models.accounts import User
    from app.security import hash_token

    app = sec_env["app"]
    async with app_client(app, login=("alice", "alicepw")) as alice, app_client(app, login=("admin", "adminpw")) as admin:
        alice_token = alice.cookies.get(auth.COOKIE)
        assert alice_token is not None

        # Count real SQL statements against `sessions` / `users` during cache miss vs cached GETs.
        from sqlalchemy import event

        auth_sql: list[str] = []
        auth_rx = re.compile(r"\bfrom\s+(sessions|users)\b", re.IGNORECASE)

        def _record_sql(_conn, _cursor, statement, _params, _ctx, _executemany):
            if auth_rx.search(statement):
                auth_sql.append(statement)

        sync_engine = db.engine().sync_engine
        event.listen(sync_engine, "before_cursor_execute", _record_sql)
        try:
            # Sanity check: first GET is a cache miss and hits both `sessions` and `users`.
            auth_sql.clear()
            r1 = await alice.get("/api/auth/me")
            assert r1.status_code == 200 and r1.json()["role"] == "user"
            assert len(auth_sql) >= 2, f"expected sessions+users SQL on initial GET, got {auth_sql}"

            # Repeated safe GETs hit the 60s cache with ZERO auth SQL queries.
            auth_sql.clear()
            for _ in range(5):
                r = await alice.get("/api/auth/me")
                assert r.status_code == 200
            assert auth_sql == [], f"expected 0 auth SQL queries on cached GETs, got {auth_sql}"

            # Admin role update invalidates Alice's cache immediately.
            alice_id = r1.json()["id"]
            upd = await admin.put(f"/api/admin/users/{alice_id}/access", json={"role": "moderator"})
            assert upd.status_code == 200, upd.text
            auth_sql.clear()
            r_after = await alice.get("/api/auth/me")
            assert r_after.status_code == 200 and r_after.json()["role"] == "moderator"
            assert len(auth_sql) >= 2, f"expected fresh sessions+users SQL after invalidation, got {auth_sql}"
        finally:
            event.remove(sync_engine, "before_cursor_execute", _record_sql)

        # Cache hit again, then logout evicts immediately.
        assert (await alice.get("/api/auth/me")).status_code == 200
        assert (await alice.post("/api/auth/logout")).status_code == 200
        assert hash_token(alice_token) not in auth._session_cache
        assert (await alice.get("/api/auth/me")).status_code == 401

        # Verify bounded eviction cap stays <= SESSION_CACHE_MAX.
        async with db.session_scope() as s:
            admin_user = await s.scalar(select(User).where(User.nd_username == "admin"))
            assert admin_user is not None
        for i in range(auth.SESSION_CACHE_MAX + 25):
            auth._store_cached_session(
                f"tok-{i}",
                admin_user.created_at + timedelta(days=36500),
                admin_user,
                1000.0 + i,
            )
        assert len(auth._session_cache) <= auth.SESSION_CACHE_MAX


async def test_email_bind_change_unbind_and_purpose_isolation(sec_env):
    from app.db import session_scope
    from app.models.accounts import EmailCode

    app, emails = sec_env["app"], sec_env["emails"]
    async with app_client(app, login=("alice", "alicepw")) as alice, app_client(app, login=("admin", "adminpw")) as admin:
        # Initial status before binding.
        st0 = (await alice.get("/api/auth/security")).json()
        assert st0["email"] is None and st0["email_configured"] is True
        assert st0["telegram_configured"] is True and st0["telegram_bot_username"] == TG_BOT_USERNAME

        # Binding first email does not require current_password.
        r = await alice.post("/api/auth/email/bind/code", json={"email": "Alice@Mail.Test"})
        assert r.status_code == 200 and r.json() == {"resend_in": 60}
        bind_code = _code_of(emails[-1].get_content())

        # Cross-purpose replay against /email/register MUST fail.
        replay = await alice.post(
            "/api/auth/email/register",
            json={"email": "alice@mail.test", "code": bind_code, "username": "eve", "password": "password1"},
        )
        assert replay.status_code == 400

        # Burn-on-5-wrong-attempts check on EmailBindVerify as well.
        r_b = await alice.post("/api/auth/email/bind/code", json={"email": "burn@mail.test"})
        assert r_b.status_code == 200
        burn_code = _code_of(emails[-1].get_content())
        for i in range(4):
            bad_b = await alice.post(
                "/api/auth/email/bind/verify",
                json={"email": "burn@mail.test", "code": _other_code(burn_code)},
            )
            assert bad_b.status_code == 400 and f"осталось попыток — {4 - i}" in bad_b.json()["detail"]
        burned_b = await alice.post(
            "/api/auth/email/bind/verify",
            json={"email": "burn@mail.test", "code": _other_code(burn_code)},
        )
        assert burned_b.status_code == 400 and "Запросите новое письмо" in burned_b.json()["detail"]
        assert (
            await alice.post("/api/auth/email/bind/verify", json={"email": "burn@mail.test", "code": burn_code})
        ).status_code == 400

        # Complete bind with a fresh code.
        from app.models.base import utcnow

        async with session_scope() as s:
            for row in (await s.scalars(select(EmailCode))).all():
                row.created_at = utcnow() - timedelta(minutes=2)
        r_fresh = await alice.post("/api/auth/email/bind/code", json={"email": "alice@mail.test"})
        assert r_fresh.status_code == 200
        bind_code = _code_of(emails[-1].get_content())
        vr = await alice.post("/api/auth/email/bind/verify", json={"email": "alice@mail.test", "code": bind_code})
        assert vr.status_code == 200 and vr.json()["email"] == "alice@mail.test"
        assert (await alice.get("/api/auth/me")).json()["email"] == "alice@mail.test"

        # Another user cannot claim Alice's bound email.
        dup = await admin.post("/api/auth/email/bind/code", json={"email": "alice@mail.test"})
        assert dup.status_code == 409

        # Changing an ALREADY bound email requires current_password.
        no_pw = await alice.post("/api/auth/email/bind/code", json={"email": "alice2@mail.test"})
        assert no_pw.status_code == 400
        bad_pw = await alice.post(
            "/api/auth/email/bind/code",
            json={"email": "alice2@mail.test", "current_password": "wrong"},
        )
        assert bad_pw.status_code == 401
        ok_req = await alice.post(
            "/api/auth/email/bind/code",
            json={"email": "alice2@mail.test", "current_password": "alicepw"},
        )
        assert ok_req.status_code == 200
        code2 = _code_of(emails[-1].get_content())
        ch_res = await alice.post("/api/auth/email/bind/verify", json={"email": "alice2@mail.test", "code": code2})
        assert ch_res.status_code == 200 and ch_res.json()["email"] == "alice2@mail.test"
        # Old email received a change notification.
        assert any(m["To"] == "alice@mail.test" and "изменена" in m.get_content() for m in emails)

        # Unbind requires current_password.
        assert (await alice.post("/api/auth/email/unbind", json={"current_password": "wrong"})).status_code == 401
        ub = await alice.post("/api/auth/email/unbind", json={"current_password": "alicepw"})
        assert ub.status_code == 200 and ub.json()["email"] is None

        # Verify EmailCode rows captured purpose="bind".
        async with session_scope() as s:
            purposes = set((await s.scalars(select(EmailCode.purpose))).all())
        assert purposes == {"bind"}


async def test_password_change_self_lockout_guard_and_revoke_others(sec_env):
    from app.library.navidrome import NavidromeAdmin, NavidromeHistory

    app, nd, tg = sec_env["app"], sec_env["nd"], sec_env["tg"]
    async with app_client(app, login=("admin", "adminpw")) as tab1, app_client(app, login=("admin", "adminpw")) as tab2:
        await _link_telegram(tab1, tg, 42)
        NavidromeHistory._tokens["admin"] = ("stale-jwt", "nd-admin", 999999999.0)

        st_before = (await tab1.get("/api/auth/security")).json()
        assert st_before["sessions_count"] == 2

        # Change admin's own password (self-lockout guard!) and revoke other sessions.
        res = await tab1.post(
            "/api/auth/password/change",
            json={"current_password": "adminpw", "new_password": "newadminpw1", "revoke_others": True},
        )
        assert res.status_code == 200, res.text
        assert res.json()["sessions_count"] == 1
        assert nd["users"]["admin"]["password"] == "newadminpw1"
        assert "admin" not in NavidromeHistory._tokens
        assert NavidromeAdmin._admin_password_override == "newadminpw1"
        assert (await tab2.get("/api/auth/me")).status_code == 401
        assert (await tab1.get("/api/auth/me")).status_code == 200
        # Telegram DM alert delivered.
        assert any("изменён" in dm["text"] for dm in tg["dms"])

        # Subsequent NavidromeAdmin operation still works even though env still holds old password!
        async with NavidromeAdmin() as nd_admin:
            listed = await nd_admin.list_users()
            assert {u["userName"] for u in listed} == {"admin", "alice"}

        # Simulate process restart / hub-worker where override is cleared: BOTH NavidromeAdmin._jwt()
        # AND Subsonic admin_client() recover via PostgreSQL User.nd_password_enc!
        from app.library.navidrome import admin_client

        NavidromeAdmin.reset_admin_override()
        async with admin_client() as sub_admin:
            assert await sub_admin.ping() is True
        assert NavidromeAdmin._admin_password_override == "newadminpw1"

        NavidromeAdmin.reset_admin_override()
        async with NavidromeAdmin() as nd_admin:
            listed = await nd_admin.list_users()
            assert len(listed) == 2
        assert NavidromeAdmin._admin_password_override == "newadminpw1"


async def test_forgot_and_reset_password_via_telegram_email_and_anti_enumeration(sec_env):
    app, nd, emails, tg = sec_env["app"], sec_env["nd"], sec_env["emails"], sec_env["tg"]

    # Bind both email and Telegram to Alice.
    async with app_client(app, login=("alice", "alicepw")) as alice, app_client(app, login=("alice", "alicepw")) as other:
        await _link_telegram(alice, tg, 777)
        await alice.post("/api/auth/email/bind/code", json={"email": "alice@mail.test"})
        bind_code = _code_of(emails[-1].get_content())
        assert (await alice.post("/api/auth/email/bind/verify", json={"email": "alice@mail.test", "code": bind_code})).status_code == 200

        async with app_client(app, login=None) as anon:
            # Anti-enumeration for unknown email address.
            ghost = await anon.post("/api/auth/password/forgot", json={"identifier": "nobody@mail.test"})
            assert ghost.status_code == 200
            assert ghost.json()["sent_to"] == "email"
            assert ghost.json()["masked_target"] == "n***@mail.test"

            # Auto channel prefers Telegram and advertises both channels.
            fg = await anon.post("/api/auth/password/forgot", json={"identifier": "alice"})
            assert fg.status_code == 200, fg.text
            assert fg.json()["sent_to"] == "telegram"
            assert set(fg.json()["available_channels"]) == {"telegram", "email"}
            tg_code = _code_of(tg["dms"][-1]["text"])

            # Burn-on-5-wrong-attempts check (also verifies no FOR UPDATE deadlock!).
            for i in range(4):
                bad = await anon.post(
                    "/api/auth/password/reset",
                    json={"identifier": "alice", "channel": "telegram", "code": _other_code(tg_code), "new_password": "newpw123"},
                )
                assert bad.status_code == 400 and f"осталось попыток — {4 - i}" in bad.json()["detail"]
            burned = await anon.post(
                "/api/auth/password/reset",
                json={"identifier": "alice", "channel": "telegram", "code": _other_code(tg_code), "new_password": "newpw123"},
            )
            assert burned.status_code == 400 and "Запросите новый" in burned.json()["detail"]
            # Even the original code is now dead.
            dead = await anon.post(
                "/api/auth/password/reset",
                json={"identifier": "alice", "channel": "telegram", "code": tg_code, "new_password": "newpw123"},
            )
            assert dead.status_code == 400

            # Cross-purpose 60s email cooldown holds right after the bind email.
            cool = await anon.post("/api/auth/password/forgot", json={"identifier": "alice", "channel": "email"})
            assert cool.status_code == 429

            # Age the earlier bind code so email recovery can send cleanly.
            from app.db import session_scope
            from app.models.accounts import EmailCode
            from app.models.base import utcnow

            async with session_scope() as s:
                for row in (await s.scalars(select(EmailCode))).all():
                    row.created_at = utcnow() - timedelta(minutes=2)

            # Now recover via email channel explicitly.
            fg_mail = await anon.post("/api/auth/password/forgot", json={"identifier": "alice", "channel": "email"})
            assert fg_mail.status_code == 200 and fg_mail.json()["sent_to"] == "email"
            assert fg_mail.json()["masked_target"] == "a***@mail.test"
            mail_code = _code_of(emails[-1].get_content())

            rst = await anon.post(
                "/api/auth/password/reset",
                json={"identifier": "alice@mail.test", "channel": "email", "code": mail_code, "new_password": "resetpw99"},
            )
            assert rst.status_code == 200, rst.text
            assert rst.json()["username"] == "alice"
            assert nd["users"]["alice"]["password"] == "resetpw99"
            # Old sessions revoked; new session works.
            assert (await alice.get("/api/auth/me")).status_code == 401
            assert (await other.get("/api/auth/me")).status_code == 401
            assert (await anon.get("/api/auth/me")).status_code == 200


async def test_telegram_1tap_anti_phishing_login_and_admin_temp_password(sec_env):
    app, nd, tg = sec_env["app"], sec_env["nd"], sec_env["tg"]

    async with app_client(app, login=("alice", "alicepw")) as alice, app_client(app, login=("admin", "adminpw")) as admin:
        await _link_telegram(alice, tg, 555)
        alice_id = (await alice.get("/api/auth/me")).json()["id"]

        async with app_client(app, login=None) as anon:
            opts = (await anon.get("/api/auth/options")).json()
            assert opts["telegram_login"] is True and opts["telegram_bot_username"] == TG_BOT_USERNAME

            start = await anon.post(
                "/api/auth/telegram/start",
                headers={"User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) Safari/605.1.15"},
            )
            assert start.status_code == 200, start.text
            poll_token = start.json()["poll_token"]
            login_code = parse_qs(urlsplit(start.json()["start_url"]).query)["start"][0]
            assert login_code.startswith("login_")

            # Before confirmation, poll is pending.
            assert (await anon.post("/api/auth/telegram/poll", json={"poll_token": poll_token})).json()["status"] == "pending"

            # Unlinked stranger trying to confirm gets instructions instead of buttons.
            tg["updates"].append(_tg_msg(999, f"/start {login_code}"))
            await alice.post("/api/telegram/check")
            assert "ещё не привязан" in tg["messages"][-1]["text"]

            # Linked Alice sends /start login_... -> MUST get anti-phishing inline buttons (NOT auto-approved!).
            tg["updates"].append(_tg_msg(555, f"/start {login_code}"))
            await alice.post("/api/telegram/check")
            confirm_msg = tg["messages"][-1]
            assert "iPhone · Safari" in confirm_msg["text"] and "alice" in confirm_msg["text"]
            [[ok_btn, no_btn]] = confirm_msg["reply_markup"].inline_keyboard
            assert len(ok_btn.callback_data.encode("utf-8")) <= 64
            assert len(no_btn.callback_data.encode("utf-8")) <= 64
            assert (await anon.post("/api/auth/telegram/poll", json={"poll_token": poll_token})).json()["status"] == "pending"

            # Stranger clicking Alice's confirm button is rejected.
            bad_cb = next(UPDATES)
            tg["updates"].append(
                Update.model_validate(
                    {
                        "update_id": bad_cb,
                        "callback_query": {
                            "id": str(bad_cb),
                            "chat_instance": "priv",
                            "from": {"id": 999, "is_bot": False, "first_name": "Mallory"},
                            "message": {"message_id": 10, "date": 0, "chat": {"id": 999, "type": "private"}},
                            "data": ok_btn.callback_data,
                        },
                    }
                )
            )
            await alice.post("/api/telegram/check")
            assert (await anon.post("/api/auth/telegram/poll", json={"poll_token": poll_token})).json()["status"] == "pending"

            # Alice taps Confirm -> poll returns approved ONCE and sets hm_session cookie.
            ok_cb = next(UPDATES)
            tg["updates"].append(
                Update.model_validate(
                    {
                        "update_id": ok_cb,
                        "callback_query": {
                            "id": str(ok_cb),
                            "chat_instance": "priv",
                            "from": {"id": 555, "is_bot": False, "first_name": "Alice"},
                            "message": {"message_id": 11, "date": 0, "chat": {"id": 555, "type": "private"}},
                            "data": ok_btn.callback_data,
                        },
                    }
                )
            )
            await alice.post("/api/telegram/check")
            approved = await anon.post("/api/auth/telegram/poll", json={"poll_token": poll_token})
            assert approved.status_code == 200 and approved.json()["status"] == "approved"
            assert approved.json()["user"]["username"] == "alice"
            assert (await anon.get("/api/auth/me")).status_code == 200

            # Second poll with same token is expired (single-use).
            assert (await anon.post("/api/auth/telegram/poll", json={"poll_token": poll_token})).json()["status"] == "expired"

            # Revoke other sessions keeps only current session.
            rev = await anon.post("/api/auth/sessions/revoke-others")
            assert rev.status_code == 200 and rev.json()["revoked"] == 1 and rev.json()["sessions_count"] == 1
            assert (await alice.get("/api/auth/me")).status_code == 401

            # Reject flow test.
            start2 = await anon.post("/api/auth/telegram/start")
            poll2 = start2.json()["poll_token"]
            code2 = parse_qs(urlsplit(start2.json()["start_url"]).query)["start"][0]
            tg["updates"].append(_tg_msg(555, f"/start {code2}"))
            await anon.post("/api/telegram/check")
            [[_, reject_btn]] = tg["messages"][-1]["reply_markup"].inline_keyboard
            rej_cb = next(UPDATES)
            tg["updates"].append(
                Update.model_validate(
                    {
                        "update_id": rej_cb,
                        "callback_query": {
                            "id": str(rej_cb),
                            "chat_instance": "priv",
                            "from": {"id": 555, "is_bot": False, "first_name": "Alice"},
                            "message": {"message_id": 12, "date": 0, "chat": {"id": 555, "type": "private"}},
                            "data": reject_btn.callback_data,
                        },
                    }
                )
            )
            await anon.post("/api/telegram/check")
            assert (await anon.post("/api/auth/telegram/poll", json={"poll_token": poll2})).json()["status"] == "rejected"

            # Admin cannot reset their own password through the admin endpoint.
            admin_id = (await admin.get("/api/auth/me")).json()["id"]
            assert (await admin.post(f"/api/admin/users/{admin_id}/password", json={})).status_code == 400

            # Admin temporary password reset revokes Alice's sessions and rotates Navidrome password.
            assert (await anon.post(f"/api/admin/users/{alice_id}/password", json={})).status_code == 403
            adm_rst = await admin.post(f"/api/admin/users/{alice_id}/password", json={})
            assert adm_rst.status_code == 200
            temp_pw = adm_rst.json()["temporary_password"]
            assert len(temp_pw) == 10
            assert nd["users"]["alice"]["password"] == temp_pw
            assert (await anon.get("/api/auth/me")).status_code == 401


async def test_rate_limits_fire_on_forgot_and_telegram_start(sec_env):
    import ipaddress

    from app import guard

    app = sec_env["app"]
    # Use public (non-RFC-5737) IPs so guard enforces PER_ADDRESS (10 requests per 10 minutes).
    ip1, ip2 = "93.184.216.34", "93.184.216.35"
    assert ipaddress.ip_address(ip1).is_global and ipaddress.ip_address(ip2).is_global
    transport = httpx.ASGITransport(app=app, client=(ip1, 54321))
    async with httpx.AsyncClient(transport=transport, base_url="http://hub.test") as c:
        for _ in range(guard.PER_ADDRESS):
            r = await c.post("/api/auth/password/forgot", json={"identifier": "ghost@mail.test"})
            assert r.status_code == 200
        blocked_forgot = await c.post("/api/auth/password/forgot", json={"identifier": "ghost@mail.test"})
        assert blocked_forgot.status_code == 429

    guard._wrong.clear()
    transport2 = httpx.ASGITransport(app=app, client=(ip2, 54322))
    async with httpx.AsyncClient(transport=transport2, base_url="http://hub.test") as c:
        for _ in range(guard.PER_ADDRESS):
            r = await c.post("/api/auth/telegram/start")
            assert r.status_code == 200
        blocked_tg = await c.post("/api/auth/telegram/start")
        assert blocked_tg.status_code == 429

    # Verify another user on a different IP is NOT globally locked out (even past 30 total starts).
    for idx in range(3, 7):
        ip_n = f"93.184.216.{40 + idx}"
        tr_n = httpx.ASGITransport(app=app, client=(ip_n, 54320 + idx))
        async with httpx.AsyncClient(transport=tr_n, base_url="http://hub.test") as c_n:
            for _ in range(9):
                assert (await c_n.post("/api/auth/telegram/start")).status_code == 200


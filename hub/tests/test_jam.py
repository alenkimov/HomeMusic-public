from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from app.api.telegram_proxy import _FORWARD_REQ_HEADERS
from app.auth import COOKIE, create_session
from app.db import session_scope
from app.main import create_app
from app.models.accounts import User
from app.security import encrypt


@pytest.mark.asyncio
async def test_group_jam_create_join_and_leave(hub_env):
    async with session_scope() as s:
        host = User(nd_username="alice", nd_password_enc=encrypt("secret1"))
        guest = User(nd_username="bob", nd_password_enc=encrypt("secret2"))
        s.add_all([host, guest])
        await s.flush()
        host_token = await create_session(s, host.id)
        guest_token = await create_session(s, guest.id)

    app = create_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        r = await client.post(
            "/api/jam",
            json={"device_id": "device-host-0001"},
            headers={"Cookie": f"{COOKIE}={host_token}"},
        )
        assert r.status_code == 200, r.text
        room = r.json()
        code = room["code"]
        assert room["host_name"] == "alice"

        r_join = await client.post(
            f"/api/jam/{code}/join",
            json={"device_id": "device-guest-0001"},
            headers={"Cookie": f"{COOKIE}={guest_token}"},
        )
        assert r_join.status_code == 200, r_join.text
        joined = r_join.json()
        names = {p["username"] for p in joined["participants"]}
        assert names == {"alice", "bob"}

        r_leave = await client.post(
            f"/api/jam/{code}/leave",
            json={"device_id": "device-guest-0001"},
            headers={"Cookie": f"{COOKIE}={guest_token}"},
        )
        assert r_leave.status_code == 204


def test_telegram_proxy_forwards_account_guard_header():
    assert "x-homemusic-account" in _FORWARD_REQ_HEADERS

"""How long the Hub answers, by kind of question (`app/timings.py`): one kind for every artist, the event stream not
counted, told the costliest first and started over when asked."""

from __future__ import annotations

from app import timings
from tests.test_flow import env as env  # the fixture
from tests.test_flow import src_mp3 as src_mp3  # its file


def test_one_of_many_is_one_kind():
    assert timings.kind_of("GET", "/api/artists/12/discography") == "GET /api/artists/:id/discography"
    assert timings.kind_of("GET", "/api/catalog/album/dz%3A123") == "GET /api/catalog/album/:id"
    assert timings.kind_of("GET", "/api/nd/liked") == "GET /api/nd/liked"


async def test_what_the_app_asks_is_timed_by_kind(env):
    timings.reset()
    c = env["client"]
    for _ in range(3):
        assert (await c.get("/api/auth/me")).status_code == 200
    rows = {r["what"]: r for r in timings.report()["rows"]}
    assert rows["GET /api/auth/me"]["count"] == 3 and rows["GET /api/auth/me"]["avg_kb"] > 0
    assert not any(k.startswith("GET /api/events") for k in rows)
    timings.reset()
    assert timings.report()["rows"] == []

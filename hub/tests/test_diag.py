"""Looking into the Hub from outside (`/api/diag`): only with its token; its state, its logs, read-only queries."""

from __future__ import annotations

import json

from tests.test_flow import env as env  # the fixture
from tests.test_flow import src_mp3 as src_mp3  # its file

TOKEN = {"Authorization": "Bearer diag-secret"}


def _token(monkeypatch, value: str = "diag-secret") -> None:
    from app import config

    monkeypatch.setenv("DIAG_TOKEN", value)
    config.get_settings.cache_clear()


async def test_there_are_no_diagnostics_without_a_token_and_none_for_a_wrong_one(env, monkeypatch):
    c = env["client"]
    _token(monkeypatch, "")
    assert (await c.get("/api/diag/status", headers=TOKEN)).status_code == 404
    _token(monkeypatch)
    assert (await c.get("/api/diag/status")).status_code == 401
    assert (await c.get("/api/diag/status", headers={"Authorization": "Bearer nope"})).status_code == 401
    r = await c.get("/api/diag/status", headers=TOKEN)
    assert r.status_code == 200, r.text
    got = r.json()
    assert got["alembic"] and "tracks" in got["library"] and "trust" in got["tidy"] and "configured" in got["ai"]


async def test_a_query_reads_and_cannot_write(env, monkeypatch):
    c = env["client"]
    _token(monkeypatch)
    r = await c.post("/api/diag/sql", headers=TOKEN, json={"sql": "SELECT 1 AS one, now() AS at, 'x'::bytea AS raw"})
    assert r.status_code == 200, r.text
    got = r.json()
    assert got["columns"] == ["one", "at", "raw"] and got["rows"][0][0] == 1 and got["rows"][0][2] == "<1 bytes>"
    r = await c.post("/api/diag/sql", headers=TOKEN, json={"sql": "SELECT g FROM generate_series(1, 10) g", "limit": 3})
    assert (r.json()["rows"], r.json()["more"]) == ([[1], [2], [3]], True)
    r = await c.post("/api/diag/sql", headers=TOKEN, json={"sql": "DELETE FROM tracks"})
    assert r.status_code == 400 and "read-only" in r.json()["detail"]


async def test_the_logs_of_both_processes_are_read_and_sifted(env, monkeypatch):
    from app.config import get_settings
    from app.logging_setup import log_file

    c = env["client"]
    _token(monkeypatch)
    data = get_settings().data_dir
    lines = {"api": [("2026-11-29T10:00:00+00:00", "INFO", "tidy: 3 proposals found"),
                     ("2026-11-29T10:02:00+00:00", "ERROR", "boom in tidy")],
             "worker": [("2026-11-29T10:01:00+00:00", "WARNING", "tidy: the fuse"),
                        ("2026-11-29T10:03:00+00:00", "INFO", "something else")]}
    for role, recs in lines.items():
        f = log_file(data, role)
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("\n".join(json.dumps({"ts": ts, "level": lv, "logger": "app", "msg": m}) for ts, lv, m in recs) + "\nnot json\n")
    got = (await c.get("/api/diag/logs", headers=TOKEN, params={"level": "WARNING", "contains": "TIDY"})).json()["lines"]
    assert [(r["process"], r["msg"]) for r in got] == [("worker", "tidy: the fuse"), ("api", "boom in tidy")]
    got = (await c.get("/api/diag/logs", headers=TOKEN, params={"process": "api", "lines": 1})).json()["lines"]
    assert [r["msg"] for r in got] == ["boom in tidy"]

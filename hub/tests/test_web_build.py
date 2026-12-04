"""The PWA build id the Hub reports (/healthz web_build): pages reload themselves when it changes."""

from __future__ import annotations

import asyncio
import os
from types import SimpleNamespace

from app.api import system
from tests.test_flow import env as env  # the fixture
from tests.test_flow import src_mp3 as src_mp3  # its file

INDEX = '<!doctype html><html><head><meta charset="UTF-8" />\n    <meta name="hm-build" content="{id}" />\n</head></html>'


def test_web_build_reads_meta(tmp_path):
    (tmp_path / "index.html").write_text(INDEX.format(id="20261019120000123"), encoding="utf-8")
    assert system.web_build(tmp_path) == "20261019120000123"


def test_web_build_follows_a_new_build(tmp_path):
    index = tmp_path / "index.html"
    index.write_text(INDEX.format(id="aaa"), encoding="utf-8")
    assert system.web_build(tmp_path) == "aaa"
    index.write_text(INDEX.format(id="bbbb"), encoding="utf-8")
    st = index.stat()
    os.utime(index, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))  # same-second rewrite on coarse clocks
    assert system.web_build(tmp_path) == "bbbb"


def test_web_build_none_without_build_or_meta(tmp_path):
    assert system.web_build(tmp_path) is None
    (tmp_path / "index.html").write_text("<html><head></head></html>", encoding="utf-8")
    assert system.web_build(tmp_path) is None


def test_healthz_reports_web_build(tmp_path, monkeypatch):
    (tmp_path / "index.html").write_text(INDEX.format(id="b1"), encoding="utf-8")

    async def nd_ok():
        return True

    monkeypatch.setattr(system, "_navidrome_ok", nd_ok)
    monkeypatch.setattr(system, "get_settings", lambda: SimpleNamespace(static_dir=tmp_path))
    out = asyncio.run(system.healthz())
    assert out.ok and out.navidrome and out.web_build == "b1"


async def test_how_long_the_app_took_to_open_is_written_to_the_log(env, caplog):
    import logging

    caplog.set_level(logging.INFO, logger="app.api.system")
    body = {"steps": {"script": 120, "app_on_screen": 5400, "worker": True, "page_from_device": False},
            "slow": [["/assets/index.js", 300, 4800, 386000]]}
    r = await env["client"].post("/api/system/client-startup", json=body)
    assert r.status_code == 200, r.text
    [line] = [x.getMessage() for x in caplog.records if x.getMessage().startswith("opened on")]
    assert '"app_on_screen": 5400' in line and "/assets/index.js" in line


async def test_how_long_pages_took_to_fill_is_written_to_the_log(env, caplog):
    import logging

    caplog.set_level(logging.INFO, logger="app.api.system")
    pages = [{"page": "/artist/:id", "kept": 40, "hub": 2300, "settled": 5100, "slow": [["/api/artists/:id/discography", 4900]]}]
    assert (await env["client"].post("/api/system/client-pages", json={"pages": pages})).status_code == 200
    [line] = [x.getMessage() for x in caplog.records if x.getMessage().startswith("pages on")]
    assert '"/artist/:id"' in line and '"settled": 5100' in line

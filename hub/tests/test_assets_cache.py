"""The app's files under /assets are each build's own, named by a hash of what is in them: kept by the browser for
good (a phone opens the app from them at once, without asking the Hub whether they changed)."""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import ForGood


def test_a_file_of_the_app_is_kept_for_good(tmp_path):
    from fastapi import FastAPI

    (tmp_path / "index-abc123.js").write_text("console.log(1)")
    app = FastAPI()
    app.mount("/assets", ForGood(directory=tmp_path), name="assets")
    with TestClient(app) as c:
        r = c.get("/assets/index-abc123.js")
        assert r.status_code == 200 and r.headers["cache-control"] == "public, max-age=31536000, immutable"
        assert "cache-control" not in c.get("/assets/missing.js").headers

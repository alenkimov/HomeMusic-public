"""The Hub's answers say what their time went to (`app.timings`): the database's part is counted, with the slowest
statement."""

from __future__ import annotations

from tests.test_plays import env as env  # the fixture


async def test_an_answer_counts_its_time_in_the_database(env):
    from app import timings

    timings.reset()
    await env["client"].get("/api/tags")
    row = next(r for r in timings.report()["rows"] if r["what"] == "GET /api/tags")
    assert row["worst_sql"].startswith("SELECT") and 0 < row["worst_sql_ms"] / 1000 <= row["db_s"] + 0.01 <= row["total_s"] + 0.02, row

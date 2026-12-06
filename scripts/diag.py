#!/usr/bin/env python3
"""Looking into a running Hub from outside (its `/api/diag` endpoints, `hub/app/api/diag.py`; the reports are made
in `hub/app/diag.py`).

The address and the token are read from `.env.dev` at the root of the repository (or the environment):
`DIAG_URL` — the Hub's public address (https://…), `DIAG_TOKEN` — the server's `DIAG_TOKEN`. Neither is printed.

    python3 scripts/diag.py status
    python3 scripts/diag.py sql "SELECT kind, state, count(*) FROM tidy_proposals GROUP BY 1, 2"
    python3 scripts/diag.py logs --level WARNING --contains tidy --lines 100 [--process api|worker] [--since 60]
    python3 scripts/diag.py scan          # a look-through of «Наведение порядка» queued
    python3 scripts/diag.py timings       # how long the Hub answers, by kind of question (--reset: from now on)
    python3 scripts/diag.py revert 123    # a proposal taken back; revert-run 7: all a look-through did by itself
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _env() -> tuple[str, str]:
    values = dict(os.environ)
    env = ROOT / ".env.dev"
    if env.is_file():
        for line in env.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                values.setdefault(k.strip(), v.strip())
    url, token = values.get("DIAG_URL", "").rstrip("/"), values.get("DIAG_TOKEN", "")
    if not url or not token:
        sys.exit("DIAG_URL и DIAG_TOKEN не заданы (.env.dev в корне репозитория)")
    return url, token


def _call(method: str, path: str, body: dict | None = None) -> object:
    url, token = _env()
    req = urllib.request.Request(f"{url}/api/diag{path}", method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json",
                                          "User-Agent": "homemusic-diag"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        sys.exit(f"HTTP {e.code}: {e.read().decode(errors='replace')[:2000]}")


def _table(columns: list[str], rows: list[list[object]]) -> str:
    cells = [[("" if v is None else json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else str(v))[:120]
              for v in row] for row in rows]
    widths = [max([len(c)] + [len(r[i]) for r in cells]) for i, c in enumerate(columns)]
    line = lambda vals: " | ".join(v.ljust(w) for v, w in zip(vals, widths, strict=True))  # noqa: E731
    return "\n".join([line(columns), "-+-".join("-" * w for w in widths), *(line(r) for r in cells)])


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    q = sub.add_parser("sql")
    q.add_argument("query")
    q.add_argument("--limit", type=int, default=500)
    q.add_argument("--json", action="store_true")
    lg = sub.add_parser("logs")
    lg.add_argument("--process", default="both", choices=["both", "api", "worker", "all"])
    lg.add_argument("--level", default="INFO", choices=["DEBUG", "INFO", "WARNING", "ERROR"])
    lg.add_argument("--contains")
    lg.add_argument("--lines", type=int, default=200)
    lg.add_argument("--since", type=int, help="minutes")
    rc = sub.add_parser("releases-compare", help="why two copies of a release are one or two")
    rc.add_argument("a")
    rc.add_argument("b")
    sub.add_parser("scan")
    tm = sub.add_parser("timings", help="how long the Hub answers, by kind of question, the costliest first")
    tm.add_argument("--reset", action="store_true", help="and count from now on")
    tm.add_argument("--limit", type=int, default=40)
    rv = sub.add_parser("revert", help="take back a proposal of «Наведение порядка» by its id")
    rv.add_argument("proposal_id", type=int)
    rv.add_argument("--reopen", action="store_true", help="and ask it again")
    rr = sub.add_parser("revert-run", help="take back all a look-through did by itself")
    rr.add_argument("run_id", type=int)
    a = ap.parse_args()

    if a.cmd == "status":
        print(json.dumps(_call("GET", "/status"), ensure_ascii=False, indent=1))
    elif a.cmd == "sql":
        got = _call("POST", "/sql", {"sql": a.query, "limit": a.limit})
        if a.json:
            print(json.dumps(got, ensure_ascii=False, indent=1))
        else:
            print(_table(got["columns"], got["rows"]) if got["columns"] else "(no rows)")
            if got["more"]:
                print(f"… more than {a.limit} rows")
    elif a.cmd == "logs":
        params = [f"process={a.process}", f"level={a.level}", f"lines={a.lines}"]
        if a.contains:
            params.append("contains=" + urllib.parse.quote(a.contains))
        if a.since:
            params.append(f"since_minutes={a.since}")
        got = _call("GET", "/logs?" + "&".join(params))
        for r in got["lines"]:
            extra = f"\n{r['exc']}" if r.get("exc") else ""
            print(f"{r.get('ts', '')[:19]} {r.get('process', '')[:6]:6} {r.get('level', ''):7} {r.get('logger', '')}: {r.get('msg', '')}{extra}")
    elif a.cmd == "timings":
        got = _call("GET", f"/timings?limit={a.limit}" + ("&reset=true" if a.reset else ""))
        print("since", got["since"])
        cols = ["what", "count", "total_s", "db_s", "nd_s", "median_ms", "p95_ms", "max_ms", "avg_kb"]
        print(_table(cols, [[r.get(c) for c in cols] for r in got["rows"]]))
        for r in got["rows"]:
            if r.get("phases"):
                print(f"\n{r['what']}: steps, all told: " + ", ".join(f"{n} {s} s" for n, s in r["phases"].items()))
            if r.get("worst_sql_ms", 0) >= 300:
                print(f"\n{r['what']}: the slowest statement {r['worst_sql_ms']} ms\n  {r['worst_sql']}")
    elif a.cmd == "releases-compare":
        print(json.dumps(_call("GET", "/releases/compare?a=" + urllib.parse.quote(a.a) + "&b=" + urllib.parse.quote(a.b)),
                         ensure_ascii=False, indent=1))
    elif a.cmd == "scan":
        print(json.dumps(_call("POST", "/tidy/scan"), ensure_ascii=False))
    elif a.cmd == "revert":
        print(json.dumps(_call("POST", f"/tidy/revert/{a.proposal_id}" + ("?reopen=true" if a.reopen else "")), ensure_ascii=False))
    elif a.cmd == "revert-run":
        print(json.dumps(_call("POST", f"/tidy/revert-run/{a.run_id}"), ensure_ascii=False))


if __name__ == "__main__":
    main()

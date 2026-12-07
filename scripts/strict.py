"""What the code may not grow: counts of the ways to hide a problem, held against `scripts/strict-baseline.json`.

    python3 scripts/strict.py           count and compare (`scripts/verify.sh` runs it)
    python3 scripts/strict.py --lower   write the counts that went down into the baseline

A count above its baseline fails with what to do instead. A count below it fails too until `--lower` writes it: a
cleanup is kept, not given back later. The baseline is raised only by hand, and the report of that change says so."""

from __future__ import annotations

import ast
import json
import re
import shutil
import subprocess
import sys
from collections.abc import Callable, Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASELINE = ROOT / "scripts" / "strict-baseline.json"
BIG = 800  # lines of a source file

PY_CODE = [ROOT / "hub" / "app", ROOT / "embedder" / "app"]
PY_ALL = [*PY_CODE, ROOT / "hub" / "tests", ROOT / "hub" / "migrations", ROOT / "embedder" / "tests"]
WEB = ROOT / "web" / "src"


def py_files(roots: list[Path]) -> Iterator[Path]:
    for root in roots:
        yield from (p for p in sorted(root.rglob("*.py")) if not p.name.endswith("_pb2.py"))


def web_files() -> Iterator[Path]:
    yield from (p for p in sorted(WEB.rglob("*.ts*")) if p.suffix in (".ts", ".tsx") and p.name != "schema.gen.ts")


def grep(files: Iterator[Path], pattern: str) -> int:
    rx = re.compile(pattern)
    return sum(len(rx.findall(p.read_text(encoding="utf-8"))) for p in files)


def py_any() -> int:
    """`Any` written in the code (its imports aside)."""
    n = 0
    for p in py_files(PY_CODE):
        n += sum((isinstance(x, ast.Name) and x.id == "Any") or (isinstance(x, ast.Attribute) and x.attr == "Any")
                 for x in ast.walk(ast.parse(p.read_text(encoding="utf-8"))))
    return n


def _broad(handler: ast.ExceptHandler) -> bool:
    names = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
    return handler.type is None or any(isinstance(t, ast.Name) and t.id in ("Exception", "BaseException") for t in names)


def py_excepts() -> tuple[int, int]:
    """Handlers of any error at all, and handlers that drop what they caught (`pass` / `...` / `continue`)."""
    broad = silent = 0
    for p in py_files(PY_CODE):
        for h in (x for x in ast.walk(ast.parse(p.read_text(encoding="utf-8"))) if isinstance(x, ast.ExceptHandler)):
            broad += _broad(h)
            silent += len(h.body) == 1 and (isinstance(h.body[0], ast.Pass | ast.Continue) or (isinstance(
                h.body[0], ast.Expr) and isinstance(h.body[0].value, ast.Constant) and h.body[0].value.value is ...))
    return broad, silent


def _module(path: Path, root: Path) -> str:
    parts = path.relative_to(root.parent).with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def py_imports() -> tuple[int, int]:
    """The Hub's imports of its own modules made inside functions, and its modules in import cycles (any import,
    those inside functions too: they are the ones that hide a cycle)."""
    root = ROOT / "hub" / "app"
    modules = {_module(p, root): p for p in py_files([root])}
    graph: dict[str, set[str]] = {m: set() for m in modules}
    local = 0
    for name, path in modules.items():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        inside = {id(n) for f in ast.walk(tree) if isinstance(f, ast.FunctionDef | ast.AsyncFunctionDef)
                  for n in ast.walk(f) if n is not f}
        for node in ast.walk(tree):
            targets: list[str] = []
            if isinstance(node, ast.Import):
                targets = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                targets = [node.module, *(f"{node.module}.{a.name}" for a in node.names)]
            hits = {t for t in targets if t in modules and t != name}
            graph[name] |= hits
            local += bool(hits) and id(node) in inside
    return local, sum(len(c) for c in _cycles(graph))


def py_lazy_imports() -> int:
    """Imports of the stdlib and other packages made inside the Hub's functions: a package loaded only when a rare
    path needs it (a heavy one the Hub does not load at start), not an import put where it is first used."""
    n = 0
    for path in py_files([ROOT / "hub" / "app"]):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        n += len({id(x) for f in ast.walk(tree) if isinstance(f, ast.FunctionDef | ast.AsyncFunctionDef)
                  for x in ast.walk(f) if isinstance(x, ast.Import) or (
                      isinstance(x, ast.ImportFrom) and not x.level and x.module and not x.module.startswith("app"))})
    return n


def _cycles(graph: dict[str, set[str]]) -> list[list[str]]:
    """Strongly connected components of more than one module (Tarjan, without recursion)."""
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    stack: list[str] = []
    on: set[str] = set()
    out: list[list[str]] = []
    for start in graph:
        if start in index:
            continue
        work = [(start, iter(sorted(graph[start])))]
        index[start] = low[start] = len(index)
        stack.append(start)
        on.add(start)
        while work:
            node, edges = work[-1]
            nxt = next(edges, None)
            if nxt is not None:
                if nxt not in index:
                    index[nxt] = low[nxt] = len(index)
                    stack.append(nxt)
                    on.add(nxt)
                    work.append((nxt, iter(sorted(graph[nxt]))))
                elif nxt in on:
                    low[node] = min(low[node], index[nxt])
                continue
            work.pop()
            if work:
                low[work[-1][0]] = min(low[work[-1][0]], low[node])
            if low[node] == index[node]:
                comp = []
                while True:
                    m = stack.pop()
                    on.discard(m)
                    comp.append(m)
                    if m == node:
                        break
                if len(comp) > 1:
                    out.append(comp)
    return out


def py_domain_api() -> int:
    """Imports of `app.api` by the Hub's own modules outside it (`app.main` puts the routers together): the domain
    does not lean on the routers."""
    root = ROOT / "hub" / "app"
    n = 0
    for p in py_files([root]):
        if p.is_relative_to(root / "api") or p == root / "main.py":
            continue
        for node in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and node.module and not node.level:
                n += node.module == "app.api" or node.module.startswith("app.api.")
            elif isinstance(node, ast.Import):
                n += sum(a.name == "app.api" or a.name.startswith("app.api.") for a in node.names)
    return n


STATEMENTS = {"select", "update", "delete", "insert", "text", "exists", "union", "union_all"}


def py_router_queries() -> int:
    """The SQL statements the routers build themselves (`select(…)`, `update(…)`…, of `sqlalchemy` and its
    PostgreSQL dialect): a router takes the request, calls the domain and answers; what to read and write is the
    domain's."""
    n = 0
    for p in py_files([ROOT / "hub" / "app" / "api"]):
        tree = ast.parse(p.read_text(encoding="utf-8"))
        names = {a.asname or a.name for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.module
                 in ("sqlalchemy", "sqlalchemy.dialects.postgresql") for a in node.names if a.name in STATEMENTS}
        n += sum(isinstance(c, ast.Call) and isinstance(c.func, ast.Name) and c.func.id in names for c in ast.walk(tree))
    return n


def big_excess() -> int:
    """Lines past `BIG` in the source files that have more."""
    files = [*py_files(PY_CODE), *web_files()]
    return sum(max(0, len(p.read_text(encoding="utf-8").splitlines()) - BIG) for p in files)


def tool(cmd: list[str], cwd: Path, pattern: str) -> int:
    resolved = [shutil.which(cmd[0]) or cmd[0], *cmd[1:]]
    run = subprocess.run(resolved, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
    return len(re.findall(pattern, run.stdout + run.stderr, re.M))


RUFF = ["uv", "run", "--no-sync", "ruff", "check", ".", "--output-format", "concise"]
TY = ["uv", "run", "--no-sync", "ty", "check", "--output-format", "concise"]
LINE = r"^\S+:\d+:\d+: "

# name -> (how it is counted, what to do when it grows)
CHECKS: dict[str, tuple[Callable[[], int], str]] = {
    "py.suppressions": (lambda: grep(py_files(PY_ALL), r"#\s*noqa|#\s*type:\s*ignore|#\s*pragma:\s*no cover"),
                        "a `# noqa` / `# type: ignore` / `# pragma: no cover` was added: fix what the tool found "
                        "instead of silencing it"),
    "py.any": (py_any, "`Any` was added: give the data its type (parse JSON, rows and answers into a model at the "
                       "border); only data with no shape by nature stays free, as before"),
    "py.cast": (lambda: grep(py_files(PY_CODE), r"\bcast\("), "a `cast` was added: narrow the type where the value "
                                                              "comes from, do not assert it"),
    "py.broad_except": (lambda: py_excepts()[0], "an `except Exception` was added: catch the errors that can happen "
                                                 "there by name, or let the error through to the one who can act"),
    "py.silent_except": (lambda: py_excepts()[1], "an error is caught and dropped (`pass`): handle it or let it "
                                                  "through; a fallback must not hide a bug"),
    "py.sql_text": (lambda: grep(py_files(PY_CODE), r"\btext\("), "SQL was written as text: write it with "
                                                                 "SQLAlchemy expressions"),
    "py.local_imports": (lambda: py_imports()[0], "an import of the Hub's own module was put inside a function: "
                                                  "import at the top; a cycle that forbids it is to be cut, not hidden"),
    "py.lazy_imports": (py_lazy_imports, "a package was imported inside a function: import it at the top; only a "
                                         "heavy package the Hub does not load at start and a rare path needs is lazy"),
    "py.cycle_modules": (lambda: py_imports()[1], "an import cycle grew: a module of the domain does not import "
                                                  "`app.api`, and two modules do not import each other"),
    "py.domain_imports_api": (py_domain_api, "a module of the domain imports `app.api`: what both need lives in the "
                                             "domain (logic, the shapes it works with), the router imports it"),
    "py.router_queries": (py_router_queries, "a router builds an SQL statement: what is read or written goes to the "
                                             "domain's module, the router calls it"),
    "big.excess_lines": (big_excess, f"a source file grew past {BIG} lines: split it by what its parts are about"),
    "ts.suppressions": (lambda: grep(web_files(), r"(?:eslint|oxlint)-disable|@ts-ignore|@ts-expect-error|@ts-nocheck"),
                        "a lint or type suppression was added: fix what the tool found instead of silencing it"),
    "ts.any": (lambda: grep(web_files(), r":\s*any\b|\bas any\b|<any>|\bany\[\]|as unknown as"),
               "`any` or a double cast was added: type the value (generated API types, a narrowing check)"),
    "ts.empty_catch": (lambda: grep(web_files(), r"\.catch\(\s*\(\)\s*=>\s*(?:\{\s*\}|undefined|null)\s*\)|"
                                                 r"catch\s*(?:\(\s*\w*\s*\))?\s*\{\s*\}"),
                       "an error is caught and dropped: show it, handle it, or let it through"),
    "hub.ruff": (lambda: tool(RUFF, ROOT / "hub", LINE), "ruff found a new problem in the Hub: fix it (no `noqa`)"),
    "hub.ty": (lambda: tool(TY, ROOT / "hub", LINE), "ty found a new problem in the Hub: fix the types (no "
                                                     "`type: ignore`, no `cast`)"),
    "embedder.ruff": (lambda: tool(RUFF, ROOT / "embedder", LINE), "ruff found a new problem in the embedder: fix it"),
    "embedder.ty": (lambda: tool(TY, ROOT / "embedder", LINE), "ty found a new problem in the embedder: fix the types"),
    "web.oxlint": (lambda: tool(["npx", "--no-install", "oxlint", "--type-aware", "-f", "unix", "src"], ROOT / "web",
                                LINE), "oxlint found a new problem in the web: fix it (no `oxlint-disable`)"),
}


def main() -> int:
    lower = "--lower" in sys.argv[1:]
    base: dict[str, int] = json.loads(BASELINE.read_text()) if BASELINE.exists() else {}
    now = {name: count() for name, (count, _) in CHECKS.items()}
    failed = False
    for name, (_, fix) in CHECKS.items():
        was, got = base.get(name), now[name]
        if was is None or got > was:
            failed = True
            print(f"FAIL {name}: {got} > {was}: {fix}. The baseline is not raised for it.")
        elif got < was and not lower:
            failed = True
            print(f"LOWER {name}: {got} < {was}. Keep the cleanup: python3 scripts/strict.py --lower")
        else:
            print(f"ok   {name}: {got}" + (f" (was {was})" if got != was else ""))
    if lower:
        BASELINE.write_text(json.dumps({k: min(v, base.get(k, v)) for k, v in now.items()}, indent=2) + "\n")
        print(f"written: {BASELINE.relative_to(ROOT)}")
        return 0 if not any(base.get(k) is None or v > base[k] for k, v in now.items()) else 1
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

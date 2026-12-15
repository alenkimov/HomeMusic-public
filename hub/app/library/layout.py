"""Where the library lies on disk: safe path components and file naming, moving files there, and the lock every
edit of the library holds."""

from __future__ import annotations

import os
import re
import shutil
from pathlib import Path, PurePosixPath

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings

_INVALID_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
_WHITESPACE = re.compile(r"\s+")
_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def sanitize_component(s: str | None, max_len: int = 120) -> str:
    """Make a single path component safe on Windows/Linux/macOS file systems.

    Replaces `<>:"/\\|?*` and control chars with `_`, collapses whitespace, strips leading and trailing
    dots/spaces, avoids reserved device names and never returns an empty string. Unicode (Cyrillic) is kept.
    """
    s = _INVALID_CHARS.sub("_", s or "")
    s = _WHITESPACE.sub(" ", s).strip()
    if len(s) > max_len:
        s = s[:max_len]
    # leading dots would make a hidden file/dir (Navidrome skips those), trailing ones are invalid on Windows
    s = s.rstrip(". ").lstrip(". ")
    if s in {"", ".", ".."}:
        return "_"
    # "CON", "con.txt", "COM1 " are all reserved on Windows
    if s.split(".", 1)[0].rstrip(" ").upper() in _RESERVED:
        s = "_" + s
    return s


def track_filename(disc_no: int | None, track_no: int | None, title: str, ext: str) -> str:
    """`{Disc}-{NN} - {Title}.{ext}`; disc defaults to 1, missing track number to 0."""
    ext = ext.lstrip(".").lower() or "bin"
    stem = f"{disc_no or 1}-{(track_no or 0):02d} - {sanitize_component(title, max_len=150)}"
    return f"{stem}.{ext}"


def album_dirname(year: int | None, album: str) -> str:
    """`{Year} - {Album}`, or just `{Album}` when the year is unknown."""
    name = f"{year} - {album}" if year else album
    return sanitize_component(name)


def _split_ext(name: str) -> tuple[str, str]:
    p = PurePosixPath(name)
    suffix = p.suffix
    if suffix and len(suffix) <= 6 and p.stem:
        return name[: -len(suffix)], suffix
    return name, ""


def same_file(first: Path, second: Path) -> bool:
    """Compare existing files using the library filesystem's actual identity rules."""
    try:
        return first.samefile(second)
    except (OSError, ValueError):
        return False


def unique_path(dir: Path, name: str) -> Path:
    """`dir/name`, or `dir/stem (2).ext`, `dir/stem (3).ext`, ... if the name is already taken."""
    candidate = dir / name
    if not candidate.exists():
        return candidate
    stem, ext = _split_ext(name)
    n = 2
    while True:
        candidate = dir / f"{stem} ({n}){ext}"
        if not candidate.exists():
            return candidate
        n += 1


def version_suffixed(name: str, suffix: str | int) -> str:
    """Name for a new version placed next to a locked file.

    `version_suffixed("01-03 - Title.mp3", 2)` -> `"01-03 - Title [v2].mp3"`;
    a string suffix is used as is: `version_suffixed("a.mp3", "clean")` -> `"a [clean].mp3"`.
    """
    label = f"v{suffix}" if isinstance(suffix, int) else sanitize_component(str(suffix).strip("[] "), max_len=40)
    stem, ext = _split_ext(name)
    return f"{stem} [{label}]{ext}"


def next_version_path(path: Path) -> Path:
    """First free `stem [vN].ext` (N >= 2) next to `path`."""
    n = 2
    while True:
        candidate = path.with_name(version_suffixed(path.name, n))
        if not candidate.exists():
            return candidate
        n += 1


LIBRARY_LOCK = 7013427


async def lock_library(s: AsyncSession) -> None:
    """One import / library edit at a time — they touch the same folders and album rows — held by the transaction
    that makes it until it ends (it is not let go before: what the edit wrote stays locked till then as well).

    Not a lock of the process let go at the end of its block: the rows written under it were locked on till commit,
    so the next edit took the lock and waited on those rows, while the first one, in the same transaction, waited
    for the lock — out of sight of the database, forever. Here every wait is the database's, and a circle of them is
    broken by it with an error."""
    await s.execute(select(func.pg_advisory_xact_lock(LIBRARY_LOCK)))


def library_abs(rel: str | PurePosixPath) -> Path:
    return get_settings().library_dir / Path(*PurePosixPath(rel).parts)


def canonical_relpath(rel: str | PurePosixPath, *, root: Path | None = None) -> str:
    """Resolve each existing component of `rel` to its actual on-disk casing (prevents NTFS/Linux case drift)."""
    cur = root if root is not None else get_settings().library_dir
    resolved: list[str] = []
    for part in PurePosixPath(rel).parts:
        chosen = part
        if cur.is_dir():
            try:
                entries = list(os.scandir(cur))
            except OSError:
                entries = []
            names = {e.name for e in entries}
            if part not in names:
                folded = part.casefold()
                hit = next((e.name for e in entries if e.name.casefold() == folded), None)
                if hit is not None:
                    chosen = hit
        resolved.append(chosen)
        cur = cur / chosen
    return PurePosixPath(*resolved).as_posix()


def move_file(src: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.replace(src, dest)
    except OSError:
        shutil.move(str(src), str(dest))


def remove_empty_dirs(start: Path) -> None:
    root = get_settings().library_dir.resolve()
    d = start
    while d.resolve() != root and d.is_dir():
        leftovers = [p for p in d.iterdir() if p.name not in ("cover.jpg", ".cover.jpg.part")]
        if leftovers:
            return
        shutil.rmtree(d, ignore_errors=True)
        d = d.parent

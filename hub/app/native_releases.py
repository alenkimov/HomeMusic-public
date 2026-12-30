"""Shared helpers for native companion app distribution (Android APK, iOS IPA, Windows EXE)."""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass
from pathlib import Path

from app import version as hub_version

_VER_RE = re.compile(r"^(\d{4})\.(\d{1,2})\.(\d+)$")


@dataclass(frozen=True)
class FileProbe:
    exists: bool
    size_bytes: int | None


def version_code_from_name(vname: str) -> int:
    """Convert `YYYY.M.N` release name into a monotonic integer build code (`1` if invalid)."""
    m = _VER_RE.match(vname.strip())
    if not m:
        return 1
    return int(m.group(1)) * 100000 + int(m.group(2)) * 1000 + int(m.group(3))


def _read_meta_sync(meta_file: Path) -> dict[str, object]:
    if not meta_file.is_file():
        return {}
    try:
        parsed = json.loads(meta_file.read_text(encoding="utf-8"))
        return parsed if isinstance(parsed, dict) else {}
    except (OSError, ValueError):
        return {}


def _probe_release_sync(folder: Path, paths: tuple[Path, ...]) -> tuple[list[FileProbe], dict[str, object]]:
    probes: list[FileProbe] = []
    any_exists = False
    for path in paths:
        if not path.is_file():
            probes.append(FileProbe(exists=False, size_bytes=None))
            continue
        any_exists = True
        try:
            size: int | None = path.stat().st_size
        except OSError:
            size = None
        probes.append(FileProbe(exists=True, size_bytes=size))
    meta = _read_meta_sync(folder / "meta.json") if any_exists else {}
    return probes, meta


async def probe_release(folder: Path, *paths: Path) -> tuple[list[FileProbe], dict[str, object]]:
    """Probe artifact files (`is_file`, `st_size`) and read `meta.json` off the event loop."""
    return await asyncio.to_thread(_probe_release_sync, folder, paths)


async def file_exists(path: Path) -> bool:
    return await asyncio.to_thread(path.is_file)


def _pick_existing_sync(paths: tuple[Path, ...]) -> Path | None:
    for path in paths:
        if path.is_file():
            return path
    return None


async def pick_existing(*paths: Path) -> Path | None:
    return await asyncio.to_thread(_pick_existing_sync, paths)


def _read_lines_sync(path: Path) -> list[str]:
    if not path.is_file():
        return []
    return path.read_text(encoding="utf-8").splitlines()


async def read_lines(path: Path) -> list[str]:
    return await asyncio.to_thread(_read_lines_sync, path)


def meta_str(meta: dict[str, object], key: str) -> str | None:
    raw = meta.get(key)
    return raw if isinstance(raw, str) and raw else None


def resolve_version(meta: dict[str, object]) -> tuple[str, int]:
    """Resolve `(version_name, version_code)` from `meta.json`, falling back to `hub_version`."""
    cur_ver = hub_version.version()
    cur_code = version_code_from_name(cur_ver)
    v_name = meta_str(meta, "version_name") or cur_ver
    raw_code = meta.get("version_code")
    v_code = raw_code if isinstance(raw_code, int) and not isinstance(raw_code, bool) else cur_code
    return v_name, v_code

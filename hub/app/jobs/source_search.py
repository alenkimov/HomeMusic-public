"""One source asked for a track: its answers ranked by how well they fit the query, the best of them looked at
closer; and how many of a source's best are tried."""

from __future__ import annotations

import asyncio
import logging

from app import db
from app.catalog.clean_editions import known_censored_isrcs
from app.config import get_settings
from app.errors import EXTERNAL_ERRORS, explain
from app.matching.normalize import clean_isrc
from app.matching.select import (
    needs_uncensored,
    rank_candidates,
    uploaded_in_time,
)
from app.providers.base import Candidate, ProviderError, TrackQuery

log = logging.getLogger(__name__)


MAX_TRIES_PER_PROVIDER = 3


# a source of files as a service of `app.errors` (whose words say who failed)
PROVIDER_SERVICES = {"ytdlp": "youtube", "yt_reupload": "youtube", "hitmos_fm": "hitmos_fm"}


async def _annotate_known_censored(cands: list[Candidate]) -> list[Candidate]:
    """Mark candidates whose ISRC is in `catalog_clean_isrcs` / `track_isrcs(censored=True)` as `explicit=False`."""
    codes = {
        code for c in cands
        if c.explicit is not False and isinstance(raw := c.extra.get("isrc"), str) and (code := clean_isrc(raw))
    }
    if not codes or db._sessionmaker is None:
        return cands
    async with db.session_scope() as s:
        censored = await known_censored_isrcs(s, codes)
    if not censored:
        return cands
    return [
        c.model_copy(update={"explicit": False})
        if c.explicit is not False and isinstance(raw := c.extra.get("isrc"), str) and clean_isrc(raw) in censored
        else c
        for c in cands
    ]


async def search_provider(p, q: TrackQuery, item_id: int, *, limit: int = 15,
                          enrich_top_n: int | None = None) -> tuple[list[Candidate], str | None]:
    """Search one provider, rank its results and enrich the top ones (hitmoz: Explicit, real bitrate).
    Listening asks for fewer results and enrichments (`limit`, `enrich_top_n`): it has to start fast.
    Files uploaded after the source's cutoff (`sources.uploaded_before`) are dropped."""
    cfg = get_settings().cfg.matching
    cutoffs = get_settings().cfg.sources.uploaded_before
    n_enrich = cfg.enrich_top_n if enrich_top_n is None else enrich_top_n
    try:
        raw = await p.search(q, limit=limit)
    except ProviderError as e:
        return [], f"{p.name}: {e}"
    except (*EXTERNAL_ERRORS, ValueError, RuntimeError) as e:
        log.warning("provider %s search failed: %r", p.name, e, extra={"item_id": item_id})
        return [], str(explain(e, PROVIDER_SERVICES.get(p.name, p.name)))
    eligible = await _annotate_known_censored([c for c in raw if uploaded_in_time(c, cutoffs)])
    ranked = rank_candidates(q, eligible, cfg)
    if ranked and n_enrich:
        top = ranked[:n_enrich]
        guard = needs_uncensored(q)
        pending = [
            (
                idx,
                c.model_copy(update={"extra": {**c.extra, "need_explicit": True}})
                if (
                    p.name == "hitmoz"
                    and guard
                    and c.explicit is None
                    and (c.upload_date is None or c.upload_date >= cfg.original_before)
                )
                else c,
            )
            for idx, c in enumerate(top)
            if not c.enriched
        ]
        if pending:
            enriched = await asyncio.gather(*(p.enrich(req_c) for _, req_c in pending), return_exceptions=True)
            changed = False
            for (idx, _), res in zip(pending, enriched, strict=True):
                if isinstance(res, Candidate):
                    prev = top[idx]
                    top[idx] = res
                    if (
                        res.upload_date != prev.upload_date
                        or res.explicit != prev.explicit
                        or res.bitrate_kbps != prev.bitrate_kbps
                        or res.duration_s != prev.duration_s
                        or res.title != prev.title
                        or res.artist != prev.artist
                        or res.extra.get("isrc") != prev.extra.get("isrc")
                        or res.extra.get("version") != prev.extra.get("version")
                    ):
                        changed = True
            if changed:
                top = await _annotate_known_censored([c for c in top if uploaded_in_time(c, cutoffs)])
                # the track page may tell the upload date the search didn't
                ranked = rank_candidates(q, top + ranked[n_enrich:], cfg)
            else:
                ranked = top + ranked[n_enrich:]
    return ranked, None

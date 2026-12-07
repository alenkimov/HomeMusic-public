"""One source asked for a track: its answers ranked by how well they fit the query, the best of them looked at
closer; and how many of a source's best are tried."""

from __future__ import annotations

import asyncio
import logging

from app.config import get_settings
from app.errors import EXTERNAL_ERRORS, explain
from app.matching.select import (
    rank_candidates,
    uploaded_in_time,
)
from app.providers.base import Candidate, ProviderError, TrackQuery

log = logging.getLogger(__name__)


MAX_TRIES_PER_PROVIDER = 3


# a source of files as a service of `app.errors` (whose words say who failed)
PROVIDER_SERVICES = {"ytdlp": "youtube", "yt_reupload": "youtube", "hitmos_fm": "hitmos_fm"}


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
    ranked = rank_candidates(q, [c for c in raw if uploaded_in_time(c, cutoffs)], cfg)
    if ranked and n_enrich:
        top = ranked[:n_enrich]
        enriched = await asyncio.gather(*(p.enrich(c) for c in top), return_exceptions=True)
        top = [e if isinstance(e, Candidate) else c for c, e in zip(top, enriched, strict=True)]
        # the track page may tell the upload date the search didn't
        ranked = rank_candidates(q, [c for c in top if uploaded_in_time(c, cutoffs)] + ranked[n_enrich:], cfg)
    return ranked, None

"""PostgreSQL schema of the Hub, a module for each part of the domain."""

from app.models import (
    accounts,
    artists,
    catalog,
    downloads,
    enrichment,
    imports,
    integrations,
    library,
    lyrics,
    mixes,
    outbound,
    playlists,
    plays,
    releases,
    system,
    tags,
    tidy,
)

# every table is in `base.Base.metadata` once these are imported: the migrations and the mappers need all of them
TABLE_MODULES = (accounts, artists, catalog, downloads, enrichment, imports, integrations, library, lyrics, mixes,
                 outbound, playlists, plays, releases, system, tags, tidy)

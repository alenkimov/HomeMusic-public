"""Public iTunes lookup for evidence about an edition."""

from urllib.parse import urlencode

from app.catalog.cache import cached
from app.matching.normalize import normalize_artist, normalize_title
from app.net import make_client

BASE = "https://itunes.apple.com"
TTL_S = 7 * 86400


async def editions(artist: str, album: str, tracks: int, upc: str | None = None) -> list[dict]:
    async def read() -> list[dict]:
        async with make_client(timeout=7) as client:
            async def get(path: str, **params: str | int) -> list[dict]:
                reply = await client.get(f"{BASE}/{path}", params={"country": "US", **params})
                reply.raise_for_status()
                return reply.json().get("results") or []

            if upc:
                found = await get("lookup", upc=upc, entity="song")
                if found and found[0].get("trackCount") == tracks:
                    return [{"rows": found, "upc": upc}]
            title = normalize_title(album).text
            found = await get("search", term=f"{artist} {title}", entity="album", limit=20)
            ids = [row["collectionId"] for row in found if row.get("collectionId")
                   and tracks <= (row.get("trackCount") or 0) <= tracks + 3
                   and normalize_artist(row.get("artistName")).text == normalize_artist(artist).text
                   and normalize_title(row.get("collectionName")).text == title]
            return [{"rows": await get("lookup", id=ident, entity="song")} for ident in dict.fromkeys(ids[:4])]

    key = urlencode({"artist": artist, "album": album, "tracks": tracks, "upc": upc or ""})
    return await cached(f"itunes:editions:v1:{key}", TTL_S, read)

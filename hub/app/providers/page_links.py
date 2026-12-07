"""A track's page on a source, given by its link (hitmoz, hitmos.fm, YouTube, SoundCloud), as a file to download."""

from __future__ import annotations

import re

from fastapi import HTTPException

from app.errors import EXTERNAL_ERRORS
from app.providers.base import Candidate, TrackQuery
from app.services import svc

HITMOZ_SONG = re.compile(r"https?://[^/]*hitm[a-z]*\.[a-z]+/song/(\d+)", re.I)
HITMOS_FM_SONG = re.compile(r"https?://[^/]*hitmos\.fm/song/([\w-]+)", re.I)
YOUTUBE = re.compile(r"(?:youtube\.com/(?:watch\?v=|shorts/)|youtu\.be/|music\.youtube\.com/watch\?v=)([\w-]{11})", re.I)
SOUNDCLOUD = re.compile(r"^https?://(?:www\.|m\.)?soundcloud\.com/([\w-]+/[\w-]+)/?(?:[?#].*)?$", re.I)


async def candidate_from_url(url: str, q: TrackQuery) -> Candidate:
    url = url.strip()
    if m := HITMOS_FM_SONG.search(url):
        cand = Candidate(provider="hitmos_fm", provider_id=m.group(1), artist=q.artist, title=q.title, page_url=url)
    elif m := HITMOZ_SONG.search(url):
        cand = Candidate(provider="hitmoz", provider_id=m.group(1), artist=q.artist, title=q.title, page_url=url)
    elif m := YOUTUBE.search(url):
        cand = Candidate(provider="ytdlp", provider_id=m.group(1), artist=q.artist, title=q.title,
                         page_url=f"https://www.youtube.com/watch?v={m.group(1)}")
    elif m := SOUNDCLOUD.search(url):
        # the numeric track id comes with `enrich`; the id is a part of the downloaded file's name
        cand = Candidate(provider="soundcloud", provider_id=m.group(1).replace("/", "-"), artist=q.artist, title=q.title,
                         page_url=f"https://soundcloud.com/{m.group(1)}")
    else:
        raise HTTPException(400, "Ссылка не поддерживается: нужна страница трека hitmoz / hitmos.fm, YouTube "
                                 "или SoundCloud")
    provider = svc.providers.get(cand.provider)
    if provider is None:
        raise HTTPException(400, "Источник отключён")
    try:
        enriched = await provider.enrich(cand)
    except HTTPException:
        raise
    except (*EXTERNAL_ERRORS, ValueError, RuntimeError) as e:
        raise HTTPException(502, f"Не удалось открыть ссылку: {e}") from e
    if cand.provider not in ("ytdlp", "soundcloud") and not enriched.download_url:
        raise HTTPException(400, "На странице не нашлась ссылка на файл")
    return enriched

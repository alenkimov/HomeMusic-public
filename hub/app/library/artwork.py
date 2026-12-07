"""Image metadata and versioned addresses for artwork saved by the Hub."""

import hashlib
import logging
from io import BytesIO

from PIL import Image

from app.models.library import Album, Track

log = logging.getLogger(__name__)


def cover_info(image: bytes | None) -> dict | None:
    """The same metadata used to compare pictures during file import and cover selection."""
    if not image:
        return None
    out = {"hash": hashlib.md5(image).hexdigest()[:12], "size": len(image)}
    try:
        with Image.open(BytesIO(image)) as im:
            out.update(w=im.width, h=im.height, format=im.format)
    except (OSError, ValueError, Image.DecompressionBombError) as e:
        log.debug("artwork: image dimensions unreadable: %r", e)
    return out


def album_cover_url(album: Album) -> str | None:
    if not album.cover_path:
        return None
    return f"/api/library/albums/{album.id}/cover?v={album.updated_at:%Y%m%d%H%M%S%f}"


def track_cover_url(track: Track) -> str | None:
    return f"/api/library/tracks/{track.id}/cover?v={track.cover_key}" if track.cover_key else None

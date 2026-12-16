"""Unit tests for Now Playing live state, relative timestamps, and SVG banner rendering."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from datetime import UTC, datetime, timedelta

from app import now_playing, now_playing_svg


def test_live_report_and_interpolation():
    now_playing.clear_memory_state()
    now_playing.report_live(
        7,
        playing=True,
        artist="Daft Punk",
        title="Get Lucky",
        album="Random Access Memories",
        cover_url="/api/library/albums/12/cover",
        track_id=42,
        position_s=30.0,
        duration_s=248.0,
        source="web",
    )
    view = now_playing._live_status(7)
    assert view is not None
    assert view.playing is True
    assert view.artist == "Daft Punk"
    assert view.title == "Get Lucky"
    assert view.album == "Random Access Memories"
    assert view.position_s is not None and view.position_s >= 30.0
    assert view.cover_hash is not None

    # Clearing removes live state
    now_playing.report_live(7, playing=False, cleared=True)
    assert now_playing._live_status(7) is None


def test_svg_banner_xml_escaping_themes_and_base64():
    now_playing_svg.clear_svg_cache()
    now = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)
    view = now_playing.StatusView(
        playing=True,
        artist='Simon & Garfunkel <Live>',
        title='Sound of "Silence" & More',
        album="Bridge & Water",
        cover_source="/api/library/albums/5/cover",
        track_id=5,
        position_s=60.0,
        duration_s=180.0,
        updated_at=now,
        played_at=now,
        source="web",
    )
    fake_jpg = b"\xff\xd8\xff\xe0FAKEJPEG"
    svg_dark = now_playing_svg.render_banner_svg(
        1,
        view,
        cover_bytes=fake_jpg,
        cover_mime="image/jpeg",
        theme="dark",
        compact=False,
        now=now,
    )
    root = ET.fromstring(svg_dark)
    assert root.tag.endswith("svg")
    assert "data:image/jpeg;base64," in svg_dark
    assert "Сейчас играет" in svg_dark
    assert "Simon &amp; Garfunkel &lt;Live&gt;" in svg_dark
    assert 'width="420"' in svg_dark

    # Idle light compact banner shows relative timestamp
    idle_view = now_playing.StatusView(
        playing=False,
        artist="Queen",
        title="Bohemian Rhapsody",
        album="A Night at the Opera",
        cover_source=None,
        track_id=None,
        position_s=None,
        duration_s=354.0,
        updated_at=now - timedelta(minutes=20),
        played_at=now - timedelta(minutes=20),
        source="web",
    )
    svg_light = now_playing_svg.render_banner_svg(
        1,
        idle_view,
        cover_bytes=None,
        theme="light",
        compact=True,
        now=now,
    )
    root2 = ET.fromstring(svg_light)
    assert root2.tag.endswith("svg")
    assert "Слушал 20 мин назад" in svg_light
    assert 'width="340"' in svg_light

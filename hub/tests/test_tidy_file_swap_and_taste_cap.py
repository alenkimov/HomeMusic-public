"""Unit tests for 300-artist taste selection limit and stale audio/wrong_lyrics Tidy proposal invalidation."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from app.api.schemas.listening import TasteArtistsIn
from app.tidy.kind_files import acquired_after_proposal


def test_taste_artists_in_allows_up_to_300_artists() -> None:
    refs_120 = [f"dz:{idx}" for idx in range(1, 121)]
    parsed = TasteArtistsIn(artist_refs=refs_120)
    assert len(parsed.artist_refs) == 120

    refs_300 = [f"ym:{idx}" for idx in range(1, 301)]
    parsed_max = TasteArtistsIn(artist_refs=refs_300)
    assert len(parsed_max.artist_refs) == 300

    with pytest.raises(ValidationError):
        TasteArtistsIn(artist_refs=[f"sp:{idx}" for idx in range(1, 302)])


def test_acquired_after_proposal_handles_aware_and_naive_timestamps() -> None:
    t0 = datetime(2026, 12, 26, 10, 0, 0, tzinfo=UTC)
    t1 = t0 + timedelta(minutes=5)
    assert acquired_after_proposal(t1, t0) is True
    assert acquired_after_proposal(t0, t1) is False
    assert acquired_after_proposal(t1.replace(tzinfo=None), t0) is True
    assert acquired_after_proposal(None, t0) is False

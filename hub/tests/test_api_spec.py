"""The web app's types are generated from `web/src/api/openapi.json`: it is the Hub's API as the code has it now.

Fails while the written one is behind: `scripts/dev.sh api` writes it again (and the types from it)."""

from pathlib import Path

import pytest

from app.api.spec import api_spec, dumps

WRITTEN = Path(__file__).resolve().parents[2] / "web" / "src" / "api" / "openapi.json"


@pytest.mark.usefixtures("hub_env")
def test_the_written_api_is_the_hubs():
    assert WRITTEN.read_text(encoding="utf-8") == dumps(api_spec()), "scripts/dev.sh api"

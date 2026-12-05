"""The Hub's API as OpenAPI, the one source of the web app's types: `scripts/dev.sh api` writes it to
`web/src/api/openapi.json` and the web generates `schema.gen.ts` from it; tests/test_api_spec.py fails while the
written one is behind the code.

The version is left out: a release changes no shape, and the file would change with every one."""

import json
import sys
from typing import Any


def api_spec() -> dict[str, Any]:
    from app.main import create_app

    spec = create_app().openapi()
    spec["info"].pop("version", None)
    return spec


def dumps(spec: dict[str, Any]) -> str:
    return json.dumps(spec, ensure_ascii=False, indent=1) + "\n"


if __name__ == "__main__":
    sys.stdout.write(dumps(api_spec()))

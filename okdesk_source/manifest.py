"""Load plugin.json — single source of Module version and identity."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

_PLUGIN_DIR = Path(__file__).resolve().parent.parent
_FALLBACK: dict[str, Any] = {
    "id": "okdesk",
    "display_name": "Okdesk",
    "version": "0.0.0",
    "api_version": "1",
}


@lru_cache(maxsize=1)
def load_manifest() -> dict[str, Any]:
    path = _PLUGIN_DIR / "plugin.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return dict(_FALLBACK)
    if not isinstance(data, dict):
        return dict(_FALLBACK)
    return data


def module_version() -> str:
    return str(load_manifest().get("version", _FALLBACK["version"]))

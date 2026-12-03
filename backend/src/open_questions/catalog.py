"""Load and validate the packaged open-questions catalog."""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

from .models import OpenQuestionCatalog

PACKAGE_DIR = Path(__file__).resolve().parent
CATALOG_PATH = PACKAGE_DIR / "catalog.json"
MEDIA_DIR = PACKAGE_DIR / "media"


@lru_cache(maxsize=1)
def load_catalog(path: Path = CATALOG_PATH) -> OpenQuestionCatalog:
    catalog = OpenQuestionCatalog.model_validate(json.loads(path.read_text(encoding="utf-8")))
    missing = sorted(name for name in catalog.media_names() if not (MEDIA_DIR / name).is_file())
    if missing:
        raise ValueError(f"open-questions media missing: {missing}")
    return catalog


def media_path(name: str) -> Path | None:
    """Resolve an illustration referenced by the catalog, never an arbitrary path."""
    if name not in load_catalog().media_names():
        return None
    path = MEDIA_DIR / name
    return path if path.is_file() else None

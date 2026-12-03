"""Shared wiki maintenance schema."""
from __future__ import annotations

from pathlib import Path


SCHEMA_PATH = Path(__file__).resolve().parent.parent / "config" / "wiki-maintainer.md"


def maintenance_schema() -> str:
    text = SCHEMA_PATH.read_text(encoding="utf-8")
    if not text.strip() or len(text) > 8000:
        raise ValueError("invalid wiki maintenance schema")
    return text

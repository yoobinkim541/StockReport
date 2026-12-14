"""Drawing wire contract shared by the dashboard and the standalone terminal."""

from __future__ import annotations

import math


def valid_document(doc: object) -> bool:
    if not isinstance(doc, dict) or doc.get("v") != 1 or doc.get("coordinates") != "time-price":
        return False
    for name in ("shapes", "anns"):
        items = doc.get(name)
        if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
            return False
    anchors = doc.get("vwaps")
    return isinstance(anchors, list) and all(type(ms) in (int, float) and math.isfinite(ms) for ms in anchors)

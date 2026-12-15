"""Public market overview and heatmap endpoints.

Market data only: snapshot files, yfinance, CNN fear & greed. No owner data, no KIS, no LLM.
Handlers are sync so both the private Router (threadpool) and the public ``_bounded`` wrapper can run them.
"""

from __future__ import annotations

import math
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from cachetools import TTLCache
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

_OVERVIEW_TTL = 600
_OVERVIEW = TTLCache(maxsize=1, ttl=_OVERVIEW_TTL)
_EMPTY = TTLCache(maxsize=1, ttl=30)  # empty result with nothing to fall back on: retry soon, not per request
_LAST: dict = {}  # last non-empty payload, served when a refresh comes back empty
_LOCK = threading.Lock()

_HEATMAPS = {
    # kind: (title, views snapshot attribute, minimum rows)
    "sp500": ("S&P 500", "_HEATMAP_SNAP", "_MIN_SP500_HEATMAP_ROWS"),
    "nasdaq100": ("나스닥 100", "_NASDAQ100_SNAP", None),
    "kospi200": ("코스피 200", "_KR200_SNAP", None),
    "russell2000": ("러셀 2000 (근사)", "_RUSSELL_SNAP", None),
}


def _num(value, digits: int | None = None):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return round(float(value), digits) if digits is not None else float(value)


def _valuation(v: dict) -> list[dict]:
    if not v:
        return []
    out = []
    per = _num(v.get("per_reported") if v.get("per_reported") is not None else v.get("per"))
    if per is not None:
        note = "보고이익 기준"
        all_p, p20 = _num(v.get("per_pctile_all")), _num(v.get("per_pctile_20y"))
        if all_p is not None and p20 is not None:
            note += f" · 1871~ {all_p:.0f}백분위 · 20년 {p20:.0f}백분위"
        out.append({"label": "S&P500 PER", "value": f"{per:.1f}", "note": note})
    fper = _num(v.get("fper"))
    if fper is not None:
        cov = _num(v.get("cov_forward_pct"))
        out.append({"label": "선행 PER", "value": f"{fper:.1f}",
                    "note": "상위 시총 컨센서스" + (f" · 커버리지 {cov:.0f}%" if cov is not None else "")})
    growth = _num(v.get("eps_growth_pct"))
    if growth is not None:
        out.append({"label": "EPS 성장률", "value": f"{growth:+.1f}%", "note": "1년 예상"})
    peg = _num(v.get("peg"))
    if peg is not None:
        out.append({"label": "PEG", "value": f"{peg:.2f}", "note": "PER ÷ EPS 성장률"})
    return out


def _fetch_overview() -> dict:
    from dashboard import views

    with ThreadPoolExecutor(max_workers=3) as ex:
        futures = {
            "ind": ex.submit(views.market_indicators),
            "macro": ex.submit(views.macro_assets),
            "val": ex.submit(views.sp500_valuation),
        }
        got = {}
        for key, fut in futures.items():
            try:
                got[key] = fut.result()
            except Exception:
                got[key] = None
    ind = got["ind"] or {}
    fg = ind.get("fear_greed")
    fear = None
    if isinstance(fg, dict) and _num(fg.get("score")) is not None:
        fear = {"score": _num(fg["score"], 1), "rating": str(fg.get("rating") or ""),
                "prevWeek": _num(fg.get("prev_week")), "prevMonth": _num(fg.get("prev_month"))}
    indices = [
        {"symbol": i.get("ticker"), "name": i.get("name"), "price": _num(i.get("price")),
         "pct": _num(i.get("chg")), "rsiDaily": _num(i.get("rsi_d")), "rsiWeekly": _num(i.get("rsi_w"))}
        for i in ind.get("indices") or []
    ]
    macro = []
    for m in got["macro"] or []:
        price, chg, pct = _num(m.get("price")), _num(m.get("chg")), _num(m.get("pct"))
        if price is None or chg is None or pct is None:
            continue
        spark = [x for x in (_num(v) for v in m.get("spark") or []) if x is not None]
        macro.append({"symbol": m.get("symbol"), "label": m.get("label"), "unit": m.get("unit") or "",
                      "price": price, "chg": chg, "pct": pct, "spark": spark})
    return {"asOf": datetime.now(timezone.utc).isoformat(timespec="seconds"), "fearGreed": fear,
            "indices": indices, "macro": macro, "valuation": _valuation(got["val"] or {})}


def overview_payload() -> dict:
    with _LOCK:  # one upstream fetch at a time; waiters reuse its result
        hit = _OVERVIEW.get("v") or _EMPTY.get("v")
        if hit is not None:
            return hit
        try:
            fresh = _fetch_overview()
        except Exception:
            fresh = None
        if fresh and (fresh["fearGreed"] or fresh["indices"] or fresh["macro"]):
            _LAST["v"] = _OVERVIEW["v"] = fresh
            return fresh
        if _LAST:
            return _LAST["v"]
        fresh = fresh or {"asOf": datetime.now(timezone.utc).isoformat(timespec="seconds"), "fearGreed": None,
                          "indices": [], "macro": [], "valuation": []}
        _EMPTY["v"] = fresh
        return fresh


def overview(request: Request):
    return JSONResponse(overview_payload())


def heatmap_payload(kind: str) -> dict | None:
    spec = _HEATMAPS.get(kind)
    if spec is None:
        return None
    from dashboard import views

    title, snap_attr, min_attr = spec
    snap = views._read_heatmap_snapshot(getattr(views, snap_attr),
                                        min_rows=getattr(views, min_attr) if min_attr else 1)
    rows = []
    for r in snap["rows"] if snap["valid"] else []:
        cap, pct = _num(r.get("market_cap")), _num(r.get("pct"))
        symbol = r.get("ticker")
        if not symbol or cap is None or cap <= 0 or pct is None:
            continue
        rows.append({"symbol": symbol, "name": r.get("tile") or r.get("name") or symbol,
                     "sector": r.get("sector_kr") or "기타", "sub": r.get("sub") or None,
                     "cap": cap, "pct": pct})
    return {"kind": kind, "title": title, "asOf": snap["asof"] if rows else None,
            "freshness": snap["freshness"] if rows else "unavailable", "rows": rows}


def heatmap(request: Request):
    payload = heatmap_payload(request.path_params["kind"])
    if payload is None:
        return JSONResponse({"error": "지원하지 않는 시장 맵입니다."}, 404)
    return JSONResponse(payload)


routes = [Route("/api/v1/market/overview", overview), Route("/api/v1/market/heatmap/{kind}", heatmap)]

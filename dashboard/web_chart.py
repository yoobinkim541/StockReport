"""Terminal price and drawing endpoints. No Streamlit runtime or provider secrets in the client."""

from __future__ import annotations

import json
import math
import re
from threading import Condition

from cachetools import TTLCache, cached
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from dashboard.drawing_document import valid_document

_INTERVALS = {"5m", "1h", "2h", "4h", "1d", "1wk", "1mo"}


def _symbol(query):
    import ticker_names

    text = query.get("symbol", "").strip()
    return ticker_names.normalize_input(text) if 0 < len(text) <= 64 else None


def search(request: Request):
    import ticker_names

    text = request.query_params.get("q", "").strip()[:64]
    symbol = ticker_names.normalize_input(text)
    return JSONResponse({"symbol": symbol, "matches": ticker_names.search(text) if text else []})


@cached(cache=TTLCache(maxsize=32, ttl=60), condition=Condition())
def _series(symbol: str, interval: str):
    from dashboard.views import chart_data_bundle

    return _encode(symbol, interval, chart_data_bundle(symbol, interval, session_policy="regular"))


@cached(cache=TTLCache(maxsize=32, ttl=90), condition=Condition())
def _live_series(symbol: str, interval: str):
    """Revalidate off the initial render path, bypassing the perpetual parquet cache."""
    import yfinance as yf
    from yfinance.exceptions import YFRateLimitError
    from dashboard import views
    from providers.market_data import _history_cached

    if interval in {"1d", "1wk", "1mo"}:
        hist = _history_cached(symbol, period="max")
    else:
        try:
            hist = yf.Ticker(symbol).history(
                period="60d" if interval == "5m" else "730d",
                interval="5m" if interval == "5m" else "1h",
                auto_adjust=True,
                timeout=8,
            )
        except YFRateLimitError:
            return None
    if hist is None or hist.empty:
        return None
    rule = {"1wk": "W-FRI", "1mo": "ME", "2h": "2h", "4h": "4h"}.get(interval)
    if rule:
        hist = views._resample_ohlc_frame(hist, rule)
    bundle = views._prepare_chart_bundle(symbol, interval, "regular", hist)
    bundle["source"]["adjustment"] = "adjusted"
    return _encode(symbol, interval, bundle)


def _encode(symbol, interval, bundle):
    import numpy as np
    import pandas as pd

    frame = bundle["frame"]
    if frame is None or frame.empty or bundle["actual_timeframe"] != interval:
        return None
    korean = symbol.endswith((".KS", ".KQ"))
    zone = "Asia/Seoul" if korean else "America/New_York"
    time = pd.DatetimeIndex(frame.index)
    provider_zone = frame.attrs.get("provider_timezone")
    assumed = time.tz is None and not provider_zone
    if time.tz is None:
        time = time.tz_localize(provider_zone or zone, ambiguous="NaT", nonexistent="NaT")
    # Never mix in substitute daily data, fill holidays, or emit NaN JSON.
    values = frame.reindex(columns=["Open", "High", "Low", "Close", "Volume"]).to_numpy(
        dtype="float64", na_value=np.nan
    )
    valid = (~time.isna()) & ~time.duplicated(keep="last") & np.isfinite(values[:, :4]).all(axis=1)
    if not valid.any():
        return None
    dates, values = time.as_unit("ms").asi8[valid], values[valid]
    if not time.is_monotonic_increasing:
        order = dates.argsort()
        dates, values = dates[order], values[order]
    source = bundle["source"]
    meta = {
        "symbol": symbol,
        "interval": interval,
        "timezone": zone,
        "timezoneAssumed": assumed,
        "currency": "KRW" if korean else "USD",
        "asOf": int(dates[-1]),
        "adjustment": frame.attrs.get("adjustment") or source.get("adjustment") or "unknown",
        "freshness": source.get("freshness", "unknown"),
    }
    return meta, dates, values


def bars(request: Request):
    query = request.query_params
    symbol = _symbol(query)
    interval = query.get("interval", "1d")
    try:
        limit = int(query.get("limit", "1250"))
        before = int(query["before"]) if "before" in query else None
        since = int(query["since"]) if "since" in query else None
    except ValueError:
        return JSONResponse({"error": "잘못된 범위입니다."}, 400)
    if (
        not symbol
        or interval not in _INTERVALS
        or not 1 <= limit <= 2500
        or (before is not None and since is not None)
        or any(abs(t) >= 8640000000000000 for t in (before, since) if t is not None)
    ):
        return JSONResponse({"error": "종목, 주기 또는 범위를 확인하세요."}, 400)
    live = query.get("refresh") == "1"
    if live:
        series = _live_series(symbol, interval)
    else:
        # Prefer a previously validated window without waiting on network I/O.
        with _live_series.cache_condition:
            series = _live_series.cache.get(_live_series.cache_key(symbol, interval))
        if series is None:
            series = _series(symbol, interval)
    if live and (series is None or (since is not None and series[0]["asOf"] < since)):
        return JSONResponse({"error": "공급자 갱신 지연"}, 503)
    if series is None:
        return JSONResponse({"error": "요청한 주기의 시세가 없습니다."}, 404)
    meta, dates, values = series
    end = int(dates.searchsorted(before)) if before is not None else len(dates)
    start = max(0, end - limit)
    reset = False
    if since is not None:
        # Inclusive: an incomplete last candle can change. A long disconnect or a
        # rebased history must replace the window, never splice across a gap.
        pos = int(dates.searchsorted(since))
        reset = (
            pos < start
            or pos == end
            or dates[pos] != since
            or query.get("basis", meta["adjustment"]) != meta["adjustment"]
        )
        if not reset:
            start = pos
    rows = [
        [int(t), o, h, low, c, v if math.isfinite(v) else None]
        for t, (o, h, low, c, v) in zip(dates[start:end], values[start:end].tolist())
    ]
    return JSONResponse(
        {**meta, "bars": rows, "reset": bool(reset), "before": int(dates[start]) if start and start < end else None}
    )


@cached(cache=TTLCache(maxsize=64, ttl=5), condition=Condition())
def _quote(symbol):
    from dashboard.views import realtime_quote

    return realtime_quote(symbol) or {}


def quote(request: Request):
    symbol = _symbol(request.query_params)
    if not symbol:
        return JSONResponse({"error": "종목을 확인하세요."}, 400)
    item = _quote(symbol)
    price = item.get("price")
    return JSONResponse(
        {
            "symbol": symbol,
            "price": float(price) if price and math.isfinite(price) else None,
            "asOf": str(item.get("ts") or ""),
            "source": item.get("source"),
        }
    )


def _drawings(key, payload, writable):
    from agent_console import storage

    if payload is None:
        row = storage.get_chart_drawing_snapshot("ticker", key)
    else:
        doc = payload.get("drawing") if isinstance(payload, dict) else None
        if not valid_document(doc) or (
            not any(doc[k] for k in ("shapes", "anns", "vwaps")) and payload.get("clear") is not True
        ):
            return JSONResponse({"error": "그림 형식 또는 전체 삭제 확인이 필요합니다."}, 400)
        try:
            row = storage.save_chart_drawing_snapshot(
                "ticker", key, doc, source="web", expected_version=payload.get("version")
            )
        except storage.DrawingRevisionConflict:
            return JSONResponse({"error": "다른 화면에서 먼저 수정했습니다."}, 409)
        except ValueError:
            return JSONResponse({"error": "버전 또는 문서 크기를 확인하세요."}, 400)
    if row and not valid_document(row["drawing"]):
        return JSONResponse({"error": "기존 문서를 열 수 없습니다. 원본은 유지됩니다."}, 422)
    return JSONResponse(
        {
            "key": key,
            "version": row["version"] if row else 0,
            "drawing": row["drawing"] if row else None,
            "writable": writable,
        }
    )


async def drawings(request: Request):
    symbol = _symbol(request.query_params)
    scope = request.query_params.get("scope", "price")
    if not symbol or not re.fullmatch(r"price|pct|sequence-[\w-]{1,96}-[a-f0-9]{12}", scope):
        return JSONResponse({"error": "종목 또는 축을 확인하세요."}, 400)
    writable = request.state.can_edit
    payload = None
    if request.method == "PUT":
        if not writable:
            return JSONResponse({"error": "읽기 전용입니다."}, 403)
        try:
            payload = await request.json()
        except (UnicodeError, json.JSONDecodeError):
            payload = None
        if not isinstance(payload, dict):
            return JSONResponse({"error": "잘못된 요청입니다."}, 400)
    return await run_in_threadpool(_drawings, f"{symbol}:{scope}", payload, writable)


routes = [
    Route("/api/v1/bars", bars),
    Route("/api/v1/quote", quote),
    Route("/api/v1/search", search),
    Route("/api/v1/drawings", drawings, methods=["GET", "PUT"]),
]

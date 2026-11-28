"""Evaluate entry alerts on two aligned price series inside one regular session."""
from __future__ import annotations

import logging
from functools import lru_cache

import pandas as pd

logger = logging.getLogger(__name__)
_EXCHANGES = {"US": ("XNYS", "America/New_York"), "KR": ("XKRX", "Asia/Seoul")}
_MINUTE = pd.Timedelta(minutes=1)
_ENTRY_LAG = pd.Timedelta(minutes=5)
_GRACE = pd.Timedelta(days=1)
_YAHOO_HISTORY = pd.Timedelta(days=7)


@lru_cache(maxsize=2)
def market_calendar(market: str):
    from exchange_calendars import get_calendar

    return get_calendar(_EXCHANGES[market][0])


@lru_cache(maxsize=512)
def _session_bounds(market, date):
    calendar = market_calendar(market)
    if calendar.is_session(date):
        return calendar.session_open(date), calendar.session_close(date)
    return None


def _snapshot(value, market):
    text = str(value or "").strip()
    if len(text) <= 10 or market not in _EXCHANGES:
        return None
    if text.endswith(" KST"):
        text = text[:-4] + "+09:00"
    try:
        stamp = pd.Timestamp(text)
        if pd.isna(stamp):
            return None
        if stamp.tzinfo is None:
            stamp = stamp.tz_localize("Asia/Seoul")
        return stamp.tz_convert(_EXCHANGES[market][1])
    except (ValueError, TypeError, OverflowError):
        return None


def regular_session(value, market: str):
    """Return (exchange-local snapshot, UTC open, UTC close) during a regular session."""
    stamp = _snapshot(value, market)
    if stamp is None:
        return None
    bounds = _session_bounds(market, stamp.date())
    if bounds and bounds[0] <= stamp < bounds[1]:
        return stamp, *bounds
    return None


def archive_minutes(symbol, date, *, market):
    from providers.intraday_bars import load_bars

    return load_bars(symbol, date, session="regular")


def recent_minutes(symbol, date, *, market):
    from ml.intraday_signal import fetch_intraday
    from providers.intraday_bars import to_yf

    ticker = to_yf(symbol, market) if market == "KR" and symbol.isdigit() else symbol
    return fetch_intraday(ticker, interval="1m", days=7)


def _session_prices(loader, symbol, date, *, market, opened, closed, now):
    try:
        frame = loader(symbol, date, market=market)
        if frame is None or frame.empty or "Close" not in frame.columns:
            return pd.DataFrame()
        # KIS archive is timezone-aware; fetch_intraday returns timezone-naive UTC.
        index = pd.DatetimeIndex(pd.to_datetime(frame.index, utc=True))
        mask = (index >= opened) & (index < closed) & (index + _MINUTE <= now)
        frame = pd.DataFrame(frame, copy=False).loc[mask].copy()
        frame.index = index[mask].tz_convert(_EXCHANGES[market][1])
        frame = frame.loc[~frame.index.duplicated(keep="last")].sort_index()
        close = pd.to_numeric(frame["Close"], errors="coerce")
        return frame.loc[(close > 0) & (close < float("inf"))]
    except (OSError, TypeError, ValueError, KeyError) as exc:
        logger.warning("추천 분봉 로드 실패 (%s, %s): %s", symbol, date, exc)
        return pd.DataFrame()


def _aligned_window(stock, bench, *, earliest, span, close, min_coverage):
    if stock.empty or bench.empty:
        return None, "minute_bars_missing"
    common = stock.index.intersection(bench.index)
    pos = common.searchsorted(earliest)
    if pos == len(common) or common[pos] > earliest + _ENTRY_LAG:
        return None, "entry_bar_not_aligned"
    start = common[pos]
    end = start + span
    if end >= close:
        return None, "window_crosses_regular_close"
    if end not in common:
        reason = "window_not_covered" if min(stock.index[-1], bench.index[-1]) < end else "exit_bar_missing"
        return None, reason
    last = common.get_loc(end)
    coverage = (last - pos + 1) / (int(span / _MINUTE) + 1)
    if coverage < min_coverage:
        return None, "insufficient_bar_coverage"
    return (stock.loc[start:end], bench.loc[start:end], coverage), None


def evaluate_intraday(decision, *, steps, benchmark, now, window_payload,
                      min_coverage, archive_frame=None, recent_frame=None):
    """Use the first common bar within five minutes and the exact requested exit minute."""
    market = decision["market"]
    value = decision.get("snapshot_ts")

    def invalid(reason):
        return {"status": "invalid", "quality_reason": reason, "path_result": "none"}

    stamp = _snapshot(value, market)
    if stamp is None:
        return invalid("invalid_snapshot_timestamp")
    bounds = _session_bounds(market, stamp.date())
    if not bounds or not bounds[0] <= stamp < bounds[1]:
        return invalid("outside_regular_session")
    opened, closed = bounds
    span = pd.Timedelta(minutes=steps)
    earliest = stamp.ceil("min")
    if earliest + span >= closed:
        return invalid("window_crosses_regular_close")
    if now < earliest + span + _MINUTE:
        return None

    ticker = decision["ticker"]
    utc_date = opened.date().isoformat()

    def pair(load):
        stock = _session_prices(load, ticker, utc_date, market=market, opened=opened, closed=closed, now=now)
        bench = (stock if ticker == benchmark else
                 _session_prices(load, benchmark, utc_date, market=market, opened=opened, closed=closed, now=now))
        return stock, bench

    def align(stock, bench):
        return _aligned_window(stock, bench, earliest=earliest, span=span,
                               close=closed, min_coverage=min_coverage)

    stock, bench = pair(archive_frame or archive_minutes)
    window, reason = align(stock, bench)
    source = "archive"
    if window is None and now - stamp < _YAHOO_HISTORY:
        yf_stock, yf_bench = pair(recent_frame or recent_minutes)
        # Prefer both from one feed. If only one recent leg is available, each leg
        # still uses a single provider for its entire return and path.
        for left, right, label in ((yf_stock, yf_bench, "yahoo"),
                                   (stock, yf_bench, "archive/yahoo"),
                                   (yf_stock, bench, "yahoo/archive")):
            if left.empty or right.empty:
                continue
            window, fallback_reason = align(left, right)
            if window is not None:
                source = label
                break
            if reason == "minute_bars_missing":
                reason = fallback_reason

    if window is None:
        return invalid(reason) if now >= min(closed, earliest + span + _ENTRY_LAG + _MINUTE) + _GRACE else None
    stock_window, bench_window, coverage = window
    return {
        **window_payload(stock_window, bench_window, decision, stamp_format=None),
        "bar_coverage": round(coverage, 4), "evaluated_minutes": steps,
        "evaluation_session_date": stamp.date().isoformat(), "bar_source": source,
    }

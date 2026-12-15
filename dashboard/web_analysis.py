"""Per-symbol analysis for the web terminal: public market data only, JSON sections.

Ports the public parts of the Streamlit ticker page. It never reads owner data (holdings, trades,
alerts), never calls KIS and never triggers LLM generation, so the public and private apps share it.
"""

from __future__ import annotations

import logging
import math
import re
import threading
import time
import weakref
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from datetime import datetime, timezone

from cachetools import TTLCache
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from dashboard import web_chart

_LOG = logging.getLogger(__name__)
_SYMBOL = re.compile(r"[A-Z0-9^][A-Z0-9.^=-]{0,19}")
_BUDGET_S = 13.0  # cold builds answer with whatever finished; the rest stays warm in provider caches
_POOL = ThreadPoolExecutor(max_workers=12, thread_name_prefix="analysis")
_FULL: TTLCache = TTLCache(maxsize=512, ttl=900)
_SHORT: TTLCache = TTLCache(maxsize=512, ttl=60)  # empty or partial builds retry soon
_LOCK = threading.Lock()
_KEY_LOCKS: weakref.WeakValueDictionary = weakref.WeakValueDictionary()

_KR_SUFFIX = (".KS", ".KQ")
_TONE_VERDICT = {"양호": "up", "주의 우선": "down", "선별 관찰": "warn"}
_SOURCE_LABEL = {
    "DART": "전자공시", "DART+marcap": "전자공시 · 시가총액", "SEC": "미국 공시", "SEC EDGAR": "미국 공시",
    "EDGAR": "미국 공시", "marcap": "시가총액", "yahoo": "시세", "yfinance": "시세",
}
_CONFIDENCE_LABEL = {"high": "높음", "medium": "보통", "partial": "일부", "missing": "없음", "low": "낮음"}
_INVESTOR_ACTION = {"new": "신규 편입", "added": "추가 매수", "trimmed": "일부 매도", "exited": "전량 매도", "held": "보유"}
_CONGRESS_TX = {"Purchase": "매수", "Sale": "매도", "Exchange": "교환"}
_INSIDER_TX = {"P": "매수", "S": "매도", "A": "무상", "M": "행사", "F": "세금 상계", "G": "증여"}
_LEVEL_BASE = {
    "스윙": 1.7, "매물대": 1.35, "밸류": 1.45, "추세": 1.15, "채널": 1.05,
    "앵커드": 0.85, "MA": 0.75, "일목": 0.65, "52주": 0.5, "볼린저": 0.35,
}


# ── KIS / realtime isolation ────────────────────────────────────────────────────
# Provider code (valuation price, KR ETF overlay) opportunistically calls KIS or the realtime stream
# when the process has them enabled. Worker threads set a flag that turns those entry points into no-ops.

_isolation = threading.local()
_guard_lock = threading.Lock()
_guard_installed = False


def _install_guard() -> None:
    global _guard_installed
    with _guard_lock:
        if _guard_installed:
            return
        from providers import kis_quote, realtime_quotes

        def blocked(fn, fallback):
            def inner(*args, **kwargs):
                return fallback if getattr(_isolation, "on", False) else fn(*args, **kwargs)

            return inner

        kis_quote.get_quote = blocked(kis_quote.get_quote, None)
        kis_quote.get_etf_snapshot = blocked(kis_quote.get_etf_snapshot, None)
        realtime_quotes.enabled = blocked(realtime_quotes.enabled, False)
        realtime_quotes.get_price = blocked(realtime_quotes.get_price, None)
        _guard_installed = True


def _isolated(fn, *args):
    """Run a loader with KIS and the realtime stream switched off; failures become None."""
    _isolation.on = True
    try:
        return fn(*args)
    except Exception as exc:
        _LOG.debug("analysis loader %s failed: %s", getattr(fn, "__name__", fn), exc)
        return None
    finally:
        _isolation.on = False


# ── formatting ──────────────────────────────────────────────────────────────────


def _f(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _is_kr(symbol: str) -> bool:
    return symbol.endswith(_KR_SUFFIX)


def _money(value, cur: str | None, dec: int | None = None) -> str | None:
    number = _f(value)
    if number is None:
        return None
    if cur == "KRW":
        return f"₩{number:,.{0 if dec is None else dec}f}"
    if cur == "USD":
        return f"${number:,.{2 if dec is None else dec}f}"
    return f"{number:,.{2 if dec is None else dec}f}"


def _krw_large(value) -> str | None:
    number = _f(value)
    if number is None:
        return None
    if abs(number) >= 1e12:
        return f"₩{number / 1e12:,.1f}조"
    if abs(number) >= 1e8:
        return f"₩{number / 1e8:,.0f}억"
    return f"₩{number:,.0f}"


def _usd_short(value) -> str | None:
    number = _f(value)
    if number is None:
        return None
    for div, unit in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if abs(number) >= div:
            return f"${number / div:,.1f}{unit}"
    return f"${number:,.0f}"


def _large(value, cur: str | None) -> str | None:
    return _krw_large(value) if cur == "KRW" else _usd_short(value)


def _pct(value, dec: int = 1, signed: bool = True) -> str | None:
    """Value already in percent units."""
    number = _f(value)
    if number is None:
        return None
    if round(number, dec) == 0:
        number = 0.0
    return f"{number:+.{dec}f}%" if signed else f"{number:.{dec}f}%"


def _frac(value, dec: int = 1, signed: bool = False) -> str | None:
    number = _f(value)
    return None if number is None else _pct(number * 100, dec, signed)


def _ratio(value, dec: int = 1) -> str | None:
    number = _f(value)
    return None if number is None else f"{number:.{dec}f}배"


def _shares(value) -> str | None:
    number = _f(value)
    return None if number is None else f"{number:+,.0f}주"


def _tone(value, *, flip: bool = False) -> str | None:
    number = _f(value)
    if number is None or number == 0:
        return None
    return "down" if (number > 0) == flip else "up"


def _stat(label: str, value, tone: str | None = None, hint: str | None = None) -> dict | None:
    if value is None or value == "":
        return None
    out = {"label": label, "value": str(value)}
    if tone:
        out["tone"] = tone
    if hint:
        out["hint"] = hint
    return out


def _table(title: str | None, columns: list[str], rows: list[list]) -> dict | None:
    if not rows:
        return None
    out = {"columns": columns, "rows": rows}
    if title:
        out["title"] = title
    return out


def _section(sid: str, title: str, *, note=None, stats=None, tables=None, levels=None, gauge=None) -> dict | None:
    stats = [s for s in stats or [] if s]
    tables = [t for t in tables or [] if t]
    levels = [lv for lv in levels or [] if lv]
    if not (stats or tables or levels or gauge):
        return None
    out: dict = {"id": sid, "title": title}
    if note:
        out["note"] = note
    if stats:
        out["stats"] = stats
    if tables:
        out["tables"] = tables
    if levels:
        out["levels"] = levels
    if gauge:
        out["gauge"] = gauge
    return out


def _level(label: str, price, kind: str) -> dict | None:
    number = _f(price)
    return {"label": label, "price": round(number, 4), "kind": kind} if number and number > 0 else None


# ── loaders (each isolated in a worker; None means "no data") ───────────────────


def _load_ohlc(symbol: str):
    """Daily bars from the same cached series the chart uses; index is exchange-local dates."""
    import pandas as pd

    series = web_chart._series(symbol, "1d")
    if not series:
        return None
    meta, dates, values = series
    index = pd.to_datetime(dates, unit="ms", utc=True).tz_convert(meta["timezone"]).tz_localize(None)
    return pd.DataFrame(values, index=index, columns=["Open", "High", "Low", "Close", "Volume"])


def _load_etf(symbol: str):
    from dashboard import views

    return views.etf_overview(symbol)


def _load_etf_peers(symbol: str):
    from dashboard import views

    return views.etf_peer_compare(symbol)


def _load_valuation(symbol: str):
    from dashboard import views

    return views.valuation(symbol)


def _load_intrinsic(symbol: str):
    from dashboard import views

    return views.intrinsic_value(symbol)


def _load_history(symbol: str):
    from providers import earnings_data

    return earnings_data.earnings_history(symbol, limit=12)


def _load_next_earnings(symbol: str):
    from dashboard import views

    return views.next_earnings(symbol)


def _load_financials(symbol: str):
    """views.financials minus the KIS ratio call."""
    if _is_kr(symbol):
        from providers import kr_fundamentals

        return kr_fundamentals.financial_trends(symbol)
    from providers import edgar

    return {"trends": edgar.fundamental_trends(symbol)}


def _load_disclosures(symbol: str):
    from dashboard import views

    return views.disclosures(symbol)


def _load_flow(symbol: str):
    from providers import kr_market_data, naver_kr

    code = kr_market_data.norm_code(symbol)
    return naver_kr.investor_flow_features(code) if code else None


def _load_holders(symbol: str):
    from dashboard import views

    return views.famous_holders(symbol)


def _load_congress(symbol: str):
    from dashboard import views

    return views.congress_ticker_trades(symbol)


def _load_insider(symbol: str):
    from dashboard import views

    return views.insider_trades(symbol)


def _load_peers(symbol: str):
    """[(peer symbol, valuation metrics)] for same-sector leaders, fetched concurrently."""
    from dashboard import data, views

    peers = data.sector_peers(symbol)
    if not peers:
        return None
    with ThreadPoolExecutor(max_workers=len(peers)) as pool:
        valuations = list(pool.map(lambda p: _isolated(views.valuation, p), peers))
    return [(p, (v or {}).get("metrics") or {}) for p, v in zip(peers, valuations)]


def _load_corr(symbol: str):
    from dashboard import views

    return views.macro_correlations(symbol)


def _load_silver(symbol: str):
    series = web_chart._series("SI=F", "1d")
    return float(series[2][-1][3]) if series else None


# ── section builders (pure over loaded data) ────────────────────────────────────


def _currency(symbol: str, kind: str, etf: dict | None = None) -> str | None:
    if kind == "macro":
        return None
    if _is_kr(symbol) or (etf or {}).get("currency") == "KRW":
        return "KRW"
    return "USD"


def _last_close(df) -> float | None:
    if df is None or getattr(df, "empty", True):
        return None
    close = df["Close"].dropna()
    return _f(close.iloc[-1]) if len(close) else None


def _technical(df, cur: str | None) -> dict | None:
    import numpy as np

    from dashboard import chart_studies

    if df is None or getattr(df, "empty", True):
        return None
    close = df["Close"].dropna()
    if len(close) < 30:
        return None
    px = float(close.iloc[-1])
    stats: list = [_stat("종가", _money(px, cur), hint=f"{df.index[-1]:%Y-%m-%d} 기준")]

    ma = {n: float(close.rolling(n).mean().iloc[-1]) for n in (20, 50, 200) if len(close) >= n}
    for n, value in ma.items():
        gap = (px / value - 1) * 100
        stats.append(_stat(f"MA{n} 이격", _pct(gap), _tone(gap), f"MA{n} {_money(value, cur)}"))
    if len(ma) == 3 and px > ma[20] > ma[50] > ma[200]:
        stats.append(_stat("추세", "상승 (정배열)", "up", "종가 > MA20 > MA50 > MA200"))
    elif len(ma) == 3 and px < ma[20] < ma[50] < ma[200]:
        stats.append(_stat("추세", "하락 (역배열)", "down", "종가 < MA20 < MA50 < MA200"))
    elif ma:
        above = sum(px > v for v in ma.values())
        stats.append(_stat("추세", "혼조", None, f"이동평균 {len(ma)}개 중 {above}개 위"))

    def rsi_stat(label: str, series) -> dict | None:
        value = _f(chart_studies.rsi(series).iloc[-1]) if len(series) > 14 else None
        if value is None:
            return None
        zone = chart_studies.rsi_zone(value)
        text = {"overbought": "과매수", "oversold": "과매도"}.get(zone, "중립")
        return _stat(label, f"{value:.1f}", "warn" if zone != "neutral" else None, text)

    stats.append(rsi_stat("RSI(14) 일봉", close))
    stats.append(rsi_stat("RSI(14) 주봉", close.resample("W-FRI").last().dropna()))

    line, signal, hist = chart_studies.macd(close)
    hist = hist.dropna()
    if len(hist) >= 2:
        bull = float(hist.iloc[-1]) > 0
        sign = np.sign(hist.to_numpy())
        flips = np.nonzero(sign[1:] != sign[:-1])[0]
        recent = len(hist) - 2 - int(flips[-1]) if len(flips) else None
        if recent is not None and recent < 5:
            state = f"{'골든' if bull else '데드'}크로스 ({'오늘' if recent == 0 else f'{recent}일 전'})"
        else:
            state = "MACD > 시그널 (강세)" if bull else "MACD < 시그널 (약세)"
        trend = "확대" if abs(hist.iloc[-1]) > abs(hist.iloc[-2]) else "축소"
        stats.append(_stat("MACD", state, "up" if bull else "down", f"히스토그램 {trend}"))

    year = close.tail(252)
    hi, lo = float(year.max()), float(year.min())
    if hi > lo:
        stats.append(_stat("52주 위치", f"{(px - lo) / (hi - lo) * 100:.0f}%", None,
                           f"저 {_money(lo, cur)} ~ 고 {_money(hi, cur)}"))
    stats.append(_stat("52주 고점 대비", _pct((px / hi - 1) * 100), _tone(px / hi - 1)))

    returns = close.pct_change().dropna()
    if len(returns) >= 20:
        stats.append(_stat("변동성 (20일 연환산)", _pct(float(returns.tail(20).std() * 252**0.5 * 100), 1, False)))
    if {"High", "Low"} <= set(df.columns):
        atr = _f(chart_studies.atr(df.dropna(subset=["Close"])).iloc[-1])
        if atr:
            stats.append(_stat("ATR(14)", _money(atr, cur), None, f"종가의 {atr / px * 100:.1f}%"))
    volume = df["Volume"].dropna() if "Volume" in df else None
    if volume is not None and len(volume) > 21 and float(volume.iloc[-21:-1].mean()) > 0:
        ratio = float(volume.iloc[-1]) / float(volume.iloc[-21:-1].mean())
        stats.append(_stat("거래량 (20일 평균 대비)", f"{ratio:.2f}배", "warn" if ratio >= 2 else None,
                           f"당일 {float(volume.iloc[-1]):,.0f}"))

    gauge = None
    try:
        from ml.technical_rating import compute_technical_rating

        rating = compute_technical_rating(df.dropna(subset=["Close"]))
    except Exception:
        rating = None
    if rating:
        label = lambda r: re.sub(r"^[^\w가-힣]+", "", r["rating"])
        summary = rating["summary"]
        stats.append(_stat("기술 등급", label(summary), _tone(summary["score"]),
                           f"매수 {summary['buy']} · 중립 {summary['neutral']} · 매도 {summary['sell']}"))
        for key, name in (("ma", "이동평균 신호"), ("osc", "오실레이터 신호")):
            part = rating[key]
            stats.append(_stat(name, label(part), _tone(part["score"]),
                               f"매수 {part['buy']} · 중립 {part['neutral']} · 매도 {part['sell']}"))
        gauge = {"label": "기술 등급", "value": float(summary["score"]), "min": -1, "max": 1,
                 "zones": [{"to": -0.5, "label": "강한 매도"}, {"to": -0.1, "label": "매도"},
                           {"to": 0.1, "label": "중립"}, {"to": 0.5, "label": "매수"},
                           {"to": 1, "label": "강한 매수"}]}
    else:
        value = _f(chart_studies.rsi(close).iloc[-1])
        if value is not None:
            gauge = {"label": "RSI(14)", "value": round(value, 1), "min": 0, "max": 100,
                     "zones": [{"to": 30, "label": "과매도"}, {"to": 70, "label": "중립"},
                               {"to": 100, "label": "과매수"}]}
    return _section("technical", "기술적 분석", stats=stats, gauge=gauge,
                    note="일봉 기준 참고 지표이며 매매 신호가 아닙니다.")


def _performance(df) -> dict | None:
    from dashboard import data

    profile = data.series_profile(df) if df is not None and not getattr(df, "empty", True) else None
    if not profile:
        return None
    stats = [_stat(label, _pct(profile[key]), _tone(profile[key]))
             for label, key in (("1주", "r1w"), ("1개월", "r1m"), ("3개월", "r3m"), ("1년", "r1y"), ("YTD", "ytd"))]
    pos = profile.get("pos52")
    stats += [
        _stat("52주 위치", None if pos is None else f"{pos * 100:.0f}%"),
        _stat("52주 고점", _money(profile.get("hi52"), None)),
        _stat("52주 저점", _money(profile.get("lo52"), None)),
        _stat("연변동성", _pct(profile.get("vol_ann"), 1, False)),
        _stat("200일선 이격", _pct(profile.get("ma200_gap")), _tone(profile.get("ma200_gap"))),
    ]
    return _section("performance", "성과 프로필", stats=stats, note="표시·참고용")


def _recent_pivots(levels, price: float, *, below: bool, limit: int = 4) -> list[float]:
    out: list[float] = []
    for px in reversed(levels or []):
        if below and not (price * 0.82 <= px < price):
            continue
        if not below and not (price < px <= price * 1.18):
            continue
        if any(abs(px / prev - 1) < 0.006 for prev in out):
            continue
        out.append(float(px))
        if len(out) >= limit:
            break
    return out


def _weigh_levels(items, close, band: float, price: float) -> list:
    from dashboard import data

    out = []
    window = close.tail(180)
    for label, px in items:
        px = float(px)
        if not px or px <= 0:
            continue
        base = next((w for k, w in _LEVEL_BASE.items() if label.startswith(k)), 0.8)
        if label.startswith("52주") and abs(px / price - 1) > 0.12:
            base *= 0.4
        n = data.reaction_count(window, px, band)
        out.append((label if n < 2 else f"{label}·{n}회", px, base + 0.45 * n))
    return out


def _entry_inputs(symbol: str, df, price: float, fairs: list):
    """Technical supports/resistances weighted by observed reactions, plus value anchors."""
    import pandas as pd

    from dashboard import charts, data, views

    close = df["Close"].dropna()
    if len(close) < 60 or not price:
        return None
    supports: list = []
    resists: list = []
    band = price * 0.006
    if {"High", "Low"} <= set(df.columns):
        prev = close.shift(1)
        tr = pd.concat([df["High"] - df["Low"], (df["High"] - prev).abs(), (df["Low"] - prev).abs()], axis=1).max(axis=1)
        atr = float(tr.tail(14).mean())
        if atr == atr and atr > 0:
            band = max(price * 0.004, atr * 0.35)
        piv_lo, piv_hi = data.swing_pivots(df["Low"], df["High"])
        supports += [("스윙 저점", px) for px in _recent_pivots(piv_lo, price, below=True)]
        resists += [("스윙 고점", px) for px in _recent_pivots(piv_hi, price, below=False)]
    for win in (60, 120, 200):
        if len(close) >= win:
            value = float(close.rolling(win).mean().iloc[-1])
            (supports if value < price else resists).append((f"MA{win}", value))
    ma20, sd = close.rolling(20).mean().iloc[-1], close.rolling(20).std().iloc[-1]
    supports.append(("볼린저 하단", float(ma20 - 2 * sd)))
    resists.append(("볼린저 상단", float(ma20 + 2 * sd)))
    year = close[close.index >= close.index[-1] - pd.Timedelta(days=365)]
    if len(year) > 20:
        supports.append(("52주 저점", float(year.min())))
        resists.append(("52주 고점", float(year.max())))
    try:
        for line in views.trendlines_for(symbol, "1d", lines=True, channels=("long",)) or []:
            kind = line.get("kind")
            if kind == "support":
                supports.append(("추세 지지선", float(line.get("y1"))))
            elif kind == "resistance":
                resists.append(("추세 저항선", float(line.get("y1"))))
            elif kind == "channel":
                path = line.get("path") or {}
                upper = (path.get("upper") or [None])[-1] if path else (line.get("upper") or [None])[-1]
                lower = (path.get("lower") or [None])[-1] if path else (line.get("lower") or [None])[-1]
                if lower:
                    supports.append(("채널 하단", float(lower)))
                if upper:
                    resists.append(("채널 상단", float(upper)))
    except Exception:
        pass
    try:
        profile = charts.volume_profile_bins(df[df.index >= df.index[-1] - pd.Timedelta(days=730)])
        if profile:
            centers, volumes = profile
            top = sorted(zip(centers, volumes), key=lambda x: -x[1])[:6]
            near = [c for c, _ in top if abs(float(c) / price - 1) <= 0.12][:3]
            for c in near:
                (supports if c < price else resists).append(("매물대(HVN)", float(c)))
    except Exception:
        pass
    try:
        vwap = charts.anchored_vwap(df, anchor=df.index[-1] - pd.Timedelta(days=365))
        if vwap is not None and len(vwap):
            value = float(vwap.iloc[-1])
            (supports if value < price else resists).append(("앵커드 VWAP(1y)", value))
    except Exception:
        pass
    try:
        if {"High", "Low"} <= set(df.columns) and len(close) >= 78:
            h9 = (df["High"].rolling(9).max() + df["Low"].rolling(9).min()) / 2
            h26 = (df["High"].rolling(26).max() + df["Low"].rolling(26).min()) / 2
            span_a = float(((h9 + h26) / 2).shift(26).iloc[-1])
            span_b = float(((df["High"].rolling(52).max() + df["Low"].rolling(52).min()) / 2).shift(26).iloc[-1])
            lo, hi = min(span_a, span_b), max(span_a, span_b)
            if math.isfinite(lo) and math.isfinite(hi):
                (supports if lo < price else resists).append(("일목 구름 하단", lo))
                (supports if hi < price else resists).append(("일목 구름 상단", hi))
    except Exception:
        pass
    near_fairs = sorted(float(px) for _, px in fairs if px and abs(float(px) / price - 1) <= 0.30)
    if near_fairs:
        median = near_fairs[len(near_fairs) // 2]
        (supports if median < price else resists).append(("밸류 합류", median))
    return _weigh_levels(supports, close, band, price), _weigh_levels(resists, close, band, price)


def _fair_anchors(price: float, valuation: dict | None, intrinsic: dict | None) -> list:
    from dashboard import data

    valuation, intrinsic = valuation or {}, intrinsic or {}
    metrics = valuation.get("metrics") or {}
    fairs = []
    fv = data.fair_value_multiple(price, metrics.get("per"), metrics.get("forward_pe"), metrics.get("eps_fwd"))
    if fv and fv.get("fair"):
        fairs.append(("멀티플 기준가", fv["fair"]))
    if (intrinsic.get("rim") or {}).get("mid"):
        fairs.append(("RIM 적정가", intrinsic["rim"]["mid"]))
    target = (valuation.get("consensus") or {}).get("target_median")
    if target:
        fairs.append(("목표가 중앙값", target))
    return fairs


def _levels(symbol: str, df, cur: str | None, valuation, intrinsic) -> dict | None:
    from dashboard import data

    price = _last_close(df)
    if not price:
        return None
    fairs = _fair_anchors(price, valuation, intrinsic)
    inputs = _entry_inputs(symbol, df, price, fairs)
    if not inputs:
        return None
    guide = data.entry_levels(price, inputs[0], inputs[1], fairs)
    if not guide:
        return None
    stats = [_stat("현재가", _money(price, cur))]
    levels = []
    for i, zone in enumerate(guide.get("zones") or []):
        value = (f"{_money(zone['lo'], cur)}~{_money(zone['hi'], cur)}" if zone["hi"] > zone["lo"] * 1.0005
                 else _money(zone["mid"], cur))
        strong = f" ×{zone['n']}" if zone.get("n", 1) > 1 else ""
        stats.append(_stat(f"{i + 1}차 지지 존{strong}", f"{value} ({zone['pct']:+.1f}%)", None,
                           "재료: " + " + ".join(zone["labels"])))
        levels.append(_level(f"{i + 1}차 지지 존{strong}", zone["mid"], "support"))
    for label, value, pct in guide.get("resists") or []:
        stats.append(_stat(f"저항 · {label}", f"{_money(value, cur)} ({pct:+.1f}%)"))
        levels.append(_level(label, value, "resistance"))
    for label, value, _pct_ in guide.get("fairs") or []:
        levels.append(_level(label, value, "value"))
    gap = guide.get("fair_gap_pct")
    stats.append(_stat("밸류 기준가 평균 대비", _pct(gap), _tone(gap)))
    return _section("levels", "진입 레벨 가이드", stats=stats, levels=levels,
                    note="실제로 반등·거래된 가격을 우선한 레벨 후보 서술입니다. 예측·매매신호가 아니며 지지 이탈이 가능합니다.")


def _accumulation(symbol: str, df) -> dict | None:
    from reports import institutional_flow

    if df is None or getattr(df, "empty", True):
        return None
    return institutional_flow.compute_accumulation(symbol, df.tail(160))


def _source_label(value, fallback: str = "전자공시") -> str:
    raw = str(value or "").strip()
    if not raw:
        return fallback
    if raw in _SOURCE_LABEL:
        return _SOURCE_LABEL[raw]
    return raw if not raw.isascii() else fallback


def _summary(symbol: str, d: dict, price: float | None) -> dict | None:
    from dashboard import data

    valuation, financials = d.get("valuation") or {}, d.get("financials") or {}
    intrinsic, accum = d.get("intrinsic") or {}, d.get("accum")
    metrics, consensus = valuation.get("metrics") or {}, valuation.get("consensus") or {}
    trends = financials.get("trends") or {}
    if not (metrics or trends or intrinsic.get("rim")):
        return None
    is_kr = metrics.get("market_type") == "kr"
    pos, risks = data.kr_signal_items(consensus, accum) if is_kr else ([], [])
    summary = data.company_analysis_summary(metrics, trends, intrinsic, financial=data.is_financial_sector(symbol),
                                            extra_positives=pos, extra_risks=risks)
    checks = list(summary["checks"])
    if is_kr:
        checks = list(summary["checks"])
        if metrics.get("earnings_basis"):
            checks.insert(0, f"전자공시 {metrics['earnings_basis']}")
        flow = d.get("flow") or {}
        if flow.get("n"):
            checks.append(f"네이버 수급 {flow['n']}일")
        disclosures = (d.get("disclosures") or {}).get("list")
        if disclosures:
            checks.append(f"최근 공시 {len(disclosures)}건")
        checks = list(dict.fromkeys(checks))[:5]
    upcoming = d.get("next_earnings")
    if upcoming is not None and hasattr(upcoming, "strftime"):
        today = datetime.now(timezone.utc).date()
        day = upcoming.date() if hasattr(upcoming, "hour") else upcoming
        delta = (day - today).days
        if delta >= 0:
            checks.insert(0, f"다음 실적 {upcoming:%m/%d} (D-{delta})")
    verdict = summary["verdict"]
    return _section(
        "summary", "기업 판단 요약",
        stats=[_stat("판단", verdict, _TONE_VERDICT.get(verdict))],
        tables=[_table("강점", ["항목"], [[x] for x in summary["positives"]]),
                _table("유의점", ["항목"], [[x] for x in summary["risks"]]),
                _table("확인 항목", ["항목"], [[x] for x in checks])],
        note="공개 재무·컨센서스 요약이며 매매 신호가 아닙니다.")


def _kr_caption(m: dict) -> str:
    bits = [_source_label(m.get("source"), "전자공시 · 시가총액")]
    if m.get("earnings_basis"):
        bits.append(str(m["earnings_basis"]))
    if m.get("fs_nm"):
        bits.append(str(m["fs_nm"]))
    elif m.get("fs_div"):
        bits.append("연결 기준" if m["fs_div"] == "CFS" else "별도 기준")
    if m.get("asof"):
        bits.append(f"시가총액 {m['asof']}")
    if m.get("confidence"):
        bits.append(f"신뢰도 {_CONFIDENCE_LABEL.get(str(m['confidence']), m['confidence'])}")
    if m.get("per_status") == "loss":
        bits.append("PER 적자")
    if m.get("kr_consensus_source") == "naver":
        bits.append(f"선행 PER·PEG·목표가 = {m.get('kr_consensus_year') or '차기연도'}E 증권사 컨센서스")
    return " · ".join(bits)


def _valuation(symbol: str, d: dict, price: float | None) -> dict | None:
    from dashboard import data

    valuation, intrinsic = d.get("valuation") or {}, d.get("intrinsic") or {}
    metrics, consensus = valuation.get("metrics") or {}, valuation.get("consensus") or {}
    is_kr = metrics.get("market_type") == "kr"
    cur = "KRW" if is_kr else "USD"
    fallback = bool(metrics.get("kr_yf_fallback"))
    stats: list = []
    note = None
    if metrics:
        peg = data.peg_textbook(metrics)
        stats += [_stat("PER", _ratio(metrics.get("per"))), _stat("PBR", _ratio(metrics.get("pbr"))),
                  _stat("ROE", _frac(metrics.get("roe")))]
        if not fallback:
            stats += [_stat("선행 PER", _ratio(metrics.get("forward_pe"))),
                      _stat("PEG", _ratio((peg or {}).get("peg"), 2), None,
                            f"PER ÷ 예상 EPS 증가율 {peg['growth_pct']:+.0f}%" if peg else None),
                      _stat("PSR", _ratio(metrics.get("psr")))]
        stats += [_stat("배당수익률", _pct(metrics.get("div_yield"), 2, False)),
                  _stat("배당성장 3년", _frac(metrics.get("div_growth_3y"), 1, True)),
                  _stat(metrics.get("eps_label") or "EPS(12개월)", _money(metrics.get("eps_ttm"), cur))]
        if is_kr and not fallback:
            stats += [_stat("시가총액", _krw_large(metrics.get("market_cap"))),
                      _stat("순이익", _krw_large(metrics.get("net_income"))),
                      _stat("자본", _krw_large(metrics.get("equity"))),
                      _stat("주당순자산", _money(metrics.get("bps"), cur))]
            note = _kr_caption(metrics)
        elif fallback:
            note = "국내 정밀 밸류에이션(전자공시 기반)을 사용할 수 없어 신뢰하기 어려운 배수(선행 PER·PEG·PSR)는 숨겼습니다."

    levels: list = []
    fv = data.fair_value_multiple(price, metrics.get("per"), metrics.get("forward_pe"), metrics.get("eps_fwd"))
    if fv:
        stats += [_stat("멀티플 기준가", _money(fv["fair"], cur), _tone(fv["upside_pct"]),
                        f"선행 EPS × PER · 현재가 대비 {fv['upside_pct']:+.1f}%"),
                  _stat("선행 EPS", _money(fv["eps_fwd"], cur), None, "컨센서스 기반 — 리비전에 민감")]
        levels.append(_level("멀티플 기준가", fv["fair"], "value"))
    rim, ddm = intrinsic.get("rim"), intrinsic.get("ddm")
    if rim:
        stats.append(_stat("RIM 적정가", _money(rim["mid"], cur, 0), _tone(intrinsic.get("upside_pct")),
                           f"범위 {_money(rim['low'], cur, 0)}~{_money(rim['high'], cur, 0)}"))
        levels.append(_level("RIM 적정가", rim["mid"], "value"))
    if ddm and (ddm.get("mid") or 0) > 0:
        stats.append(_stat("DDM 적정가" + ("" if intrinsic.get("ddm_reliable") else " ⚠"), _money(ddm["mid"], cur, 0),
                           None, None if intrinsic.get("ddm_reliable") else "배당성향이 낮아 신뢰도 낮음"))

    stance, stance_tone = data.analyst_stance(consensus)
    counts = {k: int(_f(consensus.get(f"rec_{k}")) or 0) for k in ("strong_buy", "buy", "hold", "sell", "strong_sell")}
    total = sum(counts.values())
    if consensus and (total or consensus.get("target_mean") or consensus.get("recomm_mean")):
        stats.append(_stat("애널리스트 시각", stance, stance_tone))
    stats.append(_stat("애널리스트 수", f"{int(consensus['n_analysts'])}명" if _f(consensus.get("n_analysts")) else None))
    if _f(consensus.get("target_mean")):
        stats.append(_stat("평균 목표가", _money(consensus["target_mean"], cur, 0 if is_kr else 2),
                           _tone(consensus.get("target_upside_pct")),
                           f"현재가 대비 {consensus['target_upside_pct']:+.1f}%" if _f(consensus.get("target_upside_pct")) is not None else None))
        stats.append(_stat("목표가 범위", f"{_money(consensus.get('target_low'), cur, 0 if is_kr else 2)}"
                           f" ~ {_money(consensus.get('target_high'), cur, 0 if is_kr else 2)}"
                           if _f(consensus.get("target_low")) and _f(consensus.get("target_high")) else None))
        for label, key in (("목표가 최저", "target_low"), ("목표가 평균", "target_mean"), ("목표가 최고", "target_high")):
            levels.append(_level(label, consensus.get(key), "value"))
    if _f(consensus.get("revision_momentum")) is not None:
        stats.append(_stat("리비전 모멘텀", f"{float(consensus['revision_momentum']):+.2f}",
                           _tone(consensus["revision_momentum"]),
                           f"EPS 상향 {int(consensus.get('eps_rev_up_30d') or 0)} · 하향 {int(consensus.get('eps_rev_down_30d') or 0)} (30일)"))

    tables = []
    if total:
        labels = (("strong_buy", "적극 매수"), ("buy", "매수"), ("hold", "보유"), ("sell", "매도"), ("strong_sell", "적극 매도"))
        tables.append(_table(f"애널리스트 의견 ({total}명)", ["의견", "인원"], [[name, counts[k]] for k, name in labels]))
    band = None
    history = d.get("history")
    if metrics and history and d.get("df") is not None:
        band = data.per_self_band(history, d["df"], current_per=metrics.get("per"))
    if band:
        cur_per = band.get("current")
        tables.append(_table(f"자체 역사 PER 밴드 (최근 {band['n']}개 분기)", ["최저", "중앙값", "최고", "현재 PER"],
                             [[_ratio(band["min"]), _ratio(band["median"]), _ratio(band["max"]), _ratio(cur_per) or "—"]]))
    peers = d.get("peers")
    if peers and metrics and not fallback:
        rows = [[symbol, _ratio(metrics.get("per")), _ratio(metrics.get("pbr"), 2), _frac(metrics.get("roe"))]]
        for peer, pm in peers:
            if pm and not (pm.get("market_type") == "kr" and pm.get("kr_yf_fallback")):
                rows.append([peer, _ratio(pm.get("per")), _ratio(pm.get("pbr"), 2), _frac(pm.get("roe"))])
        if len(rows) > 1:
            tables.append(_table("동종업계 비교 (같은 섹터 시총 상위)", ["종목", "PER", "PBR", "ROE"], rows))
    return _section("valuation", "가치평가", note=note or "컨센서스·모델 값은 가정에 민감합니다. 표시·참고용",
                    stats=stats, tables=tables, levels=levels)


def _financials(symbol: str, d: dict) -> dict | None:
    financials = d.get("financials") or {}
    trends = financials.get("trends") or {}
    if not trends:
        return None
    is_kr = financials.get("market_type") == "kr" or _is_kr(symbol)
    stats = [
        _stat("매출 전년비", _frac(trends.get("rev_yoy"), 1, True), _tone(trends.get("rev_yoy"))),
        _stat("순마진", _frac(trends.get("net_margin")), None, _frac(trends.get("net_margin_chg"), 1, True)),
        _stat("부채/자산", _frac(trends.get("debt_to_assets")), None, _frac(trends.get("debt_to_assets_chg"), 1, True)),
        _stat("ROE", _frac(trends.get("roe")), None,
              f"3년 변화 {trends['roe_chg_3y'] * 100:+.1f}%p" if _f(trends.get("roe_chg_3y")) is not None else None),
        _stat("연속 보고연수", f"{int(trends['n_years'])}년" if _f(trends.get("n_years")) else None),
        _stat("최근 손익", "적자 구간" if trends.get("is_loss") else None, "warn"),
    ]
    tables = []
    rows = financials.get("rows") or []
    if is_kr and rows:
        tables.append(_table("연간 주요 계정", ["연도", "매출", "영업이익", "순이익", "자산", "부채"], [
            [r.get("year"), _krw_large(r.get("revenue")), _krw_large(r.get("operating_income")),
             _krw_large(r.get("net_income")), _krw_large(r.get("assets")), _krw_large(r.get("liabilities"))]
            for r in reversed(rows[-4:])]))
    if is_kr:
        bits = ["출처: 전자공시 주요계정"]
        if financials.get("fiscal_year"):
            bits.append(f"{financials['fiscal_year']} 사업보고서")
        if financials.get("fs_nm"):
            bits.append(str(financials["fs_nm"]))
        note = " · ".join(bits)
    else:
        note = "출처: 미국 공시 · 이후 실적을 쓰지 않음"
    return _section("financials", "재무", stats=stats, tables=tables, note=note)


def _earnings(symbol: str, d: dict, cur: str | None) -> dict | None:
    rows = (d.get("history") or (d.get("valuation") or {}).get("history") or [])[:12]
    stats = []
    surprises = [float(r["surprise_pct"]) for r in rows if _f(r.get("surprise_pct")) is not None]
    if surprises:
        beats = sum(s > 0 for s in surprises)
        stats += [_stat("최근 서프라이즈", _pct(surprises[0]), _tone(surprises[0]), str(rows[0].get("date", ""))[:10]),
                  _stat(f"평균 서프라이즈 (최근 {len(surprises)}회)", _pct(sum(surprises) / len(surprises)),
                        _tone(sum(surprises)))]
        stats.append(_stat("컨센서스 상회", f"{beats}/{len(surprises)}회", "up" if beats * 2 >= len(surprises) else "warn"))
    upcoming = d.get("next_earnings")
    if upcoming is not None and hasattr(upcoming, "strftime"):
        day = upcoming.date() if hasattr(upcoming, "hour") else upcoming
        delta = (day - datetime.now(timezone.utc).date()).days
        if delta >= 0:
            stats.append(_stat("다음 실적 발표", f"{upcoming:%Y-%m-%d}", None, f"D-{delta}"))
    dec = 0 if cur == "KRW" else 2
    table = _table("실적 서프라이즈 이력", ["발표일", "예상 EPS", "실제 EPS", "서프라이즈"], [
        [str(r.get("date", ""))[:10], _money(r.get("eps_est"), cur, dec), _money(r.get("eps_actual"), cur, dec),
         _pct(r.get("surprise_pct"))] for r in rows])
    return _section("earnings", "실적·서프라이즈", stats=stats, tables=[table],
                    note="서프라이즈 = (실제 − 예상) ÷ |예상|. 정보·표시용")


def _accum_stats(accum: dict | None) -> list:
    if not accum:
        return []
    signals = accum.get("signals") or {}
    return [_stat("매집 강도 점수", f"{accum['accum_score']:.1f}", None, "OBV·CMF·상승/하락 거래량비·A/D 종합 (0~100)"),
            _stat("OBV(정규화)", _ratio_plain(signals.get("obv_norm"), 2)),
            _stat("자금흐름(CMF)", _ratio_plain(signals.get("cmf"), 2)),
            _stat("상승/하락 거래량", _ratio_plain(signals.get("updown_ratio"), 2))]


def _ratio_plain(value, dec: int) -> str | None:
    number = _f(value)
    return None if number is None else f"{number:.{dec}f}"


def _institutional(symbol: str, d: dict) -> dict | None:
    is_kr = _is_kr(symbol)
    stats = _accum_stats(d.get("accum"))
    tables = []
    note = "정보·표시용 — 수급·보유는 후행 지표이며 단독 매매 신호가 아닙니다."
    if is_kr:
        flow = d.get("flow") or {}
        if flow.get("n"):
            stats += [
                _stat("외인 순매수 (5일)", _shares(flow.get("foreign_net_5d")), _tone(flow.get("foreign_net_5d"))),
                _stat("기관 순매수 (5일)", _shares(flow.get("inst_net_5d")), _tone(flow.get("inst_net_5d"))),
                _stat("스마트머니 (20일)", _shares(flow.get("smart_net_20d")), _tone(flow.get("smart_net_20d")),
                      "외인+기관 순매수 합"),
                _stat("외인 보유율", _frac(flow.get("foreign_ratio"))),
                _stat("외인 연속 순매수", f"{flow['foreign_buy_streak']}일" if flow.get("foreign_buy_streak") is not None else None),
            ]
        return _section("institutional", "외인·기관 수급", stats=stats, note=note)

    holders = d.get("holders") or []
    rows = []
    for h in holders:
        action = h.get("action")
        label = _INVESTOR_ACTION.get(action or "", "옵션만")
        exited = action == "exited"
        weight = (f"직전 {float(h.get('prior_weight_pct') or 0):.1f}%" if exited
                  else f"{float(h.get('weight_pct') or 0):.1f}%" if action else None)
        change = h.get("shares_change_pct")
        rows.append([h.get("short_name") or h.get("key"), label, weight,
                     _pct(change * 100, 0) if change is not None and action in ("added", "trimmed") else None,
                     None if exited else _usd_short(h.get("value_usd")), str(h.get("report_date") or "")[:10]])
    tables.append(_table("유명 투자자 (13F)", ["투자자", "행동", "포트폴리오 비중", "주식 수 변화", "평가액", "분기말"], rows))

    congress = d.get("congress") or {}
    if congress.get("rows"):
        stats += [_stat("의원 매수 (1년)", f"{congress.get('buy_members', 0)}명", None, _usd_short(congress.get("buy_amount_mid"))),
                  _stat("의원 매도 (1년)", f"{congress.get('sell_members', 0)}명", None, _usd_short(congress.get("sell_amount_mid")))]
        tables.append(_table("미 하원의원 공시 거래 (최근 1년)", ["일자", "의원", "구분", "금액(구간)", "명의"], [
            [r.get("date"), r.get("representative"), _CONGRESS_TX.get(r.get("type"), r.get("type")),
             r.get("amount"), r.get("owner")] for r in congress["rows"][:12]]))
    insider = d.get("insider") or {}
    txs = insider.get("transactions") or []
    if txs:
        stats.append(_stat("내부자 순매수", _shares(insider.get("net_buy_shares")), _tone(insider.get("net_buy_shares")),
                           f"매수 {insider.get('n_buys', 0)} · 매도 {insider.get('n_sells', 0)}"))
        tables.append(_table("내부자 거래 (SEC Form 4)", ["일자", "임원", "직책", "구분", "수량", "단가"], [
            [t.get("date"), t.get("owner"), t.get("role"), _INSIDER_TX.get(t.get("code"), t.get("code")),
             f"{t['shares']:,.0f}" if _f(t.get("shares")) is not None else None,
             _money(t.get("price"), "USD") if t.get("price") else None] for t in txs[:15]]))
    return _section("institutional", "기관·내부자·유명 투자자·의원 거래", stats=stats, tables=tables,
                    note="13F는 분기말 보유를 45일 안에 신고하는 지연 자료이며, 의원 거래 금액은 신고 구간입니다. " + note)


def _disclosures(d: dict) -> dict | None:
    disclosures = d.get("disclosures") or {}
    items = disclosures.get("list") or []
    if disclosures.get("market") == "KR":
        table = _table("전자공시 최근 공시", ["일자", "공시", "제출인", "링크"],
                       [[x.get("date"), x.get("title"), x.get("filer", ""), x.get("url")] for x in items])
    else:
        table = _table("미국 공시 최근 공시", ["일자", "유형", "설명", "링크"],
                       [[x.get("date"), x.get("form"), x.get("title", ""), x.get("url")] for x in items])
    return _section("disclosures", "공시", tables=[table])


def _etf_sections(symbol: str, d: dict, cur: str | None) -> list:
    etf = d.get("etf") or {}
    kr = cur == "KRW"
    dec = 0 if kr else 2
    peers = d.get("etf_peers") or {}
    from providers.etf_data import normalize_ticker

    me = next((r for r in peers.get("rows") or [] if r.get("ticker") == normalize_ticker(symbol)), None) or {}
    premium = _f(etf.get("premium_pct"))
    state = None if premium is None else ("할증" if premium >= 0.3 else "할인" if premium <= -0.3 else "근접")
    dividends = etf.get("dividends") or {}
    assets = etf.get("total_assets") or etf.get("market_cap")
    expense = _f(etf.get("expense_ratio"))
    profile_stats = [
        _stat("NAV", _money(etf.get("nav"), cur, dec)),
        _stat("괴리율", _pct(premium, 2), "warn" if state in ("할증", "할인") else None, state),
        _stat("운용보수", _frac(expense, 2)),
        _stat("추적오차", _pct(etf.get("tracking_error_pct"), 2, False) if kr else None),
        _stat("순자산/AUM", _large(assets, cur)),
        _stat("분배금 수익률", f"연 {dividends['yield_pct']:.2f}%" if _f(dividends.get("yield_pct")) else None),
        _stat("1년 총수익(TR)", _pct(me.get("tr_1y")), _tone(me.get("tr_1y"))),
        _stat("3년 연환산 TR", _pct(me.get("tr_3y_ann")), _tone(me.get("tr_3y_ann"))),
        _stat("최대 낙폭(MDD)", _pct(-abs(float(me["mdd"]))) if _f(me.get("mdd")) is not None else None, "down"),
        _stat("운용사", etf.get("family")),
        _stat("추종지수", etf.get("benchmark")),
        _stat("카테고리", etf.get("category")),
        _stat("상장일", etf.get("inception")),
    ]
    out = [_section("profile", "ETF 프로필", stats=profile_stats, note=(etf.get("description") or "").strip()[:280] or None)]

    top = etf.get("top_holdings") or []
    table_rows = [[h.get("name") or h.get("symbol"), _pct(h.get("pct"), 2, False)] for h in top[:10]]
    columns = ["구성종목", "비중"]
    if kr and any(h.get("shares") is not None or h.get("amount") is not None for h in top):
        columns = ["구성종목", "비중", "수량", "평가금액"]
        table_rows = [[h.get("name") or h.get("symbol"), _pct(h.get("pct"), 2, False),
                       f"{h['shares']:,.0f}" if _f(h.get("shares")) is not None else None,
                       _krw_large(h.get("amount"))] for h in top[:10]]
    sectors = sorted((etf.get("sector_weights") or {}).items(), key=lambda x: -x[1])[:11]
    out.append(_section("holdings", "구성종목·섹터", tables=[
        _table("Top 10 보유 비중", columns, table_rows),
        _table("섹터 비중", ["섹터", "비중"], [[k, _pct(v, 1, False)] for k, v in sectors])],
        note="비중은 공시/조회 시점 기준입니다."))

    out.append(_section("dividends", "분배금", stats=[
        _stat("최근 12개월 횟수", f"{dividends['count_12m']}번" if dividends.get("count_12m") else None,
              None, dividends.get("freq_label") if dividends.get("freq_label") not in (None, "—") else None),
        _stat("주당 분배금", (f"연 ₩{float(dividends['per_share_12m']):,.0f}" if kr
                          else f"연 ${float(dividends['per_share_12m']):,.2f}") if dividends.get("per_share_12m") else None),
        _stat("수익률", f"연 {dividends['yield_pct']:.2f}%" if _f(dividends.get("yield_pct")) else None)],
        note="최근 12개월 분배금 합 ÷ 현재가"))

    rows = []
    group = peers.get("group") or {}
    for r in sorted(peers.get("rows") or [], key=lambda x: -(x.get("score") or 0)):
        er = _f(r.get("expense_ratio"))
        rows.append([r.get("ticker"), _frac(er, 2), _large(r.get("aum"), cur),
                     _pct(r.get("tr_1y")), _pct(r.get("tr_3y_ann")),
                     _pct(-abs(float(r["mdd"]))) if _f(r.get("mdd")) is not None else None,
                     _pct(r.get("div_yield_pct"), 1, False) if r.get("div_yield_pct") else None, r.get("score")])
    out.append(_section("etf-peers", f"동종 ETF 비교{' — ' + group['name'] if group.get('name') else ''}", tables=[
        _table(None, ["ETF", "보수", "AUM", "1y TR", "3y TR(연)", "MDD", "분배율", "점수"], rows)],
        note="점수 1~100은 동종그룹 내 백분위 가중합입니다. 표시·참고용"))
    return [s for s in out if s]


def _macro_sections(symbol: str, d: dict) -> list:
    from dashboard import data

    df = d.get("df")
    stats: list = []
    if symbol == "^TNX":
        pct = data.history_percentile(df, years=10) if df is not None else None
        if pct is not None:
            stats.append(_stat("10년 분포 내 위치", f"상위 {100 - pct:.0f}%", None,
                               "금리 ↑ = 성장주 할인율·금 보유비용 압박, ↓ = 위험자산 우호"))
    elif symbol == "GC=F" and d.get("silver") and df is not None and _last_close(df):
        ratio = _last_close(df) / d["silver"]
        stats.append(_stat("금은비", f"{ratio:.1f}", None, "역사 평균 60~70 · 80↑ 은 상대 저평가, 50↓ 금 상대 저평가로 해석"))
    out = [_section("context", "자산 맥락", stats=stats)]
    rel = d.get("corr") or []
    out.append(_section("correlation", "연관 자산 — 90일 상관", tables=[_table(None, ["자산", "90일 상관", "30일 등락", "해석"], [
        [r.get("label"), None if r.get("corr90") is None else f"{r['corr90']:+.2f}", _pct(r.get("chg30"), 2), r.get("note")]
        for r in rel])], note="상관은 국면에 따라 변하며 인과가 아닙니다. 표시·참고용"))
    return [s for s in out if s]


# ── orchestration ───────────────────────────────────────────────────────────────


def _guarded(builder, *args):
    try:
        return builder(*args)
    except Exception as exc:
        _LOG.debug("analysis section %s failed: %s", getattr(builder, "__name__", builder), exc)
        return None


def _display_name(symbol: str, etf: dict | None, metrics_name=None) -> str:
    import ticker_names

    return (etf or {}).get("name") or ticker_names.display_name(symbol, allow_net=False) or metrics_name or symbol


def _build(symbol: str) -> tuple[dict, bool]:
    """(payload, complete). Incomplete builds timed out on a loader and are cached briefly."""
    import ticker_names

    _install_guard()
    deadline = time.monotonic() + _BUDGET_S
    complete = True

    def submit(fn, *args):
        return _POOL.submit(_isolated, fn, *args)

    def result(future):
        nonlocal complete
        try:
            return future.result(timeout=max(0.05, deadline - time.monotonic()))
        except FutureTimeout:
            complete = False
            return None

    macro = ticker_names.is_macro(symbol)
    f_df = submit(_load_ohlc, symbol)
    f_etf = None if macro else submit(_load_etf, symbol)
    d: dict = {"df": result(f_df)}
    etf = result(f_etf) if f_etf else None
    kind = "macro" if macro else "etf" if (etf or {}).get("is_etf") else "stock"
    d["etf"] = etf
    cur = _currency(symbol, kind, etf)
    jobs: dict = {}
    if kind == "etf":
        jobs["etf_peers"] = submit(_load_etf_peers, symbol)
    elif kind == "macro":
        jobs["corr"] = submit(_load_corr, symbol)
        if symbol == "GC=F":
            jobs["silver"] = submit(_load_silver, symbol)
    else:
        jobs.update(valuation=submit(_load_valuation, symbol), intrinsic=submit(_load_intrinsic, symbol),
                    history=submit(_load_history, symbol), next_earnings=submit(_load_next_earnings, symbol),
                    financials=submit(_load_financials, symbol), disclosures=submit(_load_disclosures, symbol),
                    peers=submit(_load_peers, symbol))
        if _is_kr(symbol):
            jobs["flow"] = submit(_load_flow, symbol)
        else:
            jobs.update(holders=submit(_load_holders, symbol), congress=submit(_load_congress, symbol),
                        insider=submit(_load_insider, symbol))
    d.update({key: result(future) for key, future in jobs.items()})

    df = d["df"]
    price = _last_close(df)
    sections: list = []
    if kind == "macro":
        sections += [_guarded(_performance, df), _guarded(_technical, df, cur)]
        sections += _guarded(_macro_sections, symbol, d) or []
    else:
        sections.append(_guarded(_technical, df, cur))
        if kind == "etf":
            sections.append(_guarded(_levels, symbol, df, cur, None, None))
            sections += _guarded(_etf_sections, symbol, d, cur) or []
        else:
            d["accum"] = _guarded(_accumulation, symbol, df)
            sections += [
                _guarded(_levels, symbol, df, cur, d.get("valuation"), d.get("intrinsic")),
                _guarded(_summary, symbol, d, price),
                _guarded(_valuation, symbol, d, price),
                _guarded(_financials, symbol, d),
                _guarded(_earnings, symbol, d, "KRW" if _is_kr(symbol) else "USD"),
                _guarded(_institutional, symbol, d),
                _guarded(_disclosures, d),
            ]
    metrics_name = ((d.get("valuation") or {}).get("metrics") or {}).get("name")
    payload = {"symbol": symbol, "name": _display_name(symbol, etf, metrics_name), "kind": kind,
               "asOf": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
               "sections": [s for s in sections if s]}
    return payload, complete


def analysis(symbol: str) -> dict:
    """Cached, single-flight analysis for a validated symbol."""
    with _LOCK:
        hit = _FULL.get(symbol) or _SHORT.get(symbol)
        gate = _KEY_LOCKS.get(symbol)
        if hit is None and gate is None:
            gate = _KEY_LOCKS[symbol] = threading.Lock()
    if hit is not None:
        return hit
    with gate:
        with _LOCK:
            hit = _FULL.get(symbol) or _SHORT.get(symbol)
        if hit is not None:
            return hit
        payload, complete = _build(symbol)
        with _LOCK:
            (_FULL if complete and payload["sections"] else _SHORT)[symbol] = payload
        return payload


def _symbol(request: Request) -> str | None:
    symbol = web_chart._symbol({"symbol": request.path_params.get("symbol", "")})
    return symbol if symbol and _SYMBOL.fullmatch(symbol) else None


def get(request: Request):
    symbol = _symbol(request)
    if not symbol:
        return JSONResponse({"error": "종목 코드를 확인하세요."}, 400)
    payload = analysis(symbol)
    if not payload["sections"]:
        return JSONResponse({"error": "분석 데이터를 찾을 수 없습니다."}, 404)
    return JSONResponse(payload)


routes = [Route("/api/v1/analysis/{symbol}", get)]

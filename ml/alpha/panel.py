"""ml/alpha/panel.py — 학습 패널 수집·캐시.

가격: yfinance 일봉(분할 조정 Close·총수익 Adj Close·Volume·분할 이벤트). 유니버스는 fja05680 S&P500
시점별 구성(편출·상폐분 포함) — yfinance 가 상폐 종목을 못 주는 만큼 생존편향은 일부 남는다(커버리지 기록).
재무: SEC EDGAR companyfacts 연간(10-K) 값. 시점은 회계기간 종료일이 아니라 **공시일(filed)** —
종료일 기준은 10-K 공시까지 약 60일의 미래 정보를 학습에 섞는다.

저장: ~/reports/ml-alpha/{prices.parquet, fundamentals.parquet, meta.json}
"""
from __future__ import annotations

import json
import logging
import time
from pathlib import Path

import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)

DATA_DIR = Path.home() / "reports" / "ml-alpha"
PRICES_PATH = DATA_DIR / "prices.parquet"
FUND_PATH = DATA_DIR / "fundamentals.parquet"
MARKET_TICKERS = ("SPY", "QQQ", "^VIX")
PRICE_START = "2002-01-01"
UNIVERSE_START = "2005-01-01"

_PRICE_FIELDS = {"Open": "open", "High": "high", "Low": "low", "Close": "close",
                 "Adj Close": "adj_close", "Volume": "volume", "Stock Splits": "splits"}


def yf_symbol(ticker: str) -> str:
    return ticker.replace(".", "-").upper()


def universe(start: str = UNIVERSE_START) -> list[str]:
    from providers import index_membership as im
    return sorted({yf_symbol(t) for t in im.members_in_window("sp500", start)})


def membership_intervals() -> dict[str, list[tuple[pd.Timestamp, pd.Timestamp]]]:
    from providers import index_membership as im
    out: dict[str, list] = {}
    for t, spans in im.membership_intervals("sp500").items():
        out.setdefault(yf_symbol(t), []).extend(
            (pd.Timestamp(a), pd.Timestamp(b) if b else pd.Timestamp.max.normalize()) for a, b in spans)
    return out


def membership_mask(index: pd.DatetimeIndex, columns: list[str]) -> pd.DataFrame:
    """date × ticker 불리언 — 그날 S&P500 구성종목이었는가."""
    spans = membership_intervals()
    mask = np.zeros((len(index), len(columns)), dtype=bool)
    for j, t in enumerate(columns):
        for a, b in spans.get(t, ()):
            mask[:, j] |= (index >= a) & (index <= b)
    return pd.DataFrame(mask, index=index, columns=columns)


def _download_batch(batch: list[str], start: str, end: str | None) -> pd.DataFrame:
    import yfinance as yf
    raw = yf.download(batch, start=start, end=end, auto_adjust=False, actions=True,
                      group_by="ticker", threads=True, progress=False)
    frames = []
    for t in batch:
        if t not in raw.columns.get_level_values(0):
            continue
        df = raw[t].rename(columns=_PRICE_FIELDS)
        df = df[[c for c in _PRICE_FIELDS.values() if c in df.columns]].dropna(subset=["close"])
        if df.empty:
            continue
        df = df.assign(ticker=t)
        df.index.name = "date"
        frames.append(df.reset_index())
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def _fetch_prices(tickers: list[str], *, start: str, end: str | None = None,
                  batch_size: int = 60, pause: float = 1.5) -> tuple[pd.DataFrame, list[str]]:
    """일봉을 배치로 받는다. 실패 배치는 한 번 더, 누락분은 작은 배치로 다시 시도한다."""
    frames: list[pd.DataFrame] = []

    def run(names: list[str], size: int) -> list[str]:
        lost = []
        for i in range(0, len(names), size):
            batch = names[i:i + size]
            got = pd.DataFrame()
            for attempt in range(2):
                try:
                    got = _download_batch(batch, start, end)
                    break
                except Exception as exc:
                    logger.warning("가격 배치 %d 실패(%s) — 재시도 %d", i, exc, attempt)
                    time.sleep(10)
            have = set(got["ticker"]) if not got.empty else set()
            lost.extend(t for t in batch if t not in have)
            if not got.empty:
                frames.append(got)
            logger.info("가격 %d/%d (누락 누적 %d)", min(i + size, len(names)), len(names), len(lost))
            time.sleep(pause)
        return lost

    # 큰 배치는 일시 제한으로 상장 종목도 빠뜨린다 — 누락분만 작은 배치로 한 번 더
    missing = run(run(tickers, batch_size), 10)
    if not frames:
        raise RuntimeError("가격을 한 종목도 받지 못했다")
    prices = pd.concat(frames, ignore_index=True).drop_duplicates(["date", "ticker"], keep="last")
    prices["date"] = pd.to_datetime(prices["date"]).dt.tz_localize(None).dt.normalize()
    return prices, missing


def _save_prices(prices: pd.DataFrame, meta: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = PRICES_PATH.with_suffix(".parquet.tmp")
    prices.to_parquet(tmp, index=False)
    tmp.replace(PRICES_PATH)
    (DATA_DIR / "prices_meta.json").write_text(json.dumps(
        {**meta, "received": int(prices["ticker"].nunique()),
         "last_date": str(prices["date"].max().date()),
         "built_at": pd.Timestamp.now(tz="UTC").isoformat()}, ensure_ascii=False, indent=1))


def download_prices(tickers: list[str], *, start: str = PRICE_START, end: str | None = None,
                    batch_size: int = 60, pause: float = 1.5) -> pd.DataFrame:
    """전 구간 일봉을 받아 PRICES_PATH 를 새로 쓴다."""
    prices, missing = _fetch_prices(tickers, start=start, end=end, batch_size=batch_size, pause=pause)
    _save_prices(prices, {"requested": len(tickers), "missing": missing, "start": start, "end": end})
    return prices


def merge_recent(old: pd.DataFrame, new: pd.DataFrame) -> pd.DataFrame:
    """최근 구간(new)을 기존 패널(old)에 잇는다.

    배당·분할이 생기면 과거 조정가 전체가 바뀐다. 겹치는 첫날의 new/old 비율로 그 이전 구간을
    다시 맞춰 이음매에서 수익률이 끊기지 않게 한다. 분할조정 OHLC 는 close 비율, 거래량은 그 역수.
    """
    first = new.groupby("ticker")["date"].min().rename("first")
    anchor = new.merge(first, left_on=["ticker", "date"], right_on=["ticker", "first"])[
        ["ticker", "date", "adj_close", "close"]]
    ref = old.merge(anchor, on=["ticker", "date"], suffixes=("_old", ""))
    k_adj = (ref["adj_close"] / ref["adj_close_old"]).groupby(ref["ticker"]).first()
    k_px = (ref["close"] / ref["close_old"]).groupby(ref["ticker"]).first()
    keep = old.merge(first, left_on="ticker", right_index=True, how="left")
    keep = keep[keep["first"].isna() | (keep["date"] < keep["first"])].drop(columns="first")
    ka = keep["ticker"].map(k_adj).fillna(1.0).to_numpy()
    kp = keep["ticker"].map(k_px).fillna(1.0).to_numpy()
    keep = keep.assign(adj_close=keep["adj_close"] * ka)
    for col in ("open", "high", "low", "close"):
        if col in keep:
            keep[col] = keep[col] * kp
    if "volume" in keep:
        keep["volume"] = keep["volume"] / kp
    out = pd.concat([keep, new[keep.columns.intersection(new.columns)]], ignore_index=True)
    return out.drop_duplicates(["date", "ticker"], keep="last").sort_values(["ticker", "date"]).reset_index(drop=True)


def update_prices(tickers: list[str], *, days: int = 40) -> pd.DataFrame:
    """최근 days 일만 받아 기존 패널에 잇는다(매일 추론용). 패널이 없으면 전 구간을 받는다."""
    if not PRICES_PATH.exists():
        return download_prices(tickers)
    start = (pd.Timestamp.today() - pd.Timedelta(days=days)).strftime("%Y-%m-%d")
    new, missing = _fetch_prices(tickers, start=start)
    merged = merge_recent(pd.read_parquet(PRICES_PATH), new)
    _save_prices(merged, {"requested": len(tickers), "missing": missing, "start": PRICE_START,
                          "incremental_from": start})
    return merged


def load_prices() -> dict[str, pd.DataFrame]:
    """wide 프레임 dict: adj_close(총수익), close(분할조정), raw_close(당시 실제가), high, low, volume."""
    long = pd.read_parquet(PRICES_PATH)
    long = long.drop_duplicates(["date", "ticker"], keep="last")
    out = {f: long.pivot(index="date", columns="ticker", values=f).sort_index()
           for f in ("adj_close", "close", "high", "low", "volume", "splits")}
    # 분할 조정가 × 이후 분할 비율의 곱 = 당시 실제 가격(공시 주식수와 곱해 시가총액을 만든다)
    ratio = out.pop("splits").fillna(0.0).replace(0.0, 1.0)
    after = ratio.iloc[::-1].cumprod().iloc[::-1].shift(-1).fillna(1.0)
    out["raw_close"] = out["close"] * after
    return out


# ── SEC EDGAR 연간 재무 (공시일 기준) ──────────────────────────────────────────

_CONCEPTS: dict[str, tuple[str, ...]] = {
    "assets": ("Assets",),
    "equity": ("StockholdersEquity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"),
    "revenue": ("Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax",
                "RevenueFromContractWithCustomerIncludingAssessedTax", "SalesRevenueNet"),
    "gross_profit": ("GrossProfit",),
    "cogs": ("CostOfRevenue", "CostOfGoodsAndServicesSold", "CostOfGoodsSold"),
    "net_income": ("NetIncomeLoss", "ProfitLoss"),
    "cfo": ("NetCashProvidedByUsedInOperatingActivities",
            "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"),
}
_ANNUAL_FORMS = {"10-K", "10-K/A", "10-KT"}


def _facts_rows(cf: dict) -> list[dict]:
    """companyfacts → [{item, end, val, filed}] 연간 값 + 표지 주식수(10-Q 포함)."""
    gaap = cf.get("facts", {}).get("us-gaap", {})
    rows: list[dict] = []
    for item, concepts in _CONCEPTS.items():
        for concept in concepts:
            for it in (gaap.get(concept) or {}).get("units", {}).get("USD") or []:
                if it.get("form") not in _ANNUAL_FORMS or it.get("fp") != "FY":
                    continue
                start, end = it.get("start"), it.get("end")
                if start and end:   # 유량 항목은 1년 기간만(분기·누적 비교값 제외)
                    days = (pd.Timestamp(end) - pd.Timestamp(start)).days
                    if not 340 <= days <= 380:
                        continue
                rows.append({"item": item, "concept": concept, "end": end,
                             "val": float(it["val"]), "filed": it.get("filed")})
    dei = cf.get("facts", {}).get("dei", {})
    for it in (dei.get("EntityCommonStockSharesOutstanding") or {}).get("units", {}).get("shares") or []:
        rows.append({"item": "shares", "concept": "dei", "end": it.get("end"),
                     "val": float(it["val"]), "filed": it.get("filed")})
    return rows


def download_fundamentals(tickers: list[str], *, pause: float = 0.12) -> pd.DataFrame:
    """companyfacts 를 받아 필요한 사실만 FUND_PATH 에 저장(원본 JSON 은 보관하지 않는다)."""
    from lib.http_utils import EDGAR_UA, http_get
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    cik_raw = json.loads(http_get("https://www.sec.gov/files/company_tickers.json", ua=EDGAR_UA))
    cik = {yf_symbol(v["ticker"]): str(v["cik_str"]).zfill(10) for v in cik_raw.values()}
    rows, missing = [], []
    for i, t in enumerate(tickers):
        c = cik.get(t)
        if not c:
            missing.append(t)
            continue
        try:
            cf = json.loads(http_get(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{c}.json",
                                     timeout=60, ua=EDGAR_UA))
            rows.extend({**r, "ticker": t} for r in _facts_rows(cf))
        except Exception as exc:
            logger.debug("companyfacts %s 실패: %s", t, exc)
            missing.append(t)
        if i % 50 == 0:
            logger.info("재무 %d/%d (누락 %d)", i, len(tickers), len(missing))
        time.sleep(pause)
    fund = pd.DataFrame(rows).dropna(subset=["end", "filed"])
    fund["end"] = pd.to_datetime(fund["end"])
    fund["filed"] = pd.to_datetime(fund["filed"])
    tmp = FUND_PATH.with_suffix(".parquet.tmp")
    fund.to_parquet(tmp, index=False)
    tmp.replace(FUND_PATH)
    (DATA_DIR / "fundamentals_meta.json").write_text(json.dumps({
        "requested": len(tickers), "received": int(fund["ticker"].nunique()), "missing": missing,
        "built_at": pd.Timestamp.now(tz="UTC").isoformat()}, ensure_ascii=False, indent=1))
    return fund


def _asof_items(g: pd.DataFrame, item: str) -> pd.DataFrame:
    """한 종목·한 항목의 공시일별 (최신 회계연도 값, 1년 전 값). 같은 end 는 늦은 공시(정정)가 이긴다."""
    g = g[g["item"] == item].sort_values(["filed", "end"])
    if g.empty:
        return pd.DataFrame(columns=["cur", "prev"])
    known: dict[pd.Timestamp, float] = {}
    out = []
    for filed, day in g.groupby("filed", sort=True):
        for end, val in zip(day["end"], day["val"]):
            known[end] = val
        latest = max(known)
        prev = [e for e in known if abs((latest - e).days - 365) <= 30]
        out.append((filed, known[latest], known[max(prev)] if prev else np.nan))
    return pd.DataFrame(out, columns=["filed", "cur", "prev"]).set_index("filed")


def load_fundamentals(index: pd.DatetimeIndex, columns: list[str], *, max_age_days: int = 550) -> dict[str, pd.DataFrame]:
    """공시일 기준으로 일자에 정렬한 wide 프레임 dict (값은 그날까지 공시된 최신 연간 값)."""
    if not FUND_PATH.exists():
        return {}
    fund = pd.read_parquet(FUND_PATH)
    # 같은 항목에 여러 concept 이 있으면 회계연도별 최댓값(매출 부분값·ASC606 전환 흡수)
    fund = fund.groupby(["ticker", "item", "end", "filed"], as_index=False)["val"].max()
    items = ("assets", "equity", "revenue", "gross_profit", "cogs", "net_income", "cfo", "shares")
    out = {f"{it}{suffix}": pd.DataFrame(np.nan, index=index, columns=columns)
           for it in items for suffix in ("", "_prev")}
    limit = max_age_days
    for t, g in fund.groupby("ticker"):
        if t not in out["assets"].columns:
            continue
        for it in items:
            s = _asof_items(g, it)
            if s.empty:
                continue
            s = s[~s.index.duplicated(keep="last")]
            day = s.reindex(index.union(s.index)).ffill(limit=None)
            age = pd.Series(s.index, index=s.index).reindex(day.index).ffill()
            stale = (day.index.to_series() - age).dt.days > limit
            day.loc[stale.values] = np.nan
            day = day.reindex(index)
            out[it][t] = day["cur"].to_numpy()
            out[f"{it}_prev"][t] = day["prev"].to_numpy()
    return out


def build(*, refresh_prices: bool = True, refresh_fundamentals: bool = True) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    names = universe()
    tickers = sorted(set(names) | set(MARKET_TICKERS))
    logger.info("유니버스 %d종목 (S&P500 %s 이후 재임 + 시장 %s)", len(names), UNIVERSE_START, MARKET_TICKERS)
    if refresh_prices:
        download_prices(tickers)
    if refresh_fundamentals:
        download_fundamentals(names)


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-prices", action="store_true")
    ap.add_argument("--skip-fundamentals", action="store_true")
    a = ap.parse_args()
    build(refresh_prices=not a.skip_prices, refresh_fundamentals=not a.skip_fundamentals)

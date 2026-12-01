"""ml/alpha/factors.py — 논문 기반 횡단면 피처 + 라벨.

모든 종목 피처는 표본일마다 그날 유니버스 안에서 백분위 순위(−0.5~0.5)로 바꾼다(Gu·Kelly·Xiu 2020).
순위는 단위·분할·주가 수준에 무관하고 이상치를 누른다. 시장 국면 피처(날짜 공통)는 원값 그대로 두어
트리가 '국면 × 종목 특성' 상호작용(예: 모멘텀 붕괴, Daniel·Moskowitz 2016)을 배우게 한다.

유니버스(그날 유효): S&P500 구성종목 ∧ 실제 주가 ≥ $5 ∧ 252거래일 이상 이력.
라벨: horizon 거래일 뒤 총수익(Adj Close). y_rank = 그날 횡단면 순위, y_xs = 동일가중 평균 대비 초과,
y_spy·y_qqq = 지수 대비 초과. 벤치마크는 날짜 공통이라 순위 모델 입장에서 y_xs·y_qqq 는 같은 정렬이다.
"""
from __future__ import annotations

import logging

import numpy as np
import pandas as pd

from ml.alpha import panel

logger = logging.getLogger(__name__)

DATASET_PATH = panel.DATA_DIR / "dataset.parquet"
HORIZON = 20
SAMPLE_EVERY = 5

PRICE_FEATURES = [
    "mom_12_1", "mom_6_1", "mom_12_7", "rev_1m", "rev_1w", "lt_rev", "high52",
    "vol_1m", "vol_3m", "vol_ratio", "ivol", "beta", "max_1m", "skew_3m",
    "amihud", "dollar_vol", "abn_volume", "season", "ind_mom", "rsi_14", "dist_sma200",
]
FUND_FEATURES = ["size", "bm", "ep", "sp", "cfp", "gp_a", "roe", "accruals", "asset_growth"]
REGIME_FEATURES = ["mkt_mom_12m", "mkt_vol_1m", "vix", "mkt_dd", "xs_disp"]
ALL_FEATURES = PRICE_FEATURES + FUND_FEATURES + REGIME_FEATURES


def _rolling_beta_ivol(r: pd.DataFrame, m: pd.Series, window: int) -> tuple[pd.DataFrame, pd.DataFrame]:
    """롤링 시장 베타와 잔차 변동성 — E[xy]−E[x]E[y] 로 전 종목을 한 번에."""
    mean_r = r.rolling(window, min_periods=window // 2).mean()
    mean_m = m.rolling(window, min_periods=window // 2).mean()
    cov = r.mul(m, axis=0).rolling(window, min_periods=window // 2).mean() - mean_r.mul(mean_m, axis=0)
    var_m = (m * m).rolling(window, min_periods=window // 2).mean() - mean_m ** 2
    var_r = (r * r).rolling(window, min_periods=window // 2).mean() - mean_r ** 2
    beta = cov.div(var_m.replace(0, np.nan), axis=0)
    resid = (var_r - beta.pow(2).mul(var_m, axis=0)).clip(lower=0)
    return beta, np.sqrt(resid)


def _rsi(close: pd.DataFrame, period: int = 14) -> pd.DataFrame:
    d = close.diff()
    up = d.clip(lower=0).ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    return 100 - 100 / (1 + up / dn.replace(0, np.nan))


def _sector_of(tickers: list[str]) -> pd.Series:
    import sp500_meta
    sec = {panel.yf_symbol(k): v for k, v in sp500_meta.SECTOR.items()}
    return pd.Series({t: sec.get(t) for t in tickers})


def raw_features(px: dict[str, pd.DataFrame], fund: dict[str, pd.DataFrame]) -> dict[str, pd.DataFrame]:
    """종목 피처(순위 전 원값) wide 프레임 dict."""
    p, raw, vol = px["adj_close"], px["raw_close"], px["volume"]
    r = p.pct_change(fill_method=None)
    m = r["SPY"]
    f: dict[str, pd.DataFrame] = {}
    f["mom_12_1"] = p.shift(21) / p.shift(252) - 1            # Jegadeesh·Titman 1993
    f["mom_6_1"] = p.shift(21) / p.shift(126) - 1
    f["mom_12_7"] = p.shift(147) / p.shift(252) - 1           # Novy-Marx 2012 중간 모멘텀
    f["rev_1m"] = p / p.shift(21) - 1                         # Jegadeesh 1990 단기 반전
    f["rev_1w"] = p / p.shift(5) - 1
    f["lt_rev"] = p.shift(252) / p.shift(756) - 1             # DeBondt·Thaler 1985 장기 반전
    f["high52"] = p / p.rolling(252, min_periods=200).max()   # George·Hwang 2004
    f["vol_1m"] = r.rolling(21, min_periods=15).std()
    f["vol_3m"] = r.rolling(63, min_periods=40).std()
    f["vol_ratio"] = f["vol_1m"] / f["vol_3m"]
    beta, ivol = _rolling_beta_ivol(r, m, 252)
    f["beta"] = beta                                          # Frazzini·Pedersen 2014 BAB
    f["ivol"] = _rolling_beta_ivol(r, m, 63)[1]               # Ang·Hodrick·Xing·Zhang 2006
    f["max_1m"] = r.rolling(21, min_periods=15).max()         # Bali·Cakici·Whitelaw 2011
    f["skew_3m"] = r.rolling(63, min_periods=40).skew()
    dv = raw * vol
    f["amihud"] = (r.abs() / dv.replace(0, np.nan)).rolling(21, min_periods=15).mean()  # Amihud 2002
    f["dollar_vol"] = dv.rolling(21, min_periods=15).mean()
    f["abn_volume"] = vol.rolling(21, min_periods=15).mean() / vol.rolling(252, min_periods=150).mean()
    seas = [p.shift(252 * k - HORIZON) / p.shift(252 * k) - 1 for k in range(1, 6)]
    f["season"] = sum(s.fillna(0) for s in seas) / sum(s.notna().astype(float) for s in seas).replace(0, np.nan)
    f["rsi_14"] = _rsi(p)
    f["dist_sma200"] = p / p.rolling(200, min_periods=150).mean() - 1

    if fund:
        shares, eq, ni = fund["shares"], fund["equity"], fund["net_income"]
        mcap = shares * raw
        mcap = mcap.where(mcap > 0)
        gp = fund["gross_profit"].fillna(fund["revenue"] - fund["cogs"])
        assets = fund["assets"].where(fund["assets"] > 0)
        f["size"] = np.log(mcap)                              # Fama·French 1992
        f["bm"] = eq / mcap
        f["ep"] = ni / mcap
        f["sp"] = fund["revenue"] / mcap
        f["cfp"] = fund["cfo"] / mcap
        f["gp_a"] = gp / assets                               # Novy-Marx 2013
        f["roe"] = ni / eq.where(eq > 0)
        f["accruals"] = (ni - fund["cfo"]) / assets           # Sloan 1996
        f["asset_growth"] = assets / fund["assets_prev"].where(fund["assets_prev"] > 0) - 1  # Cooper·Gulen·Schill 2008
    return f


def regime_features(px: dict[str, pd.DataFrame], valid: pd.DataFrame) -> pd.DataFrame:
    spy = px["adj_close"]["SPY"]
    m = spy.pct_change(fill_method=None)
    out = pd.DataFrame(index=spy.index)
    out["mkt_mom_12m"] = spy / spy.shift(252) - 1
    out["mkt_vol_1m"] = m.rolling(21).std() * np.sqrt(252)
    out["vix"] = px["close"]["^VIX"] if "^VIX" in px["close"] else np.nan
    out["mkt_dd"] = spy / spy.rolling(252, min_periods=60).max() - 1
    rev = (px["adj_close"] / px["adj_close"].shift(21) - 1).where(valid)
    out["xs_disp"] = rev.std(axis=1)
    return out


def build_dataset(*, horizon: int = HORIZON, sample_every: int = SAMPLE_EVERY,
                  start: str = panel.UNIVERSE_START, save: bool = True) -> pd.DataFrame:
    """long 데이터셋 (date, ticker, t_idx, 피처…, 라벨…). t_idx = 거래일 순번(퍼지·엠바고 계산용)."""
    px = panel.load_prices()
    p = px["adj_close"]
    names = [c for c in p.columns if c not in panel.MARKET_TICKERS]
    member = panel.membership_mask(p.index, names)
    hist = p[names].notna().rolling(252, min_periods=252).sum() >= 250
    valid = member & (px["raw_close"][names] >= 5) & hist
    fund = panel.load_fundamentals(p.index, names)
    feats = raw_features({k: v for k, v in px.items()}, {k: v[names] for k, v in fund.items()})

    t_all = np.arange(len(p.index))
    sample = t_all[(p.index >= pd.Timestamp(start))][::sample_every]
    v = valid.iloc[sample]
    rows, cols = np.nonzero(v.to_numpy())
    out = pd.DataFrame({"date": p.index[sample][rows], "ticker": np.asarray(names)[cols],
                        "t_idx": sample[rows].astype(np.int32)})

    def ranked(frame: pd.DataFrame) -> np.ndarray:
        sub = frame.reindex(columns=names).iloc[sample].where(v)
        sub = sub.replace([np.inf, -np.inf], np.nan)
        return (sub.rank(axis=1, pct=True) - 0.5).to_numpy(dtype=np.float32)[rows, cols]

    sectors = _sector_of(names)
    for name in PRICE_FEATURES + FUND_FEATURES:
        if name == "ind_mom":
            continue
        if name in feats:
            out[name] = ranked(feats[name])
        else:
            out[name] = np.float32(np.nan)
    # 산업 모멘텀(Moskowitz·Grinblatt 1999): 그날 같은 섹터 종목의 6-1 모멘텀 순위 평균
    mom = feats["mom_6_1"].reindex(columns=names).iloc[sample].where(v)
    mom_rank = mom.rank(axis=1, pct=True) - 0.5
    ind = pd.DataFrame(np.nan, index=mom.index, columns=names)
    for sec, members in sectors.dropna().groupby(sectors.dropna()):
        cols_s = list(members.index)
        ind[cols_s] = np.repeat(mom_rank[cols_s].mean(axis=1).to_numpy()[:, None], len(cols_s), axis=1)
    out["ind_mom"] = (ind.where(v).rank(axis=1, pct=True) - 0.5).to_numpy(dtype=np.float32)[rows, cols]

    reg = regime_features(px, valid).iloc[sample].to_numpy(dtype=np.float32)
    for j, name in enumerate(REGIME_FEATURES):
        out[name] = reg[rows, j]

    # 운영 게이트 증거용: 같은 행의 단일 팩터 기준선(운영 RANKER_BASELINE_FEATURE=mom_126d 와 같은 정의),
    # 데이터 품질 플래그(그날 기준 −252~+horizon 거래일에 결측·거래량 0 봉이 없음), 당시 실제 가격.
    out["base_mom_126d"] = (p / p.shift(126) - 1).reindex(columns=names).iloc[sample].to_numpy(dtype=np.float32)[rows, cols]
    bad = (p[names].isna() | ~(px["volume"].reindex(columns=names) > 0)).astype(np.int8)
    bad_back = bad.rolling(253, min_periods=253).sum()
    bad_fwd = bad.rolling(horizon, min_periods=horizon).sum().shift(-horizon)
    out["clean"] = ((bad_back == 0) & (bad_fwd == 0)).iloc[sample].to_numpy()[rows, cols]
    out["price"] = px["raw_close"].reindex(columns=names).iloc[sample].to_numpy(dtype=np.float32)[rows, cols]

    # 라벨 — 총수익 기준. 미래가 없는 마지막 구간은 NaN(추론용 행).
    fwd = p.shift(-horizon) / p - 1
    fwd_s = fwd.reindex(columns=names).iloc[sample].where(v)
    y = fwd_s.to_numpy(dtype=np.float64)[rows, cols]
    out["y_ret"] = y.astype(np.float32)
    out["y_xs"] = (fwd_s.sub(fwd_s.mean(axis=1), axis=0)).to_numpy(dtype=np.float32)[rows, cols]
    out["y_rank"] = (fwd_s.rank(axis=1, pct=True) - 0.5).to_numpy(dtype=np.float32)[rows, cols]
    for bench, col in (("SPY", "y_spy"), ("QQQ", "y_qqq")):
        b = fwd[bench].iloc[sample].to_numpy()
        out[col] = (y - b[rows]).astype(np.float32)
    out = out.reset_index(drop=True)
    logger.info("데이터셋 %d행 · 표본일 %d · 종목 %d · 피처 %d", len(out), out["date"].nunique(),
                out["ticker"].nunique(), len(ALL_FEATURES))
    if save:
        out.to_parquet(DATASET_PATH, index=False)
    return out


def load_dataset() -> pd.DataFrame:
    return pd.read_parquet(DATASET_PATH)


# ── 운영 랭커 피처(ml.data_pipeline.build_stock_features) 를 패널 행에 맞춰 ─────────────

def _prod_one(args):
    ticker, df, market, bench, sector_id, dates = args
    from ml.data_pipeline import build_stock_features
    try:
        f = build_stock_features(ticker, df, market, qqq_close=bench, sector_id=sector_id)
    except Exception:
        return ticker, None
    f = f.reindex(dates)
    f.index = pd.MultiIndex.from_arrays([f.index, [ticker] * len(f)], names=["date", "ticker"])
    return ticker, f.astype(np.float32)


def prod_features(ds: pd.DataFrame, workers: int | None = None) -> pd.DataFrame:
    """ds 의 (date, ticker) 행마다 운영 랭커 피처(순위화 없음, 접두사 p_). fg_score 는 재현하지 않는다."""
    import os
    from multiprocessing import get_context

    import sp500_meta
    from ml.data_pipeline import _SECTOR_LABELS, index_multitf_rsi
    long = pd.read_parquet(panel.PRICES_PATH)
    long = long.drop_duplicates(["date", "ticker"], keep="last").set_index("date").sort_index()
    by = dict(tuple(long.groupby("ticker")))

    def adjusted(df: pd.DataFrame) -> pd.DataFrame:
        k = (df["adj_close"] / df["close"]).fillna(1.0)   # 운영 fetch_prices = auto_adjust=True
        return pd.DataFrame({"Open": df["open"] * k, "High": df["high"] * k, "Low": df["low"] * k,
                             "Close": df["adj_close"], "Volume": df["volume"]}).dropna(subset=["Close"])

    qqq = adjusted(by["QQQ"])["Close"]
    market = pd.DataFrame({"vix": by["^VIX"]["close"]})
    market = market.join(index_multitf_rsi(qqq), how="outer").ffill(limit=5)
    sector = {panel.yf_symbol(k): _SECTOR_LABELS.get(v, 0) for k, v in sp500_meta.SECTOR.items()}
    need = ds.groupby("ticker")["date"].apply(lambda s: pd.DatetimeIndex(s.unique()))
    jobs = [(t, adjusted(by[t]), market, qqq, sector.get(t, 0), need[t]) for t in need.index if t in by]
    parts = []
    with get_context("fork").Pool(workers or min(12, os.cpu_count() or 1)) as pool:
        for i, (_, f) in enumerate(pool.imap_unordered(_prod_one, jobs, chunksize=4)):
            if f is not None:
                parts.append(f)
            if i % 100 == 0:
                logger.info("운영 피처 %d/%d", i, len(jobs))
    prod = pd.concat(parts)
    prod.columns = [f"p_{c}" for c in prod.columns]
    return prod.reset_index()


def with_prod_features(ds: pd.DataFrame, workers: int | None = None) -> pd.DataFrame:
    return ds.merge(prod_features(ds, workers), on=["date", "ticker"], how="left")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ds = build_dataset()
    print(ds.describe().T.to_string())

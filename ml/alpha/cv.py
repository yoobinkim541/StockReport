"""ml/alpha/cv.py — 시계열 교차검증·표본 가중치·평가 지표 (López de Prado 2018, 7장·4장).

purged k-fold: 날짜 블록을 시험 구간으로 돌리되, 시험 라벨 (t, t+h] 와 겹치는 학습 표본은 지우고(퍼지)
시험 구간 뒤 embargo 거래일도 비운다. 같은 날짜의 종목들은 늘 같은 폴드에 있다(횡단면 누수 차단).

표본 가중치:
  uniq     평균 고유도 — 라벨 구간이 겹치는 표본 수의 역수를 구간 평균(4장 4.4)
  date     날짜마다 총가중치를 같게(종목 수가 많은 날이 학습을 지배하지 않게)
  decay_c  시간 감쇠(4장 4.5) — 가장 오래된 표본 c, 최신 1 로 선형(누적 고유도 축)
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class Split:
    train: np.ndarray
    test: np.ndarray


def purged_kfold(t_idx: np.ndarray, n_splits: int, horizon: int, embargo: int) -> list[Split]:
    days = np.unique(t_idx)
    blocks = np.array_split(days, n_splits)
    out = []
    for block in blocks:
        a, b = block[0], block[-1]
        test = np.flatnonzero((t_idx >= a) & (t_idx <= b))
        train = np.flatnonzero((t_idx + horizon < a) | (t_idx > b + horizon + embargo))
        out.append(Split(train, test))
    return out


def train_before(t_idx: np.ndarray, test_start: int, horizon: int) -> np.ndarray:
    """홀드아웃·워크포워드용: 라벨이 test_start 전에 끝난 표본만."""
    return np.flatnonzero(t_idx + horizon < test_start)


def sample_weights(t_idx: np.ndarray, scheme: str, horizon: int) -> np.ndarray:
    n = len(t_idx)
    if scheme == "none":
        return np.ones(n)
    days, inv, counts = np.unique(t_idx, return_inverse=True, return_counts=True)
    w = np.ones(n)
    parts = scheme.split("+")
    for part in parts:
        if part == "date":
            w *= (counts.mean() / counts)[inv]
        elif part == "uniq":
            lo, hi = days.min(), days.max() + horizon + 1
            conc = np.zeros(hi - lo + 1)
            for d in days:     # 표본일마다 라벨 구간 (d, d+h] 를 한 번 센다(종목 수와 무관한 상대 고유도)
                conc[d + 1 - lo:d + horizon + 1 - lo] += 1
            u = np.array([np.mean(1.0 / conc[d + 1 - lo:d + horizon + 1 - lo]) for d in days])
            w *= (u / u.mean())[inv]
        elif part.startswith("decay"):
            c = float(part.split("_")[1])
            pos = (np.arange(len(days)) / max(1, len(days) - 1))
            w *= (c + (1 - c) * pos)[inv]
        else:
            raise ValueError(f"unknown weight scheme {part}")
    return w / w.mean()


# ── 지표 ───────────────────────────────────────────────────────────────────────

def _rank_pct(values: np.ndarray, groups: np.ndarray) -> np.ndarray:
    s = pd.Series(values)
    return s.groupby(groups).rank(pct=True).to_numpy()


def daily_ic(pred: np.ndarray, y_rank: np.ndarray, dates: np.ndarray) -> pd.Series:
    """날짜별 Spearman IC (예측 순위 vs 실현 순위의 Pearson)."""
    df = pd.DataFrame({"d": dates, "p": _rank_pct(pred, dates), "y": y_rank})
    df = df.dropna()

    def corr(g):
        if len(g) < 10:
            return np.nan
        return np.corrcoef(g["p"], g["y"])[0, 1]
    return df.groupby("d")[["p", "y"]].apply(corr).dropna()


def evaluate(pred: np.ndarray, frame: pd.DataFrame, *, horizon: int, sample_every: int,
             cost_one_way: float = 0.001) -> dict:
    """OOS 예측 평가. frame 에 date, ticker, y_rank, y_xs, y_spy, y_qqq 필요.

    IC t값은 라벨이 겹치지 않는 표본일(h/sample_every 간격)만으로 계산해 과대평가를 피한다.
    북: h 거래일마다 리밸런스하는 상위 10% 동일가중(비용 = 교체비율 × 왕복), 상위−하위 롱숏.
    """
    dates = frame["date"].to_numpy()
    ic = daily_ic(pred, frame["y_rank"].to_numpy(), dates)
    step = max(1, horizon // sample_every)
    ud = np.sort(ic.index.unique())
    ic_nov = ic.loc[ud[::step]]
    df = frame[["date", "ticker", "y_xs", "y_spy", "y_qqq"]].copy()
    df["pred"] = pred
    df["pct"] = df.groupby("date")["pred"].rank(pct=True)
    reb = np.sort(df["date"].unique())[::step]
    top_x, top_spy, top_qqq, ls, costs, prev = [], [], [], [], [], None
    for d in reb:
        day = df[df["date"] == d].dropna(subset=["y_xs", "pred"])
        if len(day) < 20:
            continue
        top = day[day["pct"] > 0.9]
        bot = day[day["pct"] <= 0.1]
        if top.empty or bot.empty:
            continue
        top_x.append(top["y_xs"].mean())
        top_spy.append(top["y_spy"].mean())
        top_qqq.append(top["y_qqq"].mean())
        ls.append(top["y_xs"].mean() - bot["y_xs"].mean())
        pick = set(top["ticker"])
        turn = 1.0 if prev is None else 1 - len(pick & prev) / max(1, len(pick))
        costs.append(2 * cost_one_way * turn)
        prev = pick
    top_x, top_spy, ls, costs = map(np.asarray, (top_x, top_spy, ls, costs))
    top_spy = top_spy[np.isfinite(top_spy)]
    per_year = 252 / horizon
    net = top_x - costs

    def sharpe(x):
        return float(np.mean(x) / np.std(x, ddof=1) * np.sqrt(per_year)) if len(x) > 2 and np.std(x) > 0 else np.nan
    equity = np.cumprod(1 + net)
    mdd = float(np.max(1 - equity / np.maximum.accumulate(equity))) if len(equity) else np.nan
    return {
        "mean_ic": float(ic.mean()), "ic_std": float(ic.std()),
        "icir": float(ic.mean() / ic.std()) if ic.std() > 0 else np.nan,
        "ic_t_nonoverlap": float(ic_nov.mean() / ic_nov.std(ddof=1) * np.sqrt(len(ic_nov))) if len(ic_nov) > 2 else np.nan,
        "ic_pos_share": float((ic > 0).mean()),
        "n_dates": int(len(ic)), "n_rebalances": int(len(top_x)),
        "top_decile_xs": float(np.mean(top_x)) if len(top_x) else np.nan,
        "top_decile_spy": float(np.mean(top_spy)) if len(top_spy) else np.nan,
        "top_decile_qqq": float(np.nanmean(top_qqq)) if len(top_qqq) else np.nan,
        "turnover_cost": float(np.mean(costs)) if len(costs) else np.nan,
        "net_top_xs": float(np.mean(net)) if len(net) else np.nan,
        "net_top_xs_sharpe": sharpe(net),
        "long_short": float(np.mean(ls)) if len(ls) else np.nan,
        "long_short_sharpe": sharpe(ls),
        "net_top_mdd": mdd,
        "_net_series": net.tolist(),
        "_ls_series": ls.tolist(),
    }


def ic_series_by_period(pred: np.ndarray, frame: pd.DataFrame, freq: str = "YE") -> pd.Series:
    ic = daily_ic(pred, frame["y_rank"].to_numpy(), frame["date"].to_numpy())
    ic.index = pd.DatetimeIndex(ic.index)
    return ic.resample(freq).mean()

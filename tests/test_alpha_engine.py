import numpy as np
import pandas as pd
import pytest

from ml.alpha import engine, factors, panel


def _bars(ticker, dates, adj, close, volume):
    return pd.DataFrame({"date": pd.to_datetime(dates), "ticker": ticker, "adj_close": adj,
                         "close": close, "high": close, "low": close, "open": close,
                         "volume": volume, "splits": 0.0})


def test_merge_recent_rescales_history_so_returns_stay_continuous():
    d = ["2026-01-02", "2026-01-05", "2026-01-06"]
    old = pd.concat([
        _bars("DIV", d, [100.0, 102.0, 104.0], [100.0, 102.0, 104.0], 1e6),
        _bars("SPL", d, [200.0, 210.0, 220.0], [200.0, 210.0, 220.0], 1e6),
        _bars("GONE", d, [50.0, 51.0, 52.0], [50.0, 51.0, 52.0], 1e6),
    ])
    # 새로 받은 구간: DIV 는 배당으로 조정가가 1% 낮아짐, SPL 은 2:1 분할로 분할조정가가 절반
    new = pd.concat([
        _bars("DIV", d[1:] + ["2026-01-07"], [100.98, 102.96, 104.0], [102.0, 104.0, 105.0], 1e6),
        _bars("SPL", d[1:] + ["2026-01-07"], [105.0, 110.0, 111.0], [105.0, 110.0, 111.0], 2e6),
    ])
    out = panel.merge_recent(old, new).set_index(["ticker", "date"])
    div = out.loc["DIV", "adj_close"]
    assert div.iloc[1] / div.iloc[0] == pytest.approx(102.0 / 100.0)   # 이음매 수익률 보존
    assert div.iloc[0] == pytest.approx(99.0)
    assert out.loc[("DIV", pd.Timestamp("2026-01-02")), "close"] == pytest.approx(100.0)  # 분할 없음
    spl = out.loc["SPL"]
    assert spl["close"].iloc[0] == pytest.approx(100.0)
    assert spl["volume"].iloc[0] == pytest.approx(2e6)
    assert spl["close"].iloc[1] / spl["close"].iloc[0] == pytest.approx(210.0 / 200.0)
    assert out.loc["GONE", "adj_close"].tolist() == [50.0, 51.0, 52.0]   # 새 데이터 없는 종목은 그대로
    assert not out.index.duplicated().any()


def _synthetic_dataset(n_years=7, n_tickers=40, seed=0):
    rng = np.random.default_rng(seed)
    n_dates = n_years * 52
    dates = pd.bdate_range("2015-01-02", periods=n_dates * factors.SAMPLE_EVERY)[::factors.SAMPLE_EVERY]
    rows = []
    for i, d in enumerate(dates):
        signal = rng.uniform(-0.5, 0.5, n_tickers)
        y = 0.02 * signal + rng.normal(0, 0.05, n_tickers)
        rows.append(pd.DataFrame({
            "date": d, "ticker": [f"T{j:02d}" for j in range(n_tickers)],
            "t_idx": i * factors.SAMPLE_EVERY, "signal": signal, "y_qqq": y,
            "y_rank": pd.Series(y).rank(pct=True).to_numpy() - 0.5,
            "base_mom_126d": rng.normal(0, 0.1, n_tickers), "clean": True}))
    ds = pd.concat(rows, ignore_index=True)
    for name in factors.ALL_FEATURES:
        ds[name] = ds["signal"] if name == factors.ALL_FEATURES[0] else rng.uniform(-0.5, 0.5, len(ds))
    ds.loc[ds["date"] > dates[-5], ["y_qqq", "y_rank"]] = np.nan   # 라벨 미확정 꼬리
    return ds


def test_walk_forward_evidence_has_production_gate_shape(monkeypatch):
    monkeypatch.setattr(engine, "XGB_PARAMS", {"depth": 2, "n_estimators": 60})
    wf = engine.walk_forward(_synthetic_dataset())
    assert wf["purged"] is True
    assert wf["n_folds"] == len(wf["fold_ics"]) == engine.WF_FOLDS
    assert wf["mean_ic"] == pytest.approx(float(np.mean(wf["fold_ics"])))
    assert wf["mean_ic"] > 0.05
    for key in ("top_decile_excess", "transaction_cost", "mdd", "brier", "ece",
                "clean_mean_ic", "clean_top_decile_excess"):
        assert np.isfinite(wf[key]), key
    base = wf["baseline"]
    assert base["feature"] and all(np.isfinite(base[k]) for k in ("mean_ic", "mdd", "brier", "ece"))
    assert wf["mean_ic"] > base["mean_ic"] + 0.01


def test_ranking_filters_to_requested_universe_and_maps_symbols():
    scores = pd.DataFrame({"ticker": ["AAPL", "BRK-B", "XOM", "NVDA", "BAD"],
                           "score": [0.1, 0.3, 0.5, 0.2, np.nan], "price": 1.0, "obs_date": "2026-11-30"})
    out = engine.ranking(scores, ["NVDA", "AAPL", "BRK.B", "BAD", "MSFT"], top_n=10)
    assert out["ticker"].tolist() == ["BRK.B", "NVDA", "AAPL"]
    assert out["rank"].tolist() == [1, 2, 3]
    assert not out["surv_flag"].any()

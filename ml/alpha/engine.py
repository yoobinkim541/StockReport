"""ml/alpha/engine.py — S&P500 시점 구성(PIT) 패널로 학습하는 US 랭커 챌린저.

연구(docs/ML_ALPHA_RESEARCH.md §6)의 게이트 재현 단계에서 미리 정한 규칙으로 고른 설정:
  데이터  2005~ S&P500 재임 종목(편출 포함, Yahoo 에 남은 것) 일봉 — 현 운영(나스닥100 현재 구성 · 3년) 대신
  피처    운영 랭커 피처 그대로(ml.data_pipeline.build_stock_features, 접두사 p_)
  모델    운영과 같은 LGBMRanker(lambdarank, 날짜별 4분위 라벨)
  검증    운영 게이트와 같은 스키마의 purged walk-forward(최근 4년 · 4블록, 라벨 QQQ 초과수익)

채택은 기존 경로 그대로다: ranker.adopt_if_better → ranker_gate 통과 + 챔피언보다 WF IC 가 나쁘지 않을 때만.
CPU 만 쓴다(hermes). torch 를 import 하지 않는다.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from ml.alpha import cv, factors, models, panel

logger = logging.getLogger(__name__)

ENGINE = "alpha_sp500_pit"
FEATURE_PREFIX = "p_"
WF_FOLDS = 4
WF_YEARS = 4
SCORES_PATH = Path.home() / "reports" / "ml-cache" / "alpha_scores.parquet"
DIAG_PATH = Path.home() / "reports" / "ml-cache" / "alpha_ranker.pkl"   # 게이트 진단 json 이름의 기준


def feature_cols(ds: pd.DataFrame) -> list[str]:
    return [c for c in ds.columns if c.startswith(FEATURE_PREFIX)]


class AlphaModel:
    """LGBMRanker + 피처 순서. 예측은 순위 점수 — %수익이 아니다."""

    rank_scale = True

    def __init__(self, model, features: list[str]):
        self.model = model
        self.features = list(features)

    def predict(self, X) -> np.ndarray:
        if isinstance(X, pd.DataFrame):
            X = X.reindex(columns=self.features)
        return np.asarray(self.model.predict(np.asarray(X, dtype=np.float32))).ravel()

    @property
    def feature_importances_(self):
        return self.model.feature_importances_


# ── 데이터 ─────────────────────────────────────────────────────────────────────

def refresh_data(*, full_prices: bool = True) -> dict:
    """가격을 전 구간(주간 학습) 또는 최근 40일(매일 추론)만 새로 받는다. 이 설정은 SEC 재무를 쓰지 않는다."""
    tickers = sorted(set(panel.universe()) | set(panel.MARKET_TICKERS))
    if full_prices:
        panel.download_prices(tickers)
    else:
        panel.update_prices(tickers)
    return {"tickers": len(tickers)}


# ── 학습 ───────────────────────────────────────────────────────────────────────

def _fit(tr: pd.DataFrame, features: list[str]):
    X = tr[features].to_numpy(np.float32)
    _, model = models.fit_lgbm_rank_prod(X, tr["y_rank"].to_numpy(np.float32), None, tr["date"].to_numpy(), X[:1])
    return model


def labeled(ds: pd.DataFrame) -> pd.DataFrame:
    return ds[np.isfinite(ds["y_rank"]) & np.isfinite(ds["y_qqq"])].reset_index(drop=True)


def recent_blocks(lab: pd.DataFrame, *, n_folds: int = WF_FOLDS, years: int = WF_YEARS) -> list[np.ndarray]:
    """최근 years 년 표본일을 n_folds 개 연속 블록으로."""
    dates = np.sort(lab["date"].unique())
    test_dates = dates[dates > dates[-1] - np.timedelta64(int(365.25 * years), "D")]
    return list(np.array_split(test_dates, n_folds))


def gate_evidence(lab: pd.DataFrame, blocks: list[np.ndarray], predict) -> dict:
    """블록마다 그 시작 전에 라벨이 끝난 행만으로 predict(tr, te) → 운영 walk_forward_backtest 와 같은 키의 증거.

    IC 는 운영 정의(월별 풀링 Spearman, 라벨 = QQQ 초과수익), 북·보정·clean 은 ranker._wf_evidence 그대로.
    """
    from ml.ranker import _monthly_ic, _wf_evidence
    frames, fold_ics, fold_top = [], [], []
    for k, block in enumerate(blocks):
        te = lab[lab["date"].isin(block)]
        tr = lab.iloc[cv.train_before(lab["t_idx"].to_numpy(), int(te["t_idx"].min()), factors.HORIZON)]
        pred = np.asarray(predict(tr, te), dtype=float)
        monthly = _monthly_ic(pred, te["y_qqq"].to_numpy(), pd.DatetimeIndex(te["date"]))
        if not len(monthly):
            continue
        fold_ics.append(float(monthly.mean()))
        top = pred >= np.nanpercentile(pred, 90)
        fold_top.append(float(te["y_qqq"].to_numpy()[top].mean()))
        frames.append(pd.DataFrame({
            "fold": k, "date": te["date"].to_numpy(), "ticker": te["ticker"].to_numpy(), "pred": pred,
            "baseline": te["base_mom_126d"].to_numpy(dtype=float), "y": te["y_qqq"].to_numpy(dtype=float),
            "clean": te["clean"].astype(bool).to_numpy()}))
        logger.info("WF 폴드 %d: 학습 %d행(~%s) · 시험 %s~%s · IC %+.4f", k, len(tr),
                    pd.Timestamp(tr["date"].max()).date(), pd.Timestamp(block[0]).date(),
                    pd.Timestamp(block[-1]).date(), fold_ics[-1])
    if not fold_ics:
        return {"mean_ic": None, "n_folds": 0, "fold_ics": []}
    # 표본일이 주 1회라 북 리밸런스 간격(20거래일)은 표본일 단위로 horizon / sample_every
    evidence, baseline = _wf_evidence(pd.concat(frames, ignore_index=True),
                                      factors.HORIZON // factors.SAMPLE_EVERY)
    ics = np.asarray(fold_ics)
    std = float(ics.std()) if len(ics) > 1 else 0.0
    return {"mean_ic": float(ics.mean()), "std_ic": std,
            "icir": float(ics.mean() / std) if std > 0 else 0.0, "n_folds": len(fold_ics),
            "fold_ics": fold_ics, "fold_top10_rets": fold_top, **evidence, "baseline": baseline,
            "purged": True, "embargo": factors.HORIZON}


def walk_forward(ds: pd.DataFrame, *, n_folds: int = WF_FOLDS, years: int = WF_YEARS) -> dict:
    """운영 게이트 증거: 최근 years 년을 n_folds 블록으로 나눈 purged walk-forward."""
    lab = labeled(ds)
    feats = feature_cols(ds)
    wf = gate_evidence(lab, recent_blocks(lab, n_folds=n_folds, years=years),
                       lambda tr, te: AlphaModel(_fit(tr, feats), feats).predict(te))
    return {**wf, "backend": "lightgbm", "use_ranker": True}


def train(*, refresh: bool = True, ds: pd.DataFrame | None = None):
    """챌린저 RankerResult. refresh=True 면 가격 전 구간을 새로 받는다. ds 는 운영 피처(p_) 포함."""
    from ml import gbdt_adapters as gbdt
    from ml.ranker import RankerResult
    data_meta = refresh_data(full_prices=True) if refresh else {}
    if ds is None:
        ds = factors.with_prod_features(factors.build_dataset(save=False))
    feats = feature_cols(ds)
    wf = walk_forward(ds)
    baseline = wf.pop("baseline", None) or {}
    lab = ds[np.isfinite(ds["y_rank"])]
    model = AlphaModel(_fit(lab, feats), feats)
    train_end = str(pd.Timestamp(lab["date"].max()).date())

    def metric(key):
        v = wf.get(key)
        return float(v) if v is not None and np.isfinite(v) else float("nan")

    return RankerResult(
        model=model, feature_names=feats, train_end_date=train_end,
        oos_ic=metric("mean_ic"), oos_icir=metric("icir"),
        oos_top_decile_ret=metric("top_decile_excess"), oos_hit_rate=metric("top_decile_hit_rate"),
        feature_importance=gbdt.feature_importance(model, feats),
        meta={
            "engine": ENGINE, "backend": "lightgbm", "backend_label": "LightGBM 랭커 · S&P500 PIT",
            "model_type": "AlphaModel", "use_ranker": True, "surface": "us_ranker", "horizon": "20d",
            "model_version": f"us_ranker-{ENGINE}-{train_end}", "fit_scope": "all_labeled",
            "n_train": int(len(lab)), "n_tickers": int(lab["ticker"].nunique()),
            "trained_at": datetime.now(timezone.utc).isoformat(),
            "data_coverage": {"train_valid_rows": int(len(lab)), "train_total_rows": int(len(ds)),
                              "first_date": str(pd.Timestamp(ds["date"].min()).date()), **data_meta},
            "validation_metrics": wf, "validation_baseline": baseline,
        },
    )


# ── 오늘 점수 ──────────────────────────────────────────────────────────────────

def score_today(result, *, refresh: bool = True, max_cache_hours: float = 12.0) -> pd.DataFrame:
    """현재 S&P500 구성종목의 최신 거래일 점수(ticker, score, price, obs_date). 같은 모델·12시간 안이면 캐시."""
    version = (result.meta or {}).get("model_version")
    if SCORES_PATH.exists():
        cached = pd.read_parquet(SCORES_PATH)
        fresh = (pd.Timestamp.now(tz="UTC") - pd.Timestamp(cached["computed_at"].iloc[0])).total_seconds() < max_cache_hours * 3600
        if fresh and cached["model_version"].iloc[0] == version:
            return cached
    if refresh:
        refresh_data(full_prices=False)
    px_last = pd.read_parquet(panel.PRICES_PATH, columns=["date"])["date"].max()
    ds = factors.build_dataset(start=str((px_last - pd.Timedelta(days=10)).date()), sample_every=1, save=False)
    last = factors.with_prod_features(ds[ds["date"] == ds["date"].max()].reset_index(drop=True))
    out = pd.DataFrame({"ticker": last["ticker"].to_numpy(), "score": result.model.predict(last),
                        "price": last["price"].to_numpy(dtype=float),
                        "obs_date": pd.Timestamp(last["date"].max()).date().isoformat()})
    out["model_version"] = version
    out["computed_at"] = pd.Timestamp.now(tz="UTC").isoformat()
    SCORES_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = SCORES_PATH.with_suffix(".parquet.tmp")
    out.to_parquet(tmp, index=False)
    tmp.replace(SCORES_PATH)
    return out


def ranking(scores: pd.DataFrame, tickers: list[str] | None, top_n: int) -> pd.DataFrame:
    """rank_today 형식(ticker, score, rank, price, obs_date, surv_flag). tickers 가 있으면 그 안에서만.

    점수는 S&P500 전체 횡단면에서 계산한 그대로다 — 요청 유니버스(예: 나스닥100) 중 S&P500 밖 종목은 빠진다.
    """
    df = scores[["ticker", "score", "price", "obs_date"]].copy()
    if tickers:
        want = {panel.yf_symbol(t): t for t in tickers if t}
        df = df[df["ticker"].isin(want)]
        df["ticker"] = df["ticker"].map(want)
    df = df[np.isfinite(df["score"])].sort_values("score", ascending=False).head(top_n).reset_index(drop=True)
    df["surv_flag"] = False      # PIT 패널로 학습 — 현재 구성종목 생존편향 페널티 대상 아님
    df["rank"] = range(1, len(df) + 1)
    return df


if __name__ == "__main__":
    import argparse
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser(description="알파 챌린저 학습·게이트 증거 출력(채택하지 않음)")
    ap.add_argument("--no-refresh", action="store_true")
    a = ap.parse_args()
    from ml.ranker import format_validation_lines
    res = train(refresh=not a.no_refresh)
    print("\n".join(format_validation_lines(res)))

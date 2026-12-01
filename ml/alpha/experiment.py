"""ml/alpha/experiment.py — 가설 검증 실험.

단계
  prod      운영 피처(build_stock_features) 복제본을 같은 패널 행에 맞춰 만든다
  cv        홀드아웃 이전 구간에서 purged 6-fold(embargo 20일)로 모델·피처·가중치 비교
  holdout   최종 후보만 마지막 2년(선택 과정에 한 번도 안 쓴 구간)에서 1회 평가
  wf        연 1회 재학습 walk-forward(2012~홀드아웃 전) — 과거만으로 학습하므로 최근성(시간 감쇠·학습 창)을
            공정하게 평가한다. k-fold 는 시험 구간 뒤 데이터로도 학습해 최근성 효과를 원리적으로 못 잡는다.
  report    PBO(CSCV)·DSR 포함 요약 JSON

모든 결과: ~/reports/ml-alpha/results/
"""
from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from ml.alpha import cv, engine, factors, models, panel

logger = logging.getLogger(__name__)

RESULTS = panel.DATA_DIR / "results"
PROD_PATH = panel.DATA_DIR / "prod_features.parquet"
HOLDOUT_START = pd.Timestamp("2024-11-01")
N_SPLITS = 6
EMBARGO = 20
H, STEP = factors.HORIZON, factors.SAMPLE_EVERY


@dataclass
class Config:
    name: str
    model: str                    # FITTERS 키 또는 factor:<col>
    features: str                 # FEATURE_SETS 키
    weight: str = "date"
    params: dict = field(default_factory=dict)


def feature_sets(ds: pd.DataFrame) -> dict[str, list[str]]:
    prod = [c for c in ds.columns if c.startswith("p_")]
    return {
        "price": factors.PRICE_FEATURES,
        "price_fund": factors.PRICE_FEATURES + factors.FUND_FEATURES,
        "price_regime": factors.PRICE_FEATURES + factors.REGIME_FEATURES,
        "all": factors.ALL_FEATURES,
        "prod": prod,
        "all+prod": factors.ALL_FEATURES + prod,
    }


def load(with_prod: bool = True) -> pd.DataFrame:
    ds = factors.load_dataset()
    if with_prod and PROD_PATH.exists():
        prod = pd.read_parquet(PROD_PATH)
        ds = ds.merge(prod, on=["date", "ticker"], how="left")
    return ds


# ── 학습·평가 ──────────────────────────────────────────────────────────────────

def _fit_predict(cfg: Config, tr: pd.DataFrame, te: pd.DataFrame, cols: list[str]) -> np.ndarray:
    if cfg.model.startswith("factor:"):
        return te[cfg.model.split(":", 1)[1]].to_numpy(dtype=float)
    params = dict(cfg.params)
    window = params.pop("window_years", None)
    if window:                         # 고정 학습 창: 시험 시작 전 N년만
        tr = tr[tr["date"] >= te["date"].min() - pd.DateOffset(years=window)]
    y = tr["y_rank"].to_numpy(np.float32)
    if params.pop("placebo", False):   # 누수 점검: 날짜 안에서 라벨을 섞으면 IC 는 0 근처여야 한다
        rng = np.random.default_rng(0)
        y = tr.assign(_y=y).groupby("date")["_y"].transform(lambda s: rng.permutation(s.to_numpy())).to_numpy(np.float32)
    w = cv.sample_weights(tr["t_idx"].to_numpy(), cfg.weight, H)
    pred, _ = models.FITTERS[cfg.model](
        tr[cols].to_numpy(np.float32), y, w, tr["date"].to_numpy(),
        te[cols].to_numpy(np.float32), t_idx_tr=tr["t_idx"].to_numpy(), horizon=H, **params)
    return np.asarray(pred, dtype=float)


def _ensemble(members: list[str], kind: str, frame: pd.DataFrame) -> np.ndarray:
    """구성원 OOS(또는 홀드아웃) 예측의 날짜별 순위 평균 — 추가 학습 없음."""
    parts = []
    for n in members:
        p = pd.read_parquet(RESULTS / f"{kind}_{n}.parquet")
        pred = frame[["date", "ticker"]].merge(p, on=["date", "ticker"], how="left")["pred"]
        parts.append(pred.groupby(frame["date"].to_numpy()).rank(pct=True).to_numpy())
    return np.nanmean(parts, axis=0)


def run_cv(cfg: Config, ds: pd.DataFrame, sets: dict) -> dict:
    cols = sets.get(cfg.features, [])
    ens = _ensemble(cfg.model[4:].split("+"), "oos", ds) if cfg.model.startswith("ens:") else None
    oos = np.full(len(ds), np.nan)
    fold_ic = []
    t0 = time.time()
    for k, sp in enumerate(cv.purged_kfold(ds["t_idx"].to_numpy(), N_SPLITS, H, EMBARGO)):
        te = ds.iloc[sp.test]
        if ens is not None:
            pred = ens[sp.test]
        else:
            tr = ds.iloc[sp.train]
            pred = _fit_predict(cfg, tr[np.isfinite(tr["y_rank"])], te, cols)
        oos[sp.test] = pred
        fold_ic.append(float(cv.daily_ic(pred, te["y_rank"].to_numpy(), te["date"].to_numpy()).mean()))
    m = cv.evaluate(oos, ds, horizon=H, sample_every=STEP)
    m.update(name=cfg.name, model=cfg.model, features=cfg.features, weight=cfg.weight, params=cfg.params,
             fold_ics=fold_ic, seconds=round(time.time() - t0, 1))
    RESULTS.mkdir(parents=True, exist_ok=True)
    pd.DataFrame({"date": ds["date"], "ticker": ds["ticker"], "pred": oos}).to_parquet(
        RESULTS / f"oos_{cfg.name}.parquet", index=False)
    logger.info("%-28s IC %+.4f (t %.2f) 폴드 %s · 상위10%% 순초과 %+.2f%% · LS SR %.2f · %.0fs",
                cfg.name, m["mean_ic"], m["ic_t_nonoverlap"], " ".join(f"{x:+.3f}" for x in fold_ic),
                m["net_top_xs"] * 100, m["long_short_sharpe"], m["seconds"])
    return m


def run_holdout(cfg: Config, ds: pd.DataFrame, sets: dict) -> dict:
    """홀드아웃 시작 전에 라벨이 끝난 행으로 학습 → 홀드아웃 2년 1회 평가."""
    cols = sets.get(cfg.features, [])
    te = ds[(ds["date"] >= HOLDOUT_START) & np.isfinite(ds["y_rank"])]
    if cfg.model.startswith("ens:"):
        pred = _ensemble(cfg.model[4:].split("+"), "holdout", te.reset_index(drop=True))
    else:
        start = int(te["t_idx"].min())
        tr = ds.iloc[cv.train_before(ds["t_idx"].to_numpy(), start, H)]
        pred = _fit_predict(cfg, tr[np.isfinite(tr["y_rank"])], te, cols)
    m = cv.evaluate(pred, te.reset_index(drop=True), horizon=H, sample_every=STEP)
    m.update(name=cfg.name, period=f"{te['date'].min().date()}~{te['date'].max().date()}",
             yearly_ic={str(k.year): round(float(v), 4) for k, v in
                        cv.ic_series_by_period(pred, te.reset_index(drop=True)).items()})
    pd.DataFrame({"date": te["date"].to_numpy(), "ticker": te["ticker"].to_numpy(), "pred": pred}).to_parquet(
        RESULTS / f"holdout_{cfg.name}.parquet", index=False)
    logger.info("[holdout] %-24s IC %+.4f (t %.2f) · 상위10%% 순초과 %+.2f%% (QQQ대비 %+.2f%%) · LS SR %.2f",
                cfg.name, m["mean_ic"], m["ic_t_nonoverlap"], m["net_top_xs"] * 100,
                m["top_decile_qqq"] * 100, m["long_short_sharpe"])
    return m


WF_FIRST_YEAR = 2012


def run_wf(cfg: Config, ds: pd.DataFrame, sets: dict) -> dict:
    """테스트 연도 Y 마다 Y 시작 전에 라벨이 끝난 행으로 재학습 → Y 예측. 연도별 IC 와 전체 지표."""
    cols = sets.get(cfg.features, [])
    years = [y for y in sorted(ds["date"].dt.year.unique()) if y >= WF_FIRST_YEAR]
    test_m = (ds["date"].dt.year >= WF_FIRST_YEAR).to_numpy()
    ens = _ensemble(cfg.model[4:].split("+"), "wf", ds) if cfg.model.startswith("ens:") else None
    oos = np.full(len(ds), np.nan)
    t0 = time.time()
    for year in years:
        idx = np.flatnonzero((ds["date"].dt.year == year).to_numpy())
        te = ds.iloc[idx]
        if ens is not None:
            oos[idx] = ens[idx]
            continue
        tr = ds.iloc[cv.train_before(ds["t_idx"].to_numpy(), int(te["t_idx"].min()), H)]
        oos[idx] = _fit_predict(cfg, tr[np.isfinite(tr["y_rank"])], te, cols)
    frame = ds[test_m].reset_index(drop=True)
    pred = oos[test_m]
    m = cv.evaluate(pred, frame, horizon=H, sample_every=STEP)
    yearly = cv.ic_series_by_period(pred, frame)
    m.update(name=cfg.name, model=cfg.model, features=cfg.features, weight=cfg.weight, params=cfg.params,
             yearly_ic={str(k.year): round(float(v), 4) for k, v in yearly.items()},
             years_positive=int((yearly > 0).sum()), n_years=int(len(yearly)),
             seconds=round(time.time() - t0, 1))
    pd.DataFrame({"date": ds["date"], "ticker": ds["ticker"], "pred": oos}).to_parquet(
        RESULTS / f"wf_{cfg.name}.parquet", index=False)
    logger.info("[wf] %-26s IC %+.4f (t %.2f) · 양(+)연도 %d/%d · 최근3년 %s · 상위10%% 순초과 %+.2f%% · LS SR %.2f · %.0fs",
                cfg.name, m["mean_ic"], m["ic_t_nonoverlap"], m["years_positive"], m["n_years"],
                " ".join(f"{v:+.3f}" for v in yearly.iloc[-3:]), m["net_top_xs"] * 100,
                m["long_short_sharpe"], m["seconds"])
    return m


def _strip(m: dict) -> dict:
    return {k: v for k, v in m.items() if not k.startswith("_")}


def stage_cv(configs: list[Config], tag: str) -> list[dict]:
    ds = load()
    pre = ds[ds["date"] < HOLDOUT_START].reset_index(drop=True)
    pre = pre[np.isfinite(pre["y_rank"])].reset_index(drop=True)
    sets = feature_sets(pre)
    out = [run_cv(c, pre, sets) for c in configs]
    path = RESULTS / f"cv_{tag}.json"
    path.write_text(json.dumps([_strip(m) for m in out], ensure_ascii=False, indent=1, default=float))
    series = {m["name"]: m["_net_series"] for m in out}
    (RESULTS / f"cv_{tag}_series.json").write_text(json.dumps(series))
    return out


def stage_wf(configs: list[Config], tag: str) -> list[dict]:
    ds = load()
    pre = ds[(ds["date"] < HOLDOUT_START) & np.isfinite(ds["y_rank"])].reset_index(drop=True)
    sets = feature_sets(pre)
    out = [run_wf(c, pre, sets) for c in configs]
    (RESULTS / f"wf_{tag}.json").write_text(json.dumps([_strip(m) for m in out], ensure_ascii=False,
                                                      indent=1, default=float))
    return out


def pbo_dsr(names: list[str], best: str) -> dict:
    """선택 과정 전체(시도한 config 전부)의 과적합 확률과 최선 config 의 deflated Sharpe."""
    from ml.validation import deflated_sharpe_ratio, pbo_cscv
    ds = load(with_prod=False)
    pre = ds[(ds["date"] < HOLDOUT_START) & np.isfinite(ds["y_rank"])].reset_index(drop=True)
    ics = {}
    for n in names:
        p = pd.read_parquet(RESULTS / f"oos_{n}.parquet")
        ics[n] = cv.daily_ic(p["pred"].to_numpy(), pre["y_rank"].to_numpy(), pre["date"].to_numpy())
    mat = pd.DataFrame(ics).dropna()
    step = H // STEP
    mat = mat.iloc[::step]                      # 겹치지 않는 표본일만
    pbo = pbo_cscv(mat.to_numpy(), n_splits=10)
    series = {}
    for f in RESULTS.glob("cv_*_series.json"):
        series.update(json.loads(f.read_text()))
    trial_sr = [np.mean(s) / np.std(s, ddof=1) for n, s in series.items() if n in names and len(s) > 2 and np.std(s) > 0]
    dsr = deflated_sharpe_ratio(series[best], n_trials=len(names), trial_sharpes=trial_sr)
    return {"pbo": None if pbo is None else pbo["pbo"], "n_configs": len(names), "best": best,
            "dsr_best_net_top": dsr}


CV_STAGE1 = [
    Config("factor_mom_12_1", "factor:mom_12_1", "all", "none"),
    Config("factor_mom_6_1", "factor:mom_6_1", "all", "none"),
    Config("prod_replica", "lgbm_rank_prod", "prod", "none"),
    Config("lgbm_prod_on_all", "lgbm_rank_prod", "all", "none"),
    Config("ridge_all", "ridge", "all"),
    Config("xgb_price", "xgb", "price"),
    Config("xgb_price_fund", "xgb", "price_fund"),
    Config("xgb_all", "xgb", "all"),
    Config("xgb_all_d4", "xgb", "all", params={"depth": 4, "n_estimators": 800}),
    Config("xgb_rank_all", "xgb", "all", params={"objective": "rank"}),
    Config("mlp_mse_all", "mlp", "all"),
    Config("mlp_ic_all", "mlp", "all", params={"loss": "ic"}),
    Config("placebo_xgb_all", "xgb", "all", params={"placebo": True}),
]

# 1단계 결과(GBDT > MLP, 펀더멘털 효과 작음)를 보고 좁힌 2단계 — 시도 수는 DSR 의 n_trials 에 모두 들어간다
CV_STAGE2 = [
    Config("xgb_all_d3", "xgb", "all", params={"depth": 3, "n_estimators": 1200}),
    Config("xgb_all_d4_slow", "xgb", "all", params={"depth": 4, "lr": 0.01, "n_estimators": 2400}),
    Config("xgb_all_d4_mcw1k", "xgb", "all", params={"depth": 4, "n_estimators": 800, "min_child_weight": 1000}),
    Config("xgb_rank_all_d4", "xgb", "all", params={"objective": "rank", "depth": 4, "n_estimators": 800}),
    Config("mlp_ic_gkx", "mlp", "all", params={"loss": "ic", "hidden": (32, 16, 8), "dropout": 0.2,
                                                "weight_decay": 1e-3, "lr": 1e-3, "max_steps": 6000}),
    Config("mlp_ic_wide", "mlp", "all", params={"loss": "ic", "hidden": (128, 64, 32), "dropout": 0.3,
                                                 "weight_decay": 1e-3, "lr": 1e-3, "max_steps": 6000}),
    Config("ens_xgb_rank", "ens:xgb_all_d4+xgb_rank_all", "all"),
    Config("ens_xgb_rank_mlp", "ens:xgb_all_d4+xgb_rank_all+mlp_ic_all", "all"),
    # 운영 반영 판단용 — SEC 재무 없이(가격+레짐) 성능이 유지되는가
    Config("xgb_price_d3", "xgb", "price", params={"depth": 3, "n_estimators": 1200}),
    Config("xgb_price_regime_d3", "xgb", "price_regime", params={"depth": 3, "n_estimators": 1200}),
]

# 홀드아웃에서 k-fold 승자가 무너진 뒤의 3단계 — 과거만으로 학습하는 walk-forward 로 최근성·피처 출처 비교.
# 이 단계부터 홀드아웃은 이미 한 번 본 구간이므로 '오염된 참고치'로만 보고한다.
D3 = {"depth": 3, "n_estimators": 1200}
WF_SET = [
    Config("factor_mom_12_1", "factor:mom_12_1", "all", "none"),
    Config("prod_replica", "lgbm_rank_prod", "prod", "none"),
    Config("prod_replica_win5", "lgbm_rank_prod", "prod", "none", params={"window_years": 5}),
    Config("xgb_prod_d3", "xgb", "prod", params=dict(D3)),
    Config("xgb_all_d3", "xgb", "all", params=dict(D3)),
    Config("xgb_all_d3_decay", "xgb", "all", "date+decay_0.25", params=dict(D3)),
    Config("xgb_all_d3_win5", "xgb", "all", params={**D3, "window_years": 5}),
    Config("xgb_all_d3_win3", "xgb", "all", params={**D3, "window_years": 3}),
    Config("xgb_allprod_d3", "xgb", "all+prod", params=dict(D3)),
    Config("xgb_allprod_d3_win5", "xgb", "all+prod", params={**D3, "window_years": 5}),
    Config("lgbm_rank_allprod", "lgbm_rank_prod", "all+prod", "none"),
    Config("xgb_rank_allprod_d4", "xgb", "all+prod", params={"objective": "rank", "depth": 4, "n_estimators": 800}),
    Config("mlp_ic_allprod", "mlp", "all+prod", params={"loss": "ic"}),
    Config("ens_prod_xgb_all", "ens:prod_replica+xgb_all_d3", "all"),
    Config("ens_prod_xgb_allprod", "ens:prod_replica+xgb_allprod_d3", "all"),
]

# 4단계 — 운영 게이트(최근 4년 · QQQ 초과 · ranker._wf_evidence)를 그대로 재현해 후보를 판정한다.
# 이 구간은 이미 본 홀드아웃과 겹치므로 후보·규칙을 실행 전에 고정한다(가중치 튜닝 없음, 동일가중 순위 평균만):
#   통과 = gate 구간 recommendation_gate 통과 ∧ pre 구간(2012~게이트 시작 전 해, 연 단위 폴드)에서도
#          ic_improvement·cost_adjusted_excess 통과. 여럿이면 pre 구간 IC 최고.
GATE_SET = [
    Config("xgb_all_d3", "xgb", "all", params=dict(D3)),                       # 현 챌린저
    Config("prod_replica", "lgbm_rank_prod", "prod", "none"),                  # 운영 방식 그대로(PIT 패널)
    Config("xgb_prod_d3", "xgb", "prod", params=dict(D3)),
    Config("xgb_allprod_d3", "xgb", "all+prod", params=dict(D3)),              # 한 모델에 두 피처군
    Config("ens_prod_xgb_all", "ens:prod_replica+xgb_all_d3", "all"),          # 운영 방식 + 논문 팩터
    Config("ens_prod_xgb_allprod", "ens:prod_replica+xgb_allprod_d3", "all"),
    Config("ens_xgbprod_xgball", "ens:xgb_prod_d3+xgb_all_d3", "all"),
]
GATE_PASS_PRE = ("ic_improvement", "cost_adjusted_excess")


def gate_blocks(lab: pd.DataFrame) -> dict[str, list[np.ndarray]]:
    gate = engine.recent_blocks(lab)
    years = pd.DatetimeIndex(lab["date"].unique())
    pre = [np.sort(years[years.year == y].to_numpy()) for y in range(WF_FIRST_YEAR, pd.Timestamp(gate[0][0]).year)]
    return {"pre": pre, "gate": gate}


def run_gate(cfg: Config, lab: pd.DataFrame, sets: dict, blocks: dict) -> dict:
    from ml.recommendation_validation import recommendation_gate
    known = all_configs()
    members = [known[n] for n in cfg.model[4:].split("+")] if cfg.model.startswith("ens:") else [cfg]

    def predict(tr: pd.DataFrame, te: pd.DataFrame) -> np.ndarray:
        if len(members) == 1:
            return _fit_predict(cfg, tr, te, sets[cfg.features])
        ranks = [pd.Series(_fit_predict(m, tr, te, sets[m.features])).groupby(te["date"].to_numpy()).rank(pct=True)
                 for m in members]
        return np.nanmean([r.to_numpy() for r in ranks], axis=0)

    out = {"name": cfg.name, "model": cfg.model, "features": cfg.features}
    for period, bl in blocks.items():
        m = engine.gate_evidence(lab, bl, predict)
        base = m.pop("baseline", {}) or {}
        g = recommendation_gate(m, base)
        out[period] = {"passed": g["passed"], "reasons": g["reasons"], "checks": g["checks"],
                       "baseline": base, **{k: v for k, v in m.items() if not isinstance(v, (dict,))}}
        logger.info("[gate:%s] %-22s IC %+.4f (기준 %+.4f) · 상위10%% %+.2f%% − 비용 %.2f%% · MDD %.3f/%.3f · "
                    "Brier %.5f/%.5f · clean IC %+.4f 순초과 %+.2f%% → %s", period, cfg.name, m["mean_ic"],
                    base.get("mean_ic", np.nan), m["top_decile_excess"] * 100, m["transaction_cost"] * 100,
                    m["mdd"], base.get("mdd", np.nan), m["brier"], base.get("brier", np.nan),
                    m["clean_mean_ic"], (m["clean_top_decile_excess"] or np.nan) * 100,
                    "PASS" if g["passed"] else ",".join(g["reasons"]))
    out["selected_ok"] = bool(out["gate"]["passed"] and all(out["pre"]["checks"].get(c) for c in GATE_PASS_PRE))
    return out


def stage_gate(configs: list[Config]) -> list[dict]:
    ds = load()
    sets = feature_sets(ds)
    lab = engine.labeled(ds)
    blocks = gate_blocks(lab)
    res = [run_gate(c, lab, sets, blocks) for c in configs]
    ok = [r for r in res if r["selected_ok"]]
    pick = max(ok, key=lambda r: r["pre"]["mean_ic"])["name"] if ok else None
    (RESULTS / "gate_set.json").write_text(json.dumps({"selected": pick, "n_trials": len(res), "results": res},
                                                      ensure_ascii=False, indent=1, default=float))
    logger.info("게이트 재현 선택: %s (후보 %d)", pick, len(res))
    return res


def weight_stage(base: Config) -> list[Config]:
    out = []
    for w in ("none", "uniq", "decay_0.5", "date+decay_0.5", "date+decay_0.25", "date+uniq"):
        out.append(Config(f"{base.name}__w_{w}", base.model, base.features, w, dict(base.params)))
    return out


def all_configs() -> dict[str, Config]:
    known = {c.name: c for c in WF_SET + CV_STAGE1 + CV_STAGE2}
    for c in list(known.values()):
        for wc in weight_stage(c):
            known[wc.name] = wc
    return known


def report() -> dict:
    """시도한 모든 config(플라시보 제외)의 CV 요약 + PBO·DSR."""
    rows = []
    for f in sorted(RESULTS.glob("cv_*.json")):
        if not f.name.endswith("_series.json"):
            rows += json.loads(f.read_text())
    rows = {r["name"]: r for r in rows if not r["name"].startswith("placebo")}
    trained = [n for n, r in rows.items() if not r["model"].startswith("factor:")]
    best = max(trained, key=lambda n: rows[n]["mean_ic"])
    out = {"best_by_cv_ic": best, **pbo_dsr(list(rows), best),
           "table": sorted(({k: r[k] for k in ("name", "mean_ic", "ic_t_nonoverlap", "icir", "net_top_xs",
                                                 "long_short_sharpe", "fold_ics")} for r in rows.values()),
                           key=lambda r: -r["mean_ic"])}
    (RESULTS / "report.json").write_text(json.dumps(out, ensure_ascii=False, indent=1, default=float))
    logger.info("best %s · PBO %s · DSR %s · configs %d", best, out["pbo"], out["dsr_best_net_top"], out["n_configs"])
    return out


if __name__ == "__main__":
    import argparse
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser()
    ap.add_argument("stage", choices=["dataset", "prod", "cv", "weights", "holdout", "report", "wf", "gate"])
    ap.add_argument("--set", default="stage1", choices=["stage1", "stage2"])
    ap.add_argument("--only", nargs="*", default=None)
    ap.add_argument("--base", default=None)
    ap.add_argument("--finalists", nargs="*", default=None)
    a = ap.parse_args()
    if a.stage == "dataset":
        factors.build_dataset()
    elif a.stage == "prod":
        factors.prod_features(factors.load_dataset()).to_parquet(PROD_PATH, index=False)
    elif a.stage == "cv":
        pool = CV_STAGE1 if a.set == "stage1" else CV_STAGE2
        cfgs = [c for c in pool if not a.only or c.name in a.only]
        stage_cv(cfgs, a.set if not a.only else "_".join(a.only)[:60])
    elif a.stage == "weights":
        stage_cv(weight_stage(all_configs()[a.base]), f"weights_{a.base}")
    elif a.stage == "wf":
        cfgs = [c for c in WF_SET if not a.only or c.name in a.only]
        stage_wf(cfgs, "set" if not a.only else "_".join(a.only)[:60])
    elif a.stage == "gate":
        stage_gate([c for c in GATE_SET if not a.only or c.name in a.only])
    elif a.stage == "report":
        report()
    elif a.stage == "holdout":
        ds = load()
        sets = feature_sets(ds)
        known = all_configs()
        res = [run_holdout(known[n], ds, sets) for n in a.finalists]
        (RESULTS / "holdout.json").write_text(json.dumps([_strip(m) for m in res], ensure_ascii=False,
                                                         indent=1, default=float))

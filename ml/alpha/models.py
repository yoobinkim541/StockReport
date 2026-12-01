"""ml/alpha/models.py — 학습기: 운영 복제 LightGBM 랭커 · XGBoost(CUDA) · torch MLP(풀배치) · 릿지.

모든 fit 함수는 (학습 행렬, 라벨, 가중치, 날짜 그룹) → 시험 행렬 예측을 돌려준다. 예측은 순위로만 쓴다.
"""
from __future__ import annotations

import numpy as np
import pandas as pd


def _date_groups(dates: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """같은 날짜가 연속하도록 정렬한 순서와 그룹 크기."""
    order = np.argsort(dates, kind="stable")
    _, counts = np.unique(dates[order], return_counts=True)
    return order, counts


def _buckets(y: np.ndarray, dates: np.ndarray, q: int) -> np.ndarray:
    s = pd.Series(y)
    pct = s.groupby(dates).rank(pct=True, method="first")
    return np.minimum((pct * q).astype(int), q - 1).to_numpy()


def fit_lgbm_rank_prod(Xtr, ytr, wtr, dtr, Xte, **_):
    """운영 챔피언과 같은 LGBMRanker(lambdarank, 4분위 라벨, 가중치 없음)."""
    from ml import gbdt_adapters as gbdt
    order, groups = _date_groups(dtr)
    labels = _buckets(ytr, dtr, 4)
    model = gbdt.make_ranker("lightgbm", random_state=42)
    model.fit(Xtr[order], labels[order], group=list(groups))
    return model.predict(Xte), model


def fit_xgb(Xtr, ytr, wtr, dtr, Xte, *, objective: str = "reg", depth: int = 6, lr: float = 0.03,
            n_estimators: int = 600, subsample: float = 0.7, colsample: float = 0.7,
            min_child_weight: float = 200, reg_lambda: float = 5.0, seed: int = 42, device: str = "cuda", **_):
    """XGBoost on GPU. objective reg = 순위 라벨 회귀, rank = 날짜 그룹 pairwise(5분위 라벨)."""
    import xgboost as xgb
    common = dict(n_estimators=n_estimators, max_depth=depth, learning_rate=lr, subsample=subsample,
                  colsample_bytree=colsample, min_child_weight=min_child_weight, reg_lambda=reg_lambda,
                  tree_method="hist", device=device, random_state=seed, verbosity=0, max_bin=128)
    if objective == "rank":
        order, groups = _date_groups(dtr)
        labels = _buckets(ytr, dtr, 5)
        qid = np.repeat(np.arange(len(groups)), groups)
        gw = pd.Series(wtr[order]).groupby(qid).mean().to_numpy()
        model = xgb.XGBRanker(objective="rank:pairwise", **common)
        model.fit(Xtr[order], labels[order], qid=qid, sample_weight=gw)
    else:
        model = xgb.XGBRegressor(objective="reg:squarederror", **common)
        model.fit(Xtr, ytr, sample_weight=wtr)
    return model.predict(Xte), model


def fit_ridge(Xtr, ytr, wtr, dtr, Xte, *, alpha: float = 10.0, **_):
    from sklearn.linear_model import Ridge
    a, b = np.nan_to_num(Xtr), np.nan_to_num(Xte)
    model = Ridge(alpha=alpha).fit(a, ytr, sample_weight=wtr)
    return model.predict(b), model


# ── torch MLP (Gu·Kelly·Xiu 2020 NN3 계열) ────────────────────────────────────

def _ic_loss(pred, y, gid, n_groups, gw):
    """날짜별 Pearson 상관의 가중 평균에 음수 — 순위 목표를 직접 최적화."""
    import torch
    z = torch.zeros(n_groups, device=pred.device)
    cnt = z.index_add(0, gid, torch.ones_like(pred))
    mp = z.index_add(0, gid, pred) / cnt
    my = z.index_add(0, gid, y) / cnt
    dp, dy = pred - mp[gid], y - my[gid]
    cov = z.index_add(0, gid, dp * dy)
    vp = z.index_add(0, gid, dp * dp)
    vy = z.index_add(0, gid, dy * dy)
    corr = cov / torch.sqrt(vp * vy + 1e-12)
    return -(corr * gw).sum() / gw.sum()


def fit_mlp(Xtr, ytr, wtr, dtr, Xte, *, t_idx_tr=None, horizon: int = 20, hidden=(64, 32, 16),
            dropout: float = 0.1, lr: float = 3e-3, weight_decay: float = 1e-4, loss: str = "mse",
            max_steps: int = 3000, eval_every: int = 25, patience: int = 12, seeds: int = 5,
            device: str = "cuda", **_):
    """풀배치 학습: 학습 행 전체를 GPU 에 올려 매 스텝 전체 그래디언트로 갱신.

    조기 종료용 검증은 학습 구간 마지막 15% 날짜(그 앞 horizon 거래일은 퍼지). 시드 앙상블 평균.
    결측은 0(순위 중앙값) — 순위 정규화된 피처라 자연스러운 대치값이다.
    """
    import torch
    from torch import nn

    Xtr = np.nan_to_num(Xtr.astype(np.float32))
    Xte = np.nan_to_num(Xte.astype(np.float32))
    days = np.unique(t_idx_tr)
    cut = days[int(len(days) * 0.85)]
    fit_m = t_idx_tr + horizon < cut
    val_m = t_idx_tr >= cut
    dev = torch.device(device)

    def tens(a, dtype=torch.float32):
        return torch.as_tensor(a, dtype=dtype, device=dev)

    _, gid_all = np.unique(dtr, return_inverse=True)
    Xf, yf, wf = tens(Xtr[fit_m]), tens(ytr[fit_m]), tens(wtr[fit_m])
    Xv, yv = tens(Xtr[val_m]), tens(ytr[val_m])
    gf_np = np.unique(gid_all[fit_m], return_inverse=True)[1]
    gv_np = np.unique(gid_all[val_m], return_inverse=True)[1]
    gf, gv = tens(gf_np, torch.long), tens(gv_np, torch.long)
    ngf, ngv = int(gf_np.max()) + 1, int(gv_np.max()) + 1
    gwf = torch.zeros(ngf, device=dev).index_add(0, gf, wf) / torch.zeros(ngf, device=dev).index_add(0, gf, torch.ones_like(wf))
    gwv = torch.ones(ngv, device=dev)
    Xt = tens(Xte)

    preds = []
    for seed in range(seeds):
        torch.manual_seed(seed)
        layers, d = [], Xtr.shape[1]
        for h in hidden:
            layers += [nn.Linear(d, h), nn.BatchNorm1d(h), nn.SiLU(), nn.Dropout(dropout)]
            d = h
        net = nn.Sequential(*layers, nn.Linear(d, 1)).to(dev)
        opt = torch.optim.AdamW(net.parameters(), lr=lr, weight_decay=weight_decay)
        best, best_state, bad = -np.inf, None, 0
        for step in range(max_steps):
            net.train()
            opt.zero_grad(set_to_none=True)
            out = net(Xf).squeeze(1)
            if loss == "ic":
                obj = _ic_loss(out, yf, gf, ngf, gwf)
            else:
                obj = (wf * (out - yf) ** 2).mean()
            obj.backward()
            opt.step()
            if step % eval_every == 0:
                net.eval()
                with torch.no_grad():
                    score = -_ic_loss(net(Xv).squeeze(1), yv, gv, ngv, gwv).item()
                if score > best + 1e-5:
                    best, bad = score, 0
                    best_state = {k: v.detach().clone() for k, v in net.state_dict().items()}
                else:
                    bad += 1
                    if bad >= patience:
                        break
        net.load_state_dict(best_state)
        net.eval()
        with torch.no_grad():
            p = net(Xt).squeeze(1).float().cpu().numpy()
        preds.append(pd.Series(p).rank(pct=True).to_numpy())
    return np.mean(preds, axis=0), None


FITTERS = {"lgbm_rank_prod": fit_lgbm_rank_prod, "xgb": fit_xgb, "ridge": fit_ridge, "mlp": fit_mlp}

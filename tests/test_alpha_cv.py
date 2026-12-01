import numpy as np
import pandas as pd

from ml.alpha import cv


def _panel(days=200, every=5, names=30):
    t = np.repeat(np.arange(0, days * every, every), names)
    return t


def test_purged_kfold_never_trains_on_labels_overlapping_test_or_embargo():
    t = _panel()
    h, emb = 20, 20
    splits = cv.purged_kfold(t, 6, h, emb)
    assert len(splits) == 6
    covered = np.zeros(len(t), bool)
    for sp in splits:
        a, b = t[sp.test].min(), t[sp.test].max()
        tt = t[sp.train]
        # 학습 라벨 (t, t+h] 가 시험 구간에 닿거나, 시험 뒤 embargo 안에서 시작하면 안 된다
        assert not np.any((tt + h >= a) & (tt <= b + h + emb))
        assert not np.intersect1d(sp.train, sp.test).size
        covered[sp.test] = True
    assert covered.all()


def test_date_weights_balance_dates_and_decay_is_monotone():
    t = np.array([0] * 10 + [5] * 40 + [10] * 25)
    w = cv.sample_weights(t, "date", 20)
    per_date = pd.Series(w).groupby(t).sum()
    assert np.allclose(per_date, per_date.iloc[0])
    d = cv.sample_weights(t, "decay_0.25", 20)
    by = pd.Series(d).groupby(t).first()
    assert by.is_monotonic_increasing and by.iloc[0] / by.iloc[-1] == 0.25


def test_evaluate_rewards_a_perfect_ranker_and_not_its_inverse():
    rng = np.random.default_rng(0)
    rows = []
    for k, d in enumerate(pd.bdate_range("2020-01-01", periods=60, freq="7D")):
        r = rng.normal(0, 0.05, 100)
        rows.append(pd.DataFrame({"date": d, "ticker": [f"T{i}" for i in range(100)], "y_xs": r - r.mean(),
                                  "y_spy": r, "y_qqq": r}))
    f = pd.concat(rows, ignore_index=True)
    f["y_rank"] = f.groupby("date")["y_xs"].rank(pct=True) - 0.5
    good = cv.evaluate(f["y_xs"].to_numpy(), f, horizon=20, sample_every=5)
    bad = cv.evaluate(-f["y_xs"].to_numpy(), f, horizon=20, sample_every=5)
    assert good["mean_ic"] > 0.99 and bad["mean_ic"] < -0.99
    assert good["long_short"] > 0 > bad["long_short"]

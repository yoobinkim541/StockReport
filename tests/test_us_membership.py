#!/usr/bin/env python3
"""test_us_membership.py — US 멤버십(fja05680) + EDGAR 재무추세 (무네트워크, 모킹)."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


# ── index_membership ─────────────────────────────────────────────────────────
def _snaps():
    return [("2020-01-01", frozenset({"AAA", "BBB", "CCC"})),
            ("2021-01-01", frozenset({"AAA", "BBB", "DDD"}))]   # CCC 퇴출, DDD 편입


def test_members_asof_point_in_time(monkeypatch):
    from providers import index_membership as im
    monkeypatch.setattr(im, "_sp500_snapshots", _snaps)
    assert im.members_asof("sp500", "2020-06-01") == ["AAA", "BBB", "CCC"]   # 2020 스냅샷(생존편향0)
    assert im.members_asof("sp500", "2021-06-01") == ["AAA", "BBB", "DDD"]
    assert im.members_asof("sp500", "2019-01-01") == []                       # 이전 데이터 없음


def test_change_events_and_removals(monkeypatch):
    from providers import index_membership as im
    monkeypatch.setattr(im, "_sp500_snapshots", _snaps)
    ev = im.change_events("sp500")
    assert {"date": "2021-01-01", "ticker": "DDD", "action": "add"} in ev
    assert {"date": "2021-01-01", "ticker": "CCC", "action": "remove"} in ev
    assert im.removals("sp500") == {"CCC": "2021-01-01"}


def test_members_asof_kr_delegates(monkeypatch):
    from providers import index_membership as im
    import providers.kr_market_data as km
    monkeypatch.setattr(km, "top_n_by_marcap", lambda date, n=200: ["005930", "000660"])
    assert im.members_asof("kr", "2024-01-01", n=2) == ["005930", "000660"]


def test_membership_intervals_and_member_asof(monkeypatch):
    from providers import index_membership as im
    monkeypatch.setattr(im, "_sp500_snapshots", _snaps)
    iv = im.membership_intervals("sp500")
    assert iv["CCC"] == [("2020-01-01", "2021-01-01")]      # 편입~편출
    assert iv["AAA"] == [("2020-01-01", None)]              # 현재까지
    assert iv["DDD"] == [("2021-01-01", None)]
    assert im.is_member_asof(iv, "CCC", "2020-06-01") is True
    assert im.is_member_asof(iv, "CCC", "2021-06-01") is False   # 편출 후
    assert im.is_member_asof(iv, "DDD", "2020-06-01") is False   # 편입 전


def test_members_in_window(monkeypatch):
    from providers import index_membership as im
    monkeypatch.setattr(im, "_sp500_snapshots", _snaps)
    # 2020-06 이후: 2020 스냅(prior) + 2021 스냅 합집합 = 편출 CCC 포함(생존편향 제거)
    assert set(im.members_in_window("sp500", "2020-06-01")) == {"AAA", "BBB", "CCC", "DDD"}


# ── edgar ────────────────────────────────────────────────────────────────────
def _cf():
    def fy(vals):
        return {"units": {"USD": [{"end": e, "val": v, "fp": "FY", "form": "10-K"} for e, v in vals]}}
    return {"facts": {"us-gaap": {
        "Revenues": fy([("2019-12-31", 100), ("2020-12-31", 120)]),
        "NetIncomeLoss": fy([("2019-12-31", 10), ("2020-12-31", -5)]),
        "Assets": fy([("2019-12-31", 200), ("2020-12-31", 210)]),
        "Liabilities": fy([("2019-12-31", 100), ("2020-12-31", 150)]),
    }}}


def test_fundamental_trends():
    from providers import edgar
    f = edgar.fundamental_trends("X", asof="2021-06-01", cf=_cf())
    assert abs(f["rev_yoy"] - 0.2) < 1e-9
    assert f["is_loss"] is True
    assert abs(f["net_margin"] - (-5 / 120)) < 1e-4
    assert f["net_margin_chg"] < 0                       # 마진 악화(흑→적)
    assert abs(f["debt_to_assets"] - 150 / 210) < 1e-4
    assert f["debt_to_assets_chg"] > 0                   # 부채비율 상승
    assert f["n_years"] == 2


def test_fundamental_trends_no_lookahead():
    from providers import edgar
    f = edgar.fundamental_trends("X", asof="2019-12-31", cf=_cf())   # 2019 까지만
    assert f["rev_yoy"] is None                          # 1년뿐 → YoY 불가
    assert f["is_loss"] is False and abs(f["net_margin"] - 0.1) < 1e-9


def test_fundamental_trends_empty():
    from providers import edgar
    f = edgar.fundamental_trends("X", cf={})
    assert f["n_years"] == 0 and f["rev_yoy"] is None


if __name__ == "__main__":
    import pytest
    sys.exit(pytest.main([__file__, "-v"]))


def test_fundamental_trends_roe():
    """ROE 추세 — 연간 순이익÷자기자본 + 최대 3년 변화 pp (합성 cf·무네트워크)."""
    import pytest
    from providers import edgar

    def fy(vals):
        return {"units": {"USD": [{"end": e, "val": v, "fp": "FY", "form": "10-K"}
                                  for e, v in vals]}}
    cf = {"facts": {"us-gaap": {
        "Revenues": fy([("2022-12-31", 100), ("2023-12-31", 110), ("2024-12-31", 120)]),
        "NetIncomeLoss": fy([("2022-12-31", 10), ("2023-12-31", 15), ("2024-12-31", 24)]),
        "StockholdersEquity": fy([("2022-12-31", 100), ("2023-12-31", 100),
                                  ("2024-12-31", 120)]),
    }}}
    f = edgar.fundamental_trends("X", asof="2025-06-01", cf=cf)
    assert f["roe"] == pytest.approx(0.20)               # 24/120
    assert f["roe_chg_3y"] == pytest.approx(0.10)        # 0.20 − 0.10(2022)
    f2 = edgar.fundamental_trends("X", cf={})
    assert f2["roe"] is None and f2["roe_chg_3y"] is None


def test_fundamental_trends_counts_only_full_year_flows_once_per_fiscal_year():
    """10-K 의 fp=FY 에는 4분기 단독·비교 분기값도 실린다 — 연수·YoY 가 분기값으로 부풀면 안 된다."""
    from providers import edgar

    def fact(start, end, val, filed):
        return {"start": start, "end": end, "val": val, "fp": "FY", "form": "10-K", "filed": filed}
    cf = {"facts": {"us-gaap": {
        "Revenues": {"units": {"USD": [
            fact("2024-01-29", "2025-01-26", 130_497, "2025-02-26"),
            fact("2024-10-28", "2025-01-26", 39_331, "2025-02-26"),      # 4분기 단독
            fact("2025-01-27", "2026-01-25", 215_938, "2026-02-25"),
            fact("2025-10-27", "2026-01-25", 68_127, "2026-02-25"),      # 4분기 단독
            fact("2025-07-28", "2025-10-26", 57_006, "2026-02-25"),      # 분기 비교값
        ]}},
        "NetIncomeLoss": {"units": {"USD": [
            fact("2024-01-29", "2025-01-26", 72_000, "2025-02-26"),
            fact("2024-01-29", "2025-01-26", 72_880, "2026-02-25"),      # 다음 해 10-K 의 정정 비교값
            fact("2025-01-27", "2026-01-25", 120_067, "2026-02-25"),
            fact("2025-10-27", "2026-01-25", 42_960, "2026-02-25"),
        ]}},
    }}}

    rev = edgar._annual_series(cf, edgar._REVENUE_CONCEPTS, None, agg="max")
    ni = edgar._annual_series(cf, edgar._NI_CONCEPTS, None)
    assert rev == [("2025-01-26", 130_497.0), ("2026-01-25", 215_938.0)]
    assert ni == [("2025-01-26", 72_880.0), ("2026-01-25", 120_067.0)]
    # asof 시점에 아직 없던 정정 공시는 쓰지 않는다.
    assert edgar._annual_series(cf, edgar._NI_CONCEPTS, "2025-06-01") == [("2025-01-26", 72_000.0)]
    f = edgar.fundamental_trends("NVDA", cf=cf)
    assert f["n_years"] == 2 and f["rev_yoy"] == round(215_938 / 130_497 - 1, 4)

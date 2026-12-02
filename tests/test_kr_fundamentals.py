#!/usr/bin/env python3
"""test_kr_fundamentals.py — KR DART+marcap 밸류에이션 계산 (무네트워크)."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


def test_kr_valuation_metrics_calculates_core_ratios():
    from providers import kr_fundamentals as kf

    fin = {
        "revenue": 300_000_000_000_000.0,
        "operating_income": 45_000_000_000_000.0,
        "net_income": 30_000_000_000_000.0,
        "equity": 240_000_000_000_000.0,
        "assets": 500_000_000_000_000.0,
        "liabilities": 260_000_000_000_000.0,
        "eps": None,
        "fs_div": "CFS",
        "fs_nm": "연결재무제표",
    }
    row = {
        "Code": "005930",
        "Name": "삼성전자",
        "Market": "KOSPI",
        "Marcap": 420_000_000_000_000.0,
        "Close": 70_000.0,
        "Stocks": 6_000_000_000.0,
        "Date": "2026-07-06",
    }

    v = kf.valuation_metrics("005930.KS", year=2025, financials=fin, marcap_row=row)

    assert v["market_type"] == "kr"
    assert v["source"] == "DART+marcap"
    assert v["per"] == 14.0
    assert v["peg"] is None
    assert v["pbr"] == 1.75
    assert v["psr"] == 1.4
    assert v["roe"] == 0.125
    assert v["eps_ttm"] == 5000.0
    assert v["bps"] == 40000.0
    assert v["confidence"] == "high"


def test_kr_valuation_metrics_loss_has_no_per():
    from providers import kr_fundamentals as kf

    v = kf.valuation_metrics(
        "123456.KS",
        financials={"net_income": -100.0, "equity": 1000.0, "revenue": 5000.0},
        marcap_row={"Code": "123456", "Marcap": 2000.0, "Stocks": 100.0},
    )

    assert v["per"] is None
    assert v["per_status"] == "loss"
    assert v["pbr"] == 2.0


def test_earnings_data_uses_kr_fundamentals_first(monkeypatch):
    from providers import earnings_data as ed
    from providers import kr_fundamentals as kf

    monkeypatch.setattr(kf, "recent_annual_metrics", lambda t: {
        "market_type": "kr",
        "per": 11.0,
        "pbr": 1.2,
        "roe": 0.13,
        "eps_ttm": 6400.0,
        "confidence": "high",
        "source": "DART+marcap",
    })
    monkeypatch.setattr(ed, "_ticker", lambda s: (_ for _ in ()).throw(RuntimeError("should not fetch")))

    v = ed.valuation_metrics("005930.KS")

    assert v["per"] == 11.0
    assert v["source"] == "DART+marcap"


def test_earnings_data_kr_falls_back_to_yfinance(monkeypatch):
    from providers import earnings_data as ed
    from providers import kr_fundamentals as kf

    class FakeTicker:
        info = {"trailingPE": 9.0, "priceToBook": 1.1, "returnOnEquity": 0.12}
        dividends = []

    monkeypatch.setattr(kf, "recent_annual_metrics", lambda t: {
        "market_type": "kr", "confidence": "missing", "error": "DART_API_KEY 미설정"
    })
    monkeypatch.setattr(ed, "_ticker", lambda s: FakeTicker())

    v = ed.valuation_metrics("005930.KS")

    assert v["market_type"] == "kr"
    assert v["per"] == 9.0
    assert v["pbr"] == 1.1
    assert v["roe"] == 0.12


def test_kr_financial_trends_calculates_dashboard_metrics():
    from providers import kr_fundamentals as kf

    out = kf.financial_trends("005930.KS", financial_rows=[
        {"year": 2023, "revenue": 1000.0, "net_income": 100.0, "assets": 2000.0, "liabilities": 900.0},
        {"year": 2024, "revenue": 1200.0, "net_income": 180.0, "assets": 2400.0, "liabilities": 1200.0},
        {"year": 2025, "revenue": 1500.0, "net_income": 225.0, "assets": 3000.0, "liabilities": 1350.0,
         "fs_div": "CFS", "fs_nm": "연결재무제표"},
    ])

    tr = out["trends"]
    assert out["market_type"] == "kr"
    assert out["source"] == "DART"
    assert tr["n_years"] == 3
    assert tr["rev_yoy"] == 0.25
    assert tr["net_margin"] == 0.15
    assert tr["net_margin_chg"] == 0.0
    assert tr["debt_to_assets"] == 0.45
    assert tr["debt_to_assets_chg"] == -0.05
    assert tr["is_loss"] is False
    assert out["confidence"] == "high"


_SNAPSHOT = {"Code": "005930", "Name": "삼성전자", "Market": "KOSPI", "Marcap": 1_000_000.0,
             "Close": 100.0, "Stocks": 10_000.0, "Date": "2026-11-26"}


def _stub_dart(monkeypatch, kf, interim: dict | None):
    annual = {"revenue": 1000.0, "operating_income": 150.0, "net_income": 100.0, "equity": 800.0,
              "assets": 1200.0, "liabilities": 400.0, "eps": 9.5, "fs_div": "CFS", "fs_nm": "연결재무제표"}
    calls = []

    def major_financials(ticker, year=None, reprt_code="11011"):
        calls.append((year, reprt_code))
        if reprt_code == "11011":
            return {"year": year, "reprt_code": reprt_code, "financials": annual}
        if reprt_code == "11012" and interim is not None:
            return {"year": year, "reprt_code": reprt_code, "financials": interim}
        return {"error": "조회된 데이타가 없습니다.", "financials": {}}

    monkeypatch.setattr(kf.dart, "major_financials", major_financials)
    monkeypatch.setattr(kf, "_latest_marcap_row", lambda code, asof=None, market=None: dict(_SNAPSHOT))
    return calls


def test_kr_valuation_uses_trailing_twelve_months_from_the_latest_half_year_report(monkeypatch):
    from providers import kr_fundamentals as kf

    calls = _stub_dart(monkeypatch, kf, {
        "revenue_cum": 700.0, "revenue_cum_prior": 500.0, "operating_income_cum": 120.0,
        "operating_income_cum_prior": 70.0, "net_income_cum": 90.0, "net_income_cum_prior": 40.0,
        "equity": 900.0, "assets": 1300.0, "liabilities": 400.0, "fs_div": "CFS", "fs_nm": "연결재무제표"})
    monkeypatch.setattr(kf, "_live_price", lambda ticker, code: (120.0, "kis"))

    v = kf.valuation_metrics("005930.KS", year=2025)

    # TTM 순이익 = FY2025 100 + 2026 상반기 90 − 2025 상반기 40 = 150, 가격은 스냅샷(100)이 아닌 최신 120.
    assert calls[:3] == [(2025, "11011"), (2026, "11014"), (2026, "11012")]
    assert v["net_income"] == 150.0 and v["revenue"] == 1200.0 and v["equity"] == 900.0
    assert v["eps_ttm"] == 0.015                      # 150 / 10,000주 (보고서 연간 EPS 9.5 가 아님)
    assert v["market_cap"] == 1_200_000.0 and v["close"] == 120.0 and v["snapshot_close"] == 100.0
    assert v["per"] == 8000.0 and v["price_source"] == "kis"
    assert v["eps_basis"] == "ttm" and v["eps_label"] == "EPS(TTM·2026 반기)"


def test_kr_valuation_without_interim_reports_is_labelled_as_annual(monkeypatch):
    from providers import kr_fundamentals as kf

    _stub_dart(monkeypatch, kf, None)
    monkeypatch.setattr(kf, "_live_price", lambda ticker, code: None)

    v = kf.valuation_metrics("005930.KS", year=2025)

    assert v["net_income"] == 100.0 and v["eps_ttm"] == 9.5
    assert v["eps_basis"] == "annual" and v["eps_label"] == "EPS(연간 FY2025)"
    assert v["earnings_basis"] == "FY2025 사업보고서"
    assert v["close"] == 100.0 and v["price_source"] == "marcap"


def test_ttm_needs_both_cumulative_periods():
    from providers import kr_fundamentals as kf

    annual = {"net_income": 100.0, "revenue": 1000.0, "equity": 800.0}
    assert kf.ttm_financials(annual, {"net_income_cum": 90.0, "net_income_cum_prior": None}) is None
    ttm = kf.ttm_financials(annual, {"net_income_cum": 90.0, "net_income_cum_prior": 40.0})
    assert ttm["net_income"] == 150.0 and ttm["revenue"] is None and ttm["equity"] == 800.0


def test_kr_consensus_computes_target_upside_from_the_latest_price(monkeypatch):
    from providers import earnings_data as ed
    from providers import kr_fundamentals as kf
    from providers import naver_consensus

    monkeypatch.setattr(naver_consensus, "summary", lambda t: {
        "target_mean": 458_182.0, "recomm_mean": 4.0, "fwd": {"eps": 45_515.0}})
    monkeypatch.setattr(kf, "latest_price", lambda t: (194_600.0, "kis"))

    c = ed.consensus("005930.KS")

    assert c["target_upside_pct"] == 135.4
    assert c["price"] == 194_600.0 and c["price_source"] == "kis"
    assert c["n_analysts"] is None                     # Naver 미제공 — 0 으로 꾸미지 않는다


def test_latest_price_falls_back_to_the_snapshot_close(monkeypatch):
    from providers import kr_fundamentals as kf

    monkeypatch.setattr(kf, "_live_price", lambda ticker, code: None)
    monkeypatch.setattr(kf, "_latest_marcap_row", lambda code, asof=None, market=None: dict(_SNAPSHOT))

    assert kf.latest_price("005930.KS") == (100.0, "marcap")
    assert kf.latest_price("AAPL") == (None, None)

"""공개 종목 분석 API — 로더는 모두 monkeypatch, 네트워크 없음."""

from __future__ import annotations

import threading
import time

import pandas as pd
import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from dashboard import web_analysis


def _frame(n: int = 260) -> pd.DataFrame:
    index = pd.date_range("2025-01-01", periods=n, freq="B")
    close = pd.Series(range(100, 100 + n), index=index, dtype=float)
    return pd.DataFrame(
        {"Open": close, "High": close + 1, "Low": close - 1, "Close": close, "Volume": 1_000_000.0}, index=index
    )


STOCK_LOADERS = (
    "_load_valuation", "_load_intrinsic", "_load_history", "_load_next_earnings", "_load_financials",
    "_load_disclosures", "_load_peers", "_load_flow", "_load_holders", "_load_congress", "_load_insider",
)


@pytest.fixture()
def api(monkeypatch):
    web_analysis._FULL.clear()
    web_analysis._SHORT.clear()
    calls: list[str] = []

    def stub(name: str, value):
        def loader(symbol):
            calls.append(name)
            if isinstance(value, Exception):
                raise value
            return value

        monkeypatch.setattr(web_analysis, name, loader)

    stub("_load_ohlc", _frame())
    stub("_load_etf", {"is_etf": False})
    for name in STOCK_LOADERS:
        stub(name, None)
    stub("_load_etf_peers", None)
    stub("_load_corr", None)
    stub("_load_silver", None)
    client = TestClient(Starlette(routes=web_analysis.routes))
    client.stub, client.calls = stub, calls
    yield client
    web_analysis._FULL.clear()
    web_analysis._SHORT.clear()


def _ids(response) -> list[str]:
    return [s["id"] for s in response.json()["sections"]]


def test_stock_sections_with_empty_loaders_are_omitted(api):
    response = api.get("/api/v1/analysis/nvda")
    body = response.json()
    assert response.status_code == 200
    assert body["symbol"] == "NVDA" and body["kind"] == "stock" and body["asOf"].endswith("Z")
    # 가격 이력만 있으면 기술 섹션과 레벨만 나오고 빈 펀더멘털 섹션은 생략된다.
    assert set(_ids(response)) <= {"technical", "levels"}
    assert "technical" in _ids(response)
    technical = body["sections"][0]
    assert technical["gauge"]["min"] == -1 and any(s["label"] == "종가" and s["value"] == "$359.00" for s in technical["stats"])


def test_failing_loader_does_not_break_other_sections(api):
    api.stub("_load_valuation", RuntimeError("boom"))
    api.stub("_load_disclosures", {"market": "US", "list": [{"form": "10-Q", "date": "2026-01-01", "title": "x", "url": "u"}]})
    response = api.get("/api/v1/analysis/NVDA")
    assert response.status_code == 200
    ids = _ids(response)
    assert "disclosures" in ids and "valuation" not in ids


def test_kr_symbol_uses_won_format_and_flow(api):
    api.stub("_load_flow", {"n": 20, "foreign_net_5d": -1000, "inst_net_5d": 500, "smart_net_20d": 10,
                            "foreign_ratio": 0.45, "foreign_buy_streak": 0})
    response = api.get("/api/v1/analysis/005930.KS")
    sections = {s["id"]: s for s in response.json()["sections"]}
    assert sections["technical"]["stats"][0]["value"].startswith("₩")
    flow = {s["label"]: s for s in sections["institutional"]["stats"]}
    assert flow["외인 순매수 (5일)"]["value"] == "-1,000주" and flow["외인 순매수 (5일)"]["tone"] == "down"
    assert flow["외인 보유율"]["value"] == "45.0%"


def test_etf_branch_skips_stock_loaders(api):
    api.stub("_load_etf", {"is_etf": True, "name": "Test ETF", "nav": 10.0, "premium_pct": 0.5,
                           "expense_ratio": 0.002, "currency": "USD",
                           "top_holdings": [{"symbol": "AAA", "name": "Alpha", "pct": 7.5}],
                           "sector_weights": {"Tech": 60.0}})
    api.calls.clear()
    response = api.get("/api/v1/analysis/QQQ")
    body = response.json()
    assert body["kind"] == "etf" and body["name"] == "Test ETF"
    assert {"profile", "holdings"} <= set(_ids(response))
    assert not set(api.calls) & set(STOCK_LOADERS)
    profile = next(s for s in body["sections"] if s["id"] == "profile")
    stats = {s["label"]: s["value"] for s in profile["stats"]}
    assert stats["운용보수"] == "0.20%" and stats["괴리율"] == "+0.50%"


def test_macro_branch(api):
    api.stub("_load_corr", [{"label": "나스닥", "corr90": 0.9, "chg30": 1.5, "note": "동행"}])
    api.calls.clear()
    response = api.get("/api/v1/analysis/^GSPC")
    body = response.json()
    assert body["kind"] == "macro"
    assert "correlation" in _ids(response) and "_load_etf" not in api.calls
    corr = next(s for s in body["sections"] if s["id"] == "correlation")
    assert corr["tables"][0]["rows"] == [["나스닥", "+0.90", "+1.50%", "동행"]]


@pytest.mark.parametrize("raw", ["bad$$", "x" * 40])
def test_invalid_symbol_is_400(api, raw):
    response = api.get(f"/api/v1/analysis/{raw}")
    assert response.status_code == 400 and "error" in response.json()


def test_no_data_is_404_and_retried_soon(api):
    api.stub("_load_ohlc", None)
    assert api.get("/api/v1/analysis/NVDA").status_code == 404
    api.stub("_load_ohlc", _frame())
    web_analysis._SHORT.clear()
    assert api.get("/api/v1/analysis/NVDA").status_code == 200


def test_response_is_cached_and_concurrent_calls_share_one_build(api):
    release = threading.Event()

    def slow(symbol):
        api.calls.append("_load_ohlc")
        release.wait(2)
        return _frame()

    api.stub("_load_etf", {"is_etf": False})
    web_analysis._load_ohlc = slow  # type: ignore[assignment]
    api.calls.clear()
    results: list[int] = []
    threads = [threading.Thread(target=lambda: results.append(api.get("/api/v1/analysis/NVDA").status_code))
               for _ in range(4)]
    for thread in threads:
        thread.start()
    time.sleep(0.3)
    release.set()
    for thread in threads:
        thread.join(5)
    assert results == [200] * 4
    assert api.calls.count("_load_ohlc") == 1
    api.get("/api/v1/analysis/NVDA")
    assert api.calls.count("_load_ohlc") == 1


def test_timed_out_loader_gives_short_lived_partial_result(api, monkeypatch):
    monkeypatch.setattr(web_analysis, "_BUDGET_S", 0.2)
    release = threading.Event()

    def slow(symbol):
        release.wait(2)
        return {"market": "US", "list": [{"form": "8-K", "date": "2026-01-01", "title": "t", "url": "u"}]}

    monkeypatch.setattr(web_analysis, "_load_disclosures", slow)
    response = api.get("/api/v1/analysis/NVDA")
    release.set()
    assert "disclosures" not in _ids(response)
    assert "NVDA" in web_analysis._SHORT and "NVDA" not in web_analysis._FULL


def test_kis_entry_points_are_blocked_only_inside_isolated_loaders(monkeypatch):
    from providers import kis_quote, realtime_quotes

    monkeypatch.setattr(web_analysis, "_guard_installed", False)
    seen: list[str] = []
    monkeypatch.setattr(kis_quote, "get_quote", lambda *a, **k: seen.append("quote") or {"price": 1})
    monkeypatch.setattr(kis_quote, "get_etf_snapshot", lambda *a, **k: seen.append("etf") or {})
    monkeypatch.setattr(realtime_quotes, "enabled", lambda: seen.append("rt") or True)
    monkeypatch.setattr(realtime_quotes, "get_price", lambda *a, **k: seen.append("px") or 1.0)
    web_analysis._install_guard()

    def probe():
        return kis_quote.get_quote("005930"), kis_quote.get_etf_snapshot("069500"), realtime_quotes.enabled(), \
            realtime_quotes.get_price("005930")

    assert web_analysis._isolated(probe) == (None, None, False, None)
    assert seen == []
    assert probe()[0] == {"price": 1}  # 격리 밖에서는 원래 동작

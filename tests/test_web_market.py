import json
import os
import time

import pytest
from starlette.testclient import TestClient

from dashboard import views, web_market, web_public
from dashboard.web_public import PublicGateway


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("PUBLIC_APP_DB", str(tmp_path / "accounts.sqlite3"))
    for cache in (web_market._OVERVIEW, web_market._EMPTY, web_market._LAST):
        cache.clear()
    with TestClient(PublicGateway(root=tmp_path), base_url="http://127.0.0.1") as c:
        yield c
    for cache in (web_market._OVERVIEW, web_market._EMPTY, web_market._LAST):
        cache.clear()


def _patch_overview(monkeypatch, calls, indicators=None):
    def indicators_fn():
        calls.append("ind")
        return indicators if indicators is not None else {
            "fear_greed": {"score": 61.234, "rating": "greed", "prev_week": 55.0, "prev_month": None},
            "indices": [{"ticker": "^GSPC", "name": "S&P 500", "price": 6000.5, "chg": 0.42,
                         "rsi_d": 55.1, "rsi_w": None}],
        }

    monkeypatch.setattr(views, "market_indicators", indicators_fn)
    monkeypatch.setattr(views, "macro_assets", lambda: [
        {"symbol": "GC=F", "label": "금", "emoji": "x", "unit": "USD/oz", "price": 2400.5, "chg": 3.0,
         "pct": 0.12, "spark": [1.0, float("nan"), 2.0]},
        {"symbol": "BAD", "label": "bad", "price": None, "chg": 0, "pct": 0},
    ])
    monkeypatch.setattr(views, "sp500_valuation", lambda: {
        "per_reported": 28.4, "per_pctile_all": 93.2, "per_pctile_20y": 88.0, "fper": 21.7,
        "eps_growth_pct": 12.3, "peg": 2.31, "cov_forward_pct": 71.0})


def test_overview_shape_and_cache(client, monkeypatch):
    calls = []
    _patch_overview(monkeypatch, calls)
    body = client.get("/api/v1/market/overview").json()
    assert body["fearGreed"] == {"score": 61.2, "rating": "greed", "prevWeek": 55.0, "prevMonth": None}
    assert body["indices"] == [{"symbol": "^GSPC", "name": "S&P 500", "price": 6000.5, "pct": 0.42,
                                "rsiDaily": 55.1, "rsiWeekly": None}]
    assert [m["symbol"] for m in body["macro"]] == ["GC=F"]  # row without a price is dropped
    assert body["macro"][0]["spark"] == [1.0, 2.0]
    labels = {v["label"]: v for v in body["valuation"]}
    assert labels["S&P500 PER"]["value"] == "28.4"
    assert "93백분위" in labels["S&P500 PER"]["note"]
    assert labels["EPS 성장률"]["value"] == "+12.3%"
    assert body["asOf"].endswith("+00:00")
    assert client.get("/api/v1/market/overview").json() == body
    assert calls == ["ind"]  # second call served from cache


def test_overview_keeps_stale_value_when_refresh_is_empty(client, monkeypatch):
    calls = []
    _patch_overview(monkeypatch, calls)
    first = client.get("/api/v1/market/overview").json()
    web_market._OVERVIEW.clear()  # simulate TTL expiry
    _patch_overview(monkeypatch, calls, indicators={"fear_greed": None, "indices": []})
    monkeypatch.setattr(views, "macro_assets", lambda: [])
    assert client.get("/api/v1/market/overview").json() == first


def _write_snapshot(path, rows):
    path.write_text(json.dumps(rows))


def test_heatmap_kinds_map_snapshot_rows(client, monkeypatch, tmp_path):
    us = tmp_path / "us.json"
    kr = tmp_path / "kr.json"
    _write_snapshot(us, [
        {"ticker": "AAPL", "name": "Apple", "sector_kr": "기술", "sub": "하드웨어·장비",
         "market_cap": 4e12, "pct": -0.5},
        {"ticker": "XOM", "name": "Exxon", "sector_kr": "에너지", "market_cap": 5e11, "pct": 1.25},
        {"ticker": "NOCAP", "name": "x", "sector_kr": "기술", "market_cap": 0, "pct": 1.0},
    ])
    _write_snapshot(kr, [{"ticker": "005930.KS", "name": "삼성전자", "tile": "삼성전", "sector_kr": "반도체",
                          "market_cap": 4e14, "pct": 2.0}])
    monkeypatch.setattr(views, "_NASDAQ100_SNAP", str(us))
    monkeypatch.setattr(views, "_RUSSELL_SNAP", str(us))
    monkeypatch.setattr(views, "_HEATMAP_SNAP", str(us))
    monkeypatch.setattr(views, "_MIN_SP500_HEATMAP_ROWS", 2)
    monkeypatch.setattr(views, "_KR200_SNAP", str(kr))

    body = client.get("/api/v1/market/heatmap/nasdaq100").json()
    assert (body["kind"], body["title"], body["freshness"]) == ("nasdaq100", "나스닥 100", "fresh")
    assert body["rows"] == [
        {"symbol": "AAPL", "name": "Apple", "sector": "기술", "sub": "하드웨어·장비", "cap": 4e12, "pct": -0.5},
        {"symbol": "XOM", "name": "Exxon", "sector": "에너지", "sub": None, "cap": 5e11, "pct": 1.25},
    ]
    assert body["asOf"]
    kospi = client.get("/api/v1/market/heatmap/kospi200").json()
    assert kospi["rows"][0]["name"] == "삼성전"  # tile is the Korean display name
    assert kospi["rows"][0]["symbol"] == "005930.KS"
    assert client.get("/api/v1/market/heatmap/sp500").json()["kind"] == "sp500"
    assert client.get("/api/v1/market/heatmap/russell2000").json()["rows"]


def test_heatmap_unknown_kind_404_and_missing_snapshot(client, monkeypatch, tmp_path):
    assert client.get("/api/v1/market/heatmap/dow30").status_code == 404
    monkeypatch.setattr(views, "_KR200_SNAP", str(tmp_path / "missing.json"))
    body = client.get("/api/v1/market/heatmap/kospi200").json()
    assert body["rows"] == [] and body["freshness"] == "unavailable" and body["asOf"] is None


def test_heatmap_marks_old_snapshot_stale(client, monkeypatch, tmp_path):
    path = tmp_path / "old.json"
    _write_snapshot(path, [{"ticker": "A", "name": "A", "sector_kr": "기술", "market_cap": 1.0, "pct": 0.1}])
    old = time.time() - 3 * 3600
    os.utime(path, (old, old))
    monkeypatch.setattr(views, "_RUSSELL_SNAP", str(path))
    body = client.get("/api/v1/market/heatmap/russell2000").json()
    assert body["freshness"] == "stale" and len(body["rows"]) == 1


def test_public_gateway_routes_market_before_catch_all(client):
    assert web_public.web_market is web_market
    assert client.get("/api/v1/market/heatmap/nope").json()["error"]


def test_parse_nasdaq100_payload():
    raw = [
        {"symbol": "AAPL", "sector": "", "companyName": "Apple Inc. Common Stock",
         "marketCap": "4,833,839,698,660", "percentageChange": "-0.13%"},
        {"symbol": "PAYX", "sector": "", "companyName": "Paychex, Inc. Common Stock",
         "marketCap": "38,905,105,894", "percentageChange": "UNCH"},
        {"symbol": "ASML", "sector": "", "companyName": "ASML Holding N.V. New York Registry Shares",
         "marketCap": "400,000,000,000", "percentageChange": "+1.50%"},
        {"symbol": "ZERO", "companyName": "No cap", "marketCap": "0", "percentageChange": "1%"},
        {"symbol": "BAD", "companyName": "Bad", "marketCap": "n/a", "percentageChange": "1%"},
    ]
    rows = {r["ticker"]: r for r in views._parse_nasdaq100(raw, {"ASML": "Technology", "ZZZ": "Finance"})}
    assert set(rows) == {"AAPL", "PAYX", "ASML"}
    assert rows["AAPL"]["name"] == "Apple Inc."
    assert rows["AAPL"]["market_cap"] == 4833839698660.0
    assert rows["AAPL"]["pct"] == -0.13
    assert rows["AAPL"]["sector_kr"] == "기술"  # from the S&P 500 meta, same labels as the sp500 snapshot
    assert rows["PAYX"]["pct"] == 0.0
    assert rows["ASML"]["pct"] == 1.5
    assert rows["ASML"]["sector_kr"] == "기술"  # screener fallback for non-S&P members


def test_nasdaq100_live_fetches_and_skips_screener_when_sectors_known(monkeypatch):
    import requests

    class Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"data": {"data": {"rows": [
                {"symbol": "AAPL", "companyName": "Apple Inc. Common Stock", "marketCap": "1,000",
                 "percentageChange": "+1.00%"}]}}}

    monkeypatch.setattr(requests, "get", lambda *a, **k: Resp())

    def screener():
        raise AssertionError("screener not needed")

    monkeypatch.setattr(views, "_nasdaq_screener_rows", screener)
    assert [r["ticker"] for r in views._nasdaq100_live()] == ["AAPL"]

    def fail(*a, **k):
        raise requests.ConnectionError

    monkeypatch.setattr(requests, "get", fail)
    assert views._nasdaq100_live() == []

from concurrent.futures import ThreadPoolExecutor

import pandas as pd
import pytest
from starlette.responses import PlainTextResponse
from starlette.routing import Route, Router
from starlette.testclient import TestClient

from dashboard import auth, views, web, web_chart

BASE = "http://127.0.0.1"
DRAWINGS = "/api/v1/drawings?symbol=AAPL"
DOC = {
    "v": 1,
    "coordinates": "time-price",
    "shapes": [{"name": "tool-line", "x0": "2026-01-01", "y0": 100, "x1": "2026-01-05", "y1": 101}],
    "anns": [],
    "vwaps": [],
}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DASHBOARD_PASSWORD", "example-local-password")
    monkeypatch.setenv("AGENT_CONSOLE_DB", str(tmp_path / "isolated.sqlite3"))
    monkeypatch.setattr(auth, "_SALT_PATH", str(tmp_path / "salt"))
    monkeypatch.setattr(auth, "_with_failures", lambda fn: fn({}))
    (tmp_path / "chart.html").write_text("terminal")
    (tmp_path / "_next/static").mkdir(parents=True)
    (tmp_path / "_next/static/chart.js").write_text("private bundle")
    web_chart._series.cache_clear()
    legacy = Router([Route("/{path:path}", lambda request: PlainTextResponse("legacy"))])
    app = web.WebGateway(legacy, root=tmp_path, settings=tmp_path / "flags.json")
    with TestClient(app, base_url=BASE, headers={"origin": BASE}) as c:
        c.cookies.set(auth.COOKIE_NAME, auth.issue_token("example-local-password", auth._server_salt()))
        yield c
    web_chart._series.cache_clear()


def test_access_and_login(client, monkeypatch):
    client.cookies.clear()
    for path in ("/web/chart", "/web/_next/static/chart.js", DRAWINGS, "/api/v1/desk/portfolio", "/api/v1/wiki"):
        response = client.get(path)
        assert response.status_code == 401
        assert "no-store" in response.headers["cache-control"]
    assert client.post("/web/chart", data={"password": "wrong"}).status_code == 401
    assert client.post("/web/chart?symbol=AAPL", data={"password": "example-local-password"}).text == "terminal"
    assert client.get("/web/_next/static/chart.js").text == "private bundle"
    monkeypatch.delenv("DASHBOARD_PASSWORD")
    assert client.get(DRAWINGS).status_code == 401


def test_rollout_is_opt_in_and_reversible(client, tmp_path):
    assert client.get("/chart").text == "legacy"
    (tmp_path / "flags.json").write_text('{"default":["chart","wiki"]}')
    response = client.get("/chart?symbol=005930.KS&interval=1wk")
    assert response.text == "terminal"
    assert str(response.url).endswith("/web/chart?symbol=005930.KS&interval=1wk")
    assert client.get("/chart?legacy=1").text == "legacy"
    assert client.get("/wiki").text == "legacy"
    (tmp_path / "flags.json").write_text("{}")
    assert client.get("/chart").text == "legacy"


def test_concurrent_saves_clear_and_scope(client, tmp_path):
    payload = {"drawing": DOC, "version": 0}
    assert client.put(DRAWINGS, json=payload).status_code == 403
    (tmp_path / "flags.json").write_text('{"drawingWrites":true}')
    assert client.put(DRAWINGS, json=payload, headers={"origin": "https://elsewhere.test"}).status_code == 403
    assert client.get(DRAWINGS).json()["version"] == 0
    with ThreadPoolExecutor(2) as pool:
        codes = list(pool.map(lambda _: client.put(DRAWINGS, json=payload).status_code, range(2)))
    assert sorted(codes) == [200, 409]
    assert client.get(DRAWINGS).json()["drawing"] == DOC
    assert client.get(DRAWINGS + "&scope=pct").json()["drawing"] is None
    assert client.get(DRAWINGS + "&scope=sequence-1d-renko-123456789abc").json()["drawing"] is None
    assert client.get(DRAWINGS + "&scope=other").status_code == 400
    assert client.get("/api/v1/drawings?symbol=MSFT").json()["drawing"] is None
    clear = {"drawing": {**DOC, "shapes": []}, "version": 1}
    assert client.put(DRAWINGS, json=clear).status_code == 400
    assert client.put(DRAWINGS, json={**clear, "clear": True}).json()["version"] == 2
    assert client.put(DRAWINGS, json=payload).status_code == 409
    assert client.get(DRAWINGS).json()["drawing"] == clear["drawing"]


def test_bars_cursor_dst_and_no_daily_substitution(client, monkeypatch):
    frame = pd.DataFrame(
        {"Open": [2, 3, 4], "High": [4, 4, 6], "Low": [1, 2, 2], "Close": [3, 4, 5]},
        index=pd.to_datetime(["2026-03-06 09:30", "2026-03-09 09:30", "2026-03-10 09:30"]),
    )
    monkeypatch.setattr(
        views, "chart_data_bundle", lambda *a, **kw: {"frame": frame, "actual_timeframe": "1d", "source": {}}
    )
    api = "/api/v1/bars?symbol=AAPL"
    result = client.get(api + "&limit=2").json()
    first = result["before"]
    assert first == pd.Timestamp("2026-03-09T13:30Z").timestamp() * 1000
    assert client.get(f"{api}&before={first}").json()["bars"] == [
        [pd.Timestamp("2026-03-06T14:30Z").timestamp() * 1000, 2, 4, 1, 3, None]
    ]
    assert client.get(f"{api}&since={first}").json()["bars"] == result["bars"]
    assert client.get(f"{api}&since={first + 1}").json()["reset"]
    assert client.get(api + "&interval=5m").status_code == 404
    assert (
        client.get("/api/v1/bars?symbol=005930.KS").json()["bars"][0][0]
        == pd.Timestamp("2026-03-06T00:30Z").timestamp() * 1000
    )
    for suffix in ("&before=1&since=2", "&limit=2501", "&limit=0", "&since=x", "&interval=1s"):
        assert client.get(api + suffix).status_code == 400


def test_stale_revalidation_replaces_basis_and_rejects_regression(client, monkeypatch):
    from providers import market_data

    frame = pd.DataFrame(
        {"Open": 2, "High": 4, "Low": 1, "Close": 3, "Volume": 12},
        index=pd.date_range("2026-03-09", periods=4, tz="America/New_York"),
    )
    monkeypatch.setattr(market_data, "_history_cached", lambda *a, **kw: frame)
    url = "/api/v1/bars?symbol=MSFT&interval=1d&refresh=1"
    web_chart._live_series.cache_clear()
    try:
        first = client.get(url).json()
        assert first["adjustment"] == "adjusted"
        assert client.get("/api/v1/bars?symbol=MSFT&interval=1d").json()["bars"] == first["bars"]
        cursor = first["bars"][-2][0]
        fresh = client.get(f"{url}&since={cursor}&basis=unknown").json()
        assert fresh["reset"] and len(fresh["bars"]) == 4
        assert client.get(f"{url}&since={cursor}&basis=adjusted").json()["bars"] == first["bars"][-2:]
        assert client.get(f"{url}&since={first['asOf'] + 1}").status_code == 503
    finally:
        web_chart._live_series.cache_clear()


def test_wiki_archives_and_order_boundary(client, monkeypatch):
    from agent_console import wiki

    monkeypatch.setattr(wiki, "get_page", lambda key: {"status": "archived", "body": "archived"})
    assert client.get("/api/v1/wiki/old").status_code == 404
    assert client.post("/api/v1/desk/watchlist", json={"action": "add", "symbol": "AAPL"}).status_code == 403
    for screen in ("agent", "research", "paper"):
        assert client.post("/api/v1/desk/" + screen, json={"action": "order"}).status_code == 403

import pytest
from starlette.testclient import TestClient

from dashboard import data, views, web_public
from dashboard.web_public import PublicGateway, RateLimit


@pytest.fixture
def client(tmp_path, monkeypatch):
    for screen in ("home", "portfolio", "paper"):
        (tmp_path / f"{screen}.html").write_text(screen)

    def owner(*args, **kwargs):
        raise AssertionError("public app read the owner's data")

    for name in ("load_holdings", "load_kr_holdings", "load_watchlist", "holding_position", "trade_events"):
        monkeypatch.setattr(data, name, owner, raising=False)
    monkeypatch.setattr(views, "paper_summary", owner, raising=False)
    web_public._QUOTES.clear()
    with TestClient(PublicGateway(root=tmp_path), base_url="http://127.0.0.1") as c:
        yield c
    web_public._QUOTES.clear()


def test_only_public_screens_and_reads(client):
    assert client.get("/", follow_redirects=False).headers["location"] == "/home"
    assert client.get("/portfolio").text == "portfolio"
    assert client.get("/portfolio").headers["cache-control"] == "no-cache"
    # A build artefact for an owner screen must stay unreachable.
    assert client.get("/paper").status_code == 404
    for path in (
        "/api/v1/drawings?symbol=AAPL",
        "/api/v1/metrics",
        "/api/v1/desk/portfolio",
        "/api/v1/desk/home",
        "/api/v1/desk/watchlist",
        "/api/v1/desk/paper",
        "/api/v1/desk/agent",
        "/api/v1/desk/ticker",
    ):
        assert client.get(path).status_code == 404, path
    assert client.post("/api/v1/desk/watchlist", json={"action": "add", "symbol": "AAPL"}).status_code == 405
    assert client.put("/api/v1/drawings?symbol=AAPL", json={}).status_code == 405


def test_ticker_shows_market_stats_without_positions(client, monkeypatch):
    monkeypatch.setattr(web_public.web_desk, "ticker_market_view", lambda s: {"tables": [], "stats": {}, "note": s})
    assert client.get("/api/v1/desk/ticker?symbol=AAPL").json() == {
        "tables": [],
        "stats": {},
        "note": "AAPL",
        "canEdit": False,
    }


def test_quotes_validate_batch_and_cache(client, monkeypatch):
    calls = []

    def fetch(symbols):
        calls.append(symbols)
        return {s: {"price": 10.0, "chg_pct": 1.5, "as_of": "2026-12-14", "currency": "USD"} for s in symbols[:1]}

    monkeypatch.setattr(views, "watchlist_quotes", fetch)
    for bad in ("", "AAPL,../etc", "A" * 21, ",".join(f"T{i}" for i in range(51))):
        assert client.get("/api/v1/quotes", params={"symbols": bad}).status_code == 400
    first = client.get("/api/v1/quotes?symbols=aapl,MSFT,AAPL").json()["quotes"]
    assert first["AAPL"]["price"] == 10.0 and first["AAPL"]["change"] == 1.5
    # A symbol without a price is cached too, so a bad ticker cannot force refetches.
    assert first["MSFT"]["price"] is None and first["MSFT"]["currency"] == "USD"
    client.get("/api/v1/quotes?symbols=MSFT,AAPL")
    assert client.get("/api/v1/quote?symbol=AAPL").json()["price"] == 10.0
    assert calls == [["AAPL", "MSFT"]]


def test_wiki_hides_owner_surfaces(client, monkeypatch):
    from agent_console import wiki

    pages = [
        {"id": "m", "key": "m", "title": "시장", "surface": "market", "links": []},
        {"id": "p", "key": "p", "title": "내 계좌", "surface": "portfolio", "links": []},
    ]
    monkeypatch.setattr(wiki, "list_pages", lambda **kw: pages)
    monkeypatch.setattr(wiki, "get_page", lambda key: {**next(p for p in pages if p["key"] == key), "status": "active"})
    graph = client.get("/api/v1/wiki").json()
    assert graph["total"] == 1 and [n["id"] for n in graph["nodes"]] == ["m"]
    assert client.get("/api/v1/wiki?q=계좌").json()["matches"] == ["m"]
    assert client.get("/api/v1/wiki/p").status_code == 404


def test_rate_limit_per_visitor(tmp_path):
    (tmp_path / "home.html").write_text("home")
    app = PublicGateway(root=tmp_path, limit=RateLimit(rate=0.001, burst=2))
    with TestClient(app, base_url="http://127.0.0.1") as c:
        one = {"cf-connecting-ip": "203.0.113.1"}
        assert [c.get("/home", headers=one).status_code for _ in range(3)] == [200, 200, 429]
        assert c.get("/home", headers={"cf-connecting-ip": "203.0.113.2"}).status_code == 200

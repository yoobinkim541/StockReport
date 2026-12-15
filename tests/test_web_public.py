import base64

import pytest
from starlette.testclient import TestClient

from dashboard import data, views, web_public, web_vault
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
    monkeypatch.setenv("PUBLIC_APP_DB", str(tmp_path / "accounts.sqlite3"))
    web_vault._logins.hits.clear()
    web_vault._signups.hits.clear()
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
    from dashboard import web_wiki

    web_wiki.cache_clear()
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


PROOF = "a" * 43
CIPHER = base64.b64encode(b"\0" * 40).decode()


def test_account_vault_is_private_and_versioned(client):
    signup = client.post("/api/v1/account/signup", json={"email": " Me@Example.com ", "proof": PROOF})
    assert signup.json()["email"] == "me@example.com"
    assert signup.headers["cache-control"] == "no-store"
    assert client.post("/api/v1/account/signup", json={"email": "me@example.com", "proof": PROOF}).status_code == 409
    assert client.post("/api/v1/account/login", json={"email": "me@example.com", "proof": "b" * 43}).status_code == 401
    assert client.post("/api/v1/account/login", json={"email": "no@example.com", "proof": PROOF}).status_code == 401
    me = {"authorization": "Bearer " + client.post(
        "/api/v1/account/login", json={"email": "me@example.com", "proof": PROOF}
    ).json()["session"]}
    other = {"authorization": "Bearer " + client.post(
        "/api/v1/account/signup", json={"email": "you@example.com", "proof": PROOF}
    ).json()["session"]}

    assert client.get("/api/v1/vault", headers=me).status_code == 404
    assert client.put("/api/v1/vault", headers=me, json={"base": 0, "data": CIPHER}).json() == {"version": 1}
    # A second device that has not pulled yet cannot overwrite the newer copy.
    stale = client.put("/api/v1/vault", headers=me, json={"base": 0, "data": CIPHER})
    assert stale.status_code == 409 and stale.json()["version"] == 1
    assert client.get("/api/v1/vault", headers=me).json() == {"version": 1, "data": CIPHER}
    assert client.get("/api/v1/vault", headers=other).status_code == 404
    assert client.get("/api/v1/vault", headers={"authorization": "Bearer forged"}).status_code == 401

    assert client.post("/api/v1/account/logout", headers=me).status_code == 200
    assert client.get("/api/v1/vault", headers=me).status_code == 401
    assert client.delete("/api/v1/account", headers=other).json() == {"deleted": True}
    assert client.post("/api/v1/account/login", json={"email": "you@example.com", "proof": PROOF}).status_code == 401


def test_google_sign_in_checks_the_token(client, monkeypatch):
    nonce = "n" * 32
    claims = {
        "aud": web_vault.GOOGLE_CLIENT_ID, "iss": "https://accounts.google.com", "sub": "1234567890",
        "email": "g@example.com", "email_verified": "true", "nonce": nonce, "exp": "9999999999",
    }
    issued = {}
    monkeypatch.setattr(web_vault, "_tokeninfo", lambda token: issued.get(token, {}))

    def sign_in(token, sent=nonce):
        return client.post("/api/v1/account/google", json={"credential": token, "nonce": sent})

    issued.update(
        good=claims,
        other_app={**claims, "aud": "someone-else.apps.googleusercontent.com"},
        unverified={**claims, "email_verified": "false"},
    )
    assert client.get("/api/v1/account/google").json() == {"client_id": web_vault.GOOGLE_CLIENT_ID}
    for token in ("other_app", "unverified", "forged"):
        assert sign_in(token).status_code == 401
    # A token captured from another sign-in attempt carries that attempt's nonce.
    assert sign_in("good", "m" * 32).status_code == 401

    first = sign_in("good").json()
    assert (first["email"], first["id"]) == ("g@example.com", "google:1234567890")
    me = {"authorization": "Bearer " + first["session"]}
    assert client.put("/api/v1/vault", headers=me, json={"base": 0, "data": CIPHER}).json() == {"version": 1}
    again = {"authorization": "Bearer " + sign_in("good").json()["session"]}
    assert client.get("/api/v1/vault", headers=again).json()["version"] == 1
    # The Google account number is not an email login.
    assert client.post("/api/v1/account/login", json={"email": "google:1234567890", "proof": PROOF}).status_code == 400


def test_only_owner_google_accounts_learn_the_private_terminal(client, monkeypatch):
    nonce = "n" * 32
    claims = {
        "aud": web_vault.GOOGLE_CLIENT_ID, "iss": "https://accounts.google.com", "email_verified": "true",
        "nonce": nonce, "exp": "9999999999",
    }
    issued = {
        "owner": {**claims, "sub": "1", "email": "Owner@Example.com"},
        "visitor": {**claims, "sub": "2", "email": "visitor@example.com"},
    }
    monkeypatch.setattr(web_vault, "_tokeninfo", lambda token: issued.get(token, {}))
    monkeypatch.setenv("PUBLIC_APP_OWNER_EMAILS", "owner@example.com, other@example.com")
    monkeypatch.setenv("PUBLIC_APP_OWNER_TERMINAL", "https://private.example")

    def sign_in(token):
        return client.post("/api/v1/account/google", json={"credential": token, "nonce": nonce}).json()

    assert sign_in("owner")["terminal"] == "https://private.example"
    assert "terminal" not in sign_in("visitor")


def test_code_vault_requires_its_token(client):
    owner = {"x-sync-id": "c" * 64, "x-sync-token": PROOF}
    thief = {"x-sync-id": "c" * 64, "x-sync-token": "z" * 43}
    assert client.put("/api/v1/vault", headers=owner, json={"base": 0, "data": CIPHER}).json() == {"version": 1}
    assert client.get("/api/v1/vault", headers=thief).status_code == 404
    assert client.put("/api/v1/vault", headers=thief, json={"base": 1, "data": CIPHER}).status_code == 403
    assert client.delete("/api/v1/vault", headers=thief).status_code == 403
    assert client.get("/api/v1/vault", headers={"x-sync-id": "../x", "x-sync-token": PROOF}).status_code == 400
    too_big = base64.b64encode(b"\0" * (web_vault.MAX_DATA + 1)).decode()
    assert client.put("/api/v1/vault", headers=owner, json={"base": 1, "data": too_big}).status_code == 413
    assert client.delete("/api/v1/vault", headers=owner).json() == {"deleted": True}
    assert client.get("/api/v1/vault", headers=owner).status_code == 404


def test_rate_limit_per_visitor(tmp_path):
    (tmp_path / "home.html").write_text("home")
    app = PublicGateway(root=tmp_path, limit=RateLimit(rate=0.001, burst=2))
    with TestClient(app, base_url="http://127.0.0.1") as c:
        one = {"cf-connecting-ip": "203.0.113.1"}
        assert [c.get("/home", headers=one).status_code for _ in range(3)] == [200, 200, 429]
        assert c.get("/home", headers={"cf-connecting-ip": "203.0.113.2"}).status_code == 200

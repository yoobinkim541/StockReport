"""Public terminal: market data plus visitor accounts whose data the server cannot read.

Watchlists, holdings and drawings live in each visitor's browser; signed-in or sync-code visitors
also keep a server copy that the browser encrypts first (``web_vault``). Nothing here reads the owner's accounts,
broker sessions, mock accounts, conversations or drawings. Run it as its own process without the
owner's ``.env``.
"""

from __future__ import annotations

import math
import os
import re
import threading
import time
from pathlib import Path

import anyio
from cachetools import TTLCache
from starlette.datastructures import MutableHeaders
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Mount, Route, Router
from starlette.staticfiles import StaticFiles
from starlette.types import Receive, Scope, Send

from dashboard import web_analysis, web_chart, web_desk, web_market, web_vault, web_wiki

ROOT = Path(__file__).resolve().parents[1]
SCREENS = ("home", "portfolio", "watchlist", "ticker", "chart", "kr-etf", "market", "research", "wiki", "account")
_SYMBOL = re.compile(r"[A-Z0-9][A-Z0-9.^=-]{0,19}")
# Provider work shares four cores with the owner's trading jobs; queue instead of fanning out.
_WORKERS = anyio.CapacityLimiter(4)
_QUOTES: TTLCache = TTLCache(maxsize=4096, ttl=30)
_QUOTES_LOCK = threading.Lock()
_CSP = (
    "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
)


class RateLimit:
    """Token bucket per client address."""

    def __init__(self, rate: float, burst: int):
        self.rate, self.burst = rate, burst
        self.buckets: dict[str, tuple[float, float]] = {}
        self.lock = threading.Lock()

    def allow(self, key: str, now: float) -> bool:
        with self.lock:
            if len(self.buckets) > 20000:
                self.buckets = {k: v for k, v in self.buckets.items() if now - v[1] < 60}
            tokens, last = self.buckets.get(key, (self.burst, now))
            tokens = min(self.burst, tokens + (now - last) * self.rate)
            if tokens < 1:
                self.buckets[key] = (tokens, now)
                return False
            self.buckets[key] = (tokens - 1, now)
            return True


def _symbols(text: str) -> list[str] | None:
    items = list(dict.fromkeys(s.strip().upper() for s in text.split(",") if s.strip()))
    if not 0 < len(items) <= 50 or not all(_SYMBOL.fullmatch(s) for s in items):
        return None
    return items


def _quotes(symbols: list[str]) -> dict:
    from dashboard import views

    import ticker_names

    with _QUOTES_LOCK:
        found = {s: _QUOTES[s] for s in symbols if s in _QUOTES}
    missing = [s for s in symbols if s not in found]
    if missing:
        fetched = views.watchlist_quotes(missing)
        with _QUOTES_LOCK:
            for symbol in missing:
                item = fetched.get(symbol) or {}
                price = item.get("price")
                quote = {
                    "symbol": item.get("symbol") or symbol,
                    "name": ticker_names.label(symbol, allow_net=False).removesuffix(f" ({symbol})"),
                    "price": float(price) if isinstance(price, (int, float)) and math.isfinite(price) else None,
                    "change": web_desk._cell(item.get("chg_pct")),
                    "currency": item.get("currency") or ("KRW" if symbol.endswith((".KS", ".KQ")) else "USD"),
                    "asOf": str(item.get("as_of") or ""),
                }
                _QUOTES[symbol] = found[symbol] = quote
    return found


def quotes(request: Request):
    symbols = _symbols(request.query_params.get("symbols", ""))
    if symbols is None:
        return JSONResponse({"error": "종목은 쉼표로 구분해 50개까지 조회할 수 있습니다."}, 400)
    return JSONResponse({"quotes": _quotes(symbols)})


def quote(request: Request):
    symbol = web_chart._symbol(request.query_params)
    if not symbol or not _SYMBOL.fullmatch(symbol):
        return JSONResponse({"error": "종목을 확인하세요."}, 400)
    item = _quotes([symbol])[symbol]
    return JSONResponse({"symbol": symbol, "price": item["price"], "asOf": item["asOf"], "source": "yfinance"})


def desk(request: Request):
    screen = request.path_params["screen"]
    symbol = web_chart._symbol(request.query_params)
    if screen == "market":
        view = web_desk.market_view()
    elif screen == "kr-etf":
        view = web_desk.kr_etf_view(symbol)
    elif screen == "ticker" and symbol:
        view = web_desk.ticker_market_view(symbol)
    elif screen == "research":
        view = web_desk.research_view()
    else:
        return JSONResponse({"error": "화면 또는 종목을 확인하세요."}, 404)
    return JSONResponse({**view, "canEdit": False})


def _bounded(handler):
    async def endpoint(request: Request):
        try:
            with anyio.fail_after(20):
                return await anyio.to_thread.run_sync(handler, request, limiter=_WORKERS)
        except TimeoutError:
            return JSONResponse({"error": "요청이 많습니다. 잠시 후 다시 시도하세요."}, 503)

    return endpoint


def _page(request: Request):
    screen = request.path_params.get("screen", "home")
    path = request.state.root / f"{screen}.html"
    if screen not in SCREENS or not path.is_file():
        return Response("화면을 찾을 수 없습니다.", 404)
    return FileResponse(path, media_type="text/html")


def _routes(root: Path):
    return Router(
        routes=[
            Route("/", lambda request: RedirectResponse("/home", 307)),
            Route("/api/v1/search", _bounded(web_chart.search)),
            Route("/api/v1/bars", _bounded(web_chart.bars)),
            Route("/api/v1/quote", _bounded(quote)),
            Route("/api/v1/quotes", _bounded(quotes)),
            Route("/api/v1/desk/{screen}", _bounded(desk)),
            *(Route(r.path, _bounded(r.endpoint)) for r in web_market.routes),
            *(Route(r.path, _bounded(r.endpoint)) for r in web_analysis.routes),
            Route("/api/v1/wiki", _bounded(web_wiki.graph)),
            Route("/api/v1/wiki/{key}", _bounded(web_wiki.article)),
            *web_vault.routes,
            Mount("/_next/static", StaticFiles(directory=root / "_next/static", check_dir=False)),
            Route("/{screen}", _page),
        ]
    )


# Browser reuse absorbs repeat views; per-visitor state never reaches the server.
_MAX_AGE = (
    ("/_next/static/", "public, max-age=31536000, immutable"),
    ("/api/v1/search", "public, max-age=86400"),
    ("/api/v1/wiki", "public, max-age=300"),
    ("/api/v1/market/", "public, max-age=120"),
    ("/api/v1/analysis/", "public, max-age=300"),
    ("/api/v1/desk/", "public, max-age=120"),
    ("/api/v1/quote", "public, max-age=15"),
    ("/api/v1/bars", "public, max-age=15"),
)


class PublicGateway:
    def __init__(self, *, root: Path | None = None, limit: RateLimit | None = None):
        self.root = root or Path(os.getenv("PUBLIC_TERMINAL_ROOT", ROOT / "terminal/out-public"))
        self.router = _routes(self.root)
        self.limit = limit or RateLimit(rate=5, burst=120)

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] == "lifespan":
            return await self.router(scope, receive, send)
        if scope["type"] != "http":
            return
        path = scope["path"]

        async def headed(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                ok = message["status"] < 400
                policy = next((value for prefix, value in _MAX_AGE if path.startswith(prefix)), "no-cache")
                private = path.startswith(web_vault.WRITE_PREFIXES)
                headers["cache-control"] = policy if ok and not private else "no-store"
                headers["x-content-type-options"] = "nosniff"
                headers["referrer-policy"] = "strict-origin-when-cross-origin"
                headers["content-security-policy"] = _CSP
            await send(message)

        # Only accounts and encrypted vaults accept writes; they authenticate by header, never cookie.
        if scope["method"] not in ("GET", "HEAD") and not path.startswith(web_vault.WRITE_PREFIXES):
            return await Response(status_code=405, headers={"allow": "GET, HEAD"})(scope, receive, headed)
        request = Request(scope)
        # Bound to 127.0.0.1 behind the Cloudflare tunnel, so this header is the visitor.
        client = request.headers.get("cf-connecting-ip") or (request.client.host if request.client else "")
        if not path.startswith("/_next/static/") and not self.limit.allow(client, time.monotonic()):
            response = JSONResponse({"error": "요청이 너무 잦습니다. 잠시 후 다시 시도하세요."}, 429)
            return await response(scope, receive, headed)
        scope.setdefault("state", {})["root"] = self.root
        scope["state"]["public"] = True
        await self.router(scope, receive, headed)


app = PublicGateway()

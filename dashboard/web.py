"""Private terminal ASGI app: standalone via uvicorn, or mounted during the UI migration."""

from __future__ import annotations

import json
import logging
import os
import time
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

from starlette.concurrency import run_in_threadpool
from starlette.datastructures import MutableHeaders
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Mount, Route, Router
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Receive, Scope, Send

from dashboard import auth

ROOT = Path(__file__).resolve().parents[1]
SCREENS = (
    "chart",
    "ticker",
    "home",
    "portfolio",
    "watchlist",
    "market",
    "kr-etf",
    "research",
    "agent",
    "paper",
    "wiki",
)
_LOG = logging.getLogger(__name__)
_LOGIN = """<!doctype html><html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>퀀트 터미널 · 로그인</title><style>body{margin:0;display:grid;place-items:center;min-height:100dvh;background:#10141b;color:#ebeff7;font:16px system-ui}form{width:min(330px,85vw)}input,button{display:block;box-sizing:border-box;width:100%%;padding:14px;margin-top:14px;font:inherit;border-radius:8px;border:1px solid #3a4456;background:#171e29;color:inherit}button{background:#a5c7ff;color:#121822;cursor:pointer}p{color:#ffad80}</style><form method="post"><h2>퀀트 터미널</h2><label>대시보드 비밀번호<input type="password" name="password" required autocomplete="current-password"></label><button>로그인</button><p role="alert">%s</p></form></html>"""


def _authenticated(request: Request):
    token = request.cookies.get(auth.COOKIE_NAME)
    return bool(token and auth.verify_token(token, os.getenv("DASHBOARD_PASSWORD"), auth._server_salt()))


def _login(request, password):
    ip = auth.client_ip(request.headers)
    now = time.time()
    if auth._with_failures(lambda state: auth.throttle_remaining(state, ip, now)) > 0:
        return HTMLResponse(_LOGIN % "잠시 후 다시 시도하세요.", 429)
    secret = os.getenv("DASHBOARD_PASSWORD")
    if not password.isascii() or not auth.verify_password(password, secret):
        count = auth._with_failures(lambda state: auth.record_failure(state, ip, now))
        if count == auth.FREE_ATTEMPTS:
            auth._alert_lockout(ip, count)
        return HTMLResponse(_LOGIN % "비밀번호를 확인하세요.", 401)
    auth._with_failures(lambda state: auth.record_success(state, ip))
    response = RedirectResponse(request.url.path + ("?" + request.url.query if request.url.query else ""), 303)
    response.set_cookie(
        auth.COOKIE_NAME,
        auth.issue_token(secret, auth._server_salt()),
        httponly=True,
        max_age=auth.TOKEN_TTL_S,
        samesite="lax",
        secure=request.url.hostname not in {"localhost", "127.0.0.1"},
    )
    return response


def _page(request: Request):
    screen = request.path_params["screen"]
    if screen not in SCREENS:
        return Response(status_code=404)
    path = request.state.root / f"{screen}.html"
    if not path.is_file():
        return HTMLResponse('새 화면을 준비할 수 없습니다. <a href="/">기존 화면 열기</a>', 503)
    return FileResponse(path, media_type="text/html")


@lru_cache(maxsize=2)
def _routes(root: Path):
    from dashboard import web_analysis, web_chart, web_desk, web_market, web_wiki

    return Router(
        routes=[
            Route("/web/{screen}", _page),
            Mount("/web/_next/static", StaticFiles(directory=root / "_next/static", check_dir=False)),
            *web_chart.routes,
            *web_desk.routes,
            *web_market.routes,
            *web_analysis.routes,
            *web_wiki.routes,
        ]
    )


def _settings(path: Path):
    # The rollout file is atomically replaceable without restarting either UI.
    try:
        config = json.loads(path.read_text())
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        _LOG.exception("Invalid terminal rollout file")
        return {}
    return config if isinstance(config, dict) else {}


class WebGateway:
    def __init__(self, app: ASGIApp | None = None, *, root: Path | None = None, settings: Path | None = None):
        self.legacy = app
        self.root = root or Path(os.getenv("TERMINAL_ROOT", ROOT / "terminal/out"))
        self.settings = settings or ROOT / "build/terminal-rollout.json"

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] != "http":
            return await (self.legacy or _routes(self.root))(scope, receive, send)
        request = Request(scope, receive)
        path = scope["path"]
        screen = path.strip("/") or "home"
        if screen in SCREENS and request.method == "GET":
            config = _settings(self.settings)
            defaults = config.get("default")
            if not self.legacy or (
                isinstance(defaults, list)
                and screen in defaults
                and "legacy" not in request.query_params
                and (self.root / f"{screen}.html").is_file()
            ):
                suffix = "?" + request.url.query if request.url.query else ""
                return await RedirectResponse("/web/" + screen + suffix, 307, headers={"Cache-Control": "no-store"})(
                    scope, receive, send
                )
        if not path.startswith(("/web/", "/api/v1/")):
            if self.legacy:
                return await self.legacy(scope, receive, send)
            return await Response(status_code=404)(scope, receive, send)

        async def private(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["cache-control"] = "private, no-store"
                headers["x-content-type-options"] = "nosniff"
                headers["referrer-policy"] = "same-origin"
                headers["content-security-policy"] = "frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
            await send(message)

        page = path.removeprefix("/web/") in SCREENS
        if request.method not in ("GET", "HEAD"):
            origin = urlsplit(request.headers.get("origin", ""))
            local = request.url.hostname in {"localhost", "127.0.0.1"}
            if (
                origin.netloc != request.headers.get("host")
                or origin.scheme != ("http" if local else "https")
                or request.headers.get("sec-fetch-site", "same-origin") != "same-origin"
            ):
                return await JSONResponse({"error": "출처가 일치하지 않습니다."}, 403)(scope, receive, private)
            length = request.headers.get("content-length", "")
            if not length.isdigit() or int(length) > (8192 if page else 1_050_000):
                return await Response(status_code=413)(scope, receive, private)
            if page and request.method == "POST":
                form = await request.form()
                response = await run_in_threadpool(_login, request, str(form.get("password", "")))
                return await response(scope, receive, private)
            if request.headers.get("content-type", "").split(";")[0] != "application/json":
                return await Response(status_code=415)(scope, receive, private)
        if not await run_in_threadpool(_authenticated, request):
            response = HTMLResponse(_LOGIN % "", 401) if page else JSONResponse({"error": "로그인이 필요합니다."}, 401)
            return await response(scope, receive, private)
        config = _settings(self.settings)
        request.state.root = self.root
        request.state.can_edit = config.get("drawingWrites") is True
        request.state.write_screens = {
            screen for screen in ("watchlist", "research", "agent") if config.get(screen + "Writes") is True
        }
        if path == "/api/v1/metrics" and request.method == "POST":
            try:
                metric = await request.json()
                if metric["name"] in ("ready", "change", "visibility", "drag", "wiki") and 0 <= metric["ms"] < 120000:
                    _LOG.info("terminal timing %s %.1f ms", metric["name"], metric["ms"])
            except (KeyError, TypeError, ValueError):
                return await Response(status_code=400)(scope, receive, private)
            return await Response(status_code=204)(scope, receive, private)
        await _routes(self.root)(scope, receive, private)


app = WebGateway()

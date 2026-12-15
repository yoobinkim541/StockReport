"""Accounts and sync vaults for the public app.

The browser encrypts everything before upload with a key the server never sees: derived from
the password for email accounts, from a separate data password for Google accounts, from the
sync code for code vaults. The server keeps the email (or Google account number),
a scrypt hash of a separate login proof, session hashes and ciphertext. It cannot read
watchlists, holdings or drawings, and it cannot reset a forgotten password without losing them.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import anyio
import httpx
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

_EMAIL = re.compile(r"[^@\s]{1,64}@[^@\s]{1,189}\.[^@\s]{2,63}")
_PROOF = re.compile(r"[A-Za-z0-9_-]{43}")
_VAULT_ID = re.compile(r"[0-9a-f]{64}")
MAX_DATA = 1_000_000
# Public by design: the browser sends it to Google, and Google puts it in every ID token's `aud`.
GOOGLE_CLIENT_ID = os.getenv(
    "GOOGLE_CLIENT_ID", "684207407582-aupn858imngg9t8fggdh61tp73f657te.apps.googleusercontent.com"
)
_GOOGLE_ISSUERS = ("accounts.google.com", "https://accounts.google.com")
_NONCE = re.compile(r"[A-Za-z0-9_-]{22,64}")
SESSION_DAYS = 90
_SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (id TEXT PRIMARY KEY, email TEXT UNIQUE NOT NULL,
  proof BLOB NOT NULL, salt BLOB NOT NULL, created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS sessions (token BLOB PRIMARY KEY, account TEXT NOT NULL, expires REAL NOT NULL);
CREATE TABLE IF NOT EXISTS vaults (id TEXT PRIMARY KEY, token BLOB, version INTEGER NOT NULL,
  data BLOB NOT NULL, updated REAL NOT NULL);
"""
_lock = threading.Lock()
_ready: set[str] = set()


def _path() -> Path:
    # Kept apart from the owner's ~/.local/share/stock-report data.
    return Path(os.getenv("PUBLIC_APP_DB") or Path.home() / ".local/share/stock-report-public/accounts.sqlite3")


@contextmanager
def _db():
    path = _path()
    if str(path) not in _ready:
        with _lock:
            path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10, isolation_level=None)
    try:
        if str(path) not in _ready:
            with _lock:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.executescript(_SCHEMA)
                _ready.add(str(path))
        yield conn
    finally:
        conn.close()


def _sha(text: str) -> bytes:
    return hashlib.sha256(text.encode()).digest()


def _scrypt(proof: str, salt: bytes) -> bytes:
    return hashlib.scrypt(proof.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)


def _error(message: str, status: int):
    return JSONResponse({"error": message}, status)


async def _body(request: Request) -> dict | None:
    if int(request.headers.get("content-length") or 0) > MAX_DATA * 2:
        return None
    try:
        body = await request.json()
    except ValueError:
        return None
    return body if isinstance(body, dict) else None


def _credentials(body: dict | None):
    email = str((body or {}).get("email") or "").strip().lower()
    proof = str((body or {}).get("proof") or "")
    if not _EMAIL.fullmatch(email) or not _PROOF.fullmatch(proof):
        return None
    return email, proof


def _new_session(conn: sqlite3.Connection, account: str) -> str:
    token = secrets.token_urlsafe(32)
    now = time.time()
    conn.execute("DELETE FROM sessions WHERE expires < ?", (now,))
    conn.execute("INSERT INTO sessions VALUES (?, ?, ?)", (_sha(token), account, now + SESSION_DAYS * 86400))
    return token


def _signup(email: str, proof: str):
    salt = secrets.token_bytes(16)
    account = secrets.token_hex(16)
    digest = _scrypt(proof, salt)
    with _db() as conn:
        try:
            conn.execute("INSERT INTO accounts VALUES (?, ?, ?, ?, ?)", (account, email, digest, salt, time.time()))
        except sqlite3.IntegrityError:
            return _error("이미 가입된 이메일입니다. 로그인하세요.", 409)
        return JSONResponse({"session": _new_session(conn, account), "email": email})


def _login(email: str, proof: str):
    with _db() as conn:
        row = conn.execute("SELECT id, proof, salt FROM accounts WHERE email = ?", (email,)).fetchone()
        # Unknown email still pays for scrypt so timing does not reveal registration.
        digest = _scrypt(proof, row[2] if row else b"\0" * 16)
        if not row or not hmac.compare_digest(digest, row[1]):
            return _error("이메일 또는 비밀번호가 맞지 않습니다.", 401)
        return JSONResponse({"session": _new_session(conn, row[0]), "email": email})


def _tokeninfo(token: str) -> dict:
    """Google checks the signature and expiry; we check who the token was issued for."""
    try:
        response = httpx.get("https://oauth2.googleapis.com/tokeninfo", params={"id_token": token}, timeout=10)
    except httpx.HTTPError:
        return {}
    return response.json() if response.status_code == 200 else {}


def _google(token: str, nonce: str, client: str):
    claims = _tokeninfo(token)
    if (
        claims.get("aud") != GOOGLE_CLIENT_ID
        or claims.get("iss") not in _GOOGLE_ISSUERS
        or str(claims.get("email_verified")) != "true"
        or not hmac.compare_digest(str(claims.get("nonce", "")), nonce)
        or not str(claims.get("sub", "")).isdigit()
        or int(claims.get("exp", 0)) < time.time()
    ):
        return _error("Google 로그인을 확인하지 못했습니다. 다시 시도하세요.", 401)
    # Google accounts have no login proof; the key "google:<sub>" never matches an email login.
    key = "google:" + claims["sub"]
    with _db() as conn:
        row = conn.execute("SELECT id FROM accounts WHERE email = ?", (key,)).fetchone()
        if not row and not _signups.allow(client):
            return _error("가입 요청이 너무 많습니다. 잠시 후 다시 시도하세요.", 429)
        account = row[0] if row else secrets.token_hex(16)
        if not row:
            conn.execute("INSERT INTO accounts VALUES (?, ?, ?, ?, ?)", (account, key, b"", b"", time.time()))
        result = {"session": _new_session(conn, account), "email": claims.get("email", ""), "id": key}
    # The owner's own data never enters this app; their Google accounts only get the address of
    # the private terminal, which Cloudflare Access and the dashboard password still guard.
    owners = {e.strip().lower() for e in os.getenv("PUBLIC_APP_OWNER_EMAILS", "").split(",") if e.strip()}
    terminal = os.getenv("PUBLIC_APP_OWNER_TERMINAL", "")
    if terminal and str(claims.get("email", "")).lower() in owners:
        result["terminal"] = terminal
    return JSONResponse(result)


def _account(request: Request, conn: sqlite3.Connection) -> str | None:
    header = request.headers.get("authorization", "")
    if not header.startswith("Bearer "):
        return None
    row = conn.execute(
        "SELECT account FROM sessions WHERE token = ? AND expires > ?", (_sha(header[7:]), time.time())
    ).fetchone()
    return row[0] if row else None


def _vault(request: Request, conn: sqlite3.Connection):
    """(vault id, token hash for code vaults) or an error response."""
    if request.headers.get("authorization"):
        account = _account(request, conn)
        return ("account:" + account, None) if account else _error("로그인이 만료됐습니다. 다시 로그인하세요.", 401)
    vault, token = request.headers.get("x-sync-id", ""), request.headers.get("x-sync-token", "")
    if not _VAULT_ID.fullmatch(vault) or not _PROOF.fullmatch(token):
        return _error("동기화 코드를 확인하세요.", 400)
    return vault, _sha(token)


def _owned(conn, vault: str, token: bytes | None):
    row = conn.execute("SELECT token, version, data FROM vaults WHERE id = ?", (vault,)).fetchone()
    if row and token is not None and not hmac.compare_digest(row[0], token):
        return False, None
    return True, row


def _read(request: Request):
    with _db() as conn:
        target = _vault(request, conn)
        if isinstance(target, Response):
            return target
        ok, row = _owned(conn, *target)
        if not ok or not row:
            return _error("저장된 동기화 데이터가 없습니다.", 404)
        return JSONResponse({"version": row[1], "data": base64.b64encode(row[2]).decode()})


def _write(request: Request, body: dict | None):
    try:
        base = int((body or {}).get("base"))
        data = base64.b64decode(str(body["data"]), validate=True)
    except (KeyError, TypeError, ValueError, binascii.Error):
        return _error("동기화 데이터 형식이 잘못됐습니다.", 400)
    if not 12 < len(data) <= MAX_DATA:
        return _error("동기화 데이터가 너무 큽니다.", 413)
    with _db() as conn:
        target = _vault(request, conn)
        if isinstance(target, Response):
            return target
        vault, token = target
        conn.execute("BEGIN IMMEDIATE")
        ok, row = _owned(conn, vault, token)
        if not ok:
            conn.execute("ROLLBACK")
            return _error("동기화 코드를 확인하세요.", 403)
        current = row[1] if row else 0
        if base != current:
            conn.execute("ROLLBACK")
            return JSONResponse(
                {"error": "다른 기기의 변경이 먼저 저장됐습니다.", "version": current}, 409
            )
        conn.execute(
            "INSERT INTO vaults VALUES (?, ?, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET "
            "version = excluded.version, data = excluded.data, updated = excluded.updated",
            (vault, token, current + 1, data, time.time()),
        )
        conn.execute("COMMIT")
        return JSONResponse({"version": current + 1})


def _erase(request: Request):
    with _db() as conn:
        target = _vault(request, conn)
        if isinstance(target, Response):
            return target
        ok, row = _owned(conn, *target)
        if not ok:
            return _error("동기화 코드를 확인하세요.", 403)
        conn.execute("DELETE FROM vaults WHERE id = ?", (target[0],))
        return JSONResponse({"deleted": bool(row)})


def _logout(request: Request):
    header = request.headers.get("authorization", "")
    with _db() as conn:
        conn.execute("DELETE FROM sessions WHERE token = ?", (_sha(header[7:]),))
    return JSONResponse({"ok": True})


def _close(request: Request):
    with _db() as conn:
        account = _account(request, conn)
        if not account:
            return _error("로그인이 만료됐습니다. 다시 로그인하세요.", 401)
        conn.execute("DELETE FROM vaults WHERE id = ?", ("account:" + account,))
        conn.execute("DELETE FROM sessions WHERE account = ?", (account,))
        conn.execute("DELETE FROM accounts WHERE id = ?", (account,))
    return JSONResponse({"deleted": True})


class _Attempts:
    """Sliding window per key for signup and login guessing."""

    def __init__(self, limit: int, window: float):
        self.limit, self.window = limit, window
        self.hits: dict[str, list[float]] = {}
        self.lock = threading.Lock()

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        with self.lock:
            if len(self.hits) > 20000:
                self.hits.clear()
            recent = [t for t in self.hits.get(key, []) if now - t < self.window]
            self.hits[key] = recent + [now]
            return len(recent) < self.limit


_signups = _Attempts(5, 3600)
_logins = _Attempts(10, 600)


def _client(request: Request) -> str:
    return request.headers.get("cf-connecting-ip") or (request.client.host if request.client else "")


async def signup(request: Request):
    if not _signups.allow(_client(request)):
        return _error("가입 요청이 너무 많습니다. 잠시 후 다시 시도하세요.", 429)
    found = _credentials(await _body(request))
    if not found:
        return _error("이메일과 비밀번호를 확인하세요.", 400)
    return await anyio.to_thread.run_sync(_signup, *found)


async def login(request: Request):
    found = _credentials(await _body(request))
    if not found:
        return _error("이메일과 비밀번호를 확인하세요.", 400)
    if not (_logins.allow(_client(request)) and _logins.allow("email:" + found[0])):
        return _error("로그인 시도가 너무 많습니다. 10분 뒤 다시 시도하세요.", 429)
    return await anyio.to_thread.run_sync(_login, *found)


async def google(request: Request):
    if request.method == "GET":
        return JSONResponse({"client_id": GOOGLE_CLIENT_ID})
    body = await _body(request) or {}
    token, nonce = str(body.get("credential") or ""), str(body.get("nonce") or "")
    if not token or len(token) > 4096 or not _NONCE.fullmatch(nonce):
        return _error("Google 로그인을 확인하지 못했습니다. 다시 시도하세요.", 400)
    if not _logins.allow(_client(request)):
        return _error("로그인 시도가 너무 많습니다. 10분 뒤 다시 시도하세요.", 429)
    return await anyio.to_thread.run_sync(_google, token, nonce, _client(request))


async def logout(request: Request):
    return await anyio.to_thread.run_sync(_logout, request)


async def account(request: Request):
    return await anyio.to_thread.run_sync(_close, request)


async def vault(request: Request):
    if request.method == "GET":
        return await anyio.to_thread.run_sync(_read, request)
    if request.method == "DELETE":
        return await anyio.to_thread.run_sync(_erase, request)
    body = await _body(request)
    return await anyio.to_thread.run_sync(_write, request, body)


routes = [
    Route("/api/v1/account/signup", signup, methods=["POST"]),
    Route("/api/v1/account/login", login, methods=["POST"]),
    Route("/api/v1/account/logout", logout, methods=["POST"]),
    Route("/api/v1/account/google", google, methods=["GET", "POST"]),
    Route("/api/v1/account", account, methods=["DELETE"]),
    Route("/api/v1/vault", vault, methods=["GET", "PUT", "DELETE"]),
]
WRITE_PREFIXES = ("/api/v1/account", "/api/v1/vault")

"""Shared-password POC access with revocable server-side sessions."""
from __future__ import annotations

from contextvars import ContextVar
import hashlib
import re
import secrets
import time
from functools import lru_cache
from threading import Lock

INPROCESS_TRUSTED: ContextVar[bool] = ContextVar("fleetrouting_inprocess_trusted", default=False)

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, SecretStr
from starlette.middleware.base import BaseHTTPMiddleware

from .config import settings
from .state import InMemoryStore, RedisStore, SessionStore

COOKIE_NAME = "fleetrouting_access"
SESSION_SECONDS = 8 * 60 * 60
PASSWORD_ROUNDS = 600_000
LOGIN_LIMIT = 6
LOGIN_WINDOW_SECONDS = 60
_TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_-]{43}")
_attempt_lock = Lock()
_attempts: dict[str, tuple[int, int]] = {}
router = APIRouter(prefix="/api/auth", tags=["site access"])


class AccessRedisStore(RedisStore):
    _PREFIX = "fleetrouting:access:"

    def allow_login(self, key: str) -> bool:
        count = self._r.eval(
            "local count = redis.call('INCR', KEYS[1]); "
            "if count == 1 then redis.call('EXPIRE', KEYS[1], ARGV[1]) end; "
            "return count",
            1, self._key(f"attempt:{key}"), LOGIN_WINDOW_SECONDS * 2,
        )
        return int(count) <= LOGIN_LIMIT


@lru_cache(maxsize=2)
def _access_store(redis_url: str | None) -> SessionStore:
    if not redis_url:
        return InMemoryStore()
    import redis

    client = redis.from_url(
        redis_url, decode_responses=False,
        socket_connect_timeout=2, socket_timeout=2,
    )
    return AccessRedisStore(redis_url, client=client)


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), bytes.fromhex(salt), PASSWORD_ROUNDS,
    ).hex()
    return f"pbkdf2_sha256${PASSWORD_ROUNDS}${salt}${digest}"


def _configured() -> bool:
    encoded = settings.site_password_hash.get_secret_value()
    return bool(re.fullmatch(
        rf"pbkdf2_sha256\${PASSWORD_ROUNDS}\$[0-9a-f]{{32}}\$[0-9a-f]{{64}}",
        encoded,
    ))


def _password_version() -> str:
    return hashlib.sha256(settings.site_password_hash.get_secret_value().encode()).hexdigest()


def _verify_password(password: str) -> bool:
    if not _configured() or len(password) > 256:
        return False
    _, rounds, salt, expected = settings.site_password_hash.get_secret_value().split("$")
    actual = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), bytes.fromhex(salt), int(rounds),
    ).hex()
    return secrets.compare_digest(actual, expected)


def session_key(token: str) -> str:
    return "session:" + hashlib.sha256(token.encode()).hexdigest()


def authenticated(request: Request) -> bool:
    if not settings.site_auth_enabled:
        return True
    token = request.cookies.get(COOKIE_NAME, "")
    if not _configured() or not _TOKEN_PATTERN.fullmatch(token):
        return False
    try:
        session = _access_store(settings.redis_url).get(session_key(token))
    except KeyError:
        return False
    return (
        session.get("active") is True
        and session.get("expires_at", 0) > time.time()
        and secrets.compare_digest(session.get("password_version", ""), _password_version())
    )


def _response(detail: str, status: int) -> JSONResponse:
    return JSONResponse({"detail": detail}, status_code=status, headers={"Cache-Control": "no-store"})


def _same_origin(request: Request) -> bool:
    if request.headers.get("sec-fetch-site") == "cross-site":
        return False
    origin = request.headers.get("origin")
    if not origin:
        return True
    allowed = {str(request.base_url).rstrip("/"), *settings.cors_origin_list}
    return origin.rstrip("/") in allowed


def _window() -> int:
    return int(time.time()) // LOGIN_WINDOW_SECONDS


def _allow_login(request: Request) -> bool:
    peer = request.client.host if request.client else "unknown"
    window = _window()
    key = f"{window}:{hashlib.sha256(peer.encode()).hexdigest()}"
    store = _access_store(settings.redis_url)
    if isinstance(store, AccessRedisStore):
        return store.allow_login(key)
    with _attempt_lock:
        for expired in [entry for entry, (bucket, _) in _attempts.items() if bucket != window]:
            del _attempts[expired]
        if key not in _attempts and len(_attempts) >= 4096:
            return False
        count = _attempts.get(key, (window, 0))[1] + 1
        _attempts[key] = (window, count)
        return count <= LOGIN_LIMIT


class SiteAccessMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        if INPROCESS_TRUSTED.get():
            return await call_next(request)
        path = request.url.path
        if not settings.site_auth_enabled or path == "/healthz" or path == "/internal" or path.startswith("/internal/"):
            return await call_next(request)
        if request.method not in {"GET", "HEAD", "OPTIONS"} and not _same_origin(request):
            return _response("Cross-origin request rejected.", 403)
        if path in {"/api/auth/session", "/api/auth/login", "/api/auth/logout"}:
            response = await call_next(request)
        else:
            if not _configured():
                return _response("Site access is not configured. Contact the demo owner.", 503)
            try:
                allowed = authenticated(request)
            except Exception:
                return _response("Site access is temporarily unavailable.", 503)
            if not allowed:
                return _response("Sign in to continue.", 401)
            response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response


class LoginRequest(BaseModel):
    password: SecretStr


@router.get("/session")
def get_session(request: Request):
    try:
        return {
            "required": settings.site_auth_enabled,
            "configured": not settings.site_auth_enabled or _configured(),
            "authenticated": authenticated(request),
        }
    except Exception:
        return _response("Site access is temporarily unavailable.", 503)


@router.post("/login")
def login(body: LoginRequest, request: Request):
    if not settings.site_auth_enabled:
        return {"authenticated": True}
    if not _configured():
        return _response("Site access is not configured. Contact the demo owner.", 503)
    try:
        if not _allow_login(request):
            response = _response("Too many attempts. Try again in a minute.", 429)
            response.headers["Retry-After"] = str(LOGIN_WINDOW_SECONDS)
            return response
        if not _verify_password(body.password.get_secret_value()):
            return _response("Incorrect password.", 401)
        store = _access_store(settings.redis_url)
        previous = request.cookies.get(COOKIE_NAME, "")
        if authenticated(request):
            store.save(session_key(previous), {"active": False})
        token = secrets.token_urlsafe(32)
        store.save(session_key(token), {
            "active": True,
            "expires_at": time.time() + SESSION_SECONDS,
            "password_version": _password_version(),
        })
    except Exception:
        return _response("Site access is temporarily unavailable.", 503)
    response = JSONResponse({"authenticated": True}, headers={"Cache-Control": "no-store"})
    response.set_cookie(
        COOKIE_NAME, token, max_age=SESSION_SECONDS,
        httponly=True, secure=settings.site_cookie_secure, samesite="strict", path="/",
    )
    return response


@router.post("/logout")
def logout(request: Request):
    try:
        token = request.cookies.get(COOKIE_NAME, "")
        if settings.site_auth_enabled and authenticated(request):
            _access_store(settings.redis_url).save(session_key(token), {"active": False})
    except Exception:
        return _response("Sign-out could not be completed. Try again.", 503)
    response = Response(status_code=204, headers={"Cache-Control": "no-store"})
    response.delete_cookie(
        COOKIE_NAME, path="/", httponly=True,
        secure=settings.site_cookie_secure, samesite="strict",
    )
    return response
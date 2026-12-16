"""Sign-in: user accounts, sessions, and the gate in front of every page and API route."""
import hashlib
import hmac
import secrets
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel
from starlette.responses import JSONResponse, RedirectResponse

from app.config import settings
from app.database import get_db_connection

COOKIE = "oe_session"
MIN_PASSWORD_LENGTH = 12
ROLES = ("admin", "member")
# Reachable with no session. The webhook checks its own bearer token.
OPEN_PATHS = {"/health", "/login", "/api/auth/login", "/api/cloudflare/inbound-webhook"}
# No Origin check: the mail worker that calls the webhook is not a browser.
NO_ORIGIN_CHECK = {"/api/cloudflare/inbound-webhook"}

MAX_FAILURES = 5
FAILURE_WINDOW_SECONDS = 15 * 60
_failures: Dict[str, List[float]] = {}

router = APIRouter(tags=["auth"])


# ---------- passwords ----------

def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, salt_hex, digest_hex = stored.split("$")
        if scheme != "scrypt":
            return False
        digest = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt_hex), n=2**14, r=8, p=1, dklen=32)
        return hmac.compare_digest(digest, bytes.fromhex(digest_hex))
    except Exception:
        return False


# A wrong email costs the same time as a wrong password, so the answer time names no account.
_DUMMY_HASH = hash_password(secrets.token_urlsafe(16))


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _now() -> datetime:
    return datetime.now(timezone.utc)


# ---------- storage ----------

async def init_auth() -> None:
    """Creates the account tables, and the first admin from ADMIN_EMAIL and ADMIN_PASSWORD."""
    conn = await get_db_connection()
    try:
        await conn.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            email TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT 'member',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        """)
        await conn.execute("""
        CREATE TABLE IF NOT EXISTS sessions (
            token_hash TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            expires_at TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        """)
        cur = await conn.execute("SELECT COUNT(*) AS n FROM users")
        if (await cur.fetchone())["n"] == 0:
            email, password = settings.admin_email.strip().lower(), settings.admin_password
            if not email or not password:
                print("[Auth] No account exists. Set ADMIN_EMAIL and ADMIN_PASSWORD and restart to make the first one.")
            elif len(password) < MIN_PASSWORD_LENGTH:
                print(f"[Auth] ADMIN_PASSWORD is shorter than {MIN_PASSWORD_LENGTH} characters. No account was made.")
            else:
                await conn.execute(
                    "INSERT INTO users (email, password_hash, role) VALUES (?, ?, 'admin')",
                    (email, hash_password(password)),
                )
                print(f"[Auth] First admin account made for {email}.")
        await conn.execute("DELETE FROM sessions WHERE expires_at < ?", (_now().isoformat(),))
        await conn.commit()
    finally:
        await conn.close()


async def user_for_token(token: Optional[str]) -> Optional[Dict[str, Any]]:
    if not token:
        return None
    conn = await get_db_connection()
    try:
        cur = await conn.execute(
            "SELECT u.id, u.email, u.role FROM sessions s JOIN users u ON u.id = s.user_id "
            "WHERE s.token_hash = ? AND s.expires_at > ?",
            (_token_hash(token), _now().isoformat()),
        )
        row = await cur.fetchone()
        return dict(row) if row else None
    finally:
        await conn.close()


# ---------- the gate ----------

def _is_https(request: Request) -> bool:
    return request.headers.get("x-forwarded-proto", request.url.scheme).split(",")[0].strip() == "https"


def _cross_site(request: Request) -> bool:
    """A browser names the page a write came from. One from another site is refused."""
    origin = request.headers.get("origin")
    if not origin:
        return False
    return urlparse(origin).netloc.lower() != (request.headers.get("host") or "").lower()


async def auth_gate(request: Request, call_next):
    path = request.url.path
    writes = request.method not in ("GET", "HEAD", "OPTIONS")
    if writes and path not in NO_ORIGIN_CHECK and _cross_site(request):
        return JSONResponse({"detail": "Cross-site request refused"}, status_code=403)
    if path in OPEN_PATHS:
        return await call_next(request)
    user = await user_for_token(request.cookies.get(COOKIE))
    if not user:
        if writes or path.startswith("/api/") or path == "/mcp":
            return JSONResponse({"detail": "Sign in first"}, status_code=401)
        return RedirectResponse("/login", status_code=303)
    request.state.user = user
    return await call_next(request)


def current_user(request: Request) -> Dict[str, Any]:
    return request.state.user


def require_admin(request: Request) -> Dict[str, Any]:
    user = current_user(request)
    if user["role"] != "admin":
        raise HTTPException(status_code=403, detail="Only an admin can do this")
    return user


# ---------- sign-in limit ----------

def _too_many(key: str) -> bool:
    cutoff = time.monotonic() - FAILURE_WINDOW_SECONDS
    recent = [t for t in _failures.get(key, []) if t > cutoff]
    if recent:
        _failures[key] = recent
    else:
        _failures.pop(key, None)
    return len(recent) >= MAX_FAILURES


def _record_failure(key: str) -> None:
    _failures.setdefault(key, []).append(time.monotonic())


# ---------- routes ----------

class LoginRequest(BaseModel):
    email: str
    password: str


class PasswordChange(BaseModel):
    current_password: str
    new_password: str


class UserCreate(BaseModel):
    email: str
    password: str
    role: str = "member"


@router.post("/api/auth/login")
async def login(req: LoginRequest, request: Request, response: Response):
    email = req.email.strip().lower()
    client = request.client.host if request.client else "unknown"
    keys = (f"ip:{client}", f"email:{email}")
    if any(_too_many(k) for k in keys):
        raise HTTPException(status_code=429, detail="Too many failed sign-ins. Wait 15 minutes.")

    conn = await get_db_connection()
    try:
        cur = await conn.execute("SELECT id, email, role, password_hash FROM users WHERE email = ?", (email,))
        row = await cur.fetchone()
        if not verify_password(req.password, row["password_hash"] if row else _DUMMY_HASH) or not row:
            for k in keys:
                _record_failure(k)
            raise HTTPException(status_code=401, detail="Wrong email or password")
        token = secrets.token_urlsafe(32)
        expires = _now() + timedelta(days=settings.session_days)
        await conn.execute(
            "INSERT INTO sessions (token_hash, user_id, expires_at) VALUES (?, ?, ?)",
            (_token_hash(token), row["id"], expires.isoformat()),
        )
        await conn.execute("DELETE FROM sessions WHERE expires_at < ?", (_now().isoformat(),))
        await conn.commit()
    finally:
        await conn.close()
    _failures.pop(f"email:{email}", None)
    response.set_cookie(
        COOKIE, token, max_age=settings.session_days * 86400, httponly=True,
        samesite="lax", secure=_is_https(request), path="/",
    )
    return {"ok": True, "email": row["email"], "role": row["role"]}


@router.post("/api/auth/logout")
async def logout(request: Request, response: Response):
    conn = await get_db_connection()
    try:
        await conn.execute("DELETE FROM sessions WHERE token_hash = ?", (_token_hash(request.cookies.get(COOKIE, "")),))
        await conn.commit()
    finally:
        await conn.close()
    response.delete_cookie(COOKIE, path="/")
    return {"ok": True}


@router.get("/api/auth/me")
async def me(request: Request):
    return current_user(request)


@router.post("/api/auth/password")
async def change_password(req: PasswordChange, request: Request):
    user = current_user(request)
    if len(req.new_password) < MIN_PASSWORD_LENGTH:
        raise HTTPException(status_code=400, detail=f"A password needs at least {MIN_PASSWORD_LENGTH} characters")
    conn = await get_db_connection()
    try:
        cur = await conn.execute("SELECT password_hash FROM users WHERE id = ?", (user["id"],))
        row = await cur.fetchone()
        if not row or not verify_password(req.current_password, row["password_hash"]):
            raise HTTPException(status_code=401, detail="The current password is wrong")
        await conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (hash_password(req.new_password), user["id"]))
        # Every other device is signed out. This one keeps its session.
        await conn.execute(
            "DELETE FROM sessions WHERE user_id = ? AND token_hash != ?",
            (user["id"], _token_hash(request.cookies.get(COOKIE, ""))),
        )
        await conn.commit()
    finally:
        await conn.close()
    return {"ok": True}


@router.get("/api/users")
async def list_users(request: Request):
    require_admin(request)
    conn = await get_db_connection()
    try:
        cur = await conn.execute("SELECT id, email, role, created_at FROM users ORDER BY id")
        return [dict(r) for r in await cur.fetchall()]
    finally:
        await conn.close()


@router.post("/api/users")
async def create_user(req: UserCreate, request: Request):
    require_admin(request)
    email = req.email.strip().lower()
    if "@" not in email:
        raise HTTPException(status_code=400, detail="That is not an email address")
    if req.role not in ROLES:
        raise HTTPException(status_code=400, detail=f"A role is one of: {', '.join(ROLES)}")
    if len(req.password) < MIN_PASSWORD_LENGTH:
        raise HTTPException(status_code=400, detail=f"A password needs at least {MIN_PASSWORD_LENGTH} characters")
    conn = await get_db_connection()
    try:
        cur = await conn.execute("SELECT 1 FROM users WHERE email = ?", (email,))
        if await cur.fetchone():
            raise HTTPException(status_code=409, detail="An account with that email exists")
        cur = await conn.execute(
            "INSERT INTO users (email, password_hash, role) VALUES (?, ?, ?)",
            (email, hash_password(req.password), req.role),
        )
        await conn.commit()
        return {"id": cur.lastrowid, "email": email, "role": req.role}
    finally:
        await conn.close()


@router.delete("/api/users/{user_id}")
async def delete_user(user_id: int, request: Request):
    admin = require_admin(request)
    if user_id == admin["id"]:
        raise HTTPException(status_code=400, detail="You cannot delete your own account")
    conn = await get_db_connection()
    try:
        cur = await conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
        await conn.commit()
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="No such account")
    finally:
        await conn.close()
    return {"ok": True}

"""Company accounts: people sign in, and every company sees only its own data.

  company   an `orgs` row; portfolios, uploads, feedback, runs and alerts carry org_id
  isolation backend/database.py filters every read and write by `current_org`, which
            main.py sets once per request, so an endpoint cannot forget to check
  demo      people who use only the shared access code stay in the demo workspace
            (org_id NULL), which never includes a company's data
Passwords are hashed with scrypt. Session tokens and invite codes are stored only
as SHA-256 hashes. Locked out with no other admin: `python -m backend.accounts reset EMAIL`.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import sys
import time

from fastapi import APIRouter, Header, HTTPException, Request

from backend import database as db

SESSION_DAYS, INVITE_DAYS, RESET_HOURS = 14, 7, 24
MAX_FAILS, FAIL_WINDOW_S = 8, 900
MIN_PASSWORD = 10
PUBLIC = {"/api/health", "/api/account/login", "/api/account/signup", "/api/account/reset"}
_N, _R, _P = 2 ** 14, 8, 1
router = APIRouter(prefix="/api/account")


def _conn():
    c = sqlite3.connect(str(db.DB_PATH)); c.row_factory = sqlite3.Row
    return c


def init(conn):
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS orgs (id TEXT PRIMARY KEY, name TEXT NOT NULL, created REAL);
        CREATE TABLE IF NOT EXISTS users (id TEXT PRIMARY KEY, org_id TEXT NOT NULL, email TEXT NOT NULL UNIQUE, name TEXT,
            pw_hash TEXT NOT NULL, role TEXT NOT NULL, email_alerts INTEGER DEFAULT 1, created REAL);
        CREATE TABLE IF NOT EXISTS sessions (token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL, expires REAL);
        CREATE TABLE IF NOT EXISTS account_codes (code_hash TEXT PRIMARY KEY, kind TEXT, org_id TEXT, user_id TEXT, role TEXT, expires REAL);
        CREATE TABLE IF NOT EXISTS auth_failures (key TEXT, at REAL);
    """)


# ── passwords, codes, limits ─────────────────────────────────────────────────

def hash_password(pw: str) -> str:
    salt = secrets.token_bytes(16)
    return f"scrypt${_N}${_R}${_P}${salt.hex()}${hashlib.scrypt(pw.encode(), salt=salt, n=_N, r=_R, p=_P).hex()}"


def check_password(pw: str, stored: str) -> bool:
    _, n, r, p, salt, h = stored.split("$")
    return hmac.compare_digest(hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p)).hex(), h)


_DUMMY = hash_password(secrets.token_hex(8))      # unknown emails take as long as known ones


def _sha(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


# Failed sign-ins are limited per email. Invite and reset codes are 144 random bits, so
# guessing is hopeless, and a site-wide limit there would let a stranger lock everyone out.
def _blocked(c, key):
    c.execute("DELETE FROM auth_failures WHERE at < ?", (time.time() - FAIL_WINDOW_S,))
    if c.execute("SELECT COUNT(*) FROM auth_failures WHERE key = ?", (key,)).fetchone()[0] >= MAX_FAILS:
        c.commit()
        raise HTTPException(429, "Too many attempts. Wait 15 minutes and try again.")


def _failed(c, key):
    c.execute("INSERT INTO auth_failures VALUES (?, ?)", (key, time.time())); c.commit()


def _text(body, k, most=200):
    v = body.get(k)
    return v.strip()[:most] if isinstance(v, str) else ""


def _email(body):
    e = _text(body, "email", 254).lower()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", e):
        raise HTTPException(400, "Enter a valid email address.")
    return e


def _new_password(body):
    p = body.get("password")
    if not isinstance(p, str) or not MIN_PASSWORD <= len(p) <= 128:
        raise HTTPException(400, f"Use a password of {MIN_PASSWORD} to 128 characters.")
    return p


def access_code_ok(given) -> bool:
    want = os.getenv("DEMO_PASSWORD")
    return not want or (isinstance(given, str) and hmac.compare_digest(given.encode(), want.encode()))


# ── sessions ─────────────────────────────────────────────────────────────────

def _start_session(c, user_id) -> str:
    t = secrets.token_urlsafe(32)
    c.execute("DELETE FROM sessions WHERE expires < ?", (time.time(),))
    c.execute("INSERT INTO sessions VALUES (?, ?, ?)", (_sha(t), user_id, time.time() + SESSION_DAYS * 86400)); c.commit()
    return t


def user_for_token(token: str) -> dict | None:
    c = _conn()
    try:
        r = c.execute("""SELECT u.id, u.org_id, u.email, u.name, u.role, u.email_alerts, o.name AS company FROM sessions s
                         JOIN users u ON u.id = s.user_id JOIN orgs o ON o.id = u.org_id
                         WHERE s.token_hash = ? AND s.expires > ?""", (_sha(token), time.time())).fetchone()
        return dict(r) if r else None
    finally:
        c.close()


async def authorize(request: Request, x_demo_password: str = Header(default=None), authorization: str = Header(default=None)):
    """Runs before every endpoint: who is this, and which company's data may they see.

    Async on purpose: a context variable set in a sync dependency is lost, because
    those run in a worker thread with a copied context."""
    db.current_org.set(None); request.state.user = None
    path = request.url.path
    if path in PUBLIC:
        return
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() == "bearer" and token:
        u = user_for_token(token.strip())
        if u is None:
            raise HTTPException(401, "Your session has ended. Sign in again.")
        request.state.user = u; db.current_org.set(u["org_id"])
        return
    if not access_code_ok(x_demo_password):
        raise HTTPException(401, "Access code required.")


def signed_in(request: Request, admin=False) -> dict:
    u = request.state.user
    if u is None:
        raise HTTPException(403, "Sign in with a company account to do this.")
    if admin and u["role"] != "admin":
        raise HTTPException(403, "Only an admin of your company can do this.")
    return u


# ── endpoints ────────────────────────────────────────────────────────────────

@router.get("")
def me(request: Request):
    u = request.state.user
    if u is None:
        return {"signed_in": False, "access_code_required": bool(os.getenv("DEMO_PASSWORD"))}
    c = _conn()
    try:
        m = c.execute("SELECT id, email, name, role FROM users WHERE org_id = ? ORDER BY created", (u["org_id"],)).fetchall()
    finally:
        c.close()
    return {"signed_in": True, "user": {k: u[k] for k in ("id", "email", "name", "role")}, "company": u["company"], "members": [dict(x) for x in m]}


@router.post("/signup")
def signup(body: dict, x_demo_password: str = Header(default=None)):
    """Join a company with an invite code, or start a new one (needs the site's access code when one is set)."""
    email, pw, name = _email(body), _new_password(body), _text(body, "name", 80)
    invite, company = _text(body, "invite"), _text(body, "company", 80)
    c = _conn()
    try:
        if invite:
            r = c.execute("SELECT * FROM account_codes WHERE code_hash = ? AND kind = 'invite' AND expires > ?", (_sha(invite), time.time())).fetchone()
            if r is None:
                raise HTTPException(400, "That invite code is not valid or has expired. Ask your admin for a new one.")
            org, role = r["org_id"], r["role"]
        else:
            if not company:
                raise HTTPException(400, "Enter your company name, or an invite code.")
            if not access_code_ok(body.get("access_code") or x_demo_password):
                raise HTTPException(403, "The access code is needed to create a new company.")
            org, role = secrets.token_hex(8), "admin"
        uid, hashed = secrets.token_hex(8), hash_password(pw)
        try:
            if invite:                     # single use: whoever deletes it gets the seat
                if c.execute("DELETE FROM account_codes WHERE code_hash = ?", (_sha(invite),)).rowcount != 1:
                    raise HTTPException(400, "That invite code was already used.")
            else:
                c.execute("INSERT INTO orgs VALUES (?, ?, ?)", (org, company, time.time()))
            c.execute("INSERT INTO users (id, org_id, email, name, pw_hash, role, created) VALUES (?, ?, ?, ?, ?, ?, ?)",
                      (uid, org, email, name, hashed, role, time.time()))
        except sqlite3.IntegrityError:
            c.rollback()
            raise HTTPException(409, "An account with that email already exists. Sign in instead.")
        return {"token": _start_session(c, uid)}
    finally:
        c.close()


@router.post("/login")
def login(body: dict):
    email = _email(body); pw = body.get("password") if isinstance(body.get("password"), str) else ""
    c = _conn()
    try:
        _blocked(c, email)
        u = c.execute("SELECT id, pw_hash FROM users WHERE email = ?", (email,)).fetchone()
        ok = check_password(pw[:128], u["pw_hash"] if u else _DUMMY)
        if not (u and ok):
            _failed(c, email); raise HTTPException(401, "Wrong email or password.")
        c.execute("DELETE FROM auth_failures WHERE key = ?", (email,))
        return {"token": _start_session(c, u["id"])}
    finally:
        c.close()


@router.post("/logout")
def logout(request: Request, authorization: str = Header(default="")):
    signed_in(request); c = _conn()
    c.execute("DELETE FROM sessions WHERE token_hash = ?", (_sha(authorization.partition(" ")[2].strip()),)); c.commit(); c.close()
    return {"ok": True}


def _set_password(c, uid, pw):
    c.execute("UPDATE users SET pw_hash = ? WHERE id = ?", (hash_password(pw), uid))
    c.execute("DELETE FROM sessions WHERE user_id = ?", (uid,))      # every other device is signed out


@router.post("/password")
def change_password(request: Request, body: dict):
    u = signed_in(request); new = _new_password({"password": body.get("new_password")}); c = _conn()
    try:
        _blocked(c, u["email"])
        if not check_password(str(body.get("password") or "")[:128], c.execute("SELECT pw_hash FROM users WHERE id = ?", (u["id"],)).fetchone()[0]):
            _failed(c, u["email"]); raise HTTPException(403, "Your current password is not right.")
        _set_password(c, u["id"], new)
        return {"token": _start_session(c, u["id"])}
    finally:
        c.close()


def _code(c, kind, seconds, org=None, user=None, role=None) -> str:
    code = secrets.token_urlsafe(18)
    c.execute("DELETE FROM account_codes WHERE expires < ?", (time.time(),))
    c.execute("INSERT INTO account_codes VALUES (?, ?, ?, ?, ?, ?)", (_sha(code), kind, org, user, role, time.time() + seconds)); c.commit()
    return code


@router.post("/invites")
def invite(request: Request, body: dict):
    u = signed_in(request, admin=True); role = "admin" if body.get("role") == "admin" else "member"; c = _conn()
    try:
        return {"code": _code(c, "invite", INVITE_DAYS * 86400, org=u["org_id"], role=role), "role": role, "expires_in_days": INVITE_DAYS}
    finally:
        c.close()


def _member(c, u, member_id):
    m = c.execute("SELECT * FROM users WHERE id = ? AND org_id = ?", (member_id, u["org_id"])).fetchone()
    if m is None:
        raise HTTPException(404, "No such person in your company.")
    return m


@router.delete("/members/{member_id}")
def remove_member(request: Request, member_id: str):
    u = signed_in(request, admin=True); c = _conn()
    try:
        if _member(c, u, member_id)["id"] == u["id"]:
            raise HTTPException(400, "You cannot remove yourself.")
        c.execute("DELETE FROM sessions WHERE user_id = ?", (member_id,)); c.execute("DELETE FROM account_codes WHERE user_id = ?", (member_id,))
        c.execute("DELETE FROM users WHERE id = ?", (member_id,)); c.commit()
        return {"ok": True}
    finally:
        c.close()


@router.post("/members/{member_id}/reset-code")
def reset_code(request: Request, member_id: str):
    """A one-time code the admin passes on to a colleague who forgot their password."""
    u = signed_in(request, admin=True); c = _conn()
    try:
        _member(c, u, member_id)
        return {"code": _code(c, "reset", RESET_HOURS * 3600, user=member_id), "expires_in_hours": RESET_HOURS}
    finally:
        c.close()


@router.post("/reset")
def reset(body: dict):
    new, code = _new_password(body), _text(body, "code"); c = _conn()
    try:
        r = c.execute("SELECT user_id FROM account_codes WHERE code_hash = ? AND kind = 'reset' AND expires > ?", (_sha(code), time.time())).fetchone()
        if r is None or c.execute("DELETE FROM account_codes WHERE code_hash = ?", (_sha(code),)).rowcount != 1:
            c.rollback(); raise HTTPException(400, "That reset code is not valid or has expired.")
        _set_password(c, r["user_id"], new)
        return {"token": _start_session(c, r["user_id"])}
    finally:
        c.close()


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] != "reset":
        sys.exit("usage: python -m backend.accounts reset EMAIL")
    db.init_db(); _c = _conn(); _u = _c.execute("SELECT id FROM users WHERE email = ?", (sys.argv[2].lower(),)).fetchone()
    print(f"Reset code (valid {RESET_HOURS} hours):", _code(_c, "reset", RESET_HOURS * 3600, user=_u["id"])) if _u else sys.exit("No account with that email.")

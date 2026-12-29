"""Storm alerts: tell a company when a storm threatens its book, and when it gets worse.

Every ALERT_CHECK_MINUTES (default 30, 0 = off) active Atlantic storms are checked
against each company's recent portfolios. One alert when properties first enter the
Hurricane Center's cone, then one each time expected claims reach a new doubling
(1, 2, 4, 8 ...). A database key makes repeats impossible, across restarts too.
Alerts show in the app and can go to a chat webhook and by email. Messages leaving
the server carry counts only: no addresses, names or policy numbers.
"""
from __future__ import annotations

import math
import os
import smtplib
import sqlite3
import threading
import time
from email.message import EmailMessage
from urllib.parse import urlparse

import requests
from fastapi import APIRouter, HTTPException, Request

from backend import database as db
from backend.accounts import signed_in

RECENT_PORTFOLIOS = 10
# Only these hosts may receive a webhook. An open URL field would let a user make
# this server call addresses inside the hosting network.
WEBHOOK_HOSTS = ("hooks.slack.com", "discord.com", "hooks.zapier.com", ".webhook.office.com", ".logic.azure.com")
router = APIRouter(prefix="/api/alerts")
_running = threading.Lock()


def init(conn):
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS alerts (id INTEGER PRIMARY KEY AUTOINCREMENT, org_key TEXT NOT NULL, portfolio_id TEXT, storm_id TEXT, storm TEXT,
            kind TEXT, level INTEGER, title TEXT, detail TEXT, created REAL, seen INTEGER DEFAULT 0, UNIQUE (org_key, portfolio_id, storm_id, kind, level));
        CREATE TABLE IF NOT EXISTS alert_settings (org_key TEXT PRIMARY KEY, webhook TEXT, min_claims REAL DEFAULT 1);
    """)


def _key():
    return db.current_org.get() or ""          # "" = the shared demo workspace


def _conn():
    c = sqlite3.connect(str(db.DB_PATH)); c.row_factory = sqlite3.Row
    return c


def settings(key=None) -> dict:
    c = _conn(); r = c.execute("SELECT webhook, min_claims FROM alert_settings WHERE org_key = ?", (_key() if key is None else key,)).fetchone(); c.close()
    return dict(r) if r else {"webhook": None, "min_claims": 1.0}


def webhook_allowed(url: str) -> bool:
    try:
        u = urlparse(url); host, port = (u.hostname or "").lower(), u.port
    except ValueError:
        return False
    return (u.scheme == "https" and port in (None, 443) and not u.username and not u.password
            and any(host == h or (h[0] == "." and host.endswith(h)) for h in WEBHOOK_HOSTS))


def email_ready() -> bool:
    return bool(os.getenv("SMTP_HOST") and os.getenv("ALERT_FROM"))


def deliver(key: str, title: str, detail: str) -> dict:
    """Send to the company's webhook and email. Failures are reported, never raised."""
    out, s = {}, settings(key); text = f"{title}\n{detail}"
    if s["webhook"] and webhook_allowed(s["webhook"]):
        try:
            field = "content" if urlparse(s["webhook"]).hostname == "discord.com" else "text"
            r = requests.post(s["webhook"], json={field: text}, timeout=10, allow_redirects=False)
            out["webhook"] = "sent" if r.status_code < 300 else f"refused ({r.status_code})"
        except requests.RequestException as e:
            out["webhook"] = f"failed ({type(e).__name__})"
    if key and email_ready():
        c = _conn(); to = [r[0] for r in c.execute("SELECT email FROM users WHERE org_id = ? AND email_alerts = 1", (key,))]; c.close()
        try:
            with smtplib.SMTP(os.environ["SMTP_HOST"], int(os.getenv("SMTP_PORT", "587")), timeout=15) as m:
                m.starttls()
                if os.getenv("SMTP_USER"):
                    m.login(os.environ["SMTP_USER"], os.getenv("SMTP_PASSWORD", ""))
                for a in to:
                    e = EmailMessage(); e["Subject"], e["From"], e["To"] = title.replace("\n", " "), os.environ["ALERT_FROM"], a
                    e.set_content(detail); m.send_message(e)
            out["email"] = f"sent to {len(to)}"
        except (OSError, smtplib.SMTPException) as e:
            out["email"] = f"failed ({type(e).__name__})"
    return out


def raise_alert(portfolio_id, storm_id, storm, kind, level, title, detail) -> bool:
    c = _conn()
    n = c.execute("INSERT OR IGNORE INTO alerts (org_key, portfolio_id, storm_id, storm, kind, level, title, detail, created) VALUES (?,?,?,?,?,?,?,?,?)",
                  (_key(), portfolio_id, storm_id, storm, kind, level, title, detail, time.time())).rowcount
    c.commit(); c.close()
    if n:
        deliver(_key(), title, detail)
    return bool(n)


def check_company(storms, forecast_for) -> int:
    """Compare active storms with the current company's recent portfolios."""
    from backend.event_watch import exposure_in_rings
    from backend.free_data_api import book_forecast
    new, floor = 0, settings()["min_claims"] or 1.0
    for pf in db.list_portfolios()[:RECENT_PORTFOLIOS]:
        props, pid = db.get_portfolio(pf["id"]) or [], pf["id"]
        for s in storms:
            sid, name = s["id"].upper(), f"{s['classification']} {s['name']}"
            if s.get("cone"):
                e = exposure_in_rings(props, s["cone"])
                if e["n_in_cone"]:
                    new += raise_alert(pid, sid, name, "cone", 0, f"{name}: {e['n_in_cone']:,} of your properties are in the forecast cone",
                                       f"Portfolio {pid}: {e['n_in_cone']:,} of {e['n_total']:,} properties, ${e['tiv_in_cone']:,} insured. "
                                       "Rain, surge and wind reach well beyond the cone.")
            f = forecast_for(sid)
            b = book_forecast(props, f) if f else None
            if b and b["expected_claims"] >= floor:
                lvl = int(math.floor(math.log2(b["expected_claims"] / floor)))
                c = _conn(); top = c.execute("SELECT MAX(level) FROM alerts WHERE org_key=? AND portfolio_id=? AND storm_id=? AND kind='claims'", (_key(), pid, sid)).fetchone()[0]; c.close()
                if top is None or lvl > top:
                    new += raise_alert(pid, sid, name, "claims", lvl, f"{name}: about {b['expected_claims']:,.0f} claims expected in your portfolio",
                                       f"Portfolio {pid}: range {b['low']:,.0f} to {b['high']:,.0f} claims, {b['in_affected_counties']:,} of {b['properties']:,} "
                                       "properties in affected counties. Forecasts made before landfall are uncertain, so plan for the range.")
    return new


def check_all(only=None) -> dict:
    """One pass over every company (or one). Skips if a pass is already running."""
    from backend.event_watch import active_storms
    from backend.free_data_api import _live_forecast
    if not _running.acquire(blocking=False):
        return {"ran": False, "reason": "A check is already running."}
    try:
        storms = [s for s in active_storms(with_cones=True) if str(s.get("id", "")).lower().startswith("al")]
        if not storms:
            return {"ran": True, "storms": 0, "new_alerts": 0}

        def forecast_for(sid):
            try:
                f = _live_forecast(sid)
                return f if f.get("available") else None
            except HTTPException:
                return None                     # the cone alert still works without a forecast
        c = _conn(); keys = [only] if only is not None else ["", *(r[0] for r in c.execute("SELECT id FROM orgs"))]; c.close(); new = 0
        for k in keys:
            t = db.current_org.set(k or None)
            try:
                new += check_company(storms, forecast_for)
            except Exception as e:  # noqa: BLE001 - one company's data must not stop the others' alerts
                print(f"  [alerts] check failed for one company: {type(e).__name__}: {e}")
            finally:
                db.current_org.reset(t)
        return {"ran": True, "storms": len(storms), "new_alerts": new}
    finally:
        _running.release()


def start():
    minutes = float(os.getenv("ALERT_CHECK_MINUTES", "30") or 0)
    if minutes <= 0:
        return

    def loop():
        while True:
            time.sleep(60 * minutes)
            try:
                check_all()
            except Exception as e:  # noqa: BLE001 - keep watching after a bad pass
                print(f"  [alerts] pass failed: {type(e).__name__}: {e}")
    threading.Thread(target=loop, daemon=True, name="alerts").start()


# ── endpoints ────────────────────────────────────────────────────────────────

@router.get("")
def list_alerts():
    c = _conn(); r = [dict(x) for x in c.execute("SELECT id, portfolio_id, storm_id, storm, kind, title, detail, created, seen FROM alerts WHERE org_key = ? ORDER BY id DESC LIMIT 50", (_key(),))]; c.close()
    return {"alerts": r, "unseen": sum(not x["seen"] for x in r), "every_minutes": float(os.getenv("ALERT_CHECK_MINUTES", "30") or 0)}


@router.post("/seen")
def mark_seen():
    c = _conn(); c.execute("UPDATE alerts SET seen = 1 WHERE org_key = ?", (_key(),)); c.commit(); c.close()
    return {"ok": True}


@router.post("/check")
def check_now():
    try:
        return check_all(only=_key())
    except (requests.RequestException, ValueError):
        raise HTTPException(502, "The Hurricane Center is not reachable right now.")


def _host(url):
    return urlparse(url).hostname if url else None


@router.get("/settings")
def get_settings(request: Request):
    signed_in(request); s = settings()
    # the full URL is a secret: anyone holding it can post to the channel
    return {"webhook_host": _host(s["webhook"]), "min_claims": s["min_claims"], "email_available": email_ready(), "email_alerts": bool(request.state.user["email_alerts"])}


@router.put("/settings")
def put_settings(request: Request, body: dict):
    u = signed_in(request); s = settings(); c = _conn()
    try:
        if "email_alerts" in body:
            c.execute("UPDATE users SET email_alerts = ? WHERE id = ?", (int(bool(body["email_alerts"])), u["id"])); u["email_alerts"] = int(bool(body["email_alerts"]))
        if "webhook" in body or "min_claims" in body:
            signed_in(request, admin=True)
            hook = body.get("webhook", s["webhook"]) or None
            if hook is not None and not (isinstance(hook, str) and len(hook) < 1000 and webhook_allowed(hook)):
                raise HTTPException(400, "Use an https webhook link from Slack, Microsoft Teams, Discord or Zapier.")
            try:
                least = float(body.get("min_claims", s["min_claims"]))
            except (TypeError, ValueError):
                least = float("nan")
            if not 1 <= least <= 1e6:
                raise HTTPException(400, "The smallest number of claims must be 1 or more.")
            c.execute("INSERT OR REPLACE INTO alert_settings VALUES (?, ?, ?)", (_key(), hook, least))
        c.commit()
    finally:
        c.close()
    return get_settings(request)


@router.post("/test")
def send_test(request: Request):
    signed_in(request, admin=True)
    return {"result": deliver(_key(), "Altis test alert", "Storm alerts from Altis will arrive here.")}

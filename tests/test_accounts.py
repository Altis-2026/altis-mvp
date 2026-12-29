"""Company accounts: isolation, sessions, invites, lockout; storm alerts."""
import sqlite3
import time

import pytest
from fastapi.testclient import TestClient

from backend import accounts, alerts, database as db, main

PW = "correct horse battery"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "t.db"); monkeypatch.delenv("DEMO_PASSWORD", raising=False)
    with TestClient(main.app) as c:
        yield c


def join(c, email, company=None, invite=None, **extra):
    r = c.post("/api/account/signup", json={"email": email, "password": PW, "company": company, "invite": invite, **extra})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def org_of(c, h):
    return accounts.user_for_token(h["Authorization"].split()[1])["org_id"]


def book(org, pid, lat=27.95, lon=-82.46, n=40):
    t = db.current_org.set(org)
    db.save_portfolio(pid, [{"property_id": f"PORT-{pid}-{i:04d}", "address": f"{i} Secret St", "latitude": lat, "longitude": lon, "coverage_amount": 100000} for i in range(n)],
                      {"lat": lat, "lon": lon}, n)
    db.save_analysis_results(pid, "live", [{"property_id": f"PORT-{pid}-0000", "impact_class": "Dispatch", "max_depth_ft": 3.0, "pct_flooded": 50, "confidence_score": 80, "adjuster_note": "", "severity_mid_usd": 5000}])
    db.save_analysis_meta(pid, "live", {"exposure": {}}); db.current_org.reset(t)


def test_no_portfolio_route_shows_another_companys_book(client):
    a, b = join(client, "a@alpha.test", "Alpha"), join(client, "b@beta.test", "Beta")
    book(org_of(client, a), "AAAA1111")
    assert client.get("/api/portfolio/AAAA1111", headers=a).status_code == 200
    fill = {"portfolio_id": "AAAA1111", "upload_id": "AAAA1111", "event_id": "live", "kind": "replay", "storm_id": "AL092022"}
    schema = client.get("/openapi.json").json()["paths"]
    tried = 0
    for path, ops in schema.items():
        if "{portfolio_id}" not in path and "{upload_id}" not in path:
            continue
        for method in ops:
            for who in (b, {}):                    # another company, and the demo workspace
                r = client.request(method, path.format(**fill), headers=who, json={"settled": [{"property_id": "PORT-AAAA1111-0000", "paid_amount": 1}], "event_date": "2022-09-28", "mapping": {"address": "a"}} if method != "get" else None)
                assert "Secret St" not in r.text and "5000" not in r.text, (method, path)
                assert r.status_code in (400, 404) or r.json() in ({}, {"available": False}), (method, path, r.status_code, r.text[:200])
                tried += 1
    assert tried >= 20
    for who in (b, {}):
        assert client.get("/api/portfolios", headers=who).json()["portfolios"] == []
        assert client.get("/api/sar-thumbnails/PORT-AAAA1111-0000", headers=who).status_code == 404
    assert len(client.get("/api/portfolios", headers=a).json()["portfolios"]) == 1


def test_writes_to_another_companys_portfolio_are_refused(client):
    a = join(client, "a@alpha.test", "Alpha"); book(org_of(client, a), "AAAA1111")
    for f in (lambda: db.save_analysis_meta("AAAA1111", "live", {}), lambda: db.save_analysis_results("AAAA1111", "live", []), lambda: db.save_portfolio("AAAA1111", [], {"lat": 0, "lon": 0}, 0)):
        with pytest.raises(PermissionError):
            f()


def test_uploads_feedback_runs_and_chat_stay_inside_the_company(client, monkeypatch):
    a, b = join(client, "a@alpha.test", "Alpha"), join(client, "b@beta.test", "Beta")
    up = client.post("/api/portfolio/upload", headers=a, files={"file": ("x.csv", b"policy_number,address\nP1,1 Secret St Tampa FL\n")}).json()["upload_id"]
    assert client.post(f"/api/portfolio/{up}/confirm", headers=b, json={"mapping": {"address": "address"}}).status_code == 404
    client.post("/api/property/P/feedback", headers=a, json={"event_id": "ian_2022", "note": "private note"})
    assert client.get("/api/events/ian_2022/feedback", headers=a).json()["summary"]["total"] == 1
    assert client.get("/api/events/ian_2022/feedback", headers=b).json()["summary"]["total"] == 0
    run = client.post("/api/runs", headers=a, json={"title": "Private run"}).json()["run"]["id"]
    db.save_run("Public storm", "monitor:nhc")
    assert [r["title"] for r in client.get("/api/runs", headers=b).json()["runs"]] == ["Public storm"]
    client.post(f"/api/runs/{run}/status", headers=b, json={"status": "failed"})
    assert next(r for r in client.get("/api/runs", headers=a).json()["runs"] if r["id"] == run)["status"] == "queued"
    book(org_of(client, a), "AAAA1111"); seen = {}
    from backend import chat
    monkeypatch.setattr(chat, "ask", lambda **k: seen.update(k) or "ok")
    client.post("/api/chat", headers=b, json={"message": "hi", "portfolio_id": "AAAA1111"}); assert seen["portfolio_summary"] is None
    client.post("/api/chat", headers=a, json={"message": "hi", "portfolio_id": "AAAA1111"}); assert seen["portfolio_summary"]


def test_gate_accepts_code_or_session_and_nothing_else(client, monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD", "letmein")
    assert client.get("/api/health").status_code == 200
    assert client.get("/api/auth-check").status_code == 401 and client.get("/api/auth-check", headers={"X-Demo-Password": "nö".encode("latin1")}).status_code == 401
    assert client.get("/api/auth-check", headers={"X-Demo-Password": "letmein"}).status_code == 200
    r = client.post("/api/account/signup", json={"email": "a@alpha.test", "password": PW, "company": "Alpha"}); assert r.status_code == 403
    a = join(client, "a@alpha.test", "Alpha", access_code="letmein")
    assert client.get("/api/auth-check", headers=a).status_code == 200
    bad = {"Authorization": "Bearer nope", "X-Demo-Password": "letmein"}
    assert client.get("/api/portfolios", headers=bad).status_code == 401       # a dead session never falls back to demo


def test_sessions_passwords_and_invites(client):
    a = join(client, "Boss@Alpha.test", "Alpha")
    assert client.post("/api/account/signup", json={"email": "boss@alpha.test", "password": PW, "company": "X"}).status_code == 409
    assert client.post("/api/account/signup", json={"email": "c@alpha.test", "password": "short", "company": "X"}).status_code == 400
    code = client.post("/api/account/invites", headers=a, json={}).json()["code"]
    m = join(client, "m@alpha.test", invite=code)
    assert client.post("/api/account/signup", json={"email": "z@alpha.test", "password": PW, "invite": code}).status_code == 400     # single use
    d = client.get("/api/account", headers=m).json(); assert d["company"] == "Alpha" and d["user"]["role"] == "member" and len(d["members"]) == 2
    assert client.post("/api/account/invites", headers=m, json={}).status_code == 403
    boss = next(x["id"] for x in d["members"] if x["role"] == "admin"); mid = d["user"]["id"]
    assert client.delete(f"/api/account/members/{boss}", headers=a).status_code == 400
    other = join(client, "o@beta.test", "Beta")
    assert client.delete(f"/api/account/members/{mid}", headers=other).status_code == 404 and client.post(f"/api/account/members/{mid}/reset-code", headers=other).status_code == 404
    rc = client.post(f"/api/account/members/{mid}/reset-code", headers=a).json()["code"]
    assert client.post("/api/account/reset", json={"code": rc, "password": "another good one"}).status_code == 200
    assert client.get("/api/account", headers=m).status_code == 401             # old session ended by the reset
    assert client.post("/api/account/reset", json={"code": rc, "password": "another good one"}).status_code == 400
    t = client.post("/api/account/login", json={"email": "M@alpha.test", "password": "another good one"}).json()["token"]; m = {"Authorization": f"Bearer {t}"}
    assert client.delete(f"/api/account/members/{mid}", headers=a).status_code == 200 and client.get("/api/account", headers=m).status_code == 401
    assert client.post("/api/account/logout", headers=a).status_code == 200 and client.get("/api/account", headers=a).status_code == 401


def test_secrets_are_not_stored_in_the_clear_and_sessions_expire(client):
    a = join(client, "a@alpha.test", "Alpha"); code = client.post("/api/account/invites", headers=a, json={}).json()["code"]
    raw = "\n".join(sqlite3.connect(str(db.DB_PATH)).iterdump())
    assert PW not in raw and code not in raw and a["Authorization"].split()[1] not in raw
    c = sqlite3.connect(str(db.DB_PATH)); c.execute("UPDATE sessions SET expires = ?", (time.time() - 1,)); c.commit()
    assert client.get("/api/account", headers=a).status_code == 401


def test_repeated_wrong_passwords_lock_the_account(client):
    join(client, "a@alpha.test", "Alpha")
    codes = [client.post("/api/account/login", json={"email": "a@alpha.test", "password": "wrong wrong"}).status_code for _ in range(9)]
    assert codes[:8] == [401] * 8 and codes[8] == 429
    assert client.post("/api/account/login", json={"email": "a@alpha.test", "password": PW}).status_code == 429
    assert client.post("/api/account/login", json={"email": "nobody@x.test", "password": "wrong wrong"}).json()["detail"] == "Wrong email or password."


# ── alerts ───────────────────────────────────────────────────────────────────

CONE = [[(-84, 26), (-80, 26), (-80, 30), (-84, 30), (-84, 26)]]


@pytest.fixture
def storm(monkeypatch):
    from backend import event_watch, free_data_api
    rate = {"v": 0.05}
    monkeypatch.setattr(event_watch, "active_storms", lambda with_cones=True: [{"id": "al092026", "name": "Test", "classification": "Hurricane", "cone": CONE}])
    monkeypatch.setattr(free_data_api, "_live_forecast", lambda s: {"available": True, "counties": [{"fips": "12057", "name": "Hillsborough, FL", "rate": rate["v"]}]})
    return rate


def test_alerts_go_only_to_the_company_at_risk_and_repeat_only_when_worse(client, storm):
    a, b = join(client, "a@alpha.test", "Alpha"), join(client, "b@beta.test", "Beta")
    book(org_of(client, a), "AAAA1111"); book(org_of(client, b), "BBBB2222", lat=41.9, lon=-87.6)
    assert alerts.check_all()["new_alerts"] == 2                                 # cone + claims (40 x 5% = 2)
    got = client.get("/api/alerts", headers=a).json(); assert got["unseen"] == 2 and {x["kind"] for x in got["alerts"]} == {"cone", "claims"}
    assert client.get("/api/alerts", headers=b).json()["alerts"] == [] and client.get("/api/alerts").json()["alerts"] == []
    assert alerts.check_all()["new_alerts"] == 0
    storm["v"] = 0.02; assert alerts.check_all()["new_alerts"] == 0             # better: quiet
    storm["v"] = 0.30; assert alerts.check_all()["new_alerts"] == 1             # much worse: one more
    client.post("/api/alerts/seen", headers=a); assert client.get("/api/alerts", headers=a).json()["unseen"] == 0


def test_webhook_only_goes_to_known_services_and_is_never_shown_back(client, monkeypatch):
    a = join(client, "a@alpha.test", "Alpha"); put = lambda u: client.put("/api/alerts/settings", headers=a, json={"webhook": u}).status_code  # noqa: E731
    for bad in ("http://hooks.slack.com/x", "https://169.254.169.254/latest", "https://localhost/x", "https://hooks.slack.com.evil.test/x", "https://hooks.slack.com@evil.test/x",
                "https://hooks.slack.com:8443/x", "https://evilwebhook.office.com.test/", 7):
        assert put(bad) == 400, bad
    assert put("https://hooks.slack.com/services/SECRET") == 200
    assert "SECRET" not in client.get("/api/alerts/settings", headers=a).text
    sent = []
    monkeypatch.setattr(alerts.requests, "post", lambda url, **k: sent.append((url, k)) or type("R", (), {"status_code": 200})())
    assert client.post("/api/alerts/test", headers=a).json()["result"] == {"webhook": "sent"} and sent[0][1]["allow_redirects"] is False
    assert client.get("/api/alerts/settings").status_code == 403
    m = join(client, "m@alpha.test", invite=client.post("/api/account/invites", headers=a, json={}).json()["code"])
    assert client.put("/api/alerts/settings", headers=m, json={"webhook": None}).status_code == 403
    assert client.put("/api/alerts/settings", headers=m, json={"email_alerts": False}).json()["email_alerts"] is False


def test_email_alerts_reach_members_who_want_them(client, monkeypatch, storm):
    monkeypatch.setenv("SMTP_HOST", "smtp.test"); monkeypatch.setenv("ALERT_FROM", "alerts@altis.test"); out = []

    class Smtp:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def starttls(self): pass
        def send_message(self, m): out.append((m["To"], m.get_content()))
    monkeypatch.setattr(alerts.smtplib, "SMTP", Smtp)
    a = join(client, "a@alpha.test", "Alpha"); join(client, "b@beta.test", "Beta"); book(org_of(client, a), "AAAA1111")
    alerts.check_all()
    assert {t for t, _ in out} == {"a@alpha.test"} and len(out) == 2 and not any("Secret St" in b for _, b in out)


def test_bad_codes_from_a_stranger_do_not_stop_others_joining(client):
    boss = join(client, "boss2@alpha.test", "Alpha")
    code = client.post("/api/account/invites", json={}, headers=boss).json()["code"]
    for i in range(12):
        assert client.post("/api/account/signup", json={"email": f"x{i}@evil.test", "password": PW, "invite": "nope"}).status_code == 400
        assert client.post("/api/account/reset", json={"code": "nope", "password": PW}).status_code == 400
    assert client.post("/api/account/signup", json={"email": "new@alpha.test", "password": PW, "invite": code}).status_code == 200

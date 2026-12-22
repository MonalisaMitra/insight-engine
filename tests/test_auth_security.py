"""Sign-in hardening: generated one-time setup codes, password rules, lockouts, hash upgrades, cross-site writes."""
import hashlib
import secrets

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update

from app import auth, store
from app.main import app
from tests.test_auth import PW, _code, _wipe


@pytest.fixture()
def c():
    _wipe()
    with TestClient(app) as client:
        yield client
    _wipe()


def _secure(c, email="owner@example.com"):
    r = c.post("/api/auth/setup", json={"code": _code(c, email, "Owner"), "email": email, "name": "Owner"})
    tok = r.json()["invite_url"].split("invite=")[1]
    assert c.post("/api/auth/accept", json={"token": tok, "password": PW}).status_code == 200


# ------------------------------------------------------------------ setup codes
def test_setup_code_is_generated_on_demand_and_works_once(c):
    info = c.get("/api/auth/setup").json()
    assert info["needed"] is True and info["email_codes"] is False      # no SMTP in tests: the code goes to the log
    code = _code(c, "a@example.com", "Ann")
    assert len(code) == 8 and code.isdigit()
    assert c.post("/api/auth/setup", json={"code": code, "email": "a@example.com"}).status_code == 200
    again = c.post("/api/auth/setup", json={"code": code, "email": "a@example.com"})
    assert again.status_code == 403 and "Generate a new one" in again.json()["detail"]


def test_setup_code_is_tied_to_its_email(c):
    code = _code(c, "a@example.com")
    assert c.post("/api/auth/setup", json={"code": code, "email": "intruder@example.com"}).status_code == 403
    assert c.post("/api/auth/setup", json={"code": code, "email": "a@example.com"}).status_code == 200


def test_wrong_tries_cancel_the_code(c):
    code = _code(c, "a@example.com")
    wrong = "00000000" if code != "00000000" else "11111111"
    for i in range(auth.SETUP_TRIES):
        r = c.post("/api/auth/setup", json={"code": wrong, "email": "a@example.com"})
        assert r.status_code == 403
    assert "cancelled" in r.json()["detail"]
    assert c.post("/api/auth/setup", json={"code": code, "email": "a@example.com"}).status_code == 403   # right code, too late


def test_guesses_are_limited_before_the_code_is_checked(c):
    for _ in range(10):
        c.post("/api/auth/setup", json={"code": "12345678", "email": f"x{secrets.token_hex(3)}@example.com"})
    code = _code(c, "a@example.com")
    r = c.post("/api/auth/setup", json={"code": code, "email": "a@example.com"})
    assert r.status_code == 429                                             # even the right code waits out the limit


def test_setup_code_expires(c):
    code = _code(c, "a@example.com")
    d = auth._codes()
    d["a@example.com"]["expires"] = auth.now() - 1
    auth._save_codes(d)
    assert c.post("/api/auth/setup", json={"code": code, "email": "a@example.com"}).status_code == 403


def test_one_new_code_per_minute_per_email(c):
    _code(c, "a@example.com")
    r = c.post("/api/auth/setup/code", json={"email": "a@example.com"})
    assert r.status_code == 429 and "Wait a minute" in r.json()["detail"]


def test_owner_emails_restrict_who_can_set_up(c, monkeypatch):
    monkeypatch.setenv("IE_ADMIN_EMAILS", "boss@example.com, @halsa.example")
    assert c.get("/api/auth/setup").json()["restricted"] is True
    assert c.post("/api/auth/setup/code", json={"email": "stranger@gmail.com"}).status_code == 403
    sent = {}
    monkeypatch.setenv("SMTP_HOST", "smtp.test")
    monkeypatch.setattr("app.main._send_mail", lambda to, subj, body: sent.update(to=to, body=body) or True)
    r = c.post("/api/auth/setup/code", json={"email": "ops@halsa.example", "name": "Ops"})
    assert r.json()["sent_to"] == "email" and sent["to"] == "ops@halsa.example"
    code = sent["body"].split("Your setup code is ")[1][:8]
    assert c.post("/api/auth/setup", json={"code": code, "email": "ops@halsa.example"}).status_code == 200


def test_setup_codes_are_not_exposed_in_settings(c):
    _code(c, "a@example.com")
    assert auth.SETUP_KEY not in auth.get_settings()


# ------------------------------------------------------------------ passwords and sign-in
@pytest.mark.parametrize("pw,why", [
    ("Short-pw-1", "12 characters"), ("alllowercase123", "upper- and lower-case"),
    ("Password1234", "too common"), ("Welcome2025!", "too common"), ("Aaaaaaaaaaa1", "different characters"),
])
def test_password_rules(pw, why):
    assert why in auth.password_problem(pw)


def test_password_may_not_contain_the_email_name():
    assert "e-mail name" in auth.password_problem("Margaret-2026-x", "margaret@example.com")
    assert auth.password_problem(PW, "margaret@example.com") is None


def test_account_locks_after_repeated_misses_from_anywhere(c):
    _secure(c)
    anon = TestClient(app)
    for i in range(20):
        auth.note_failure("login|owner@example.com")        # misses spread over many addresses
    r = anon.post("/api/auth/login", json={"email": "owner@example.com", "password": PW})
    assert r.status_code == 401 and "Too many attempts" in r.json()["detail"]


def test_unknown_email_and_wrong_password_look_the_same(c):
    _secure(c)
    anon = TestClient(app)
    a = anon.post("/api/auth/login", json={"email": "nobody@example.com", "password": PW})
    b = anon.post("/api/auth/login", json={"email": "owner@example.com", "password": "Wrong-pass-12345"})
    assert a.status_code == b.status_code == 401 and a.json()["detail"] == b.json()["detail"]


def test_old_password_hashes_still_work_and_are_upgraded(c):
    _secure(c)
    salt = secrets.token_bytes(16)
    old = f"scrypt${salt.hex()}${hashlib.scrypt(PW.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32).hex()}"
    with store.engine.begin() as cx:
        cx.execute(update(auth.users).values(password=old))
    assert TestClient(app).post("/api/auth/login", json={"email": "owner@example.com", "password": PW}).status_code == 200
    stored = auth.get_by_email("owner@example.com")["password"]
    assert stored.count("$") == 5 and not auth.needs_rehash(stored) and auth.check_password(PW, stored)


def test_password_change_is_rate_limited(c):
    _secure(c)
    for _ in range(5):
        assert c.post("/api/auth/password", json={"current": "Wrong-pass-12345", "new": "Another-pass-456"}).status_code == 400
    assert c.post("/api/auth/password", json={"current": PW, "new": "Another-pass-456"}).status_code == 429


# ------------------------------------------------------------------ requests
def test_writes_from_other_websites_are_blocked(c):
    r = c.post("/api/auth/setup/code", json={"email": "a@example.com"}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403 and "another website" in r.json()["detail"]
    ok = c.post("/api/auth/setup/code", json={"email": "a@example.com"}, headers={"Origin": "http://testserver"})
    assert ok.status_code == 200


def test_security_headers(c):
    h = c.get("/").headers
    assert h["X-Content-Type-Options"] == "nosniff" and h["Referrer-Policy"] == "same-origin"
    assert h["X-Frame-Options"] == "SAMEORIGIN"
    assert c.get("/api/auth/me").headers["Cache-Control"] == "no-store"
    assert "X-Frame-Options" not in c.get("/s/anything").headers           # shared insights can still be embedded

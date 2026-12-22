"""Accounts, roles, data access, sharing with people and the admin panel."""
import os
import tempfile
import time

os.environ.setdefault("IE_DATA_DIR", tempfile.mkdtemp(prefix="ie_test_"))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import delete  # noqa: E402

from app import auth, store  # noqa: E402
from app.main import app  # noqa: E402

PW = "Testing-pass-123"   # test-only password for this local test workspace


def _code(c, email, name=""):
    """Asks the app for a setup code, catching the code it generates (normally e-mailed or written to the log)."""
    got, orig = {}, auth.new_setup_code

    def grab(*a, **k):
        got["code"] = orig(*a, **k)
        return got["code"]
    auth.new_setup_code = grab
    try:
        r = c.post("/api/auth/setup/code", json={"email": email, "name": name})
    finally:
        auth.new_setup_code = orig
    assert r.status_code == 200, r.text
    return got["code"]


def _setup(c, email, name=""):
    return c.post("/api/auth/setup", json={"code": _code(c, email, name), "email": email, "name": name})


def _wipe():
    with store.engine.begin() as cx:
        for t in (auth.users, auth.sessions, auth.inbox, auth.audit, auth.settings):
            cx.execute(delete(t))
    auth.user_count(fresh=True)
    auth._FAILS.clear()


@pytest.fixture()
def ws():
    """A workspace with an admin, an editor and a viewer limited to no connections."""
    _wipe()
    with TestClient(app) as admin:
        for _ in range(60):
            cs = admin.get("/api/connections").json()["connections"]
            if cs and all(x["status"].get("state") == "ready" for x in cs):
                break
            time.sleep(0.25)
        demo = cs[0]["id"]
        r = _setup(admin, "Admin@Example.com", "Ada")
        assert r.status_code == 200, r.text
        tok = r.json()["invite_url"].split("invite=")[1]
        assert admin.post("/api/auth/accept", json={"token": tok, "password": PW}).status_code == 200
        people = {}
        for role in ("editor", "viewer"):
            inv = admin.post("/api/admin/users", json={"email": f"{role}@example.com", "name": role.title(), "role": role,
                                                       "data_access": "selected" if role == "viewer" else "all",
                                                       "connections": []}).json()
            c = TestClient(app)
            tok = inv["invite_url"].split("invite=")[1]
            assert c.get(f"/api/auth/invite/{tok}").json()["email"] == f"{role}@example.com"
            assert c.post("/api/auth/accept", json={"token": tok, "password": PW}).status_code == 200
            people[role] = (c, inv["user"]["id"])
        yield admin, people, demo
    _wipe()


def test_open_mode_until_first_admin():
    _wipe()
    with TestClient(app) as c:
        me = c.get("/api/auth/me").json()
        assert me["enabled"] is False and me["setup_needed"] is True and me["can"]["edit"] is True
        assert c.get("/api/library").status_code == 200
        bad = c.post("/api/auth/setup", json={"code": "nope", "email": "a@b.co"})
        assert bad.status_code == 403
    _wipe()


def test_setup_names_admin_who_sets_own_password():
    _wipe()
    with TestClient(app) as c:
        r = _setup(c, "first@example.com", "First")
        assert r.status_code == 200, r.text
        assert r.json()["user"]["status"] == "invited" and "ie_session" not in r.cookies
        old_tok = r.json()["invite_url"].split("invite=")[1]
        me = c.get("/api/auth/me").json()          # still open until the admin creates a password
        assert me["enabled"] is False and me["pending_admin"]["email"] == "first@example.com"
        assert c.post("/api/auth/login", json={"email": "first@example.com", "password": PW}).status_code == 401
        # running setup again (lost link) replaces the pending admin and invalidates the old link
        r = _setup(c, "boss@example.com", "Boss")
        assert r.status_code == 200
        assert c.get(f"/api/auth/invite/{old_tok}").status_code == 404
        tok = r.json()["invite_url"].split("invite=")[1]
        assert c.get(f"/api/auth/invite/{tok}").json()["role"] == "admin"
        assert c.post("/api/auth/accept", json={"token": tok, "password": "short"}).status_code == 400
        ok = c.post("/api/auth/accept", json={"token": tok, "password": PW})
        assert ok.status_code == 200 and "ie_session" in ok.cookies
        me = c.get("/api/auth/me").json()
        assert me["enabled"] is True and me["user"]["role"] == "admin" and me["pending_admin"] is None
        assert c.post("/api/auth/setup", json={"code": "12345678", "email": "x@example.com", "name": "X"}).status_code == 400
        assert c.post("/api/auth/setup/code", json={"email": "x@example.com"}).status_code == 400
        anon = TestClient(app)
        assert anon.post("/api/auth/login", json={"email": "boss@example.com", "password": PW}).status_code == 200
        assert [u["email"] for u in c.get("/api/admin/users").json()["users"]] == ["boss@example.com"]
    _wipe()


def test_sign_in_required_once_secured(ws):
    admin, people, _ = ws
    anon = TestClient(app)
    r = anon.get("/api/library")
    assert r.status_code == 401 and r.json()["auth"] is True
    assert anon.get("/api/health").status_code == 200
    assert anon.post("/api/auth/login", json={"email": "admin@example.com", "password": "wrong-Pass-1"}).status_code == 401
    ok = anon.post("/api/auth/login", json={"email": "ADMIN@example.com", "password": PW})
    assert ok.status_code == 200 and "ie_session" in ok.cookies
    assert anon.get("/api/library").status_code == 200
    anon.post("/api/auth/logout")
    assert anon.get("/api/library").status_code == 401


def test_roles(ws):
    admin, people, demo = ws
    viewer, _ = people["viewer"]
    editor, _ = people["editor"]
    assert viewer.get("/api/admin/users").status_code == 403
    assert editor.get("/api/admin/users").status_code == 403
    assert admin.get("/api/admin/users").status_code == 200
    r = viewer.post(f"/api/connections/{demo}/use", json={"on": False})
    assert r.status_code == 403
    assert viewer.get("/api/auth/me").json()["can"]["edit"] is False
    assert editor.get("/api/auth/me").json()["can"]["edit"] is True


def test_data_access_limits_what_a_viewer_sees(ws):
    admin, people, demo = ws
    viewer, vid = people["viewer"]
    assert viewer.get("/api/connections").json()["connections"] == []
    assert viewer.get("/api/scope").json()["tables"] == 0
    assert viewer.get(f"/api/connections/{demo}").status_code == 403
    admin.patch(f"/api/admin/users/{vid}", json={"connections": [demo]})
    assert [c["id"] for c in viewer.get("/api/connections").json()["connections"]] == [demo]
    r = viewer.post("/api/ask", json={"question": "total sales", "session_id": "v1", "mode": "engine"}).json()
    assert r["headline"]


def test_share_with_people_and_inbox(ws):
    admin, people, _ = ws
    editor, eid = people["editor"]
    viewer, vid = people["viewer"]
    d = editor.get("/api/users/directory").json()["users"]
    assert {u["email"] for u in d} == {"admin@example.com", "viewer@example.com"}
    r = editor.post("/api/share/people", json={"to": [vid], "title": "Q4 sales", "question": "total sales",
                                               "result": {"headline": "Sales were **1M**"}, "message": "FYI"})
    assert r.json()["shared"] == 1
    box = viewer.get("/api/inbox").json()
    assert box["unread"] == 1 and box["items"][0]["from_name"] == "Editor" and box["items"][0]["message"] == "FYI"
    it = viewer.get(f"/api/inbox/{box['items'][0]['id']}").json()
    assert it["result"]["headline"].startswith("Sales")
    assert viewer.get("/api/inbox").json()["unread"] == 0
    assert admin.get(f"/api/inbox/{box['items'][0]['id']}").status_code == 404      # not yours


def test_viewer_sharing_and_public_links_follow_settings(ws):
    admin, people, _ = ws
    viewer, _ = people["viewer"]
    editor, _ = people["editor"]
    body = {"question": "q", "title": "t", "result": {"headline": "h"}}
    assert viewer.post("/api/share", json=body).status_code == 403       # default: public links for editors and admins
    assert editor.post("/api/share", json=body).status_code == 200
    admin.put("/api/admin/settings", json={"public_links": "off", "viewers_can_share": False})
    assert editor.post("/api/share", json=body).status_code == 403
    _, aid = admin.get("/api/auth/me").json()["user"]["email"], None
    r = viewer.post("/api/share/people", json={"to": ["x"], "result": {}})
    assert r.status_code == 403


def test_last_admin_is_protected_and_disable_signs_out(ws):
    admin, people, _ = ws
    viewer, vid = people["viewer"]
    me = admin.get("/api/auth/me").json()["user"]
    assert admin.patch(f"/api/admin/users/{me['id']}", json={"role": "viewer"}).status_code == 400
    assert admin.delete(f"/api/admin/users/{me['id']}").status_code == 400
    admin.patch(f"/api/admin/users/{vid}", json={"status": "disabled"})
    assert viewer.get("/api/library").status_code == 401
    ev = [e["action"] for e in admin.get("/api/admin/activity").json()["events"]]
    assert {"workspace.secured", "user.invited", "user.updated"} <= set(ev)


def test_reset_link_and_library_privacy(ws):
    admin, people, _ = ws
    editor, eid = people["editor"]
    viewer, _ = people["viewer"]
    editor.post("/api/library", json={"title": "Mine", "question": "total sales", "result": {"headline": "x"}})
    assert [i["title"] for i in editor.get("/api/library").json()["items"]].count("Mine") == 1
    assert "Mine" not in [i["title"] for i in viewer.get("/api/library").json()["items"]]
    link = admin.post(f"/api/admin/users/{eid}/link").json()
    assert link["kind"] == "reset"
    fresh = TestClient(app)
    tok = link["url"].split("invite=")[1]
    assert fresh.post("/api/auth/accept", json={"token": tok, "password": "Another-pass-456"}).status_code == 200
    assert editor.get("/api/library").status_code == 401        # old sessions end when the password changes

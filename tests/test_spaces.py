"""Private spaces, shared workspaces and unified sources."""
import io
import os
import tempfile
import time

os.environ.setdefault("IE_DATA_DIR", tempfile.mkdtemp(prefix="ie_test_"))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import auth, connmgr, oauth_connect, scheduler, spaces, store, unified  # noqa: E402
from app.catalog import Table, catalog  # noqa: E402
from app.analytics.profiler import profile_table  # noqa: E402
from app.main import app, run_question  # noqa: E402
from tests.test_auth import PW, _setup, _wipe  # noqa: E402

DEALS = "Deal,Customer,Amount,Close Date\n" + "\n".join(f"D{i},{'Globex' if i % 2 else 'Initech'},{100 + i},2025-{1 + i % 12:02d}-10" for i in range(60))
CUSTOMERS = "Customer Name,Segment,Annual Revenue\nglobex ,Large,5000\nInitech,Small,700\nUmbrella,Large,900\n"


def browser(who="a@x.com"):
    c = TestClient(app)
    c.get("/")
    c.cookies.set("ie_who", who)
    return c


def ready(c, name=None):
    for _ in range(100):
        cs = [x for x in c.get("/api/connections").json()["connections"] if not name or x["name"] == name]
        if cs and all(x["status"].get("state") in ("ready", "error") for x in cs):
            return cs
        time.sleep(0.1)
    raise AssertionError(cs)


def add_csv(c, name, text, table):
    up = c.post("/api/wizard/upload", files=[("files", (f"{table}.csv", text.encode()))]).json()["upload_id"]
    t = c.post("/api/wizard/test", json={"type": "csv", "upload_id": up})
    assert t.status_code == 200, t.text
    r = c.post("/api/connections", json={"type": "csv", "name": name, "upload_id": up, "objects": t.json()["objects"]})
    assert r.status_code == 200, r.text
    assert r.json()["status"]["state"] == "ready", r.text
    return r.json()["connection"]


@pytest.fixture(scope="module", autouse=True)
def started():
    _wipe()
    with TestClient(app):
        yield
    _wipe()


@pytest.fixture
def two():
    a, b = browser("a@x.com"), browser("b@x.com")
    conn = add_csv(a, "A deals", DEALS, "deals")
    return a, b, conn


def test_nothing_of_mine_is_visible_to_anyone_else(two):
    a, b, conn = two
    cid = conn["id"]
    assert conn["tables"] == ["deals"]
    assert [c["name"] for c in ready(b)] == ["Demo Retail DB"]
    for r in (b.get(f"/api/connections/{cid}"), b.delete(f"/api/connections/{cid}"), b.post(f"/api/connections/{cid}/reload"),
              b.patch(f"/api/connections/{cid}/use", json={"use_for_chat": False}),
              b.post("/api/wizard/test", json={"type": "csv", "copy_from": cid}), b.post("/api/wizard/columns", json={"type": "csv", "connection_id": cid}),
              b.post("/api/connections", json={"id": cid, "type": "csv", "name": "x", "objects": [{"name": "deals"}]})):
        assert r.status_code == 403, r.text
    assert "deals" not in b.get("/api/sources").text and "deals" not in b.get("/api/metrics").text and "deals" not in b.get("/api/predict/tables").text
    assert "deals" not in str(b.post("/api/ask", json={"question": "list tables", "table": "deals", "scope": [cid]}).json()).lower()
    assert b.post("/api/connections/multi", json={"name": "m", "members": [cid, ready(b)[0]["id"]]}).status_code == 400
    assert "deals" in a.get("/api/sources").text


def test_typing_my_email_in_another_browser_opens_nothing(two):
    a, _, _ = two
    thief = browser("a@x.com")
    assert [c["name"] for c in ready(thief)] == ["Demo Retail DB"]
    thief.cookies.set("ie_profile", "made-up.0000")                       # a cookie the server didn't sign is replaced
    assert [c["name"] for c in ready(thief)] == ["Demo Retail DB"]
    assert thief.get("/api/connections", headers={"X-User": "a@x.com"}).json()["connections"][0]["name"] == "Demo Retail DB"


def test_two_people_sharing_one_browser_are_separate_and_can_return(two):
    a, _, _ = two
    a.cookies.set("ie_who", "colleague@x.com")
    assert len(ready(a)) == 1
    a.cookies.set("ie_who", "a@x.com")
    assert len(ready(a)) == 2
    assert a.post("/api/profile", json={"email": "new@x.com"}).status_code == 200       # corrected e-mail keeps the data
    a.cookies.set("ie_who", "new@x.com")
    assert {c["name"] for c in ready(a)} == {"A deals", "Demo Retail DB"} and all(c["status"]["state"] == "ready" for c in ready(a))


def test_same_table_names_do_not_clash_or_leak(two):
    a, b, _ = two
    other = add_csv(b, "B deals", DEALS.replace("Globex", "Hooli"), "deals")
    assert other["tables"] == ["deals"]                                   # no "(2)" that would hint at somebody else's table
    ra = str(a.post("/api/ask", json={"question": "amount by customer", "table": "deals", "session_id": "s"}).json())
    rb = str(b.post("/api/ask", json={"question": "amount by customer", "table": "deals", "session_id": "s"}).json())
    assert "Globex" in ra and "Hooli" not in ra and "Hooli" in rb and "Globex" not in rb


def test_library_schedules_chat_memory_and_agent_are_private(two):
    a, b, _ = two
    lib = a.post("/api/library", json={"question": "q", "result": {"headline": "secret"}}).json()["id"]
    sch = a.post("/api/schedules", json={"question": "total amount", "table": "deals"}).json()["id"]
    assert not b.get("/api/library").json()["items"] and not b.get("/api/schedules").json()["items"]
    for m, u in (("GET", f"/api/library/{lib}"), ("DELETE", f"/api/library/{lib}"), ("POST", f"/api/library/{lib}/refresh"),
                 ("GET", f"/api/schedules/{sch}"), ("DELETE", f"/api/schedules/{sch}"), ("POST", f"/api/schedules/{sch}/run")):
        assert b.request(m, u).status_code == 404
    # the schedule runs with its owner's data even though nobody is asking
    assert scheduler.run_schedule(sch, run_question)["status"].startswith("ok")
    assert "7,770" in str(a.get(f"/api/schedules/{sch}").json()["last_result"]) or "7.77" in str(a.get(f"/api/schedules/{sch}").json()["last_result"])
    jid = a.post("/api/agent/run", json={"question": ""}).json()["job_id"]
    assert b.get(f"/api/agent/jobs/{jid}").status_code == 404 and a.get(f"/api/agent/jobs/{jid}").status_code == 200


def test_one_persons_slow_load_does_not_hold_up_another(two, monkeypatch):
    import threading
    a, b, conn = two
    gate, real = threading.Event(), connmgr.sources.load
    monkeypatch.setattr(connmgr.sources, "load", lambda t, *k, **q: (gate.wait(20), real(t, *k, **q))[1] if threading.current_thread().name == "slow" else real(t, *k, **q))
    th = threading.Thread(target=connmgr.load_connection, args=(store.get_connection(conn["id"], with_config=True),), name="slow")
    th.start()
    time.sleep(0.2)
    t0 = time.time()
    add_csv(b, "B quick", DEALS, "quick")
    assert time.time() - t0 < 5
    gate.set()
    th.join()


def test_code_without_an_owner_sees_nothing(two):
    assert connmgr.scoped().tables == {} and spaces.connections() == []


def test_sign_ins_belong_to_one_person(two):
    a, b, _ = two
    with spaces.acting_as("p_someone", "p_someone"):
        ref = oauth_connect._save("tableau", {"access_token": "t", "expires_at": 9e12, "client_id": "x"})
    r = b.post("/api/wizard/test", json={"type": "tableau", "config": {"auth_mode": oauth_connect.SIGN_IN_TABLEAU, "oauth_ref": ref}})
    assert r.status_code == 400 and "someone else" in r.json()["detail"]
    assert a.post("/api/oauth/salesforce/app", json={"client_id": "MINE", "client_secret": "S"}).status_code == 200
    assert a.get("/api/oauth/salesforce").json()["own"] is True
    s = b.get("/api/oauth/salesforce").json()
    assert s["ready"] and not s["own"]                                    # colleagues can sign in with it ...
    b.post("/api/oauth/salesforce/app", json={"client_id": "THEIRS", "client_secret": "S"})
    assert "client_id=MINE" in a.post("/api/oauth/salesforce/start", json={}).json()["url"]     # ... but never change mine
    assert "client_id=THEIRS" in b.post("/api/oauth/salesforce/start", json={}).json()["url"]


def test_demo_data_choices_are_per_person():
    a, b = browser("a"), browser("b")
    demo = ready(a)[0]["id"]
    a.patch(f"/api/connections/{demo}/use", json={"use_for_chat": False})
    assert not a.get("/api/scope").json()["connections"] and b.get("/api/scope").json()["connections"]
    assert a.delete(f"/api/connections/{demo}").status_code == 200
    assert not a.get("/api/connections").json()["connections"] and ready(b)
    full = b.get(f"/api/connections/{demo}").json()                       # editing gives a private copy
    r = b.post("/api/connections", json={"id": demo, "type": "sqlite", "name": "My demo", "objects": full["objects"][:1], "rules": {}}).json()
    assert r["status"]["state"] == "ready" and r["connection"]["id"] != demo and len(r["connection"]["tables"]) == 1
    assert [c["name"] for c in ready(b)] == ["My demo"] and ready(browser("c"))[0]["name"] == "Demo Retail DB"


def test_workspace_shares_with_the_people_added_and_nobody_else(two):
    a, b, conn = two
    c = browser("c@x.com")
    w = a.post("/api/workspaces", json={"name": "Sales", "bring": True}, headers={"X-User": "a@x.com"}).json()["workspace"]["id"]
    assert {x["name"] for x in ready(a)} == {"A deals", "Demo Retail DB"} and a.get("/api/scope").json()["space"]["name"] == "Sales"
    tok = a.post(f"/api/workspaces/{w}/invite", json={"role": "viewer"}).json()["url"].split("join=")[1]
    assert c.post("/api/workspaces/switch", json={"id": w}).status_code == 404
    c.cookies.set("ie_space", w)                                          # forcing the cookie doesn't help either
    assert len(ready(c)) == 1
    assert b.get(f"/api/workspaces/invite/{tok}").json()["name"] == "Sales"
    assert b.post("/api/workspaces/join", json={"token": tok}, headers={"X-User": "b@x.com"}).status_code == 200
    assert c.post("/api/workspaces/join", json={"token": tok}).status_code == 400      # works once
    assert {x["name"] for x in ready(b)} == {"A deals", "Demo Retail DB"}
    assert "Globex" in str(b.post("/api/ask", json={"question": "amount by customer", "table": "deals"}).json())
    # viewer: may ask, may not change
    assert b.delete(f"/api/connections/{conn['id']}").status_code == 403 and b.post("/api/schedules", json={"question": "x"}).status_code == 403
    assert b.post(f"/api/workspaces/{w}/invite", json={"role": "editor"}).status_code == 403
    key = next(p["key"] for p in a.get(f"/api/workspaces/{w}").json()["people"] if not p["you"])
    a.patch(f"/api/workspaces/{w}/members/{key}", json={"role": "editor"})
    assert b.post("/api/schedules", json={"question": "total amount"}).status_code == 200 and len(a.get("/api/schedules").json()["items"]) == 1
    assert b.get("/api/oauth/salesforce").json()["can_setup"]              # an editor can connect any source, Salesforce included
    # back in the private space nothing of the workspace shows, and removal takes effect at once
    b.post("/api/workspaces/switch", json={"id": "personal"})
    assert len(ready(b)) == 1
    b.post("/api/workspaces/switch", json={"id": w})
    assert len(ready(b)) == 2
    a.delete(f"/api/workspaces/{w}/members/{key}")
    assert [x["name"] for x in ready(b)] == ["Demo Retail DB"]
    sid = a.get("/api/schedules").json()["items"][0]["id"]
    assert "left the workspace" in scheduler.run_schedule(sid, run_question)["status"]
    assert a.delete(f"/api/workspaces/{w}").status_code == 200
    assert store.get_connection(conn["id"]) is None and conn["id"] not in catalog.sources and len(ready(a)) == 1


def test_accounts_personal_space_and_first_admin_keeps_their_data():
    _wipe()
    try:
        boss, outsider = browser("boss@x.com"), browser("o@x.com")
        add_csv(boss, "Boss deals", DEALS, "deals")
        add_csv(outsider, "Outsider", DEALS, "other")
        tok = _setup(boss, "boss@x.com", "Boss").json()["invite_url"].split("invite=")[1]
        assert boss.post("/api/auth/accept", json={"token": tok, "password": PW}).status_code == 200
        names = {c["name"] for c in ready(boss)}
        assert {"Boss deals", "Demo Retail DB"} <= names and "Outsider" not in names                   # came along; the outsider's did not
        inv = boss.post("/api/admin/users", json={"email": "ed@x.com", "name": "Ed", "role": "editor"}).json()["invite_url"].split("invite=")[1]
        ed = browser("ed@x.com")
        assert ed.post("/api/auth/accept", json={"token": inv, "password": PW}).status_code == 200
        assert "Boss deals" in {c["name"] for c in ready(ed)}                                          # the admin's workspace is shared
        ed.post("/api/workspaces/switch", json={"id": "personal"})
        assert [c["name"] for c in ready(ed)] == ["Demo Retail DB"]
        add_csv(ed, "Ed private", DEALS, "mine")
        assert "Ed private" not in {c["name"] for c in ready(boss)}
        assert outsider.get("/api/connections").status_code == 401
    finally:
        _wipe()


def test_idle_spaces_are_unloaded_and_come_back(two, monkeypatch):
    a, _, conn = two
    space = store.get_connection(conn["id"])["space"]
    monkeypatch.setenv("IE_MEMORY_MB", "1000")
    monkeypatch.setattr(connmgr, "_memory_used", lambda: 800 * 2 ** 20)
    connmgr.make_room("p_other")
    assert conn["id"] in catalog.sources                                  # in use a moment ago: stays
    connmgr.LAST_USED[space] = time.time() - 3600
    connmgr.make_room("p_other")
    assert conn["id"] not in catalog.sources
    connmgr._checked.clear()
    assert all(c["status"]["state"] == "ready" for c in ready(a, "A deals")) and conn["id"] in catalog.sources
    monkeypatch.setattr(connmgr, "_memory_used", lambda: 950 * 2 ** 20)
    st = connmgr.load_connection(store.get_connection(conn["id"], with_config=True))
    assert st["state"] == "error" and "memory is full" in st["message"]


# ------------------------------------------------------------------------------------------------ unified sources
def tb(df, name):
    return Table(name=name, df=df, source_id="s", origin=name, profile=profile_table(df))


def join(tables, joins, safe=True):
    return unified.build([{"left": {"c": "s", "t": a}, "right": {"c": "s", "t": b}, "on": on, "how": how} for a, b, on, how in joins],
                         lambda r: tables.get(r[1]), safe)


@pytest.fixture
def shop():
    r = np.random.default_rng(3)
    orders = pd.DataFrame({"Order": [f"O{i}" for i in range(500)], "Cust": r.integers(1, 40, 500), "Sales": r.integers(1, 100, 500).astype(float),
                           "Unit Price": r.integers(1, 9, 500).astype(float)})
    cust = pd.DataFrame({"Customer ID": [str(i) for i in range(1, 51)], "Region": [f"R{i % 4}" for i in range(50)], "Target": np.arange(50) * 10.0 + 5})
    visits = pd.DataFrame({"Customer": [float(x) for x in r.integers(1, 45, 300)], "Visit Cost": r.integers(1, 30, 300).astype(float), "Rep": [f"P{i % 5}" for i in range(300)]})
    return {"orders": tb(orders, "orders"), "cust": tb(cust, "cust"), "visits": tb(visits, "visits")}


@pytest.mark.parametrize("how", ["left", "inner", "right", "outer"])
def test_every_join_type_matches_pandas(shop, how):
    r = join(shop, [("orders", "cust", [["Cust", "Customer ID"]], how)], safe=False)["df"]
    o, c = shop["orders"].df.assign(k=lambda d: d["Cust"].astype(str)), shop["cust"].df.assign(k=lambda d: d["Customer ID"])
    want = o.merge(c, on="k", how=how)
    assert len(r) == len(want) and r["Sales"].sum() == want["Sales"].sum() and r["Target"].sum() == want["Target"].sum()
    assert "Customer ID" not in r and r["Cust"].notna().all()             # the matched column appears once, filled from either side


def test_totals_stay_right_whatever_the_order(shop):
    s = {k: t.df for k, t in shop.items()}
    r = join(shop, [("orders", "cust", [["Cust", "Customer ID"]], "left"), ("cust", "visits", [["Customer ID", "Customer"]], "left")])
    df = r["df"]
    assert df["Sales"].sum() == s["orders"]["Sales"].sum() and len(df) == 500        # orders neither lost nor multiplied
    used = s["cust"][s["cust"]["Customer ID"].astype(int).isin(s["orders"]["Cust"])]
    assert df["Target"].sum() == used["Target"].sum()                                 # each customer's target counted once
    v = s["visits"][s["visits"]["Customer"].isin(s["orders"]["Cust"])]
    assert df["Visit Cost"].sum() == v["Visit Cost"].sum()                            # many-to-many rolled up, total intact
    assert df["Unit Price"].notna().all() and any("counted once" in n for n in r["notes"]) and any("rolled up" in n for n in r["notes"])
    # one-to-many the other way round keeps every detail row
    df = join(shop, [("cust", "orders", [["Customer ID", "Cust"]], "outer")])["df"]
    assert df["Target"].sum() == s["cust"]["Target"].sum() and df["Sales"].sum() == s["orders"]["Sales"].sum() and df["Order"].nunique() == 500


def test_blanks_never_match_each_other_and_text_is_forgiving():
    a = tb(pd.DataFrame({"k": ["x", None, "", " Y "], "v": [1.0, 2, 3, 4]}), "a")
    b = tb(pd.DataFrame({"k": ["X", None, "y"], "w": [10.0, 20, 30]}), "b")
    df = join({"a": a, "b": b}, [("a", "b", [["k", "k"]], "left")])["df"]
    assert len(df) == 4 and df["w"].sum() == 40


def test_two_column_match_and_clear_errors(shop):
    a = tb(pd.DataFrame({"y": [2024, 2024, 2025], "r": ["E", "W", "E"], "s": [1.0, 2, 3]}), "a")
    b = tb(pd.DataFrame({"y": [2024, 2025, 2025], "r": ["E", "E", "W"], "t": [10.0, 20, 30]}), "b")
    r = unified.build([{"left": {"c": "s", "t": "a"}, "right": {"c": "s", "t": "b"}, "on": [["y", "y"]], "how": "inner"},
                       {"left": {"c": "s", "t": "b"}, "right": {"c": "s", "t": "a"}, "on": [["r", "r"]], "how": "inner"}], lambda x: {"a": a, "b": b}[x[1]])
    assert len(r["df"]) == 2 and r["df"]["t"].sum() == 30
    for joins, msg in (([("orders", "cust", [["Cust", "Region"]], "left")], "No values match"), ([("orders", "nope", [["Cust", "x"]], "left")], "not available"),
                       ([("orders", "cust", [["Zzz", "Region"]], "left")], "no column"), ([], "at least one")):
        with pytest.raises(ValueError, match=msg):
            join(shop, joins)
    big = {n: tb(pd.DataFrame({"k": ["same"] * 9000, "v": range(9000)}), n) for n in "ab"}
    with pytest.raises(ValueError, match="too many"):
        join(big, [("a", "b", [["k", "k"]], "inner")], safe=False)


def test_unified_source_end_to_end(two):
    a, b, deals = two
    cust = add_csv(a, "CRM", CUSTOMERS, "customers")
    s = a.get("/api/unified/suggest").json()["joins"][0]
    assert {s["left"]["t"], s["right"]["t"]} == {"deals", "customers"} and s["left"]["t"] == "deals"
    joins = [s]
    p = a.post("/api/unified/preview", json={"joins": joins}).json()
    assert p["rows"] == 60 and p["steps"][0]["left_matched"] == 1
    assert b.post("/api/unified/preview", json={"joins": joins}).status_code == 400      # somebody else can't join my tables
    assert b.post("/api/connections/unified", json={"joins": joins}).status_code == 400
    r = a.post("/api/connections/unified", json={"name": "Sales 360", "joins": joins, "only": True}).json()
    uid = r["connection"]["id"]
    assert r["status"]["state"] == "ready" and r["connection"]["type_label"] == "Unified source"
    assert {c["id"] for c in a.get("/api/scope").json()["connections"]} >= {uid} and deals["id"] not in {c["id"] for c in a.get("/api/scope").json()["connections"]}
    ans = str(a.post("/api/ask", json={"question": "amount by segment", "table": "Sales 360"}).json())
    assert "Large" in ans and "Small" in ans                               # Amount and Segment come from different sources
    assert "Sales 360" in a.get("/api/metrics").text and "Sales 360" in a.get("/api/predict/tables").text
    assert not a.get("/api/predict/forecasts").json()["forecasts"][0:0] and a.post("/api/agent/run", json={}).status_code == 200
    # new data in a member flows through
    up = a.post("/api/wizard/upload", files=[("files", ("customers.csv", CUSTOMERS.replace("Small", "Tiny").encode()))]).json()["upload_id"]
    a.post("/api/connections", json={"id": cust["id"], "type": "csv", "name": "CRM", "upload_id": up, "objects": cust["objects"]})
    assert "Tiny" in str(a.post("/api/ask", json={"question": "amount by segment", "table": "Sales 360"}).json())
    # survives a restart, whatever order things load in
    for cid in (uid, deals["id"], cust["id"]):
        connmgr.unload(cid)
    connmgr._checked.clear()
    assert ready(a, "Sales 360")[0]["tables"] == ["Sales 360"]
    # a deleted member is explained, not hidden
    a.delete(f"/api/connections/{cust['id']}")
    st = ready(a, "Sales 360")[0]["status"]
    assert st["state"] == "error" and "was deleted" in st["message"]
    assert a.delete(f"/api/connections/{uid}").status_code == 200

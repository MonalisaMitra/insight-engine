"""Browser sign-in for Tableau Cloud and Salesforce, reading Tableau through its hosted MCP service, and simpler set-up."""
import json
import os
import tempfile
from urllib.parse import parse_qs, urlparse

os.environ.setdefault("IE_DATA_DIR", tempfile.mkdtemp(prefix="ie_test_"))

import httpx  # noqa: E402
import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import auth, oauth_connect as O, salesforce as S, sources, store, tableau_cloud as T  # noqa: E402
from app.main import app  # noqa: E402

BASE = "https://insights.example.com"
CSV = "Region,Sales\nEast,10\nWest,20\n"


@pytest.fixture
def web():
    return TestClient(app, base_url=BASE)


class FakeTableau:
    """sso.online.tableau.com + mcp.tableau.com. Answers alternate between plain JSON and an event stream, as MCP allows."""

    def __init__(self):
        self.valid, self.refresh, self.calls, self.fail_calc = "tok1", "ref1", [], False

    def __call__(self, req: httpx.Request) -> httpx.Response:
        if req.url.path == "/oauth2/token":
            f = {k: v[0] for k, v in parse_qs(req.content.decode()).items()}
            self.calls.append(f)
            if f["grant_type"] == "refresh_token":
                if f["refresh_token"] != self.refresh:
                    return httpx.Response(400, json={"error": "invalid_grant", "error_description": "expired"})
                self.valid, self.refresh = "tok2", "ref2"          # refresh tokens rotate
            return httpx.Response(200, json={"access_token": self.valid, "refresh_token": self.refresh, "expires_in": 3600})
        if req.url.path == "/oauth2/revoke":
            self.calls.append({"revoked": True})
            return httpx.Response(200)
        if req.headers.get("authorization") != f"Bearer {self.valid}":
            return httpx.Response(401)
        m = json.loads(req.content)
        if m["method"] == "initialize":
            return httpx.Response(200, headers={"mcp-session-id": "s1"}, json={"jsonrpc": "2.0", "id": m["id"], "result": {"protocolVersion": "2025-06-18"}})
        assert req.headers["mcp-session-id"] == "s1"
        if m["method"].startswith("notifications/"):
            return httpx.Response(202)
        name, args = m["params"]["name"], m["params"]["arguments"]
        self.calls.append({name: args})
        err = False
        if name == "list-datasources":
            out = {"data": [{"id": "d1", "name": "Superstore", "project": {"name": "Sales"}}], "totalAvailable": 1}
        elif name == "list-views":
            out = {"data": [{"id": f"v{i}", "name": "Overview", "workbook": {"id": "w", "name": "Exec"}, "project": {"name": f"P{i}"}, "totalViewCount": i,
                             "webUrl": "https://x.online.tableau.com/#/site/acme/views/a/b"} for i in range(2)], "totalAvailable": 2}
        elif name == "get-datasource-metadata":
            out = {"fieldGroups": [{"logicalTableId": None, "fields": [{"name": "Region", "columnClass": "COLUMN"}, {"name": "Sales", "columnClass": "COLUMN"},
                                                                       {"name": "Ratio", "columnClass": "CALCULATION"}]}]}
        elif name == "query-datasource":
            if self.fail_calc and any(f["fieldCaption"] == "Ratio" for f in args["query"]["fields"]):
                out, err = "Ratio is not valid", True
            else:
                out = {"data": [{"Region": "East", "SUM(Sales)": 10}, {"Region": "West", "SUM(Sales)": 20}]}
        else:
            out = CSV
        msg = {"jsonrpc": "2.0", "id": m["id"], "result": {"isError": err, "content": [{"type": "text", "text": json.dumps(out)}]}}
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=f"event: message\ndata: {json.dumps(msg)}\n\n")


@pytest.fixture
def tableau(monkeypatch):
    fake = FakeTableau()
    real = httpx.Client
    monkeypatch.setattr(T.httpx, "Client", lambda **k: real(transport=httpx.MockTransport(fake)))
    monkeypatch.setattr(O.httpx, "post", lambda url, **k: real(transport=httpx.MockTransport(fake)).post(url, **{x: y for x, y in k.items() if x != "timeout"}))
    return fake


def sign_in(web, provider, **body):
    r = web.post(f"/api/oauth/{provider}/start", json=body)
    assert r.status_code == 200, r.text
    url = urlparse(r.json()["url"])
    return url, {k: v[0] for k, v in parse_qs(url.query).items()}


def result_of(page: str) -> dict:
    return json.loads(page.split("var r=")[1].split(";if(r.error)")[0])


def test_client_document_matches_what_is_sent(web, tableau):
    doc = web.get("/oauth/client.json").json()
    url, q = sign_in(web, "tableau")
    assert doc["client_id"] == q["client_id"] == f"{BASE}/oauth/client.json"       # must equal its own address
    assert q["redirect_uri"] in doc["redirect_uris"] and url.hostname == "sso.online.tableau.com"
    assert q["code_challenge_method"] == "S256" and q["resource"] == "https://mcp.tableau.com"
    assert not any(w in q["scope"] for w in ("update", "delete", "create", "write"))


def test_tableau_end_to_end(web, tableau):
    _, q = sign_in(web, "tableau")
    page = web.get("/oauth/callback", params={"code": "c", "state": q["state"]})
    res = result_of(page.text)
    assert res["ref"] and "tok1" not in page.text and tableau.calls[0]["code_verifier"]
    cfg = {"auth_mode": O.SIGN_IN_TABLEAU, "oauth_ref": res["ref"]}
    t = web.post("/api/wizard/test", json={"type": "tableau", "config": cfg}).json()
    names = [o["name"] for o in t["objects"]]
    assert names == ["Superstore (data source)", "Exec / Overview [P1]", "Exec / Overview [P0]"] and t["info"]["site"] == "acme"
    assert [o["name"] for o in t["objects"] if o.get("recommended")] == ["Superstore (data source)"]
    saved = web.post("/api/connections", json={"type": "tableau", "name": "Tableau", "config": cfg, "objects": t["objects"]}).json()
    assert saved["status"]["state"] == "ready" and len(saved["connection"]["tables"]) == 3
    assert "oauth_ref" not in saved["connection"]["config_public"]                 # the reference is treated as a secret
    # an ended session is renewed quietly, and the rotated refresh token is kept
    tableau.valid = "other"
    cid = saved["connection"]["id"]
    assert web.post(f"/api/connections/{cid}/reload").json()["status"]["state"] == "ready" and O._load(res["ref"])["refresh_token"] == "ref2"
    # sign-in revoked in Tableau: a clear message, not a stack trace
    tableau.valid, tableau.refresh = "x", "x"
    st = web.post(f"/api/connections/{cid}/reload").json()["status"]
    assert st["state"] == "error" and "Sign in again" in st["message"]
    web.delete(f"/api/connections/{cid}")
    assert O._load(res["ref"]) is None and {"revoked": True} in tableau.calls


def test_calculations_that_fail_are_left_out(web, tableau):
    tableau.fail_calc = True
    ref = O._save("tableau", {"access_token": "tok1", "expires_at": 9e12, "client_id": "x"})
    frames, warns = T.load({"oauth_ref": ref}, [{"name": "S", "ref": {"datasource_id": "d1"}}, {"name": "V / A", "ref": {"view_id": "v0"}}])
    assert not warns and list(frames[0][1].columns) == ["Region", "Sales"] and frames[1][1]["Sales"].sum() == 30


def test_callback_rejects_forged_or_foreign_returns(web, tableau):
    _, q = sign_in(web, "tableau")
    assert "does not match" in result_of(web.get("/oauth/callback", params={"code": "c", "state": "forged"}).text)["error"]
    assert "start again" in result_of(TestClient(app, base_url=BASE).get("/oauth/callback", params={"code": "c", "state": q["state"]}).text)["error"]
    sign_in(web, "tableau")
    bad = web.get("/oauth/callback", params={"error": "x", "error_description": "</script><b>", "state": "n"})
    assert "</script><b>" not in bad.text


def test_sign_in_belongs_to_the_person_who_made_it(monkeypatch):
    ref = O._save("tableau", {"access_token": "t", "expires_at": 9e12, "client_id": "x"})
    monkeypatch.setattr(auth, "enabled", lambda: True)
    tok = auth.CURRENT.set({"id": "someone-else", "role": "editor"})
    try:
        with pytest.raises(ValueError, match="someone else"):
            O.check_ref(ref)
    finally:
        auth.CURRENT.reset(tok)


def test_local_copy_points_to_token():
    r = TestClient(app, base_url="http://localhost:8000").post("/api/oauth/tableau/start", json={})
    assert r.status_code == 400 and "access token" in r.json()["detail"]


@pytest.mark.parametrize("given,host", [("login", "login.salesforce.com"), ("test", "test.salesforce.com"), ("acme", "acme.my.salesforce.com"),
                                        ("acme.my", "acme.my.salesforce.com"), ("https://acme.lightning.force.com/lightning/page/home", "acme.my.salesforce.com"),
                                        ("https://acme--uat.sandbox.lightning.force.com/x", "acme--uat.sandbox.my.salesforce.com"),
                                        ("https://acme.my.salesforce-setup.com/lightning/setup", "acme.my.salesforce.com")])
def test_salesforce_address(given, host):
    assert O.sf_host(given) == host


@pytest.mark.parametrize("bad", ["https://evil.com", "salesforce.com.evil.com", "http://169.254.169.254/", "https://evil.com/x.salesforce.com", "a@b.salesforce.com:9"])
def test_salesforce_address_never_leaves_salesforce(bad):
    with pytest.raises(ValueError):
        O.sf_host(bad)


def test_salesforce_setup_once_then_sign_in(web, monkeypatch):
    from tests.fake_salesforce import FakeSF, install
    calls = install(monkeypatch)
    with store.engine.begin() as cx:
        cx.execute(O.apps.delete())
    s0 = web.get("/api/oauth/salesforce").json()
    assert not s0["ready"] and s0["callback_url"] == f"{BASE}/oauth/callback" and s0["can_setup"]
    assert web.post("/api/oauth/salesforce/start", json={"domain": "login"}).status_code == 400
    assert web.post("/api/oauth/salesforce/app", json={"client_id": "KEY", "client_secret": "SEC"}).status_code == 200
    assert web.get("/api/oauth/salesforce").json()["ready"]
    assert not web.get("/api/oauth/salesforce", params={"domain": "test"}).json()["ready"]     # a sandbox is a separate org
    url, q = sign_in(web, "salesforce", domain="login")
    assert url.hostname == "login.salesforce.com" and q["client_id"] == "KEY" and "SEC" not in url.query
    sent = []

    def post(u, data=None, **k):
        sent.append((u, data))
        return httpx.Response(200, json={"access_token": "AT", "refresh_token": "RT", "instance_url": "https://acme.my.salesforce.com",
                                         "id": "https://login.salesforce.com/id/00D/005"})
    monkeypatch.setattr(O.httpx, "post", post)
    monkeypatch.setattr(O.httpx, "get", lambda *a, **k: httpx.Response(200, json={"username": "mona@acme.com"}))
    res = result_of(web.get("/oauth/callback", params={"code": "c", "state": q["state"]}).text)
    assert res["account"] == "mona@acme.com" and sent[0][1]["client_secret"] == "SEC" and sent[0][1]["code_verifier"]

    class Sess(FakeSF):
        def __init__(self, **kw):
            super().__init__(**kw)
            ok = kw["session_id"] == "AT2"
            self.session = type("X", (), {"get": lambda *_a, **_k: type("R", (), {"status_code": 200 if ok else 401, "json": lambda _s: [{"version": "62.0"}]})()})()
    import simple_salesforce
    monkeypatch.setattr(simple_salesforce, "Salesforce", Sess)
    monkeypatch.setattr(O.httpx, "post", lambda u, data=None, **k: httpx.Response(200, json={"access_token": "AT2", "instance_url": "https://acme.my.salesforce.com"}))
    t = web.post("/api/wizard/test", json={"type": "salesforce", "config": {"auth_mode": O.SIGN_IN_SALESFORCE, "oauth_ref": res["ref"]}}).json()
    assert t["info"]["org_name"] == "Acme Corp" and calls["init"][-1]["session_id"] == "AT2"   # session had ended: renewed
    assert {o["name"] for o in t["objects"] if o.get("recommended")} == {"Opportunity", "Account"}
    assert O._load(res["ref"])["refresh_token"] == "RT"                                       # kept when Salesforce sends no new one


def test_salesforce_password_message(monkeypatch):
    import simple_salesforce

    def boom(**k):
        raise Exception("INVALID_OPERATION: SOAP API login() is disabled by default in this org.")
    monkeypatch.setattr(simple_salesforce, "Salesforce", boom)
    with pytest.raises(ValueError, match="Sign in with Salesforce"):
        S.connect({"username": "u", "password": "p"})


def test_must_sign_in_first_and_old_connections_still_work(monkeypatch):
    for ty, mode in (("tableau", O.SIGN_IN_TABLEAU), ("salesforce", O.SIGN_IN_SALESFORCE), ("sf_data_cloud", O.SIGN_IN_SALESFORCE)):
        with pytest.raises(ValueError, match="first"):
            sources.list_objects(ty, {"auth_mode": mode}, [])
    from tests.fake_salesforce import install
    install(monkeypatch)
    assert sources.list_objects("salesforce", {"username": "u", "password": "p"}, [])[0]        # saved without auth_mode
    with pytest.raises(ValueError, match="Token name"):
        sources.list_objects("tableau", {"auth_mode": "Personal access token", "server_url": "https://x.online.tableau.com"}, [])
    assert "oauth_ref" in store.SECRET_FIELDS


@pytest.mark.parametrize("style", ["position", "name", "unknown"])
def test_salesforce_leaves_out_columns_it_cannot_query(monkeypatch, style):
    """One refused column must not lose the whole object."""
    from simple_salesforce.exceptions import SalesforceMalformedRequest

    from tests.fake_salesforce import FakeSF, install
    install(monkeypatch)
    real = FakeSF.query_all_iter

    def picky(self, soql):
        if "Owner.Name" in soql:
            msg = {"position": f"ERROR at Row:1:Column:{soql.index('Owner.Name') + 1}\nnot allowed", "name": "Didn't understand relationship 'Owner' in field path.",
                   "unknown": "QUERY_TOO_COMPLICATED"}[style]
            raise SalesforceMalformedRequest("https://x/" + "q" * 500, 400, "query", [{"errorCode": "INVALID_FIELD", "message": msg}])
        yield from real(self, soql)
    monkeypatch.setattr(FakeSF, "query_all_iter", picky)
    frames, warns = S.load({"username": "u", "password": "p"}, ["Opportunity"])
    df = frames[0][1]
    assert not warns and len(df) == 60 and "Owner Name" not in df and {"Amount", "Stage"} <= set(df.columns)
    assert ("Account Name" in df) == (style != "unknown")


def test_salesforce_that_reads_nothing_is_an_error_with_the_reason(monkeypatch):
    from simple_salesforce.exceptions import SalesforceMalformedRequest

    from tests.fake_salesforce import FakeSF, install
    install(monkeypatch)

    def no(self, soql):
        raise SalesforceMalformedRequest("https://x/" + "q" * 500, 400, "query", [{"errorCode": "INVALID_TYPE", "message": "sObject is not supported"}])
    monkeypatch.setattr(FakeSF, "query_all_iter", no)
    with pytest.raises(ValueError, match="sObject is not supported"):
        S.load({"username": "u", "password": "p"}, ["Opportunity"])


@pytest.mark.parametrize("given", ["postgresql://u:p@h/db?sslmode=require", "postgres://u:p@h/db?sslmode=require", " psql 'postgresql://u:p@h/db?sslmode=require' "])
def test_database_address_as_copied_from_neon_or_supabase(monkeypatch, given):
    monkeypatch.setenv("DATABASE_URL", given)
    assert store._db_url() == "postgresql+psycopg2://u:p@h/db?sslmode=require"


def test_tableau_objects_cannot_be_saved_as_salesforce(web):
    r = web.post("/api/connections", json={"type": "salesforce", "name": "Tableau", "config": {"auth_mode": O.SIGN_IN_SALESFORCE},
                                           "objects": [{"name": "coffee (data source)", "kind": "datasource", "ref": {"datasource_id": "x"}}]})
    assert r.status_code == 400 and "belong to Tableau" in r.json()["detail"]

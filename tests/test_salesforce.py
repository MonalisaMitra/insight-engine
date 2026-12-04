import os
import tempfile

os.environ.setdefault("IE_DATA_DIR", tempfile.mkdtemp(prefix="ie_test_"))

import pytest  # noqa: E402

from app import salesforce as S  # noqa: E402
from tests.fake_salesforce import install  # noqa: E402


def test_discovery_types_labels_lookups(monkeypatch):
    install(monkeypatch)
    objs, info = S.list_objects({"username": "u", "password": "p"})
    assert [o["name"] for o in objs] == ["Opportunity", "Account", "Shipment__c"]
    assert info["org_name"] == "Acme Corp" and info["api_version"] == "62.0"       # newest API version picked
    assert objs[0]["detail"] == "Opportunity · 60 records"
    frames, warns = S.load({"username": "u", "password": "p"}, ["Opportunity", "Shipment__c"])
    assert not warns
    opp = frames[0][1]
    assert {"Stage", "Amount", "Close Date", "Account Name", "Owner Name", "Won"} <= set(opp.columns)
    assert "Account ID" not in opp.columns and "System Modstamp" not in opp.columns
    assert str(opp["Close Date"].dtype).startswith("datetime64") and opp["Amount"].dtype.kind == "f" and opp["Won"].dtype == bool
    syn = opp.attrs["ie_synonyms"]
    assert syn["stagename"] == "Stage" and syn["closedate"] == "Close Date" and syn["account.name"] == "Account Name"
    ship = frames[1][1]
    assert set(ship["Account Name"]) == {"Globex"} and "Weight (kg)" in ship.columns and frames[1][2] == "Acme Corp"


def test_api_names_and_bulk(monkeypatch):
    calls = install(monkeypatch)
    monkeypatch.setattr(S, "BULK_THRESHOLD", 10)
    frames, _ = S.load({"username": "u", "password": "p", "column_names": "API names"}, ["Opportunity"])
    df = frames[0][1]
    assert calls["bulk"] == 1 and {"StageName", "Account.Name", "CloseDate"} <= set(df.columns)
    assert df["Amount"].sum() > 0 and df["IsWon"].sum() == 15 and str(df["CloseDate"].dtype).startswith("datetime64")


@pytest.mark.parametrize("cfg,expect", [
    ({"username": "u", "password": "p", "security_token": "t", "domain": "https://acme.my.salesforce.com/"},
     {"username": "u", "password": "p", "security_token": "t", "domain": "acme.my"}),
    ({"auth_mode": "OAuth client credentials", "consumer_key": "ck", "consumer_secret": "cs", "domain": "acme.my.salesforce.com"},
     {"consumer_key": "ck", "consumer_secret": "cs", "domain": "acme.my"}),
    ({"auth_mode": "JWT bearer (certificate)", "username": "u", "consumer_key": "ck", "private_key": "PEM", "domain": "test"},
     {"username": "u", "consumer_key": "ck", "privatekey": "PEM", "domain": "test"}),
    ({"auth_mode": "Session ID / access token", "instance_url": "https://acme.my.salesforce.com/", "access_token": "00D!x"},
     {"instance_url": "https://acme.my.salesforce.com", "session_id": "00D!x"}),
])
def test_sign_in_methods(monkeypatch, cfg, expect):
    calls = install(monkeypatch)
    S.connect(cfg)
    assert calls["init"][-1] == expect


def test_client_credentials_needs_my_domain(monkeypatch):
    install(monkeypatch)
    with pytest.raises(ValueError, match="My Domain"):
        S.connect({"auth_mode": "OAuth client credentials", "consumer_key": "a", "consumer_secret": "b"})


def test_env_settings_and_auto_connect(monkeypatch):
    calls = install(monkeypatch)
    for k in list(os.environ):
        if k.startswith("SF_"):
            monkeypatch.delenv(k)
    assert not S.env_configured()
    with pytest.raises(ValueError, match=".env"):
        S.connect({"auth_mode": "Use server .env settings"})
    monkeypatch.setenv("SF_USERNAME", "env@acme.com")
    monkeypatch.setenv("SF_PASSWORD", "pw")
    monkeypatch.setenv("SF_SECURITY_TOKEN", "tok")
    monkeypatch.setenv("SF_OBJECTS", "opportunity, Shipment__c, Nope")
    assert S.env_configured()
    S.connect({"auth_mode": "Use server .env settings"})
    assert calls["init"][-1]["username"] == "env@acme.com"
    assert S.default_objects({"auth_mode": "Use server .env settings"}) == ["Opportunity", "Shipment__c"]
    from app import connmgr, store
    conn = connmgr.seed_salesforce_from_env()
    assert conn and conn["name"] == "Salesforce — Acme Corp" and [o["name"] for o in conn["objects"]] == ["Opportunity", "Shipment__c"]
    saved = store.get_connection(conn["id"], with_config=True)
    assert saved["config"] == {"auth_mode": "Use server .env settings"}                   # no secrets stored
    assert connmgr.seed_salesforce_from_env() is None                                     # only once
    st = connmgr.load_connection(saved)
    assert st["state"] == "ready" and st["tables"] == 2

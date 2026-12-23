"""A small fake Salesforce org (describe, SOQL, Bulk 2.0, record counts) used by the tests."""
import random
import re

ACCOUNTS = [("001A", "Globex"), ("001B", "Initech"), ("001C", "Umbrella")]
STAGES = ["Prospecting", "Negotiation", "Closed Won", "Closed Lost"]


def _opps(n):
    rnd = random.Random(1)
    out = []
    for i in range(n):
        acc = ACCOUNTS[i % 3]
        out.append({"attributes": {"type": "Opportunity"}, "Id": f"006{i:05d}", "Name": f"Deal {i}", "StageName": STAGES[i % 4],
                    "Amount": float(1000 + rnd.randint(0, 9000)), "CloseDate": f"2025-{1 + i % 12:02d}-15", "IsWon": i % 4 == 2,
                    "AccountId": acc[0], "Account": {"attributes": {"type": "Account"}, "Name": acc[1]},
                    "OwnerId": "005X", "Owner": {"attributes": {"type": "User"}, "Name": "Monalisa"},
                    "CreatedDate": f"2025-{1 + i % 12:02d}-01T10:00:00.000+0000"})
    return out


FIELDS = {
    "Opportunity": [("Id", "id", "Opportunity ID", None), ("Name", "string", "Opportunity Name", None), ("StageName", "picklist", "Stage", None),
                    ("Amount", "currency", "Amount", None), ("CloseDate", "date", "Close Date", None), ("IsWon", "boolean", "Won", None),
                    ("AccountId", "reference", "Account ID", "Account"), ("OwnerId", "reference", "Owner ID", "Owner"),
                    ("CreatedDate", "datetime", "Created Date", None), ("SystemModstamp", "datetime", "System Modstamp", None),
                    ("Description", "textarea", "Description", None)],
    "Account": [("Id", "id", "Account ID", None), ("Name", "string", "Account Name", None), ("AnnualRevenue", "currency", "Annual Revenue", None),
                ("BillingAddress", "address", "Billing Address", None), ("BillingCity", "string", "Billing City", None)],
    "Shipment__c": [("Id", "id", "Record ID", None), ("Name", "string", "Shipment Name", None), ("Weight_kg__c", "double", "Weight (kg)", None),
                    ("Account__c", "reference", "Account", "Account__r")],
}
DATA = {"Opportunity": _opps(60),
        "Account": [{"attributes": {}, "Id": i, "Name": n, "AnnualRevenue": 1e6 * (k + 1), "BillingCity": "Kolkata"} for k, (i, n) in enumerate(ACCOUNTS)],
        "Shipment__c": [{"attributes": {}, "Id": f"a01{i}", "Name": f"SH-{i}", "Weight_kg__c": 10.5 * i,
                         "Account__c": "001A", "Account__r": {"attributes": {}, "Name": "Globex"}} for i in range(30)]}
CALLS = {"bulk": 0, "init": []}


class _Obj:
    def __init__(self, name):
        self.name = name

    def describe(self):
        return {"fields": [{"name": n, "type": t, "label": l, "relationshipName": r} for n, t, l, r in FIELDS[self.name]]}


class _Bulk2Obj:
    def __init__(self, name):
        self.name = name

    def query(self, soql, max_records=50000):
        CALLS["bulk"] += 1
        cols = [c.strip() for c in re.match(r"SELECT (.*) FROM", soql).group(1).split(",")]
        import csv
        import io
        from app.salesforce import _flatten
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(cols)
        for rec in DATA[self.name]:
            f = _flatten(rec)
            w.writerow([f.get(c, "") for c in cols])
        yield buf.getvalue()


class _Bulk2:
    def __getattr__(self, name):
        return _Bulk2Obj(name)


class FakeSF:
    def __init__(self, **kw):
        CALLS["init"].append(kw)
        self.sf_instance, self.sf_version, self.headers = "acme.my.salesforce.com", "59.0", {}
        self.base_url = "https://acme.my.salesforce.com/services/data/v59.0/"
        self.bulk2 = _Bulk2()
        self.session = type("S", (), {"get": lambda *_a, **_k: type("R", (), {"json": lambda _s: [{"version": "59.0"}, {"version": "62.0"}]})()})()

    def __getattr__(self, name):
        if name in FIELDS:
            return _Obj(name)
        raise AttributeError(name)

    def describe(self):
        return {"sobjects": [
            {"name": "Account", "label": "Account", "queryable": True, "layoutable": True, "custom": False},
            {"name": "Opportunity", "label": "Opportunity", "queryable": True, "layoutable": True, "custom": False},
            {"name": "Shipment__c", "label": "Shipment", "queryable": True, "layoutable": True, "custom": True},
            {"name": "AccountHistory", "label": "Account History", "queryable": True, "layoutable": False},
            {"name": "OpportunityShare", "label": "Opportunity Share", "queryable": True, "layoutable": False}]}

    def restful(self, path, params=None):
        return {"sObjects": [{"name": n, "count": len(DATA.get(n, []))} for n in params["sObjects"].split(",")]}

    def query(self, soql):
        if soql.startswith("SELECT COUNT() FROM"):
            return {"totalSize": len(DATA[soql.split()[-1]]), "records": []}
        if "FROM Organization" in soql:
            return {"records": [{"Name": "Acme Corp", "OrganizationType": "Enterprise Edition", "IsSandbox": False}]}
        raise ValueError(soql)

    def query_all_iter(self, soql):
        name = re.search(r"FROM (\w+)", soql).group(1)
        assert "SystemModstamp" not in soql and "BillingAddress" not in soql
        yield from DATA[name]


def install(monkeypatch):
    import simple_salesforce
    monkeypatch.setattr(simple_salesforce, "Salesforce", FakeSF)
    from app import salesforce
    salesforce._REFUSED.clear()
    CALLS["bulk"] = 0
    CALLS["init"].clear()
    return CALLS

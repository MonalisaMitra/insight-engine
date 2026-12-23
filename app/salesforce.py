"""Salesforce connector — works with any org, no code changes and no AI help needed.

Built on:  pip install simple-salesforce python-dotenv pandas

How it adapts to any org
  * Sign-in: in the browser ("Sign in with Salesforce", see oauth_connect.py), or username + password + security token, OAuth client-credentials (Connected App),
    JWT bearer (Connected App + certificate), or an existing session / access token.
    Credentials come from the Connection Wizard or from a .env file (see .env.example).
  * Discovery: every queryable standard and custom object is found with describe() — nothing is hard-coded.
  * Fields: every field of the object is read; lookups are expanded to the related record's name
    (AccountId -> "Account Name", OwnerId -> "Owner Name"); dates, numbers and checkboxes get proper types.
  * Columns use the org's own field labels ("Close Date", "Stage", "Annual Revenue"), and every API name is
    registered as a synonym, so both "CloseDate" and "close date" work in questions.
  * Volume: REST paging for normal objects, Bulk API 2.0 automatically for large ones.

Command line (uses .env):
  python -m app.salesforce check                       # test the sign-in
  python -m app.salesforce objects                     # list objects with record counts
  python -m app.salesforce export Account Opportunity --out exports --format csv
"""
from __future__ import annotations

import io
import logging
import os
import re
from urllib.parse import urlparse

import pandas as pd

try:  # python-dotenv: load .env from the project root (and the working directory)
    from dotenv import load_dotenv

    load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env"))
    load_dotenv()
except ImportError:  # pragma: no cover
    pass

log = logging.getLogger("insight-engine")
ROW_LIMIT = int(os.environ.get("IE_ROW_LIMIT", 200_000))
BULK_THRESHOLD = int(os.environ.get("SF_BULK_THRESHOLD", 25_000))
AUTH_MODES = ["Sign in with Salesforce", "Username + password + token", "OAuth client credentials", "JWT bearer (certificate)",
              "Session ID / access token", "Use server .env settings"]

COMMON = ["Opportunity", "Account", "Lead", "Case", "Contact", "Campaign", "OpportunityLineItem", "Order", "OrderItem",
          "Product2", "Quote", "Contract", "Task", "Event", "User", "Asset", "Pricebook2", "PricebookEntry", "CampaignMember"]
RECOMMENDED = {"Opportunity", "Account", "Lead", "Case", "Campaign", "Order"}     # preselected in the wizard when they hold records
SKIP = re.compile(r"(History|Share|Feed|ChangeEvent|__Tag|__mdt|__x|__e|__b|__hd|__dlm|__dll|__chn|Event$|EventStore|"
                  r"Relation$|Status$|Permission|Setup|Apex|Auth|Login|Metadata|Package|Component|Definition|Settings|"
                  r"Template$|Token|^Fsl|^Lightning|^Platform|^Process|^Flow|^Data[A-Z]|^Content|^Event[A-Z])")
SYSTEM_FIELDS = {"IsDeleted", "SystemModstamp", "LastViewedDate", "LastReferencedDate", "LastActivityDate", "PhotoUrl",
                 "Jigsaw", "JigsawCompanyId", "JigsawContactId", "CleanStatus", "MasterRecordId", "ConnectionReceivedId",
                 "ConnectionSentId", "LastModifiedById", "EmailBouncedReason", "EmailBouncedDate", "IsPriceEnabled"}
# lookups to these objects show another field, because they have no "Name"
NAME_FIELDS = {"Case": "CaseNumber", "Contract": "ContractNumber", "Solution": "SolutionName", "Task": "Subject", "Event": "Subject",
               "WorkOrder": "WorkOrderNumber", "WorkOrderLineItem": "LineItemNumber", "ServiceAppointment": "AppointmentNumber", "Idea": "Title"}
SKIP_TYPES = {"address", "location", "base64", "encryptedstring", "complexvalue", "anyType"}
NUMBER_TYPES = {"currency", "double", "percent", "int", "long"}
DATE_TYPES = {"date", "datetime"}


# ------------------------------------------------------------------ configuration
def _env(*names, default=""):
    for n in names:
        v = os.environ.get(n)
        if v not in (None, ""):
            return v
    return default


def env_config() -> dict:
    """Connection settings from environment variables / .env."""
    c = {"username": _env("SF_USERNAME", "SALESFORCE_USERNAME"), "password": _env("SF_PASSWORD", "SALESFORCE_PASSWORD"),
         "security_token": _env("SF_SECURITY_TOKEN", "SF_TOKEN", "SALESFORCE_SECURITY_TOKEN"),
         "domain": _env("SF_DOMAIN", "SALESFORCE_DOMAIN", default="login"),
         "consumer_key": _env("SF_CONSUMER_KEY", "SF_CLIENT_ID"), "consumer_secret": _env("SF_CONSUMER_SECRET", "SF_CLIENT_SECRET"),
         "private_key": _env("SF_PRIVATE_KEY"), "private_key_file": _env("SF_PRIVATE_KEY_FILE"),
         "instance_url": _env("SF_INSTANCE_URL"), "access_token": _env("SF_ACCESS_TOKEN", "SF_SESSION_ID"),
         "api_version": _env("SF_API_VERSION"), "objects": _env("SF_OBJECTS"), "column_names": _env("SF_COLUMN_NAMES", default="Field labels")}
    return {k: v for k, v in c.items() if v}


def env_configured() -> bool:
    c = env_config()
    return bool((c.get("username") and (c.get("password") or c.get("private_key") or c.get("private_key_file")))
                or (c.get("consumer_key") and c.get("consumer_secret")) or (c.get("instance_url") and c.get("access_token")))


def _domain(d: str | None) -> str:
    """Accepts login / test / acme.my / acme.my.salesforce.com / https://acme.my.salesforce.com."""
    d = (d or "login").strip()
    if "://" in d:
        d = urlparse(d).netloc
    d = d.rstrip("/")
    return d[: -len(".salesforce.com")] if d.endswith(".salesforce.com") else d


def _mode(c: dict) -> str:
    m = c.get("auth_mode") or ""
    if m.startswith("Sign in"):
        return "browser"
    if m.startswith("Use server"):
        return "env"
    if m.startswith("OAuth") or (not m and c.get("consumer_key") and c.get("consumer_secret") and not c.get("username")):
        return "client_credentials"
    if m.startswith("JWT") or (not m and c.get("consumer_key") and (c.get("private_key") or c.get("private_key_file"))):
        return "jwt"
    if m.startswith("Session") or (not m and c.get("instance_url") and c.get("access_token")):
        return "session"
    return "password"


def connect(c: dict | None = None):
    """Returns a simple_salesforce.Salesforce for any of the supported sign-in methods."""
    from simple_salesforce import Salesforce

    c = dict(c or {})
    mode = _mode(c)
    if mode == "env" or not c:
        if not env_configured():
            raise ValueError("No Salesforce settings found in the server environment (.env). See .env.example.")
        c = {**env_config(), **{k: v for k, v in c.items() if k in ("api_version", "column_names", "objects") and v}}
        mode = _mode(c)
    kw = {"domain": _domain(c.get("domain"))}
    if c.get("api_version"):
        kw["version"] = str(c["api_version"]).lstrip("v")
    if mode == "browser":
        from . import oauth_connect
        t = oauth_connect.access(c.get("oauth_ref"), "salesforce")
        sf = Salesforce(instance_url=t["instance_url"], session_id=t["access_token"], **{k: v for k, v in kw.items() if k == "version"})
        if sf.session.get(f"{t['instance_url']}/services/data/v{sf.sf_version}/limits", headers=sf.headers, timeout=30).status_code == 401:
            t = oauth_connect.access(c.get("oauth_ref"), "salesforce", force=True)      # the org ended the session early
            sf = Salesforce(instance_url=t["instance_url"], session_id=t["access_token"], **{k: v for k, v in kw.items() if k == "version"})
    elif mode == "session":
        sf = Salesforce(instance_url=c["instance_url"].rstrip("/"), session_id=c["access_token"], **{k: v for k, v in kw.items() if k == "version"})
    elif mode == "client_credentials":
        if kw["domain"] in ("login", "test"):
            raise ValueError("OAuth client credentials needs your My Domain, e.g. 'acme.my' or https://acme.my.salesforce.com")
        sf = Salesforce(consumer_key=c["consumer_key"], consumer_secret=c["consumer_secret"], **kw)
    elif mode == "jwt":
        pk = {"privatekey": c["private_key"]} if c.get("private_key") else {"privatekey_file": c["private_key_file"]}
        sf = Salesforce(username=c["username"], consumer_key=c["consumer_key"], **pk, **kw)
    else:
        if not c.get("username") or not c.get("password"):
            raise ValueError("Please fill in: Username, Password (and Security token unless your IP is trusted)")
        try:
            sf = Salesforce(username=c["username"], password=c["password"], security_token=c.get("security_token") or "", **kw)
        except Exception as e:  # noqa: BLE001
            raise ValueError(_login_help(e)) from None
    if not c.get("api_version"):
        _use_latest_api(sf)
    return sf


def _login_help(e: Exception) -> str:
    msg = str(getattr(e, "message", None) or e)
    if re.search(r"soap api login|login\(\)|INVALID_OPERATION", msg, re.I):
        return "This org has switched off username and password sign-in for apps. Use Sign in with Salesforce instead."
    if "INVALID_LOGIN" in msg or "Invalid username" in msg:
        return ("Salesforce rejected the username, password or security token. Many orgs no longer allow this method, "
                "so Sign in with Salesforce is the better choice.")
    return msg[:300]


def _use_latest_api(sf):
    """Switch to the newest REST API version the org supports (orgs differ by release)."""
    try:
        versions = sf.session.get(f"https://{sf.sf_instance}/services/data/", headers=sf.headers, timeout=30).json()
        latest = max(versions, key=lambda v: float(v["version"]))["version"]
        if float(latest) > float(sf.sf_version):
            sf.sf_version = latest
            sf.base_url = f"https://{sf.sf_instance}/services/data/v{latest}/"
            for attr in ("bulk_url", "bulk2_url", "metadata_url", "tooling_url", "apex_url", "oauth2_url"):
                if hasattr(sf, attr):
                    setattr(sf, attr, re.sub(r"/v\d+\.\d+/", f"/v{latest}/", getattr(sf, attr)))
    except Exception:  # noqa: BLE001 — keep the library default
        pass


# ------------------------------------------------------------------ discovery
def org_info(sf) -> dict:
    info = {"instance": sf.sf_instance, "api_version": sf.sf_version}
    try:
        org = sf.query("SELECT Id, Name, OrganizationType, IsSandbox FROM Organization LIMIT 1")["records"][0]
        info.update(org_name=org["Name"], edition=org.get("OrganizationType"), sandbox=org.get("IsSandbox"))
    except Exception:  # noqa: BLE001 — some users cannot read Organization
        pass
    return info


def record_counts(sf, names: list[str]) -> dict:
    out = {}
    for i in range(0, len(names), 100):
        try:
            r = sf.restful("limits/recordCount", params={"sObjects": ",".join(names[i:i + 100])})
            out.update({x["name"]: x["count"] for x in r.get("sObjects", [])})
        except Exception:  # noqa: BLE001
            break
    return out


def list_objects(c: dict) -> tuple[list[dict], dict]:
    sf = connect(c)
    objs = [o for o in sf.describe()["sobjects"]
            if o.get("queryable") and o.get("retrieveable", True) and not o.get("deprecatedAndHidden")
            and (o["name"] in COMMON or o.get("custom") or (o.get("layoutable") and not SKIP.search(o["name"])))
            and not (o.get("custom") and SKIP.search(o["name"]))]
    counts = record_counts(sf, [o["name"] for o in objs])
    objs.sort(key=lambda o: (COMMON.index(o["name"]) if o["name"] in COMMON else 99, not o.get("custom"), o["label"].lower()))
    out = []
    for o in objs:
        n = counts.get(o["name"])
        out.append({"name": o["name"], "kind": "custom object" if o.get("custom") else "object",
                    "detail": o["label"] + (f" · {n:,} records" if n is not None else ""), "rows": n,
                    **({"recommended": True} if o["name"] in RECOMMENDED and n != 0 else {})})
    return out, org_info(sf)


# ------------------------------------------------------------------ reading an object
def _plan(sf, name: str, friendly: bool) -> tuple[str, list[tuple[str, str, str]]]:
    """Builds the SOQL for an object and returns [(soql_path, column_name, sf_type)]."""
    desc = getattr(sf, name).describe()
    cols, rels = [], 0
    for f in desc["fields"]:
        fn, ft = f["name"], f["type"]
        if ft in SKIP_TYPES or fn in SYSTEM_FIELDS or (ft == "textarea" and f.get("extraTypeInfo") == "richtextarea"):
            continue
        if ft == "reference":
            rel = f.get("relationshipName")
            target = (f.get("referenceTo") or [""])
            name_field = NAME_FIELDS.get(target[0], "Name") if len(target) == 1 else "Name"
            if rel and rels < 35 and fn not in ("LastModifiedById",):
                base = re.sub(r"\s*ID$", "", f["label"], flags=re.I) or rel
                cols.append((f"{rel}.{name_field}", f"{base} Name" if friendly else f"{rel}.{name_field}", "string"))
                rels += 1
            if fn != "Id":
                continue
        cols.append((fn, f["label"] if friendly else fn, ft))
    # unique column names (two fields may share a label)
    seen, final = {}, []
    for path, col, ft in cols:
        if col in seen:
            col = f"{col} ({path})"
        seen[col] = 1
        final.append((path, col, ft))
    soql = f"SELECT {', '.join(p for p, _, _ in final)} FROM {name}"
    return soql, final


def _flatten(rec: dict, prefix="") -> dict:
    out = {}
    for k, v in rec.items():
        if k == "attributes":
            continue
        if isinstance(v, dict) and "attributes" in v:
            out.update(_flatten(v, f"{prefix}{k}."))
        else:
            out[f"{prefix}{k}"] = v
    return out


_REFUSED: dict[tuple[str, str], set] = {}


def _reason(e: Exception) -> str:
    """Salesforce's own explanation, without the long request address in front of it."""
    c = getattr(e, "content", None)
    if isinstance(c, list) and c and isinstance(c[0], dict):
        return f"{c[0].get('errorCode', '')}: {c[0].get('message', '')}".strip(": ")
    return str(e)


def _bad_column(e: Exception, soql: str, paths: list[str]) -> str | None:
    """Which selected column did Salesforce refuse? It gives a position in the query and usually a name."""
    msg = _reason(e)
    m = re.search(r"Row:1:Column:(\d+)", msg)
    if m:
        at, pos = int(m.group(1)) - 1, len("SELECT ")
        for p in paths:
            if pos <= at < pos + len(p):
                return p
            pos += len(p) + 2
    for name in re.findall(r"'([\w.]+)'", msg):
        for p in paths:
            if p.lower() == name.lower() or p.split(".")[0].lower() == name.lower():
                return p
    return None


def _read(sf, name: str, cols: list, limit: int, total: int | None) -> tuple[pd.DataFrame, list]:
    """Reads the object, leaving out any column this org or user can't query instead of giving up on the whole object."""
    known = _REFUSED.setdefault((sf.sf_instance, name), set())      # found out on an earlier read
    cols = [c for c in cols if c[0] not in known] or cols
    first = None
    simpler = [lambda cs: [c for c in cs if "." not in c[0]], lambda cs: cs[:60], lambda cs: [c for c in cs if c[0] in ("Id", "Name")]]
    for _ in range(60):
        soql = f"SELECT {', '.join(p for p, _, _ in cols)} FROM {name}"
        try:
            if total and total > BULK_THRESHOLD and os.environ.get("SF_USE_BULK", "1") != "0":
                try:
                    return _bulk(sf, name, soql, limit), cols
                except Exception:  # noqa: BLE001 — Bulk API not enabled for this user/object: fall back to REST
                    pass
            return _rest(sf, soql + (f" LIMIT {limit}" if total is None or total > limit else ""), limit), cols
        except Exception as e:  # noqa: BLE001
            first = first or e
            if getattr(e, "status", 400) not in (400, 414, 431):
                raise
            bad = _bad_column(e, soql, [p for p, _, _ in cols])
            fewer = [c for c in cols if c[0] != bad] if bad else None
            while not fewer and simpler:
                fewer = simpler.pop(0)(cols)
                if len(fewer) == len(cols):
                    fewer = None
            if not fewer:
                raise first from None
            log.info("Salesforce %s: retrying without %s (%s)", name, bad or f"{len(cols) - len(fewer)} columns", _reason(e)[-160:].replace("\n", " "))
            if bad:
                known.add(bad)
            cols = fewer
    raise first


def _rest(sf, soql: str, limit: int) -> pd.DataFrame:
    rows = []
    for rec in sf.query_all_iter(soql):
        rows.append(_flatten(rec))
        if len(rows) >= limit:
            break
    return pd.DataFrame(rows)


def _bulk(sf, name: str, soql: str, limit: int) -> pd.DataFrame:
    parts = []
    for chunk in getattr(sf.bulk2, name).query(soql, max_records=min(limit, 50_000)):
        parts.append(pd.read_csv(io.StringIO(chunk), dtype=str, keep_default_na=False, na_values=[""]))
        if sum(len(p) for p in parts) >= limit:
            break
    return pd.concat(parts, ignore_index=True).head(limit) if parts else pd.DataFrame()


def read_object(sf, name: str, limit: int | None = None, friendly: bool = True) -> tuple[pd.DataFrame, dict]:
    """Reads one object; returns (dataframe, synonyms {term: column})."""
    limit = int(limit or ROW_LIMIT)
    _, cols = _plan(sf, name, friendly)
    total = None
    try:
        total = sf.query(f"SELECT COUNT() FROM {name}")["totalSize"]
    except Exception:  # noqa: BLE001 — COUNT() not supported on some objects
        pass
    df, cols = _read(sf, name, cols, limit, total)
    df = df.reindex(columns=[p for p, _, _ in cols])            # keep describe order, include all-null columns
    for path, _, ft in cols:
        if ft in NUMBER_TYPES:
            df[path] = pd.to_numeric(df[path], errors="coerce")
        elif ft in DATE_TYPES:
            df[path] = pd.to_datetime(df[path], errors="coerce", utc=(ft == "datetime"))
            if ft == "datetime":
                df[path] = df[path].dt.tz_localize(None)
        elif ft == "boolean":
            df[path] = df[path].map(lambda v: v if isinstance(v, bool) or v is None else str(v).lower() == "true")
    df = df.dropna(axis=1, how="all") if len(df) else df
    rename = {p: c for p, c, _ in cols if p in df.columns}
    syn = {}
    for path, col, _ in cols:
        if path not in df.columns:
            continue
        for term in {path, path.replace(".", " "), re.sub(r"__c$", "", path).replace("_", " "),
                     re.sub(r"(?<!^)(?=[A-Z])", " ", path.split(".")[0]).replace("_", " ")}:
            t = term.strip().lower()
            if t and t != col.lower():
                syn.setdefault(t, col)
    df = df.rename(columns=rename)
    return df, syn


def load(c: dict, objects: list, limit: int | None = None) -> tuple[list, list]:
    sf = connect(c)
    friendly = (c.get("column_names") or env_config().get("column_names") or "Field labels").startswith("Field")
    label = org_info(sf).get("org_name") or "Salesforce"
    frames, warns = [], []
    for o in objects:
        name = o if isinstance(o, str) else o["name"]
        try:
            df, syn = read_object(sf, name, limit, friendly)
            df.attrs["ie_synonyms"] = syn
            frames.append((name, df, label, "object"))
        except Exception as e:  # noqa: BLE001
            why = re.sub(r"\s+", " ", _reason(e))
            log.warning("Salesforce %s could not be read: %s", name, why[-600:])
            warns.append(f"'{name}' skipped: {why[-200:]}")
    if objects and not frames:
        raise ValueError("Signed in to Salesforce, but nothing could be read. " + " ".join(warns)[:350])
    return frames, warns


def default_objects(c: dict | None = None, max_n: int = 8) -> list[str]:
    """For auto-connect: SF_OBJECTS if set ('*' = every object with data), else the common objects that hold records."""
    wanted = (c or {}).get("objects") or env_config().get("objects") or ""
    objs, _ = list_objects(c or {})
    if wanted.strip() == "*":
        return [o["name"] for o in objs if o.get("rows")]
    if wanted:
        names = {o["name"].lower(): o["name"] for o in objs}
        return [names[w.strip().lower()] for w in wanted.split(",") if w.strip().lower() in names]
    return [o["name"] for o in objs if o["name"] in COMMON and (o.get("rows") or 0) > 0][:max_n]


# ------------------------------------------------------------------ command line
def _cli():
    import argparse

    ap = argparse.ArgumentParser(prog="python -m app.salesforce", description="Salesforce connector (reads .env)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check", help="test the sign-in")
    sub.add_parser("objects", help="list queryable objects with record counts")
    ex = sub.add_parser("export", help="export objects to files")
    ex.add_argument("objects", nargs="*", help="object API names (default: SF_OBJECTS or common objects)")
    ex.add_argument("--out", default="exports")
    ex.add_argument("--format", choices=["csv", "parquet", "xlsx"], default="csv")
    ex.add_argument("--limit", type=int, default=ROW_LIMIT)
    ex.add_argument("--api-names", action="store_true", help="use API names instead of field labels as column names")
    a = ap.parse_args()
    if a.cmd == "check":
        sf = connect({})
        print("Connected:", org_info(sf))
    elif a.cmd == "objects":
        objs, info = list_objects({})
        print(f"{info.get('org_name', info['instance'])} — {len(objs)} objects (API v{info['api_version']})")
        for o in objs:
            print(f"  {o['name']:<40} {o['detail']}")
    else:
        sf = connect({})
        names = a.objects or default_objects({})
        os.makedirs(a.out, exist_ok=True)
        for n in names:
            df, _ = read_object(sf, n, a.limit, friendly=not a.api_names)
            path = os.path.join(a.out, f"{n}.{a.format}")
            {"csv": lambda: df.to_csv(path, index=False), "parquet": lambda: df.to_parquet(path, index=False),
             "xlsx": lambda: df.to_excel(path, index=False)}[a.format]()
            print(f"  {n:<30} {len(df):>8,} rows  {df.shape[1]:>3} columns -> {path}")


if __name__ == "__main__":
    _cli()

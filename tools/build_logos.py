"""Vendor connector logos into static/logos/<type_id>.svg from Simple Icons (CC0), Devicon (MIT) and gilbarbara/logos (CC0).

npm pack simple-icons devicon @iconify-json/logos, unpack to /tmp/si, /tmp/dv, /tmp/lg."""
import json, os, re, sys
SI = "/tmp/si/package"; DV = "/tmp/dv/package/icons"; OUT = sys.argv[1]
os.makedirs(OUT, exist_ok=True)
data = json.load(open(f"{SI}/data/simple-icons.json"))
data = data if isinstance(data, list) else data["icons"]
def slug(t):
    return t.get("slug") or re.sub(r"[^a-z0-9]", "", t["title"].lower().replace("+", "plus").replace(".", "dot").replace("&", "and"))
hexes = {slug(t): t["hex"] for t in data}

def si(name):
    s = open(f"{SI}/icons/{name}.svg").read()
    return s.replace("<svg ", f'<svg fill="#{hexes[name]}" ', 1)

def dv(name, variant="original"):
    return open(f"{DV}/{name}/{name}-{variant}.svg").read()

G = lambda body, c: f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="{c}" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">{body}</svg>'
DOC = '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6"/>'
generic = {
    "excel": G(DOC + '<path d="M8 12l5 6M13 12l-5 6"/>', "#1d6f42"),
    "csv": G(DOC + '<path d="M8 13h8M8 17h8M12 11v8"/>', "#475569"),
    "pdf": G(DOC + '<path d="M8 15h8M8 18h5"/>', "#d93025"),
    "folder": G('<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>', "#c99400"),
    "web": G('<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3a14 14 0 0 1 0 18M12 3a14 14 0 0 0 0 18"/>', "#2563eb"),
    "sql_url": G('<ellipse cx="12" cy="5" rx="8" ry="3"/><path d="M4 5v14c0 1.7 3.6 3 8 3s8-1.3 8-3V5M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3"/>', "#6b7280"),
    "rest_api": G('<path d="M8 6l-6 6 6 6M16 6l6 6-6 6M14 4l-4 16"/>', "#6b7280"),
}
M = {
    "mysql": ("dv", "mysql"), "postgresql": ("dv", "postgresql"), "mssql": ("dv", "microsoftsqlserver"), "oracle": ("dv", "oracle"),
    "rds_mysql": ("dv", "amazonwebservices"), "aurora_mysql": ("dv", "amazonwebservices"), "redshift": ("dv", "amazonwebservices"),
    "athena": ("dv", "amazonwebservices"), "s3": ("dv", "amazonwebservices"), "s3_deprecated": ("dv", "amazonwebservices"),
    "sqlite": ("dv", "sqlite"), "xml": ("dv", "xml"), "salesforce": ("dv", "salesforce"), "sf_data_cloud": ("dv", "salesforce"),
    "mci": ("dv", "salesforce"), "mariadb": ("dv", "mariadb"), "mongodb_bi": ("dv", "mongodb"), "mongodb_sql": ("dv", "mongodb"),
    "azure_sql": ("dv", "azuresqldatabase"), "azure_synapse": ("dv", "azure"), "adls": ("dv", "azure"),
    "clickhouse": ("dv", "clickhouse"), "duckdb": ("dv", "duckdb"), "spark_sql": ("dv", "apachespark"), "impala": ("dv", "apache"),
    "parquet": ("si", "apacheparquet"), "alibaba_adb_mysql": ("si", "alibabacloud"), "alibaba_dla": ("si", "alibabacloud"),
    "singlestore": ("si", "singlestore"), "cloud_sql": ("si", "googlecloud"), "snowflake": ("si", "snowflake"),
    "databricks": ("si", "databricks"), "bigquery": ("si", "googlebigquery"), "bigquery_jdbc": ("si", "googlebigquery"),
    "teradata": ("si", "teradata"), "cloudera": ("si", "cloudera"), "presto": ("si", "presto"), "box": ("si", "box"),
    "dropbox": ("si", "dropbox"), "gdrive": ("si", "googledrive"), "looker": ("si", "looker"), "ga4": ("si", "googleanalytics"),
    "esri": ("si", "esri"), "foundry": ("si", "palantir"),
}
for k, (src, name) in M.items():
    svg = dv(name) if src == "dv" else si(name)
    open(f"{OUT}/{k}.svg", "w").write(svg)
LG = "/tmp/lg/package/icons.json"   # gilbarbara/logos via @iconify-json/logos (CC0)
if os.path.exists(LG):
    lg = json.load(open(LG))
    for k, name in {"tableau": "tableau-icon", "powerbi": "microsoft-power-bi", "sap_hana": "sap"}.items():
        ic = lg["icons"][name]
        w, h = ic.get("width", lg.get("width", 256)), ic.get("height", lg.get("height", 256))
        open(f"{OUT}/{k}.svg", "w").write(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}">{ic["body"]}</svg>')
for k, svg in generic.items():
    open(f"{OUT}/{k}.svg", "w").write(svg)
open(f"{OUT}/CREDITS.md", "w").write("Brand icons from Simple Icons (CC0-1.0, simpleicons.org), Devicon (MIT, devicon.dev) and gilbarbara/logos (CC0-1.0). "
    "All logos are trademarks of their owners and are used only to identify the connector. "
    "To add or replace a logo, drop <connector_id>.svg (or .png) in this folder.\n")
print(len(M) + len(generic), "logos")

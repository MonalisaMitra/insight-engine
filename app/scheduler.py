"""'Send on a schedule': re-runs saved questions and e-mails the answer (when SMTP is configured)."""
from __future__ import annotations

import html
import logging
import os
import smtplib
import threading
import time
import traceback
from datetime import datetime, timedelta
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from zoneinfo import ZoneInfo

from . import auth, connmgr, spaces, store
from .analytics.common import MARK, strip_marks

log = logging.getLogger("insight-engine")


def next_run(s: dict, after: float | None = None) -> float:
    tz = ZoneInfo(s.get("tz") or "Asia/Kolkata")
    now = datetime.fromtimestamp(after or time.time(), tz)
    h, m = int(s.get("hour") or 9), int(s.get("minute") or 0)
    freq = s.get("freq", "daily")
    if freq == "hourly":
        cand = now.replace(minute=m, second=0, microsecond=0)
        if cand <= now:
            cand += timedelta(hours=1)
        return cand.timestamp()
    cand = now.replace(hour=h, minute=m, second=0, microsecond=0)
    if freq == "daily":
        if cand <= now:
            cand += timedelta(days=1)
    elif freq == "weekly":
        wd = int(s.get("weekday") or 0)  # 0 = Monday
        cand += timedelta(days=(wd - cand.weekday()) % 7)
        if cand <= now:
            cand += timedelta(days=7)
    elif freq == "monthly":
        day = max(1, min(28, int(s.get("monthday") or 1)))
        cand = cand.replace(day=day)
        if cand <= now:
            y, mo = (cand.year + (cand.month // 12), cand.month % 12 + 1)
            cand = cand.replace(year=y, month=mo)
    return cand.timestamp()


def smtp_configured() -> bool:
    return bool(os.environ.get("SMTP_HOST"))


def _email_html(s, res) -> str:
    def md(t):
        import re
        t = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", html.escape(t or ""))
        return MARK.sub(lambda m: f"<b style='color:{'#23794A' if m.group(1) == 'good' else '#B9412B'}'>{m.group(2)}</b>", t)
    pulse = res.get("pulse") or {}
    kpis = "".join(f"<td style='padding:8px 14px;border:1px solid #e4e7ec;border-radius:8px'><div style='color:#5f6670;font-size:12px'>"
                   f"{html.escape(k['label'])}</div><div style='font-size:20px;font-weight:700'>{html.escape(str(k['value']))}</div></td>"
                   for k in (res.get("kpis") or [])[:4])
    summ = "".join(f"<p style='margin:0 0 6px'>{md(x)}</p>" for x in pulse.get("summary") or [])
    ins = "".join(f"<li>{md(x)}</li>" for x in (res.get("insights") or [])[:6])
    url = os.environ.get("IE_PUBLIC_URL", "")
    return f"""<div style='font-family:Segoe UI,Arial,sans-serif;color:#191919;max-width:680px'>
      <div style='color:#0f766e;font-weight:700'>Data Insights powered by Halsa · scheduled insight</div>
      <h2 style='margin:8px 0'>{html.escape(s['title'])}</h2>
      <div style='color:#5f6670;font-size:13px'>Question: “{html.escape(s['question'])}”</div>
      <p style='font-size:16px'>{md(res.get('headline'))}</p>
      <table style='border-spacing:8px'><tr>{kpis}</tr></table>
      {f"<div style='background:#eef5ff;border-radius:10px;padding:12px 14px;margin:10px 0'><b style='color:#4a5bd4;font-size:12px'>INSIGHTS SUMMARY</b>{summ}</div>" if summ else ""}
      {f"<ul>{ins}</ul>" if ins else ""}
      {f"<a href='{url}'>Open Data Insights</a>" if url else ""}</div>"""


def send_email(s: dict, res: dict):
    to = [r for r in s.get("recipients") or [] if "@" in r]
    if not to or not smtp_configured():
        return "saved (e-mail not configured)" if to else "saved"
    msg = MIMEMultipart("alternative")
    msg["Subject"] = f"[Insight] {s['title']}"
    msg["From"] = os.environ.get("SMTP_FROM") or os.environ.get("SMTP_USER", "insights@localhost")
    msg["To"] = ", ".join(to)
    msg.attach(MIMEText(strip_marks(res.get("headline", "")), "plain"))
    msg.attach(MIMEText(_email_html(s, res), "html"))
    port = int(os.environ.get("SMTP_PORT", 587))
    with smtplib.SMTP(os.environ["SMTP_HOST"], port, timeout=30) as smtp:
        if port != 25:
            smtp.starttls()
        if os.environ.get("SMTP_USER"):
            smtp.login(os.environ["SMTP_USER"], os.environ.get("SMTP_PASSWORD", ""))
        smtp.send_message(msg)
    return f"e-mailed to {len(to)} recipient(s)"


def _as_owner(s: dict):
    """A schedule sees exactly what its owner may see today, not what they could see when they made it."""
    owner, space = s.get("owner"), s.get("space") or spaces.ORG
    user = auth.get_user(owner) if owner and owner.startswith("u_") else None
    if owner and owner.startswith("u_") and (not user or user["status"] != "active"):
        raise PermissionError("the person who made this schedule no longer has an account")
    if space.startswith("w_") and not (owner and spaces.role_in(space, owner)):
        raise PermissionError("the person who made this schedule left the workspace")
    if space == spaces.ORG and owner and not user:
        raise PermissionError("this schedule has no owner any more")
    return spaces.acting_as(owner, space, user)


def run_schedule(sid: str, runner) -> dict:
    s = store.get_schedule(sid)
    if not s:
        return {}
    try:
        with _as_owner(s):
            connmgr.load_space(spaces.SHARED)
            connmgr.load_space(spaces.current())
            connmgr.touch(spaces.current())
            res = runner(s["question"], s.get("table_name"), s.get("scope") or None)
        status = "ok · " + send_email(s, res)
    except Exception as e:  # noqa: BLE001
        log.warning("schedule %s failed: %s", sid, traceback.format_exc())
        res, status = None, f"error · {e}"
    store.update_schedule(sid, last_run=time.time(), last_status=status, next_run=next_run(s),
                          **({"last_result": res} if res else {}))
    return {"status": status}


def start(runner):
    def loop():
        while True:
            try:
                now = time.time()
                for s in store.list_schedules():
                    if s["active"] and s.get("next_run") and s["next_run"] <= now:
                        run_schedule(s["id"], runner)
            except Exception:  # noqa: BLE001
                log.warning("scheduler loop: %s", traceback.format_exc())
            time.sleep(30)
    threading.Thread(target=loop, daemon=True).start()

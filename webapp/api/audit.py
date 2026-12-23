"""The activity log: who did what, when. Only ever added to - this module has no update or delete,
and main.py has no route that edits or removes an entry.

Entries are written inside the same database transaction as the change they describe, so a change
that is saved always has its entry and a change that fails leaves none. (Sign-ins, downloads and
uploads have no change to keep in step with, so they are written on their own.)
"""

from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import and_, select

from . import db

# action -> what an administrator sees in the filter. Order is the order shown.
ACTIONS = {
    "login": "Signed in",
    "login_failed": "Failed sign-in",
    "upload": "Uploaded a booklet",
    "edit": "Edited a row",
    "fill": "Filled several rows",
    "add_row": "Added a row",
    "review": "Marked a row reviewed",
    "unreview": "Un-marked a row as reviewed",
    "remove": "Removed a row",
    "restore": "Restored a row",
    "page_number": "Set a page number",
    "export_csv": "Downloaded the spreadsheet",
    "finish": "Marked a booklet finished",
    "reopen": "Reopened a finished booklet",
    "export_page_images": "Downloaded the page images",
    "account_added": "Account created",
    "password_reset": "Password reset",
    "admin_granted": "Made an administrator",
}

# The actions the per-person daily summary counts: the review work itself.
SUMMARY_ACTIONS = ("edit", "fill", "add_row", "review", "remove", "page_number")

MAX_PAGE = 500


def record(conn, action: str, *, user_id: Optional[int] = None, email: str = "", job_id: Optional[int] = None,
           record_id: Optional[int] = None, summary: str = "", details: Optional[dict] = None,
           ip: Optional[str] = None) -> None:
    """Adds one entry using `conn`, so it commits or rolls back with whatever else `conn` is doing."""
    if action not in ACTIONS:
        raise ValueError(f"unknown audit action {action!r}")
    if user_id is not None and not email:
        email = conn.execute(select(db.users.c.email).where(db.users.c.id == user_id)).scalar() or ""
    conn.execute(db.audit_log.insert().values(
        at=datetime.now(timezone.utc), user_id=user_id, email=email[:254], action=action, job_id=job_id,
        record_id=record_id, summary=summary, details=details, ip=ip))


def client_ip(request) -> Optional[str]:
    """The caller's address as the proxy in front of the API reports it (Cloudflare, then Caddy).
    Only as trustworthy as those proxies: shown for orientation, never used to allow or refuse anything."""
    if request is None:
        return None
    headers = getattr(request, "headers", None) or {}
    ip = headers.get("cf-connecting-ip") or (headers.get("x-forwarded-for") or "").split(",")[0].strip()
    if not ip:
        client = getattr(request, "client", None)
        ip = getattr(client, "host", None)
    return (ip or None) and ip[:64]


def row_label(name: str, page: str) -> str:
    return f"{name or '(no name)'}" + (f" (page {page})" if page else "")


def csv_safe(value):
    """A spreadsheet runs a cell that starts with = + - @ as a formula, and a failed sign-in's email is
    typed by anyone on the internet - so such a cell is stored as text (a leading apostrophe)."""
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


def as_utc_iso(dt: Optional[datetime]) -> Optional[str]:
    """The stored times are UTC without a zone mark; the browser needs the mark to show them in local time."""
    if dt is None:
        return None
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).isoformat()


def day_bounds(date_from: Optional[str], date_to: Optional[str], tz_offset_minutes: int = 0):
    """(start, end) in UTC for local calendar days date_from..date_to inclusive, either may be None.
    `tz_offset_minutes` is how far the viewer's clock is ahead of UTC (Lagos: 60)."""
    def parse(s):
        try:
            return datetime.strptime(s, "%Y-%m-%d")
        except (TypeError, ValueError):
            return None
    shift = timedelta(minutes=tz_offset_minutes)
    start, end = parse(date_from), parse(date_to)
    return (start - shift if start else None), ((end + timedelta(days=1) - shift) if end else None)


def _filters(user_id, action, job_id, start, end):
    t = db.audit_log.c
    conds = []
    if user_id is not None:
        conds.append(t.user_id == user_id)
    if action:
        conds.append(t.action == action)
    if job_id is not None:
        conds.append(t.job_id == job_id)
    if start is not None:
        conds.append(t.at >= start)
    if end is not None:
        conds.append(t.at < end)
    return and_(*conds) if conds else None


def _shape(r, names) -> dict:
    return {"id": r["id"], "at": as_utc_iso(r["at"]), "user_id": r["user_id"], "email": r["email"],
            "name": names.get(r["user_id"], ""), "action": r["action"], "label": ACTIONS.get(r["action"], r["action"]),
            "job_id": r["job_id"], "record_id": r["record_id"], "summary": r["summary"],
            "details": r["details"], "ip": r["ip"]}


def _names(conn) -> dict:
    return dict(conn.execute(select(db.users.c.id, db.users.c.full_name)).all())


def entries(conn, *, user_id=None, action=None, job_id=None, start=None, end=None,
            before_id: Optional[int] = None, limit: int = 100) -> dict:
    """Newest first. `before_id` continues from the last entry of the previous page."""
    limit = max(1, min(limit, MAX_PAGE))
    t = db.audit_log.c
    q = select(db.audit_log).order_by(t.id.desc()).limit(limit + 1)
    cond = _filters(user_id, action, job_id, start, end)
    if cond is not None:
        q = q.where(cond)
    if before_id is not None:
        q = q.where(t.id < before_id)
    rows = conn.execute(q).mappings().all()
    more = len(rows) > limit
    rows = rows[:limit]
    names = _names(conn)
    return {"entries": [_shape(r, names) for r in rows], "next_before_id": rows[-1]["id"] if more and rows else None}


def all_entries(conn, **filters):
    """Every matching entry, oldest first, for the CSV download."""
    t = db.audit_log.c
    q = select(db.audit_log).order_by(t.id.asc())
    cond = _filters(filters.get("user_id"), filters.get("action"), filters.get("job_id"),
                    filters.get("start"), filters.get("end"))
    if cond is not None:
        q = q.where(cond)
    names = _names(conn)
    for r in conn.execute(q).mappings():
        yield _shape(r, names)


def summary(conn, start: Optional[datetime], end: Optional[datetime], tz_offset_minutes: int = 0) -> dict:
    """Per person per local day: how many edits, fills, rows added, rows removed and page numbers set.
    Counts entries (one per change), so a row edited three times counts three."""
    t = db.audit_log.c
    q = select(t.at, t.user_id, t.action).where(t.action.in_(SUMMARY_ACTIONS), t.user_id.isnot(None))
    if start is not None:
        q = q.where(t.at >= start)
    if end is not None:
        q = q.where(t.at < end)
    shift = timedelta(minutes=tz_offset_minutes)
    grid: dict = defaultdict(lambda: dict.fromkeys(SUMMARY_ACTIONS, 0))
    for at, uid, action in conn.execute(q).all():
        local = (at if at.tzinfo is None else at.astimezone(timezone.utc).replace(tzinfo=None)) + shift
        grid[(local.strftime("%Y-%m-%d"), uid)][action] += 1
    names = _names(conn)
    people = [{"id": i, "name": n, "email": e} for i, n, e in
              conn.execute(select(db.users.c.id, db.users.c.full_name, db.users.c.email).order_by(db.users.c.full_name)).all()]
    rows = [{"day": day, "user_id": uid, "name": names.get(uid, ""), **counts}
            for (day, uid), counts in sorted(grid.items(), key=lambda kv: (kv[0][0], names.get(kv[0][1], "")), reverse=True)]
    return {"people": people, "rows": rows, "actions": list(SUMMARY_ACTIONS)}

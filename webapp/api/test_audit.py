"""Tests for the activity log an administrator reads: what is recorded, that it is only readable by an
administrator, that old and new values are right, and that it can only ever be added to.
Throwaway database only; every name below is invented.

    python -m webapp.api.test_audit
"""

import asyncio
import csv
import io
import shutil
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

from fastapi import HTTPException, UploadFile
from sqlalchemy import create_engine, select, text

from . import audit, db, main as api, security, seed_users
from .test_deploy import _Sandbox

_failures = []
FIELDS = ["name", "faculty", "department", "course", "degree", "grade", "distinction_notes", "year", "year_note",
          "page", "programme", "affiliated_institution", "country"]

ADMIN, REVIEWER = 1, 2


def check(label, got, want):
    if got != want:
        _failures.append(f"FAIL {label}: got {got!r}, want {want!r}")


def status_of(fn, *a, **kw):
    try:
        fn(*a, **kw)
    except HTTPException as e:
        return e.status_code
    return 200


def fake_request(ip="203.0.113.7", **headers):
    return SimpleNamespace(headers={k.replace("_", "-"): v for k, v in headers.items()},
                           client=SimpleNamespace(host=ip))


def setup(conn):
    conn.execute(db.users.update().where(db.users.c.id == ADMIN).values(
        email="boss@akowe.example", full_name="Ada Boss", is_admin=True, password_hash=security.hash_password("correct-horse-1")))
    conn.execute(db.users.insert().values(id=REVIEWER, email="tolu@akowe.example", full_name="Tolu Reviewer",
                                          is_admin=False, password_hash=security.hash_password("another-pass-2")))
    conn.execute(db.jobs.insert().values(id=1, university="LASU", year="2019", filenames=["a.pdf"],
                                         storage_prefix="jobs/1", uploaded_by=ADMIN, status="ready"))
    conn.execute(db.jobs.insert().values(id=2, university="OAU", year="2018", filenames=["b.pdf"],
                                         storage_prefix="jobs/2", uploaded_by=ADMIN, status="ready"))
    blank = {f: "" for f in FIELDS}
    for rid, name, grade in ((1, "ADEYEMI Olufemi", "2nd Class Upper"), (2, "Samuel", ""), (3, "OKAFOR Chidi", "First")):
        conn.execute(db.records.insert().values(
            id=rid, job_id=1, row_index=rid, **{**blank, "name": name, "grade": grade, "page": "45"},
            original_fields={**blank, "name": name, "grade": grade, "page": "45"}, confidence="low",
            flag_reason="", reviewed=False))


def log(**filters):
    with db.engine.begin() as conn:
        return audit.entries(conn, **filters)["entries"]


def actions():
    return [e["action"] for e in reversed(log(limit=500))]


def edit(rid, user=REVIEWER, **kw):
    return api.update_record(rid, api.RecordUpdate(**kw), user_id=user)


# ---- what is recorded ---------------------------------------------------------------------------

def test_sign_ins():
    with _Sandbox():
        with db.engine.begin() as conn:
            setup(conn)
        api.login(api.LoginBody(email="Boss@Akowe.example", password="correct-horse-1"), fake_request(cf_connecting_ip="198.51.100.4"))
        check("a successful sign-in is recorded, with the address the proxy reported", [(e["action"], e["user_id"], e["ip"]) for e in log()],
              [("login", ADMIN, "198.51.100.4")])
        check("a wrong password is refused", status_of(api.login, api.LoginBody(email="tolu@akowe.example", password="nope-nope-1"), fake_request()), 401)
        check("an unknown email is refused", status_of(api.login, api.LoginBody(email="intruder@evil.example", password="guess-guess-1"), fake_request()), 401)
        got = [(e["action"], e["user_id"], e["email"]) for e in log()][:2]
        check("both failures are recorded - the known account by id, the unknown one by the email typed",
              got, [("login_failed", None, "intruder@evil.example"), ("login_failed", REVIEWER, "tolu@akowe.example")])
        blob = repr(log())
        check("no password is ever stored", any(p in blob for p in ("correct-horse-1", "nope-nope-1", "guess-guess-1")), False)
        reply = api.login(api.LoginBody(email="tolu@akowe.example", password="another-pass-2"), fake_request())
        check("the sign-in reply says whether the person is an administrator", reply["is_admin"], False)
        check("...and for an administrator", api.login(api.LoginBody(email="boss@akowe.example", password="correct-horse-1"), fake_request())["is_admin"], True)
        check("an address is read from the forwarding header when there is no Cloudflare one",
              audit.client_ip(fake_request(x_forwarded_for="198.51.100.9, 10.0.0.1")), "198.51.100.9")
        check("...and from the connection when there is neither", audit.client_ip(fake_request(ip="192.0.2.5")), "192.0.2.5")


def test_uploads_and_downloads():
    real_auth = api._auth_header_or_query
    try:
        with _Sandbox():
            with db.engine.begin() as conn:
                setup(conn)
            asyncio.run(api.create_job("UNILAG", "2017", [UploadFile(file=io.BytesIO(b"%PDF-1"), filename="p1.pdf"),
                                                          UploadFile(file=io.BytesIO(b"%PDF-1"), filename="p2.pdf")],
                                       request=fake_request(), user_id=REVIEWER))
            up = log()[0]
            check("an upload is recorded with the booklet and its files", (up["action"], up["user_id"], up["details"]["files"], up["details"]["university"], up["details"]["year"]),
                  ("upload", REVIEWER, ["p1.pdf", "p2.pdf"], "UNILAG", "2017"))
            check("...against the new job", up["job_id"] is not None, True)
            api._auth_header_or_query = lambda request, token: REVIEWER
            api.export_job(1, request=fake_request(), token=None)
            e = log()[0]
            check("a CSV download is recorded with the number of rows", (e["action"], e["user_id"], e["job_id"], e["details"]["rows"]),
                  ("export_csv", REVIEWER, 1, 3))
            check("a download of a job that does not exist is not recorded", (status_of(api.export_job, 99, request=fake_request(), token=None), log()[0]["action"]),
                  (404, "export_csv"))
    finally:
        api._auth_header_or_query = real_auth


def test_row_changes():
    with _Sandbox():
        with db.engine.begin() as conn:
            setup(conn)
        edit(1, grade="Second Class Upper")
        e = log()[0]
        check("an edit records who, which row and the old and new value",
              (e["action"], e["user_id"], e["job_id"], e["record_id"], e["details"]["changes"]),
              ("edit", REVIEWER, 1, 1, [{"field": "grade", "old": "2nd Class Upper", "new": "Second Class Upper"}]))
        check("...and says so in words, naming the row", "grade" in e["summary"] and "ADEYEMI Olufemi" in e["summary"] and "page 45" in e["summary"], True)
        n = len(log())
        edit(1, grade="Second Class Upper")
        check("saving a value that is already there is not an event", len(log()), n)
        edit(2, name="Samuel Bello", grade="Pass")
        e = log()[0]
        check("one entry holds every field changed at once", [(c["field"], c["old"], c["new"]) for c in e["details"]["changes"]],
              [("name", "Samuel", "Samuel Bello"), ("grade", "", "Pass")])
        edit(3, reviewed=True)
        check("ticking reviewed", log()[0]["action"], "review")
        count = len(log())
        edit(3, reviewed=True)
        check("ticking it again changes nothing, so adds nothing", len(log()), count)
        edit(3, reviewed=False)
        check("unticking reviewed", (log()[0]["action"], len(log())), ("unreview", count + 1))
        edit(3, removed=True)
        edit(3, removed=False)
        check("removing and restoring", [e["action"] for e in log()][:2], ["restore", "remove"])
        before = len(log())
        edit(3, name="OKAFOR Chidi Jr", removed=True, reviewed=True)
        check("an edit, a review tick and a removal made together are three entries", [e["action"] for e in log()][:3], ["remove", "review", "edit"])
        check("...all attributed to the same person and row", {(e["user_id"], e["record_id"]) for e in log()[:3]}, {(REVIEWER, 3)})
        check("a failed save (no such row) leaves no entry", (status_of(edit, 999, name="x"), len(log())), (404, before + 3))
        check("a request that changes nothing is refused and leaves no entry", (status_of(api.update_record, 1, api.RecordUpdate(), user_id=REVIEWER), len(log())), (400, before + 3))
        check("entries read in the order they happened", [e["id"] for e in log()] , sorted([e["id"] for e in log()], reverse=True))


def test_page_number():
    with _Sandbox():
        with db.engine.begin() as conn:
            setup(conn)
            conn.execute(db.pages.insert().values(id=7, job_id=1, source_file="a.pdf", file_order=0, page_index=2,
                                                  printed_page="", page_status="uncertain"))
            conn.execute(db.records.update().where(db.records.c.id.in_([1, 2])).values(page_id=7, page=""))
        api.set_page_number(7, api.PageNumberUpdate(page="46"), user_id=REVIEWER)
        e = log()[0]
        check("a page number records the old and new value and how many rows moved",
              (e["action"], e["job_id"], e["details"]["was"], e["details"]["now"], e["details"]["rows"], e["details"]["where"]),
              ("page_number", 1, [""], "46", 2, "page 3 of a.pdf"))
        check("...in words", "46" in e["summary"] and "blank" in e["summary"] and "2 rows" in e["summary"], True)
        n = len(log())
        check("an invalid number or missing page records nothing", (status_of(api.set_page_number, 7, api.PageNumberUpdate(page="abc"), user_id=1),
                                                                    status_of(api.set_page_number, 99, api.PageNumberUpdate(page="5"), user_id=1), len(log())),
              (422, 404, n))


def test_entries_commit_or_vanish_with_the_change():
    with _Sandbox():
        with db.engine.begin() as conn:
            setup(conn)
        try:
            with db.engine.begin() as conn:
                audit.record(conn, "edit", user_id=REVIEWER, summary="x")
                raise RuntimeError("the change itself failed")
        except RuntimeError:
            pass
        check("an entry written inside a change that then fails is rolled back with it", log(), [])
        try:
            audit.record(None, "not-an-action")
            got = "accepted"
        except ValueError:
            got = "refused"
        check("an unknown action is refused rather than stored", got, "refused")


# ---- who may read it ----------------------------------------------------------------------------

def test_only_administrators_can_read_it():
    real_auth = api._auth_header_or_query
    try:
        with _Sandbox():
            with db.engine.begin() as conn:
                setup(conn)
            edit(1, name="ADEYEMI Olufemi Samuel")
            # the same dependency the routes use: call it as FastAPI would, after the token is turned into an id
            check("a reviewer is refused the log", status_of(security.require_admin, REVIEWER), 403)
            check("an administrator is let in", status_of(security.require_admin, ADMIN), 200)
            check("a person who no longer exists is refused", status_of(security.require_admin, 999), 403)
            for route in ("/admin/activity", "/admin/activity/summary", "/admin/activity/export"):
                r = next(r for r in api.app.routes if getattr(r, "path", None) == route)
                deps = [d.call for d in r.dependant.dependencies]
                needs_admin = security.current_admin_id in deps or route.endswith("export")
                check(f"{route} is guarded", needs_admin, True)
            api._auth_header_or_query = lambda request, token: REVIEWER
            check("the CSV download is refused to a reviewer even with a valid sign-in", status_of(api.admin_activity_export, fake_request(), token="t"), 403)
            api._auth_header_or_query = lambda request, token: ADMIN
            resp = api.admin_activity_export(fake_request(), token="t")
            body = asyncio.run(_read(resp))
            rows = list(csv.reader(io.StringIO(body)))
            check("an administrator gets the CSV, with a header and the entry", (rows[0][0], len(rows), rows[1][3]), ("time (UTC)", 2, "Edited a row"))
            with db.engine.begin() as conn:
                conn.execute(db.users.update().where(db.users.c.id == ADMIN).values(is_admin=False))
            check("taking the flag away stops access straight away, whatever token the person holds", status_of(security.require_admin, ADMIN), 403)
    finally:
        api._auth_header_or_query = real_auth


async def _read(resp):
    return b"".join([c if isinstance(c, bytes) else c.encode() async for c in resp.body_iterator]).decode()


def test_the_log_can_only_be_added_to():
    admin_routes = [r for r in api.app.routes if getattr(r, "path", "").startswith("/admin")]
    check("there are admin routes to look at", len(admin_routes) >= 3, True)
    check("every admin route only reads", sorted({m for r in admin_routes for m in r.methods if m not in ("HEAD", "OPTIONS")}), ["GET"])
    src = (Path(audit.__file__)).read_text(encoding="utf-8")
    check("nothing in audit.py updates or deletes an entry", [w for w in ("audit_log.update", "audit_log.delete", ".update(db.audit_log", ".delete(db.audit_log") if w in src], [])


def test_csv_cells_cannot_run_as_formulas():
    check("a cell that starts like a formula is made into text", [audit.csv_safe(v) for v in ("=HYPERLINK(1)", "+1", "-1", "@SUM(A1)", "plain", 5, "")],
          ["'=HYPERLINK(1)", "'+1", "'-1", "'@SUM(A1)", "plain", 5, ""])
    real = api._auth_header_or_query
    try:
        with _Sandbox():
            with db.engine.begin() as conn:
                setup(conn)
            check("a failed sign-in is refused", status_of(api.login, api.LoginBody(email="=cmd|' /C calc'!A0", password="x"), fake_request()), 401)
            api._auth_header_or_query = lambda request, token: ADMIN
            rows = list(csv.reader(io.StringIO(asyncio.run(_read(api.admin_activity_export(fake_request(), token="t"))))))
            check("the exported email cell is stored as text", rows[1][2], "'=cmd|' /c calc'!a0")
    finally:
        api._auth_header_or_query = real


# ---- reading it ---------------------------------------------------------------------------------

def _stamp(entry_id, when):
    with db.engine.begin() as conn:
        conn.execute(db.audit_log.update().where(db.audit_log.c.id == entry_id).values(at=when))


def test_filters_paging_and_the_daily_summary():
    from datetime import datetime
    with _Sandbox():
        with db.engine.begin() as conn:
            setup(conn)
            conn.execute(db.records.insert().values(
                id=10, job_id=2, row_index=1, **{f: "" for f in FIELDS}, original_fields={}, confidence="low", flag_reason="", reviewed=False))
        edit(1, grade="A", user=REVIEWER)      # id 1
        edit(2, grade="B", user=REVIEWER)      # id 2
        edit(3, reviewed=True, user=ADMIN)     # id 3
        edit(10, name="Zed", user=ADMIN)       # id 4, job 2
        edit(1, removed=True, user=REVIEWER)   # id 5
        _stamp(1, datetime(2026, 12, 16, 23, 30))   # 00:30 on the 17th in Lagos
        _stamp(2, datetime(2026, 12, 17, 9, 0))
        _stamp(3, datetime(2026, 12, 17, 10, 0))
        _stamp(4, datetime(2026, 12, 18, 8, 0))
        _stamp(5, datetime(2026, 12, 18, 9, 0))
        check("filter by person", [e["id"] for e in log(user_id=ADMIN)], [4, 3])
        check("filter by action", [e["id"] for e in log(action="edit")], [4, 2, 1])
        check("filter by job", [e["id"] for e in log(job_id=2)], [4])
        s, e = audit.day_bounds("2026-12-17", "2026-12-17", 0)
        check("filter by day (UTC)", sorted(x["id"] for x in log(start=s, end=e)), [2, 3])
        s, e = audit.day_bounds("2026-12-17", "2026-12-17", 60)
        check("...the same day in Lagos starts an hour earlier, so it takes in the late-night entry", sorted(x["id"] for x in log(start=s, end=e)), [1, 2, 3])
        check("filters combine", [x["id"] for x in log(user_id=REVIEWER, action="edit", start=s, end=e)], [2, 1])
        first = api.admin_activity(limit=2, admin_id=ADMIN)
        check("a page has the newest entries and says where to continue", ([x["id"] for x in first["entries"]], first["next_before_id"]), ([5, 4], 4))
        second = api.admin_activity(before=first["next_before_id"], limit=2, admin_id=ADMIN)
        check("the next page carries on without repeating", ([x["id"] for x in second["entries"]], second["next_before_id"]), ([3, 2], 2))
        last = api.admin_activity(before=2, limit=2, admin_id=ADMIN)
        check("the last page says there is no more", ([x["id"] for x in last["entries"]], last["next_before_id"]), ([1], None))
        check("the filter menu is sent with the entries", "page_number" in first["actions"], True)
        check("a page cannot be made huge", len(api.admin_activity(limit=10**6, admin_id=ADMIN)["entries"]), 5)
        check("garbage dates are ignored rather than crashing", len(api.admin_activity(date_from="nonsense", date_to="2026-99-99", admin_id=ADMIN)["entries"]), 5)

        summ = api.admin_activity_summary(date_from="2026-12-17", date_to="2026-12-18", tz_offset=60, admin_id=ADMIN)
        by = {(r["day"], r["name"]): r for r in summ["rows"]}
        check("the summary counts per person per local day",
              {k: (v["edit"], v["review"], v["remove"]) for k, v in by.items()},
              {("2026-12-17", "Tolu Reviewer"): (2, 0, 0), ("2026-12-17", "Ada Boss"): (0, 1, 0),
               ("2026-12-18", "Ada Boss"): (1, 0, 0), ("2026-12-18", "Tolu Reviewer"): (0, 0, 1)})
        check("the summary lists everyone for the person filter", sorted(p["name"] for p in summ["people"]), ["Ada Boss", "Tolu Reviewer"])
        utc = api.admin_activity_summary(date_from="2026-12-17", date_to="2026-12-17", tz_offset=0, admin_id=ADMIN)
        check("a range is respected", sorted((r["name"], r["edit"], r["review"]) for r in utc["rows"]), [("Ada Boss", 0, 1), ("Tolu Reviewer", 1, 0)])
        check("times are sent with a zone mark so the browser shows them in local time", log()[0]["at"].endswith("+00:00"), True)


# ---- accounts from the command line -------------------------------------------------------------

def test_account_commands():
    with _Sandbox():
        seed_users.add_user("New.Person@akowe.example", "New Person", False, password="long-enough-1")
        seed_users.add_user("new.person@akowe.example", "New Person", False, password="long-enough-2")
        with db.engine.begin() as conn:
            row = conn.execute(select(db.users.c.email, db.users.c.is_admin).where(db.users.c.email.like("new.person%"))).one()
        check("an account is created once, with the email lower-cased", tuple(row), ("new.person@akowe.example", False))
        check("promoting makes it an administrator", seed_users.promote("NEW.person@akowe.example"), True)
        check("promoting an unknown account says no", seed_users.promote("nobody@akowe.example"), False)
        seed_users.add_user("new.person@akowe.example", "New Person", False, password="long-enough-3")
        with db.engine.begin() as conn:
            check("resetting a password does not take the administrator flag away", conn.execute(
                select(db.users.c.is_admin).where(db.users.c.email == "new.person@akowe.example")).scalar(), True)
        check("promoting twice is harmless", seed_users.promote("new.person@akowe.example"), True)
        got = [(e["action"], e["user_id"], e["email"]) for e in reversed(log())]
        check("account changes are logged as coming from the command line, once each",
              got, [("account_added", None, seed_users.CLI), ("password_reset", None, seed_users.CLI),
                    ("admin_granted", None, seed_users.CLI), ("password_reset", None, seed_users.CLI)])
        blob = repr(log())
        check("no password is logged", any(p in blob for p in ("long-enough-1", "long-enough-2", "long-enough-3")), False)


def test_an_old_database_gets_the_table():
    tmp = Path(tempfile.mkdtemp())
    real = db.engine
    try:
        db.engine = create_engine(f"sqlite:///{tmp / 'old.db'}")
        with db.engine.begin() as conn:
            conn.execute(text("CREATE TABLE users (id INTEGER PRIMARY KEY, email TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL, "
                              "full_name TEXT NOT NULL DEFAULT '', is_admin BOOLEAN NOT NULL DEFAULT 0, created_at TIMESTAMP)"))
            conn.execute(text("INSERT INTO users (id, email, password_hash) VALUES (1, 'old@akowe.example', 'x')"))
        db.init_db()
        db.init_db()
        with db.engine.begin() as conn:
            audit.record(conn, "login", user_id=1, summary="x")
        check("a database from before the log gains the table and keeps its users", (len(log()), db.engine.connect().execute(text("SELECT COUNT(*) FROM users")).scalar()), (1, 1))
    finally:
        db.engine.dispose()
        db.engine = real
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    for t in (test_sign_ins, test_uploads_and_downloads, test_row_changes, test_page_number,
              test_entries_commit_or_vanish_with_the_change, test_only_administrators_can_read_it,
              test_the_log_can_only_be_added_to, test_csv_cells_cannot_run_as_formulas,
              test_filters_paging_and_the_daily_summary, test_account_commands, test_an_old_database_gets_the_table):
        t()
    if _failures:
        print("\n".join(_failures))
        print(f"{len(_failures)} FAILED")
        sys.exit(1)
    print("all activity-log tests passed")


if __name__ == "__main__":
    main()

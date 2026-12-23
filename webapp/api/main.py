"""The HTTP API the Next.js review screen talks to. Deployed as its own
container, separate from worker.py - a slow/stuck OCR job must
never be able to make the API (login, the review screen) unresponsive.
This process never does extraction work itself; POST /jobs only stores the
upload and queues a row for worker.py to pick up.
"""

import csv
import io
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from fastapi import Depends, FastAPI, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy import and_, case, func, select, text, update

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from pdf_extractor.parser import CANON_FIELDS  # noqa: E402

from . import audit, config, db, page_export, security, storage, xlsx  # noqa: E402

# The interactive API docs list every endpoint to anyone who can reach the server;
# useful on a laptop, not something to publish for a system holding student records.
_docs = {} if not config.is_production() else {"docs_url": None, "redoc_url": None, "openapi_url": None}
app = FastAPI(title="Akowe Extraction Review API", **_docs)
app.add_middleware(
    CORSMiddleware,
    allow_origins=config.CORS_ALLOW_ORIGINS,   # the review screen's exact address(es); see config.py
    allow_methods=["*"], allow_headers=["*"],
)


@app.get("/health")
def health():
    """For a load balancer's health check. Unauthenticated and reveals nothing but
    whether the API can reach its database."""
    try:
        with db.engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception:  # noqa: BLE001 - any failure to reach the database means the same thing
        raise HTTPException(503, "database unreachable")
    return {"ok": True}


@app.on_event("startup")
def _startup():
    db.init_db()


# ---- auth -------------------------------------------------------------

class LoginBody(BaseModel):
    email: str
    password: str


@app.post("/auth/login")
def login(body: LoginBody, request: Request):
    email = body.email.lower().strip()
    ip = audit.client_ip(request)
    with db.engine.begin() as conn:
        user = conn.execute(select(db.users).where(db.users.c.email == email)).mappings().first()
        if not user or not security.verify_password(body.password, user["password_hash"]):
            # Logged as a separate committed entry before the error goes back; never records the password.
            audit.record(conn, "login_failed", user_id=user["id"] if user else None, email=email,
                         summary=f"Failed sign-in for {email[:80]}"
                                 + ("" if user else " (no such account)"), ip=ip)
            failed = True
        else:
            audit.record(conn, "login", user_id=user["id"], email=user["email"],
                         summary=f"{user['full_name'] or user['email']} signed in", ip=ip)
            failed = False
    if failed:
        raise HTTPException(401, "Wrong email or password")
    return {"token": security.create_token(user["id"], user["email"]), "full_name": user["full_name"],
            "is_admin": bool(user["is_admin"])}


# ---- jobs ---------------------------------------------------------------

@app.get("/jobs")
def list_jobs(user_id: int = Depends(security.current_user_id)):
    """Every booklet, newest first, with what has been done to its sheet."""
    r = db.records.c

    def how_many(*conditions):
        return func.sum(case((and_(*conditions), 1), else_=0))

    with db.engine.begin() as conn:
        rows = conn.execute(select(db.jobs).order_by(db.jobs.c.uploaded_at.desc())).mappings().all()
        names = dict(conn.execute(select(db.users.c.id, db.users.c.full_name)).all())
        work = {w["job_id"]: w for w in conn.execute(select(
            r.job_id,
            how_many(r.edited.is_(True), r.added.is_(False), r.removed.is_(False)).label("rows_edited"),
            how_many(r.added.is_(True), r.removed.is_(False)).label("rows_added"),
            how_many(r.removed.is_(True), r.added.is_(False)).label("rows_removed"),
            func.max(r.updated_at).label("last_edit_at"),
        ).group_by(r.job_id)).mappings()}
    out = []
    for job in rows:
        done = work.get(job["id"], {})
        out.append(_shape_job(job, names) | {
            "rows_edited": done.get("rows_edited") or 0, "rows_added": done.get("rows_added") or 0,
            "rows_removed": done.get("rows_removed") or 0,
            "last_edit_at": audit.as_utc_iso(done.get("last_edit_at"))})
    return out


def _shape_job(job, names: dict) -> dict:
    """A job row for the browser: people by name, and times marked as UTC so it
    shows them in its own zone."""
    return dict(job) | {
        "uploaded_by_name": names.get(job["uploaded_by"], "?"),
        "finished_by_name": names.get(job["finished_by"], "") if job["finished_by"] else "",
        **{f: audit.as_utc_iso(job[f]) for f in ("uploaded_at", "processed_at", "finished_at", "heartbeat_at")}}


@app.post("/jobs")
async def create_job(university: str, year: str, files: list[UploadFile], request: Request,
                      user_id: int = Depends(security.current_user_id)):
    if not files:
        raise HTTPException(400, "At least one PDF is required")
    st = storage.get_storage()
    # The job is NOT queued yet: the worker polls every few seconds, and copying a large booklet
    # into storage takes longer than that, so a queued job whose files are not there yet gets
    # picked up and fails with NoSuchKey. It is queued only once every file is stored.
    with db.engine.begin() as conn:
        job_id = conn.execute(db.jobs.insert().values(
            university=university, year=year, filenames=[f.filename for f in files],
            storage_prefix="jobs/pending", status="uploading", uploaded_by=user_id,
        )).inserted_primary_key[0]
        # storage_prefix embeds the real job id once we have one
        conn.execute(update(db.jobs).where(db.jobs.c.id == job_id)
                     .values(storage_prefix=f"jobs/{job_id}"))
    stored = []
    try:
        for f in files:
            key = f"jobs/{job_id}/source/{f.filename}"
            st.put_bytes(key, await f.read())
            stored.append(key)
    except Exception:
        # Storing failed part-way: leave nothing behind for a worker to trip over.
        for key in stored:
            try:
                st.delete(key)
            except Exception:  # noqa: BLE001 - best effort; the job row is what matters
                pass
        with db.engine.begin() as conn:
            conn.execute(db.jobs.delete().where(db.jobs.c.id == job_id))
        raise
    with db.engine.begin() as conn:
        conn.execute(update(db.jobs).where(db.jobs.c.id == job_id).values(status="queued"))
        audit.record(conn, "upload", user_id=user_id, job_id=job_id,
                     summary=f"Uploaded {len(files)} file{'' if len(files) == 1 else 's'} for {university} {year}",
                     details={"university": university, "year": year, "files": [f.filename for f in files]},
                     ip=audit.client_ip(request))
    return {"id": job_id, "status": "queued"}


def _load_pages(conn, job_id: int):
    pages = [dict(p) for p in conn.execute(select(db.pages).where(db.pages.c.job_id == job_id)).mappings()]
    recs = conn.execute(select(db.records.c.id, db.records.c.page, db.records.c.page_id)
                         .where(db.records.c.job_id == job_id, db.records.c.removed.is_(False))).mappings().all()
    by_page: dict[int, list[dict]] = {}
    for r in recs:
        if r["page_id"] is not None:
            by_page.setdefault(r["page_id"], []).append(dict(r))
    return pages, by_page


@app.get("/jobs/{job_id}")
def get_job(job_id: int, user_id: int = Depends(security.current_user_id)):
    with db.engine.begin() as conn:
        job = conn.execute(select(db.jobs).where(db.jobs.c.id == job_id)).mappings().first()
        if not job:
            raise HTTPException(404, "Job not found")
        recs = conn.execute(select(db.records).where(db.records.c.job_id == job_id)
                             .order_by(db.records.c.row_index)).mappings().all()
        pages, by_page = _load_pages(conn, job_id)
        names = dict(conn.execute(select(db.users.c.id, db.users.c.full_name)).all())
    page_by_id = {p["id"]: p for p in pages}
    records = [_shape_record(r, page_by_id.get(r["page_id"])) for r in recs]
    return {"job": _shape_job(job, names), "records": records}


def _shape_record(row, page) -> dict:
    """A row plus its page's two images: the whole page, to show the booklet
    around the row, and the edge strip an uncertain page number is checked
    against. Both None for a job processed before page images were kept."""
    page = page or {}
    return dict(row) | {"page_image": page.get("image_key"), "pageno_image": page.get("number_image_key")}


def _auth_header_or_query(request: Request, token: Optional[str]) -> int:
    """Some browser navigations (a plain <a href> download link, an <img
    src>) can't attach an Authorization header - see /files and /export,
    both reachable either way: a normal API call with the header, or a
    direct link/tag with ?token=."""
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return security.decode_token(auth[7:])
    if token:
        return security.decode_token(token)
    raise HTTPException(401, "Missing or invalid token")


@app.get("/jobs/{job_id}/export")
def export_job(job_id: int, request: Request, token: Optional[str] = Query(default=None), format: str = "csv"):
    user_id = _auth_header_or_query(request, token)
    kind = "xlsx" if format == "xlsx" else "csv"
    with db.engine.begin() as conn:
        job = conn.execute(select(db.jobs).where(db.jobs.c.id == job_id)).mappings().first()
        if not job:
            raise HTTPException(404, "Job not found")
        recs = conn.execute(select(db.records).where(db.records.c.job_id == job_id, db.records.c.removed.is_(False))
                             .order_by(db.records.c.row_index)).mappings().all()   # a removed row is not exported
    recs = [r for r in recs if not (r["added"] and not r["name"].strip())]   # a row added and never filled in
    with db.engine.begin() as conn:
        audit.record(conn, "export_csv", user_id=user_id, job_id=job_id,
                     summary=f"Downloaded the {'Excel file' if kind == 'xlsx' else 'CSV'} for "
                             f"{job['university']} {job['year']} ({len(recs)} rows)",
                     details={"rows": len(recs), "format": kind}, ip=audit.client_ip(request))
    filename = page_export.safe_filename(f"{job['university']}_{job['year']}_clean") + f".{kind}"
    headers = {"Content-Disposition": f'attachment; filename="{filename}"'}
    if kind == "xlsx":
        data = xlsx.build(CANON_FIELDS, [[r[f] for f in CANON_FIELDS] for r in recs],
                          f"{job['university']} {job['year']}")
        return StreamingResponse(io.BytesIO(data), headers=headers,
                                 media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=CANON_FIELDS)
    writer.writeheader()
    for r in recs:
        writer.writerow({f: r[f] for f in CANON_FIELDS})
    buf.seek(0)
    return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv", headers=headers)


def _plan_for_job(job_id: int):
    """(job, plan) for a job's page images, or an HTTP error saying why not."""
    with db.engine.begin() as conn:
        job = conn.execute(select(db.jobs).where(db.jobs.c.id == job_id)).mappings().first()
        if not job:
            raise HTTPException(404, "Job not found")
        pages, by_page = _load_pages(conn, job_id)
    if not pages:
        raise HTTPException(409, "This job was processed before page images were kept - upload it again to get them")
    try:
        return dict(job), page_export.plan_page_files(dict(job), pages, by_page, config.PAGE_IMAGE_NAME_PATTERN,
                                                      config.PAGE_IMAGE_SLUGS)
    except ValueError as e:
        raise HTTPException(500, str(e))


class PageNumberUpdate(BaseModel):
    page: str


@app.patch("/pages/{page_id}")
def set_page_number(page_id: int, body: PageNumberUpdate, user_id: int = Depends(security.current_user_id)):
    """Sets one page's printed number on every record on it at once. A page holds
    dozens to hundreds of names and its number is a fact about the page, so
    resolving an uncertain one row by row would be absurd - this is the single
    action a reviewer takes for it. The page images are filed under the number
    on the records, so this is also what unblocks the download."""
    value = page_export.normalize_page_number(body.page)
    if value is None:
        raise HTTPException(422, "A page number is 1 to 3 digits, for example 45")
    with db.engine.begin() as conn:
        page = conn.execute(select(db.pages).where(db.pages.c.id == page_id)).mappings().first()
        if not page:
            raise HTTPException(404, "Page not found")
        was = sorted({p for (p,) in conn.execute(select(db.records.c.page).where(db.records.c.page_id == page_id)).all()})
        updated = conn.execute(update(db.records).where(db.records.c.page_id == page_id).values(
            page=value, updated_by=user_id, updated_at=datetime.now(timezone.utc))).rowcount
        conn.execute(update(db.pages).where(db.pages.c.id == page_id).values(printed_page=value))
        where = f"page {page['page_index'] + 1} of {page['source_file']}" if page["source_file"] else f"page {page['page_index'] + 1}"
        was_text = ", ".join(w or "blank" for w in was) or "no rows"
        audit.record(conn, "page_number", user_id=user_id, job_id=page["job_id"],
                     summary=f"Set the page number to {value} (was {was_text}) on {where}, {updated} row{'' if updated == 1 else 's'}",
                     details={"page_id": page_id, "where": where, "was": was, "now": value, "rows": updated})
    return {"ok": True, "records": updated, "page": value}


@app.get("/jobs/{job_id}/page-images/status")
def page_images_status(job_id: int, user_id: int = Depends(security.current_user_id)):
    """Whether this job's page images can be downloaded yet, and the pages in the
    way if not. Read from the records' current page numbers every time, so it
    changes the moment a reviewer fixes one. "available" is False for a job
    processed before page images were kept."""
    with db.engine.begin() as conn:
        has_pages = conn.execute(select(db.pages.c.id).where(db.pages.c.job_id == job_id).limit(1)).first()
    if not has_pages:
        return {"available": False, "pages": 0, "ready": False, "problems": []}
    _, plan = _plan_for_job(job_id)
    return {"available": True, **page_export.export_status(plan)}


@app.get("/jobs/{job_id}/page-images")
def export_page_images(job_id: int, request: Request, token: Optional[str] = Query(default=None)):
    """Every page that has names on it, as its own PNG named by printed page
    number, in one zip (plus manifest.csv) - what report assembly pulls from.
    Refused (409) until every page has exactly one confirmed number: a report
    built from a zip with unnumbered pages, or two pages competing for one name,
    would silently pull the wrong page."""
    user_id = _auth_header_or_query(request, token)
    job, plan = _plan_for_job(job_id)
    status = page_export.export_status(plan)
    if not status["ready"]:
        n = len(status["problems"])
        raise HTTPException(409, f"{n} page{'s' if n != 1 else ''} still need{'' if n != 1 else 's'} a confirmed "
                                 f"page number before the images can be downloaded - e.g. "
                                 f"{status['problems'][0]['where']}: {status['problems'][0]['detail']}")
    try:
        archive = page_export.build_zip(plan, storage.get_storage().get_bytes)
    except page_export.MissingPageImage as e:
        raise HTTPException(500, str(e))
    size = archive.seek(0, 2)
    archive.seek(0)
    with db.engine.begin() as conn:
        audit.record(conn, "export_page_images", user_id=user_id, job_id=job_id,
                     summary=f"Downloaded the page images for {job['university']} {job['year']}",
                     ip=audit.client_ip(request))

    def chunks():
        try:
            while block := archive.read(1024 * 1024):
                yield block
        finally:
            archive.close()

    safe = page_export.safe_filename(f"{page_export.slug_for(job['university'], config.PAGE_IMAGE_SLUGS)}"
                                     f"-{page_export.year_for(job['year'])}-pages")
    return StreamingResponse(chunks(), media_type="application/zip", headers={
        "Content-Disposition": f'attachment; filename="{safe}.zip"', "Content-Length": str(size)})


# ---- records (DES corrections) ------------------------------------------

# Every canonical field is DES-editable, including "page" - it was excluded
# here originally on the assumption it was the tool's own bookkeeping, which
# turned out to be wrong: Akowe's existing ground truth has a page number on
# essentially every one of its 535,288 rows (verified directly against it -
# 2 blank rows total), because report assembly matches a client's requested
# pages by this exact number against a same-numbered PNG. A record flagged
# "page_number_uncertain" (pages.resolve_page_numbers found no confirmed
# reading) is exactly the case a DES needs to be able to fix here.
_EDITABLE_FIELDS = set(CANON_FIELDS)


class RecordUpdate(BaseModel):
    name: Optional[str] = None
    matric_number: Optional[str] = None
    faculty: Optional[str] = None
    department: Optional[str] = None
    course: Optional[str] = None
    degree: Optional[str] = None
    grade: Optional[str] = None
    distinction_notes: Optional[str] = None
    year: Optional[str] = None
    year_note: Optional[str] = None
    page: Optional[str] = None
    programme: Optional[str] = None
    affiliated_institution: Optional[str] = None
    country: Optional[str] = None
    reviewed: Optional[bool] = None
    removed: Optional[bool] = None   # True takes the row out of the export; False puts it back


@app.patch("/records/{record_id}")
def update_record(record_id: int, body: RecordUpdate, user_id: int = Depends(security.current_user_id)):
    values = {k: v for k, v in body.model_dump(exclude_unset=True).items()
              if (k in ("reviewed", "removed") and v is not None) or (k in _EDITABLE_FIELDS and v is not None)}
    if not values:
        raise HTTPException(400, "Nothing to update")
    new_values = dict(values)
    values["updated_by"] = user_id
    values["updated_at"] = datetime.now(timezone.utc)
    with db.engine.begin() as conn:
        before = conn.execute(select(db.records).where(db.records.c.id == record_id)).mappings().first()
        if before is None:
            raise HTTPException(404, "Record not found")
        values["edited"] = db.is_edited(dict(before) | new_values, before["original_fields"] or {})
        conn.execute(update(db.records).where(db.records.c.id == record_id).values(**values))
        _log_record_change(conn, user_id, before, new_values)
    return {"ok": True}


# ---- working on the sheet: add a row, fill a column down, finish ----------

class NewRow(BaseModel):
    after_id: int   # the new row goes directly below this one


# What a new row starts with: the headings of the row above it, which a missed
# name almost always shares, and its page. The name and matric number are typed.
_COPIED_TO_NEW_ROW = [f for f in CANON_FIELDS if f not in ("name", "matric_number")]


@app.post("/jobs/{job_id}/records")
def add_record(job_id: int, body: NewRow, user_id: int = Depends(security.current_user_id)):
    """A row for a graduate the tool missed."""
    r = db.records.c
    with db.engine.begin() as conn:
        job = conn.execute(select(db.jobs).where(db.jobs.c.id == job_id).with_for_update()).mappings().first()
        if not job:
            raise HTTPException(404, "Job not found")
        above = conn.execute(select(db.records).where(r.id == body.after_id, r.job_id == job_id)).mappings().first()
        if not above:
            raise HTTPException(404, "Record not found")
        conn.execute(update(db.records).where(r.job_id == job_id, r.row_index > above["row_index"])
                     .values(row_index=r.row_index + 1))
        new_id = conn.execute(db.records.insert().values(
            job_id=job_id, row_index=above["row_index"] + 1, name="", matric_number="",
            **{f: above[f] for f in _COPIED_TO_NEW_ROW},
            original_fields={f: "" for f in CANON_FIELDS}, confidence="high", flag_reason="", reviewed=False,
            added=True, page_id=above["page_id"], pos_top=above["pos_top"], pos_bottom=above["pos_bottom"],
            pos_left=above["pos_left"], pos_right=above["pos_right"], review_image=above["review_image"],
            updated_by=user_id, updated_at=datetime.now(timezone.utc),
        )).inserted_primary_key[0]
        audit.record(conn, "add_row", user_id=user_id, job_id=job_id, record_id=new_id,
                     summary=f"Added a row below {audit.row_label(above['name'], above['page'])}")
        row = conn.execute(select(db.records).where(r.id == new_id)).mappings().first()
        page = conn.execute(select(db.pages).where(db.pages.c.id == row["page_id"])).mappings().first() \
            if row["page_id"] is not None else None
    return _shape_record(row, page)


MAX_FILL = 5000


class Fill(BaseModel):
    field: str
    value: str
    record_ids: list[int]


@app.post("/jobs/{job_id}/fill")
def fill_column(job_id: int, body: Fill, user_id: int = Depends(security.current_user_id)):
    """Puts one value into one column of many rows - a heading that was read
    wrongly is wrong on every row under it. The page number is not filled this
    way: it belongs to a page, and /pages/{id} sets it."""
    if body.field not in _EDITABLE_FIELDS or body.field == "page":
        raise HTTPException(422, "That column can't be filled down")
    if not 0 < len(body.record_ids) <= MAX_FILL:
        raise HTTPException(422, f"Choose between 1 and {MAX_FILL} rows")
    r = db.records.c
    now = datetime.now(timezone.utc)
    with db.engine.begin() as conn:
        rows = conn.execute(select(db.records).where(
            r.job_id == job_id, r.id.in_(body.record_ids), r.removed.is_(False))
            .order_by(r.row_index)).mappings().all()
        changed = [row for row in rows if (row[body.field] or "") != body.value]
        for row in changed:
            edited = db.is_edited(dict(row) | {body.field: body.value}, row["original_fields"] or {})
            conn.execute(update(db.records).where(r.id == row["id"]).values(
                **{body.field: body.value}, edited=edited, updated_by=user_id, updated_at=now))
        if changed:
            old = sorted({row[body.field] or "" for row in changed})
            column = body.field.replace("_", " ")
            audit.record(conn, "fill", user_id=user_id, job_id=job_id,
                         summary=f"Filled {column} on {len(changed)} row{'' if len(changed) == 1 else 's'}, "
                                 f"starting at {audit.row_label(changed[0]['name'], changed[0]['page'])}",
                         details={"changes": [{"field": body.field, "new": body.value,
                                               "old": old[0] if len(old) == 1 else f"{len(old)} different values"}],
                                  "rows": [{"id": row["id"], "old": row[body.field]} for row in changed]})
    return {"ok": True, "records": [row["id"] for row in changed]}


class Finish(BaseModel):
    finished: bool


@app.post("/jobs/{job_id}/finish")
def finish_job(job_id: int, body: Finish, user_id: int = Depends(security.current_user_id)):
    """The reviewer says this booklet's sheet is done (or not after all). It is
    a note for whoever is following the work; nothing is locked."""
    now = datetime.now(timezone.utc)
    with db.engine.begin() as conn:
        job = conn.execute(select(db.jobs).where(db.jobs.c.id == job_id)).mappings().first()
        if not job:
            raise HTTPException(404, "Job not found")
        if job["status"] != "ready":
            raise HTTPException(409, "This booklet has not finished processing")
        if bool(job["finished_at"]) != body.finished:
            conn.execute(update(db.jobs).where(db.jobs.c.id == job_id).values(
                finished_at=now if body.finished else None, finished_by=user_id if body.finished else None))
            audit.record(conn, "finish" if body.finished else "reopen", user_id=user_id, job_id=job_id,
                         summary=f"{'Marked finished' if body.finished else 'Reopened'}: {job['university']} {job['year']}")
        job = conn.execute(select(db.jobs).where(db.jobs.c.id == job_id)).mappings().first()
        names = dict(conn.execute(select(db.users.c.id, db.users.c.full_name)).all())
    return _shape_job(job, names)


def _log_record_change(conn, user_id: int, before, new_values: dict) -> None:
    """One entry per kind of change that actually changed something: field edits (with each old and
    new value), reviewed ticked or unticked, removed or restored. Saving a value that is already
    there is not an event, so it adds nothing."""
    label = audit.row_label(before["name"], before["page"])
    common = {"user_id": user_id, "job_id": before["job_id"], "record_id": before["id"]}
    changes = [{"field": f, "old": before[f], "new": v} for f, v in new_values.items()
               if f in _EDITABLE_FIELDS and (before[f] or "") != v]
    if changes:
        fields = ", ".join(c["field"] for c in changes)
        audit.record(conn, "edit", summary=f"Changed {fields} on {label}", details={"changes": changes}, **common)
    if "reviewed" in new_values and bool(before["reviewed"]) != new_values["reviewed"]:
        audit.record(conn, "review" if new_values["reviewed"] else "unreview",
                     summary=("Marked reviewed: " if new_values["reviewed"] else "Un-marked as reviewed: ") + label, **common)
    if "removed" in new_values and bool(before["removed"]) != new_values["removed"]:
        audit.record(conn, "remove" if new_values["removed"] else "restore",
                     summary=("Removed " if new_values["removed"] else "Restored ") + label, **common)


# ---- activity log (administrators only) ---------------------------------

def _window(date_from, date_to, tz_offset):
    return audit.day_bounds(date_from, date_to, tz_offset)


@app.get("/admin/activity")
def admin_activity(user: Optional[int] = None, action: Optional[str] = None, job: Optional[int] = None,
                   date_from: Optional[str] = None, date_to: Optional[str] = None, tz_offset: int = 0,
                   before: Optional[int] = None, limit: int = 100,
                   admin_id: int = Depends(security.current_admin_id)):
    """Who did what, newest first, one page at a time (`before` continues from the last entry seen)."""
    start, end = _window(date_from, date_to, tz_offset)
    with db.engine.begin() as conn:
        page = audit.entries(conn, user_id=user, action=action, job_id=job, start=start, end=end,
                             before_id=before, limit=limit)
    return page | {"actions": audit.ACTIONS}


@app.get("/admin/activity/summary")
def admin_activity_summary(date_from: Optional[str] = None, date_to: Optional[str] = None, tz_offset: int = 0,
                           admin_id: int = Depends(security.current_admin_id)):
    """Per person per day: edits, rows marked reviewed, rows removed, page numbers set."""
    start, end = _window(date_from, date_to, tz_offset)
    with db.engine.begin() as conn:
        return audit.summary(conn, start, end, tz_offset)


@app.get("/admin/activity/export")
def admin_activity_export(request: Request, user: Optional[int] = None, action: Optional[str] = None,
                          job: Optional[int] = None, date_from: Optional[str] = None, date_to: Optional[str] = None,
                          tz_offset: int = 0, token: Optional[str] = Query(default=None)):
    """The same filtered log as a CSV, oldest first (a download link, so the token may ride in the URL)."""
    security.require_admin(_auth_header_or_query(request, token))
    start, end = _window(date_from, date_to, tz_offset)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["time (UTC)", "person", "email", "action", "what happened", "job", "row id", "ip", "details"])
    with db.engine.begin() as conn:
        for e in audit.all_entries(conn, user_id=user, action=action, job_id=job, start=start, end=end):
            writer.writerow([audit.csv_safe(c) for c in (
                e["at"], e["name"], e["email"], e["label"], e["summary"], e["job_id"] or "",
                e["record_id"] or "", e["ip"] or "", json.dumps(e["details"]) if e["details"] else "")])
    return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv",
                             headers={"Content-Disposition": 'attachment; filename="activity_log.csv"'})


# ---- files (snapshot images, proxied - never a public URL) --------------

@app.get("/files/{key:path}")
def get_file(key: str, request: Request, token: Optional[str] = Query(default=None)):
    _auth_header_or_query(request, token)
    st = storage.get_storage()
    data = st.get_bytes(key)
    media_type = "application/pdf" if key.endswith(".pdf") else "image/png"
    return StreamingResponse(io.BytesIO(data), media_type=media_type)

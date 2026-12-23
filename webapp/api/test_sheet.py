"""Tests for the review sheet: the matric number column, adding a missed row, filling a value down,
marking a booklet finished, the Excel download, the work counts in the queue, and upgrading a
database that already holds corrections. Throwaway database only; names are invented.

    python -m webapp.api.test_sheet
"""

import asyncio
import io
import json
import sys
import zipfile
from xml.etree import ElementTree

from fastapi import HTTPException
from sqlalchemy import create_engine, select, text

from . import db, extraction, main as api, mine_corrections, xlsx
from .test_deploy import _Sandbox

_failures = []

FIELDS = api.CANON_FIELDS
REVIEWER = 1
NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}


def check(label, got, want):
    if got != want:
        _failures.append(f"FAIL {label}: got {got!r}, want {want!r}")


def blank():
    return {f: "" for f in FIELDS}


def add_record(conn, rid, name, **extra):
    values = {**blank(), "name": name, "page": "45", "faculty": "Faculty of Science", "year": "2019/2020", **extra}
    page_id = values.pop("page_id", None)
    conn.execute(db.records.insert().values(
        id=rid, job_id=1, row_index=rid, **values, original_fields=dict(values), confidence="high",
        flag_reason="", reviewed=True, page_id=page_id, pos_top=0.1 * rid, pos_bottom=0.1 * rid + 0.02,
        pos_left=0.1, pos_right=0.5))


def seed():
    with db.engine.begin() as conn:
        conn.execute(db.jobs.insert().values(id=1, university="LASU", year="2019/2020", filenames=["a.pdf"],
                                             storage_prefix="jobs/1", uploaded_by=REVIEWER, status="ready"))
        conn.execute(db.pages.insert().values(id=7, job_id=1, page_index=0, image_key="jobs/1/pages/pg0.png",
                                              number_image_key="jobs/1/pages/pg0_number.png"))
        add_record(conn, 1, "AJAYI Sample", page_id=7, matric_number="170404012")
        add_record(conn, 2, "BELLO Example", page_id=7)
        add_record(conn, 3, "CHUKWU Placeholder", page_id=7)


def sheet():
    return api.get_job(1, user_id=REVIEWER)["records"]


def queue_entry():
    return next(j for j in api.list_jobs(user_id=REVIEWER) if j["id"] == 1)


def logged(action):
    with db.engine.begin() as conn:
        return conn.execute(select(db.audit_log).where(db.audit_log.c.action == action)).mappings().all()


def status_of(fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except HTTPException as e:
        return e.status_code
    return 200


def download(fmt):
    real = api._auth_header_or_query
    api._auth_header_or_query = lambda request, token: REVIEWER
    try:
        resp = api.export_job(1, request=None, token=None, format=fmt)
    finally:
        api._auth_header_or_query = real

    async def read():
        return b"".join([c if isinstance(c, bytes) else c.encode() async for c in resp.body_iterator])
    return resp, asyncio.run(read())


def cells(data):
    """The sheet as lists of strings, plus every cell's type attribute."""
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for name in z.namelist():
            ElementTree.fromstring(z.read(name))   # every part must be well-formed XML
        root = ElementTree.fromstring(z.read("xl/worksheets/sheet1.xml"))
    rows, types = [], set()
    for row in root.findall(".//m:row", NS):
        values = []
        for c in row.findall("m:c", NS):
            t = c.find("m:is/m:t", NS)
            values.append("" if t is None else t.text or "")
            if t is not None:
                types.add((c.get("t"), c.find("m:f", NS) is None))
        rows.append(values)
    return rows, types


def test_matric_column_and_shape():
    check("matric number sits right after the name", FIELDS[:3], ["name", "matric_number", "faculty"])
    check("fourteen columns", len(FIELDS), 14)
    with _Sandbox():
        seed()
        first = sheet()[0]
        check("a row carries its matric number", first["matric_number"], "170404012")
        check("...and its page's picture", first["page_image"], "jobs/1/pages/pg0.png")
        check("...and where it sits on that picture", (round(first["pos_top"], 2), first["pos_right"]), (0.1, 0.5))
        check("a row position is a fraction of the page", extraction._row_position(
            {"image_size": (1000, 2000), "top": 500, "bottom": 520, "left": 100, "right": 1200}),
            {"pos_top": 0.25, "pos_bottom": 0.26, "pos_left": 0.1, "pos_right": 1.0})
        check("...and unknown without the page size", extraction._row_position(None)["pos_top"], None)
        api.update_record(1, api.RecordUpdate(matric_number="170404099"), user_id=REVIEWER)
        check("the matric number can be edited", sheet()[0]["matric_number"], "170404099")


def test_edited_flag_and_queue_counts():
    with _Sandbox():
        seed()
        start = queue_entry()
        check("an untouched sheet has no changes", (start["rows_edited"], start["rows_added"], start["rows_removed"]), (0, 0, 0))
        api.update_record(1, api.RecordUpdate(name="AJAYI Sampel"), user_id=REVIEWER)
        check("an edit counts", queue_entry()["rows_edited"], 1)
        check("...with its time marked as UTC", queue_entry()["last_edit_at"].endswith("+00:00"), True)
        check("...and so is the upload time", queue_entry()["uploaded_at"].endswith("+00:00"), True)
        api.update_record(1, api.RecordUpdate(name="AJAYI Sample"), user_id=REVIEWER)
        check("putting the value back un-counts it", queue_entry()["rows_edited"], 0)
        api.update_record(2, api.RecordUpdate(page="46"), user_id=REVIEWER)
        check("a page number alone is not counted as an edit", queue_entry()["rows_edited"], 0)
        api.update_record(3, api.RecordUpdate(removed=True), user_id=REVIEWER)
        check("a removed row is counted as removed", queue_entry()["rows_removed"], 1)


def test_add_row():
    with _Sandbox():
        seed()
        new = api.add_record(1, api.NewRow(after_id=1), user_id=REVIEWER)
        rows = sheet()
        check("the new row goes directly below", [r["name"] for r in rows], ["AJAYI Sample", "", "BELLO Example", "CHUKWU Placeholder"])
        check("row numbers stay in order", [r["row_index"] for r in rows], [1, 2, 3, 4])
        check("it takes the headings and page of the row above", (new["faculty"], new["year"], new["page"], new["page_id"]),
              ("Faculty of Science", "2019/2020", "45", 7))
        check("...but not its name or matric number", (new["name"], new["matric_number"]), ("", ""))
        check("it is marked as added", (new["added"], new["edited"]), (True, False))
        check("it has the page picture", new["page_image"], "jobs/1/pages/pg0.png")
        check("adding it is logged", len(logged("add_row")), 1)
        _, data = download("xlsx")
        check("a row never filled in is not downloaded", len(cells(data)[0]), 4)
        api.update_record(new["id"], api.RecordUpdate(name="DANJUMA Invented"), user_id=REVIEWER)
        _, data = download("xlsx")
        check("once it has a name it is, in its place", [r[0] for r in cells(data)[0]][1:3], ["AJAYI Sample", "DANJUMA Invented"])
        check("typing into an added row is not a second kind of change", (queue_entry()["rows_added"], queue_entry()["rows_edited"]), (1, 0))
        check("what was typed into a new row is not mined as a correction", mine_corrections.find_corrections(engine=db.engine), [])
        check("a row from another job can't be used", status_of(api.add_record, 1, api.NewRow(after_id=999), user_id=REVIEWER), 404)


def test_fill_down():
    with _Sandbox():
        seed()
        api.update_record(2, api.RecordUpdate(faculty="Faculty of Arts"), user_id=REVIEWER)
        done = api.fill_column(1, api.Fill(field="faculty", value="Faculty of Arts", record_ids=[1, 2, 3]), user_id=REVIEWER)
        check("only the rows that differed are changed", sorted(done["records"]), [1, 3])
        check("all three now agree", {r["faculty"] for r in sheet()}, {"Faculty of Arts"})
        check("they count as edited", queue_entry()["rows_edited"], 3)
        entry = logged("fill")[0]
        check("one log entry says what and how many", entry["summary"],
              "Filled faculty on 2 rows, starting at AJAYI Sample (page 45)")
        check("...with each old value kept", entry["details"]["rows"],
              [{"id": 1, "old": "Faculty of Science"}, {"id": 3, "old": "Faculty of Science"}])
        api.fill_column(1, api.Fill(field="faculty", value="Faculty of Arts", record_ids=[1, 2, 3]), user_id=REVIEWER)
        check("filling what is already there logs nothing", len(logged("fill")), 1)
        for bad in ("page", "row_index", "removed", "confidence"):
            check(f"{bad} can't be filled", status_of(api.fill_column, 1, api.Fill(field=bad, value="1", record_ids=[1]), user_id=REVIEWER), 422)
        check("no rows is refused", status_of(api.fill_column, 1, api.Fill(field="faculty", value="x", record_ids=[]), user_id=REVIEWER), 422)
        api.update_record(1, api.RecordUpdate(removed=True), user_id=REVIEWER)
        done = api.fill_column(1, api.Fill(field="grade", value="Pass", record_ids=[1, 2]), user_id=REVIEWER)
        check("a removed row is left alone", done["records"], [2])


def test_finish():
    with _Sandbox():
        seed()
        check("not finished to start with", queue_entry()["finished_at"], None)
        api.finish_job(1, api.Finish(finished=True), user_id=REVIEWER)
        api.finish_job(1, api.Finish(finished=True), user_id=REVIEWER)
        check("finished is recorded", queue_entry()["finished_at"] is not None, True)
        check("...once", len(logged("finish")), 1)
        api.update_record(1, api.RecordUpdate(name="AJAYI Sampel"), user_id=REVIEWER)
        check("a finished sheet can still be corrected", sheet()[0]["name"], "AJAYI Sampel")
        api.finish_job(1, api.Finish(finished=False), user_id=REVIEWER)
        check("it can be reopened", (queue_entry()["finished_at"], queue_entry()["finished_by_name"]), (None, ""))
        check("reopening is logged", len(logged("reopen")), 1)


def test_excel_download():
    with _Sandbox():
        seed()
        api.update_record(1, api.RecordUpdate(matric_number="007123456789"), user_id=REVIEWER)
        api.update_record(2, api.RecordUpdate(name="=HYPERLINK(1)", grade="A & <B>\x00"), user_id=REVIEWER)
        api.update_record(3, api.RecordUpdate(removed=True), user_id=REVIEWER)
        resp, data = download("xlsx")
        check("it is offered as an Excel file", resp.headers["content-disposition"],
              'attachment; filename="LASU_2019_2020_clean.xlsx"')
        rows, types = cells(data)
        check("the header row is the fourteen columns", rows[0], FIELDS)
        check("a removed row is left out", len(rows), 3)
        check("a matric number keeps its zeros", rows[1][1], "007123456789")
        check("something like a formula stays text", rows[2][0], "=HYPERLINK(1)")
        check("awkward characters survive", rows[2][FIELDS.index("grade")], "A & <B>")
        check("every filled cell is text, none a formula", types, {("inlineStr", True)})
        resp, data = download("csv")
        check("the CSV is still there", data.decode().splitlines()[0], ",".join(FIELDS))
        check("downloads are logged", len(logged("export_csv")), 2)
    check("columns past Z are lettered", [xlsx.column_letter(i) for i in (0, 25, 26, 27)], ["A", "Z", "AA", "AB"])


def test_upgrading_a_database_with_corrections():
    """A database from before these columns existed, holding rows a reviewer had corrected."""
    with _Sandbox() as box:
        seed()
        api.update_record(1, api.RecordUpdate(name="AJAYI Sampel"), user_id=REVIEWER)
        api.update_record(2, api.RecordUpdate(reviewed=True), user_id=REVIEWER)
        with db.engine.begin() as conn:
            for column in ("matric_number", "edited", "added", "pos_top", "pos_bottom", "pos_left", "pos_right"):
                conn.execute(text(f"ALTER TABLE records DROP COLUMN {column}"))
            conn.execute(text("ALTER TABLE jobs DROP COLUMN finished_at"))   # SQLite can't drop finished_by, a foreign key
            for rid in (1, 2, 3):   # originals from then have no matric number
                original = {k: v for k, v in {**blank(), "name": "x"}.items() if k != "matric_number"}
                stored = conn.execute(text("SELECT original_fields FROM records WHERE id = :i"), {"i": rid}).scalar()
                original = {k: v for k, v in json.loads(stored).items() if k != "matric_number"}
                conn.execute(db.records.update().where(db.records.c.id == rid).values(original_fields=original))
        db.engine.dispose()
        db.engine = create_engine(f"sqlite:///{box.dir / 't.db'}", connect_args={"check_same_thread": False})
        db.init_db()
        rows = sheet()
        check("the jobs column is back", queue_entry()["finished_at"], None)
        check("the new columns are there, empty", [(r["matric_number"], r["added"]) for r in rows], [("", False)] * 3)
        check("rows corrected earlier are marked as edited", [r["edited"] for r in rows], [True, False, False])
        db.init_db()
        check("starting again changes nothing", [r["edited"] for r in sheet()], [True, False, False])


def main():
    for t in (test_matric_column_and_shape, test_edited_flag_and_queue_counts, test_add_row, test_fill_down,
              test_finish, test_excel_download, test_upgrading_a_database_with_corrections):
        t()
    if _failures:
        print("\n".join(_failures))
        sys.exit(1)
    print("all sheet tests passed")


if __name__ == "__main__":
    main()

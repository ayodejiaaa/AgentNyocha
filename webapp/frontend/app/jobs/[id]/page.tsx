"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { useParams } from "next/navigation";
import Topbar from "@/lib/Topbar";
import ProcessingProgress from "@/lib/ProcessingProgress";
import {
  addRow, exportUrl, fileUrl, fillColumn, getJob, getPageImageStatus, getToken, pageImagesUrl, patchRecord,
  setFinished, setPageNumber,
  type Job, type PageImageStatus, type ReviewRecord,
} from "@/lib/api";
import {
  COLUMNS, cellShade, idsBetween, insertRow, isChanged, isDoubtfulName, nextToCheck, pastedValues, reasonText,
  rowsBelowSaying, visibleRows, windowRange, type ColumnKey,
} from "@/lib/sheet";

const ROW_HEIGHT = 30;
const HEAD_HEIGHT = 31;
const NUM_WIDTH = 56;
const TOOLS_WIDTH = 74;
const TABLE_WIDTH = NUM_WIDTH + COLUMNS.reduce((sum, c) => sum + c.width, 0) + TOOLS_WIDTH;
const CONFIRM_ABOVE = 50;   // a fill this big is asked about first

type Selection = { id: number; col: number };
type Editing = { id: number; col: number; draft: string };
type Offer = { key: ColumnKey; value: string; old: string; ids: number[] };

function columnLabel(key: ColumnKey): string {
  return COLUMNS.find((c) => c.key === key)!.label.toLowerCase();
}

/** The booklet around the selected row. */
function Picture({ row, showNumber, onEnlarge }: { row: ReviewRecord; showNumber: boolean; onEnlarge: (src: string) => void }) {
  const box = useRef<HTMLDivElement>(null);
  const image = useRef<HTMLImageElement>(null);
  const [loaded, setLoaded] = useState("");   // the highlight waits for the picture it belongs on

  function centre() {
    if (!box.current || !image.current || row.pos_top === null || row.pos_bottom === null) return;
    const middle = ((row.pos_top + row.pos_bottom) / 2) * image.current.clientHeight;
    box.current.scrollTop = middle - box.current.clientHeight / 2;
  }
  // Moving between rows of one page keeps the same image, which does not load again.
  useEffect(() => { if (image.current?.complete) centre(); }, [row.id, showNumber]);

  const strip = showNumber ? row.pageno_image : null;
  // A booklet processed before row positions were kept can't be scrolled to the row, so where it
  // has a close-up of the row, that is shown instead of the whole page.
  const whole = !strip && !(row.pos_top === null && row.review_image) ? row.page_image : null;
  const key = strip || whole || row.review_image;
  if (!key) {
    return <div className="picture"><div className="none">No picture: this booklet was processed before pictures were kept.</div></div>;
  }
  const marked = whole && loaded === key && row.pos_top !== null && row.pos_bottom !== null && row.pos_left !== null && row.pos_right !== null;
  return (
    <div className="picture" ref={box}>
      <div className="sheet-of-page">
        {/* keyed so that the previous picture never stays on screen under the next one's highlight */}
        <img key={key} ref={image} src={fileUrl(key)} alt="The booklet page" onClick={() => onEnlarge(fileUrl(key))}
             onLoad={() => { setLoaded(key); centre(); }} />
        {marked && (
          <div className="mark" style={{
            top: `${row.pos_top! * 100}%`, height: `${(row.pos_bottom! - row.pos_top!) * 100}%`,
            left: `${row.pos_left! * 100}%`, width: `${(row.pos_right! - row.pos_left!) * 100}%`,
          }} />
        )}
      </div>
    </div>
  );
}

export default function SheetPage() {
  const params = useParams();
  const jobId = Number(params.id);
  const [job, setJob] = useState<Job | null>(null);
  const [records, setRecords] = useState<ReviewRecord[]>([]);
  const [pageStatus, setPageStatus] = useState<PageImageStatus | null>(null);
  const [query, setQuery] = useState("");
  const [showRemoved, setShowRemoved] = useState(false);
  const [sel, setSel] = useState<Selection | null>(null);
  const [anchor, setAnchor] = useState<number | null>(null);   // the other end of a selected run, same column
  const [editing, setEditing] = useState<Editing | null>(null);
  const [saving, setSaving] = useState(0);
  const [error, setError] = useState("");
  const [loadError, setLoadError] = useState("");
  const [message, setMessage] = useState("");
  const [offer, setOffer] = useState<Offer | null>(null);
  const [lastRemoved, setLastRemoved] = useState<number | null>(null);
  const [showNumber, setShowNumber] = useState(false);
  const [lightbox, setLightbox] = useState<string | null>(null);
  const [view, setView] = useState({ top: 0, height: 600 });

  const grid = useRef<HTMLDivElement>(null);
  const rowsRef = useRef<ReviewRecord[]>([]);          // the newest rows, for work done after a save returns
  const editRef = useRef<Editing | null>(null);
  const queue = useRef<Promise<unknown>>(Promise.resolve());

  function update(change: (rows: ReviewRecord[]) => ReviewRecord[]) {
    rowsRef.current = change(rowsRef.current);
    setRecords(rowsRef.current);
  }
  const patchRows = (ids: Set<number>, patch: Partial<ReviewRecord>) =>
    update((rows) => rows.map((r) => (ids.has(r.id) ? { ...r, ...patch } : r)));
  const putBack = (before: Map<number, string>, key: ColumnKey) =>
    update((rows) => rows.map((r) => (before.has(r.id) ? { ...r, [key]: before.get(r.id)! } : r)));

  const ready = job?.status === "ready";

  useEffect(() => {
    if (!getToken()) {
      window.location.href = "/login";
      return;
    }
    let timer: ReturnType<typeof setTimeout>;
    const load = () => getJob(jobId)
      .then(({ job, records }) => {
        setJob(job);
        rowsRef.current = records;
        setRecords(records);
        if (job.status === "ready") refreshPageStatus();
        else if (job.status !== "failed") timer = setTimeout(load, 5000);
      })
      .catch((e) => setLoadError(e.message || "Failed to load"));
    load();
    return () => clearTimeout(timer);
  }, [jobId]);

  function refreshPageStatus() {
    getPageImageStatus(jobId).then(setPageStatus).catch(() => setPageStatus(null));
  }

  // Changes are sent one at a time, in the order they were made.
  function enqueue(task: () => Promise<void>) {
    setSaving((n) => n + 1);
    queue.current = queue.current
      .then(task)
      .catch((e) => setError(`Not saved: ${e instanceof Error ? e.message : "the server could not be reached"}`))
      .finally(() => setSaving((n) => n - 1));
  }

  useEffect(() => {
    if (saving === 0) return;
    const warn = (e: BeforeUnloadEvent) => { e.preventDefault(); e.returnValue = ""; };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [saving]);

  useEffect(() => {
    if (lastRemoved === null) return;
    const t = setTimeout(() => setLastRemoved(null), 15000);
    return () => clearTimeout(t);
  }, [lastRemoved]);

  const rows = useMemo(() => visibleRows(records, query, showRemoved), [records, query, showRemoved]);
  const problems = useMemo(() => new Map((pageStatus?.ready ? [] : pageStatus?.problems ?? []).map((p) => [p.page_id, p])), [pageStatus]);
  const problemPages = useMemo(() => new Set(problems.keys()), [problems]);
  const removedCount = useMemo(() => records.filter((r) => r.removed).length, [records]);

  const selIndex = sel ? rows.findIndex((r) => r.id === sel.id) : -1;
  const current = selIndex >= 0 ? rows[selIndex] : null;
  const key = sel ? COLUMNS[sel.col].key : null;
  const anchorIndex = anchor === null ? -1 : rows.findIndex((r) => r.id === anchor);
  const runIds = sel && selIndex >= 0 ? idsBetween(rows, anchorIndex >= 0 ? anchorIndex : selIndex, selIndex) : [];
  const run = useMemo(() => new Set(runIds.length > 1 ? runIds : []), [runIds.join(",")]);

  // Keep the list's height known, so only the rows in view are drawn.
  useEffect(() => {
    const el = grid.current;
    if (!el) return;
    const measure = () => setView((v) => ({ ...v, height: el.clientHeight }));
    measure();
    const watch = new ResizeObserver(measure);
    watch.observe(el);
    return () => watch.disconnect();
  }, [ready]);

  // Bring the selected cell into view, clear of the pinned row numbers and names.
  useEffect(() => {
    const el = grid.current;
    if (!el || !sel || selIndex < 0) return;
    const top = selIndex * ROW_HEIGHT;
    if (top < el.scrollTop) el.scrollTop = top;
    else if (top + ROW_HEIGHT > el.scrollTop + el.clientHeight - HEAD_HEIGHT) el.scrollTop = top + ROW_HEIGHT - el.clientHeight + HEAD_HEIGHT + 2;
    if (sel.col === 0) return;
    const pinned = NUM_WIDTH + COLUMNS[0].width;
    const left = NUM_WIDTH + COLUMNS.slice(0, sel.col).reduce((sum, c) => sum + c.width, 0);
    const width = COLUMNS[sel.col].width;
    if (left - el.scrollLeft < pinned) el.scrollLeft = left - pinned;
    else if (left + width > el.scrollLeft + el.clientWidth) el.scrollLeft = left + width - el.clientWidth;
  }, [sel?.id, sel?.col]);

  useEffect(() => { setShowNumber(current !== null && key === "page"); }, [current?.id, key]);

  function select(index: number, col: number, extend = false) {
    if (!rows.length) return;
    const i = Math.min(rows.length - 1, Math.max(0, index));
    const c = Math.min(COLUMNS.length - 1, Math.max(0, col));
    if (extend && sel && sel.col === c) setAnchor((a) => a ?? sel.id);
    else setAnchor(null);
    setSel({ id: rows[i].id, col: c });
  }

  const focusGrid = () => grid.current?.focus({ preventScroll: true });

  // ---- changing cells ----

  function commit(id: number, column: ColumnKey, value: string) {
    const rec = rowsRef.current.find((r) => r.id === id);
    if (!rec || rec.removed || rec[column] === value) return;
    setError("");
    setMessage("");
    setOffer(null);

    // A page number belongs to the page, so it is set on every row printed on it.
    if (column === "page" && rec.page_id !== null) {
      const typed = value.trim();
      if (!/^\d{1,3}$/.test(typed) || Number(typed) === 0) {
        setError("A page number is 1 to 3 digits, for example 45. Nothing was changed.");
        return;
      }
      const pageId = rec.page_id;
      const page = String(Number(typed));
      const before = new Map(rowsRef.current.filter((r) => r.page_id === pageId).map((r) => [r.id, r.page]));
      patchRows(new Set(before.keys()), { page });
      enqueue(async () => {
        try {
          await setPageNumber(pageId, page);
        } catch (e) {
          putBack(before, "page");
          throw e;
        }
        if (before.size > 1) setMessage(`Page ${page} set on all ${before.size} rows of that booklet page.`);
        refreshPageStatus();
      });
      return;
    }

    const old = rec[column];
    const below = rowsBelowSaying(rowsRef.current, id, column, old);
    patchRows(new Set([id]), { [column]: value });
    enqueue(async () => {
      try {
        await patchRecord(id, { [column]: value } as Partial<ReviewRecord>);
      } catch (e) {
        putBack(new Map([[id, old]]), column);
        throw e;
      }
      if (column === "page") refreshPageStatus();
    });
    if (below.length) setOffer({ key: column, value, old, ids: below });
  }

  function fill(ids: number[], column: ColumnKey, value: string) {
    if (column === "page") {
      setMessage("Type the page number in one row: it is set on the whole page.");
      return;
    }
    const before = new Map(rowsRef.current.filter((r) => ids.includes(r.id) && r[column] !== value).map((r) => [r.id, r[column]]));
    if (!before.size) return;
    if (before.size > CONFIRM_ABOVE && !window.confirm(`Change the ${columnLabel(column)} on ${before.size} rows?`)) return;
    setError("");
    setOffer(null);
    patchRows(new Set(before.keys()), { [column]: value });
    enqueue(async () => {
      try {
        await fillColumn(jobId, column, value, Array.from(before.keys()));
      } catch (e) {
        putBack(before, column);
        throw e;
      }
      setMessage(`Changed the ${columnLabel(column)} on ${before.size} row${before.size === 1 ? "" : "s"}.`);
    });
  }

  function fillDown() {
    if (!sel || !key || runIds.length < 2) return;
    const top = rowsRef.current.find((r) => r.id === runIds[0]);
    if (top) fill(runIds.slice(1), key, top[key]);
  }

  function startEdit(id: number, col: number, draft?: string) {
    const rec = rowsRef.current.find((r) => r.id === id);
    if (!rec || rec.removed) return;
    editRef.current = { id, col, draft: draft ?? rec[COLUMNS[col].key] };
    setEditing(editRef.current);
  }

  function endEdit(save: boolean) {
    const edit = editRef.current;
    if (!edit) return;
    editRef.current = null;
    setEditing(null);
    if (save) commit(edit.id, COLUMNS[edit.col].key, edit.draft);
  }

  // ---- changing rows ----

  function add() {
    if (!current) return;
    const afterId = current.id;
    setError("");
    setQuery("");
    enqueue(async () => {
      const added = await addRow(jobId, afterId);
      update((all) => insertRow(all, added));
      setSel({ id: added.id, col: 0 });
      setAnchor(null);
      editRef.current = { id: added.id, col: 0, draft: "" };
      setEditing(editRef.current);
      refreshPageStatus();
    });
  }

  function setRemoved(id: number, removed: boolean) {
    setError("");
    patchRows(new Set([id]), { removed });
    setLastRemoved(removed ? id : null);
    setOffer(null);
    enqueue(async () => {
      try {
        await patchRecord(id, { removed });
      } catch (e) {
        patchRows(new Set([id]), { removed: !removed });
        throw e;
      }
      refreshPageStatus();
    });
    focusGrid();
  }

  function toggleFinished() {
    if (!job) return;
    const finished = !job.finished_at;
    enqueue(async () => { setJob(await setFinished(jobId, finished)); });
  }

  function goToNext() {
    const next = nextToCheck(rows, selIndex, problemPages);
    if (!next) {
      setMessage("Nothing is left shaded for checking.");
      return;
    }
    select(next.index, COLUMNS.findIndex((c) => c.key === next.key));
    focusGrid();
  }

  function goToPageProblem() {
    const start = current?.page_id ?? null;
    const from = selIndex < 0 ? 0 : selIndex;
    for (let step = 0; step < rows.length; step++) {
      const index = (from + step) % rows.length;
      const pageId = rows[index].page_id;
      if (!rows[index].removed && pageId !== null && problemPages.has(pageId) && (pageId !== start || problemPages.size === 1)) {
        select(index, COLUMNS.findIndex((c) => c.key === "page"));
        focusGrid();
        return;
      }
    }
    setQuery("");   // the page's rows are hidden by a search
  }

  // ---- keyboard and clipboard ----

  function onGridKey(e: React.KeyboardEvent) {
    if (editRef.current || e.target !== grid.current) return;
    if (!sel || selIndex < 0 || !current || !key) {
      if (["ArrowDown", "ArrowRight", "Enter", "Tab"].includes(e.key) && rows.length) { e.preventDefault(); select(0, 0); }
      return;
    }
    const move = (dr: number, dc: number, extend = false) => { e.preventDefault(); select(selIndex + dr, sel.col + dc, extend); };
    if (e.key === "ArrowDown") return move(e.ctrlKey || e.metaKey ? rows.length : 1, 0, e.shiftKey);
    if (e.key === "ArrowUp") return move(e.ctrlKey || e.metaKey ? -rows.length : -1, 0, e.shiftKey);
    if (e.key === "ArrowLeft") return move(0, -1);
    if (e.key === "ArrowRight") return move(0, 1);
    if (e.key === "Tab") return move(0, e.shiftKey ? -1 : 1);
    if (e.key === "Home") return move(0, -COLUMNS.length);
    if (e.key === "End") return move(0, COLUMNS.length);
    if (e.key === "PageDown") return move(Math.floor(view.height / ROW_HEIGHT) - 1, 0);
    if (e.key === "PageUp") return move(-(Math.floor(view.height / ROW_HEIGHT) - 1), 0);
    if (e.key === "Enter" || e.key === "F2") { e.preventDefault(); startEdit(sel.id, sel.col); return; }
    if (e.key === "Escape") { setAnchor(null); return; }
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "d") { e.preventDefault(); fillDown(); return; }
    if (e.key === "Delete" || e.key === "Backspace") {
      e.preventDefault();
      if (key === "page") return;
      if (runIds.length > 1) fill(runIds, key, "");
      else commit(current.id, key, "");
      return;
    }
    if (e.key.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey) { e.preventDefault(); startEdit(sel.id, sel.col, e.key); }
  }

  function onCopy(e: React.ClipboardEvent) {
    if (editRef.current || !key || !current) return;
    const ids = runIds.length > 1 ? runIds : [current.id];
    e.preventDefault();
    e.clipboardData.setData("text/plain", ids.map((id) => rowsRef.current.find((r) => r.id === id)?.[key] ?? "").join("\n"));
  }

  function onPaste(e: React.ClipboardEvent) {
    if (editRef.current || !key || !current) return;
    e.preventDefault();
    const values = pastedValues(e.clipboardData.getData("text/plain"));
    if (values.length === 1) {
      if (runIds.length > 1) fill(runIds, key, values[0]);
      else commit(current.id, key, values[0]);
      return;
    }
    if (key === "page") {
      setMessage("Type page numbers one page at a time.");
      return;
    }
    const start = runIds.length > 1 ? rows.findIndex((r) => r.id === runIds[0]) : selIndex;
    const targets = rows.slice(start).filter((r) => !r.removed).slice(0, values.length);
    if (targets.length > CONFIRM_ABOVE && !window.confirm(`Paste over the ${columnLabel(key)} on ${targets.length} rows?`)) return;
    targets.forEach((r, i) => commit(r.id, key, values[i]));
    setOffer(null);   // the pasted rows below are the answer to "change them too?"
  }

  function onEditKey(e: React.KeyboardEvent) {
    const edit = editRef.current;
    if (!edit) return;
    const index = rows.findIndex((r) => r.id === edit.id);
    if (e.key === "Enter" || e.key === "Tab") {
      e.preventDefault();
      endEdit(true);
      if (e.key === "Enter") select(index + (e.shiftKey ? -1 : 1), edit.col);
      else select(index, edit.col + (e.shiftKey ? -1 : 1));
      focusGrid();
    } else if (e.key === "Escape") {
      e.preventDefault();
      endEdit(false);
      focusGrid();
    }
  }

  // ---- the screen ----

  if (loadError) return <div><Topbar /><div className="container"><div className="card error">{loadError}</div></div></div>;
  if (!job) return <div><Topbar /><div className="container">Loading...</div></div>;
  if (job.status !== "ready") {
    return (
      <div>
        <Topbar crumb={`${job.university} ${job.year}`} />
        <div className="container">
          <div className="card">
            {job.status === "failed"
              ? <div className="error">This booklet could not be read. {job.error_message?.split("\n")[0]}</div>
              : <><p>This booklet is still being read. The sheet opens here when it is ready.</p><ProcessingProgress job={job} /></>}
          </div>
        </div>
      </div>
    );
  }

  const [first, last] = windowRange(view.top, view.height, ROW_HEIGHT, rows.length);
  const problem = current?.page_id != null ? problems.get(current.page_id) : undefined;
  const changed = current && key && isChanged(current, key);
  const keptCount = records.length - removedCount;

  return (
    <div className="sheet-screen">
      <Topbar crumb={`${job.university} ${job.year}`} />

      <div className="sheet-bar">
        <div className="title">
          <b>{job.university} {job.year}</b> &middot; {keptCount} rows
          <div>Uploaded by {job.uploaded_by_name} &middot; {job.filenames.join(", ")}</div>
        </div>
        <span className={`saved-state ${saving ? "busy" : ""}`} role="status">{saving ? "Saving..." : "\u2713 Saved"}</span>
        <input className="sheet-search" value={query} placeholder="Find a name or matric number" aria-label="Find a name or matric number"
               onChange={(e) => { setQuery(e.target.value); setAnchor(null); if (grid.current) grid.current.scrollTop = 0; }} />
        <button type="button" className="btn secondary" onClick={goToNext} title="Go to the next shaded cell">Next to check</button>
        {removedCount > 0 && (
          <label><input type="checkbox" checked={showRemoved} onChange={(e) => setShowRemoved(e.target.checked)} /> Show removed ({removedCount})</label>
        )}
        <button type="button" className={`btn ${job.finished_at ? "secondary" : ""}`} onClick={toggleFinished}>
          {job.finished_at ? "\u2713 Finished \u00b7 reopen" : "Mark as finished"}
        </button>
        <a className="btn secondary" href={exportUrl(jobId, "xlsx")}>Download Excel</a>
        <a className="link-btn" href={exportUrl(jobId, "csv")}>CSV</a>
        {pageStatus?.available && (pageStatus.ready
          ? <a className="btn secondary" href={pageImagesUrl(jobId)} title="One PNG per page, named by its printed page number, with a manifest.csv">
              Download page images ({pageStatus.pages})
            </a>
          : <span className="btn secondary" aria-disabled="true" style={{ opacity: 0.45, cursor: "not-allowed" }}
                  title="Every page needs one page number first">Download page images</span>)}
      </div>

      {error && <div className="notice bad" role="alert">{error}
        <button type="button" className="link-btn" onClick={() => setError("")}>Dismiss</button></div>}
      {pageStatus?.available && !pageStatus.ready && pageStatus.problems.length > 0 && (
        <div className="notice warn">
          {pageStatus.problems.length} booklet page{pageStatus.problems.length === 1 ? " needs" : "s need"} a page number
          before the page images can be downloaded.
          <button type="button" className="btn secondary" onClick={goToPageProblem}>Show me</button>
        </div>
      )}
      {offer && (
        <div className="notice" role="status">
          {offer.ids.length} row{offer.ids.length === 1 ? "" : "s"} below still {offer.ids.length === 1 ? "has" : "have"}{" "}
          {columnLabel(offer.key)} &ldquo;{offer.old || "(blank)"}&rdquo;.
          <button type="button" className="btn secondary" onClick={() => { fill(offer.ids, offer.key, offer.value); setOffer(null); focusGrid(); }}>
            Change {offer.ids.length === 1 ? "it" : "them"} too
          </button>
          <button type="button" className="link-btn" onClick={() => { setOffer(null); focusGrid(); }}>No</button>
        </div>
      )}
      {lastRemoved !== null && (
        <div className="notice" role="status">
          Row {records.find((r) => r.id === lastRemoved)?.row_index! + 1} is left out of the downloads.
          <button type="button" className="link-btn" onClick={() => setRemoved(lastRemoved, false)}>Undo</button>
        </div>
      )}
      {message && <div className="notice" role="status">{message}
        <button type="button" className="link-btn" onClick={() => setMessage("")}>OK</button></div>}

      <div className="grid" ref={grid} tabIndex={0} role="grid" aria-label="Extracted records"
           onKeyDown={onGridKey} onCopy={onCopy} onPaste={onPaste}
           onScroll={(e) => {
             const top = e.currentTarget.scrollTop;
             setView((v) => ({ ...v, top }));
             // Scrolling the row being typed in out of view would take its box away: save it first.
             const edit = editRef.current;
             if (!edit) return;
             const [from, to] = windowRange(top, view.height, ROW_HEIGHT, rows.length);
             const index = rows.findIndex((r) => r.id === edit.id);
             if (index < from || index >= to) { endEdit(true); focusGrid(); }
           }}>
        <table style={{ width: TABLE_WIDTH }}>
          <colgroup>
            <col style={{ width: NUM_WIDTH }} />
            {COLUMNS.map((c) => <col key={c.key} style={{ width: c.width }} />)}
            <col style={{ width: TOOLS_WIDTH }} />
          </colgroup>
          <thead>
            <tr>
              <th className="num">#</th>
              {COLUMNS.map((c) => <th key={c.key} className={`col-${c.key}`}>{c.label}</th>)}
              <th />
            </tr>
          </thead>
          <tbody>
            {first > 0 && <tr className="spacer"><td colSpan={COLUMNS.length + 2} style={{ height: first * ROW_HEIGHT }} /></tr>}
            {rows.slice(first, last).map((r) => (
              <tr key={r.id} className={r.removed ? "removed" : r.added ? "added" : ""}>
                <td className="num">{r.row_index + 1}</td>
                {COLUMNS.map((c, col) => {
                  const shade = r.removed ? "" : cellShade(r, c.key, problemPages);
                  const selected = sel?.id === r.id && sel.col === col;
                  const inRange = sel?.col === col && run.has(r.id);
                  const isEditing = editing?.id === r.id && editing.col === col;
                  const tip = shade === "changed" ? `The tool read: ${r.original_fields[c.key] || "(blank)"}`
                    : shade === "doubt" ? reasonText(r.flag_reason) : r[c.key];
                  return (
                    <td key={c.key} title={tip} aria-selected={selected}
                        className={`col-${c.key} ${shade} ${selected ? "selected" : ""} ${inRange ? "in-range" : ""} ${isEditing ? "editing" : ""}`}
                        onMouseDown={(e) => {
                          if (isEditing) return;
                          e.preventDefault();
                          endEdit(true);
                          select(rows.indexOf(r), col, e.shiftKey);
                          focusGrid();
                        }}
                        onDoubleClick={() => startEdit(r.id, col)}>
                      {isEditing ? (
                        <input autoFocus value={editing.draft} aria-label={`${c.label}, row ${r.row_index + 1}`}
                               onChange={(e) => { editRef.current = { ...editing, draft: e.target.value }; setEditing(editRef.current); }}
                               onBlur={() => endEdit(true)} onKeyDown={onEditKey} />
                      ) : r[c.key]}
                    </td>
                  );
                })}
                <td className="row-tools">
                  <button type="button" className="link-btn" tabIndex={-1}
                          title={r.removed ? "Put this row back into the downloads" : "Leave this row out of the downloads. It can be put back."}
                          onClick={() => setRemoved(r.id, !r.removed)}>
                    {r.removed ? "Put back" : "Remove"}
                  </button>
                </td>
              </tr>
            ))}
            {last < rows.length && <tr className="spacer"><td colSpan={COLUMNS.length + 2} style={{ height: (rows.length - last) * ROW_HEIGHT }} /></tr>}
          </tbody>
        </table>
        {rows.length === 0 && <div className="container">No rows match.</div>}
      </div>

      <div className="panel">
        <div className="panel-info">
          {!current || !key ? (
            <p>Click a cell to see the booklet around that row. Type to change it; it saves by itself.
              Orange cells are names to check, red cells are pages that need a number, blue cells have been changed.</p>
          ) : (
            <>
              <h3>Row {current.row_index + 1}: {current.name || "(type the name)"}</h3>
              {current.added && <p>You added this row.</p>}
              {isDoubtfulName(current) && !current.removed && <p className="why">{reasonText(current.flag_reason)}</p>}
              {problem && (
                <p className="bad">
                  {problem.detail}
                  {problem.suggested && (
                    <><br /><button type="button" className="btn secondary" onClick={() => { commit(current.id, "page", problem.suggested); focusGrid(); }}>
                      Use {problem.suggested} for this page
                    </button></>
                  )}
                </p>
              )}
              {changed && (
                <p>The tool read {columnLabel(key)}: <b>{current.original_fields[key] || "(blank)"}</b>{" "}
                  <button type="button" className="link-btn" onClick={() => { commit(current.id, key, String(current.original_fields[key] ?? "")); focusGrid(); }}>
                    Use that again
                  </button></p>
              )}
              {runIds.length > 1 && key !== "page" && (
                <button type="button" className="btn" onClick={() => { fillDown(); focusGrid(); }}>
                  Fill down {runIds.length - 1} row{runIds.length === 2 ? "" : "s"} (Ctrl+D)
                </button>
              )}
              <button type="button" className="btn secondary" onClick={add}>Add a row below</button>
              <button type="button" className="btn secondary" onClick={() => setRemoved(current.id, !current.removed)}>
                {current.removed ? "Put this row back" : "Remove this row"}
              </button>
              {current.pageno_image && (
                <button type="button" className="btn secondary" onClick={() => setShowNumber((v) => !v)}>
                  {showNumber ? "Show the names" : "Show the page number"}
                </button>
              )}
              {key !== "page" && <p style={{ color: "#888" }}>To change many rows: click the first cell, then Shift-click the last, then Ctrl+D.</p>}
              {key === "page" && <p style={{ color: "#888" }}>The picture shows the bottom then the top edge of the page. A number typed here applies to the whole page.</p>}
            </>
          )}
        </div>
        {current ? <Picture row={current} showNumber={showNumber} onEnlarge={setLightbox} /> : <div className="picture" />}
      </div>

      <div id="lightbox" className={lightbox ? "open" : ""} onClick={() => setLightbox(null)}>
        {lightbox && <img src={lightbox} alt="" />}
      </div>
    </div>
  );
}

"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import Topbar from "@/lib/Topbar";
import {
  NotAdminError, activityExportUrl, getActivity, getActivitySummary, getToken,
  type ActivityEntry, type ActivitySummary,
} from "@/lib/api";
import { NO_FILTERS, activityQuery, browserOffset, dayLabel, describeChange, type ActivityFilters } from "@/lib/activity";

const SUMMARY_COLUMNS: Record<string, string> = {
  edit: "Edits", fill: "Fill downs", add_row: "Rows added", review: "Marked reviewed", remove: "Removed",
  page_number: "Page numbers set",
};

function localDay(d: Date): string {
  const p = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
}

function Details({ e }: { e: ActivityEntry }) {
  const d = e.details;
  if (!d) return null;
  if (d.changes?.length) {
    return <ul className="activity-changes">{d.changes.map((c, i) => <li key={i}>{describeChange(c)}</li>)}</ul>;
  }
  if (d.files?.length) return <div className="activity-sub">{d.files.join(", ")}</div>;
  return null;
}

export default function ActivityPage() {
  const [filters, setFilters] = useState<ActivityFilters>(NO_FILTERS);
  const [entries, setEntries] = useState<ActivityEntry[] | null>(null);
  const [next, setNext] = useState<number | null>(null);
  const [actions, setActions] = useState<Record<string, string>>({});
  const [summary, setSummary] = useState<ActivitySummary | null>(null);
  const [error, setError] = useState("");
  const [notAdmin, setNotAdmin] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  // The download link carries the sign-in token, which only exists in the browser; leaving it out of the
  // server-rendered page keeps that page and the browser's first render identical.
  const [mounted, setMounted] = useState(false);
  useEffect(() => setMounted(true), []);

  const offset = typeof window === "undefined" ? 0 : browserOffset();

  // The summary covers the dates picked, or the last 14 days when none are.
  const summaryQuery = useCallback(() => {
    const today = new Date();
    const from = new Date(today.getTime() - 13 * 86400000);
    return activityQuery({ ...NO_FILTERS, dateFrom: filters.dateFrom || localDay(from), dateTo: filters.dateTo || localDay(today) }, offset);
  }, [filters.dateFrom, filters.dateTo, offset]);

  const load = useCallback(async () => {
    setError("");
    try {
      const [page, sum] = await Promise.all([
        getActivity(activityQuery(filters, offset, { limit: 100 })),
        getActivitySummary(summaryQuery()),
      ]);
      setEntries(page.entries);
      setNext(page.next_before_id);
      setActions(page.actions);
      setSummary(sum);
    } catch (e: any) {
      if (e instanceof NotAdminError) setNotAdmin(true);
      else setError(e.message || "Could not load the activity log");
    }
  }, [filters, offset, summaryQuery]);

  useEffect(() => {
    if (!getToken()) {
      window.location.href = "/login";
      return;
    }
    load();
  }, [load]);

  async function loadMore() {
    if (next === null) return;
    setLoadingMore(true);
    try {
      const page = await getActivity(activityQuery(filters, offset, { limit: 100, before: next }));
      setEntries((cur) => [...(cur || []), ...page.entries]);
      setNext(page.next_before_id);
    } catch (e: any) {
      setError(e.message || "Could not load more");
    } finally {
      setLoadingMore(false);
    }
  }

  // A kind of work nobody did in the period gets no column.
  const shownActions = summary ? summary.actions.filter((a) => summary.rows.some((r) => r[a])) : [];

  const set = (patch: Partial<ActivityFilters>) => setFilters((f) => ({ ...f, ...patch }));

  if (notAdmin) {
    return (
      <>
        <Topbar />
        <div className="container"><div className="card">Only administrators can see this page.</div></div>
      </>
    );
  }

  return (
    <>
      <Topbar />
      <div className="container">
        <h1 style={{ fontSize: 20, marginTop: 0 }}>Activity</h1>

        <div className="card">
          <div className="activity-filters">
            <div className="field">
              <label>Person</label>
              <select value={filters.user} onChange={(e) => set({ user: e.target.value })}>
                <option value="">Everyone</option>
                {summary?.people.map((p) => <option key={p.id} value={p.id}>{p.name || p.email}</option>)}
              </select>
            </div>
            <div className="field">
              <label>What happened</label>
              <select value={filters.action} onChange={(e) => set({ action: e.target.value })}>
                <option value="">Everything</option>
                {Object.entries(actions).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
              </select>
            </div>
            <div className="field">
              <label>Job number</label>
              <input value={filters.job} inputMode="numeric" placeholder="e.g. 12" onChange={(e) => set({ job: e.target.value })} />
            </div>
            <div className="field">
              <label>From</label>
              <input type="date" value={filters.dateFrom} onChange={(e) => set({ dateFrom: e.target.value })} />
            </div>
            <div className="field">
              <label>To</label>
              <input type="date" value={filters.dateTo} onChange={(e) => set({ dateTo: e.target.value })} />
            </div>
          </div>
          <div className="activity-actions">
            <button className="btn secondary" onClick={() => setFilters(NO_FILTERS)}>Clear filters</button>
            <a className="btn secondary" href={mounted ? activityExportUrl(activityQuery(filters, offset)) : "#"}>Download as CSV</a>
          </div>
        </div>

        {error && <div className="card error">{error}</div>}

        <div className="card">
          <h2 className="activity-h">Work done each day</h2>
          <div className="activity-sub">
            {filters.dateFrom || filters.dateTo ? "For the dates chosen above." : "The last 14 days."} Each change counts once, so a row edited three times counts three.
          </div>
          {summary === null ? <div className="activity-sub">Loading...</div> : summary.rows.length === 0 ? (
            <div className="activity-sub">No review work in this period.</div>
          ) : (
            <table className="jobs">
              <thead>
                <tr><th>Day</th><th>Person</th>{shownActions.map((a) => <th key={a}>{SUMMARY_COLUMNS[a] || a}</th>)}</tr>
              </thead>
              <tbody>
                {summary.rows.map((r) => (
                  <tr key={`${r.day}-${r.user_id}`}>
                    <td>{dayLabel(r.day)}</td>
                    <td>{r.name}</td>
                    {shownActions.map((a) => <td key={a}>{r[a] || ""}</td>)}
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>

        <div className="card">
          <h2 className="activity-h">Everything that happened</h2>
          {entries === null ? <div className="activity-sub">Loading...</div> : entries.length === 0 ? (
            <div className="activity-sub">Nothing matches these filters.</div>
          ) : (
            <table className="jobs">
              <thead>
                <tr><th>When</th><th>Who</th><th>What</th><th>Job</th></tr>
              </thead>
              <tbody>
                {entries.map((e) => (
                  <tr key={e.id}>
                    <td className="activity-when">{new Date(e.at).toLocaleString()}</td>
                    <td>
                      {e.name || e.email || "Unknown"}
                      {e.action === "login_failed" && <span className="activity-sub"> (tried {e.email})</span>}
                      {e.ip && <div className="activity-sub">{e.ip}</div>}
                    </td>
                    <td>
                      <span className={`activity-tag ${e.action}`}>{e.label}</span>
                      <div>{e.summary}</div>
                      <Details e={e} />
                    </td>
                    <td>{e.job_id ? <Link href={`/jobs/${e.job_id}`} className="job-link">#{e.job_id}</Link> : ""}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          {next !== null && (
            <div style={{ marginTop: 14 }}>
              <button className="btn secondary" onClick={loadMore} disabled={loadingMore}>{loadingMore ? "Loading..." : "Show older entries"}</button>
            </div>
          )}
        </div>
      </div>
    </>
  );
}

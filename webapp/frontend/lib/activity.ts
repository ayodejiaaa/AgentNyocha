// The Activity page's filters, turned into the query string the API takes. Kept apart from the
// page so it can be tested without a browser.

export type ActivityFilters = {
  user: string;       // a person's id, or "" for everyone
  action: string;     // an action name, or "" for all
  job: string;        // a job number as typed, or ""
  dateFrom: string;   // YYYY-MM-DD, or ""
  dateTo: string;
};

export const NO_FILTERS: ActivityFilters = { user: "", action: "", job: "", dateFrom: "", dateTo: "" };

const DAY = /^\d{4}-\d{2}-\d{2}$/;

// `tzOffsetMinutes` is how far the viewer's clock is AHEAD of UTC (Lagos: 60), so a "day" in the filter
// means the viewer's own day. The browser's getTimezoneOffset() has the opposite sign - see browserOffset().
export function activityQuery(f: ActivityFilters, tzOffsetMinutes: number, extra: Record<string, string | number> = {}): string {
  const params = new URLSearchParams();
  if (/^\d+$/.test(f.user)) params.set("user", f.user);
  if (f.action) params.set("action", f.action);
  const job = f.job.trim().replace(/^#/, "");
  if (/^\d+$/.test(job)) params.set("job", job);
  if (DAY.test(f.dateFrom)) params.set("date_from", f.dateFrom);
  if (DAY.test(f.dateTo)) params.set("date_to", f.dateTo);
  params.set("tz_offset", String(Math.trunc(tzOffsetMinutes) || 0));
  for (const [k, v] of Object.entries(extra)) params.set(k, String(v));
  return params.toString();
}

export function browserOffset(): number {
  return -new Date().getTimezoneOffset() || 0;   // "|| 0" turns -0 into 0
}

// "2026-12-17" -> "Thu 17 Dec 2026", without going through a Date in the viewer's own zone (which could shift the day).
export function dayLabel(day: string): string {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(day);
  if (!m) return day;
  const d = new Date(Date.UTC(+m[1], +m[2] - 1, +m[3]));
  const names = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
  const months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  return `${names[d.getUTCDay()]} ${d.getUTCDate()} ${months[d.getUTCMonth()]} ${d.getUTCFullYear()}`;
}

// What a change looked like, for the details line: grade: "A" -> "B".
export type FieldChange = { field: string; old: string; new: string };

export function describeChange(c: FieldChange): string {
  const show = (v: string) => (v === "" ? "(blank)" : `"${v}"`);
  return `${c.field}: ${show(c.old)} → ${show(c.new)}`;
}

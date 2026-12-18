import { test } from "node:test";
import assert from "node:assert/strict";
import { NO_FILTERS, activityQuery, dayLabel, describeChange } from "./activity";

test("no filters sends only the viewer's time zone", () => {
  assert.equal(activityQuery(NO_FILTERS, 60), "tz_offset=60");
});

test("every filter that is set is sent, and none that is not", () => {
  const q = new URLSearchParams(activityQuery(
    { user: "3", action: "edit", job: "12", dateFrom: "2026-12-01", dateTo: "2026-12-18" }, 60));
  assert.deepEqual(Object.fromEntries(q), { user: "3", action: "edit", job: "12", date_from: "2026-12-01", date_to: "2026-12-18", tz_offset: "60" });
});

test("a job typed with a # is accepted, and junk is dropped rather than sent", () => {
  assert.equal(new URLSearchParams(activityQuery({ ...NO_FILTERS, job: "#7" }, 0)).get("job"), "7");
  const q = new URLSearchParams(activityQuery({ ...NO_FILTERS, job: "abc", user: "x; DROP", dateFrom: "yesterday", dateTo: "2026-1-1" }, 0));
  assert.deepEqual([...q.keys()], ["tz_offset"]);
});

test("the extra paging value rides along", () => {
  assert.equal(new URLSearchParams(activityQuery(NO_FILTERS, 0, { before: 40, limit: 100 })).get("before"), "40");
});

test("a time zone behind UTC keeps its sign, and a missing one is 0", () => {
  assert.equal(new URLSearchParams(activityQuery(NO_FILTERS, -300)).get("tz_offset"), "-300");
  assert.equal(new URLSearchParams(activityQuery(NO_FILTERS, NaN)).get("tz_offset"), "0");
});

test("a day is labelled as itself whatever zone the viewer is in", () => {
  assert.equal(dayLabel("2026-12-17"), "Thu 17 Dec 2026");
  assert.equal(dayLabel("2026-01-01"), "Thu 1 Jan 2026");
  assert.equal(dayLabel("not a day"), "not a day");
});

test("a change reads old then new, and shows blanks plainly", () => {
  assert.equal(describeChange({ field: "grade", old: "A", new: "B" }), 'grade: "A" → "B"');
  assert.equal(describeChange({ field: "grade", old: "", new: "B" }), 'grade: (blank) → "B"');
});

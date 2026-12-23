import test from "node:test";
import assert from "node:assert";
import {
  COLUMNS, cellShade, idsBetween, insertRow, isChanged, matches, nextToCheck, pastedValues, rowsBelowSaying, visibleRows,
  windowRange, type ColumnKey, type SheetRow,
} from "./sheet";

function row(id: number, over: Partial<SheetRow> = {}): SheetRow {
  const fields = Object.fromEntries(COLUMNS.map((c) => [c.key, ""])) as Record<ColumnKey, string>;
  const base = { ...fields, name: `AJAYI Sample ${id}`, faculty: "Science", page: "45", ...over };
  return {
    id, row_index: id, page_id: 1, confidence: "high", flag_reason: "", removed: false, added: false,
    original_fields: Object.fromEntries(COLUMNS.map((c) => [c.key, base[c.key]])), ...base,
  };
}

test("fourteen columns, matric number right after the name", () => {
  assert.equal(COLUMNS.length, 14);
  assert.deepEqual(COLUMNS.slice(0, 2).map((c) => c.key), ["name", "matric_number"]);
});

test("a cell is changed only when it differs from what the tool read", () => {
  const r = row(1);
  assert.equal(isChanged(r, "name"), false);
  assert.equal(isChanged({ ...r, name: "Other" }, "name"), true);
  assert.equal(isChanged({ ...r, name: "Other", added: true }, "name"), false);
  assert.equal(isChanged({ ...r, original_fields: {}, matric_number: "" }, "matric_number"), false);
  // older jobs stored the page number the tool read as a number
  assert.equal(isChanged({ ...r, original_fields: { page: 45 as unknown as string } }, "page"), false);
});

test("shading", () => {
  const none = new Set<number>();
  const doubtful = row(1, { confidence: "low", flag_reason: "single_word_name" });
  assert.equal(cellShade(doubtful, "name", none), "doubt");
  assert.equal(cellShade(doubtful, "faculty", none), "");
  assert.equal(cellShade({ ...doubtful, name: "Fixed" }, "name", none), "changed");
  assert.equal(cellShade(row(2, { confidence: "medium", flag_reason: "page_number_uncertain" }), "name", none), "");
  assert.equal(cellShade(row(3), "page", new Set([1])), "problem");
  assert.equal(cellShade(row(3), "name", new Set([1])), "");
});

test("next to check steps through doubtful names, and through a problem page once", () => {
  const rows = [row(1), row(2, { confidence: "low" }), row(3, { page_id: 2 }), row(4, { page_id: 2 }),
    row(5, { confidence: "low", removed: true })];
  const problems = new Set([2]);
  assert.deepEqual(nextToCheck(rows, 0, problems), { index: 1, key: "name" });
  assert.deepEqual(nextToCheck(rows, 1, problems), { index: 2, key: "page" });
  assert.deepEqual(nextToCheck(rows, 2, problems), { index: 1, key: "name" });   // not row 4, the same page
  assert.equal(nextToCheck([row(1)], 0, new Set()), null);
  assert.equal(nextToCheck([], 0, problems), null);
});

test("search by name or matric number, words in any order", () => {
  const r = row(1, { name: "DANJUMA Invented Placeholder", matric_number: "170404012" });
  assert.equal(matches(r, "placeholder invented"), true);
  assert.equal(matches(r, "0404012"), true);
  assert.equal(matches(r, "bello"), false);
});

test("removed rows are hidden unless asked for, and a blank new row is never hidden", () => {
  const rows = [row(1), row(2, { removed: true }), row(3, { added: true, name: "" })];
  assert.deepEqual(visibleRows(rows, "", false).map((r) => r.id), [1, 3]);
  assert.deepEqual(visibleRows(rows, "", true).map((r) => r.id), [1, 2, 3]);
  assert.deepEqual(visibleRows(rows, "nobody", false).map((r) => r.id), [3]);
});

test("a range of rows, either way round, without removed ones", () => {
  const rows = [row(1), row(2, { removed: true }), row(3), row(4)];
  assert.deepEqual(idsBetween(rows, 2, 0), [1, 3]);
  assert.deepEqual(idsBetween(rows, 2, 3), [3, 4]);
});

test("rows below that still carry the old heading", () => {
  const rows = [row(1), row(2), row(3, { removed: true, faculty: "Law" }), row(4), row(5, { faculty: "Arts" }), row(6)];
  assert.deepEqual(rowsBelowSaying(rows, 1, "faculty", "Science"), [2, 4]);
  assert.deepEqual(rowsBelowSaying(rows, 1, "name", "AJAYI Sample 1"), []);   // not a heading
  assert.deepEqual(rowsBelowSaying(rows, 1, "page", "45"), []);
});

test("a new row goes in its place and pushes the rest down", () => {
  const rows = insertRow([row(1), row(2), row(3)], row(9, { row_index: 2 }));
  assert.deepEqual(rows.map((r) => [r.id, r.row_index]), [[1, 1], [9, 2], [2, 3], [3, 4]]);
  assert.deepEqual(insertRow([row(1)], row(9, { row_index: 2 })).map((r) => r.id), [1, 9]);
});

test("only the rows in view are drawn", () => {
  assert.deepEqual(windowRange(0, 300, 30, 1000, 2), [0, 12]);
  assert.deepEqual(windowRange(3000, 300, 30, 1000, 2), [98, 112]);
  assert.deepEqual(windowRange(29700, 300, 30, 1000, 2), [988, 1000]);
  assert.deepEqual(windowRange(9000, 300, 30, 5, 2), [5, 5]);   // scrolled past a list that just got shorter
});

test("pasting from a spreadsheet", () => {
  assert.deepEqual(pastedValues("Science\r\n"), ["Science"]);
  assert.deepEqual(pastedValues("A\tx\nB\ty\n"), ["A", "B"]);
  assert.deepEqual(pastedValues("A\n\nC"), ["A", "", "C"]);
});

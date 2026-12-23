// The rules of the review sheet: its columns, which cells are shaded, how a fill or a new row works.
// Kept apart from the page so they can be tested without a browser.

export type ColumnKey =
  | "name" | "matric_number" | "faculty" | "department" | "course" | "degree" | "grade" | "distinction_notes"
  | "year" | "year_note" | "page" | "programme" | "affiliated_institution" | "country";

export type Column = { key: ColumnKey; label: string; width: number };

// The same fourteen columns, in the same order, as the Excel file.
export const COLUMNS: Column[] = [
  { key: "name", label: "Name", width: 240 },
  { key: "matric_number", label: "Matric number", width: 130 },
  { key: "faculty", label: "Faculty", width: 190 },
  { key: "department", label: "Department", width: 190 },
  { key: "course", label: "Course", width: 170 },
  { key: "degree", label: "Degree", width: 110 },
  { key: "grade", label: "Grade", width: 250 },
  { key: "distinction_notes", label: "Distinction notes", width: 150 },
  { key: "year", label: "Year", width: 100 },
  { key: "year_note", label: "Year note", width: 130 },
  { key: "page", label: "Page", width: 64 },
  { key: "programme", label: "Programme", width: 120 },
  { key: "affiliated_institution", label: "Affiliated institution", width: 180 },
  { key: "country", label: "Country", width: 100 },
];

// Columns that come from a heading in the booklet: when one is wrong, the rows under it are usually
// wrong in the same way.
const HEADING_COLUMNS: ColumnKey[] = ["faculty", "department", "course", "degree", "grade", "distinction_notes", "year",
  "year_note", "programme", "affiliated_institution", "country"];

export type SheetRow = Record<ColumnKey, string> & {
  id: number;
  row_index: number;
  page_id: number | null;
  confidence: string;
  flag_reason: string;
  removed: boolean;
  added: boolean;                                  // typed in by the reviewer
  original_fields: Record<string, string> | null;  // what the tool first read
};

const REASONS: Record<string, string> = {
  single_word_name: "Only one word. It may be the second line of a name that is already on another row.",
  low_ocr_confidence: "The scan was hard to read here. Check every letter of the name.",
  name_not_in_vocabulary: "The tool does not know this name. Check the spelling against the picture.",
  unrecognized_name_and_auto_repaired: "The tool repaired this line and does not know the name. Check it is complete.",
  auto_repaired_line: "The tool repaired this line. Check the name is complete and not joined to another.",
  gender_marker_in_name: "An (F) or (M) marker may be stuck in the name.",
  matric_number_in_name: "Part of a matric number may be stuck in the name.",
  low_letter_ratio: "This may not be a name at all.",
};

export function reasonText(flagReason: string): string {
  return REASONS[flagReason] || "The tool was not sure about this name.";
}

/** Whether a person changed this cell from what the tool read. A typed-in row has nothing to compare with. */
export function isChanged(row: SheetRow, key: ColumnKey): boolean {
  if (row.added || !row.original_fields) return false;
  return String(row.original_fields[key] ?? "").trim() !== String(row[key] ?? "").trim();
}

/** The tool was unsure of this name and nobody has changed it. (An uncertain page number shades the page instead.) */
export function isDoubtfulName(row: SheetRow): boolean {
  return row.confidence !== "high" && row.flag_reason !== "page_number_uncertain" && !isChanged(row, "name");
}

export type Shade = "" | "problem" | "doubt" | "changed";

/** `problemPages` are the pages still holding up the page-image download. */
export function cellShade(row: SheetRow, key: ColumnKey, problemPages: Set<number>): Shade {
  if (key === "page" && row.page_id !== null && problemPages.has(row.page_id)) return "problem";
  if (isChanged(row, key)) return "changed";
  if (key === "name" && isDoubtfulName(row)) return "doubt";
  return "";
}

/** The next shaded cell below `from` (wrapping round), or null. A page that needs a number is one stop,
 *  not one for each of its rows. */
export function nextToCheck(rows: SheetRow[], from: number, problemPages: Set<number>): { index: number; key: ColumnKey } | null {
  const herePage = rows[from]?.page_id ?? null;
  for (let step = 1; step <= rows.length; step++) {
    const index = (from + step + rows.length) % rows.length;
    const row = rows[index];
    if (row.removed) continue;
    if (isDoubtfulName(row)) return { index, key: "name" };
    if (row.page_id !== null && problemPages.has(row.page_id) && row.page_id !== herePage) return { index, key: "page" };
  }
  return null;
}

/** Every word typed must appear in the name or matric number, in any order, ignoring capitals. */
export function matches(row: SheetRow, query: string): boolean {
  const words = query.toLowerCase().split(/\s+/).filter(Boolean);
  const text = `${row.name} ${row.matric_number}`.toLowerCase();
  return words.every((w) => text.includes(w));
}

/** The rows on screen. A blank row just added is always shown, so a search can't hide what is being typed. */
export function visibleRows<T extends SheetRow>(rows: T[], query: string, showRemoved: boolean): T[] {
  return rows.filter((r) => (showRemoved || !r.removed) && ((r.added && !r.name) || matches(r, query)));
}

/** Ids of the rows from one position to another, either way round, leaving removed rows out. */
export function idsBetween(rows: SheetRow[], a: number, b: number): number[] {
  return rows.slice(Math.min(a, b), Math.max(a, b) + 1).filter((r) => !r.removed).map((r) => r.id);
}

/** After a heading is corrected on one row: the unbroken run of rows below it that still say what it
 *  used to say. Removed rows neither count nor end the run. */
export function rowsBelowSaying(rows: SheetRow[], id: number, key: ColumnKey, oldValue: string): number[] {
  if (!HEADING_COLUMNS.includes(key)) return [];
  const start = rows.findIndex((r) => r.id === id);
  if (start < 0) return [];
  const found: number[] = [];
  for (const row of rows.slice(start + 1)) {
    if (row.removed) continue;
    if (row[key] !== oldValue) break;
    found.push(row.id);
  }
  return found;
}

/** Puts a new row where the server put it, moving the rows below down by one. */
export function insertRow<T extends SheetRow>(rows: T[], added: T): T[] {
  const moved = rows.map((r) => (r.row_index >= added.row_index ? { ...r, row_index: r.row_index + 1 } : r));
  const at = moved.findIndex((r) => r.row_index > added.row_index);
  return at < 0 ? [...moved, added] : [...moved.slice(0, at), added, ...moved.slice(at)];
}

/** Which rows to draw: only those in view (plus a few), so a booklet of many thousands stays quick. */
export function windowRange(scrollTop: number, viewHeight: number, rowHeight: number, count: number, extra = 8): [number, number] {
  const first = Math.max(0, Math.floor(scrollTop / rowHeight) - extra);
  const last = Math.min(count, Math.ceil((scrollTop + viewHeight) / rowHeight) + extra);
  return [Math.min(first, last), last];
}

/** Text pasted from a spreadsheet: one value per line, only the first column of each. */
export function pastedValues(text: string): string[] {
  const lines = text.replace(/\r/g, "").replace(/\n$/, "").split("\n");
  return lines.map((line) => line.split("\t")[0]);
}

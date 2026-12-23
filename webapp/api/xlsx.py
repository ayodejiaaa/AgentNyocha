"""Writes one sheet of text as an .xlsx file, with nothing but the standard library.

Every cell is stored as text and formatted as text, so Excel never turns a
matric number into 1.7E+08, drops a leading zero, reads "2019/2020" as a date
or runs something that starts with "=" - here or after someone edits the file.
"""

import io
import re
import zipfile
from xml.sax.saxutils import escape, quoteattr

# Characters XML 1.0 cannot hold at all; OCR can produce them.
_ILLEGAL = re.compile("[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")

_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_RELS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PKG = "http://schemas.openxmlformats.org/package/2006"
_HEAD = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'

_CONTENT_TYPES = (
    f'{_HEAD}<Types xmlns="{_PKG}/content-types">'
    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="xml" ContentType="application/xml"/>'
    '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
    '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
    '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
    '</Types>')
_ROOT_RELS = (f'{_HEAD}<Relationships xmlns="{_PKG}/relationships">'
              f'<Relationship Id="rId1" Type="{_RELS}/officeDocument" Target="xl/workbook.xml"/></Relationships>')
_BOOK_RELS = (f'{_HEAD}<Relationships xmlns="{_PKG}/relationships">'
              f'<Relationship Id="rId1" Type="{_RELS}/worksheet" Target="worksheets/sheet1.xml"/>'
              f'<Relationship Id="rId2" Type="{_RELS}/styles" Target="styles.xml"/></Relationships>')
# style 0: default; 1: text ("@" is built-in format 49); 2: bold text for the header
_STYLES = (f'{_HEAD}<styleSheet xmlns="{_MAIN}">'
           '<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font><font><b/><sz val="11"/><name val="Calibri"/></font></fonts>'
           '<fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill></fills>'
           '<borders count="1"><border/></borders>'
           '<cellStyleXfs count="1"><xf/></cellStyleXfs>'
           '<cellXfs count="3"><xf xfId="0"/>'
           '<xf numFmtId="49" xfId="0" applyNumberFormat="1"/>'
           '<xf numFmtId="49" fontId="1" xfId="0" applyNumberFormat="1" applyFont="1"/></cellXfs>'
           '</styleSheet>')


def column_letter(index: int) -> str:
    """0 -> A, 25 -> Z, 26 -> AA."""
    letters = ""
    index += 1
    while index:
        index, rest = divmod(index - 1, 26)
        letters = chr(65 + rest) + letters
    return letters


def _cell(ref: str, value: str, style: int) -> str:
    if value == "":
        return f'<c r="{ref}" s="{style}"/>'
    return (f'<c r="{ref}" s="{style}" t="inlineStr"><is><t xml:space="preserve">'
            f'{escape(_ILLEGAL.sub("", value))}</t></is></c>')


def build(headers: list[str], rows: list[list], sheet_name: str = "Records") -> bytes:
    letters = [column_letter(i) for i in range(len(headers))]
    table = [list(headers)] + [["" if v is None else str(v) for v in row] for row in rows]
    widths = [min(60, max(8, max(len(line[i]) for line in table) + 2)) for i in range(len(headers))]
    cols = "".join(f'<col min="{i + 1}" max="{i + 1}" width="{w}" style="1" customWidth="1"/>' for i, w in enumerate(widths))
    data = "".join(
        f'<row r="{n}">' + "".join(_cell(f"{letters[i]}{n}", v, 2 if n == 1 else 1) for i, v in enumerate(line)) + "</row>"
        for n, line in enumerate(table, start=1))
    last = f"{letters[-1]}{len(table)}"
    sheet = (f'{_HEAD}<worksheet xmlns="{_MAIN}">'
             '<sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews>'
             f'<cols>{cols}</cols><sheetData>{data}</sheetData><autoFilter ref="A1:{last}"/></worksheet>')
    name = re.sub(r"[\[\]:*?/\\]", " ", _ILLEGAL.sub("", sheet_name)).strip()[:31] or "Records"
    workbook = (f'{_HEAD}<workbook xmlns="{_MAIN}" xmlns:r="{_RELS}">'
                f'<sheets><sheet name={quoteattr(name)} sheetId="1" r:id="rId1"/></sheets></workbook>')
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for path, xml in (("[Content_Types].xml", _CONTENT_TYPES), ("_rels/.rels", _ROOT_RELS),
                          ("xl/workbook.xml", workbook), ("xl/_rels/workbook.xml.rels", _BOOK_RELS),
                          ("xl/styles.xml", _STYLES), ("xl/worksheets/sheet1.xml", sheet)):
            z.writestr(path, xml.encode("utf-8"))
    return out.getvalue()

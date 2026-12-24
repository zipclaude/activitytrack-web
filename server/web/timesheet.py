# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Flavio Visentin <flavio-activitytrack@infraconsulting.it>
"""
The timesheet: the activities of a period in the owner's spreadsheet (issue #74), as ODS, XLSX and CSV. Its columns
and formulas are fixed, in Italian whatever the language of the page: it is a document for the customer, not a table
of the web. Both files are written here, a few XML parts in a zip: no library is needed.

The sheet reckons  Tempo = Alle - Dalle - Pause + Viaggio,  the travel being outside of Dalle-Alle. An activity has
its travels among its segments, so a row says: Dalle-Alle the span of the work, Pause all that is not work inside
it (a travel in the middle too), Viaggio all the travel. Tempo is then the reported time, work and travel rounded
with the owner's rules (reporting.py), and the times shown are rounded to agree with it.
"""

import io
import re
import zipfile
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from xml.sax.saxutils import escape, quoteattr

from django.utils import timezone

HEAD = ("Day", "Data", "Dalle", "Alle", "Pause", "Viaggio", "Tempo", "Spese", "Km", "Flag", "Azienda", "Cliente", "Desc", "Note",
        "Orario Dec.")
WEEKDAYS = ("lun", "mar", "mer", "gio", "ven", "sab", "dom")
# column widths in cm
WIDTHS = (0.889, 1.653, 1.349, 1.349, 1.349, 1.349, 1.972, 2.535, 1.469, 1.445, 3.69, 3.69, 9.209, 3.374, 2.258)
# the rows ready to be filled by hand, with their formulas, up to the total's
LAST = 100
SPARE = 10


@dataclass
class Row:
    """One activity on one day; minutes from its midnight (more than 1440: past the next one)."""
    day: date
    start: int
    end: int
    pause: int
    travel: int
    expenses: int  # cents
    km: float | None
    company: str
    client: str
    activity: str
    notes: str
    person: str = ""
    tags: str = ""  # the column Flag

    @property
    def time(self):
        return self.end - self.start - self.pause + self.travel


def row(record, quantum, person=""):
    """The Row of a report record (reports._records); [quantum] = the minutes the owner's work is rounded to."""
    x, e = record["x"], record["e"]
    midnight = datetime.combine(x.day, datetime.min.time())

    def minute(t):
        return int((timezone.localtime(t).replace(tzinfo=None) - midnight).total_seconds() // 60)

    start = minute(x.work_start or x.start) // quantum * quantum
    # inside the work: pauses, and travels between two works; to the nearest quantum
    gap = 0
    if x.work_start:
        inside = int(x.work_end.timestamp() - x.work_start.timestamp()) - x.work
        gap = (max(inside, 0) + quantum * 30) // (quantum * 60) * quantum
    return Row(
        x.day, start, start + x.r_work + gap, gap, x.r_travel, record["expenses"] or 0, record["km"] or None,
        e.company.name if e.company else "", e.client.name if e.client else "", e.activity or "", e.notes or "", person,
        " ".join(e.tags or []))


def sheets(rows):
    """[(name, rows)]: one sheet, or one for each person when there are more."""
    people = {}
    for r in rows:
        people.setdefault(r.person, []).append(r)
    if len(people) < 2:
        return [("Sheet1", rows)]
    out, used = [], set()
    for person, mine in sorted(people.items(), key=lambda p: p[0].casefold()):
        # what a sheet's name may not hold in a spreadsheet, 31 characters at most
        base = re.sub(r"[\[\]:*?/\\']", " ", _clean(person)).strip()[:31] or "-"
        name, n = base, 2
        while name.casefold() in used:
            name, n = f"{base[:27]} {n}", n + 1
        used.add(name.casefold())
        out.append((name, mine))
    return out


def filename(company, since, until):
    """Rendicontazione_<company>_2026-09 for a whole month, else with both days."""
    whole = since.day == 1 and until == (since.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    period = f"{since:%Y-%m}" if whole else f"{since.isoformat()}_{until.isoformat()}"
    name = re.sub(r"[^\w.-]+", "", _clean(company or ""))
    return "_".join(p for p in ("Rendicontazione", name, period) if p)


def _clean(text):
    """Without the characters XML does not allow."""
    return re.sub("[^\t\n\r\u0020-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]", "", text or "")


def hm(minutes):
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _number(value):
    return f"{value:.10f}".rstrip("0").rstrip(".") or "0"


def _decimal(minutes):
    """The sheet's MOD(hours + 24; 24)."""
    return minutes / 60 % 24


def csv_rows(rows, safe):
    """The head and the rows of the CSV, Italian numbers; a last column says the person when there are more."""
    people = len({r.person for r in rows}) > 1

    def comma(value):
        return _number(round(value, 2)).replace(".", ",")

    yield list(HEAD) + (["Persona"] if people else [])
    for r in rows:
        yield [
            WEEKDAYS[r.day.weekday()], f"{r.day:%d/%m/%Y}", hm(r.start % 1440), hm(r.end % 1440), hm(r.pause) if r.pause else "",
            hm(r.travel) if r.travel else "", hm(r.time) if r.time else "", comma(r.expenses / 100) if r.expenses else "",
            comma(r.km) if r.km else "", safe(r.tags), safe(r.company), safe(r.client), safe(r.activity), safe(r.notes),
            comma(_decimal(r.time)) if r.time else "",
        ] + ([safe(r.person)] if people else [])


def _total_row(rows):
    return max(LAST, len(rows) + 1 + SPARE)


def _zip(parts):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, text in parts:
            # the type first and not compressed, as OpenDocument wants
            z.writestr(name, text, zipfile.ZIP_STORED if name == "mimetype" else zipfile.ZIP_DEFLATED)
    return out.getvalue()


# --- OpenDocument --------------------------------------------------------------------------------------------

ODS_TYPE = "application/vnd.oasis.opendocument.spreadsheet"
_NS = " ".join(f'xmlns:{k}="urn:oasis:names:tc:opendocument:xmlns:{v}:1.0"' for k, v in (
    ("office", "office"), ("style", "style"), ("text", "text"), ("table", "table"), ("number", "datastyle"),
    ("fo", "xsl-fo-compatible"), ("svg", "svg-compatible"))) + (
    # OpenFormula has a version of its own: with another one every formula is an error
    ' xmlns:of="urn:oasis:names:tc:opendocument:xmlns:of:1.2" office:version="1.3"')
_HEAD = '<?xml version="1.0" encoding="UTF-8"?>\n'


def _ods_styles():
    def cell(name, data="", fill="", center=False, wrap=False, border=True):
        return (
            f'<style:style style:name="{name}" style:family="table-cell" style:parent-style-name="Default"'
            + (f' style:data-style-name="{data}"' if data else "") + '><style:table-cell-properties style:vertical-align="middle"'
            + (f' fo:background-color="{fill}"' if fill else "") + (' fo:border="0.06pt solid #000000"' if border else "")
            + (' fo:wrap-option="wrap"' if wrap else "") + (' style:text-align-source="fix"' if center else "") + "/>"
            + ('<style:paragraph-properties fo:text-align="center"/>' if center else "") + "</style:style>")

    def digits(*parts):
        return "".join(p if p.startswith("<") else f"<number:text>{p}</number:text>" for p in parts)

    day, month = '<number:day number:style="long"/>', '<number:month number:style="long"/>'
    hours, minutes = '<number:hours number:style="long"/>', '<number:minutes number:style="long"/>'
    return (
        '<number:date-style style:name="Nday"><number:day-of-week/></number:date-style>'
        f'<number:date-style style:name="Ndate">{digits(day, "/", month, "/", "<number:year/>")}</number:date-style>'
        f'<number:time-style style:name="Ntime">{digits(hours, ":", minutes)}</number:time-style>'
        '<number:number-style style:name="Nmoney"><number:number number:decimal-places="2" number:min-decimal-places="2" '
        'number:min-integer-digits="1"/></number:number-style>'
        + "".join(f'<style:style style:name="co{i}" style:family="table-column"><style:table-column-properties '
                  f'style:column-width="{w}cm"/></style:style>' for i, w in enumerate(WIDTHS))
        + '<style:style style:name="ro" style:family="table-row"><style:table-row-properties style:use-optimal-row-height="true"/>'
          '</style:style>'
        + cell("head", fill="#ffcc99") + cell("headc", fill="#ffcc99", center=True)
        + cell("day", "Nday", "#ffffcc") + cell("date", "Ndate") + cell("time", "Ntime", center=True)
        + cell("sum", "Ntime", "#ffffcc", True) + cell("dec", fill="#ffffcc") + cell("money", "Nmoney") + cell("plain")
        + cell("wrap", wrap=True))


def _ods_cell(style, kind="", value="", text="", formula=""):
    out = f'<table:table-cell table:style-name="{style}"' + (f" table:formula={quoteattr(formula)}" if formula else "")
    if kind:
        attribute = {"date": "date-value", "time": "time-value", "float": "value"}.get(kind)
        out += f' office:value-type="{kind}"' + (f' office:{attribute}="{value}"' if attribute else "")
    if not text:
        return out + "/>"
    paragraphs = "".join(f"<text:p>{_ods_text(p)}</text:p>" for p in text.splitlines())
    return f"{out}>{paragraphs}</table:table-cell>"


def _ods_text(text):
    """Spaces in a row and tabs, which XML would fold."""
    text = escape(text).replace("\t", "<text:tab/>")
    return re.sub(" {2,}", lambda m: f' <text:s text:c="{len(m.group()) - 1}"/>', text)


def _ods_row(n, r):
    def time(minutes, style="time", formula=""):
        value = f"PT{minutes // 60:02d}H{minutes % 60:02d}M00S"
        return _ods_cell(style, "time", value, hm(minutes % 1440), formula)

    def words(text, style="plain"):
        text = _clean(text)
        return _ods_cell(style, "string", "", text) if text else _ods_cell(style)

    day = f'of:=IF([.$B{n}]="";"";[.$B{n}])'
    span = f"[.$D{n}]-[.$C{n}]-[.$E{n}]+[.$F{n}]"
    total, dec = f'of:=IF({span}=0;"";{span})', f'of:=IF([.$G{n}]="";"";MOD([.$G{n}]*24+24;24))'
    if r is None:
        cells = [_ods_cell("day", "string", formula=day), _ods_cell("date")] + [_ods_cell("time")] * 4 + [
            _ods_cell("sum", "string", formula=total), _ods_cell("money")] + [_ods_cell("plain")] * 4 + [_ods_cell("wrap")] * 2 + [
            _ods_cell("dec", "string", formula=dec)]
        return cells
    iso, hours = r.day.isoformat(), _number(round(_decimal(r.time), 6))
    return [
        _ods_cell("day", "date", iso, WEEKDAYS[r.day.weekday()], day), _ods_cell("date", "date", iso, f"{r.day:%d/%m/%y}"),
        time(r.start), time(r.end), time(r.pause) if r.pause else _ods_cell("time"), time(r.travel) if r.travel else _ods_cell("time"),
        time(r.time, "sum", total) if r.time else _ods_cell("sum", "string", formula=total),
        _ods_cell("money", "float", _number(r.expenses / 100), f"{r.expenses / 100:.2f}") if r.expenses else _ods_cell("money"),
        _ods_cell("plain", "float", _number(r.km), _number(r.km)) if r.km else _ods_cell("plain"),
        words(r.tags), words(r.company), words(r.client), words(r.activity, "wrap"), words(r.notes, "wrap"),
        _ods_cell("dec", "float", hours, hours.replace(".", ","), dec) if r.time else _ods_cell("dec", "string", formula=dec),
    ]


def ods(rows):
    body, ranges = [], []
    for i, (name, mine) in enumerate(sheets(rows)):
        last = _total_row(mine)
        lines = [[_ods_cell("headc" if 2 <= c <= 6 else "head", "string", "", h) for c, h in enumerate(HEAD)]]
        lines += [_ods_row(n, mine[n - 2] if n - 2 < len(mine) else None) for n in range(2, last)]
        hours = _number(round(sum(_decimal(r.time) for r in mine), 6))
        lines.append(['<table:table-cell table:number-columns-repeated="14"/>',
                      _ods_cell("dec", "float", hours, hours.replace(".", ","), f"of:=SUM([.O2:.O{last - 1}])")])
        body.append(
            f"<table:table table:name={quoteattr(name)}>"
            + "".join(f'<table:table-column table:style-name="co{c}"/>' for c in range(len(HEAD)))
            + "".join(f'<table:table-row table:style-name="ro">{"".join(cells)}</table:table-row>' for cells in lines) + "</table:table>")
        ranges.append(f'<table:database-range table:name="__Anonymous_Sheet_DB__{i}" '
                      f"table:target-range-address={quoteattr(f"'{name}'.A1:'{name}'.O{last - 1}")} table:display-filter-buttons=\"true\"/>")
    content = (f"{_HEAD}<office:document-content {_NS}><office:automatic-styles>{_ods_styles()}</office:automatic-styles><office:body>"
               f"<office:spreadsheet>{''.join(body)}<table:database-ranges>{''.join(ranges)}</table:database-ranges></office:spreadsheet>"
               "</office:body></office:document-content>")
    styles = (f'{_HEAD}<office:document-styles {_NS}><office:font-face-decls><style:font-face style:name="Arial" svg:font-family="Arial"/>'
              '</office:font-face-decls><office:styles><style:style style:name="Default" style:family="table-cell"><style:text-properties '
              'style:font-name="Arial" fo:font-size="10pt"/></style:style></office:styles></office:document-styles>')
    manifest = (f'{_HEAD}<manifest:manifest xmlns:manifest="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0" manifest:version="1.3">'
                f'<manifest:file-entry manifest:full-path="/" manifest:version="1.3" manifest:media-type="{ODS_TYPE}"/>'
                + "".join(f'<manifest:file-entry manifest:full-path="{p}" manifest:media-type="text/xml"/>' for p in ("content.xml", "styles.xml"))
                + "</manifest:manifest>")
    return _zip([("mimetype", ODS_TYPE), ("content.xml", content), ("styles.xml", styles), ("META-INF/manifest.xml", manifest)])


# --- Office Open XML -----------------------------------------------------------------------------------------

XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PACKAGE = "http://schemas.openxmlformats.org/package/2006"
# the cell formats, in the order of cellXfs: number format, fill, border, centred, wrapped
_XFS = {
    "none": (0, 0, 0, False, False), "head": (0, 2, 1, False, False), "headc": (0, 2, 1, True, False), "day": (164, 3, 1, False, False),
    "date": (165, 0, 1, False, False), "time": (166, 0, 1, True, False), "sum": (166, 3, 1, True, False), "dec": (0, 3, 1, False, False),
    "money": (2, 0, 1, False, False), "plain": (0, 0, 1, False, False), "wrap": (0, 0, 1, False, True),
}
_STYLE = {name: i for i, name in enumerate(_XFS)}


def _xlsx_styles():
    xfs = "".join(
        f'<xf numFmtId="{n}" fontId="0" fillId="{fill}" borderId="{border}" xfId="0" applyNumberFormat="1" applyFill="1" applyBorder="1" '
        f'applyAlignment="1"><alignment vertical="center"{" horizontal=" + chr(34) + "center" + chr(34) if center else ""}'
        f'{" wrapText=" + chr(34) + "1" + chr(34) if wrap else ""}/></xf>'
        for n, fill, border, center, wrap in _XFS.values())
    fills = "".join(f'<fill><patternFill patternType="solid"><fgColor rgb="FF{c}"/></patternFill></fill>' for c in ("FFCC99", "FFFFCC"))
    side = "".join(f'<{s} style="thin"><color rgb="FF000000"/></{s}>' for s in ("left", "right", "top", "bottom"))
    return (
        f'{_HEAD}<styleSheet xmlns="{_MAIN}"><numFmts count="3"><numFmt numFmtId="164" formatCode="ddd"/>'
        '<numFmt numFmtId="165" formatCode="dd/mm/yy"/><numFmt numFmtId="166" formatCode="hh:mm"/></numFmts>'
        '<fonts count="1"><font><sz val="10"/><name val="Arial"/></font></fonts>'
        f'<fills count="4"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill>{fills}</fills>'
        f'<borders count="2"><border><left/><right/><top/><bottom/><diagonal/></border><border>{side}<diagonal/></border></borders>'
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
        f'<cellXfs count="{len(_XFS)}">{xfs}</cellXfs><cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>')


def _xlsx_row(n, r):
    """The cells of the row [n]: (column, style, value, formula); a value is a number, a text or None."""
    span = f"$D{n}-$C{n}-$E{n}+$F{n}"
    day, total, dec = f'IF($B{n}="","",$B{n})', f'IF({span}=0,"",{span})', f'IF($G{n}="","",MOD($G{n}*24+24,24))'
    if r is None:
        return [("day", "", day), ("date", None, "")] + [("time", None, "")] * 4 + [("sum", "", total), ("money", None, "")] + [
            ("plain", None, "")] * 4 + [("wrap", None, "")] * 2 + [("dec", "", dec)]
    serial = (r.day - date(1899, 12, 30)).days
    return [
        ("day", serial, day), ("date", serial, ""), ("time", r.start / 1440, ""), ("time", r.end / 1440, ""),
        ("time", r.pause / 1440 if r.pause else None, ""), ("time", r.travel / 1440 if r.travel else None, ""),
        ("sum", r.time / 1440 if r.time else "", total), ("money", r.expenses / 100 if r.expenses else None, ""), ("plain", r.km or None, ""),
        ("plain", _clean(r.tags) or None, ""), ("plain", _clean(r.company) or None, ""), ("plain", _clean(r.client) or None, ""),
        ("wrap", _clean(r.activity) or None, ""), ("wrap", _clean(r.notes) or None, ""),
        ("dec", _decimal(r.time) if r.time else "", dec),
    ]


def _xlsx_cells(n, cells):
    out = []
    for c, (style, value, formula) in enumerate(cells):
        head = f'<c r="{chr(65 + c)}{n}" s="{_STYLE[style]}"'
        f = f"<f>{escape(formula)}</f>" if formula else ""
        if value is None:
            out.append(f"{head}/>")
        elif not isinstance(value, str):
            # every digit: 11:00 with ten decimals is 10:59:59
            out.append(f"{head}>{f}<v>{value!r}</v></c>")
        elif formula:
            out.append(f'{head} t="str">{f}<v>{escape(value)}</v></c>')
        else:
            # a cell holds 32767 characters at most
            out.append(f'{head} t="inlineStr"><is><t xml:space="preserve">{escape(value[:32767])}</t></is></c>')
    return f'<row r="{n}">{"".join(out)}</row>'


def xlsx(rows):
    parts, names = [], []
    for i, (name, mine) in enumerate(sheets(rows), 1):
        last = _total_row(mine)
        lines = [_xlsx_cells(1, [("headc" if 2 <= c <= 6 else "head", h, "") for c, h in enumerate(HEAD)])]
        lines += [_xlsx_cells(n, _xlsx_row(n, mine[n - 2] if n - 2 < len(mine) else None)) for n in range(2, last)]
        lines.append(_xlsx_cells(last, [("none", None, "")] * 14 + [("dec", sum(_decimal(r.time) for r in mine), f"SUM(O2:O{last - 1})")]))
        # a character of the default font is about 0.19 cm
        cols = "".join(f'<col min="{c}" max="{c}" width="{w / 0.19:.2f}" customWidth="1"/>' for c, w in enumerate(WIDTHS, 1))
        parts.append((f"xl/worksheets/sheet{i}.xml", f'{_HEAD}<worksheet xmlns="{_MAIN}"><cols>{cols}</cols><sheetData>{"".join(lines)}</sheetData>'
                      f'<autoFilter ref="A1:O{last - 1}"/></worksheet>'))
        names.append(f'<sheet name={quoteattr(name)} sheetId="{i}" r:id="rId{i}"/>')
    n = len(names)
    # recalculated at the opening, whatever the program thinks of the values here
    book = (f'{_HEAD}<workbook xmlns="{_MAIN}" xmlns:r="{_REL}"><sheets>{"".join(names)}</sheets><calcPr calcId="0" fullCalcOnLoad="1"/></workbook>')
    links = "".join(f'<Relationship Id="rId{i}" Type="{_REL}/worksheet" Target="worksheets/sheet{i}.xml"/>' for i in range(1, n + 1))
    kind = "application/vnd.openxmlformats-officedocument.spreadsheetml"
    types = (
        f'{_HEAD}<Types xmlns="{_PACKAGE}/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        f'<Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="{kind}.sheet.main+xml"/>'
        f'<Override PartName="/xl/styles.xml" ContentType="{kind}.styles+xml"/>'
        + "".join(f'<Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="{kind}.worksheet+xml"/>' for i in range(1, n + 1)) + "</Types>")
    return _zip([
        ("[Content_Types].xml", types),
        ("_rels/.rels", f'{_HEAD}<Relationships xmlns="{_PACKAGE}/relationships"><Relationship Id="rId1" Type="{_REL}/officeDocument" '
                        'Target="xl/workbook.xml"/></Relationships>'),
        ("xl/workbook.xml", book),
        ("xl/_rels/workbook.xml.rels", f'{_HEAD}<Relationships xmlns="{_PACKAGE}/relationships">{links}<Relationship Id="rId{n + 1}" '
                                       f'Type="{_REL}/styles" Target="styles.xml"/></Relationships>'),
        ("xl/styles.xml", _xlsx_styles()),
    ] + parts)

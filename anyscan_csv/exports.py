"""Turn a recording into files that open well elsewhere: a readable CSV, an Excel workbook,
a plain-text summary, a chart picture, or a ZIP of several of these."""

from __future__ import annotations

import csv
import io
import zipfile
from datetime import datetime
from pathlib import Path
from xml.sax.saxutils import escape

from .hints import hints
from .recording import Recording, fmt_duration, fmt_num, fmt_size

FORMATS = {
    "pdf": ("PDF report", ".pdf"),
    "clean": ("Readable CSV", ".csv"),
    "xlsx": ("Excel workbook", ".xlsx"),
    "original": ("Original CSV (as the app saved it)", ".csv"),
    "summary": ("Summary text", ".txt"),
    "png": ("Chart picture", ".png"),
}


def safe_cell(v: str) -> str:
    """A CSV cell spreadsheets won't run as a formula: text starting with = + - @ tab or CR gets
    a leading apostrophe. Numbers such as -3.5 stay numbers."""
    if v and v[0] in "=+-@\t\r":
        try:
            float(v)
        except ValueError:
            return "'" + v
    return v


def safe_name(name: str) -> str:
    """A folder/file name that is safe inside a ZIP and on any file system."""
    s = "".join("_" if (c < " " or c in '\\/:*?"<>|') else c for c in name).strip(". ")
    return s or "recording"


def _time_str(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000).strftime("%Y-%m-%d %H:%M:%S.") + f"{ms % 1000:03d}"


def clean_csv_text(rec: Recording) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(["Time", "Elapsed (s)"] + [safe_cell(it.label) for it in rec.items])
    el = rec.elapsed
    for i, ms in enumerate(rec.times_ms):
        w.writerow([_time_str(ms), f"{el[i]:.3f}"] + [safe_cell(it.raw[i]) for it in rec.items])
    return buf.getvalue()


def write_clean_csv(rec: Recording, out: Path) -> Path:
    # BOM so Excel reads units like "°C" as UTF-8.
    out.write_text("﻿" + clean_csv_text(rec), encoding="utf-8", newline="")
    return out


def summary_text(rec: Recording, car: str = "", notes: str = "") -> str:
    lines = []
    title = rec.name + (f" — {car}" if car else "")
    lines.append(title)
    lines.append("=" * len(title))
    if rec.start:
        lines.append(f"Recorded: {rec.start:%a %d %b %Y, %H:%M:%S}")
    total = f" ({fmt_duration(rec.span_s)} incl. {len(rec.pauses)} pause(s))" if rec.pauses else ""
    lines.append(f"Duration: {fmt_duration(rec.active_s)}{total}")
    lines.append(f"Samples: {rec.samples} ({rec.rate_hz:.1f} per second)")
    if notes:
        lines.append(f"Notes: {notes}")
    lines.append("")
    rows = [("Item", "Unit", "Min", "Avg", "Max")]
    for it in rec.items:
        s = it.stats()
        if s["n"]:
            d = min(max(s["decimals"], 0), 3)
            rows.append((it.name, it.unit, fmt_num(s["min"], d), fmt_num(s["avg"], max(d, 1)), fmt_num(s["max"], d)))
        else:
            rows.append((it.name, it.unit, "-", ", ".join(t for t, _ in s["texts"]) or "-", "-"))
    widths = [max(len(r[i]) for r in rows) for i in range(5)]
    for j, r in enumerate(rows):
        lines.append("  ".join(c.ljust(widths[i]) if i < 2 else c.rjust(widths[i]) for i, c in enumerate(r)).rstrip())
        if j == 0:
            lines.append("  ".join("-" * w for w in widths))
    hs = hints(rec)
    if hs:
        lines.append("")
        lines.append("Hints (simple rules, not a diagnosis):")
        mark = {"good": "OK   ", "watch": "WATCH", "bad": "CHECK", "info": "NOTE "}
        for h in hs:
            lines.append(f"  {mark[h.level]} {h.title}: {h.detail}")
    for w in rec.warnings:
        lines.append(f"Note: {w}")
    return "\n".join(lines) + "\n"


# -- xlsx (written by hand: no extra packages needed) -------------------------------------------

def _col(n: int) -> str:
    s = ""
    n += 1
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def _cell(ref: str, v, style: int = 0) -> str:
    st = f' s="{style}"' if style else ""
    if v is None or v == "":
        return f'<c r="{ref}"{st}/>' if style else ""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return f'<c r="{ref}"{st}><v>{v!r}</v></c>' if isinstance(v, float) else f'<c r="{ref}"{st}><v>{v}</v></c>'
    return f'<c r="{ref}"{st} t="inlineStr"><is><t xml:space="preserve">{escape(str(v))}</t></is></c>'


def _sheet(rows: list[list], widths: list[float], freeze: bool, styles: list[list[int]] | None = None) -> str:
    out = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
           '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">']
    if freeze:
        out.append('<sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews>')
    if widths:
        out.append("<cols>" + "".join(f'<col min="{i+1}" max="{i+1}" width="{w}" customWidth="1"/>' for i, w in enumerate(widths)) + "</cols>")
    out.append("<sheetData>")
    for r, row in enumerate(rows):
        cells = "".join(_cell(f"{_col(c)}{r+1}", v, styles[r][c] if styles and r < len(styles) and c < len(styles[r]) else 0) for c, v in enumerate(row))
        out.append(f'<row r="{r+1}">{cells}</row>')
    out.append("</sheetData></worksheet>")
    return "".join(out)


def _excel_time(ms: int) -> float:
    dt = datetime.fromtimestamp(ms / 1000)
    epoch = datetime(1899, 12, 30)
    return (dt - epoch).total_seconds() / 86400


def write_xlsx(rec: Recording, out: Path, car: str = "", notes: str = "") -> Path:
    BOLD, TIME, NUM3 = 1, 2, 3
    head = ["Time", "Elapsed (s)"] + [it.label for it in rec.items]
    data = [head]
    styles = [[BOLD] * len(head)]
    el = rec.elapsed
    for i, ms in enumerate(rec.times_ms):
        row = [_excel_time(ms), round(el[i], 3)]
        for it in rec.items:
            v = it.values[i]
            row.append(v if v is not None else (it.raw[i] or None))
        data.append(row)
        styles.append([TIME, NUM3])
    widths = [23, 11] + [min(max(len(h) * 0.9, 10), 40) for h in head[2:]]

    summ = [["Recording", rec.name]]
    if car:
        summ.append(["Car", car])
    if rec.start:
        summ.append(["Recorded", rec.start.strftime("%Y-%m-%d %H:%M:%S")])
    summ.append(["Duration", fmt_duration(rec.active_s) + (f" (+ {len(rec.pauses)} pause(s), {fmt_duration(rec.span_s)} in all)" if rec.pauses else "")])
    summ.append(["Samples", rec.samples])
    summ.append(["Samples per second", round(rec.rate_hz, 2)])
    if notes:
        summ.append(["Notes", notes])
    summ.append([])
    first_table = len(summ)
    summ.append(["Item", "Unit", "Samples", "Min", "Average", "Max", "First", "Last"])
    for it in rec.items:
        s = it.stats()
        if s["n"]:
            summ.append([it.name, it.unit, s["n"], s["min"], round(s["avg"], 4), s["max"], s["first"], s["last"]])
        else:
            summ.append([it.name, it.unit, 0, None, ", ".join(t for t, _ in s["texts"]) or None])
    hs = hints(rec)
    if hs:
        summ.append([])
        summ.append(["Hints (simple rules, not a diagnosis)"])
        for h in hs:
            summ.append([h.title, {"good": "OK", "watch": "Watch", "bad": "Check", "info": "Note"}[h.level], h.detail])
    sstyles = [[BOLD] for _ in summ]
    sstyles[first_table] = [BOLD] * 8

    styles_xml = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                  '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                  '<numFmts count="1"><numFmt numFmtId="164" formatCode="yyyy-mm-dd hh:mm:ss.000"/></numFmts>'
                  '<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font><font><b/><sz val="11"/><name val="Calibri"/></font></fonts>'
                  '<fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill></fills>'
                  '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
                  '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
                  '<cellXfs count="4"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
                  '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/>'
                  '<xf numFmtId="164" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'
                  '<xf numFmtId="2" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/></cellXfs>'
                  '</styleSheet>')
    files = {
        "[Content_Types].xml": ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                                '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                                '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                                '<Default Extension="xml" ContentType="application/xml"/>'
                                '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
                                '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
                                '<Override PartName="/xl/worksheets/sheet2.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
                                '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
                                '</Types>'),
        "_rels/.rels": ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
                        '</Relationships>'),
        "xl/workbook.xml": ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                            '<sheets><sheet name="Data" sheetId="1" r:id="rId1"/><sheet name="Summary" sheetId="2" r:id="rId2"/></sheets></workbook>'),
        "xl/_rels/workbook.xml.rels": ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                                       '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                                       '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
                                       '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet2.xml"/>'
                                       '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
                                       '</Relationships>'),
        "xl/styles.xml": styles_xml,
        "xl/worksheets/sheet1.xml": _sheet(data, widths, True, styles),
        "xl/worksheets/sheet2.xml": _sheet(summ, [38, 12, 60, 10, 10, 10, 10, 10], False, sstyles),
    }
    tmp = out.with_name(out.name + ".part")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
        for name, body in files.items():
            z.writestr(name, body)
    tmp.replace(out)
    return out


def export(rec: Recording, fmt: str, out: Path, car: str = "", notes: str = "", chart_items=None) -> Path:
    out = Path(out)
    if fmt == "clean":
        return write_clean_csv(rec, out)
    if fmt == "xlsx":
        return write_xlsx(rec, out, car, notes)
    if fmt == "original":
        out.write_bytes(rec.path.read_bytes())
        return out
    if fmt == "summary":
        out.write_text(summary_text(rec, car, notes), encoding="utf-8")
        return out
    if fmt == "png":
        from .chart import render_png  # needs cairo
        return render_png(rec, out, chart_items, title=(car + " · " if car else "") + rec.name)
    if fmt == "pdf":
        from .report import write_pdf  # needs cairo
        return write_pdf(rec, out, car, notes, chart_items)
    raise ValueError(f"unknown format {fmt}")


def default_name(rec: Recording, fmt: str, car: str = "") -> str:
    base = rec.name
    if fmt == "clean":
        base += " (readable)"
    elif fmt == "summary":
        base += " summary"
    elif fmt == "png":
        base += " chart"
    elif fmt == "pdf":
        base += " report"
    return base + FORMATS[fmt][1]


def write_zip(recs: list[tuple[Recording, str, str]], out: Path, fmts=("pdf", "original", "clean", "xlsx", "summary", "png")) -> Path:
    """recs: (recording, car, notes). One folder per recording inside the ZIP."""
    import tempfile
    tmp = out.with_name(out.name + ".part")
    with tempfile.TemporaryDirectory() as td, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
        lines = ["AnyScan recordings", ""]
        for rec, car, notes in recs:
            folder = safe_name(rec.name)
            for f in fmts:
                try:
                    p = export(rec, f, Path(td) / default_name(rec, f, car), car, notes)
                except ImportError:
                    continue
                z.write(p, f"{folder}/{safe_name(p.name)}")
            when = f"{rec.start:%Y-%m-%d %H:%M}" if rec.start else "?"
            lines.append(f"- {rec.name}{' (' + car + ')' if car else ''}: {when}, {fmt_duration(rec.active_s)}, {len(rec.items)} items, {rec.samples} samples, {fmt_size(rec.path.stat().st_size)}")
        z.writestr("README.txt", "\n".join(lines) + "\n")
    tmp.replace(out)
    return out

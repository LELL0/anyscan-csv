"""A shareable PDF report of one recording: details, hints, per-item stats (also per engine phase)
and the chart. A4, drawn with cairo + Pango like the app."""

from __future__ import annotations

from pathlib import Path

import cairo
import gi

gi.require_version("Pango", "1.0")
gi.require_version("PangoCairo", "1.0")
from gi.repository import Pango, PangoCairo  # noqa: E402

from . import REPO_URL, __version__  # noqa: E402
from .analysis import phase_rows  # noqa: E402
from .chart import LANE_H, TITLE_H, GAP, AXIS_H, PAD, draw  # noqa: E402
from .hints import hints  # noqa: E402
from .recording import Recording, fmt_duration, fmt_num  # noqa: E402

W, H = 595.0, 842.0          # A4 in points
M = 40.0                      # margin
INK, INK2, RULE = (0.1, 0.1, 0.1), (0.4, 0.4, 0.4), (0.85, 0.85, 0.85)
LEVEL = {"good": ((0.04, 0.67, 0.14), "OK"), "watch": ((0.98, 0.70, 0.08), "Watch"),
         "bad": ((0.86, 0.24, 0.24), "Check"), "info": ((0.55, 0.55, 0.55), "Note")}


class Page:
    def __init__(self, surf):
        self.surf = surf
        self.cr = cairo.Context(surf)
        self.y = M

    def text(self, s, x=M, width=W - 2 * M, size=10, bold=False, color=INK, align="left", advance=True):
        lay = PangoCairo.create_layout(self.cr)
        lay.set_font_description(Pango.FontDescription.from_string(f"Cantarell {'Bold ' if bold else ''}{size}"))
        lay.set_width(int(width * Pango.SCALE))
        lay.set_wrap(Pango.WrapMode.WORD_CHAR)
        lay.set_alignment({"left": Pango.Alignment.LEFT, "right": Pango.Alignment.RIGHT, "center": Pango.Alignment.CENTER}[align])
        lay.set_text(s, -1)
        self.cr.set_source_rgb(*color)
        self.cr.move_to(x, self.y)
        PangoCairo.show_layout(self.cr, lay)
        h = lay.get_pixel_size()[1]
        if advance:
            self.y += h
        return h

    def rule(self, gap=6):
        self.y += gap
        self.cr.set_source_rgb(*RULE)
        self.cr.set_line_width(0.6)
        self.cr.move_to(M, self.y)
        self.cr.line_to(W - M, self.y)
        self.cr.stroke()
        self.y += gap

    def room(self, need) -> bool:
        return self.y + need <= H - M - 16

    def footer(self, n):
        y = self.y
        self.y = H - M + 4
        self.text(f"AnyScan CSV {__version__} · {REPO_URL} · page {n}", size=7, color=INK2, align="center")
        self.y = y


def write_pdf(rec: Recording, out: Path, car: str = "", notes: str = "", chart_items=None) -> Path:
    out = Path(out)
    tmp = out.with_name(out.name + ".part")
    surf = cairo.PDFSurface(str(tmp), W, H)
    pg = Page(surf)
    n = 1

    def new_page():
        nonlocal n
        pg.footer(n)
        pg.cr.show_page()
        n += 1
        pg.y = M

    pg.text(car or rec.name, size=18, bold=True)
    sub = []
    if car:
        sub.append(rec.name)
    if rec.start:
        sub.append(f"{rec.start:%A %-d %B %Y, %H:%M:%S}")
    pg.y += 2
    pg.text(" · ".join(sub), size=10, color=INK2)
    pg.y += 6
    facts = [f"Length {fmt_duration(rec.active_s)}" + (f" ({fmt_duration(rec.span_s)} with {len(rec.pauses)} pause(s))" if rec.pauses else ""),
             f"{rec.samples} samples, {rec.rate_hz:.1f} per second", f"{len(rec.items)} items"]
    pg.text("   ·   ".join(facts), size=9.5)
    if notes:
        pg.y += 4
        pg.text(f"Notes: {notes}", size=9.5)
    pg.rule(8)

    hs = hints(rec)
    if hs:
        pg.text("Hints", size=12, bold=True)
        pg.text("Simple rules of thumb: a reading aid, not a diagnosis. Read the fault codes to confirm.", size=8, color=INK2)
        pg.y += 4
        for h in hs:
            color, word = LEVEL[h.level]
            if not pg.room(40):
                new_page()
            pg.cr.set_source_rgb(*color)
            pg.cr.arc(M + 4, pg.y + 6, 3.5, 0, 6.2832)
            pg.cr.fill()
            pg.text(f"{word}: {h.title}", x=M + 14, width=W - 2 * M - 14, size=9.5, bold=True)
            pg.text(h.detail, x=M + 14, width=W - 2 * M - 14, size=8.5, color=INK2)
            pg.y += 4
        pg.rule(6)

    # per-item table, with idle / above-idle averages when both phases exist
    idle, raised = phase_rows(rec, "idle"), phase_rows(rec, "raised")
    split = len(idle) >= 3 and len(raised) >= 3
    cols = ["Item", "Unit", "Min", "Avg", "Max"] + (["Idle avg", "Above idle"] if split else [])
    widths = [190, 40, 55, 55, 55] + ([60, 60] if split else [])
    widths[0] = (W - 2 * M) - sum(widths[1:])
    if not pg.room(60):
        new_page()
    pg.text("Items", size=12, bold=True)
    pg.y += 4

    def row(cells, bold=False, color=INK):
        x = M
        hmax = 0
        for i, c in enumerate(cells):
            y0 = pg.y
            hh = pg.text(c, x=x, width=widths[i] - 4, size=8.5, bold=bold, color=color, align="left" if i < 2 else "right", advance=False)
            hmax = max(hmax, hh)
            pg.y = y0
            x += widths[i]
        pg.y += hmax + 3

    row(cols, bold=True)
    for it in rec.items:
        if not pg.room(24):
            new_page()
            row(cols, bold=True)
        s = it.stats()
        if s["n"]:
            d = min(max(s["decimals"], 0), 3)
            cells = [it.name, it.unit, fmt_num(s["min"], d), fmt_num(s["avg"], max(d, 1)), fmt_num(s["max"], d)]
            if split:
                si, sr = it.stats(idle), it.stats(raised)
                cells += [fmt_num(si["avg"], max(d, 1)) if si["n"] else "-", fmt_num(sr["avg"], max(d, 1)) if sr["n"] else "-"]
        else:
            txt = ", ".join(f"{t} ×{c}" for t, c in s["texts"]) or "-"
            y0 = pg.y
            h1 = pg.text(it.name, x=M, width=widths[0] - 4, size=8.5, advance=False)
            h2 = pg.text(txt, x=M + widths[0] + widths[1], width=sum(widths[2:]) - 4, size=8.5, align="right", advance=False)
            pg.y = y0 + max(h1, h2) + 3
            continue
        row(cells)
    for w in rec.warnings:
        pg.text(f"Note: {w}", size=8, color=INK2)

    # chart pages: as many lanes as fit
    items = list(range(len(rec.items))) if chart_items is None else list(chart_items)
    items = [i for i in items if rec.items[i].numbers]
    lane = TITLE_H + LANE_H + GAP
    while items:
        new_page()
        per = max(1, int((H - 2 * M - 30 - AXIS_H - 2 * PAD) // lane))
        part, items = items[:per], items[per:]
        pg.text("Chart", size=12, bold=True)
        pg.y += 4
        hgt = 2 * PAD + len(part) * lane + AXIS_H
        pg.cr.save()
        pg.cr.translate(M, pg.y)
        pg.cr.rectangle(0, 0, W - 2 * M, hgt)
        pg.cr.clip()
        draw(pg.cr, W - 2 * M, hgt, rec, part, dark=False)
        pg.cr.restore()
        pg.y += hgt
    pg.footer(n)
    surf.finish()
    tmp.replace(out)
    return out

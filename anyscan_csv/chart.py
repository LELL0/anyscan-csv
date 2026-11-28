"""Small-multiples chart of a recording: one lane per item, each with its own scale, on a shared
time axis with pauses cut out. Drawn with cairo, so the app and the PNG export look the same."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path

import cairo
import gi

gi.require_version("Pango", "1.0")
gi.require_version("PangoCairo", "1.0")
from gi.repository import Pango, PangoCairo  # noqa: E402

from .recording import Recording, fmt_duration, fmt_num  # noqa: E402

LANE_H = 92          # plot height per item
TITLE_H = 22         # item name row above each plot
GAP = 14
AXIS_H = 26
PAD = 14
GUTTER = 46        # room left of the plots for the scale values

THEMES = {
    False: {"surface": "#ffffff", "ink": "#191919", "ink2": "#666666", "grid": "#e7e7e7", "axis": "#c2c2c2", "line": "#257de0", "pause": "#f2a600"},
    True: {"surface": "#191919", "ink": "#efefef", "ink2": "#9c9c9c", "grid": "#303030", "axis": "#474747", "line": "#338ced", "pause": "#d28e05"},
}


def _rgb(hexs: str, a: float = 1.0):
    h = hexs.lstrip("#")
    return int(h[0:2], 16) / 255, int(h[2:4], 16) / 255, int(h[4:6], 16) / 255, a


@dataclass
class Lane:
    item: int
    top: float      # plot area top
    bottom: float
    lo: float
    hi: float


@dataclass
class Layout:
    x0: float = 0
    x1: float = 0
    t_max: float = 0
    axis: list[float] = field(default_factory=list)
    lanes: list[Lane] = field(default_factory=list)
    head: float = 0

    def x_of(self, t: float) -> float:
        return self.x0 + (t / self.t_max if self.t_max else 0) * (self.x1 - self.x0)

    def index_at(self, x: float) -> int | None:
        if not self.axis or x < self.x0 - 6 or x > self.x1 + 6:
            return None
        t = (x - self.x0) / max(1, self.x1 - self.x0) * self.t_max
        lo, hi = 0, len(self.axis) - 1
        while lo < hi:
            mid = (lo + hi) // 2
            if self.axis[mid] < t:
                lo = mid + 1
            else:
                hi = mid
        if lo > 0 and abs(self.axis[lo - 1] - t) < abs(self.axis[lo] - t):
            lo -= 1
        return lo


def needed_height(n_items: int, title: bool = False) -> int:
    head = 46 if title else 0
    return int(PAD + head + n_items * (TITLE_H + LANE_H + GAP) + AXIS_H + PAD)


def _text(cr, text, x, y, color, size=10, bold=False, align="left", font="Cantarell"):
    layout = PangoCairo.create_layout(cr)
    desc = Pango.FontDescription.from_string(f"{font} {'Bold ' if bold else ''}{size}")
    layout.set_font_description(desc)
    layout.set_text(text, -1)
    w, h = layout.get_pixel_size()
    if align == "right":
        x -= w
    elif align == "center":
        x -= w / 2
    cr.set_source_rgba(*_rgb(color))
    cr.move_to(x, y)
    PangoCairo.show_layout(cr, layout)
    return w, h


def _nice_range(lo: float, hi: float):
    if lo == hi:
        pad = abs(lo) * 0.05 or 1.0
        return lo - pad, hi + pad
    pad = (hi - lo) * 0.08
    return lo - pad, hi + pad


def _tick_step(span: float, max_ticks: int) -> float:
    for step in (1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600):
        if span / step <= max_ticks:
            return step
    return 3600 * math.ceil(span / 3600 / max_ticks)


def _mmss(t: float) -> str:
    t = int(round(t))
    return f"{t // 60}:{t % 60:02d}" if t < 3600 else f"{t // 3600}:{t % 3600 // 60:02d}:{t % 60:02d}"


def draw(cr, width: float, height: float, rec: Recording, items: list[int] | None = None, dark: bool = False,
         hover_x: float | None = None, title: str | None = None) -> Layout:
    th = THEMES[dark]
    items = list(range(len(rec.items))) if items is None else [i for i in items if 0 <= i < len(rec.items)]
    lay = Layout()
    cr.set_source_rgba(*_rgb(th["surface"]))
    cr.rectangle(0, 0, width, height)
    cr.fill()
    y = PAD
    if title:
        _text(cr, title, PAD, y, th["ink"], 14, bold=True)
        sub = []
        if rec.start:
            sub.append(f"{rec.start:%a %d %b %Y, %H:%M:%S}")
        sub.append(fmt_duration(rec.active_s) + (f" ({len(rec.pauses)} pause(s) cut out)" if rec.pauses else ""))
        sub.append(f"{rec.samples} samples, {rec.rate_hz:.1f}/s")
        _text(cr, "  ·  ".join(sub), PAD, y + 22, th["ink2"], 10)
        y += 46
    lay.head = y
    if not items or rec.samples == 0:
        _text(cr, "No data to draw" if rec.samples == 0 else "Pick items to draw", width / 2, y + 30, th["ink2"], 11, align="center")
        return lay
    axis = rec.active_axis()
    lay.axis = axis
    lay.t_max = axis[-1] if axis[-1] > 0 else 1.0
    lay.x0, lay.x1 = PAD + GUTTER, width - PAD - 4
    # Pause positions on the active axis
    pauses_x = []
    usual = rec.usual_interval_s
    el = rec.elapsed
    for p in rec.pauses:
        # first sample after the pause
        k = next((i for i, t in enumerate(el) if t > p.at_s + p.length_s - 1e-6), None)
        if k is not None:
            pauses_x.append((lay.x_of(axis[k] - usual / 2), p.length_s))

    hover_i = lay.index_at(hover_x) if hover_x is not None else None
    for idx in items:
        it = rec.items[idx]
        s = it.stats()
        label = it.label
        _text(cr, label, PAD, y, th["ink"], 10, bold=True)
        if s["n"]:
            d = min(max(s.get("decimals", 2), 0), 3)
            _text(cr, f"min {fmt_num(s['min'], d)}   avg {fmt_num(s['avg'], max(d, 1))}   max {fmt_num(s['max'], d)}", lay.x1, y, th["ink2"], 9, align="right")
        top = y + TITLE_H
        bottom = top + LANE_H
        if s["n"]:
            lo, hi = _nice_range(s["min"], s["max"])
        else:
            lo, hi = 0.0, 1.0
        lane = Lane(idx, top, bottom, lo, hi)
        lay.lanes.append(lane)
        # grid: top, middle, bottom hairlines with values at the left
        cr.set_line_width(1)
        for frac, val in ((0.0, hi), (0.5, (lo + hi) / 2), (1.0, lo)):
            gy = round(top + frac * LANE_H) + 0.5
            cr.set_source_rgba(*_rgb(th["axis"] if frac == 1.0 else th["grid"]))
            cr.move_to(lay.x0, gy)
            cr.line_to(lay.x1, gy)
            cr.stroke()
        if s["n"]:
            d = min(max(s.get("decimals", 2), 0), 3)
            for frac, val in ((0.0, hi), (1.0, lo)):
                gy = top + frac * LANE_H
                _text(cr, fmt_num(val, d), lay.x0 - 6, gy - 7, th["ink2"], 8, align="right")
        # pauses (dashed line; the first lane also says how long)
        for px, length in pauses_x:
            cr.set_source_rgba(*_rgb(th["pause"]))
            cr.set_dash([3, 3])
            cr.move_to(round(px) + 0.5, top)
            cr.line_to(round(px) + 0.5, bottom)
            cr.stroke()
            cr.set_dash([])
        # the line (gaps where a value is missing; min/max per pixel column when dense)
        if s["n"]:
            def yv(v):
                return bottom - (v - lo) / (hi - lo) * LANE_H
            cr.save()
            cr.rectangle(lay.x0, top - 1, lay.x1 - lay.x0, LANE_H + 2)
            cr.clip()
            cr.set_source_rgba(*_rgb(th["line"]))
            cr.set_line_width(2)
            cr.set_line_join(cairo.LINE_JOIN_ROUND)
            cr.set_line_cap(cairo.LINE_CAP_ROUND)
            dense = len(axis) > (lay.x1 - lay.x0) * 1.5
            pen = False
            last_col, col_min, col_max = None, None, None
            pause_starts = {k for k in range(1, len(el)) if any(abs(el[k - 1] - p.at_s) < 1e-6 for p in rec.pauses)}
            for k, v in enumerate(it.values):
                if v is None or k in pause_starts:
                    pen = False
                    if v is None:
                        continue
                x = lay.x_of(axis[k])
                yy = yv(v)
                if dense:
                    col = int(x)
                    if col == last_col and pen:
                        if yy < col_min or yy > col_max:
                            col_min, col_max = min(col_min, yy), max(col_max, yy)
                            cr.line_to(x, yy)
                        continue
                    last_col, col_min, col_max = col, yy, yy
                if pen:
                    cr.line_to(x, yy)
                else:
                    cr.move_to(x, yy)
                    # a lone point still shows up
                    cr.line_to(x + 0.01, yy)
                    pen = True
            cr.stroke()
            cr.restore()
        # pause length label on top of the line (first lane only)
        if idx == items[0]:
            for px, length in pauses_x:
                label = f"paused {fmt_duration(length)}"
                layout = PangoCairo.create_layout(cr)
                layout.set_font_description(Pango.FontDescription.from_string("Cantarell 8"))
                layout.set_text(label, -1)
                tw, tht = layout.get_pixel_size()
                cr.set_source_rgba(*_rgb(th["surface"], 0.9))
                cr.rectangle(px + 2, top + 2, tw + 6, tht + 2)
                cr.fill()
                _text(cr, label, px + 5, top + 3, th["ink2"], 8)
        # hover dot + value
        if hover_i is not None and s["n"]:
            v = it.values[hover_i]
            hx = lay.x_of(axis[hover_i])
            if v is not None:
                hy = bottom - (v - lo) / (hi - lo) * LANE_H
                cr.set_source_rgba(*_rgb(th["surface"]))
                cr.arc(hx, hy, 6, 0, 2 * math.pi)
                cr.fill()
                cr.set_source_rgba(*_rgb(th["line"]))
                cr.arc(hx, hy, 4, 0, 2 * math.pi)
                cr.fill()
            txt = (it.raw[hover_i] or "–") + (f" {it.unit}" if it.unit and it.raw[hover_i] else "")
            right = hx > (lay.x0 + lay.x1) / 2
            ty = top + 4 if v is None else min(max(hy - 22, top), bottom - 18)
            pad = 4
            layout = PangoCairo.create_layout(cr)
            layout.set_font_description(Pango.FontDescription.from_string("Cantarell Bold 9"))
            layout.set_text(txt, -1)
            tw, tht = layout.get_pixel_size()
            bx = hx - tw - 12 - pad if right else hx + 10
            cr.set_source_rgba(*_rgb(th["surface"], 0.92))
            cr.rectangle(bx - pad, ty - 1, tw + 2 * pad, tht + 2)
            cr.fill()
            _text(cr, txt, bx, ty, th["ink"], 9, bold=True)
        y = bottom + GAP
    # time axis
    ay = y - GAP + 4
    step = _tick_step(lay.t_max, max(2, int((lay.x1 - lay.x0) / 80)))
    t = 0.0
    while t <= lay.t_max + 1e-6:
        x = lay.x_of(t)
        cr.set_source_rgba(*_rgb(th["axis"]))
        cr.set_line_width(1)
        cr.move_to(round(x) + 0.5, ay)
        cr.line_to(round(x) + 0.5, ay + 4)
        cr.stroke()
        _text(cr, _mmss(t), x, ay + 5, th["ink2"], 8, align="center")
        t += step
    # crosshair over all lanes + time label
    if hover_i is not None:
        hx = lay.x_of(axis[hover_i])
        cr.set_source_rgba(*_rgb(th["ink2"], 0.7))
        cr.set_line_width(1)
        cr.move_to(round(hx) + 0.5, lay.lanes[0].top)
        cr.line_to(round(hx) + 0.5, lay.lanes[-1].bottom)
        cr.stroke()
        from datetime import datetime
        when = datetime.fromtimestamp(rec.times_ms[hover_i] / 1000)
        label = f"{when:%H:%M:%S}.{rec.times_ms[hover_i] % 1000:03d}  (+{_mmss(el[hover_i])})"
        layout = PangoCairo.create_layout(cr)
        layout.set_font_description(Pango.FontDescription.from_string("Cantarell Bold 9"))
        layout.set_text(label, -1)
        tw, tht = layout.get_pixel_size()
        bx = min(max(hx - tw / 2, lay.x0), lay.x1 - tw)
        cr.set_source_rgba(*_rgb(th["ink"]))
        cr.rectangle(bx - 5, ay + 2, tw + 10, tht + 4)
        cr.fill()
        _text(cr, label, bx, ay + 4, th["surface"], 9, bold=True)
    return lay


def render_png(rec: Recording, out: Path, items: list[int] | None = None, title: str | None = None,
               width: int = 1400, dark: bool = False, scale: int = 2) -> Path:
    n = len(rec.items) if items is None else len(items)
    h = needed_height(max(n, 1), title=True)
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, width * scale, h * scale)
    cr = cairo.Context(surf)
    cr.scale(scale, scale)
    draw(cr, width, h, rec, items, dark=dark, title=title or rec.name)
    out = Path(out)
    tmp = out.with_name(out.name + ".part")
    surf.write_to_png(str(tmp))
    tmp.replace(out)
    return out


def sparkline(cr, width: float, height: float, rec: Recording, idx: int, dark: bool = False):
    th = THEMES[dark]
    it = rec.items[idx]
    s = it.stats()
    if not s["n"] or rec.samples < 2:
        return
    lo, hi = _nice_range(s["min"], s["max"])
    axis = rec.active_axis()
    tmax = axis[-1] or 1
    cr.set_source_rgba(*_rgb(th["line"]))
    cr.set_line_width(1.5)
    cr.set_line_join(cairo.LINE_JOIN_ROUND)
    pen = False
    step = max(1, len(axis) // int(width * 2))
    for k in range(0, len(axis), step):
        v = it.values[k]
        if v is None:
            pen = False
            continue
        x = 1 + axis[k] / tmax * (width - 2)
        y = height - 1 - (v - lo) / (hi - lo) * (height - 2)
        if pen:
            cr.line_to(x, y)
        else:
            cr.move_to(x, y)
            pen = True
    cr.stroke()

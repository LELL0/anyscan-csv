"""Plain-rule hints on a recording. Same limits as the car-check skill's report guide.

They are reading aids, not a diagnosis: names differ per make, and a recording only shows the
conditions it was taken in (idle, warm-up, ...).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .analysis import phase_rows, phases, rpm_item, status_items
from .recording import Item, Recording, fmt_num

GOOD, WATCH, BAD, INFO = "good", "watch", "bad", "info"

TRIM_RE = re.compile(r"fuel\s*trim|\bstft\b|\bltft\b|fuel\s*adapt|mixture\s*adapt|lambda\s*(sensor\s*)?correction|lambda\s*control", re.I)
SHORT_RE = re.compile(r"short|\bstft\b|lambda\s*(sensor\s*)?correction|lambda\s*control", re.I)
LONG_RE = re.compile(r"long|\bltft\b|adapt", re.I)
BANK_RE = re.compile(r"bank\s*([12])|\bb([12])\b|\bb([12])s\d", re.I)
O2_RE = re.compile(r"\bo2\b|oxygen|lambda\s*sensor|heated\s*sensor", re.I)
UP_RE = re.compile(r"upstream|\bs1\b|b\ds1|sensor\s*1|front|pre[- ]?cat", re.I)
DOWN_RE = re.compile(r"downstream|\bs2\b|b\ds2|sensor\s*2|rear|post[- ]?cat", re.I)
VOLT_RE = re.compile(r"battery\s*voltage|control\s*module\s*voltage|system\s*voltage|ecu\s*voltage|supply\s*voltage|module\s*voltage", re.I)
RPM_RE = re.compile(r"engine\s*speed|\brpm\b", re.I)
COOLANT_RE = re.compile(r"coolant|engine\s*temp", re.I)


@dataclass
class Hint:
    level: str
    title: str
    detail: str
    items: tuple[int, ...] = ()


def _bank(name: str) -> str:
    m = BANK_RE.search(name)
    if not m:
        return "1"
    return next(g for g in m.groups() if g)


def _trim_level(v: float) -> str:
    a = abs(v)
    return GOOD if a <= 5 else WATCH if a <= 10 else BAD


def _trim_words(v: float) -> str:
    if abs(v) <= 5:
        return "within ±5%: good"
    side = "lean (ECU adding fuel)" if v > 0 else "rich (ECU taking fuel away)"
    return f"{side}, {'worth watching (±5–10%)' if abs(v) <= 10 else 'beyond ±10%: worth investigating'}"


def _rpm(rec: Recording) -> Item | None:
    for it in rec.items:
        if RPM_RE.search(it.name) and it.unit.lower() in ("rpm", "1/min", "r/min", ""):
            if it.numbers:
                return it
    return None


def hints(rec: Recording) -> list[Hint]:
    out: list[Hint] = []
    rpm = rpm_item(rec)
    running = None
    # steady idle: idle stretches of 8 s or more, without their first 4 s (the revs settling)
    el0 = rec.elapsed
    steady_idle = [i for p in phases(rec) if p.kind == "idle" and p.to_s - p.from_s >= 8
                   for i in p.rows if el0[i] - p.from_s >= 4 or p.first == 0] if rpm else []
    idle = phase_rows(rec, "idle") if rpm else []
    raised = phase_rows(rec, "raised") if rpm else []
    if rpm:
        s = rpm.stats()
        running = s["avg"] > 400
        if len(steady_idle) >= 10:
            si = rpm.stats(steady_idle)
            spread = si["max"] - si["min"]
            lvl = GOOD if spread <= 100 else WATCH if spread <= 200 else BAD
            where = "" if len(steady_idle) == rec.samples else f" over {len(steady_idle)} samples of steady idle"
            out.append(Hint(lvl, "Idle speed", f"{fmt_num(si['avg'], 0)} rpm average, {fmt_num(si['min'], 0)}–{fmt_num(si['max'], 0)} rpm (spread {fmt_num(spread, 0)} rpm){where}", (rpm.index,)))

    # Fuel system status (generic OBD-II): the ECU's own verdict on its mixture control.
    for st in status_items(rec):
        vals = [r.upper().replace(" ", "-") for r in st.raw if r]
        n = len(vals)
        if not n:
            continue
        cl_fault = sum(v.startswith("CL-FAULT") or v == "CL-F" for v in vals)
        ol_fault = sum(v.startswith("OL-FAULT") for v in vals)
        cl = sum(v == "CL" for v in vals)
        pct = lambda k: f"{k * 100 // n}%"
        if cl_fault / n >= 0.05:
            out.append(Hint(BAD, st.name, f"closed loop with a fault in {pct(cl_fault)} of samples: the ECU has found a problem in its oxygen-sensor feedback; a stored or pending O2 code is likely, so read the codes", (st.index,)))
        if ol_fault / n >= 0.05:
            out.append(Hint(BAD, st.name, f"open loop because of a system fault in {pct(ol_fault)} of samples: read the codes", (st.index,)))
        if cl_fault / n < 0.05 and ol_fault / n < 0.05 and cl:
            out.append(Hint(GOOD, st.name, f"normal closed loop in {pct(cl)} of samples (open loop under load, deceleration or warm-up is normal)", (st.index,)))

    # Fuel trims, per item and (when it is unambiguous) total per bank.
    banks: dict[str, dict[str, list[Item]]] = {}
    for it in rec.items:
        if it.unit != "%" or not TRIM_RE.search(it.name) or not it.numbers:
            continue
        s = it.stats()
        out.append(Hint(_trim_level(s["avg"]), it.name, f"average {s['avg']:+.1f}% ({s['min']:+.1f} to {s['max']:+.1f}): {_trim_words(s['avg'])}", (it.index,)))
        kind = "short" if SHORT_RE.search(it.name) else "long" if LONG_RE.search(it.name) else None
        nums = it.numbers
        at_limit = [i for i, v in enumerate(it.values) if v is not None and abs(v) >= 20]
        if kind == "short" and len(at_limit) / len(nums) >= 0.05:
            at_idle = len(set(at_limit) & set(idle))
            where = f", {at_idle * 100 // len(at_limit)}% of them at idle" if idle else ""
            out.append(Hint(BAD if len(at_limit) / len(nums) >= 0.15 else WATCH, f"{it.name}: at its limit",
                            f"beyond ±20% in {len(at_limit) * 100 // len(nums)}% of samples{where}: the ECU runs out of correction, so its feedback isn't working there (O2 sensor, or a real mixture fault)", (it.index,)))
        if kind == "long" and s["constant"] and s["min"] == 0 and len(nums) >= 10:
            out.append(Hint(INFO, f"{it.name}: exactly 0", "long-term trim is exactly 0: the learned values were reset not long ago (codes cleared, battery disconnected or ECU work), so trims aren't meaningful yet", (it.index,)))
        if kind:
            banks.setdefault(_bank(it.name), {"short": [], "long": []})[kind].append(it)
    for bank, kinds in sorted(banks.items()):
        if len(kinds["short"]) == 1 and len(kinds["long"]) == 1:
            st, lt = kinds["short"][0], kinds["long"][0]
            total = st.stats()["avg"] + lt.stats()["avg"]
            out.append(Hint(_trim_level(total), f"Total fuel trim bank {bank}", f"{total:+.1f}% (short {st.stats()['avg']:+.1f} + long {lt.stats()['avg']:+.1f}): {_trim_words(total)}", (st.index, lt.index)))

    # Oxygen sensors (narrowband, volts).
    for it in rec.items:
        if it.unit.upper() != "V" or not O2_RE.search(it.name) or not it.numbers:
            continue
        s = it.stats()
        if s["max"] > 1.3:
            continue  # not a narrowband sensor voltage
        if s["constant"]:
            out.append(Hint(INFO, it.name, f"never changes ({fmt_num(s['min'], 3)} V): sensor not fitted, not active yet, or the ECU shows a placeholder", (it.index,)))
            continue
        if DOWN_RE.search(it.name) and not UP_RE.search(it.name):
            continue
        # Narrowband sensors rest near 0.45 V when they give no signal (cold, dead, or no
        # exhaust heat at idle). Look at settled idle (4 s after the revs drop) vs above idle.
        el = rec.elapsed
        settled = [i for p in phases(rec) if p.kind == "idle" and p.to_s - p.from_s >= 8 for i in p.rows if el[i] - p.from_s >= 4]
        in_band = lambda rows: sum(1 for i in rows if it.values[i] is not None and 0.38 <= it.values[i] <= 0.52) / max(1, len(rows))
        if len(settled) >= 10:
            bi = in_band(settled)
            vr = sorted(v for v in (it.values[i] for i in raised) if v is not None)
            q = lambda xs, f: xs[min(len(xs) - 1, int(f * len(xs)))]
            if bi >= 0.6 and len(vr) >= 10 and q(vr, .1) < 0.3 and q(vr, .9) > 0.6 and in_band(raised) <= 0.5:
                out.append(Hint(BAD, it.name, f"sits at its resting voltage (0.38–0.52 V, no signal) in {int(bi * 100)}% of settled idle, but switches {fmt_num(q(vr, .1), 2)}–{fmt_num(q(vr, .9), 2)} V above idle. The sensor stops working when the exhaust cools at idle: the P0134 'no activity' pattern. Check the sensor, its heater and wiring, and for an exhaust leak before it", (it.index,)))
                continue
            if bi >= 0.8 and not vr:
                out.append(Hint(WATCH, it.name, f"sits at its resting voltage (0.38–0.52 V, no signal) in {int(bi * 100)}% of idle: not warm yet, or a sensor that stops working at idle (P0134 pattern). Record again warm, with a few revs to 2,500 rpm", (it.index,)))
                continue
        if s["min"] < 0.3 and s["max"] > 0.6:
            out.append(Hint(GOOD, it.name, f"swings {fmt_num(s['min'], 2)}–{fmt_num(s['max'], 2)} V, both sides of 0.45 V: switching", (it.index,)))
        elif s["min"] >= 0.6:
            out.append(Hint(BAD if s["n"] >= 30 else WATCH, it.name, f"stays high ({fmt_num(s['min'], 2)}–{fmt_num(s['max'], 2)} V): rich or sensor stuck", (it.index,)))
        elif s["max"] <= 0.3:
            out.append(Hint(BAD if s["n"] >= 30 else WATCH, it.name, f"stays low ({fmt_num(s['min'], 2)}–{fmt_num(s['max'], 2)} V): lean, air leak or sensor stuck", (it.index,)))
        else:
            slow = f"; at {rec.rate_hz:.1f} samples/s the real peaks can be missed, so check again at a higher rate (fewer items)" if rec.rate_hz < 5 else ""
            out.append(Hint(WATCH, it.name, f"stays mid-range ({fmt_num(s['min'], 2)}–{fmt_num(s['max'], 2)} V): lazy sensor, or not warm yet{slow}", (it.index,)))

    # Supply voltage.
    for it in rec.items:
        if it.unit.upper() != "V" or not VOLT_RE.search(it.name) or not it.numbers:
            continue
        s = it.stats()
        avg = s["avg"]
        if running is False:
            lvl = GOOD if avg >= 12.4 else WATCH if avg >= 12.0 else BAD
            words = "engine off: " + ("battery charged" if lvl == GOOD else "battery low" if lvl == WATCH else "battery flat or failing")
        else:
            lvl = GOOD if 13.2 <= avg <= 14.8 else WATCH if 12.8 <= avg <= 15.0 else BAD
            words = ("engine running: charging OK (13.2–14.8 V)" if lvl == GOOD else
                     "engine running: charging low" if avg < 13.2 else "engine running: charging high")
            if running is None:
                words += " (no engine speed in this recording, assumed running)"
        out.append(Hint(lvl, it.name, f"{fmt_num(avg, 2)} V average ({fmt_num(s['min'], 2)}–{fmt_num(s['max'], 2)}): {words}", (it.index,)))

    # Coolant.
    for it in rec.items:
        unit = it.unit.upper().replace("°", "").replace("DEG", "").replace(" ", "")
        if not COOLANT_RE.search(it.name) or not it.numbers or unit not in ("C", "F"):
            continue
        s = it.stats()
        fahrenheit = unit == "F"
        hi = s["max"] if not fahrenheit else (s["max"] - 32) / 1.8
        if hi > 110:
            out.append(Hint(BAD, it.name, f"reached {fmt_num(s['max'], 0)} {it.unit}: running hot", (it.index,)))
        elif hi < 70 and rec.active_s > 600:
            out.append(Hint(WATCH, it.name, f"stayed below {fmt_num(s['max'], 0)} {it.unit} for {int(rec.active_s // 60)} min: slow warm-up, thermostat?", (it.index,)))
        elif hi < 70:
            out.append(Hint(INFO, it.name, f"max {fmt_num(s['max'], 0)} {it.unit}: engine not warm yet; trims and O2 readings settle when warm", (it.index,)))
        else:
            out.append(Hint(GOOD, it.name, f"{fmt_num(s['min'], 0)}–{fmt_num(s['max'], 0)} {it.unit}", (it.index,)))

    # Frozen data: several items that never change at all.
    frozen = [it for it in rec.items if it.numbers and it.stats()["constant"]]
    if rec.samples >= 20 and len(rec.items) >= 3 and len(frozen) == len(rec.items):
        out.append(Hint(BAD, "Frozen data", "every item has the same value in every sample: the live data froze; leave Live Data and re-enter, or reconnect the dongle"))
    return out

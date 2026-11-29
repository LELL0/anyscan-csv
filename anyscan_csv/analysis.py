"""Shared analysis helpers: which item is which (RPM, fuel trims, O2, fuel system status...),
engine phases (off / idle / raised rpm), item-name synonyms, and VIN decoding."""

from __future__ import annotations

import re
from dataclasses import dataclass
from statistics import median

from .recording import Item, Recording

RPM_RE = re.compile(r"engine\s*speed|\brpm\b", re.I)
STATUS_RE = re.compile(r"fuel\s*system.*status|fuel\s*system\s*\d?\s*status|fuel\s*status", re.I)
COOLANT_RE = re.compile(r"coolant|engine\s*temp", re.I)


def rpm_item(rec: Recording) -> Item | None:
    for it in rec.items:
        if RPM_RE.search(it.name) and it.unit.lower() in ("rpm", "1/min", "r/min", "") and it.numbers:
            return it
    return None


def status_items(rec: Recording) -> list[Item]:
    return [it for it in rec.items if STATUS_RE.search(it.name) and it.text_values]


# -- phases --------------------------------------------------------------------------------------

PHASE_NAMES = {"off": "engine off", "idle": "idle", "raised": "above idle", "transition": "changing"}


@dataclass
class Phase:
    kind: str          # off | idle | raised | transition
    first: int         # sample index
    last: int
    from_s: float
    to_s: float
    rpm_avg: float

    @property
    def rows(self) -> list[int]:
        return list(range(self.first, self.last + 1))


def idle_limit(rec: Recording) -> float:
    rpm = rpm_item(rec)
    if not rpm:
        return 1100.0
    low = [v for v in rpm.values if v is not None and 300 <= v < 1100]
    if len(low) < 5:
        return 1100.0
    return min(1250.0, max(950.0, median(low) + 250))


def phases(rec: Recording, min_s: float = 3.0) -> list[Phase]:
    """Consecutive runs of off / idle / above-idle samples, by engine speed. Runs shorter than
    min_s are merged into the one before."""
    rpm = rpm_item(rec)
    if not rpm or rec.samples == 0:
        return []
    lim = idle_limit(rec)
    kinds: list[str | None] = []
    for v in rpm.values:
        kinds.append(None if v is None else "off" if v < 300 else "idle" if v < lim else "raised")
    # fill gaps with the previous kind
    last = None
    for i, k in enumerate(kinds):
        if k is None:
            kinds[i] = last
        else:
            last = k
    if kinds and kinds[0] is None:
        first = next((k for k in kinds if k), "idle")
        kinds = [k or first for k in kinds]
    el = rec.elapsed
    runs: list[list] = []
    for i, k in enumerate(kinds):
        if runs and runs[-1][0] == k:
            runs[-1][2] = i
        else:
            runs.append([k, i, i])
    # Runs shorter than min_s are passing moments (a blip of the throttle, the revs dropping
    # through idle speed), kept apart so they don't blur the steady phases.
    merged: list[list] = []
    for r in runs:
        k = r[0] if el[r[2]] - el[r[1]] >= min_s or len(runs) == 1 else "transition"
        if merged and merged[-1][0] == k:
            merged[-1][2] = r[2]
        else:
            merged.append([k, r[1], r[2]])
    out = []
    for k, a, b in merged:
        vals = [v for v in rpm.values[a:b + 1] if v is not None]
        out.append(Phase(k, a, b, el[a], el[b], sum(vals) / len(vals) if vals else 0.0))
    return out


def phase_rows(rec: Recording, kind: str, min_s: float = 0.0) -> list[int]:
    """Sample indexes in phases of this kind; with min_s, only phases lasting at least that long
    (steady idle, not the moments the revs pass through idle speed)."""
    return [i for p in phases(rec) if p.kind == kind and p.to_s - p.from_s >= min_s for i in p.rows]


# -- item names ------------------------------------------------------------------------------------

SYNONYMS = {
    "o2": ["oxygen", "o2", "lambda sensor"],
    "lambda": ["lambda", "oxygen", "o2"],
    "rpm": ["engine speed", "rpm"],
    "stft": ["short term fuel trim", "lambda sensor correction", "lambda correction", "stft"],
    "ltft": ["long term fuel trim", "fuel adaption", "fuel adaptation", "mixture adapt", "ltft"],
    "trim": ["fuel trim", "fuel adaption", "fuel adaptation", "lambda sensor correction", "lambda correction"],
    "map": ["manifold absolute pressure", "intake manifold pressure", "manifold pressure", "(map)"],
    "maf": ["mass air flow", "air flow", "maf"],
    "ect": ["coolant"],
    "coolant": ["coolant"],
    "iat": ["intake air temp", "intake air"],
    "tps": ["throttle"],
    "throttle": ["throttle"],
    "battery": ["battery voltage", "module voltage", "system voltage"],
    "voltage": ["voltage"],
    "speed": ["vehicle speed"],
    "load": ["load"],
    "status": ["fuel system", "status"],
}


def synonyms(spec: str) -> list[str]:
    return SYNONYMS.get(spec.strip().lower(), [])


# -- VIN -----------------------------------------------------------------------------------------

WMI = {
    "KMH": "Hyundai", "KMF": "Hyundai", "5NP": "Hyundai", "TMA": "Hyundai", "MAL": "Hyundai", "NLH": "Hyundai",
    "KNA": "Kia", "KND": "Kia", "KNE": "Kia", "KNM": "Renault Samsung", "U5Y": "Kia", "5XY": "Kia", "3KP": "Kia",
    "JT": "Toyota", "2T": "Toyota", "4T": "Toyota", "5T": "Toyota", "SB1": "Toyota", "NMT": "Toyota",
    "1J4": "Jeep", "1J8": "Jeep", "1C4": "Jeep/Chrysler", "3C4": "Chrysler/Jeep",
    "JN": "Nissan", "1N": "Nissan", "JH": "Honda", "1HG": "Honda", "WVW": "Volkswagen", "WAU": "Audi",
    "WBA": "BMW", "WDB": "Mercedes-Benz", "WDD": "Mercedes-Benz", "VF1": "Renault", "VF3": "Peugeot",
    "VF7": "Citroën", "ZFA": "Fiat", "1G": "GM", "1F": "Ford", "WF0": "Ford", "JM": "Mazda", "JS": "Suzuki",
    "JF": "Subaru", "KL": "Daewoo/Chevrolet", "LSG": "SAIC-GM", "LVS": "Ford China",
}
YEAR = "ABCDEFGHJKLMNPRSTVWXY123456789"  # 1980.. then repeats from 2010 (A=2010)
VIN_RE = re.compile(r"^[A-HJ-NPR-Z0-9]{17}$")
MAKE_PREFIX = {"KIA": "Kia", "HYUNDAI": "Hyundai", "TOYOTA": "Toyota", "JEEP": "Jeep", "LEXUS": "Toyota"}


def vin_make(vin: str) -> str:
    vin = vin.upper()
    return WMI.get(vin[:3]) or WMI.get(vin[:2]) or ""


def vin_year(vin: str) -> int | None:
    """Model year from the 10th character (2010-2039 cycle; older cars read 30 years too late)."""
    if len(vin) != 17 or vin[9].upper() not in YEAR:
        return None
    import datetime
    y = 2010 + YEAR.index(vin[9].upper())
    return y - 30 if y > datetime.date.today().year + 1 else y


def vin_label(vin: str) -> str:
    make = vin_make(vin) or "Car"
    year = vin_year(vin)
    return f"{make}{' ' + str(year) if year else ''} (VIN {vin})"


def make_matches(recording_make: str, vin: str) -> bool:
    """False when the recording's software make (KIA_..., TOYOTA_...) contradicts the VIN."""
    want = MAKE_PREFIX.get(recording_make.upper())
    have = vin_make(vin)
    if not want or not have:
        return True  # generic OBD-II or unknown: can't tell
    return want.lower() in have.lower()

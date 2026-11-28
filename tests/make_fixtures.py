"""Write the synthetic recordings in tests/fixtures (same format as Anyscan+, made-up values).

    python3 tests/make_fixtures.py

Times are written for the TZ below so tests give the same result on any machine.
"""

import math
import os
import random
import time
from datetime import datetime
from pathlib import Path

TZ = "EET-2EEST,M3.5.0/3,M10.5.0/4"
OUT = Path(__file__).resolve().parent / "fixtures"


def epoch_ms(name_time: str) -> int:
    os.environ["TZ"] = TZ
    time.tzset()
    return int(datetime.strptime(name_time, "%y-%m-%d %H-%M-%S").timestamp() * 1000)


def write(name: str, cols: list[str], rows: list[list[str]], start_ms: int, intervals: list[int]):
    t = start_ms
    lines = ["," + ",".join(cols)]
    for i, r in enumerate(rows):
        lines.append(",".join([str(t)] + r))
        t += intervals[i % len(intervals)]
    (OUT / f"{name}.csv").write_text("\n".join(lines) + "\n")


def main():
    OUT.mkdir(exist_ok=True)
    for f in OUT.glob("*.csv"):
        f.unlink()
    rnd = random.Random(7)

    # 1. Engine off, one item, fast sampling.
    name = "KIA_26-03-14 09-00-00"
    rows = [["0"] for _ in range(271)]
    write(name, ["Actual engine speed--rpm"], rows, epoch_ms(name[4:]) + 276, [147, 146, 147])

    # 2. Warm idle, five items, one with no unit.
    name = "KIA_26-03-14 09-05-00"
    rows = []
    for i in range(89):
        rows.append([str(712 + rnd.randint(-17, 16)), f"{1.0 + rnd.uniform(-0.02, 0.02):.3f}",
                     f"{-1.1 + 1.2 * math.sin(i / 3):.1f}", f"{6.5 + (0.2 if i > 40 else 0) + (0.2 if i > 70 else 0):.1f}", "2.2"])
    write(name, ["Actual engine speed--rpm", "Actual Lambda Value - Bank1--", "Lambda sensor correction value - bank1--%",
                 "Fuel adaption (Idle) - bank1--%", "Fuel adaption (Part load) - bank1--%"], rows, epoch_ms(name[4:]) + 5, [449, 450, 446])

    # 3. Idle with charging voltage, eight items (one never changes: a sensor that isn't fitted).
    name = "KIA_26-03-14 09-10-00"
    rows = []
    for i in range(108):
        volt = 14.1 - 1.5 * (i / 107) + rnd.uniform(-0.2, 0.2)
        rpm = 720 + (15 if i > 70 else 0) + rnd.randint(-12, 12)
        if i == 55:
            rpm = 685
        if i == 85:
            rpm = 797
        mp = 311 + (40 if i > 30 else 0) + (40 if i > 55 else 0) + rnd.uniform(-2, 2)
        o2 = 0.445 + 0.11 * math.sin(i * 1.15)
        rows.append([f"{min(max(volt, 12.60), 14.10):.2f}", str(rpm), f"{mp:.1f}", f"{o2:.3f}", "0.447",
                     f"{0.7 if i < 60 else 0.8 if i < 100 else 0.9:.1f}", f"{0.9 + 4.0 * math.sin(i / 2.2):.1f}", "100.0"])
    write(name, ["Battery voltage--V", "Actual engine speed--rpm", "Intake manifold pressure (MAP)--hPa",
                 "O2 sensor binary type bank1 upstream(Option)--V", "O2 sensor binary type bank1 downstream(Option)--V",
                 "Fuel adaption (Idle) - bank1--%", "Lambda sensor correction value - bank1--%",
                 "Duty cycle from alternator PWM signal (FR-terminal)--%"], rows, epoch_ms(name[4:]) + 250, [548, 533, 536, 530])

    # 4. Longer idle with a pause and a cut-off last sample, six items.
    name = "KIA_26-03-14 09-20-00"
    start = epoch_ms(name[4:]) + 919
    lines = [",Actual engine speed--rpm,Intake manifold pressure (MAP)--hPa,O2 sensor binary type bank1 upstream(Option)--V,"
             "O2 sensor binary type bank1 downstream(Option)--V,Fuel adaption (Idle) - bank1--%,Lambda sensor correction value - bank1--%"]
    t = start
    for i in range(308):
        if i == 200:
            t += 95_000  # recording paused for 95 s
        rpm = 723 if i == 0 else 718 + rnd.randint(-10, 12)
        row = [str(rpm), f"{317.7 + rnd.uniform(-2, 2):.1f}", f"{0.445 + 0.1 * math.sin(i * 1.3):.3f}", "0.447",
               f"{0.1 if i < 150 else 0.3:.1f}", f"{8.0 * math.sin(i / 2.5):.1f}"]
        if i == 307:
            row = row[:1] + [""] * 5
        lines.append(",".join([str(t)] + row))
        t += [604, 436, 417, 405, 432][i % 5]
    (OUT / f"{name}.csv").write_text("\n".join(lines) + "\n")
    for f in sorted(OUT.glob("*.csv")):
        print(f.name)


if __name__ == "__main__":
    main()

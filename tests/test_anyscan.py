"""Offline tests: python3 -m unittest discover -s tests (from the project folder)."""

import io
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
import zipfile
from contextlib import redirect_stdout
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
FIX = ROOT / "tests" / "fixtures"
FAKE_ADB = ROOT / "tests" / "fake_adb.py"

os.environ["TZ"] = "EET-2EEST,M3.5.0/3,M10.5.0/4"  # the zone tests/make_fixtures.py wrote the times in
time.tzset()

from anyscan_csv import exports, hints, library, phone, recording  # noqa: E402


def write_csv(path: Path, header: str, rows: list[str]) -> Path:
    path.write_text(header + "\n" + "\n".join(rows) + "\n")
    return path


T0 = 1795285076919


class ParseTests(unittest.TestCase):
    def test_fixtures(self):
        rec = recording.parse(FIX / "KIA_26-03-14 09-10-00.csv")
        self.assertEqual(rec.make, "KIA")
        self.assertEqual(len(rec.items), 8)
        self.assertEqual(rec.items[0].name, "Battery voltage")
        self.assertEqual(rec.items[0].unit, "V")
        self.assertEqual(rec.samples, 108)
        self.assertEqual(rec.named_time, datetime(2026, 3, 14, 9, 10, 0))
        self.assertEqual(rec.start.replace(microsecond=0), rec.named_time)  # fixtures are written for the TZ set above
        self.assertAlmostEqual(rec.rate_hz, 1.86, places=1)
        self.assertEqual(rec.pauses, [])

    def test_empty_unit_and_all_fixtures_parse(self):
        rec = recording.parse(FIX / "KIA_26-03-14 09-05-00.csv")
        lam = rec.item("Actual Lambda Value - Bank1")
        self.assertIsNotNone(lam)
        self.assertEqual(lam.unit, "")
        for f in FIX.glob("*.csv"):
            r = recording.parse(f)
            self.assertGreater(r.samples, 50, f.name)
            self.assertTrue(all(len(it.values) == r.samples for it in r.items))

    def test_comma_in_item_name(self):
        with tempfile.TemporaryDirectory() as td:
            p = write_csv(Path(td) / "X_26-01-02 03-04-05.csv", ",Speed, vehicle--km/h,RPM--rpm",
                          [f"{T0 + i * 500},{i},{700 + i}" for i in range(5)])
            rec = recording.parse(p)
            self.assertEqual([it.name for it in rec.items], ["Speed, vehicle", "RPM"])
            self.assertTrue(rec.header_merged)
            self.assertEqual(rec.items[1].values[2], 702)

    def test_short_rows_pauses_text(self):
        with tempfile.TemporaryDirectory() as td:
            rows = [f"{T0 + i * 500},{700 + i},ON" for i in range(10)]
            rows += [f"{T0 + 30000 + i * 500},{710 + i},OFF" for i in range(10)]
            rows.append(f"{T0 + 35000},720,")
            rows.append("garbage,1,2")
            p = write_csv(Path(td) / "Y.csv", ",RPM--rpm,Fan--", rows)
            rec = recording.parse(p)
            self.assertEqual(rec.samples, 21)
            self.assertEqual(rec.bad_rows, 1)
            self.assertEqual(rec.short_rows, 1)
            self.assertEqual(len(rec.pauses), 1)
            self.assertAlmostEqual(rec.pauses[0].length_s, 25.5, places=1)
            self.assertLess(rec.active_s, 20)
            self.assertEqual(rec.items[1].stats()["texts"][0], ("ON", 10))
            self.assertEqual(rec.make, "")
            ax = rec.active_axis()
            self.assertLess(ax[-1], 20)
            self.assertTrue(all(b >= a for a, b in zip(ax, ax[1:])))


class HintTests(unittest.TestCase):
    def rec(self, td, header, cols):
        rows = [f"{T0 + i * 250}," + ",".join(str(c[i]) for c in cols) for i in range(len(cols[0]))]
        return recording.parse(write_csv(Path(td) / "H.csv", header, rows))

    def test_trims_and_total(self):
        with tempfile.TemporaryDirectory() as td:
            n = 40
            r = self.rec(td, ",Engine speed--rpm,Short term fuel trim bank 1--%,Long term fuel trim bank 1--%",
                         [[750] * n, [4.0] * n, [8.0] * n])
            hs = {h.title: h for h in hints.hints(r)}
            self.assertEqual(hs["Short term fuel trim bank 1"].level, "good")
            self.assertEqual(hs["Long term fuel trim bank 1"].level, "watch")
            self.assertEqual(hs["Total fuel trim bank 1"].level, "bad")
            self.assertIn("+12.0%", hs["Total fuel trim bank 1"].detail)
            self.assertEqual(hs["Idle speed"].level, "good")

    def test_o2_and_voltage_engine_off(self):
        with tempfile.TemporaryDirectory() as td:
            n = 40
            sw = [0.1 if i % 2 else 0.8 for i in range(n)]
            r = self.rec(td, ",Engine speed--rpm,O2 sensor upstream--V,O2 sensor downstream--V,Battery voltage--V",
                         [[0] * n, sw, [0.447] * n, [12.1] * n])
            hs = {h.title: h for h in hints.hints(r)}
            self.assertEqual(hs["O2 sensor upstream"].level, "good")
            self.assertEqual(hs["O2 sensor downstream"].level, "info")
            self.assertEqual(hs["Battery voltage"].level, "watch")
            self.assertIn("engine off", hs["Battery voltage"].detail)
            self.assertNotIn("Idle speed", hs)

    def test_coolant_units(self):
        with tempfile.TemporaryDirectory() as td:
            n = 30
            for unit, hot, level in (("deg C", 116, "bad"), ("°C", 92, "good"), ("°F", 240, "bad"), ("C", 60, "info")):
                r = self.rec(td, f",Engine speed--rpm,Engine Coolant Temperature--{unit}", [[800] * n, [hot] * n])
                h = {x.title: x for x in hints.hints(r)}
                self.assertEqual(h["Engine Coolant Temperature"].level, level, unit)

    def test_frozen(self):
        with tempfile.TemporaryDirectory() as td:
            n = 30
            r = self.rec(td, ",A--V,B--%,C--rpm", [[1] * n, [2] * n, [3] * n])
            self.assertIn("Frozen data", [h.title for h in hints.hints(r)])

    def test_fixture_hints(self):
        r = recording.parse(FIX / "KIA_26-03-14 09-10-00.csv")
        hs = {h.title: h for h in hints.hints(r)}
        self.assertEqual(hs["Total fuel trim bank 1"].level, "good")
        self.assertEqual(hs["O2 sensor binary type bank1 downstream(Option)"].level, "info")
        self.assertEqual(hs["Battery voltage"].level, "good")
        # engine off recording: no idle hint
        r = recording.parse(FIX / "KIA_26-03-14 09-00-00.csv")
        self.assertNotIn("Idle speed", [h.title for h in hints.hints(r)])


class EngineTests(unittest.TestCase):
    """Phases and the hints that use them, on made-up OBD-II style recordings."""

    def make(self, td, rpm, o2=None, stft=None, ltft=None, status=None):
        cols, header = [rpm], ",Engine RPM--Rpm"
        if o2 is not None:
            cols.append(o2); header += ",Oxygen Sensor Output Voltage B1S1--v"
        if stft is not None:
            cols.append(stft); header += ",Short Term Fuel Trim - Bank 1--%"
        if ltft is not None:
            cols.append(ltft); header += ",Long Term Fuel Trim - Bank 1--%"
        if status is not None:
            cols.append(status); header += ",Fuel system 1 status--"
        rows = [f"{T0 + i * 500}," + ",".join(str(c[i]) for c in cols) for i in range(len(rpm))]
        return recording.parse(write_csv(Path(td) / "OBDII_26-03-14 10-00-00.csv", header, rows))

    def test_phases_and_o2_dead_at_idle(self):
        from anyscan_csv import analysis
        with tempfile.TemporaryDirectory() as td:
            n = 40  # 20 s per block at 2 samples/s
            rpm = [750] * n + [2500] * n + [760] * n
            o2 = [0.45 + (0.01 if i % 2 else 0) for i in range(n)] + [0.1 if i % 2 else 0.8 for i in range(n)] + [0.44] * n
            stft = [-24] * n + [1] * n + [-25] * n
            r = self.make(td, rpm, o2, stft, [0.0] * (3 * n), ["CL-Fault"] * (3 * n))
            kinds = [p.kind for p in analysis.phases(r)]
            self.assertEqual(kinds, ["idle", "raised", "idle"])
            hs = {h.title: h for h in hints.hints(r)}
            self.assertEqual(hs["Oxygen Sensor Output Voltage B1S1"].level, "bad")
            self.assertIn("P0134", hs["Oxygen Sensor Output Voltage B1S1"].detail)
            self.assertEqual(hs["Fuel system 1 status"].level, "bad")
            self.assertEqual(hs["Short Term Fuel Trim - Bank 1: at its limit"].level, "bad")
            self.assertEqual(hs["Long Term Fuel Trim - Bank 1: exactly 0"].level, "info")
            self.assertEqual(hs["Idle speed"].level, "good")

    def test_healthy_status_and_no_false_o2_alarm(self):
        with tempfile.TemporaryDirectory() as td:
            n = 40
            rpm = [750] * n + [2500] * n
            o2 = [0.1 if i % 2 else 0.8 for i in range(2 * n)]
            r = self.make(td, rpm, o2, [1] * (2 * n), [2] * (2 * n), ["CL"] * n + ["OL-Driver"] * n)
            hs = {h.title: h for h in hints.hints(r)}
            self.assertEqual(hs["Oxygen Sensor Output Voltage B1S1"].level, "good")
            self.assertEqual(hs["Fuel system 1 status"].level, "good")
            self.assertNotIn("Short Term Fuel Trim - Bank 1: at its limit", hs)

    def test_synonyms(self):
        from anyscan_csv import query
        with tempfile.TemporaryDirectory() as td:
            r = self.make(td, [750] * 5, [0.4] * 5, [1] * 5, [1] * 5)
            self.assertEqual(query.pick_items(r, ["o2", "rpm", "stft", "ltft"]), [1, 0, 2, 3])

    def test_vin_helpers(self):
        from anyscan_csv import analysis
        self.assertEqual(analysis.vin_make("KMHAA11AAEU000001"), "Hyundai")
        self.assertEqual(analysis.vin_year("KMHAA11AAEU000001"), 2014)
        self.assertEqual(analysis.vin_year("1J4AA11AA5C000003"), 2005)
        self.assertTrue(analysis.make_matches("KIA", "KNAAA11AACT000002"))
        self.assertFalse(analysis.make_matches("KIA", "KMHAA11AAEU000001"))
        self.assertTrue(analysis.make_matches("OBDII", "KMHAA11AAEU000001"))
        info = library.report_info("2012_KIA_Rio_WVWZZZ1KZ6W000001_Report_2026-08-21 121342.pdf")
        self.assertEqual(info["car"], "Kia Rio 2012")
        self.assertEqual(info["vin"], "WVWZZZ1KZ6W000001")
        info = library.report_info("GrandVitaraJB416420424627632419D202604202307.pdf")
        self.assertEqual(info["car"], "GrandVitaraJB416420424627632419D")
        self.assertNotIn("vin", info)


class ExportTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.out = Path(self.td.name)
        self.rec = recording.parse(FIX / "KIA_26-03-14 09-20-00.csv")

    def tearDown(self):
        self.td.cleanup()

    def test_clean_csv(self):
        p = exports.write_clean_csv(self.rec, self.out / "c.csv")
        lines = p.read_text(encoding="utf-8-sig").splitlines()
        self.assertTrue(lines[0].startswith("Time,Elapsed (s),Actual engine speed (rpm)"))
        self.assertEqual(len(lines), self.rec.samples + 1)
        self.assertTrue(lines[1].startswith("2026-03-14 09:20:00.919,0.000,723"))
        self.assertTrue(p.read_bytes().startswith(b"\xef\xbb\xbf"))

    def test_xlsx(self):
        p = exports.write_xlsx(self.rec, self.out / "x.xlsx", car="Kia", notes="idle")
        with zipfile.ZipFile(p) as z:
            names = set(z.namelist())
            self.assertIn("xl/worksheets/sheet1.xml", names)
            s1 = z.read("xl/worksheets/sheet1.xml").decode()
            s2 = z.read("xl/worksheets/sheet2.xml").decode()
        self.assertEqual(s1.count("<row "), self.rec.samples + 1)
        self.assertIn("Kia", s2)
        self.assertIn("Total fuel trim bank 1", s2)

    def test_formula_injection_and_zip_names(self):
        with tempfile.TemporaryDirectory() as td:
            p = write_csv(Path(td) / "...csv", ',=HYPERLINK("x")--,Trim--%', [f"{T0 + i * 500},@SUM(A1),-3.5" for i in range(3)])
            rec = recording.parse(p)
            text = exports.clean_csv_text(rec)
            self.assertIn("'=HYPERLINK", text)
            self.assertIn("'@SUM(A1)", text)
            self.assertIn(",-3.5", text)  # numbers stay numbers
            z = exports.write_zip([(rec, "", "")], Path(td) / "z.zip", fmts=("original", "clean"))
            with zipfile.ZipFile(z) as zf:
                self.assertTrue(all(not n.startswith(("..", "/")) for n in zf.namelist()), zf.namelist())
        self.assertEqual(exports.safe_name("../a\\b"), "_a_b")

    def test_pdf_report(self):
        p = exports.export(self.rec, "pdf", self.out / "r.pdf", car="Demo")
        self.assertTrue(p.read_bytes().startswith(b"%PDF"))
        self.assertGreater(p.stat().st_size, 5000)

    def test_summary_png_zip(self):
        t = exports.summary_text(self.rec, "Demo Car")
        self.assertIn("Demo Car", t)
        self.assertIn("Lambda sensor correction value - bank1", t)
        png = exports.export(self.rec, "png", self.out / "c.png")
        self.assertTrue(png.read_bytes().startswith(b"\x89PNG"))
        z = exports.write_zip([(self.rec, "Kia", "")], self.out / "a.zip")
        with zipfile.ZipFile(z) as zf:
            n = zf.namelist()
        self.assertIn("README.txt", n)
        self.assertEqual(len([x for x in n if x.startswith(self.rec.name + "/")]), 6)


class FakePhone(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        base = Path(self.td.name)
        self.fake = base / "fake"
        (self.fake / "sdcard").mkdir(parents=True)
        self.rdir = Path(phone.REC_DIR.replace("/sdcard", str(self.fake / "sdcard")))
        self.rdir.mkdir(parents=True)
        self.env = {"ADB": str(FAKE_ADB), "FAKE_DIR": str(self.fake), "ANYSCAN_LIB": str(base / "lib"),
                    "XDG_CONFIG_HOME": str(base / "cfg")}
        self.old = {k: os.environ.get(k) for k in self.env}
        os.environ.update(self.env)
        library.CONFIG_DIR = base / "cfg" / "anyscan-csv"
        self.lib = library.Library()

    def tearDown(self):
        for k, v in self.old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.td.cleanup()

    def put(self, name: str, src: Path = FIX / "KIA_26-03-14 09-05-00.csv", age: int = 60) -> Path:
        p = self.rdir / name
        shutil.copy(src, p)
        t = time.time() - age
        os.utime(p, (t, t))
        return p

    def calls(self) -> str:
        try:
            return (self.fake / "calls.log").read_text()
        except OSError:
            return ""


class SyncTests(FakePhone):
    def test_devices_and_listing(self):
        devs = phone.devices()
        self.assertEqual(len(devs), 1)
        self.assertEqual(devs[0].label, "Fake Phone")
        self.put("KIA_26-03-14 09-05-00.csv")
        now, files = phone.list_recordings("FAKE1")
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0].name, "KIA_26-03-14 09-05-00.csv")
        self.assertTrue(files[0].path.startswith("/sdcard/Android/data/com.xtooltech.ANYMOBIL/"))
        self.assertGreater(now, 0)

    def test_no_dir_and_no_phone(self):
        shutil.rmtree(self.rdir)  # app installed, nothing recorded yet
        res = self.lib.sync(dict(library.DEFAULTS))
        self.assertEqual(res.on_phone, {"FAKE1": 0})
        self.assertEqual(res.errors, [])
        shutil.rmtree(self.fake / "sdcard" / "Android")  # no XTOOL app at all
        res = self.lib.sync(dict(library.DEFAULTS))
        self.assertEqual(res.on_phone, {})
        self.assertEqual(res.errors, [])
        (self.fake / "devices").write_text("")
        res = self.lib.sync(dict(library.DEFAULTS))
        self.assertEqual(res.devices, [])
        (self.fake / "devices").write_text("FAKE1\tunauthorized usb:1 transport_id:1\n")
        res = self.lib.sync(dict(library.DEFAULTS))
        self.assertFalse(res.devices[0].ready)
        self.assertEqual(res.new, [])

    def test_sync_pull_once_and_copy_to_phone(self):
        self.put("KIA_26-03-14 09-05-00.csv")
        self.put("KIA_26-03-14 09-20-00.csv", FIX / "KIA_26-03-14 09-20-00.csv")
        self.put("KIA_26-03-14 09-30-00.csv", FIX / "KIA_26-03-14 09-10-00.csv", age=0)  # still being written
        s = dict(library.DEFAULTS, default_car="Demo Car")
        res = self.lib.sync(s)
        self.assertEqual(sorted(p.name for p in res.new), ["KIA_26-03-14 09-05-00.csv", "KIA_26-03-14 09-20-00.csv"])
        self.assertEqual(res.on_phone, {"FAKE1": 3})
        self.assertEqual(len(res.pushed), 2)
        self.assertTrue((self.fake / "sdcard/Download/AnyScan/KIA_26-03-14 09-05-00.csv").exists())
        info = self.lib.info("KIA_26-03-14 09-05-00.csv")
        self.assertEqual(info["source"], "phone")
        self.assertEqual(info["car"], "Demo Car")
        self.assertIn("MEDIA_SCANNER_SCAN_FILE", self.calls())
        # next round: nothing new except the file that has settled
        os.utime(self.rdir / "KIA_26-03-14 09-30-00.csv", (time.time() - 60, time.time() - 60))
        res = self.lib.sync(s)
        self.assertEqual([p.name for p in res.new], ["KIA_26-03-14 09-30-00.csv"])
        res = self.lib.sync(s)
        self.assertEqual(res.new, [])
        self.assertEqual(len(self.lib.files()), 3)
        # nothing on the phone's app folder was touched
        self.assertEqual(len(list(self.rdir.iterdir())), 3)
        self.assertNotRegex(self.calls(), r"shell rm|shell mv")

    def test_other_xtool_app_variant(self):
        other = self.fake / "sdcard/Android/data/com.xtooltech.XtoolAnyscan" / phone.REC_SUBDIR
        other.mkdir(parents=True)
        shutil.copy(FIX / "KIA_26-03-14 09-20-00.csv", other / "KIA_26-03-14 09-20-00.csv")
        t = time.time() - 60
        os.utime(other / "KIA_26-03-14 09-20-00.csv", (t, t))
        self.put("KIA_26-03-14 09-05-00.csv")
        res = self.lib.sync(dict(library.DEFAULTS, copy_to_phone=False))
        self.assertEqual(len(res.new), 2)
        self.assertEqual(res.on_phone, {"FAKE1": 2})
        self.assertIn("XtoolAnyscan", self.lib.info("KIA_26-03-14 09-20-00.csv")["remote_path"])

    def test_companion_app_means_no_second_copy(self):
        (self.fake / "companion").write_text("1")
        self.put("KIA_26-03-14 09-05-00.csv")
        res = self.lib.sync(dict(library.DEFAULTS))
        self.assertEqual(len(res.new), 1)
        self.assertEqual(res.pushed, [])
        self.assertFalse((self.fake / "sdcard/Download/AnyScan").exists())

    def test_vin_scans_reports_and_auto_label(self):
        base = self.fake / "sdcard/Android/data/com.xtooltech.ANYMOBIL/files/Diagnosis"
        (base / "traces/LXH_VINSCAN-V1.09").mkdir(parents=True)
        (base / "traces/LXH_VINSCAN-V1.09/260314090500.log").write_text("Req=...\nVIN=KMHAA11AAEU000001\t\n")
        (base / "Reports").mkdir(parents=True)
        (base / "Reports/2012_KIA_Rio_KNAAA11AACT000002_Report_2026-03-14 093000.pdf").write_bytes(b"%PDF-1.4 test")
        self.put("OBDII_26-03-14 09-10-00.csv", FIX / "KIA_26-03-14 09-10-00.csv")   # 5 min after the VIN scan
        self.put("KIA_26-03-14 09-20-00.csv", FIX / "KIA_26-03-14 09-20-00.csv")     # Kia software: Hyundai VIN contradicts it
        res = self.lib.sync(dict(library.DEFAULTS, copy_to_phone=False))
        self.assertEqual(len(res.new_reports), 1)
        info = self.lib.info("OBDII_26-03-14 09-10-00.csv")
        self.assertEqual(info.get("vin"), "KMHAA11AAEU000001")
        self.assertEqual(info.get("car"), "Hyundai 2014 (VIN KMHAA11AAEU000001)")
        # the Kia recording: the report (Kia VIN) is within the window and matches the make
        kinfo = self.lib.info("KIA_26-03-14 09-20-00.csv")
        self.assertEqual(kinfo.get("vin"), "KNAAA11AACT000002")
        self.assertEqual(kinfo.get("car"), "Kia Rio 2012")
        self.assertEqual(len(self.lib.reports()), 1)
        # naming the car once names every recording with that VIN
        self.lib.remember_car("OBDII_26-03-14 09-10-00.csv", "Hyundai Accent 2014")
        self.assertEqual(self.lib.info("OBDII_26-03-14 09-10-00.csv")["car"], "Hyundai Accent 2014")

    def test_same_content_twice_and_removed_not_repulled(self):
        self.put("A_26-01-01 00-00-00.csv")
        self.put("B_26-01-01 00-00-01.csv")  # same bytes, other name
        res = self.lib.sync(dict(library.DEFAULTS, copy_to_phone=False))
        self.assertEqual(len(res.new), 1)
        self.lib.remove(res.new[0].name)
        self.assertEqual(self.lib.files(), [])
        self.put("C_26-01-01 00-00-02.csv")  # same content again
        res = self.lib.sync(dict(library.DEFAULTS, copy_to_phone=False))
        self.assertEqual(res.new, [])
        self.assertEqual(self.lib.files(), [])
        self.assertIsNotNone(self.lib.restore(self.lib.removed()[0]))
        self.assertEqual(len(self.lib.files()), 1)

    def test_phone_copy_formats_and_share_sheet(self):
        p = self.lib.import_file(FIX / "KIA_26-03-14 09-10-00.csv", car="Kia")
        r = self.lib.copy_to_phone("FAKE1", p, "xlsx")
        self.assertTrue(r.endswith(".xlsx"))
        self.assertTrue((self.fake / "sdcard/Download/AnyScan/KIA_26-03-14 09-10-00.xlsx").exists())
        r = self.lib.copy_to_phone("FAKE1", p, "clean")
        self.assertIn("(readable)", r)
        phone.open_share_sheet("FAKE1", r)
        last = self.calls().strip().splitlines()[-1]
        self.assertIn("android.intent.action.SEND", last)
        self.assertIn("content://media/external/file/4242", last)
        self.assertIn("text/csv", last)

    def test_import_dedupe_and_carcheck(self):
        a = self.lib.import_file(FIX / "KIA_26-03-14 09-10-00.csv")
        self.assertIsNotNone(a)
        self.assertIsNone(self.lib.import_file(FIX / "KIA_26-03-14 09-10-00.csv"))
        cc = Path(self.td.name) / "cc"
        (cc / "cars").mkdir(parents=True)
        (cc / "cars" / "WVWZZZ1KZ6W000001.md").write_text("# Demo Car 2010, 1.4 petrol\n")
        run = cc / "2026-03-14_0900"
        (run / "files").mkdir(parents=True)
        (run / "report.md").write_text("VIN WVWZZZ1KZ6W000001\n")
        shutil.copy(FIX / "KIA_26-03-14 09-20-00.csv", run / "files")
        (run / "files" / "notes.csv").write_text("a,b\n1,2\n")
        new = self.lib.import_carcheck(cc)
        self.assertEqual([p.name for p in new], ["KIA_26-03-14 09-20-00.csv"])
        self.assertEqual(self.lib.info(new[0].name)["car"], "Demo Car 2010")
        self.assertIn("Demo Car 2010", self.lib.known_cars())
        self.assertEqual(self.lib.import_carcheck(cc), [])

    def test_cli(self):
        from anyscan_csv import cli
        self.put("KIA_26-03-14 09-05-00.csv")
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(cli.main(["sync"]), 0)
            cli.main(["list"])
            out = Path(self.td.name) / "out"
            cli.main(["export", "09-05", "-f", "xlsx", "-o", str(out)])
        text = buf.getvalue()
        self.assertIn("new:", text)
        self.assertIn("1 recording(s)", text)
        self.assertTrue((out / "KIA_26-03-14 09-05-00.xlsx").exists())
        meta = json.loads((Path(self.env["ANYSCAN_LIB"]) / ".anyscan" / "library.json").read_text())
        self.assertEqual(len(meta["seen"]), 1)


class QueryTests(FakePhone):
    def setUp(self):
        super().setUp()
        for f in sorted(FIX.glob("*.csv")):
            self.lib.import_file(f)

    def run_cli(self, *args) -> tuple[int, str]:
        from anyscan_csv import cli
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = cli.main(list(args))
        return code, buf.getvalue()

    def test_resolve_latest_and_ambiguous(self):
        from anyscan_csv import query
        self.assertEqual(query.resolve(self.lib, "latest").name, "KIA_26-03-14 09-20-00.csv")
        self.assertEqual(query.resolve(self.lib, "latest~3").name, "KIA_26-03-14 09-00-00.csv")
        with self.assertRaises(query.QueryError):
            query.resolve(self.lib, "latest~9")
        with self.assertRaises(query.QueryError) as e:
            query.resolve(self.lib, "KIA")
        self.assertIn("4 recordings match", str(e.exception))

    def test_pick_items_and_window(self):
        from anyscan_csv import query
        rec = self.lib.recording(query.resolve(self.lib, "09-10"))
        self.assertEqual(query.pick_items(rec, ["rpm", "0"]), [1, 0])
        self.assertEqual(query.pick_items(rec, ["fuel adaption"]), [5])
        with self.assertRaises(query.QueryError):
            query.pick_items(rec, ["boost"])
        rows = query.window(rec, 10, 20)
        el = rec.elapsed
        self.assertTrue(rows and all(10 <= el[i] <= 20 for i in rows))
        whole = rec.items[1].stats()
        part = rec.items[1].stats(rows)
        self.assertEqual(part["n"], len(rows))
        self.assertLessEqual(part["max"], whole["max"])

    def test_cli_json(self):
        code, out = self.run_cli("list", "--json")
        self.assertEqual(code, 0)
        rows = json.loads(out)
        self.assertEqual(rows[0]["name"], "KIA_26-03-14 09-20-00")
        code, out = self.run_cli("show", "latest", "--json")
        d = json.loads(out)
        self.assertEqual(d["samples"], 308)
        self.assertEqual(len(d["pauses"]), 1)
        self.assertTrue(any(h["title"] == "Total fuel trim bank 1" for h in d["hints"]))
        code, out = self.run_cli("stats", "09-10", "--from", "0", "--to", "10", "-i", "rpm", "--json")
        d = json.loads(out)
        self.assertEqual([i["name"] for i in d["items"]], ["Actual engine speed"])
        self.assertLessEqual(d["window"]["last_s"], 10)
        code, out = self.run_cli("data", "09-10", "-i", "rpm", "--every", "10", "--format", "json")
        d = json.loads(out)
        self.assertEqual(d["columns"], ["time", "elapsed_s", "Actual engine speed (rpm)"])
        self.assertEqual(len(d["rows"]), 11)
        code, out = self.run_cli("compare", "09-10", "09-20", "--json")
        d = json.loads(out)
        names = [r["name"] for r in d["items"]]
        self.assertIn("Actual engine speed", names)
        self.assertIn("Battery voltage", d["only_in_a"])
        code, out = self.run_cli("set", "09-10", "--car", "Test car", "--notes", "idle")
        self.assertEqual(self.lib.info("KIA_26-03-14 09-10-00.csv")["car"], "Test car")
        code, out = self.run_cli("show", "nope", "--json")
        self.assertEqual(code, 2)
        self.assertIn("error", json.loads(out))
        png = Path(self.td.name) / "c.png"
        code, out = self.run_cli("chart", "latest", "-i", "rpm", "-o", str(png))
        self.assertTrue(png.read_bytes().startswith(b"\x89PNG"))
        code, out = self.run_cli("chart", "latest", "-o", str(png))
        self.assertEqual(code, 2)  # exists: needs --force
        code, out = self.run_cli("chart", "latest", "-o", str(Path(self.td.name) / "x.txt"))
        self.assertEqual(code, 2)  # not a .png
        outdir = Path(self.td.name) / "exp"
        self.assertEqual(self.run_cli("export", "09-10", "-f", "summary", "-o", str(outdir))[0], 0)
        self.assertEqual(self.run_cli("export", "09-10", "-f", "summary", "-o", str(outdir))[0], 2)
        self.assertEqual(self.run_cli("export", "09-10", "-f", "summary", "-o", str(outdir), "--force")[0], 0)
        code, out = self.run_cli("phone", "--json")
        d = json.loads(out)
        self.assertEqual(d[0]["serial"], "FAKE1")
        self.assertTrue(d[0]["anyscan"])


if __name__ == "__main__":
    unittest.main()

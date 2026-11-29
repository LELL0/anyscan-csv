package io.github.lell0.anyscancsv

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.util.zip.ZipFile

/** The Kotlin port must read the shared test recordings (../tests/fixtures) the same way as the
 *  desktop app (tests/test_anyscan.py checks the same numbers). */
class ParityTest {
    private val fix = File("../../tests/fixtures").takeIf { it.isDirectory } ?: File("../tests/fixtures")
    private fun rec(name: String) = Recording.parse(File(fix, name))

    @Test fun parsesFixtures() {
        val r = rec("KIA_26-03-14 09-10-00.csv")
        assertEquals("KIA", r.make)
        assertEquals(8, r.items.size)
        assertEquals("Battery voltage", r.items[0].name)
        assertEquals("V", r.items[0].unit)
        assertEquals(108, r.samples)
        assertEquals(1.86, r.rateHz, 0.05)
        assertTrue(r.pauses.isEmpty())
        val lam = rec("KIA_26-03-14 09-05-00.csv").items.first { it.name == "Actual Lambda Value - Bank1" }
        assertEquals("", lam.unit)
    }

    @Test fun pauseAndShortRow() {
        val r = rec("KIA_26-03-14 09-20-00.csv")
        assertEquals(308, r.samples)
        assertEquals(1, r.pauses.size)
        assertEquals(1, r.shortRows)
        assertTrue(r.activeAxis.last() < r.elapsed.last())
    }

    @Test fun commaInItemName() {
        val f = File.createTempFile("X_26-01-02 03-04-05", ".csv")
        f.writeText(",Speed, vehicle--km/h,RPM--rpm\n" + (0 until 5).joinToString("\n") { "${1795285076919L + it * 500},$it,${700 + it}" } + "\n")
        val r = Recording.parse(f)
        assertEquals(listOf("Speed, vehicle", "RPM"), r.items.map { it.name })
        assertEquals(702.0, r.items[1].values[2]!!, 0.0)
        f.delete()
    }

    @Test fun hintsMatchDesktop() {
        val hs = hints(rec("KIA_26-03-14 09-10-00.csv")).associateBy { it.title }
        assertEquals(Level.GOOD, hs["Total fuel trim bank 1"]!!.level)
        assertEquals(Level.INFO, hs["O2 sensor binary type bank1 downstream(Option)"]!!.level)
        assertEquals(Level.GOOD, hs["Battery voltage"]!!.level)
        assertTrue(hints(rec("KIA_26-03-14 09-00-00.csv")).none { it.title == "Idle speed" })
    }

    @Test fun coolantUnits() {
        for ((unit, hot, level) in listOf(Triple("deg C", 116, Level.BAD), Triple("°C", 92, Level.GOOD), Triple("°F", 240, Level.BAD))) {
            val f = File.createTempFile("coolant", ".csv")
            f.writeText(",Engine speed--rpm,Engine Coolant Temperature--$unit\n" + (0 until 30).joinToString("\n") { "${1795285076919L + it * 250},800,$hot" } + "\n")
            assertEquals(unit, level, hints(Recording.parse(f)).first { it.title == "Engine Coolant Temperature" }.level)
            f.delete()
        }
    }

    @Test fun exportsCsvAndXlsx() {
        val r = rec("KIA_26-03-14 09-20-00.csv")
        val lines = Exports.cleanCsv(r).trimEnd().split("\r\n")
        assertEquals(r.samples + 1, lines.size)
        assertTrue(lines[0].startsWith("Time,Elapsed (s),Actual engine speed (rpm)"))
        val x = File.createTempFile("export", ".xlsx")
        Exports.xlsx(r, x, "Demo", "idle")
        ZipFile(x).use { z ->
            val s1 = z.getInputStream(z.getEntry("xl/worksheets/sheet1.xml")).readBytes().toString(Charsets.UTF_8)
            assertEquals(r.samples + 1, Regex("<row ").findAll(s1).count())
            val s2 = z.getInputStream(z.getEntry("xl/worksheets/sheet2.xml")).readBytes().toString(Charsets.UTF_8)
            assertTrue("Total fuel trim bank 1" in s2)
        }
        x.delete()
        assertTrue("Hints (simple rules" in Exports.summary(r, "Demo"))
    }

    @Test fun formulaSafeCellsAndNames() {
        assertEquals("'=HYPERLINK(\"x\")".let { "\"" + it.replace("\"", "\"\"") + "\"" }, Exports.csvCell("=HYPERLINK(\"x\")"))
        assertEquals("'@SUM(A1)", Exports.csvCell("@SUM(A1)"))
        assertEquals("-3.5", Exports.csvCell("-3.5"))
        assertEquals("_a_b", Exports.safeName("../a\\b"))
        assertEquals("recording", Exports.safeName(".."))
    }

    private fun synthetic(rpm: List<Int>, o2: List<Double>, stft: List<Double>, ltft: List<Double>, status: List<String>): Recording {
        val f = File.createTempFile("engine", ".csv")
        f.writeText(",Engine RPM--Rpm,Oxygen Sensor Output Voltage B1S1--v,Short Term Fuel Trim - Bank 1--%,Long Term Fuel Trim - Bank 1--%,Fuel system 1 status--\n" +
            rpm.indices.joinToString("\n") { "${1795285076919L + it * 500},${rpm[it]},${o2[it]},${stft[it]},${ltft[it]},${status[it]}" } + "\n")
        return Recording.parse(f).also { f.delete() }
    }

    @Test fun phasesAndO2DeadAtIdle() {
        val n = 40
        val r = synthetic(List(n) { 750 } + List(n) { 2500 } + List(n) { 760 },
            List(n) { if (it % 2 == 1) 0.46 else 0.45 } + List(n) { if (it % 2 == 1) 0.1 else 0.8 } + List(n) { 0.44 },
            List(n) { -24.0 } + List(n) { 1.0 } + List(n) { -25.0 }, List(3 * n) { 0.0 }, List(3 * n) { "CL-Fault" })
        assertEquals(listOf("idle", "raised", "idle"), Analysis.phases(r).map { it.kind })
        val hs = hints(r).associateBy { it.title }
        assertEquals(Level.BAD, hs["Oxygen Sensor Output Voltage B1S1"]!!.level)
        assertTrue("P0134" in hs["Oxygen Sensor Output Voltage B1S1"]!!.detail)
        assertEquals(Level.BAD, hs["Fuel system 1 status"]!!.level)
        assertEquals(Level.BAD, hs["Short Term Fuel Trim - Bank 1: at its limit"]!!.level)
        assertEquals(Level.INFO, hs["Long Term Fuel Trim - Bank 1: exactly 0"]!!.level)
        assertEquals(Level.GOOD, hs["Idle speed"]!!.level)
    }

    @Test fun vinAndReports() {
        assertEquals("Hyundai", Analysis.vinMake("KMHAA11AAEU000001"))
        assertEquals(2014, Analysis.vinYear("KMHAA11AAEU000001"))
        assertEquals(2005, Analysis.vinYear("1J4AA11AA5C000003"))
        assertTrue(!Analysis.makeMatches("KIA", "KMHAA11AAEU000001"))
        val r = Analysis.reportInfo("2012_KIA_Rio_WVWZZZ1KZ6W000001_Report_2026-08-21 121342.pdf")
        assertEquals("Kia Rio 2012", r.car)
        assertEquals("WVWZZZ1KZ6W000001", r.vin)
        val r2 = Analysis.reportInfo("GrandVitaraJB416420424627632419D202604202307.pdf")
        assertEquals("GrandVitaraJB416420424627632419D", r2.car)
        assertEquals(null, r2.vin)
        val l = parseListing("NOW 5\nV 30 4 /sdcard/Android/data/com.xtooltech.ANYMOBIL/files/Diagnosis/traces/LXH_VINSCAN-V1.09/260314090500.log\n" +
            "R 99 4 /sdcard/Android/data/com.xtooltech.ANYMOBIL/files/Diagnosis/Reports/a b.pdf\nEND\n")!!
        assertEquals(1, l.vinLogs.size)
        assertEquals("a b.pdf", l.reports[0].name)
        assertTrue(allowedPath("/sdcard/Android/data").matches(l.reports[0].path))
        assertTrue(!allowedPath("/sdcard/Android/data").matches("/sdcard/Android/data/com.xtooltech.ANYMOBIL/files/Diagnosis/traces/DG_KIA/x.log"))
    }

    @Test fun listingParser() {
        val l = parseListing("NOW 100\n10 50 /sdcard/Android/data/com.xtooltech.ANYMOBIL/files/Diagnosis/CSVRecords/A B.csv\nEND\n")!!
        assertEquals(1, l.files.size)
        assertEquals("A B.csv", l.files[0].name)
        assertEquals(null, parseListing("NOW 1\nNODIR\nEND\n"))
    }
}

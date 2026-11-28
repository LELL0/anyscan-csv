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

    @Test fun listingParser() {
        val l = parseListing("NOW 100\n10 50 /sdcard/Android/data/com.xtooltech.ANYMOBIL/files/Diagnosis/CSVRecords/A B.csv\nEND\n")!!
        assertEquals(1, l.files.size)
        assertEquals("A B.csv", l.files[0].name)
        assertEquals(null, parseListing("NOW 1\nNODIR\nEND\n"))
    }
}

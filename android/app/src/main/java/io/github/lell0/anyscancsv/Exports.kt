package io.github.lell0.anyscancsv

import java.io.File
import java.time.Duration
import java.time.LocalDateTime
import java.time.format.DateTimeFormatter
import java.util.Locale
import java.util.zip.ZipEntry
import java.util.zip.ZipOutputStream

/** Same export formats as the desktop app (exports.py). */
enum class Format(val label: String, val ext: String, val mime: String) {
    PDF("PDF report", ".pdf", "application/pdf"),
    ORIGINAL("Original CSV", ".csv", "text/csv"),
    CLEAN("Readable CSV", ".csv", "text/csv"),
    XLSX("Excel workbook", ".xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
    SUMMARY("Summary text", ".txt", "text/plain"),
    PNG("Chart picture", ".png", "image/png"),
    ZIP("ZIP with all of these", ".zip", "application/zip"),
}

object Exports {
    private val TIME = DateTimeFormatter.ofPattern("yyyy-MM-dd HH:mm:ss")

    fun defaultName(rec: Recording, f: Format): String = rec.name + when (f) {
        Format.CLEAN -> " (readable)"
        Format.SUMMARY -> " summary"
        Format.PNG -> " chart"
        Format.PDF -> " report"
        else -> ""
    } + f.ext

    /** A CSV cell that spreadsheets won't run as a formula: text starting with = + - @ tab or CR
     *  gets a leading apostrophe (numbers such as -3.5 stay numbers). */
    fun csvCell(raw: String): String {
        var s = raw
        if (s.isNotEmpty() && s[0] in "=+-@\t\r" && s.toDoubleOrNull() == null) s = "'$s"
        return if (s.any { it == ',' || it == '"' || it == '\n' || it == '\r' }) "\"" + s.replace("\"", "\"\"") + "\"" else s
    }

    /** A folder/file name that is safe inside a ZIP and on any file system. */
    fun safeName(name: String): String {
        val s = name.map { if (it < ' ' || it in "\\/:*?\"<>|") '_' else it }.joinToString("").trimStart('.', ' ').trimEnd('.', ' ')
        return s.ifEmpty { "recording" }
    }

    fun cleanCsv(rec: Recording): String {
        val sb = StringBuilder()
        sb.append((listOf("Time", "Elapsed (s)") + rec.items.map { it.label }).joinToString(",") { csvCell(it) }).append("\r\n")
        val el = rec.elapsed
        for (i in rec.timesMs.indices) {
            val ms = rec.timesMs[i]
            val t = Recording.toLocal(ms).format(TIME) + ".%03d".format(ms % 1000)
            sb.append(t).append(',').append(String.format(Locale.US, "%.3f", el[i]))
            for (it in rec.items) sb.append(',').append(csvCell(it.raw[i]))
            sb.append("\r\n")
        }
        return sb.toString()
    }

    fun summary(rec: Recording, car: String = "", notes: String = ""): String {
        val sb = StringBuilder()
        val title = rec.name + if (car.isNotEmpty()) " — $car" else ""
        sb.appendLine(title).appendLine("=".repeat(title.length))
        rec.start?.let { sb.appendLine("Recorded: " + it.format(DateTimeFormatter.ofPattern("EEE d MMM yyyy, HH:mm:ss"))) }
        val total = if (rec.pauses.isNotEmpty()) " (${fmtDuration(rec.spanS)} incl. ${rec.pauses.size} pause(s))" else ""
        sb.appendLine("Duration: ${fmtDuration(rec.activeS)}$total")
        sb.appendLine("Samples: ${rec.samples} (${String.format(Locale.US, "%.1f", rec.rateHz)} per second)")
        if (notes.isNotEmpty()) sb.appendLine("Notes: $notes")
        sb.appendLine()
        val rows = mutableListOf(listOf("Item", "Unit", "Min", "Avg", "Max"))
        for (it in rec.items) {
            val s = it.stats()
            rows += if (s.n > 0) {
                val d = s.decimals.coerceIn(0, 3)
                listOf(it.name, it.unit, fmtNum(s.min, d), fmtNum(s.avg, maxOf(d, 1)), fmtNum(s.max, d))
            } else listOf(it.name, it.unit, "-", s.texts.joinToString(", ") { t -> t.first }.ifEmpty { "-" }, "-")
        }
        val w = (0 until 5).map { c -> rows.maxOf { it[c].length } }
        rows.forEachIndexed { j, r ->
            sb.appendLine(r.mapIndexed { i, c -> if (i < 2) c.padEnd(w[i]) else c.padStart(w[i]) }.joinToString("  ").trimEnd())
            if (j == 0) sb.appendLine(w.joinToString("  ") { "-".repeat(it) })
        }
        val hs = hints(rec)
        if (hs.isNotEmpty()) {
            sb.appendLine().appendLine("Hints (simple rules, not a diagnosis):")
            for (h in hs) {
                val mark = when (h.level) { Level.GOOD -> "OK   "; Level.WATCH -> "WATCH"; Level.BAD -> "CHECK"; Level.INFO -> "NOTE " }
                sb.appendLine("  $mark ${h.title}: ${h.detail}")
            }
        }
        rec.warnings.forEach { sb.appendLine("Note: $it") }
        return sb.toString()
    }

    // -- xlsx written by hand (no extra libraries) -----------------------------------------------
    private fun col(n: Int): String {
        var k = n + 1
        val sb = StringBuilder()
        while (k > 0) {
            val r = (k - 1) % 26
            sb.insert(0, ('A' + r))
            k = (k - 1) / 26
        }
        return sb.toString()
    }

    private fun esc(s: String) = s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("\"", "&quot;")

    private fun cell(ref: String, v: Any?, style: Int): String {
        val st = if (style != 0) " s=\"$style\"" else ""
        return when (v) {
            null -> if (style != 0) "<c r=\"$ref\"$st/>" else ""
            is Number -> "<c r=\"$ref\"$st><v>$v</v></c>"
            else -> "<c r=\"$ref\"$st t=\"inlineStr\"><is><t xml:space=\"preserve\">${esc(v.toString())}</t></is></c>"
        }
    }

    private fun sheet(rows: List<List<Any?>>, widths: List<Double>, freeze: Boolean, styles: List<List<Int>>): String {
        val sb = StringBuilder("<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?><worksheet xmlns=\"http://schemas.openxmlformats.org/spreadsheetml/2006/main\">")
        if (freeze) sb.append("<sheetViews><sheetView workbookViewId=\"0\"><pane ySplit=\"1\" topLeftCell=\"A2\" activePane=\"bottomLeft\" state=\"frozen\"/></sheetView></sheetViews>")
        sb.append("<cols>")
        widths.forEachIndexed { i, w -> sb.append("<col min=\"${i + 1}\" max=\"${i + 1}\" width=\"$w\" customWidth=\"1\"/>") }
        sb.append("</cols><sheetData>")
        rows.forEachIndexed { r, row ->
            sb.append("<row r=\"${r + 1}\">")
            row.forEachIndexed { c, v -> sb.append(cell("${col(c)}${r + 1}", v, styles.getOrNull(r)?.getOrNull(c) ?: 0)) }
            sb.append("</row>")
        }
        sb.append("</sheetData></worksheet>")
        return sb.toString()
    }

    private fun excelTime(ms: Long): Double {
        val dt = Recording.toLocal(ms)
        return Duration.between(LocalDateTime.of(1899, 12, 30, 0, 0), dt).toMillis() / 86400000.0
    }

    fun xlsx(rec: Recording, out: File, car: String = "", notes: String = ""): File {
        val bold = 1; val time = 2; val num = 3
        val head = listOf("Time", "Elapsed (s)") + rec.items.map { it.label }
        val data = mutableListOf<List<Any?>>(head)
        val styles = mutableListOf(List(head.size) { bold })
        val el = rec.elapsed
        for (i in rec.timesMs.indices) {
            data += listOf<Any?>(excelTime(rec.timesMs[i]), Math.round(el[i] * 1000) / 1000.0) + rec.items.map { it.values[i] ?: it.raw[i].ifEmpty { null } }
            styles += listOf(time, num)
        }
        val widths = listOf(23.0, 11.0) + head.drop(2).map { (it.length * 0.9).coerceIn(10.0, 40.0) }
        val summ = mutableListOf<List<Any?>>(listOf("Recording", rec.name))
        if (car.isNotEmpty()) summ += listOf("Car", car)
        rec.start?.let { summ += listOf("Recorded", it.format(TIME)) }
        summ += listOf("Duration", fmtDuration(rec.activeS) + if (rec.pauses.isNotEmpty()) " (+ ${rec.pauses.size} pause(s), ${fmtDuration(rec.spanS)} in all)" else "")
        summ += listOf("Samples", rec.samples)
        summ += listOf("Samples per second", Math.round(rec.rateHz * 100) / 100.0)
        if (notes.isNotEmpty()) summ += listOf("Notes", notes)
        summ += listOf<Any?>()
        val tableRow = summ.size
        summ += listOf("Item", "Unit", "Samples", "Min", "Average", "Max", "First", "Last")
        for (it in rec.items) {
            val s = it.stats()
            summ += if (s.n > 0) listOf(it.name, it.unit, s.n, s.min, Math.round(s.avg * 10000) / 10000.0, s.max, s.first, s.last)
            else listOf(it.name, it.unit, 0, null, s.texts.joinToString(", ") { t -> t.first }.ifEmpty { null })
        }
        val hs = hints(rec)
        if (hs.isNotEmpty()) {
            summ += listOf<Any?>()
            summ += listOf("Hints (simple rules, not a diagnosis)")
            for (h in hs) summ += listOf(h.title, when (h.level) { Level.GOOD -> "OK"; Level.WATCH -> "Watch"; Level.BAD -> "Check"; Level.INFO -> "Note" }, h.detail)
        }
        val sstyles = summ.indices.map { if (it == tableRow) List(8) { bold } else listOf(bold) }
        val stylesXml = "<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?><styleSheet xmlns=\"http://schemas.openxmlformats.org/spreadsheetml/2006/main\">" +
            "<numFmts count=\"1\"><numFmt numFmtId=\"164\" formatCode=\"yyyy-mm-dd hh:mm:ss.000\"/></numFmts>" +
            "<fonts count=\"2\"><font><sz val=\"11\"/><name val=\"Calibri\"/></font><font><b/><sz val=\"11\"/><name val=\"Calibri\"/></font></fonts>" +
            "<fills count=\"2\"><fill><patternFill patternType=\"none\"/></fill><fill><patternFill patternType=\"gray125\"/></fill></fills>" +
            "<borders count=\"1\"><border><left/><right/><top/><bottom/><diagonal/></border></borders>" +
            "<cellStyleXfs count=\"1\"><xf numFmtId=\"0\" fontId=\"0\" fillId=\"0\" borderId=\"0\"/></cellStyleXfs>" +
            "<cellXfs count=\"4\"><xf numFmtId=\"0\" fontId=\"0\" fillId=\"0\" borderId=\"0\" xfId=\"0\"/>" +
            "<xf numFmtId=\"0\" fontId=\"1\" fillId=\"0\" borderId=\"0\" xfId=\"0\" applyFont=\"1\"/>" +
            "<xf numFmtId=\"164\" fontId=\"0\" fillId=\"0\" borderId=\"0\" xfId=\"0\" applyNumberFormat=\"1\"/>" +
            "<xf numFmtId=\"2\" fontId=\"0\" fillId=\"0\" borderId=\"0\" xfId=\"0\" applyNumberFormat=\"1\"/></cellXfs></styleSheet>"
        val ct = "application/vnd.openxmlformats-officedocument.spreadsheetml"
        val files = linkedMapOf(
            "[Content_Types].xml" to "<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?><Types xmlns=\"http://schemas.openxmlformats.org/package/2006/content-types\">" +
                "<Default Extension=\"rels\" ContentType=\"application/vnd.openxmlformats-package.relationships+xml\"/><Default Extension=\"xml\" ContentType=\"application/xml\"/>" +
                "<Override PartName=\"/xl/workbook.xml\" ContentType=\"$ct.sheet.main+xml\"/>" +
                "<Override PartName=\"/xl/worksheets/sheet1.xml\" ContentType=\"$ct.worksheet+xml\"/>" +
                "<Override PartName=\"/xl/worksheets/sheet2.xml\" ContentType=\"$ct.worksheet+xml\"/>" +
                "<Override PartName=\"/xl/styles.xml\" ContentType=\"$ct.styles+xml\"/></Types>",
            "_rels/.rels" to "<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?><Relationships xmlns=\"http://schemas.openxmlformats.org/package/2006/relationships\">" +
                "<Relationship Id=\"rId1\" Type=\"http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument\" Target=\"xl/workbook.xml\"/></Relationships>",
            "xl/workbook.xml" to "<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?><workbook xmlns=\"http://schemas.openxmlformats.org/spreadsheetml/2006/main\" xmlns:r=\"http://schemas.openxmlformats.org/officeDocument/2006/relationships\">" +
                "<sheets><sheet name=\"Data\" sheetId=\"1\" r:id=\"rId1\"/><sheet name=\"Summary\" sheetId=\"2\" r:id=\"rId2\"/></sheets></workbook>",
            "xl/_rels/workbook.xml.rels" to "<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?><Relationships xmlns=\"http://schemas.openxmlformats.org/package/2006/relationships\">" +
                "<Relationship Id=\"rId1\" Type=\"http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet\" Target=\"worksheets/sheet1.xml\"/>" +
                "<Relationship Id=\"rId2\" Type=\"http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet\" Target=\"worksheets/sheet2.xml\"/>" +
                "<Relationship Id=\"rId3\" Type=\"http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles\" Target=\"styles.xml\"/></Relationships>",
            "xl/styles.xml" to stylesXml,
            "xl/worksheets/sheet1.xml" to sheet(data, widths, true, styles),
            "xl/worksheets/sheet2.xml" to sheet(summ, listOf(38.0, 12.0, 60.0, 10.0, 10.0, 10.0, 10.0, 10.0), false, sstyles),
        )
        ZipOutputStream(out.outputStream()).use { z ->
            for ((name, body) in files) {
                z.putNextEntry(ZipEntry(name))
                z.write(body.toByteArray(Charsets.UTF_8))
                z.closeEntry()
            }
        }
        return out
    }

    fun export(rec: Recording, f: Format, out: File, car: String = "", notes: String = "", chartItems: List<Int>? = null, dark: Boolean = false): File {
        when (f) {
            Format.ORIGINAL -> rec.file.copyTo(out, overwrite = true)
            Format.CLEAN -> out.writeText("﻿" + cleanCsv(rec), Charsets.UTF_8)
            Format.XLSX -> xlsx(rec, out, car, notes)
            Format.SUMMARY -> out.writeText(summary(rec, car, notes))
            Format.PNG -> Chart.renderPng(rec, out, chartItems ?: rec.items.indices.toList(), (if (car.isNotEmpty()) "$car · " else "") + rec.name, dark)
            Format.ZIP -> zip(listOf(Triple(rec, car, notes)), out)
            Format.PDF -> Report.write(rec, out, car, notes, chartItems)
        }
        return out
    }

    fun zip(recs: List<Triple<Recording, String, String>>, out: File): File {
        val tmp = File(out.parentFile, ".zip-parts").apply { deleteRecursively(); mkdirs() }
        ZipOutputStream(out.outputStream()).use { z ->
            val readme = StringBuilder("AnyScan recordings\n\n")
            for ((rec, car, notes) in recs) {
                for (f in listOf(Format.PDF, Format.ORIGINAL, Format.CLEAN, Format.XLSX, Format.SUMMARY, Format.PNG)) {
                    val p = export(rec, f, File(tmp, defaultName(rec, f)), car, notes)
                    z.putNextEntry(ZipEntry("${safeName(rec.name)}/${safeName(p.name)}"))
                    p.inputStream().use { it.copyTo(z) }
                    z.closeEntry()
                }
                val whenS = rec.start?.format(DateTimeFormatter.ofPattern("yyyy-MM-dd HH:mm")) ?: "?"
                readme.append("- ${rec.name}${if (car.isNotEmpty()) " ($car)" else ""}: $whenS, ${fmtDuration(rec.activeS)}, ${rec.items.size} items, ${rec.samples} samples\n")
            }
            z.putNextEntry(ZipEntry("README.txt"))
            z.write(readme.toString().toByteArray())
            z.closeEntry()
        }
        tmp.deleteRecursively()
        return out
    }
}

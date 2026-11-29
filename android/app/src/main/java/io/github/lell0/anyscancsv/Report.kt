package io.github.lell0.anyscancsv

import android.graphics.Canvas
import android.graphics.Paint
import android.graphics.Typeface
import android.graphics.pdf.PdfDocument
import android.text.Layout
import android.text.StaticLayout
import android.text.TextPaint
import java.io.File
import java.time.format.DateTimeFormatter

/** A4 PDF report of one recording, like the desktop app's report.py: details, hints, per-item
 *  stats (idle vs above idle) and chart pages. */
object Report {
    private const val W = 595
    private const val H = 842
    private const val M = 40f
    private val INK = 0xFF1A1A1A.toInt()
    private val INK2 = 0xFF666666.toInt()
    private val RULE = 0xFFD9D9D9.toInt()

    private class Pager(val doc: PdfDocument) {
        var n = 0
        lateinit var page: PdfDocument.Page
        lateinit var c: Canvas
        var y = M

        fun start() {
            n++
            page = doc.startPage(PdfDocument.PageInfo.Builder(W, H, n).create())
            c = page.canvas
            y = M
        }

        fun finish() {
            text("AnyScan CSV ${BuildConfig.VERSION_NAME} · https://github.com/LELL0/anyscan-csv · page $n", 7f, color = INK2, top = H - M + 4, align = Layout.Alignment.ALIGN_CENTER, advance = false)
            doc.finishPage(page)
        }

        fun text(s: String, size: Float, bold: Boolean = false, color: Int = INK, x: Float = M, width: Float = W - 2 * M,
                 top: Float = y, align: Layout.Alignment = Layout.Alignment.ALIGN_NORMAL, advance: Boolean = true): Float {
            val p = TextPaint(Paint.ANTI_ALIAS_FLAG).apply { textSize = size; this.color = color; typeface = if (bold) Typeface.DEFAULT_BOLD else Typeface.DEFAULT }
            val lay = StaticLayout.Builder.obtain(s, 0, s.length, p, width.toInt().coerceAtLeast(10)).setAlignment(align).build()
            c.save(); c.translate(x, top); lay.draw(c); c.restore()
            if (advance) y = top + lay.height
            return lay.height.toFloat()
        }

        fun rule(gap: Float = 6f) {
            y += gap
            c.drawLine(M, y, W - M, y, Paint().apply { color = RULE; strokeWidth = 0.6f })
            y += gap
        }

        fun room(need: Float) = y + need <= H - M - 16
        fun next() { finish(); start() }
    }

    fun write(rec: Recording, out: File, car: String = "", notes: String = "", chartItems: List<Int>? = null): File {
        val doc = PdfDocument()
        val pg = Pager(doc)
        pg.start()
        pg.text(car.ifEmpty { rec.name }, 18f, bold = true)
        val sub = buildList {
            if (car.isNotEmpty()) add(rec.name)
            rec.start?.let { add(it.format(DateTimeFormatter.ofPattern("EEEE d MMMM yyyy, HH:mm:ss"))) }
        }.joinToString(" · ")
        pg.y += 2
        pg.text(sub, 10f, color = INK2)
        pg.y += 6
        val facts = listOf("Length ${fmtDuration(rec.activeS)}" + if (rec.pauses.isNotEmpty()) " (${fmtDuration(rec.spanS)} with ${rec.pauses.size} pause(s))" else "",
            "${rec.samples} samples, ${"%.1f".format(rec.rateHz)} per second", "${rec.items.size} items")
        pg.text(facts.joinToString("   ·   "), 9.5f)
        if (notes.isNotEmpty()) { pg.y += 4; pg.text("Notes: $notes", 9.5f) }
        pg.rule(8f)

        val hs = hints(rec)
        if (hs.isNotEmpty()) {
            pg.text("Hints", 12f, bold = true)
            pg.text("Simple rules of thumb: a reading aid, not a diagnosis. Read the fault codes to confirm.", 8f, color = INK2)
            pg.y += 4
            for (h in hs) {
                val (color, word) = when (h.level) {
                    Level.GOOD -> 0xFF0AAC23.toInt() to "OK"; Level.WATCH -> 0xFFFBB315.toInt() to "Watch"
                    Level.BAD -> 0xFFDC3C3D.toInt() to "Check"; Level.INFO -> 0xFF8C8C8C.toInt() to "Note"
                }
                if (!pg.room(40f)) pg.next()
                pg.c.drawCircle(M + 4, pg.y + 6, 3.5f, Paint(Paint.ANTI_ALIAS_FLAG).apply { this.color = color })
                pg.text("$word: ${h.title}", 9.5f, bold = true, x = M + 14, width = W - 2 * M - 14)
                pg.text(h.detail, 8.5f, color = INK2, x = M + 14, width = W - 2 * M - 14)
                pg.y += 4
            }
            pg.rule(6f)
        }

        val idle = Analysis.phaseRows(rec, "idle")
        val raised = Analysis.phaseRows(rec, "raised")
        val split = idle.size >= 3 && raised.size >= 3
        val cols = listOf("Item", "Unit", "Min", "Avg", "Max") + if (split) listOf("Idle avg", "Above idle") else emptyList()
        val widths = (listOf(0f, 40f, 55f, 55f, 55f) + if (split) listOf(60f, 60f) else emptyList()).toMutableList()
        widths[0] = (W - 2 * M) - widths.drop(1).sum()
        if (!pg.room(60f)) pg.next()
        pg.text("Items", 12f, bold = true)
        pg.y += 4
        fun row(cells: List<String>, bold: Boolean = false) {
            var x = M
            var h = 0f
            val top = pg.y
            cells.forEachIndexed { i, c ->
                h = maxOf(h, pg.text(c, 8.5f, bold = bold, x = x, width = widths[i] - 4, top = top,
                    align = if (i < 2) Layout.Alignment.ALIGN_NORMAL else Layout.Alignment.ALIGN_OPPOSITE, advance = false))
                x += widths[i]
            }
            pg.y = top + h + 3
        }
        row(cols, bold = true)
        for (it in rec.items) {
            if (!pg.room(24f)) { pg.next(); row(cols, bold = true) }
            val s = it.stats()
            if (s.n > 0) {
                val d = s.decimals.coerceIn(0, 3)
                val cells = mutableListOf(it.name, it.unit, fmtNum(s.min, d), fmtNum(s.avg, maxOf(d, 1)), fmtNum(s.max, d))
                if (split) {
                    val si = it.stats(idle); val sr = it.stats(raised)
                    cells += if (si.n > 0) fmtNum(si.avg, maxOf(d, 1)) else "-"
                    cells += if (sr.n > 0) fmtNum(sr.avg, maxOf(d, 1)) else "-"
                }
                row(cells)
            } else {
                val txt = s.texts.joinToString(", ") { t -> "${t.first} ×${t.second}" }.ifEmpty { "-" }
                val top = pg.y
                val h1 = pg.text(it.name, 8.5f, x = M, width = widths[0] - 4, top = top, advance = false)
                val h2 = pg.text(txt, 8.5f, x = M + widths[0] + widths[1], width = widths.drop(2).sum() - 4, top = top, align = Layout.Alignment.ALIGN_OPPOSITE, advance = false)
                pg.y = top + maxOf(h1, h2) + 3
            }
        }
        rec.warnings.forEach { pg.text("Note: $it", 8f, color = INK2) }

        var items = (chartItems ?: rec.items.indices.toList()).filter { i -> rec.items[i].values.any { it != null } }
        val lane = Chart.TITLE_H + Chart.LANE_H + Chart.GAP
        while (items.isNotEmpty()) {
            pg.next()
            val per = maxOf(1, ((H - 2 * M - 30 - Chart.AXIS_H - 2 * Chart.PAD) / lane).toInt())
            val part = items.take(per)
            items = items.drop(per)
            pg.text("Chart", 12f, bold = true)
            pg.y += 4
            val hgt = 2 * Chart.PAD + part.size * lane + Chart.AXIS_H
            pg.c.save()
            pg.c.translate(M, pg.y)
            pg.c.clipRect(0f, 0f, W - 2 * M, hgt)
            Chart.draw(pg.c, W - 2 * M, hgt, rec, part, Chart.LIGHT)
            pg.c.restore()
            pg.y += hgt
        }
        pg.finish()
        out.outputStream().use { doc.writeTo(it) }
        doc.close()
        return out
    }
}

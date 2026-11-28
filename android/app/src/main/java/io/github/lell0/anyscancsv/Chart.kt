package io.github.lell0.anyscancsv

import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.DashPathEffect
import android.graphics.Paint
import android.graphics.Path
import android.graphics.Typeface
import java.io.File
import java.io.FileOutputStream
import java.time.format.DateTimeFormatter
import kotlin.math.abs
import kotlin.math.roundToInt

/** Small-multiples chart (one lane per item, each on its own scale, pauses cut out), drawn on an
 *  android.graphics.Canvas so the screen and the PNG export look the same. Units are dp. */
object Chart {
    const val LANE_H = 84f
    const val TITLE_H = 20f
    const val GAP = 12f
    const val AXIS_H = 24f
    const val PAD = 12f
    const val GUTTER = 44f

    data class Theme(val surface: Int, val ink: Int, val ink2: Int, val grid: Int, val axis: Int, val line: Int, val pause: Int)

    val LIGHT = Theme(0xFFFFFFFF.toInt(), 0xFF191919.toInt(), 0xFF666666.toInt(), 0xFFE7E7E7.toInt(), 0xFFC2C2C2.toInt(), 0xFF257DE0.toInt(), 0xFFF2A600.toInt())
    val DARK = Theme(0xFF191919.toInt(), 0xFFEFEFEF.toInt(), 0xFF9C9C9C.toInt(), 0xFF303030.toInt(), 0xFF474747.toInt(), 0xFF338CED.toInt(), 0xFFD28E05.toInt())

    class Layout(var x0: Float = 0f, var x1: Float = 0f, var tMax: Double = 1.0, var axis: List<Double> = emptyList()) {
        fun xOf(t: Double) = x0 + (t / tMax).toFloat() * (x1 - x0)
        fun indexAt(x: Float): Int? {
            if (axis.isEmpty() || x < x0 - 8 || x > x1 + 8) return null
            val t = (x - x0) / (x1 - x0).coerceAtLeast(1f) * tMax
            var lo = 0
            var hi = axis.size - 1
            while (lo < hi) {
                val mid = (lo + hi) / 2
                if (axis[mid] < t) lo = mid + 1 else hi = mid
            }
            if (lo > 0 && abs(axis[lo - 1] - t) < abs(axis[lo] - t)) lo--
            return lo
        }
    }

    fun neededHeight(nItems: Int, title: Boolean = false): Float =
        PAD + (if (title) 44f else 0f) + nItems.coerceAtLeast(1) * (TITLE_H + LANE_H + GAP) + AXIS_H + PAD

    private fun paint(color: Int, size: Float = 10f, bold: Boolean = false) = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        this.color = color
        textSize = size
        typeface = if (bold) Typeface.DEFAULT_BOLD else Typeface.DEFAULT
    }

    private fun Canvas.text(s: String, x: Float, top: Float, p: Paint, align: Paint.Align = Paint.Align.LEFT) {
        p.textAlign = align
        drawText(s, x, top - p.ascent(), p)
    }

    private fun niceRange(lo: Double, hi: Double): Pair<Double, Double> {
        if (lo == hi) {
            val pad = if (lo != 0.0) abs(lo) * 0.05 else 1.0
            return lo - pad to hi + pad
        }
        val pad = (hi - lo) * 0.08
        return lo - pad to hi + pad
    }

    private fun tickStep(span: Double, maxTicks: Int): Double {
        for (s in listOf(1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600)) if (span / s <= maxTicks) return s.toDouble()
        return 3600.0 * kotlin.math.ceil(span / 3600 / maxTicks)
    }

    private fun mmss(t: Double): String {
        val s = t.roundToInt()
        return if (s < 3600) "${s / 60}:${"%02d".format(s % 60)}" else "${s / 3600}:${"%02d".format(s % 3600 / 60)}:${"%02d".format(s % 60)}"
    }

    /** Draws at dp scale; width/height in dp. hoverX in dp (null = no readout). */
    fun draw(c: Canvas, width: Float, height: Float, rec: Recording, items: List<Int>, th: Theme, hoverX: Float? = null, title: String? = null): Layout {
        val lay = Layout()
        c.drawColor(th.surface)
        var y = PAD
        if (title != null) {
            c.text(title, PAD, y, paint(th.ink, 14f, true))
            val sub = buildList {
                rec.start?.let { add(it.format(DateTimeFormatter.ofPattern("EEE d MMM yyyy, HH:mm:ss"))) }
                add(fmtDuration(rec.activeS) + if (rec.pauses.isNotEmpty()) " (${rec.pauses.size} pause(s) cut out)" else "")
                add("${rec.samples} samples, ${"%.1f".format(rec.rateHz)}/s")
            }.joinToString("  ·  ")
            c.text(sub, PAD, y + 20f, paint(th.ink2, 10f))
            y += 44f
        }
        val sel = items.filter { it in rec.items.indices }
        if (sel.isEmpty() || rec.samples == 0) {
            c.text(if (rec.samples == 0) "No data to draw" else "Pick items to draw", width / 2, y + 24f, paint(th.ink2, 11f), Paint.Align.CENTER)
            return lay
        }
        val axis = rec.activeAxis
        lay.axis = axis
        lay.tMax = if (axis.last() > 0) axis.last() else 1.0
        lay.x0 = PAD + GUTTER
        lay.x1 = width - PAD - 4f
        val el = rec.elapsed
        val usual = rec.usualIntervalS
        val pausesX = rec.pauses.mapNotNull { p ->
            val k = el.indexOfFirst { it > p.atS + p.lengthS - 1e-6 }
            if (k >= 0) lay.xOf(axis[k] - usual / 2) to p.lengthS else null
        }
        val pauseStarts = (1 until el.size).filter { k -> rec.pauses.any { abs(el[k - 1] - it.atS) < 1e-6 } }.toSet()
        val hoverI = hoverX?.let { lay.indexAt(it) }

        val gridP = Paint().apply { strokeWidth = 1f; style = Paint.Style.STROKE }
        val lineP = Paint(Paint.ANTI_ALIAS_FLAG).apply {
            color = th.line; strokeWidth = 2f; style = Paint.Style.STROKE; strokeJoin = Paint.Join.ROUND; strokeCap = Paint.Cap.ROUND
        }
        val pauseP = Paint().apply { color = th.pause; strokeWidth = 1f; style = Paint.Style.STROKE; pathEffect = DashPathEffect(floatArrayOf(3f, 3f), 0f) }
        val titleP = paint(th.ink, 10f, true)
        val statP = paint(th.ink2, 9f)
        val scaleP = paint(th.ink2, 8f)
        val bodyBold = paint(th.ink, 9f, true)

        val lanes = ArrayList<Triple<Float, Float, Int>>()
        for ((n, idx) in sel.withIndex()) {
            val it = rec.items[idx]
            val s = it.stats()
            val label = it.label
            val avail = lay.x1 - PAD - (if (s.n > 0) 170f else 0f)
            c.text(ellipsize(label, titleP, avail), PAD, y, titleP)
            val d = s.decimals.coerceIn(0, 3)
            if (s.n > 0) c.text("min ${fmtNum(s.min, d)}  avg ${fmtNum(s.avg, maxOf(d, 1))}  max ${fmtNum(s.max, d)}", lay.x1, y + 1f, statP, Paint.Align.RIGHT)
            val top = y + TITLE_H
            val bottom = top + LANE_H
            lanes += Triple(top, bottom, idx)
            val (lo, hi) = if (s.n > 0) niceRange(s.min, s.max) else 0.0 to 1.0
            for ((frac, isAxis) in listOf(0f to false, 0.5f to false, 1f to true)) {
                val gy = top + frac * LANE_H
                gridP.color = if (isAxis) th.axis else th.grid
                c.drawLine(lay.x0, gy, lay.x1, gy, gridP)
            }
            if (s.n > 0) {
                c.text(fmtNum(hi, d), lay.x0 - 5f, top - 6f, scaleP, Paint.Align.RIGHT)
                c.text(fmtNum(lo, d), lay.x0 - 5f, bottom - 6f, scaleP, Paint.Align.RIGHT)
            }
            for ((px, _) in pausesX) c.drawLine(px, top, px, bottom, pauseP)
            if (s.n > 0) {
                val path = Path()
                var pen = false
                for (k in it.values.indices) {
                    val v = it.values[k]
                    if (v == null || k in pauseStarts) pen = false
                    if (v == null) continue
                    val x = lay.xOf(axis[k])
                    val yy = (bottom - (v - lo) / (hi - lo) * LANE_H).toFloat()
                    if (pen) path.lineTo(x, yy) else { path.moveTo(x, yy); path.lineTo(x + 0.01f, yy); pen = true }
                }
                c.save()
                c.clipRect(lay.x0, top - 1f, lay.x1, bottom + 1f)
                c.drawPath(path, lineP)
                c.restore()
            }
            if (n == 0) for ((px, length) in pausesX) {
                val lbl = "paused ${fmtDuration(length)}"
                val tw = scaleP.measureText(lbl)
                c.drawRect(px + 2f, top + 2f, px + tw + 8f, top + 15f, Paint().apply { color = th.surface; alpha = 230 })
                c.text(lbl, px + 5f, top + 3f, scaleP)
            }
            if (hoverI != null && s.n > 0) {
                val v = it.values[hoverI]
                val hx = lay.xOf(axis[hoverI])
                var ty = top + 4f
                if (v != null) {
                    val hy = (bottom - (v - lo) / (hi - lo) * LANE_H).toFloat()
                    c.drawCircle(hx, hy, 6f, Paint(Paint.ANTI_ALIAS_FLAG).apply { color = th.surface })
                    c.drawCircle(hx, hy, 4f, Paint(Paint.ANTI_ALIAS_FLAG).apply { color = th.line })
                    ty = (hy - 22f).coerceIn(top, bottom - 16f)
                }
                val raw = it.raw[hoverI]
                val txt = (raw.ifEmpty { "–" }) + if (it.unit.isNotEmpty() && raw.isNotEmpty()) " ${it.unit}" else ""
                val tw = bodyBold.measureText(txt)
                val right = hx > (lay.x0 + lay.x1) / 2
                val bx = if (right) hx - tw - 14f else hx + 10f
                c.drawRect(bx - 4f, ty - 1f, bx + tw + 4f, ty + 14f, Paint().apply { color = th.surface; alpha = 235 })
                c.text(txt, bx, ty, bodyBold)
            }
            y = bottom + GAP
        }
        val ay = y - GAP + 4f
        val step = tickStep(lay.tMax, maxOf(2, ((lay.x1 - lay.x0) / 70f).toInt()))
        var t = 0.0
        gridP.color = th.axis
        while (t <= lay.tMax + 1e-6) {
            val x = lay.xOf(t)
            c.drawLine(x, ay, x, ay + 4f, gridP)
            c.text(mmss(t), x, ay + 5f, scaleP, Paint.Align.CENTER)
            t += step
        }
        if (hoverI != null) {
            val hx = lay.xOf(axis[hoverI])
            c.drawLine(hx, lanes.first().first, hx, lanes.last().second, Paint().apply { color = th.ink2; alpha = 180; strokeWidth = 1f })
            val ms = rec.timesMs[hoverI]
            val label = Recording.toLocal(ms).format(DateTimeFormatter.ofPattern("HH:mm:ss")) + ".%03d  (+%s)".format(ms % 1000, mmss(el[hoverI]))
            val tw = bodyBold.measureText(label)
            val bx = (hx - tw / 2).coerceIn(lay.x0, lay.x1 - tw)
            c.drawRect(bx - 5f, ay + 2f, bx + tw + 5f, ay + 18f, Paint().apply { color = th.ink })
            c.text(label, bx, ay + 4f, paint(th.surface, 9f, true))
        }
        return lay
    }

    private fun ellipsize(s: String, p: Paint, maxW: Float): String {
        if (p.measureText(s) <= maxW) return s
        var t = s
        while (t.length > 4 && p.measureText("$t…") > maxW) t = t.dropLast(1)
        return "$t…"
    }

    fun renderPng(rec: Recording, out: File, items: List<Int>, title: String, dark: Boolean = false, widthDp: Int = 1000, scale: Float = 2f): File {
        val h = neededHeight(items.size, title = true)
        val bmp = Bitmap.createBitmap((widthDp * scale).toInt(), (h * scale).toInt(), Bitmap.Config.ARGB_8888)
        val c = Canvas(bmp)
        c.scale(scale, scale)
        draw(c, widthDp.toFloat(), h, rec, items, if (dark) DARK else LIGHT, title = title)
        FileOutputStream(out).use { bmp.compress(Bitmap.CompressFormat.PNG, 100, it) }
        bmp.recycle()
        return out
    }

    fun sparkline(c: Canvas, w: Float, h: Float, rec: Recording, idx: Int, color: Int) {
        val it = rec.items[idx]
        val s = it.stats()
        if (s.n == 0 || rec.samples < 2) return
        val (lo, hi) = niceRange(s.min, s.max)
        val axis = rec.activeAxis
        val tMax = axis.last().takeIf { it > 0 } ?: 1.0
        val p = Paint(Paint.ANTI_ALIAS_FLAG).apply { this.color = color; strokeWidth = 1.5f; style = Paint.Style.STROKE; strokeJoin = Paint.Join.ROUND }
        val path = Path()
        var pen = false
        val step = maxOf(1, axis.size / (w * 2).toInt().coerceAtLeast(1))
        var k = 0
        while (k < axis.size) {
            val v = it.values[k]
            if (v == null) { pen = false; k += step; continue }
            val x = 1f + (axis[k] / tMax).toFloat() * (w - 2f)
            val y = (h - 1f - (v - lo) / (hi - lo) * (h - 2f)).toFloat()
            if (pen) path.lineTo(x, y) else { path.moveTo(x, y); pen = true }
            k += step
        }
        c.drawPath(path, p)
    }
}

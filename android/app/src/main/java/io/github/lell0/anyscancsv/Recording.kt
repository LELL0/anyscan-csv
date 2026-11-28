package io.github.lell0.anyscancsv

import java.io.File
import java.time.Instant
import java.time.LocalDateTime
import java.time.ZoneId
import kotlin.math.max
import kotlin.math.round
import kotlin.math.sqrt

/** One live-data recording as the Anyscan app saves it: header ",Item--unit,..." and rows that
 *  start with the time in epoch milliseconds. Same rules as the desktop app (recording.py). */
class Item(val index: Int, val name: String, val unit: String) {
    val raw = ArrayList<String>()
    val values = ArrayList<Double?>()
    val label get() = if (unit.isNotEmpty()) "$name ($unit)" else name

    fun stats(rows: List<Int>? = null): Stats {
        val idx = rows ?: values.indices.toList()
        val nums = idx.mapNotNull { values[it] }
        if (nums.isEmpty()) {
            val texts = idx.filter { values[it] == null && raw[it].isNotEmpty() }.groupingBy { raw[it] }.eachCount()
                .entries.sortedByDescending { it.value }.take(5).map { it.key to it.value }
            return Stats(0, texts = texts)
        }
        val avg = nums.sum() / nums.size
        val sd = sqrt(nums.sumOf { (it - avg) * (it - avg) } / nums.size)
        val decimals = idx.map { raw[it] }.filter { it.isNotEmpty() }
            .maxOfOrNull { r -> if ('.' in r) r.substringAfter('.').length else 0 } ?: 0
        return Stats(nums.size, nums.min(), nums.max(), avg, sd, nums.first(), nums.last(), nums.min() == nums.max(), decimals)
    }
}

data class Stats(
    val n: Int, val min: Double = 0.0, val max: Double = 0.0, val avg: Double = 0.0, val sd: Double = 0.0,
    val first: Double = 0.0, val last: Double = 0.0, val constant: Boolean = false, val decimals: Int = 0,
    val texts: List<Pair<String, Int>> = emptyList(),
)

data class Pause(val atS: Double, val lengthS: Double)

class Recording(val file: File, val items: List<Item>, val timesMs: List<Long>) {
    var shortRows = 0
    var longRows = 0
    var badRows = 0
    var headerMerged = false

    val name: String get() = file.nameWithoutExtension
    val make: String get() = NAME_RE.matchEntire(name)?.groupValues?.get(1) ?: if ('_' in name) name.substringBefore('_') else ""
    val samples get() = timesMs.size

    val start: LocalDateTime? get() = timesMs.firstOrNull()?.let { toLocal(it) } ?: namedTime
    val end: LocalDateTime? get() = timesMs.lastOrNull()?.let { toLocal(it) }

    val namedTime: LocalDateTime?
        get() {
            val m = NAME_RE.matchEntire(name) ?: return null
            val g = m.groupValues
            return runCatching { LocalDateTime.of(2000 + g[2].toInt(), g[3].toInt(), g[4].toInt(), g[5].toInt(), g[6].toInt(), g[7].toInt()) }.getOrNull()
        }

    val elapsed: List<Double> by lazy { if (timesMs.isEmpty()) emptyList() else timesMs.map { (it - timesMs[0]) / 1000.0 } }
    val spanS: Double get() = if (timesMs.size > 1) (timesMs.last() - timesMs.first()) / 1000.0 else 0.0

    val usualIntervalS: Double by lazy {
        val gaps = timesMs.zipWithNext { a, b -> (b - a) / 1000.0 }.filter { it > 0 }.sorted()
        if (gaps.isEmpty()) 0.0 else gaps[gaps.size / 2]
    }
    private val pauseLimit get() = max(PAUSE_MIN_S, usualIntervalS * PAUSE_FACTOR)

    val pauses: List<Pause> by lazy {
        elapsed.zipWithNext().filter { (a, b) -> b - a > pauseLimit }.map { (a, b) -> Pause(a, b - a) }
    }
    val activeS: Double get() = spanS - pauses.sumOf { it.lengthS }
    val rateHz: Double get() = if (activeS > 0 && samples > 1) (samples - 1) / activeS else 0.0

    /** Elapsed time with the pauses cut out, for charts. */
    val activeAxis: List<Double> by lazy {
        var cut = 0.0
        var prev: Double? = null
        elapsed.map { t ->
            if (prev != null && t - prev!! > pauseLimit) cut += (t - prev!!) - usualIntervalS
            prev = t
            t - cut
        }
    }

    val warnings: List<String>
        get() = buildList {
            if (shortRows > 0) add("$shortRows sample(s) missing some values (pause or stop mid-sample)")
            if (longRows > 0) add("$longRows row(s) had more values than items; extra values ignored")
            if (badRows > 0) add("$badRows line(s) without a valid time were skipped")
            if (headerMerged) add("an item name contains a comma; columns were matched by their '--unit' part")
        }

    companion object {
        val NAME_RE = Regex("^(.+?)_(\\d{2})-(\\d{2})-(\\d{2}) (\\d{2})-(\\d{2})-(\\d{2})$")
        const val PAUSE_FACTOR = 8
        const val PAUSE_MIN_S = 3.0

        fun toLocal(ms: Long): LocalDateTime = LocalDateTime.ofInstant(Instant.ofEpochMilli(ms), ZoneId.systemDefault())

        fun parse(file: File): Recording {
            var text = file.readText(Charsets.UTF_8)
            if (text.startsWith("﻿")) text = text.substring(1)
            val lines = text.split("\n").map { it.trimEnd('\r') }.dropLastWhile { it.isBlank() }
            if (lines.isEmpty()) return Recording(file, emptyList(), emptyList())
            val plain = lines[0].split(",").drop(1)
            val merged = ArrayList<String>()
            var buf: String? = null
            for (t in plain) {
                buf = if (buf == null) t else "$buf,$t"
                if ("--" in buf) { merged.add(buf); buf = null }
            }
            if (buf != null) merged.add(buf)
            val rows = lines.drop(1).filter { it.isNotBlank() }.map { it.split(",") }
            var cols: List<String> = if (merged.isEmpty()) plain else merged
            var wasMerged = merged.isNotEmpty() && merged.size != plain.size
            if (wasMerged && rows.isNotEmpty()) {
                val width = rows.groupingBy { it.size - 1 }.eachCount().maxByOrNull { it.value }!!.key
                if (width == plain.size && width != cols.size) { cols = plain; wasMerged = false }
            }
            val items = cols.mapIndexed { i, c ->
                val k = c.lastIndexOf("--")
                if (k >= 0) Item(i, c.substring(0, k).trim(), c.substring(k + 2).trim()) else Item(i, c.trim(), "")
            }
            val times = ArrayList<Long>()
            val rec = Recording(file, items, times)
            rec.headerMerged = wasMerged
            val n = items.size
            for (r in rows) {
                val t = r[0].trim().toLongOrNull()
                if (t == null) { rec.badRows++; continue }
                var vals = r.drop(1)
                if (vals.size > n) { rec.longRows++; vals = vals.take(n) }
                vals = vals + List(n - vals.size) { "" }
                if (vals.any { it.isBlank() }) rec.shortRows++
                times.add(t)
                for ((it, v) in items.zip(vals)) {
                    val s = v.trim()
                    it.raw.add(s)
                    it.values.add(s.toDoubleOrNull()?.takeIf { d -> d.isFinite() })
                }
            }
            return rec
        }
    }
}

fun fmtDuration(s: Double): String {
    var t = round(s).toLong()
    if (t < 60) return "$t s"
    var m = t / 60
    t %= 60
    if (m < 60) return if (t > 0) "$m min $t s" else "$m min"
    val h = m / 60
    m %= 60
    return "$h h $m min"
}

fun fmtNum(v: Double?, decimals: Int = 2): String = when {
    v == null -> "-"
    decimals <= 0 -> String.format(java.util.Locale.US, "%.0f", v)
    else -> String.format(java.util.Locale.US, "%.${decimals}f", v)
}

fun fmtSize(n: Long): String = when {
    n < 1024 -> "$n B"
    n < 1024 * 1024 -> String.format(java.util.Locale.US, "%.1f KB", n / 1024.0)
    else -> String.format(java.util.Locale.US, "%.1f MB", n / 1024.0 / 1024.0)
}

fun Recording.shortInfo(): String =
    "${fmtDuration(activeS)} · ${items.size} item${if (items.size != 1) "s" else ""} · $samples samples"

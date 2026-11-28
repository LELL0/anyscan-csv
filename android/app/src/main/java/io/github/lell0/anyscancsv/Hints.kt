package io.github.lell0.anyscancsv

import kotlin.math.abs

/** Plain-rule hints, the same rules as the desktop app (hints.py). A reading aid, not a diagnosis. */
enum class Level { GOOD, WATCH, BAD, INFO }

data class Hint(val level: Level, val title: String, val detail: String, val items: List<Int> = emptyList())

private val TRIM_RE = Regex("fuel\\s*trim|\\bstft\\b|\\bltft\\b|fuel\\s*adapt|mixture\\s*adapt|lambda\\s*(sensor\\s*)?correction|lambda\\s*control", RegexOption.IGNORE_CASE)
private val SHORT_RE = Regex("short|\\bstft\\b|lambda\\s*(sensor\\s*)?correction|lambda\\s*control", RegexOption.IGNORE_CASE)
private val LONG_RE = Regex("long|\\bltft\\b|adapt", RegexOption.IGNORE_CASE)
private val BANK_RE = Regex("bank\\s*([12])|\\bb([12])\\b|\\bb([12])s\\d", RegexOption.IGNORE_CASE)
private val O2_RE = Regex("\\bo2\\b|oxygen|lambda\\s*sensor|heated\\s*sensor", RegexOption.IGNORE_CASE)
private val UP_RE = Regex("upstream|\\bs1\\b|b\\ds1|sensor\\s*1|front|pre[- ]?cat", RegexOption.IGNORE_CASE)
private val DOWN_RE = Regex("downstream|\\bs2\\b|b\\ds2|sensor\\s*2|rear|post[- ]?cat", RegexOption.IGNORE_CASE)
private val VOLT_RE = Regex("battery\\s*voltage|control\\s*module\\s*voltage|system\\s*voltage|ecu\\s*voltage|supply\\s*voltage|module\\s*voltage", RegexOption.IGNORE_CASE)
private val RPM_RE = Regex("engine\\s*speed|\\brpm\\b", RegexOption.IGNORE_CASE)
private val COOLANT_RE = Regex("coolant|engine\\s*temp", RegexOption.IGNORE_CASE)

private fun bank(name: String): String {
    val m = BANK_RE.find(name) ?: return "1"
    return m.groupValues.drop(1).first { it.isNotEmpty() }
}

private fun trimLevel(v: Double) = when { abs(v) <= 5 -> Level.GOOD; abs(v) <= 10 -> Level.WATCH; else -> Level.BAD }

private fun trimWords(v: Double): String {
    if (abs(v) <= 5) return "within ±5%: good"
    val side = if (v > 0) "lean (ECU adding fuel)" else "rich (ECU taking fuel away)"
    return "$side, " + if (abs(v) <= 10) "worth watching (±5–10%)" else "beyond ±10%: worth investigating"
}

private fun signed(v: Double) = String.format(java.util.Locale.US, "%+.1f", v)

fun hints(rec: Recording): List<Hint> {
    val out = ArrayList<Hint>()
    val rpm = rec.items.firstOrNull { RPM_RE.containsMatchIn(it.name) && it.unit.lowercase() in setOf("rpm", "1/min", "r/min", "") && it.values.any { v -> v != null } }
    var running: Boolean? = null
    if (rpm != null) {
        val s = rpm.stats()
        running = s.avg > 400
        if (running && s.avg < 1100 && s.max < 1500 && s.n >= 10) {
            val spread = s.max - s.min
            val lvl = if (spread <= 100) Level.GOOD else if (spread <= 200) Level.WATCH else Level.BAD
            out += Hint(lvl, "Idle speed", "${fmtNum(s.avg, 0)} rpm average, ${fmtNum(s.min, 0)}–${fmtNum(s.max, 0)} rpm (spread ${fmtNum(spread, 0)} rpm)", listOf(rpm.index))
        }
    }

    val banks = LinkedHashMap<String, Pair<MutableList<Item>, MutableList<Item>>>()
    for (it in rec.items) {
        if (it.unit != "%" || !TRIM_RE.containsMatchIn(it.name) || it.values.all { v -> v == null }) continue
        val s = it.stats()
        out += Hint(trimLevel(s.avg), it.name, "average ${signed(s.avg)}% (${signed(s.min)} to ${signed(s.max)}): ${trimWords(s.avg)}", listOf(it.index))
        val b = banks.getOrPut(bank(it.name)) { mutableListOf<Item>() to mutableListOf() }
        if (SHORT_RE.containsMatchIn(it.name)) b.first += it else if (LONG_RE.containsMatchIn(it.name)) b.second += it
    }
    for ((b, kinds) in banks.toSortedMap()) {
        if (kinds.first.size == 1 && kinds.second.size == 1) {
            val st = kinds.first[0].stats().avg
            val lt = kinds.second[0].stats().avg
            val total = st + lt
            out += Hint(trimLevel(total), "Total fuel trim bank $b", "${signed(total)}% (short ${signed(st)} + long ${signed(lt)}): ${trimWords(total)}",
                listOf(kinds.first[0].index, kinds.second[0].index))
        }
    }

    for (it in rec.items) {
        if (it.unit.uppercase() != "V" || !O2_RE.containsMatchIn(it.name) || it.values.all { v -> v == null }) continue
        val s = it.stats()
        if (s.max > 1.3) continue
        if (s.constant) {
            out += Hint(Level.INFO, it.name, "never changes (${fmtNum(s.min, 3)} V): sensor not fitted, not active yet, or the ECU shows a placeholder", listOf(it.index))
            continue
        }
        if (DOWN_RE.containsMatchIn(it.name) && !UP_RE.containsMatchIn(it.name)) continue
        val range = "${fmtNum(s.min, 2)}–${fmtNum(s.max, 2)} V"
        out += when {
            s.min < 0.3 && s.max > 0.6 -> Hint(Level.GOOD, it.name, "swings $range, both sides of 0.45 V: switching", listOf(it.index))
            s.min >= 0.6 -> Hint(if (s.n >= 30) Level.BAD else Level.WATCH, it.name, "stays high ($range): rich or sensor stuck", listOf(it.index))
            s.max <= 0.3 -> Hint(if (s.n >= 30) Level.BAD else Level.WATCH, it.name, "stays low ($range): lean, air leak or sensor stuck", listOf(it.index))
            else -> {
                val slow = if (rec.rateHz < 5) "; at ${String.format(java.util.Locale.US, "%.1f", rec.rateHz)} samples/s the real peaks can be missed, so check again at a higher rate (fewer items)" else ""
                Hint(Level.WATCH, it.name, "stays mid-range ($range): lazy sensor, or not warm yet$slow", listOf(it.index))
            }
        }
    }

    for (it in rec.items) {
        if (it.unit.uppercase() != "V" || !VOLT_RE.containsMatchIn(it.name) || it.values.all { v -> v == null }) continue
        val s = it.stats()
        val avg = s.avg
        val (lvl, words) = if (running == false) {
            val l = if (avg >= 12.4) Level.GOOD else if (avg >= 12.0) Level.WATCH else Level.BAD
            l to "engine off: " + when (l) { Level.GOOD -> "battery charged"; Level.WATCH -> "battery low"; else -> "battery flat or failing" }
        } else {
            val l = if (avg in 13.2..14.8) Level.GOOD else if (avg in 12.8..15.0) Level.WATCH else Level.BAD
            var w = when { l == Level.GOOD -> "engine running: charging OK (13.2–14.8 V)"; avg < 13.2 -> "engine running: charging low"; else -> "engine running: charging high" }
            if (running == null) w += " (no engine speed in this recording, assumed running)"
            l to w
        }
        out += Hint(lvl, it.name, "${fmtNum(avg, 2)} V average (${fmtNum(s.min, 2)}–${fmtNum(s.max, 2)}): $words", listOf(it.index))
    }

    for (it in rec.items) {
        val unit = it.unit.uppercase().replace("°", "").replace("DEG", "").replace(" ", "")
        if (!COOLANT_RE.containsMatchIn(it.name) || it.values.all { v -> v == null } || unit !in setOf("C", "F")) continue
        val s = it.stats()
        val hi = if (unit == "F") (s.max - 32) / 1.8 else s.max
        out += when {
            hi > 110 -> Hint(Level.BAD, it.name, "reached ${fmtNum(s.max, 0)} ${it.unit}: running hot", listOf(it.index))
            hi < 70 && rec.activeS > 600 -> Hint(Level.WATCH, it.name, "stayed below ${fmtNum(s.max, 0)} ${it.unit} for ${(rec.activeS / 60).toInt()} min: slow warm-up, thermostat?", listOf(it.index))
            hi < 70 -> Hint(Level.INFO, it.name, "max ${fmtNum(s.max, 0)} ${it.unit}: engine not warm yet; trims and O2 readings settle when warm", listOf(it.index))
            else -> Hint(Level.GOOD, it.name, "${fmtNum(s.min, 0)}–${fmtNum(s.max, 0)} ${it.unit}", listOf(it.index))
        }
    }

    val numeric = rec.items.filter { it.values.any { v -> v != null } }
    if (rec.samples >= 20 && rec.items.size >= 3 && numeric.size == rec.items.size && numeric.all { it.stats().constant }) {
        out += Hint(Level.BAD, "Frozen data", "every item has the same value in every sample: the live data froze; leave Live Data and re-enter, or reconnect the dongle")
    }
    return out
}

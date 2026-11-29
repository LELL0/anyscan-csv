package io.github.lell0.anyscancsv

import java.time.LocalDate
import java.time.LocalDateTime
import java.time.format.DateTimeFormatter

/** Same as the desktop app's analysis.py: engine phases from RPM, which item is which, VIN decoding,
 *  and what an Anyscan report's file name says. */
object Analysis {
    private val RPM_RE = Regex("engine\\s*speed|\\brpm\\b", RegexOption.IGNORE_CASE)
    private val STATUS_RE = Regex("fuel\\s*system.*status|fuel\\s*status", RegexOption.IGNORE_CASE)

    fun rpmItem(rec: Recording): Item? = rec.items.firstOrNull {
        RPM_RE.containsMatchIn(it.name) && it.unit.lowercase() in setOf("rpm", "1/min", "r/min", "") && it.values.any { v -> v != null }
    }

    fun statusItems(rec: Recording): List<Item> = rec.items.filter { STATUS_RE.containsMatchIn(it.name) && it.values.all { v -> v == null } && it.raw.any { r -> r.isNotEmpty() } }

    data class Phase(val kind: String, val first: Int, val last: Int, val fromS: Double, val toS: Double, val rpmAvg: Double) {
        val rows get() = (first..last).toList()
    }

    val PHASE_NAMES = mapOf("off" to "engine off", "idle" to "idle", "raised" to "above idle", "transition" to "changing")

    fun idleLimit(rec: Recording): Double {
        val rpm = rpmItem(rec) ?: return 1100.0
        val low = rpm.values.filterNotNull().filter { it >= 300 && it < 1100 }.sorted()
        if (low.size < 5) return 1100.0
        return minOf(1250.0, maxOf(950.0, low[low.size / 2] + 250))
    }

    fun phases(rec: Recording, minS: Double = 3.0): List<Phase> {
        val rpm = rpmItem(rec) ?: return emptyList()
        if (rec.samples == 0) return emptyList()
        val lim = idleLimit(rec)
        val kinds = rpm.values.map { v -> v?.let { if (it < 300) "off" else if (it < lim) "idle" else "raised" } }.toMutableList()
        var last: String? = null
        for (i in kinds.indices) { if (kinds[i] == null) kinds[i] = last else last = kinds[i] }
        val firstKind = kinds.firstOrNull { it != null } ?: "idle"
        for (i in kinds.indices) if (kinds[i] == null) kinds[i] = firstKind
        val el = rec.elapsed
        val runs = ArrayList<IntArray>()      // [kindIndex, a, b]
        val names = ArrayList<String>()
        for (i in kinds.indices) {
            if (names.isNotEmpty() && names.last() == kinds[i]) runs.last()[2] = i
            else { names += kinds[i]!!; runs += intArrayOf(names.size - 1, i, i) }
        }
        val merged = ArrayList<Triple<String, Int, Int>>()
        for ((j, r) in runs.withIndex()) {
            val k = if (el[r[2]] - el[r[1]] >= minS || runs.size == 1) names[j] else "transition"
            if (merged.isNotEmpty() && merged.last().first == k) merged[merged.size - 1] = Triple(k, merged.last().second, r[2])
            else merged += Triple(k, r[1], r[2])
        }
        return merged.map { (k, a, b) ->
            val vals = (a..b).mapNotNull { rpm.values[it] }
            Phase(k, a, b, el[a], el[b], if (vals.isEmpty()) 0.0 else vals.average())
        }
    }

    fun phaseRows(rec: Recording, kind: String, minS: Double = 0.0): List<Int> =
        phases(rec).filter { it.kind == kind && it.toS - it.fromS >= minS }.flatMap { it.rows }

    // -- VIN ---------------------------------------------------------------------------------------
    private val WMI = mapOf(
        "KMH" to "Hyundai", "KMF" to "Hyundai", "5NP" to "Hyundai", "TMA" to "Hyundai", "MAL" to "Hyundai", "NLH" to "Hyundai",
        "KNA" to "Kia", "KND" to "Kia", "KNE" to "Kia", "U5Y" to "Kia", "5XY" to "Kia", "3KP" to "Kia",
        "JT" to "Toyota", "2T" to "Toyota", "4T" to "Toyota", "5T" to "Toyota", "SB1" to "Toyota", "NMT" to "Toyota",
        "1J4" to "Jeep", "1J8" to "Jeep", "1C4" to "Jeep/Chrysler", "3C4" to "Chrysler/Jeep",
        "JN" to "Nissan", "1N" to "Nissan", "JH" to "Honda", "1HG" to "Honda", "WVW" to "Volkswagen", "WAU" to "Audi",
        "WBA" to "BMW", "WDB" to "Mercedes-Benz", "WDD" to "Mercedes-Benz", "VF1" to "Renault", "VF3" to "Peugeot",
        "VF7" to "Citroën", "ZFA" to "Fiat", "1G" to "GM", "1F" to "Ford", "WF0" to "Ford", "JM" to "Mazda", "JS" to "Suzuki",
        "JF" to "Subaru", "KL" to "Daewoo/Chevrolet",
    )
    private const val YEAR = "ABCDEFGHJKLMNPRSTVWXY123456789"
    private val MAKE_PREFIX = mapOf("KIA" to "Kia", "HYUNDAI" to "Hyundai", "TOYOTA" to "Toyota", "JEEP" to "Jeep", "LEXUS" to "Toyota")

    fun vinMake(vin: String): String = WMI[vin.uppercase().take(3)] ?: WMI[vin.uppercase().take(2)] ?: ""

    fun vinYear(vin: String): Int? {
        if (vin.length != 17) return null
        val k = YEAR.indexOf(vin[9].uppercaseChar())
        if (k < 0) return null
        val y = 2010 + k
        return if (y > LocalDate.now().year + 1) y - 30 else y
    }

    fun vinLabel(vin: String): String {
        val make = vinMake(vin).ifEmpty { "Car" }
        val y = vinYear(vin)
        return "$make${if (y != null) " $y" else ""} (VIN $vin)"
    }

    fun makeMatches(recordingMake: String, vin: String): Boolean {
        val want = MAKE_PREFIX[recordingMake.uppercase()] ?: return true
        val have = vinMake(vin).ifEmpty { return true }
        return have.lowercase().contains(want.lowercase())
    }

    private val REPORT_RE = Regex("^(\\d{4})_([^_]+)_(.+)_([A-HJ-NPR-Z0-9]{17})_Report_(\\d{4}-\\d{2}-\\d{2}) (\\d{6})\\.pdf$")
    private val REPORT2_RE = Regex("^(.+?)(20\\d{10})\\.pdf$")

    data class ReportInfo(val car: String?, val vin: String?, val time: LocalDateTime?)

    fun reportInfo(name: String): ReportInfo {
        REPORT_RE.matchEntire(name)?.let { m ->
            val g = m.groupValues
            val make = if (g[2] == g[2].uppercase()) g[2].lowercase().replaceFirstChar { it.uppercase() } else g[2]
            val t = runCatching { LocalDateTime.parse("${g[5]} ${g[6]}", DateTimeFormatter.ofPattern("yyyy-MM-dd HHmmss")) }.getOrNull()
            return ReportInfo("$make ${g[3]} ${g[1]}", g[4], t)
        }
        REPORT2_RE.matchEntire(name)?.let { m ->
            val t = runCatching { LocalDateTime.parse(m.groupValues[2], DateTimeFormatter.ofPattern("yyyyMMddHHmm")) }.getOrNull()
            val v = Regex("[A-HJ-NPR-Z0-9]{17}").find(m.groupValues[1])?.value?.takeIf { vinMake(it).isNotEmpty() }
            return ReportInfo(m.groupValues[1], v, t)
        }
        return ReportInfo(null, null, null)
    }

    /** "260314090500.log" (a VIN scan's log) -> its time. */
    fun logTime(name: String): LocalDateTime? = Regex("^(\\d{12})\\.log$").matchEntire(name)?.let {
        runCatching { LocalDateTime.parse("20" + it.groupValues[1], DateTimeFormatter.ofPattern("yyyyMMddHHmmss")) }.getOrNull()
    }
}

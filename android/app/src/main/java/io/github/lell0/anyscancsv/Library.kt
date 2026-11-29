package io.github.lell0.anyscancsv

import android.content.Context
import android.net.Uri
import android.provider.OpenableColumns
import org.json.JSONObject
import java.io.File
import java.security.MessageDigest
import java.time.LocalDateTime
import java.time.ZoneId
import java.time.Instant

/** The app's own copy of every recording (filesDir/recordings) plus a JSON file with car, notes
 *  and source per file, and the phone files already seen (so they're copied once). */
class Library(context: Context) {
    val root = File(context.filesDir, "recordings").apply { mkdirs() }
    val removedDir = File(root, ".removed").apply { mkdirs() }
    val reportsDir = File(context.filesDir, "reports").apply { mkdirs() }
    private val metaFile = File(root, ".library.json")
    private val cache = HashMap<String, Pair<Pair<Long, Long>, Recording>>()

    @Synchronized
    fun meta(): JSONObject {
        val m = runCatching { JSONObject(metaFile.readText()) }.getOrElse { JSONObject() }
        if (!m.has("files")) m.put("files", JSONObject())
        for (k in listOf("seen", "vin_scans", "reports", "vin_names")) if (!m.has(k)) m.put(k, JSONObject())
        return m
    }

    @Synchronized
    private fun save(m: JSONObject) {
        val tmp = File(root, ".library.json.part")
        tmp.writeText(m.toString(1))
        tmp.renameTo(metaFile)
    }

    fun info(name: String): JSONObject = meta().getJSONObject("files").optJSONObject(name) ?: JSONObject()

    @Synchronized
    fun setInfo(name: String, vararg fields: Pair<String, String?>) {
        val m = meta()
        val files = m.getJSONObject("files")
        val e = files.optJSONObject(name) ?: JSONObject().also { files.put(name, it) }
        for ((k, v) in fields) if (v.isNullOrEmpty()) e.remove(k) else e.put(k, v)
        save(m)
    }

    fun files(): List<File> = root.listFiles { f -> f.isFile && f.name.endsWith(".csv", true) && !f.name.startsWith(".") }?.sortedBy { it.name } ?: emptyList()

    @Synchronized
    fun recording(f: File): Recording {
        val key = f.lastModified() to f.length()
        cache[f.path]?.let { if (it.first == key) return it.second }
        val rec = Recording.parse(f)
        cache[f.path] = key to rec
        return rec
    }

    data class Entry(val file: File, val rec: Recording, val info: JSONObject) {
        val car: String get() = info.optString("car")
        val notes: String get() = info.optString("notes")
    }

    fun entries(): List<Entry> {
        val files = meta().getJSONObject("files")
        return files().mapNotNull { f -> runCatching { Entry(f, recording(f), files.optJSONObject(f.name) ?: JSONObject()) }.getOrNull() }
            .sortedByDescending { it.rec.start ?: LocalDateTime.ofInstant(Instant.ofEpochMilli(it.file.lastModified()), ZoneId.systemDefault()) }
    }

    private fun sha256(b: ByteArray): String = MessageDigest.getInstance("SHA-256").digest(b).joinToString("") { "%02x".format(it) }

    /** Adds bytes as a recording unless the same content is already there (or was removed).
     *  Returns (new file or null, library name that holds this content). */
    @Synchronized
    fun add(bytes: ByteArray, name: String, extra: Map<String, String> = emptyMap(), seenKey: String? = null): Pair<File?, String> {
        val m = meta()
        val files = m.getJSONObject("files")
        val digest = sha256(bytes)
        // existing content?
        for (f in files()) {
            val e = files.optJSONObject(f.name) ?: JSONObject().also { files.put(f.name, it) }
            if (e.optString("sha256").isEmpty() || e.optLong("size") != f.length()) {
                e.put("sha256", sha256(f.readBytes()))
                e.put("size", f.length())
            }
            if (e.optString("sha256") == digest) {
                seenKey?.let { m.getJSONObject("seen").put(it, f.name) }
                save(m)
                return null to f.name
            }
        }
        for (k in files.keys()) {
            val e = files.getJSONObject(k)
            if (e.has("removed") && e.optString("sha256") == digest) {
                seenKey?.let { m.getJSONObject("seen").put(it, k) }
                save(m)
                return null to k
            }
        }
        val safe = Exports.safeName(name).let { if (it.endsWith(".csv", true)) it else "$it.csv" }
        var dest = File(root, safe)
        var n = 2
        while (dest.exists() || File(removedDir, dest.name).exists()) {
            dest = File(root, safe.removeSuffix(".csv") + " ($n).csv")
            n++
        }
        val tmp = File(root, ".${dest.name}.part")
        tmp.writeBytes(bytes)
        tmp.renameTo(dest)
        val e = JSONObject()
        for ((k, v) in extra) if (v.isNotEmpty()) e.put(k, v)
        e.put("sha256", digest)
        e.put("size", dest.length())
        e.put("added_at", LocalDateTime.now().withNano(0).toString())
        files.put(dest.name, e)
        seenKey?.let { m.getJSONObject("seen").put(it, dest.name) }
        save(m)
        return dest to dest.name
    }

    fun isSeen(key: String) = meta().getJSONObject("seen").has(key)

    fun importUri(context: Context, uri: Uri): File? {
        val name = context.contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use { c ->
            if (c.moveToFirst()) c.getString(0) else null
        } ?: uri.lastPathSegment?.substringAfterLast('/') ?: "imported.csv"
        val bytes = context.contentResolver.openInputStream(uri)?.use { it.readBytes() } ?: return null
        val head = bytes.take(4096).toByteArray().toString(Charsets.UTF_8).removePrefix("﻿")
        if (!head.startsWith(",") || "--" !in head.substringBefore('\n')) throw IllegalArgumentException("$name is not an Anyscan recording")
        return add(bytes, name, mapOf("source" to "import", "original_path" to name)).first
    }

    @Synchronized
    fun remove(name: String) {
        val m = meta()
        File(root, name).takeIf { it.exists() }?.renameTo(File(removedDir, name))
        val files = m.getJSONObject("files")
        (files.optJSONObject(name) ?: JSONObject().also { files.put(name, it) }).put("removed", LocalDateTime.now().withNano(0).toString())
        save(m)
    }

    @Synchronized
    fun restore(name: String): Boolean {
        val src = File(removedDir, name)
        val dest = File(root, name)
        if (!src.exists() || dest.exists()) return false
        src.renameTo(dest)
        val m = meta()
        m.getJSONObject("files").optJSONObject(name)?.remove("removed")
        save(m)
        return true
    }

    // -- VIN scans, the app's PDF reports, and car names from them ------------------------------
    @Synchronized
    fun isVinScanSeen(key: String) = meta().getJSONObject("vin_scans").has(key)

    @Synchronized
    fun addVinScan(key: String, time: LocalDateTime?, vin: String?) {
        val m = meta()
        m.getJSONObject("vin_scans").put(key, JSONObject().apply { time?.let { put("time", it.toString()) }; vin?.let { put("vin", it) } })
        save(m)
    }

    @Synchronized
    fun hasReport(name: String, size: Long) = meta().getJSONObject("reports").optJSONObject(name)?.optLong("size") == size && File(reportsDir, name).exists()

    @Synchronized
    fun addReport(name: String, bytes: ByteArray, remote: String): File {
        val safe = Exports.safeName(name).let { if (it.endsWith(".pdf", true)) it else "$it.pdf" }
        val f = File(reportsDir, safe)
        val tmp = File(reportsDir, ".$safe.part")
        tmp.writeBytes(bytes)
        tmp.renameTo(f)
        val info = Analysis.reportInfo(safe)
        val m = meta()
        m.getJSONObject("reports").put(safe, JSONObject().apply {
            put("size", bytes.size.toLong()); put("remote_path", remote)
            info.car?.let { put("car", it) }; info.vin?.let { put("vin", it) }; info.time?.let { put("time", it.toString()) }
        })
        if (info.vin != null && info.car != null && !m.getJSONObject("vin_names").has(info.vin)) m.getJSONObject("vin_names").put(info.vin, info.car)
        save(m)
        return f
    }

    data class Report(val file: File, val car: String, val vin: String, val time: LocalDateTime?)

    fun reports(): List<Report> {
        val m = meta().getJSONObject("reports")
        return (reportsDir.listFiles { f -> f.name.endsWith(".pdf", true) } ?: emptyArray()).map { f ->
            val e = m.optJSONObject(f.name)
            val info = Analysis.reportInfo(f.name)
            Report(f, e?.optString("car")?.ifEmpty { null } ?: info.car ?: f.nameWithoutExtension, e?.optString("vin") ?: info.vin ?: "",
                e?.optString("time")?.takeIf { it.isNotEmpty() }?.let { runCatching { LocalDateTime.parse(it) }.getOrNull() } ?: info.time)
        }.sortedByDescending { it.time }
    }

    private fun vinEvents(m: JSONObject): List<Pair<LocalDateTime, String>> {
        val out = ArrayList<Pair<LocalDateTime, String>>()
        for (key in listOf("vin_scans", "reports")) {
            val o = m.getJSONObject(key)
            for (k in o.keys()) {
                val e = o.getJSONObject(k)
                val vin = e.optString("vin")
                val t = e.optString("time").takeIf { it.isNotEmpty() }?.let { runCatching { LocalDateTime.parse(it) }.getOrNull() }
                if (vin.isNotEmpty() && t != null) out += t to vin
            }
        }
        return out
    }

    fun carName(vin: String): String = meta().getJSONObject("vin_names").optString(vin).ifEmpty { Analysis.vinLabel(vin) }

    /** Same rules as the desktop app: the VIN the app read from 45 min before to 15 min after a
     *  recording started (one car only, make-checked), else the car its session neighbours share. */
    @Synchronized
    fun autoLabel(): List<String> {
        val done = ArrayList<String>()
        val m = meta()
        val files = m.getJSONObject("files")
        val events = vinEvents(m)
        val all = entries()
        for (e in all) {
            val start = e.rec.start ?: continue
            if (e.car.isNotEmpty() || e.info.optString("vin").isNotEmpty()) continue
            val vins = events.filter { (t, v) -> !t.isBefore(start.minusMinutes(45)) && !t.isAfter(start.plusMinutes(15)) && Analysis.makeMatches(e.rec.make, v) }
                .map { it.second }.toSet()
            if (vins.size != 1) continue
            val vin = vins.first()
            val info = files.optJSONObject(e.file.name) ?: JSONObject().also { files.put(e.file.name, it) }
            info.put("vin", vin); info.put("car", carName(vin)); info.put("car_source", "vin-scan")
            done += e.file.name
        }
        save(m)
        val now = entries()
        for (e in now) {
            val start = e.rec.start ?: continue
            if (e.car.isNotEmpty()) continue
            val cars = now.filter { o -> o.file != e.file && o.car.isNotEmpty() && o.info.optString("car_source") != "same-session" && o.rec.make == e.rec.make &&
                o.rec.start != null && kotlin.math.abs(java.time.Duration.between(o.rec.start, start).seconds) <= 30 * 60 }.map { it.car }.toSet()
            if (cars.size == 1) { setInfo(e.file.name, "car" to cars.first(), "car_source" to "same-session"); done += e.file.name }
        }
        return done
    }

    @Synchronized
    fun rememberCar(name: String, car: String) {
        val m = meta()
        val vin = m.getJSONObject("files").optJSONObject(name)?.optString("vin").orEmpty()
        if (vin.isEmpty() || car.isEmpty()) return
        m.getJSONObject("vin_names").put(vin, car)
        val files = m.getJSONObject("files")
        for (k in files.keys()) {
            val e = files.getJSONObject(k)
            if (e.optString("vin") == vin && e.optString("car_source") == "vin-scan") e.put("car", car)
        }
        save(m)
    }

    /** The latest earlier recording of the same car. */
    fun previousOf(e: Entry): Entry? {
        val start = e.rec.start ?: return null
        if (e.car.isEmpty()) return null
        return entries().filter { it.file != e.file && it.car == e.car && it.rec.start?.isBefore(start) == true }.maxByOrNull { it.rec.start!! }
    }

    fun knownCars(defaultCar: String): List<String> {
        val files = meta().getJSONObject("files")
        val cars = files.keys().asSequence().mapNotNull { files.getJSONObject(it).optString("car").ifEmpty { null } }.toMutableSet()
        if (defaultCar.isNotEmpty()) cars += defaultCar
        return cars.sortedBy { it.lowercase() }
    }

    companion object {
        @Volatile private var instance: Library? = null
        fun get(context: Context): Library = instance ?: synchronized(this) { instance ?: Library(context.applicationContext).also { instance = it } }
    }
}

/** Settings in SharedPreferences. */
class Settings(context: Context) {
    private val p = context.getSharedPreferences("settings", Context.MODE_PRIVATE)
    var access: String
        get() = p.getString("access", "shizuku")!!
        set(v) = p.edit().putString("access", v).apply()
    var background: Boolean
        get() = p.getBoolean("background", true)
        set(v) = p.edit().putBoolean("background", v).apply()
    var notify: Boolean
        get() = p.getBoolean("notify", true)
        set(v) = p.edit().putBoolean("notify", v).apply()
    var copyToDownloads: Boolean
        get() = p.getBoolean("copy_to_downloads", true)
        set(v) = p.edit().putBoolean("copy_to_downloads", v).apply()
    var downloadsFormat: String
        get() = p.getString("downloads_format", "ORIGINAL")!!
        set(v) = p.edit().putString("downloads_format", v).apply()
    var defaultCar: String
        get() = p.getString("default_car", "")!!
        set(v) = p.edit().putString("default_car", v).apply()
    /** Phone time of the first successful listing: older recordings aren't copied to Download. */
    var firstSyncAt: Long
        get() = p.getLong("first_sync_at", 0)
        set(v) = p.edit().putLong("first_sync_at", v).apply()
}

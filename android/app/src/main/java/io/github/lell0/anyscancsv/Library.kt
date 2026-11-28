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
    private val metaFile = File(root, ".library.json")
    private val cache = HashMap<String, Pair<Pair<Long, Long>, Recording>>()

    @Synchronized
    fun meta(): JSONObject {
        val m = runCatching { JSONObject(metaFile.readText()) }.getOrElse { JSONObject() }
        if (!m.has("files")) m.put("files", JSONObject())
        if (!m.has("seen")) m.put("seen", JSONObject())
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
}

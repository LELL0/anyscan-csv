package io.github.lell0.anyscancsv

import android.Manifest
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.ContentValues
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.provider.MediaStore
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import androidx.work.CoroutineWorker
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import java.io.File
import java.time.LocalDateTime
import java.util.concurrent.TimeUnit

data class SyncResult(
    val newFiles: List<File> = emptyList(),
    val newReports: List<File> = emptyList(),
    val labelled: List<String> = emptyList(),
    val onPhone: Int? = null,          // recordings in the XTOOL folders (null = no XTOOL app)
    val copied: List<String> = emptyList(),
    val error: String? = null,
    val source: String = "",
)

object Sync {
    private val lock = Any()

    fun source(ctx: Context): Source? = when (Settings(ctx).access) {
        "shizuku" -> ShizukuSource
        "root" -> RootSource
        else -> null
    }

    /** Copies every recording the phone has that the library hasn't seen. Read only on the XTOOL side. */
    suspend fun run(ctx: Context): SyncResult {
        val settings = Settings(ctx)
        val src = source(ctx) ?: return SyncResult(error = "Automatic copy is off: pick Shizuku or root in Settings, or import files by hand")
        val lib = Library.get(ctx)
        val listing = try {
            src.list()
        } catch (e: Exception) {
            return SyncResult(error = e.message ?: e.toString(), source = src.label)
        } ?: return SyncResult(onPhone = null, source = src.label)
        val news = ArrayList<File>()
        val copied = ArrayList<String>()
        var err: String? = null
        if (settings.firstSyncAt == 0L && listing.now > 0) settings.firstSyncAt = listing.now
        for (rf in listing.files) {
            val key = "${src.label}|${rf.path}|${rf.size}"
            if (lib.isSeen(key)) continue
            if (listing.now > 0 && listing.now - rf.mtime < 4) continue  // still being written
            try {
                val bytes = src.read(rf.path)
                if (bytes.size.toLong() != rf.size) throw AccessError("${rf.name}: got ${bytes.size} bytes, expected ${rf.size}")
                val extra = mutableMapOf("source" to "phone", "via" to src.label, "remote_path" to rf.path,
                    "pulled_at" to LocalDateTime.now().withNano(0).toString())
                if (settings.defaultCar.isNotEmpty()) extra["car"] = settings.defaultCar
                val (f, _) = synchronized(lock) { lib.add(bytes, rf.name, extra, key) }
                if (f != null) {
                    news += f
                    // Only recordings made after the app started copying; not the whole history at once.
                    if (settings.copyToDownloads && rf.mtime >= settings.firstSyncAt - 60) {
                        runCatching { copied += copyToDownloads(ctx, f, Format.valueOf(settings.downloadsFormat)) }
                            .onFailure { err = "copy to Download: ${it.message}" }
                    }
                }
            } catch (e: Exception) {
                err = e.message ?: e.toString()
            }
        }
        // VIN scans (to name the car) and the app's saved PDF reports
        val reports = ArrayList<File>()
        for (rf in listing.vinLogs) {
            val key = "${src.label}|${rf.path}|${rf.size}"
            if (lib.isVinScanSeen(key)) continue
            runCatching {
                val text = String(src.read(rf.path), Charsets.ISO_8859_1)
                lib.addVinScan(key, Analysis.logTime(rf.name), Regex("VIN=([A-HJ-NPR-Z0-9]{17})").find(text)?.groupValues?.get(1))
            }.onFailure { err = "VIN scan: ${it.message}" }
        }
        for (rf in listing.reports) {
            if (lib.hasReport(Exports.safeName(rf.name), rf.size)) continue
            runCatching { reports += lib.addReport(rf.name, src.read(rf.path), rf.path) }.onFailure { err = "report: ${it.message}" }
        }
        val labelled = runCatching { lib.autoLabel() }.getOrDefault(emptyList())
        return SyncResult(news, reports, labelled, listing.files.size, copied, err, src.label)
    }

    /** Puts a copy in Download/AnyScan, where file managers and other apps can see it. */
    fun copyToDownloads(ctx: Context, f: File, fmt: Format): String {
        val lib = Library.get(ctx)
        val rec = lib.recording(f)
        val info = lib.info(f.name)
        val out = if (fmt == Format.ORIGINAL) f else {
            val dir = File(ctx.cacheDir, "export").apply { mkdirs() }
            Exports.export(rec, fmt, File(dir, Exports.defaultName(rec, fmt)), info.optString("car"), info.optString("notes"))
        }
        val name = if (fmt == Format.ORIGINAL) f.name else out.name
        val values = ContentValues().apply {
            put(MediaStore.MediaColumns.DISPLAY_NAME, name)
            put(MediaStore.MediaColumns.MIME_TYPE, fmt.mime)
            put(MediaStore.MediaColumns.RELATIVE_PATH, "Download/AnyScan")
        }
        val uri: Uri = ctx.contentResolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values) ?: throw AccessError("Download folder not writable")
        ctx.contentResolver.openOutputStream(uri)?.use { o -> out.inputStream().use { it.copyTo(o) } }
        return "Download/AnyScan/$name"
    }

    // -- notifications -----------------------------------------------------------------------------
    const val CHANNEL = "new_recordings"

    fun ensureChannel(ctx: Context) {
        val nm = ctx.getSystemService(NotificationManager::class.java)
        if (nm.getNotificationChannel(CHANNEL) == null) {
            nm.createNotificationChannel(NotificationChannel(CHANNEL, "New recordings", NotificationManager.IMPORTANCE_DEFAULT).apply {
                description = "A recording saved in Anyscan was copied"
            })
        }
    }

    fun notifyNew(ctx: Context, res: SyncResult) {
        if (res.newFiles.isEmpty() || !Settings(ctx).notify) return
        if (ctx.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) return
        ensureChannel(ctx)
        val lib = Library.get(ctx)
        val first = res.newFiles.first()
        val open = PendingIntent.getActivity(ctx, 0, Intent(ctx, MainActivity::class.java).putExtra("open", first.name)
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP), PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        val title = if (res.newFiles.size == 1) "New recording: ${first.nameWithoutExtension}" else "${res.newFiles.size} new recordings"
        val text = if (res.newFiles.size == 1) lib.recording(first).shortInfo() else res.newFiles.joinToString(", ") { it.nameWithoutExtension }
        val n = NotificationCompat.Builder(ctx, CHANNEL)
            .setSmallIcon(R.drawable.ic_notify)
            .setContentTitle(title)
            .setContentText(text + if (res.copied.isNotEmpty()) " · copy in Download/AnyScan" else "")
            .setContentIntent(open)
            .setAutoCancel(true)
            .build()
        NotificationManagerCompat.from(ctx).notify(first.name.hashCode(), n)
    }

    fun schedule(ctx: Context) {
        val wm = WorkManager.getInstance(ctx)
        if (Settings(ctx).background && Settings(ctx).access != "none") {
            wm.enqueueUniquePeriodicWork("sync", ExistingPeriodicWorkPolicy.UPDATE,
                PeriodicWorkRequestBuilder<SyncWorker>(15, TimeUnit.MINUTES).build())
        } else wm.cancelUniqueWork("sync")
    }
}

class SyncWorker(ctx: Context, params: WorkerParameters) : CoroutineWorker(ctx, params) {
    override suspend fun doWork(): Result {
        val res = Sync.run(applicationContext)
        Sync.notifyNew(applicationContext, res)
        return Result.success()
    }
}

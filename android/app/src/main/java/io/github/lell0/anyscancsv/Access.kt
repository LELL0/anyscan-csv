package io.github.lell0.anyscancsv

import android.content.ComponentName
import android.content.ServiceConnection
import android.content.pm.PackageManager
import android.os.IBinder
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withTimeoutOrNull
import rikka.shizuku.Shizuku
import java.io.ByteArrayOutputStream
import kotlin.coroutines.resume

/** Reading the Anyscan app's folder (Android/data/com.xtooltech.*), which Android 11+ hides from
 *  other apps. Two ways in: Shizuku (adb-level access, no root) or root (su). Read only. */
data class RemoteFile(val path: String, val size: Long, val mtime: Long) {
    val name get() = path.substringAfterLast('/')
}

data class Listing(val now: Long, val files: List<RemoteFile>, val vinLogs: List<RemoteFile> = emptyList(), val reports: List<RemoteFile> = emptyList())

/** Files the readers may open: recordings, the VIN scans' plain-text logs, and saved PDF reports. */
fun allowedPath(dataDir: String) = Regex("^" + Regex.escape(dataDir) + "/com\\.xtooltech\\.[^/]+/files/Diagnosis/(" +
    "CSVRecords/[^/]+\\.csv|traces/LXH_VINSCAN-[^/]+/[^/]+\\.log|Reports/[^/]+\\.pdf)$")

class AccessError(msg: String) : Exception(msg)

const val REC_SUBDIR = "files/Diagnosis/CSVRecords"

/** Shell script shared by both ways in. Prints NOW, one "<size> <mtime> <path>" per recording,
 *  NODIR when no XTOOL app is installed, END last. */
fun listScript(dataDir: String) = "echo NOW \$(date +%s); found=0; " +
    "for a in $dataDir/com.xtooltech.*; do [ -d \"\$a\" ] || continue; found=1; d=\"\$a/$REC_SUBDIR\"; " +
    "for f in \"\$a\"/files/Diagnosis/traces/LXH_VINSCAN-*/*.log; do [ -f \"\$f\" ] && [ ! -L \"\$f\" ] && echo \"V \$(stat -c '%s %Y' \"\$f\") \$f\"; done; " +
    "for f in \"\$a\"/files/Diagnosis/Reports/*.pdf; do [ -f \"\$f\" ] && [ ! -L \"\$f\" ] && echo \"R \$(stat -c '%s %Y' \"\$f\") \$f\"; done; " +
    "[ -d \"\$d\" ] || continue; for f in \"\$d\"/*.csv; do [ -f \"\$f\" ] && [ ! -L \"\$f\" ] && stat -c '%s %Y %n' \"\$f\"; done; done; " +
    "[ \$found = 1 ] || echo NODIR; echo END"

fun parseListing(out: String): Listing? {
    var now = 0L
    var ended = false
    val files = ArrayList<RemoteFile>()
    val vins = ArrayList<RemoteFile>()
    val reports = ArrayList<RemoteFile>()
    val re = Regex("^(\\d+) (\\d+) (/.+)$")
    val ex = Regex("^([VR]) (\\d+) (\\d+) (/.+)$")
    for (line in out.lines()) {
        when {
            line.startsWith("NOW ") -> now = line.substringAfter(' ').trim().toLongOrNull() ?: 0
            line == "NODIR" -> return null
            line == "END" -> ended = true
            ex.matches(line) -> ex.matchEntire(line)!!.groupValues.let { g ->
                (if (g[1] == "V") vins else reports) += RemoteFile(g[4], g[2].toLong(), g[3].toLong())
            }
            else -> re.matchEntire(line)?.let { files += RemoteFile(it.groupValues[3], it.groupValues[1].toLong(), it.groupValues[2].toLong()) }
        }
    }
    if (!ended) throw AccessError("listing was cut off")
    return Listing(now, files, vins, reports)
}

interface Source {
    val label: String
    suspend fun list(): Listing?
    suspend fun read(path: String): ByteArray
}

enum class AccessState { READY, NOT_INSTALLED, NOT_RUNNING, NO_PERMISSION, NO_ROOT, OFF }

object ShizukuSource : Source {
    override val label = "Shizuku"
    @Volatile private var service: IFileService? = null

    private val args by lazy {
        Shizuku.UserServiceArgs(ComponentName(BuildConfig.APPLICATION_ID, FileService::class.java.name))
            .daemon(false).processNameSuffix("files").debuggable(BuildConfig.DEBUG).version(BuildConfig.VERSION_CODE)
    }

    fun state(pm: PackageManager): AccessState {
        val installed = runCatching { pm.getPackageInfo("moe.shizuku.privileged.api", 0) }.isSuccess
        if (!Shizuku.pingBinder()) return if (installed) AccessState.NOT_RUNNING else AccessState.NOT_INSTALLED
        if (Shizuku.isPreV11()) return AccessState.NOT_RUNNING
        return if (Shizuku.checkSelfPermission() == PackageManager.PERMISSION_GRANTED) AccessState.READY else AccessState.NO_PERMISSION
    }

    private suspend fun connect(): IFileService {
        service?.takeIf { it.asBinder().pingBinder() }?.let { return it }
        if (!Shizuku.pingBinder()) {
            // Shizuku's binder arrives shortly after the process starts.
            withTimeoutOrNull(3000) {
                suspendCancellableCoroutine<Unit> { cont ->
                    val l = object : Shizuku.OnBinderReceivedListener {
                        override fun onBinderReceived() {
                            Shizuku.removeBinderReceivedListener(this)
                            if (cont.isActive) cont.resume(Unit)
                        }
                    }
                    Shizuku.addBinderReceivedListenerSticky(l)
                    cont.invokeOnCancellation { Shizuku.removeBinderReceivedListener(l) }
                }
            }
        }
        if (!Shizuku.pingBinder()) throw AccessError("Shizuku isn't running")
        if (Shizuku.checkSelfPermission() != PackageManager.PERMISSION_GRANTED) throw AccessError("Shizuku permission not granted yet")
        val s = withTimeoutOrNull(10000) {
            suspendCancellableCoroutine<IFileService> { cont ->
                val conn = object : ServiceConnection {
                    override fun onServiceConnected(name: ComponentName?, binder: IBinder?) {
                        val svc = IFileService.Stub.asInterface(binder)
                        service = svc
                        if (cont.isActive) cont.resume(svc)
                    }
                    override fun onServiceDisconnected(name: ComponentName?) { service = null }
                }
                Shizuku.bindUserService(args, conn)
            }
        } ?: throw AccessError("Shizuku didn't start the file service")
        return s
    }

    override suspend fun list(): Listing? = parseListing(connect().listRecordings() ?: "")

    override suspend fun read(path: String): ByteArray {
        val s = connect()
        val out = ByteArrayOutputStream()
        var off = 0L
        while (true) {
            val chunk = s.readChunk(path, off, 256 * 1024) ?: break
            if (chunk.isEmpty()) break
            out.write(chunk)
            off += chunk.size
        }
        return out.toByteArray()
    }
}

object RootSource : Source {
    override val label = "root"
    // The real folder behind /sdcard: no media-storage layer in the way for root.
    private const val DATA = "/data/media/0/Android/data"

    private fun su(cmd: String, timeoutS: Long = 20): Pair<Int, ByteArray> {
        val p = ProcessBuilder("su", "-c", cmd).redirectErrorStream(false).start()
        val bytes = p.inputStream.readBytes()
        if (!p.waitFor(timeoutS, java.util.concurrent.TimeUnit.SECONDS)) { p.destroy(); throw AccessError("su timed out") }
        return p.exitValue() to bytes
    }

    fun available(): Boolean = runCatching { su("id -u", 15).let { it.first == 0 && String(it.second).trim() == "0" } }.getOrDefault(false)

    override suspend fun list(): Listing? {
        val (code, out) = runCatching { su(listScript(DATA)) }.getOrElse { throw AccessError("root not available: ${it.message}") }
        if (code != 0 && out.isEmpty()) throw AccessError("root access was refused")
        return parseListing(String(out))
    }

    private val ALLOWED = allowedPath(DATA)

    private fun quote(p: String) = "'" + p.replace("'", "'\\''") + "'"

    override suspend fun read(path: String): ByteArray {
        if (!ALLOWED.matches(path)) throw AccessError("not an Anyscan file: $path")
        // Resolve symlinks as root and check the real target too, then read only that.
        val (rc, real) = su("readlink -f -- ${quote(path)}", 15)
        val target = String(real).trim()
        if (rc != 0 || !ALLOWED.matches(target)) throw AccessError("not an Anyscan file: $path")
        val (code, out) = su("cat -- ${quote(target)}", 60)
        if (code != 0) throw AccessError("couldn't read $path as root")
        return out
    }
}

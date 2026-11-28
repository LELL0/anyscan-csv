package io.github.lell0.anyscancsv

import androidx.annotation.Keep
import java.io.File
import java.io.RandomAccessFile
import kotlin.system.exitProcess

/** Runs in a separate process that Shizuku starts as the shell user (like `adb shell`), which may
 *  read Android/data. Only lists and reads the XTOOL apps' recordings; never writes. */
@Keep
class FileService() : IFileService.Stub() {
    companion object {
        val ALLOWED = Regex("^/storage/emulated/0/Android/data/com\\.xtooltech\\.[^/]+/files/Diagnosis/CSVRecords/[^/]+\\.csv$")
    }

    override fun destroy() {
        exitProcess(0)
    }

    override fun listRecordings(): String {
        val p = ProcessBuilder("sh", "-c", listScript("/sdcard/Android/data")).redirectErrorStream(false).start()
        val out = p.inputStream.bufferedReader().readText()
        p.waitFor()
        return out
    }

    override fun readChunk(path: String, offset: Long, len: Int): ByteArray {
        // Only the XTOOL recording folders, nothing else on the phone. The canonical path resolves
        // every symlink (and /sdcard itself), so a link inside the folder can't point elsewhere.
        val f = File(File(path).canonicalPath)
        if (!ALLOWED.matches(f.path)) throw SecurityException("not an Anyscan recording: $path")
        RandomAccessFile(f, "r").use { r ->
            if (offset >= r.length()) return ByteArray(0)
            r.seek(offset)
            val n = minOf(len.toLong(), r.length() - offset).toInt()
            val buf = ByteArray(n)
            r.readFully(buf)
            return buf
        }
    }
}

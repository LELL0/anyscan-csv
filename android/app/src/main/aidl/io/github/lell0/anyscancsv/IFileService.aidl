package io.github.lell0.anyscancsv;

// Runs inside Shizuku as the shell user, which may read Android/data on Android 11+.
interface IFileService {
    // Shizuku calls this one to stop the service (fixed transaction code).
    void destroy() = 16777114;

    // "NOW <epoch s>" then one "<size> <mtime> <path>" line per recording, "NODIR" when no
    // XTOOL app is installed, and "END" last.
    String listRecordings() = 1;

    // Up to len bytes of the file from offset (empty at the end).
    byte[] readChunk(String path, long offset, int len) = 2;
}

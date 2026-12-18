package org.margatlas.capture.core

import java.io.File
import java.io.FileOutputStream

/**
 * Lists the files of a session directory, hashes them and writes `manifest.json` atomically.
 * Raw stream files are never modified. Files that are known-broken (e.g. an MP4 whose recording was
 * killed before finalisation) are renamed with a `.partial` suffix by the caller and are not declared.
 */
object PackageFinalizer {
    const val MANIFEST = "manifest.json"
    val STREAM_ROLES = linkedMapOf("events.csv" to "events", "gnss.csv" to "gnss", "imu.csv" to "imu", "calibration.json" to "calibration")

    fun fileEntries(dir: File, segments: List<VideoSegment>): List<FileEntry> {
        val entries = mutableListOf<FileEntry>()
        for ((name, role) in STREAM_ROLES) {
            val f = File(dir, name)
            if (f.isFile) entries += entry(dir, f, role)
        }
        for (s in segments) {
            entries += entry(dir, File(dir, s.videoPath), "video")
            s.cameraTimestampsPath?.let { entries += entry(dir, File(dir, it), "camera_timestamps") }
        }
        return entries
    }

    private fun entry(dir: File, f: File, role: String): FileEntry {
        require(f.isFile) { "missing file ${f.relativeTo(dir)}" }
        return FileEntry(role, f.relativeTo(dir).invariantSeparatorsPath, Hashing.sha256(f), f.length())
    }

    /** Write manifest.json via temp file + fsync + rename so a crash never leaves a half-written manifest. */
    fun writeManifest(dir: File, manifest: SurveyManifest): File {
        val text = ManifestJson.json.encodeToString(SurveyManifest.serializer(), manifest) + "\n"
        val tmp = File(dir, "$MANIFEST.tmp")
        FileOutputStream(tmp).use { fos ->
            fos.write(text.toByteArray(Charsets.UTF_8))
            fos.fd.sync()
        }
        val target = File(dir, MANIFEST)
        check(tmp.renameTo(target)) { "could not rename manifest" }
        return target
    }
}

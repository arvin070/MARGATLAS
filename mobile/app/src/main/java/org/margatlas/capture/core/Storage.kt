package org.margatlas.capture.core

/** Storage thresholds. Video at 1080p30 H.264 is roughly 10–20 MB/s worst case on phones. */
object StoragePolicy {
    const val MIN_FREE_TO_START_BYTES = 2L * 1024 * 1024 * 1024 // 2 GiB
    const val STOP_BELOW_BYTES = 500L * 1024 * 1024 // 500 MiB
    const val ASSUMED_BYTES_PER_SECOND = 20L * 1024 * 1024

    fun canStart(freeBytes: Long) = freeBytes >= MIN_FREE_TO_START_BYTES
    fun mustStop(freeBytes: Long) = freeBytes < STOP_BELOW_BYTES
    fun estimatedMinutes(freeBytes: Long) = ((freeBytes - STOP_BELOW_BYTES).coerceAtLeast(0) / ASSUMED_BYTES_PER_SECOND / 60)
}

/** Camera anchor helpers (camera_timestamps CSV: frame_number,t_sensor_ns,exposure_ns,rolling_shutter_skew_ns). */
object Anchors {
    /** First sensor timestamp >= [tNs], streaming (bounded memory). Null if none. */
    fun firstAtOrAfter(file: java.io.File, tNs: Long): Long? {
        if (!file.isFile) return null
        file.bufferedReader().useLines { lines ->
            for (line in lines.drop(1)) {
                val t = line.split(',').getOrNull(1)?.toLongOrNull() ?: continue
                if (t >= tNs) return t
            }
        }
        return null
    }
}

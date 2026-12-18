package org.margatlas.capture.core

import java.io.BufferedWriter
import java.io.Closeable
import java.io.File
import java.io.FileOutputStream
import java.io.OutputStreamWriter

/** Stream CSV headers. Column order MUST equal the field order of the Python contract models. */
object CsvHeaders {
    val GNSS = listOf(
        "t_mono_ns", "utc_time_ms", "lat_deg", "lon_deg", "alt_wgs84_m", "h_acc_m", "v_acc_m",
        "speed_mps", "speed_acc_mps", "bearing_deg", "bearing_acc_deg", "provider", "is_mock",
    )
    val IMU = listOf("t_mono_ns", "sensor", "x", "y", "z", "accuracy")
    val EVENTS = listOf("t_mono_ns", "event", "detail")
    val CAMERA = listOf("frame_number", "t_sensor_ns", "exposure_ns", "rolling_shutter_skew_ns")
}

/**
 * Append-only CSV writer: UTF-8, ',' separator, '\n' line ends, empty cell = null, true/false.
 * Flushes every [flushEveryRows] rows so a crash loses at most a few rows; [close] fsyncs.
 */
class CsvWriter(private val file: File, private val header: List<String>, private val flushEveryRows: Int = 200) : Closeable {
    private val fos = FileOutputStream(file, false)
    private val out = BufferedWriter(OutputStreamWriter(fos, Charsets.UTF_8), 1 shl 16)
    private var pending = 0
    var rows: Long = 0
        private set
    private var closed = false

    init {
        out.write(header.joinToString(","))
        out.write("\n")
    }

    @Synchronized
    fun write(vararg cells: Any?) {
        check(!closed) { "writer closed: ${file.name}" }
        require(cells.size == header.size) { "${file.name}: expected ${header.size} cells, got ${cells.size}" }
        out.write(cells.joinToString(",") { format(it) })
        out.write("\n")
        rows++
        if (++pending >= flushEveryRows) flush()
    }

    @Synchronized
    fun flush() {
        if (closed) return
        out.flush()
        pending = 0
    }

    @Synchronized
    override fun close() {
        if (closed) return
        out.flush()
        fos.fd.sync()
        out.close()
        closed = true
    }

    companion object {
        fun format(v: Any?): String = when (v) {
            null -> ""
            is Boolean -> if (v) "true" else "false"
            is Double -> if (v.isFinite()) v.toString() else ""
            is Float -> if (v.isFinite()) v.toDouble().toString() else ""
            is String -> {
                require(!v.contains(',') && !v.contains('\n') && !v.contains('"')) { "cell contains reserved character" }
                v
            }
            else -> v.toString()
        }

        /** Make free text safe for a CSV cell (used for event details). */
        fun sanitize(s: String?, max: Int = 500): String? =
            s?.replace(Regex("[,\"\\r\\n]"), " ")?.trim()?.take(max)?.ifEmpty { null }
    }
}

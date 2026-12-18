package org.margatlas.capture.capture

import android.os.SystemClock
import org.margatlas.capture.core.CsvHeaders
import org.margatlas.capture.core.CsvWriter
import java.io.File

/**
 * events.csv. The timestamp is taken inside the lock, so rows are monotonic even when events come
 * from different threads. Event names must be in the contract enum (SessionEvent.event).
 */
class EventLog(file: File) {
    private val writer = CsvWriter(file, CsvHeaders.EVENTS, flushEveryRows = 1)

    @Synchronized
    fun log(event: String, detail: String? = null): Long {
        val t = SystemClock.elapsedRealtimeNanos()
        writer.write(t, event, CsvWriter.sanitize(detail))
        return t
    }

    fun close() = writer.close()
}

package org.margatlas.capture.core

import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json

/**
 * Metadata fixed at session start and kept in Room, so a session killed mid-recording can still be
 * finalised into a valid (partial) package after restart.
 */
@Serializable
data class SessionDraft(
    val surveyId: String,
    val dataStatus: String,
    val synthetic: SyntheticInfo?,
    val device: DeviceInfo,
    val mount: Mount,
    val calibrationId: String?,
    val operatorId: String?,
    val startedUtc: String,
    val notes: String?,
) {
    fun toJson(): String = Json.encodeToString(serializer(), this)

    companion object {
        fun fromJson(s: String): SessionDraft = Json.decodeFromString(serializer(), s)
    }
}

/** Pure manifest assembly shared by normal finalisation and crash recovery. */
object ManifestAssembler {
    fun assemble(
        draft: SessionDraft,
        dir: java.io.File,
        endedUtc: String,
        sessionState: String,
        measuredRatesHz: Map<String, Double?>,
        segments: List<VideoSegment>,
        extraNotes: List<String>,
        createdUtc: String,
    ): SurveyManifest {
        val notes = (listOfNotNull(draft.notes) + extraNotes).joinToString("; ").take(2000).ifEmpty { null }
        return SurveyManifest(
            surveyId = draft.surveyId,
            dataStatus = draft.dataStatus,
            synthetic = draft.synthetic,
            createdUtc = createdUtc,
            device = draft.device.copy(measuredRatesHz = measuredRatesHz),
            calibrationId = draft.calibrationId,
            mount = draft.mount,
            privacy = Privacy(containsUnredactedImagery = segments.isNotEmpty()),
            capture = Capture(startedUtc = draft.startedUtc, endedUtc = endedUtc, sessionState = sessionState, operatorId = draft.operatorId, notes = notes),
            videoSegments = segments,
            files = PackageFinalizer.fileEntries(dir, segments),
        )
    }

    /** If a crash left a torn (unterminated) last line, cut it so the remaining rows stay parseable. */
    fun trimTornLine(file: java.io.File): Int {
        if (!file.isFile || file.length() == 0L) return 0
        java.io.RandomAccessFile(file, "rw").use { raf ->
            var pos = raf.length() - 1
            raf.seek(pos)
            if (raf.read() == '\n'.code) return 0
            while (pos > 0) {
                raf.seek(pos - 1)
                if (raf.read() == '\n'.code) break
                pos--
            }
            val removed = (raf.length() - pos).toInt()
            raf.setLength(pos)
            return removed
        }
    }
}

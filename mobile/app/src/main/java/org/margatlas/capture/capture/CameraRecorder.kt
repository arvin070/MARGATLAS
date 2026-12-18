package org.margatlas.capture.capture

import android.annotation.SuppressLint
import android.content.Context
import android.hardware.camera2.CameraCaptureSession
import android.hardware.camera2.CameraCharacteristics
import android.hardware.camera2.CaptureRequest
import android.hardware.camera2.CaptureResult
import android.hardware.camera2.TotalCaptureResult
import android.media.MediaExtractor
import android.media.MediaFormat
import android.media.MediaMetadataRetriever
import android.util.Range
import androidx.camera.camera2.interop.Camera2CameraInfo
import androidx.camera.camera2.interop.Camera2Interop
import androidx.camera.camera2.interop.ExperimentalCamera2Interop
import androidx.camera.core.Camera
import androidx.camera.core.CameraSelector
import androidx.camera.core.CameraState
import androidx.camera.core.Preview
import androidx.camera.lifecycle.ProcessCameraProvider
import androidx.camera.video.FallbackStrategy
import androidx.camera.video.FileOutputOptions
import androidx.camera.video.Quality
import androidx.camera.video.QualitySelector
import androidx.camera.video.Recorder
import androidx.camera.video.Recording
import androidx.camera.video.VideoCapture
import androidx.camera.video.VideoRecordEvent
import androidx.core.content.ContextCompat
import androidx.lifecycle.LifecycleOwner
import kotlinx.coroutines.CompletableDeferred
import org.margatlas.capture.core.CsvWriter
import java.io.File
import java.util.concurrent.Executors

/** Facts about the encoded file, read back from the MP4 after finalisation (not assumed). */
data class VideoFileInfo(val codec: String, val widthPx: Int, val heightPx: Int, val rotationDeg: Int, val frameCount: Int?, val durationMs: Long?)

data class VideoResult(
    val file: File,
    val startEventNs: Long?,
    val finalizeEventNs: Long?,
    val errorCode: Int,
    val errorText: String?,
    val anchorsWritten: Long,
    val anchorsOutOfOrder: Long,
)

/**
 * Rear-camera video via CameraX (Preview + VideoCapture<Recorder>), target 1080p at 30 fps with fallback.
 * No audio is recorded (privacy; not needed).
 *
 * Timing: CameraX does not expose the sensor timestamp of each *encoded* frame. Through Camera2 interop we
 * record SENSOR_TIMESTAMP for every capture result of the session (the repeating request feeds preview and
 * encoder), giving camera-clock anchors; plus the VideoRecordEvent.Start/Finalize callback times. The mapping
 * of container PTS to the sensor clock is therefore an estimate with stated uncertainty (see docs/MOBILE.md).
 */
@OptIn(ExperimentalCamera2Interop::class)
class CameraRecorder(private val context: Context, private val onError: (String) -> Unit) {
    // Recreated on bind: the controller outlives activities, and shutdown() terminates the executor.
    private var cbExecutor = Executors.newSingleThreadExecutor()
    private var camera: Camera? = null
    private var recorder: Recorder? = null
    private var recording: Recording? = null
    @Volatile private var anchorWriter: CsvWriter? = null
    @Volatile private var lastAnchorNs = -1L
    @Volatile private var anchorsWritten = 0L
    @Volatile private var anchorsOutOfOrder = 0L
    var timestampSource: String = "unknown"
        private set
    var bound = false
        private set

    private val captureCallback = object : CameraCaptureSession.CaptureCallback() {
        override fun onCaptureCompleted(session: CameraCaptureSession, request: CaptureRequest, result: TotalCaptureResult) {
            val w = anchorWriter ?: return
            val ts = result.get(CaptureResult.SENSOR_TIMESTAMP) ?: return
            if (ts <= lastAnchorNs) {
                anchorsOutOfOrder++
                return
            }
            lastAnchorNs = ts
            anchorsWritten++
            w.write(result.frameNumber, ts, result.get(CaptureResult.SENSOR_EXPOSURE_TIME), result.get(CaptureResult.SENSOR_ROLLING_SHUTTER_SKEW))
        }
    }

    /** [previewSurface] may be null (video only, e.g. instrumented tests). */
    fun bind(owner: LifecycleOwner, previewSurface: Preview.SurfaceProvider?, targetRotation: Int, onBound: (Boolean) -> Unit) {
        if (cbExecutor.isShutdown) cbExecutor = Executors.newSingleThreadExecutor()
        val future = ProcessCameraProvider.getInstance(context)
        future.addListener({
            try {
                val provider = future.get()
                val rec = Recorder.Builder()
                    .setQualitySelector(QualitySelector.from(Quality.FHD, FallbackStrategy.lowerQualityOrHigherThan(Quality.FHD)))
                    .build()
                val vcBuilder = VideoCapture.Builder(rec).setTargetFrameRate(Range(30, 30)).setTargetRotation(targetRotation)
                Camera2Interop.Extender(vcBuilder).setSessionCaptureCallback(captureCallback)
                val videoCapture = vcBuilder.build()
                provider.unbindAll()
                val cam = if (previewSurface != null) {
                    val preview = Preview.Builder().setTargetRotation(targetRotation).build().also { it.surfaceProvider = previewSurface }
                    provider.bindToLifecycle(owner, CameraSelector.DEFAULT_BACK_CAMERA, preview, videoCapture)
                } else {
                    provider.bindToLifecycle(owner, CameraSelector.DEFAULT_BACK_CAMERA, videoCapture)
                }
                camera = cam
                recorder = rec
                val src = Camera2CameraInfo.from(cam.cameraInfo).getCameraCharacteristic(CameraCharacteristics.SENSOR_INFO_TIMESTAMP_SOURCE)
                timestampSource = if (src == CameraCharacteristics.SENSOR_INFO_TIMESTAMP_SOURCE_REALTIME) "realtime" else "unknown"
                cam.cameraInfo.cameraState.observe(owner) { st ->
                    st.error?.let { err ->
                        if (err.type == CameraState.ErrorType.CRITICAL) onError("camera error code ${err.code}")
                    }
                }
                bound = true
                onBound(true)
            } catch (e: Exception) {
                bound = false
                onError("camera bind failed: ${e.javaClass.simpleName}")
                onBound(false)
            }
        }, ContextCompat.getMainExecutor(context))
    }

    fun unbind() {
        try {
            ProcessCameraProvider.getInstance(context).get().unbindAll()
        } catch (_: Exception) {
        }
        bound = false
    }

    /** Start recording to [file]; [anchors] receives camera timing anchors until [stop]. */
    @SuppressLint("MissingPermission")
    fun start(file: File, anchors: CsvWriter, onStartEvent: (Long) -> Unit, done: CompletableDeferred<VideoResult>) {
        val rec = recorder ?: error("camera not bound")
        lastAnchorNs = -1L
        anchorsWritten = 0
        anchorsOutOfOrder = 0
        anchorWriter = anchors
        var startNs: Long? = null
        recording = rec.prepareRecording(context, FileOutputOptions.Builder(file).build())
            .start(cbExecutor) { ev ->
                when (ev) {
                    is VideoRecordEvent.Start -> {
                        startNs = android.os.SystemClock.elapsedRealtimeNanos()
                        onStartEvent(startNs!!)
                    }
                    is VideoRecordEvent.Finalize -> {
                        anchorWriter = null
                        done.complete(
                            VideoResult(
                                file, startNs, android.os.SystemClock.elapsedRealtimeNanos(), ev.error,
                                ev.cause?.javaClass?.simpleName, anchorsWritten, anchorsOutOfOrder,
                            ),
                        )
                    }
                    else -> Unit
                }
            }
    }

    fun stop() {
        recording?.stop()
        recording = null
    }

    fun shutdown() {
        unbind()
        cbExecutor.shutdown()
    }

    companion object {
        /** Read codec, size, rotation and frame count from the finished MP4. Returns null if unreadable. */
        fun probe(file: File): VideoFileInfo? {
            if (!file.isFile || file.length() == 0L) return null
            val mmr = MediaMetadataRetriever()
            return try {
                mmr.setDataSource(file.absolutePath)
                val w = mmr.extractMetadata(MediaMetadataRetriever.METADATA_KEY_VIDEO_WIDTH)?.toIntOrNull() ?: return null
                val h = mmr.extractMetadata(MediaMetadataRetriever.METADATA_KEY_VIDEO_HEIGHT)?.toIntOrNull() ?: return null
                val rot = mmr.extractMetadata(MediaMetadataRetriever.METADATA_KEY_VIDEO_ROTATION)?.toIntOrNull() ?: 0
                val frames = mmr.extractMetadata(MediaMetadataRetriever.METADATA_KEY_VIDEO_FRAME_COUNT)?.toIntOrNull()
                val dur = mmr.extractMetadata(MediaMetadataRetriever.METADATA_KEY_DURATION)?.toLongOrNull()
                VideoFileInfo(codecOf(file), w, h, rot, frames, dur)
            } catch (_: Exception) {
                null
            } finally {
                mmr.release()
            }
        }

        private fun codecOf(file: File): String {
            val ex = MediaExtractor()
            return try {
                ex.setDataSource(file.absolutePath)
                (0 until ex.trackCount).map { ex.getTrackFormat(it).getString(MediaFormat.KEY_MIME) ?: "" }
                    .firstOrNull { it.startsWith("video/") }
                    ?.let { mimeToCodec(it) } ?: "unknown"
            } catch (_: Exception) {
                "unknown"
            } finally {
                ex.release()
            }
        }

        fun mimeToCodec(mime: String) = when (mime) {
            "video/avc" -> "h264"
            "video/hevc" -> "hevc"
            "video/x-vnd.on2.vp9" -> "vp9"
            "video/av01" -> "av1"
            else -> mime.removePrefix("video/")
        }
    }
}

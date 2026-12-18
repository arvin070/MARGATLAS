package org.margatlas.capture.session

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import android.net.Uri
import android.os.BatteryManager
import android.os.Build
import android.os.PowerManager
import android.os.StatFs
import androidx.camera.core.Preview
import androidx.core.content.ContextCompat
import androidx.lifecycle.LifecycleOwner
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import org.margatlas.capture.BuildConfig
import org.margatlas.capture.capture.CameraRecorder
import org.margatlas.capture.capture.EventLog
import org.margatlas.capture.capture.GnssRecorder
import org.margatlas.capture.capture.ImuRecorder
import org.margatlas.capture.core.CsvHeaders
import org.margatlas.capture.core.CsvWriter
import org.margatlas.capture.core.DeviceInfo
import org.margatlas.capture.core.Hashing
import org.margatlas.capture.core.Ids
import org.margatlas.capture.core.ManifestAssembler
import org.margatlas.capture.core.Mount
import org.margatlas.capture.core.MountGeometry
import org.margatlas.capture.core.PackageFinalizer
import org.margatlas.capture.core.PtsMapping
import org.margatlas.capture.core.SessionDraft
import org.margatlas.capture.core.StationarityDetector
import org.margatlas.capture.core.StoragePolicy
import org.margatlas.capture.core.SyntheticInfo
import org.margatlas.capture.core.VideoSegment
import org.margatlas.capture.data.SessionDao
import org.margatlas.capture.data.SessionEntity
import org.margatlas.capture.data.SessionStatus
import java.io.File
import java.time.Instant
import java.util.zip.ZipEntry
import java.util.zip.ZipOutputStream

/** Operator-entered mount details (entered while stationary, before recording). */
data class MountInput(
    val vehicleClass: String = "two_wheeler",
    val mountType: String = "handlebar_clamp",
    val heightM: Double? = null, // null = unknown
    val heightMeasured: Boolean = true,
    val calibrationId: String? = null,
    val operatorId: String? = null,
    val securedHandsFreeConfirmed: Boolean = false,
)

enum class Check { PASS, WARN, FAIL, PENDING }

data class PreflightItem(val key: String, val label: String, val check: Check, val detail: String = "")

data class Preflight(val items: List<PreflightItem>) {
    val canStart get() = items.none { it.check == Check.FAIL || it.check == Check.PENDING }
}

enum class Phase { IDLE, RECORDING, FINALIZING }

data class CaptureState(
    val phase: Phase = Phase.IDLE,
    val surveyId: String? = null,
    val recordingStartedNs: Long? = null,
    val message: String? = null,
    val moving: Boolean? = null,
    val gnssOk: Boolean = false,
    val stopChallengeUntilNs: Long? = null,
)

/**
 * Orchestrates one survey session: preflight → start (stationary) → record → stop → finalise package.
 * Recording only runs while the activity is in the foreground; any interruption finalises a partial
 * package (no silent background capture, no rider interaction needed).
 */
class SessionController(private val context: Context, private val dao: SessionDao, private val surveysRoot: File) {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    private val mutex = Mutex()
    val stationarity = StationarityDetector()
    private var gnss: GnssRecorder? = null
    private var imu: ImuRecorder? = null
    val camera = CameraRecorder(context) { err -> onCameraError(err) }
    private val _state = MutableStateFlow(CaptureState())
    val state: StateFlow<CaptureState> = _state
    private var active: Active? = null
    private var monitorJob: Job? = null
    private val power = context.getSystemService(Context.POWER_SERVICE) as PowerManager
    private var thermalListener: PowerManager.OnThermalStatusChangedListener? = null

    private class Active(
        val draft: SessionDraft,
        val dir: File,
        val events: EventLog,
        val gnssW: CsvWriter,
        val imuW: CsvWriter,
        val camW: CsvWriter,
        val video: File,
        val videoDone: CompletableDeferred<org.margatlas.capture.capture.VideoResult>,
        val segmentId: String,
        val startNs: Long,
        @Volatile var videoStartEventNs: Long? = null,
        @Volatile var stopReasonState: String? = null,
        @Volatile var stopDetail: String? = null,
    )

    // ------------------------------------------------------------------ sensors (preflight monitoring)

    fun hasPermissions() = listOf(Manifest.permission.CAMERA, Manifest.permission.ACCESS_FINE_LOCATION)
        .all { ContextCompat.checkSelfPermission(context, it) == PackageManager.PERMISSION_GRANTED }

    fun startSensors() {
        if (!hasPermissions()) return
        if (gnss == null) gnss = GnssRecorder(context) { ev, d -> active?.events?.log(ev, d) }.also { it.start() }
        if (imu == null) imu = ImuRecorder(context, stationarity).also { it.start() }
    }

    fun bindCamera(owner: LifecycleOwner, surface: Preview.SurfaceProvider?, rotation: Int, onBound: (Boolean) -> Unit) =
        camera.bind(owner, surface, rotation, onBound)

    fun preflight(mount: MountInput, displayRotationDeg: Int): Preflight {
        val items = mutableListOf<PreflightItem>()
        fun add(k: String, l: String, c: Check, d: String = "") = items.add(PreflightItem(k, l, c, d))
        val perms = hasPermissions()
        add("perm", "Camera + precise location permission", if (perms) Check.PASS else Check.FAIL, if (perms) "" else "grant in the dialog or app settings")
        val g = gnss?.status()
        add("gnss_on", "GPS enabled", if (g?.providerEnabled == true) Check.PASS else Check.FAIL)
        add("camera", "Rear camera ready", if (camera.bound) Check.PASS else Check.PENDING)
        val im = imu
        add("accel", "Accelerometer", if (im?.accel != null) Check.PASS else Check.FAIL, if (im?.accel == null) "absent: cannot verify stationary start" else "")
        add("gyro", "Gyroscope", if (im?.gyro != null) Check.PASS else Check.WARN, if (im?.gyro == null) "absent: motion analysis will be unavailable" else "")
        when {
            g == null || !g.hasFix -> add("fix", "GNSS fix", Check.PENDING, "waiting for fix (open sky helps)")
            (g.hAccM ?: 999.0) > 20.0 -> add("fix", "GNSS fix", Check.PENDING, "accuracy %.0f m > 20 m".format(g.hAccM ?: 0.0))
            else -> add("fix", "GNSS fix", Check.PASS, "±%.0f m".format(g.hAccM))
        }
        if (g?.isMock == true) add("mock", "Mock location", Check.WARN, "mock/simulated GNSS: package will not be field data")
        val still = stationarity.isStationary()
        val gnssMoving = (g?.speedMps ?: 0.0) > STATIONARY_SPEED_MPS
        add(
            "still", "Vehicle stationary",
            when { still == null -> Check.PENDING; !still || gnssMoving -> Check.FAIL; else -> Check.PASS },
            if (gnssMoving) "GNSS speed %.1f m/s".format(g?.speedMps) else if (still == false) "phone is moving or vibrating" else "",
        )
        val free = freeBytes()
        add("storage", "Free storage", if (StoragePolicy.canStart(free)) Check.PASS else Check.FAIL,
            "%.1f GiB (~%d min)".format(free / 1073741824.0, StoragePolicy.estimatedMinutes(free)))
        val battery = batteryPct()
        add("battery", "Battery", if (battery == null || battery >= 20) Check.PASS else Check.WARN, battery?.let { "$it%" } ?: "")
        val thermal = thermalStatus()
        add("thermal", "Device temperature", if (thermal >= PowerManager.THERMAL_STATUS_SEVERE) Check.FAIL else if (thermal >= PowerManager.THERMAL_STATUS_MODERATE) Check.WARN else Check.PASS)
        add("mount", "Phone secured in mount, hands-free", if (mount.securedHandsFreeConfirmed) Check.PASS else Check.FAIL, "confirm in the form")
        val h = mount.heightM
        add("height", "Mount height", when { h == null -> Check.WARN; h < 0.3 || h > 3.5 -> Check.FAIL; else -> Check.PASS },
            if (h == null) "unknown: width measurement will be unavailable" else "%.2f m".format(h))
        val cal = mount.calibrationId
        if (cal != null) add("cal", "Calibration ID", if (Ids.pattern("cal").matches(cal)) Check.WARN else Check.FAIL,
            "calibration.json transfer arrives with the calibration module; ID recorded only")
        val a = imu?.lastAccel
        val ang = a?.let { MountGeometry.fromGravity(it[0].toDouble(), it[1].toDouble(), it[2].toDouble(), displayRotationDeg) }
        add("tilt", "Camera tilt", if (ang == null) Check.WARN else Check.PASS,
            ang?.let { "pitch %.1f°, roll %.1f°".format(it.pitchDeg, it.rollDeg) } ?: "unknown")
        return Preflight(items)
    }

    // ------------------------------------------------------------------ start / stop

    suspend fun start(mount: MountInput, displayRotationDeg: Int, pf: Preflight): Result<String> = mutex.withLock {
        if (active != null) return Result.failure(IllegalStateException("already recording"))
        if (!pf.canStart) return Result.failure(IllegalStateException("preflight not passed"))
        val surveyId = Ids.ulid("svy")
        val dir = File(surveysRoot, surveyId).apply { mkdirs() }
        File(dir, "video").mkdirs()
        val emulator = isEmulator()
        val a = imu?.lastAccel
        val ang = if (stationarity.isStationary() == true && a != null)
            MountGeometry.fromGravity(a[0].toDouble(), a[1].toDouble(), a[2].toDouble(), displayRotationDeg) else null
        val angOk = ang != null && MountGeometry.withinContract(ang.pitchDeg) && MountGeometry.withinContract(ang.rollDeg)
        val draft = SessionDraft(
            surveyId = surveyId,
            dataStatus = if (emulator) "synthetic" else "recorded",
            synthetic = if (emulator) SyntheticInfo("android_emulator_simulated_sensors", BuildConfig.VERSION_NAME, 0) else null,
            device = DeviceInfo(
                manufacturer = Build.MANUFACTURER, model = Build.MODEL, androidSdkInt = Build.VERSION.SDK_INT,
                captureAppVersion = "org.margatlas.capture/${BuildConfig.VERSION_NAME}", cameraTimestampSource = camera.timestampSource,
            ),
            mount = Mount(
                vehicleClass = mount.vehicleClass, mountType = mount.mountType, securedHandsFree = mount.securedHandsFreeConfirmed,
                cameraHeightM = mount.heightM,
                cameraHeightMethod = if (mount.heightM == null) "unknown" else if (mount.heightMeasured) "measured_tape" else "estimated",
                deviceOrientation = if (displayRotationDeg == 90 || displayRotationDeg == 270) "landscape" else "portrait",
                cameraPitchDeg = if (angOk) round2(ang!!.pitchDeg) else null,
                cameraRollDeg = if (angOk) round2(ang!!.rollDeg) else null,
                orientationMethod = if (angOk) "imu_gravity_at_rest" else "unknown",
            ),
            // calibration.json is not produced by the phone yet; the ID is kept in notes so the manifest stays valid.
            calibrationId = null,
            operatorId = mount.operatorId?.take(64),
            startedUtc = Instant.now().toString(),
            notes = listOfNotNull(
                if (emulator) "EMULATOR session: simulated sensors/camera, not field data" else null,
                mount.calibrationId?.let { "calibration_id_entered=$it" },
            ).joinToString("; ").ifEmpty { null },
        )
        dao.insert(SessionEntity(surveyId, dir.absolutePath, SessionStatus.RECORDING, null, draft.startedUtc, draftJson = draft.toJson()))
        val events = EventLog(File(dir, "events.csv"))
        events.log("preflight_passed", pf.items.joinToString(" ") { "${it.key}=${it.check}" })
        imu?.gyro ?: events.log("sensor_unavailable", "gyroscope")
        val gnssW = CsvWriter(File(dir, "gnss.csv"), CsvHeaders.GNSS, flushEveryRows = 5)
        val imuW = CsvWriter(File(dir, "imu.csv"), CsvHeaders.IMU)
        val camW = CsvWriter(File(dir, "video/seg_000_camera_ts.csv"), CsvHeaders.CAMERA, flushEveryRows = 60)
        val startNs = events.log("recording_start")
        gnss?.attach(gnssW)
        imu?.attach(imuW)
        val act = Active(draft, dir, events, gnssW, imuW, camW, File(dir, "video/seg_000.mp4"), CompletableDeferred(), Ids.ulid("vseg"), startNs)
        active = act
        try {
            camera.start(act.video, camW, { t -> act.videoStartEventNs = t; act.events.log("video_segment_start", "videorecordevent_start_callback") }, act.videoDone)
        } catch (e: Exception) {
            act.events.log("camera_error", "start failed ${e.javaClass.simpleName}")
        }
        registerThermal()
        _state.value = CaptureState(Phase.RECORDING, surveyId, startNs, "Recording")
        monitorJob = scope.launch { monitor() }
        Result.success(surveyId)
    }

    /**
     * Operator stop. If motion is detected the first press only shows a challenge ("pull over first");
     * a second press within 10 s stops anyway and the override is recorded in the event detail.
     */
    fun requestStop(): Boolean {
        val st = _state.value
        if (st.phase != Phase.RECORDING) return false
        val now = android.os.SystemClock.elapsedRealtimeNanos()
        val moving = isMovingNow()
        if (moving && (st.stopChallengeUntilNs == null || now > st.stopChallengeUntilNs)) {
            _state.value = st.copy(stopChallengeUntilNs = now + 10_000_000_000L, message = "Vehicle appears to be moving. Pull over and stop, then press STOP again.")
            return false
        }
        scope.launch { stop("complete", if (moving) "stop_override_motion_detected" else "operator_stop_stationary") }
        return true
    }

    /** Called by the activity when it leaves the foreground while recording. */
    fun interrupt(reason: String) {
        if (active == null) return
        scope.launch { stop("partial_interrupted", reason) }
    }

    private fun onCameraError(msg: String) {
        val a = active ?: return
        a.events.log("camera_error", msg)
        scope.launch { stop("partial_error", msg) }
    }

    suspend fun stop(sessionState: String, detail: String?) = mutex.withLock {
        val a = active ?: return@withLock
        active = null
        monitorJob?.cancel()
        unregisterThermal()
        _state.value = _state.value.copy(phase = Phase.FINALIZING, message = "Finalising package…")
        camera.stop()
        val vr = withTimeoutOrNull(15_000) { a.videoDone.await() }
        gnss?.detach()
        imu?.detach()
        if (vr?.startEventNs != null) a.events.log("video_segment_end", "finalize_error=${vr.errorCode}")
        val stopNs = a.events.log("recording_stop", detail)
        val rates = mapOf(
            "gnss" to gnss?.rate?.rateHz(), "accelerometer" to imu?.accelRate?.rateHz(), "gyroscope" to imu?.gyroRate?.rateHz(),
        ).mapValues { (_, v) -> v?.let { Math.round(it * 100) / 100.0 } }
        val mocks = gnss?.mockFixes ?: 0
        listOf(a.gnssW, a.imuW, a.camW).forEach { it.close() }
        a.events.close()
        withContext(Dispatchers.IO) {
            finalizePackage(a.draft, a.dir, sessionState, rates, a.segmentId, a.startNs, stopNs, vr, a.camW.rows, mocks)
        }
        _state.value = CaptureState(Phase.IDLE, message = "Saved ${a.draft.surveyId} ($sessionState)")
    }

    private suspend fun finalizePackage(
        draft: SessionDraft, dir: File, sessionState: String, rates: Map<String, Double?>, segmentId: String,
        startNs: Long, stopNs: Long, vr: org.margatlas.capture.capture.VideoResult?, anchorRows: Long, mockFixes: Long,
    ) {
        val notes = mutableListOf<String>()
        val segments = mutableListOf<VideoSegment>()
        val video = File(dir, "video/seg_000.mp4")
        val anchors = File(dir, "video/seg_000_camera_ts.csv")
        val info = if (vr != null) CameraRecorder.probe(video) else null
        val finalizeOk = vr != null && (vr.errorCode == 0 /* ERROR_NONE */)
        if (info != null && vr?.startEventNs != null) {
            val firstAnchor = if (anchorRows > 0) org.margatlas.capture.core.Anchors.firstAtOrAfter(anchors, vr.startEventNs) else null
            segments += VideoSegment(
                segmentId = segmentId, videoPath = "video/seg_000.mp4",
                cameraTimestampsPath = if (anchorRows > 0) "video/seg_000_camera_ts.csv" else null,
                codec = info.codec, widthPx = info.widthPx, heightPx = info.heightPx, nominalFps = 30.0,
                rotationDeg = info.rotationDeg.takeIf { it in listOf(0, 90, 180, 270) } ?: 0,
                tMonoStartNs = vr.startEventNs, tMonoEndNs = maxOf(vr.finalizeEventNs ?: stopNs, vr.startEventNs + 1),
                ptsMapping = firstAnchor?.let {
                    PtsMapping(
                        method = "anchor_offset_estimate", tMonoAtPts0Ns = it, uncertaintyNs = PTS_UNCERTAINTY_NS,
                        notes = "PTS0 ~ first camera SENSOR_TIMESTAMP at/after VideoRecordEvent.Start " +
                            "(start callback at ${vr.startEventNs} ns, first anchor +${(it - vr.startEventNs) / 1_000_000} ms); " +
                            "encoder-kept frames not verified per frame; uncertainty is a conservative bound, refine in ingest",
                    )
                } ?: PtsMapping(
                    method = "recording_event_only", tMonoAtPts0Ns = vr.startEventNs, uncertaintyNs = PTS_UNCERTAINTY_NS,
                    notes = "no camera anchors: PTS0 ~ VideoRecordEvent.Start callback time (latency unmeasured)",
                ),
            )
            if (!finalizeOk) notes += "video finalize reported error ${vr.errorCode} (${vr.errorText}); file readable"
            if (vr.anchorsOutOfOrder > 0) notes += "${vr.anchorsOutOfOrder} camera anchors dropped (non-increasing)"
            info.frameCount?.let { notes += "mp4_frame_count=$it" }
        } else {
            if (video.isFile) {
                video.renameTo(File(dir, "video/seg_000.mp4.partial"))
                notes += "video unreadable or not started; kept as video/seg_000.mp4.partial (undeclared)"
            } else notes += "no video recorded"
        }
        if (segments.none { it.cameraTimestampsPath != null } && anchors.isFile) {
            anchors.renameTo(File(dir, "video/seg_000_camera_ts.csv.unused"))
        }
        if (mockFixes > 0) notes += "$mockFixes mock GNSS fixes"
        val manifest = ManifestAssembler.assemble(draft, dir, Instant.now().toString(), sessionState, rates, segments, notes, Instant.now().toString())
        val mf = PackageFinalizer.writeManifest(dir, manifest)
        val size = dir.walkTopDown().filter { it.isFile }.sumOf { it.length() }
        dao.get(draft.surveyId)?.let {
            dao.update(it.copy(status = SessionStatus.FINALIZED, sessionState = sessionState, endedUtc = manifest.capture.endedUtc,
                durationS = (stopNs - startNs) / 1e9, sizeBytes = size, manifestSha256 = Hashing.sha256(mf), note = notes.joinToString("; ").ifEmpty { null }))
        }
    }

    /** After a process death, finalise sessions left RECORDING/FINALIZING as partial_error packages. */
    suspend fun recoverUnfinished(): Int = withContext(Dispatchers.IO) {
        var n = 0
        for (s in dao.unfinished()) {
            val dir = File(s.dirPath)
            try {
                val draft = SessionDraft.fromJson(s.draftJson)
                val notes = mutableListOf("recovered after app termination")
                for (name in listOf("events.csv", "gnss.csv", "imu.csv")) {
                    val f = File(dir, name)
                    if (!f.isFile) java.io.FileWriter(f).use { w -> w.write(headerFor(name).joinToString(",") + "\n") }
                    val cut = ManifestAssembler.trimTornLine(f)
                    if (cut > 0) notes += "removed torn final line of $name ($cut bytes)"
                }
                File(dir, "video/seg_000.mp4").takeIf { it.isFile }?.renameTo(File(dir, "video/seg_000.mp4.partial"))
                File(dir, "video/seg_000_camera_ts.csv").takeIf { it.isFile }?.renameTo(File(dir, "video/seg_000_camera_ts.csv.unused"))
                val ended = Instant.ofEpochMilli(maxOf(File(dir, "events.csv").lastModified(), Instant.parse(draft.startedUtc).toEpochMilli() + 1000)).toString()
                val m = ManifestAssembler.assemble(draft, dir, ended, "partial_error", emptyMap(), emptyList(), notes, Instant.now().toString())
                val mf = PackageFinalizer.writeManifest(dir, m)
                dao.update(s.copy(status = SessionStatus.FINALIZED, sessionState = "partial_error", endedUtc = ended, manifestSha256 = Hashing.sha256(mf), note = notes.joinToString("; ")))
                n++
            } catch (e: Exception) {
                dao.update(s.copy(status = SessionStatus.FAILED, note = "recovery failed: ${e.javaClass.simpleName}: ${e.message}"))
            }
        }
        n
    }

    private fun headerFor(name: String) = when (name) {
        "events.csv" -> CsvHeaders.EVENTS
        "gnss.csv" -> CsvHeaders.GNSS
        else -> CsvHeaders.IMU
    }

    // ------------------------------------------------------------------ export (offline)

    /** Zip the package directory into a user-chosen document (Storage Access Framework). */
    suspend fun export(surveyId: String, dest: Uri): Result<Long> = withContext(Dispatchers.IO) {
        runCatching {
            val s = dao.get(surveyId) ?: error("unknown session")
            check(s.status == SessionStatus.FINALIZED) { "session not finalised" }
            val dir = File(s.dirPath)
            var bytes = 0L
            context.contentResolver.openOutputStream(dest)?.use { os ->
                ZipOutputStream(os.buffered()).use { zip ->
                    zip.setLevel(1)
                    dir.walkTopDown().filter { it.isFile }.sortedBy { it.path }.forEach { f ->
                        zip.putNextEntry(ZipEntry("$surveyId/" + f.relativeTo(dir).invariantSeparatorsPath).apply { time = f.lastModified() })
                        f.inputStream().use { it.copyTo(zip, 1 shl 16) }
                        zip.closeEntry()
                        bytes += f.length()
                    }
                }
            } ?: error("cannot open destination")
            dao.update(s.copy(lastExportUri = dest.toString()))
            bytes
        }
    }

    // ------------------------------------------------------------------ monitoring

    private suspend fun monitor() {
        while (scope.isActive) {
            delay(1000)
            val a = active ?: return
            val free = freeBytes()
            if (StoragePolicy.mustStop(free)) {
                a.events.log("storage_low", "free_bytes=$free")
                // separate coroutine: stop() cancels this monitor job
                scope.launch { stop("partial_low_storage", "auto_stop_storage_low") }
                return
            }
            val g = gnss?.status()
            _state.value = _state.value.copy(moving = isMovingNow(), gnssOk = g?.hasFix == true)
        }
    }

    private fun isMovingNow(): Boolean {
        val s = gnss?.status()?.speedMps
        return (s != null && s > STATIONARY_SPEED_MPS) || stationarity.isStationary() == false
    }

    private fun registerThermal() {
        if (Build.VERSION.SDK_INT < 29) return
        val l = PowerManager.OnThermalStatusChangedListener { status ->
            val a = active ?: return@OnThermalStatusChangedListener
            if (status >= PowerManager.THERMAL_STATUS_MODERATE) a.events.log("thermal_warning", "thermal_status=$status")
            if (status >= PowerManager.THERMAL_STATUS_SEVERE) scope.launch { stop("partial_error", "auto_stop_thermal_status_$status") }
        }
        thermalListener = l
        power.addThermalStatusListener(ContextCompat.getMainExecutor(context), l)
    }

    private fun unregisterThermal() {
        if (Build.VERSION.SDK_INT >= 29) thermalListener?.let { power.removeThermalStatusListener(it) }
        thermalListener = null
    }

    private fun thermalStatus() = if (Build.VERSION.SDK_INT >= 29) power.currentThermalStatus else 0

    private fun freeBytes() = StatFs(surveysRoot.absolutePath).availableBytes

    private fun batteryPct(): Int? = (context.getSystemService(Context.BATTERY_SERVICE) as? BatteryManager)
        ?.getIntProperty(BatteryManager.BATTERY_PROPERTY_CAPACITY)?.takeIf { it in 0..100 }

    fun shutdown() {
        gnss?.stop(); imu?.stop(); camera.shutdown()
        gnss = null; imu = null
    }

    companion object {
        const val STATIONARY_SPEED_MPS = 0.5
        /** Conservative bound on PTS0 vs Start-callback offset until measured per device (docs/MOBILE.md). */
        const val PTS_UNCERTAINTY_NS = 250_000_000L

        private fun round2(v: Double) = Math.round(v * 100) / 100.0

        fun isEmulator(): Boolean = Build.FINGERPRINT.startsWith("generic") || Build.FINGERPRINT.contains("emulator") ||
            Build.FINGERPRINT.contains("sdk_gphone") || Build.HARDWARE in setOf("goldfish", "ranchu") ||
            Build.PRODUCT.contains("sdk") || Build.MODEL.contains("Emulator")
    }
}

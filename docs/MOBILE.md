# M02 — Android capture app (`mobile/`)

Kotlin app `org.margatlas.capture` that records a survey package matching the M01 contracts
(`docs/CONTRACTS.md`). Offline by construction: the manifest declares **no INTERNET permission** and no
RECORD_AUDIO; cloud backup and device transfer are excluded (`res/xml/data_extraction_rules.xml`).

## Toolchain (pinned in `mobile/gradle/libs.versions.toml`)

Gradle 9.7.1 (wrapper) · AGP 9.5.3 (built-in Kotlin) · Kotlin 2.4.21 · KSP 2.3.16 · compileSdk 37,
targetSdk 36, minSdk 26 · CameraX 1.7.0 · Room 2.8.5 · Compose BOM 2026.09.00 (Compose 1.12.1; the
2026.12.00 BOM needs compileSdk 37.1, which is not installed) · kotlinx-serialization 1.13.0 ·
coroutines 1.11.0. Built with the Android Studio JBR (JDK 25), bytecode target 17.

## Structure

| File | Role |
|---|---|
| `core/` (pure Kotlin, JVM-tested) | `Ids` (ULID, same layout as Python), `CsvWriter` + headers (column order = contract field order), `Hashing`, `Manifest` (kotlinx-serialization mirror of `SurveyManifest`), `PackageFinalizer` (hash + atomic manifest write), `Draft`/`ManifestAssembler` (crash recovery, torn-line trim), `Motion` (stationarity, rate meter, mount pitch/roll from gravity), `Storage` (thresholds, camera anchors) |
| `capture/GnssRecorder` | `LocationManager.GPS_PROVIDER`, every fix written raw (no filtering), `is_mock`, lost/restored events after 5 s without a fix |
| `capture/ImuRecorder` | accelerometer (m/s²) + gyroscope (rad/s), requested at 100 Hz (10 000 µs), written raw; actual rate measured |
| `capture/CameraRecorder` | CameraX Preview + `VideoCapture<Recorder>`, FHD with fallback, 30 fps target, no audio; Camera2 interop session capture callback writes `SENSOR_TIMESTAMP` anchors; reads codec/size/rotation/frame count back from the MP4 |
| `capture/EventLog` | events.csv with timestamps taken under a lock (monotonic across threads) |
| `session/SessionController` | preflight → start → monitor (storage, thermal, GNSS, motion) → stop → finalise; crash recovery; ZIP export |
| `data/SessionDb` | Room index of sessions (cache; the package on disk is the record) incl. draft metadata for recovery |
| `ui/` | Compose: sessions list (export), preflight (camera preview + checklist + mount form), minimal recording screen |

## Safety behaviour

* Set-up happens while stopped: preflight requires permissions, GPS on, rear camera bound, accelerometer,
  a GNSS fix ≤ 20 m, **stationary** (IMU 2 s window: accel-magnitude σ ≤ 0.35 m/s², mean gyro ≤ 0.08 rad/s,
  and GNSS speed ≤ 0.5 m/s), ≥ 2 GiB free, thermal below SEVERE, and the operator ticking
  "phone secured in mount; I will not handle it while moving". START is disabled until all pass.
* While recording the screen is minimal (REC timer, GNSS status, one STOP button). Nothing needs to be
  touched while moving. STOP while motion is detected only shows "pull over first"; a second press within
  10 s stops anyway and is recorded as `stop_override_motion_detected` on `recording_stop`.
* Automatic stops need no interaction: storage < 500 MiB → `partial_low_storage`; thermal SEVERE →
  `partial_error`; camera critical error → `partial_error`; leaving the app / screen off / incoming call
  (activity `onStop`) → `partial_interrupted`. Recording is foreground-only by design (no hidden capture).
* Orientation is locked to landscape; the screen is kept on while the app is open.

## Package written on the phone

`Android/data/org.margatlas.capture/files/surveys/<survey_id>/` with `manifest.json`, `events.csv`,
`gnss.csv`, `imu.csv`, `video/seg_000.mp4`, `video/seg_000_camera_ts.csv`. Export: sessions list →
"Export .zip" (Storage Access Framework, offline) or `adb pull` of that directory.

* `data_status` is `recorded` on a real device, and **`synthetic`** (generator
  `android_emulator_simulated_sensors`) on an emulator, so emulator GPS/camera can never pass as field data.
  Mock fixes (`Location.isMock`) are recorded per row; the validator rejects mock fixes in `recorded` packages.
* Mount pitch/roll come from gravity at rest (`imu_gravity_at_rest`), only if stationary and within ±45°.
* `calibration.json` is not written yet (calibration is M05): an entered calibration ID is kept in notes.
* A video whose recording was not finalised is renamed `seg_000.mp4.partial` and not declared (raw bytes
  kept; validator reports it as undeclared). Crash recovery trims only a torn (unterminated) final CSV line
  and records the number of bytes removed in `capture.notes`.

## Video ↔ sensor timing (what is and is not known)

CameraX `Recorder` does **not** expose the sensor timestamp of each encoded frame. The app therefore records:

1. `video_segment_start`: `SystemClock.elapsedRealtimeNanos()` when the `VideoRecordEvent.Start` callback runs.
2. Camera anchors: `CaptureResult.SENSOR_TIMESTAMP`, frame number, exposure, rolling-shutter skew for every
   capture result of the session (the repeating request feeds the encoder and the preview).
3. `camera_timestamp_source` from `SENSOR_INFO_TIMESTAMP_SOURCE` (`realtime` = same clock as IMU/GNSS).

`pts_mapping` = `anchor_offset_estimate`: PTS 0 ≈ first anchor at/after the Start callback,
`uncertainty_ns` = 250 ms (a conservative bound, **not measured on a real phone**). The validator flags
`FRAME_TIME_UNCERTAIN` whenever the bound exceeds two frame intervals. M03 must refine the mapping
(anchor/encoded-frame count matching, drop detection) and carry the residual uncertainty.

## Test results (2026-12-18, laptop + emulator only)

| Test | Result |
|---|---|
| `./gradlew assembleDebug` | builds |
| JVM unit tests (`testDebugUnitTest`) | 18 run, 0 failed |
| Kotlin-written packages (`app/build/test-packages/*`) → Python validator | both VALID |
| Instrumented, emulator `margatlas_api34` (API 34 x86_64, emulated camera): permission denied, Room DAO, preflight mount/height rules, interruption → partial package + ZIP export, CameraX recording with anchors | 5 run, 0 failed |
| Packages written on the emulator, pulled and validated with Python | VALID (labelled synthetic) |

Measured **on the emulator** (simulated hardware; not representative of any phone):
FHD unavailable → CameraX fell back to 1280×720 H.264; 168 encoded frames vs 169 camera anchors;
anchor median 29.91 fps with 2–6 intervals > 1.5× nominal; accelerometer and gyroscope 100.0 Hz;
GNSS 1 Hz; first camera anchor **189 ms after** the Start callback.

A bug found by these tests and fixed: the camera callback executor was terminated when the activity
finished, so a relaunched activity in the same process could not record (`RejectedExecutionException`).

Not tested: any real phone (none attached), real GNSS, real vibration, thermal throttling, low-storage
stop, incoming call, export through the SAF picker UI, rates/timing on real hardware.

Run everything: `scripts/check_mobile.sh` (builds, unit tests, Python validation; runs instrumented tests
if a device/emulator is attached; stops the Gradle daemon first to save RAM).

## Device test procedure (to be executed by the team on the survey phone)

Preparation (stationary, parked, engine off):
1. `cd mobile && ./gradlew assembleDebug && adb install -r app/build/outputs/apk/debug/app-debug.apk`.
2. Mount the phone in landscape on the handlebar/windshield mount. Measure camera height above ground with a
   tape (lens centre to road), note it in metres.
3. Open the app → *New survey*. Grant camera + precise location. Confirm every preflight line turns PASS/WARN.

Checks (record results in `docs/STATUS.md`):
4. **Permission denial**: deny camera → preflight shows FAIL and START stays disabled; "Open app settings" works.
5. **Stationary gate**: shake the phone → "Vehicle stationary" becomes FAIL; START disabled.
6. **Bench recording (2 min, parked)**: START, wait 2 min, STOP. Export the ZIP, unzip on the laptop,
   `cd processing && uv run margatlas validate --json <dir>`. Record `measured_rates_hz`, video resolution/fps,
   anchors vs `mp4_frame_count`, `FRAMES_DROPPED`, `camera_timestamp_source`.
7. **Timing offset**: film a phone/laptop showing a millisecond clock **and** tap the mounted phone once
   (IMU spike) in view; compare frame time of the tap (PTS + `t_mono_at_pts0_ns`) with the accelerometer spike.
   Repeat 5×; report mean and spread of the offset — this replaces the 250 ms bound.
8. **Interruption**: start, press the power button → package saved as `partial_interrupted`, validates.
9. **Low storage** (optional, spare phone): fill storage to < 2.5 GiB, record until auto-stop.
10. **Ride test**: ride a known route at normal speed without touching the phone; start and stop parked.
    Validate; `SAFETY_*_IN_MOTION` must not appear. Report GNSS fix rate, gaps, h_acc distribution.
11. Thermal: 30 min continuous recording in sunlight; note `thermal_warning` events.

Never use emulator or mock-location runs as field results.

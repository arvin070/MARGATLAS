# Operator guide: calibration and survey acquisition (M19)

For the survey team. Safety and authorisation rules are in [PILOT_PROTOCOL.md](PILOT_PROTOCOL.md) and take
precedence. **The capture app has been tested on an Android emulator only**: run the device test procedure in
MOBILE.md on the survey phone before the first real survey.

## 1. Install the capture app

* Build: `cd mobile && ./gradlew assembleDebug` (JDK 21+ and Android SDK; `sdk.dir` in `mobile/local.properties`).
  The APK is `mobile/app/build/outputs/apk/debug/app-debug.apk`. The release ZIP ships a debug-signed build next to
  it, for sideloading only. A store release would need a release keystore, which is never committed.
* Install: `adb install -r app-debug.apk`, or copy the file to the phone and allow installation from that source.
  Minimum Android 8.0 (API 26).
* On first start, grant camera and **precise** location. No account and no network are needed: capture is offline.

## 2. Calibrate (once per phone and resolution, and again whenever the mount changes)

Calibration gives widths and object positions their metric scale. Without it, those stages are skipped, not
estimated. Commands are run on the laptop (`cd processing`); full details are in CALIBRATION.md.

1. **Camera intrinsics.** Print a 9×6 checkerboard (25 mm squares) and mount it flat. With the capture app at the
   survey resolution, film it for about 60 s from many angles and distances, filling the corners of the frame. Then:
   `uv run margatlas calibrate intrinsics --video calib.mp4 --every 0.5 --board 9x6 --square 0.025 --manufacturer <make> --model <model>`
   Check the reported reprojection error and coverage before accepting it.
2. **Mount.** Park on level ground with the engine off and the phone in its survey mount. Tape-measure the
   lens-centre height above the road. Lay a large checkerboard (≥ 10 cm squares) flat on the road ahead, fully
   visible, and take the ground and scale images. Then:
   `uv run margatlas calibrate mount --device-cal <dir> --board 9x6 --square 0.10 --ground-image ground.png --scale-image scale.png --tape-height 1.10`
   Only an independent scale check makes measurements `verified_scale`.
3. **Register** both calibrations with the survey in the dashboard (or `POST /surveys/{id}/calibrations`) before
   requesting processing.

## 3. Record a survey

1. **Before driving**, parked: fix the phone in the mount (windshield or dashboard for cars, handlebar with a pillion
   operator for two-wheelers). Enter the mount height. Open *New survey* and wait until every preflight line is PASS
   or WARN (permissions, GPS fix, rear camera, sensors, storage, thermal, mount, tilt).
2. Press **START** while stationary. The app needs a short stationary period, then motion. **The operator is a
   passenger; the driver only drives.**
3. Drive normally within the speed limit. The app stops on its own for low storage, overheating, camera error or an
   interruption, and keeps a partial package labelled as such.
4. Press **STOP** when parked again. Export the survey as a ZIP (*Export .zip*, works offline) and copy it to the
   laptop over USB or with `adb pull`. Keep the phone copy until the upload has been validated.
5. Note the run in the run log (`templates/pilot_run_log_template.csv`): battery, storage, weather, light and
   incidents.

## 4. Upload and process

Dashboard → **Surveys** → *Upload package* (the server checks the checksum, unzips safely and validates every file).
Then register calibrations and choose **Process**. **Processing** shows each stage as ran, reused, or skipped with
the reason. Afterwards: **Road map** for review, **Inspection priorities**, **Survey history** for repeat surveys,
and **Downloads** for KMZ / GeoJSON / PDF.

## 5. Data handling

Survey packages contain video and precise locations. Keep them on the laptop or server storage root only (never in
the repository, cloud drives or chat groups). Evidence is shown redacted, but check photographs manually before
sharing anything. Follow the retention agreed with the road authority.

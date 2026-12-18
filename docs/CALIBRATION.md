# M05 — Camera calibration and orientation estimation

Code: `processing/src/margatlas/calibration/` · contracts: `DeviceCalibration` (intrinsics, existing),
`IntrinsicsReport`, `MountCalibration`, `ScaleCheckResult` (`contracts/calibration.py`).

**No metric measurement is claimed without verified physical scale.** Projections report
`metric_status`: `verified_scale` only when the mount calibration passed an *independent* scale check
(a second, different image of a known-size board on the road); otherwise `unverified_scale`.

## Coordinate conventions (defined once in `calibration/frames.py`)

| Frame | Axes | Origin |
|---|---|---|
| Device D | Android sensor frame: x right, y up, z out of the screen (natural orientation) | phone |
| Camera C | OpenCV: x right in image, y down in image, z forward (optical axis) | optical centre |
| Image | pixels, u right, v down, origin top-left of the decoded **rotation-applied** frame | — |
| Vehicle V | x forward, y left, z up | road surface directly below the camera |
| Ground board B | x along board columns, y along rows, z = 0 on the board (up after resolving) | first inner corner |
| WGS84 / UTM | as M01/M04 (`[lon, lat]`, EPSG 326xx) | — |

Angles of the camera optical axis relative to the vehicle/road plane (degrees):
* **pitch θ** — elevation of the optical axis; **+ = nose up** (road cameras are negative, e.g. −15 … −30°).
* **roll φ** — with u = road normal ("up") in camera coordinates, φ = atan2(u·x_C, u·(−y_C)): **+ when world-up
  appears tilted towards image-right**. Same formula as the M02 Kotlin `MountGeometry` (verified by shared test cases).
* **yaw ψ** — optical axis about vehicle z, + to the left.

`R_vehicle_from_camera = Rz(ψ)·Ry(−θ)·Rx(−φ)·R_base`, where R_base maps z_C→x_V, x_C→−y_V, y_C→−z_V.
`R_device_from_camera(display rotation)`: the rear camera looks along −z_D; for landscape rotation 90°
(device top left) image-right = −y_D and image-down = −x_D; for 270° image-right = +y_D, image-down = +x_D.
Assumes decoded frames are upright (CameraX target rotation; M03 decodes with rotation metadata applied).

Units: metres, degrees in contracts (radians internally), pixels; time ns (monotonic) as in M01.

## Workflows and commands (offline, local)

```bash
cd processing
# 1. intrinsics, from a calibration VIDEO recorded by the capture app at the survey resolution (preferred)
uv run margatlas calibrate intrinsics --video calib.mp4 --every 0.5 --board 9x6 --square 0.025 \
    --manufacturer <make> --model <model>
#    or from images:  --images <dir>
# 2. stationary mount calibration (vehicle parked on level ground, engine off, phone in its mount)
uv run margatlas calibrate mount --device-cal <D>/calibrations/<cal_id> --board 9x6 --square 0.10 \
    --ground-image ground.png --scale-image scale.png --tape-height 1.10 [--rest-package <pkg>] [--lateral-offset 0.0]
# 3. project a pixel / per-survey orientation
uv run margatlas project --device-cal <dev> --mount-cal <mount> 640 600 [--roll R] [--pitch P] [--slope S]
uv run margatlas orientation <survey_id> --mount-cal <mount>
```

Store: `<data_dir>/calibrations/<cal_id>/{device_calibration.json, intrinsics_report.json, mount_calibration.json}`;
IDs are deterministic (hash of inputs + parameters).

**Intrinsics** — `findChessboardCornersSB` (fallback: classic + `cornerSubPix`), `calibrateCameraExtended`
(k3 fixed below 15 views). Report: RMS and per-view reprojection error, coverage of an 8×8 image grid,
parameter standard deviations, grade (good/acceptable/poor) with reasons. Use video frames, not still photos
(different crop/processing); video stabilisation must be off. Resolution profiles: intrinsics belong to one
width×height; `scale_profile` only rescales the same stream geometry and refuses aspect-ratio changes
(different sensor crop → recalibrate). Distortion: Brown–Conrady k1 k2 p1 p2 k3; `undistort_points/undistort_image`.

**Stationary mount calibration** — (1) tape-measure lens-centre height above the road; (2) lay a large
checkerboard (≥ 10 cm squares) flat on the road ahead, rows pointing forward, **fully visible** in the frame
(with a narrow lens and shallow pitch the near road may be out of view); (3) optional: a short stationary package
from the app for the IMU reference attitude; (4) move the board elsewhere on the road and capture again — the
independent scale check. `solvePnP` (IPPE + LM refinement) on the ground board gives height, pitch, roll and yaw
relative to the road; a 180° corner-order ambiguity is resolved by requiring the board ahead of the camera;
boards whose corners are < 6 px apart (strong foreshortening) are refused. Fusion: height = tape (σ 1 cm assumed),
checked against PnP (warn > 2 cm, poor > 5 cm); orientation = PnP, else IMU gravity at rest (level-ground
assumption, flagged). Scale check: corners of the second board are projected to the road and adjacent distances
compared with the square size (pass: |mean| ≤ 2 % and max ≤ 6 %).

**Orientation** — complementary filter on the gravity vector in the device frame: gyro prediction; accelerometer
correction (τ = 2 s) only if |‖a‖ − g| ≤ 1 m/s² **and** the direction is within 5° of the prediction (horizontal
braking/turning barely changes ‖a‖ but tilts it); forced re-acquisition after 5 s of rejections. Yaw is not
observable (no magnetometer). Gravity compensation: a_lin = a − g·u (device frame). The survey run reports
camera pitch/roll vs gravity, deviation from the calibration reference, road-relative roll (lean, assuming no
crossfall), gravity-compensated acceleration and per-sample projection eligibility.

**Ground plane and projection** — flat road plane under the vehicle; camera at (0, lateral offset, h). Pixel →
undistort → ray → vehicle frame → intersect z_V = 0. Uncertainty: first-order propagation (numerical Jacobian) of
pixel (1 px), pitch, roll, yaw and height σ to forward/lateral σ. **Rejections** (null result + reason): no
intrinsics; no height; pitch/roll unknown; |pitch| > 30°; |roll or lean| > 15°; road slope > 4° (or unknown when
required); ray < 3° below the horizon; range > 30 m; relative uncertainty > 15 %. During a survey, pitch deviation
> 2° from the reference (slope change, braking dive, vertical curve) or road roll > 15° disables projection.

## Measured results (SYNTHETIC renders only, 2026-12-18)

Rendered with exact pinhole + Brown–Conrady distortion (`calibration/render.py`), 2 grey-level noise.
* Intrinsics, 16 views 640×480 (truth fx = fy = 700, c = (322, 238), k1 = −0.18): fx 700.48, fy 700.33,
  c = (321.62, 237.98), k1 −0.178, RMS 0.12 px (tests require fx within 0.5 %, c within 2 px, k1 within 0.01).
* Intrinsics, 18 views 1280×720 (fx = 1000): RMS 0.094 px, grade *acceptable* (64 % grid coverage — reported).
* Mount from ground board (truth h 1.10 m, pitch −12°, roll 1.5°): pitch −11.99°, roll 1.48°, tape−PnP
  height < 1 cm; independent scale board: mean +0.24 %, max 2.79 % → `verified_scale`.
* Known reference measurement (tests): 0.10 m squares measured through the projection: |mean error| < 1 %;
  an 8 % height error produces ≈ 8 % scale error and fails the check.
* Projection: ground→pixel→ground round trip exact (1e-6 m); analytic row check; σ along-track at 1.1 m height,
  −8° pitch: 0.16 m at 5 m, 0.52 m at 10 m, 1.97 m at 20 m.
* Orientation: static 12° tilt recovered within 0.3°; during 3 m/s² braking accelerometer-only tilt is off by
  17°, the filter by < 1° (after adding the direction gate — the magnitude gate alone left a 9° bias; found by test).

Tests: `tests/test_calibration.py` (22). Full suite 146 passed.

## Limitations / not verified

* No real phone calibration yet: needs a calibration video and ground-board images from the survey phone.
* Flat-road model: crossfall, camber, potholes and vertical curves violate it; slope from GNSS is too noisy, so
  pitch deviation is used as a conservative proxy (disables projection on hills > ~2° change).
* Two-wheeler lean is taken from the gyro/accelerometer roll relative to the calibration reference; suspension
  and rider movement add unmodelled pitch/roll; rolling shutter is not modelled.
* The phone app does not yet ship `calibration.json` with packages (M02 keeps an entered calibration ID in notes);
  calibrations are applied offline by ID.

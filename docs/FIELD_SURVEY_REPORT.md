# Field survey report (M27)

**Status: BLOCKED. No authorised pilot road survey has been carried out, so there are no field results.**

This report is the record of that fact and of what is needed. Nothing in this repository is a field measurement. The
M27 brief's prerequisites 1–8 need a physical survey and people on site that the development assistant cannot
provide.

| M27 prerequisite | State | Why | What the team must do |
|---|---|---|---|
| 1 Validated smartphone and mounting calibration | **BLOCKED** | No phone was available; the calibrations used in tests are synthetic (nominal intrinsics, scale unverified) | Record a checkerboard video and ground-board images and measure the camera height with a tape (OPERATOR_GUIDE §2); register them through `POST /surveys/{id}/calibrations` (one calibration now serves many surveys, fixed in M27) |
| 2 Synchronised real smartphone video, GNSS and IMU | **BLOCKED** | The capture app has run on an emulator only | Install the APK, follow PILOT_PROTOCOL.md: mounted phone, hands-free recording, no interaction while riding |
| 3 Supported road damage model | **IMPLEMENTED, below target** | `rddfrcnn-6c7e7729eeac` is configured and runs (CPU), RDD2022 test P 0.58 / R 0.48; never evaluated on phone footage | Label pilot frames; evaluate; fine-tune if needed (docs/MODELS.md) |
| 4 Supported roadside asset model | **BLOCKED** | No labelled asset data exists, so no asset model exists | Label assets with the M07 CVAT workflow (from-scratch, route-disjoint test split) and train |
| 5 Calibrated road width estimation | **SYNTHETICALLY TESTED** | Runs end to end with synthetic calibration; synthetic package video gives 0 measured widths | Pilot video + validated calibration + tape widths |
| 6 Multi-frame tracking | **SYNTHETICALLY TESTED** | Runs inside the backend job only on test-double detections; the real detector found nothing on synthetic frames | Pilot video with visible defects |
| 7 Offset-corrected geolocation | **SYNTHETICALLY TESTED** | As above | Pilot video + RTK reference positions |
| 8 Evidence integrated into hazard assessment | **SYNTHETICALLY TESTED** | M12 / M13 / M24 / M25 run on the test-double chain (e2e run) | Pilot data |

## Safety conditions for the pilot (from PILOT_PROTOCOL.md; unchanged)

* Authorisation from the road authority, and traffic management where needed.
* Phone securely mounted, recording started before departure; the rider does not touch the device while moving and
  does **not** deliberately ride over defects.
* Reference measurements (tape widths, RTK positions, defect labels) are taken on foot only under safe conditions
  (high-visibility vests, a spotter, no live-lane work without traffic control).

## Independent reference measurements needed

* Carriageway width with a steel tape at marked chainages.
* Object positions (defects, assets) with RTK GNSS or a total station; ObjectReference format, σ ≤ 0.5 m.
* Road length with a measuring wheel or a surveyed centreline.
* Defect and asset labels by an engineer on the extracted frames (templates in `docs/templates/`).
* Phone battery and storage per km, logged during the survey (pilot run log template).

With these, `margatlas evaluate --field field.json` and the M24 `field_evaluation` produce the field results; the
format is in docs/EVALUATION.md. Until then, every MARGATLAS accuracy figure stays synthetic or public-dataset
evidence.

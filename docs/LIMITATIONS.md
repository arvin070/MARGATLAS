# Known limitations (M27, 2026-12-22)

## Evidence

* **No field survey, so no field validation.** Every accuracy figure is synthetic or from a public dataset
  ([EVALUATION_M27.md](EVALUATION_M27.md)).
* The damage detector is below its targets on RDD2022 (P 0.58 / R 0.48; India 0.55 / 0.38) and has never seen
  MARGATLAS phone footage. On synthetic package frames it detects nothing.
* There is no asset model, because there is no labelled asset data: signs, footpaths, drainage and waterlogging are
  **not assessed**.
* Detection scores are uncalibrated.
* There is no segmentation model.
* The width method gives no width with parked vehicles or low-contrast verges, and none on synthetic package video.
* Length error is 10.4 % for a GNSS dropout on a curve (synthetic).
* Two synthetic tracking scenarios exceed 5 % duplicates.

## Data and hardware

* The capture app has run on an emulator only: real-device timing, battery, thermal behaviour, storage per km and
  offline reliability are unmeasured.
* The calibrations used are synthetic: nominal intrinsics, unverified scale.
* The GPU (RTX 3050 6 GB) is unused, because the locked torch build is CPU-only. CPU detection takes about 875 s/km
  (synthetic, 0.5 s frame sampling). The CUDA profiling and batch path is untested on hardware.
* There is no authorised school, bus-stop or crossing data. Proximity factors work only when such data is imported
  with a source and licence.

## Software

* Timeouts are soft (a Python thread cannot be killed). A stuck worker is bounded by the job lease.
* Per-task resources are process-level, and clean only with one task at a time (the default).
* Ollama (the CoWorker's optional local model) runs outside the orchestrator's large-model slot; running it at the
  same time as detection was not profiled.
* The Control Centre's "operational" tier counts stored processing jobs only. On-request agents (history, reports,
  CoWorker) and the orchestrator show as registered only, although they ran in the e2e demonstration.
* The rule interpreter misses most free phrasings (0.29 on held-out paraphrases); the local LLM (1.00) needs Ollama
  and was not evaluated on the M25 questions.
* The Tamil wording has not been reviewed by a native-speaker engineer.
* Screening weights, verification thresholds and the motion window are design choices, not calibrated on field or
  crash data.
* On featureless synthetic video, the M13 edge / shoulder rules produce low-confidence "verify on site"
  recommendations.
* The face / plate detector layer is inactive (opencv 5.1); redaction relies on box pixelation.

## Operations

* The Docker Compose stack has never been run (the Docker daemon is not running). PostGIS is tested only in CI.
* There is no TLS, no backups and no external security review. The APK is debug-signed; there is no store
  publishing.
* Team member names, roles and contributions have not been provided.
* **No claim is made about crash or casualty reduction.** That would need a longitudinal study.

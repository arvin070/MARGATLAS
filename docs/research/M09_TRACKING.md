# M09 research note — tracking options for static road objects from a moving phone

Sources (official papers / repositories, checked 2026-12-19; no code from them is used in MARGATLAS):

* **ByteTrack** — Zhang et al., "ByteTrack: Multi-Object Tracking by Associating Every Detection Box",
  ECCV 2022, arXiv:2110.06864; code github.com/ifzhang/ByteTrack (licence reported as MIT on mirrors — not
  verified from the LICENSE file). Key idea: associate high-score detections first, then use LOW-score detections
  to continue existing tracks instead of discarding them; Kalman filter (constant velocity) on image boxes, IoU
  matching, a buffer keeps lost tracks for re-association.
* **BoT-SORT** — Aharon et al., "BoT-SORT: Robust Associations Multi-Pedestrian Tracking", arXiv:2206.14651;
  code github.com/NirAharon/BoT-SORT (licence listed as MIT by aggregators — not verified). Adds camera-motion
  compensation (global image motion estimation), an improved Kalman state (box width/height) and optional ReID
  appearance embeddings fused with IoU.

## Fit to MARGATLAS

| Property | Pedestrian MOT (ByteTrack / BoT-SORT) | MARGATLAS survey |
|---|---|---|
| Frame rate | 25–30 fps video | sampled frames, 1–2 fps (M03) |
| Object motion | objects move | objects are static in the world |
| Camera motion | small / compensated from images | large forward motion (5 m between samples at 36 km/h); known pose (M04) + calibrated mount (M05) |
| Box overlap between frames | high | often zero (objects grow and move tens–hundreds of px) |
| Appearance ReID | trained person-ReID models | no ReID data for potholes / cracks / assets |

Consequences, confirmed in simulation (docs/benchmarks/m09_tracking_sim.json): an image-IoU tracker without
camera-motion compensation reaches continuity 0.31 at 2 fps (each object split into ~2 tracks); the greedy
spatial association of the earlier fusion prototype reaches 0.77 with 7.8 % incorrect merges.

## Adopted (lightweight spatial tracking)

* From ByteTrack: two-stage association (high-score first, low-score boxes only extend tracks) and a lost-track
  buffer for re-identification; Hungarian assignment per frame.
* From BoT-SORT: camera-motion compensation — done exactly, not estimated: a static object's world point is
  re-projected with the next frame's pose (pose-predicted box), and detections are compared in the ground plane.
* MARGATLAS-specific: relative frame-to-frame gating (GNSS error is common to nearby frames), cannot-link between
  tracks seen in the same frame, visibility-aware lifecycle (objects leave the view behind the camera), stationary
  camera mode, coarse association-only ground points for detections near the horizon, strict certain-fragment
  merging and deferral of uncertain cross-track links to M10.
* Not adopted: Kalman motion models (objects are static), learned ReID (no training data; an appearance cue can
  be added once labelled MARGATLAS tracks exist).

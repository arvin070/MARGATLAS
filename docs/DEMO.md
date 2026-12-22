# Hackathon demonstration (updated M27)

## Preparation (on the presenting laptop, offline)

1. Run the full check once: `scripts/check.sh` (about 4 min).
2. Run the end-to-end demonstration and keep its report and exports as the fallback:
   `cd processing && uv run --extra backend --extra reports python ../scripts/e2e_demo.py`. It takes about 4 min and
   writes `docs/e2e/<date>/e2e_report.json` and `examples/e2e/*`.
3. Start the live dashboard: `scripts/demo.sh` (about 1 min to seed; needs ffmpeg), then open
   http://127.0.0.1:8765/app/. It seeds three SYNTHETIC surveys: two sensors-only surveys of the same road (history)
   and one video survey, selected by default, whose detections are a labelled TEST DOUBLE (projected synthetic
   potholes, model status `test_double_not_a_model`). Say so if you show the detections. The pages to show are *Agents*,
   *Road safety*, *Road map* (with the hazard record's *Evidence verification*), *CoWorker* and *Downloads*.
4. The two-minute script with timings, visuals and narration is in [STORYBOARD.md](STORYBOARD.md). The M19 script
   below is still valid for the core product.

# Two-minute hackathon demonstration (M19 version)

Start it with `scripts/demo.sh`, then open http://127.0.0.1:8765/app/ and sign in as `engineer` with the password
from the printed `stack.json`. The demo data are **two synthetic surveys of the same synthetic road** plus one synthetic video survey with
test-double detections (select a sensors-only survey for *Survey history*), and the
dashboard shows a violet "synthetic" band throughout; say so on stage. Rehearse with a stopwatch: the timings below
add up to 120 s.

## 0:00–0:20 — The road safety problem (20 s)

> "India recorded about 4.6 lakh road crashes and about 1.68 lakh deaths in 2022, according to the Ministry of Road
> Transport and Highways. Two-wheeler riders are the largest group of those killed. Potholes, broken edges and narrow
> carriageways are found late, because road inspection is manual, slow and rarely repeated."

*(Check these figures against the MoRTH report "Road Accidents in India 2022" before presenting; quote only what the
report says.)*

## 0:20–1:30 — Working product (70 s)

| Time | Show | Say |
|---|---|---|
| 0:20 | phone app preflight screen (emulator or screenshot) | "An ordinary Android phone on the dashboard records video, GNSS and motion, offline, with safety checks before start." |
| 0:30 | **Surveys** → processing stages of the uploaded survey | "On a laptop, the package is checked and processed through 11 stages. A stage without its inputs is skipped with the reason, never guessed." |
| 0:40 | **Road map**: alignment, chainage strip, hazards | "Every hazard sits on the road's own chainage, with its 95 % position uncertainty drawn to scale." |
| 0:50 | click a hazard: confidence, uncertainty, IMU evidence trace | "Whether it exists, how reliable the severity is, and where it is are three separate numbers, each backed by evidence." |
| 1:00 | **Save confirm** | "Only an engineer verifies. The decision is stored and audited." |
| 1:05 | **Inspection priorities** → approve a recommendation | "Recommendations are screening suggestions; nothing is approved automatically." |
| 1:15 | **Survey history** → recurring hazard locations | "Repeat surveys show what persists. A missing detection is never called a repair." |
| 1:25 | **Downloads** → KMZ / PDF report | "Everything exports to Google Earth, QGIS and a PDF report, stamped with the database fingerprint." |

## 1:30–2:00 — Safety impact, validation and next steps (30 s)

> "What we have measured: on the public RDD2022 test set, our baseline detector reaches precision 0.58 and recall
> 0.48, below our own targets. On simulations, offset-corrected positions improve the median error from 14 m to
> 1.7 m. We have **not** yet validated MARGATLAS in the field, and we make no claim about crash reduction. Next: an
> authorised pilot on three routes with tape and RTK reference measurements, following our published protocol, and a
> stronger detector trained on Indian roads. Inspection priority is a tool for engineers, not a replacement for them."

## Fallbacks

* No network is needed. If the browser map fails (WebGL), use the chainage strip and tables.
* If the stack does not start, show the committed examples (`examples/exports/*.pdf`, `*.kmz`) and the evaluation
  report (`docs/EVALUATION.md`).

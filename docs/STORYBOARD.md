# Two-minute presentation storyboard (M27)

Total 120 s. Rehearse with a stopwatch. Every screen in the demo shows SYNTHETIC data, and the presenter says so once,
at 0:25. Facts to check before presenting: the MoRTH figures (quote only what "Road Accidents in India 2022" says).

| Time | Scene (visual) | Narration (say) |
|---|---|---|
| 0:00–0:15 | Title slide: a two-wheeler beside a pothole and a broken road edge (own photo, or no photo) | "Two-wheeler riders and pedestrians are the road users most exposed to potholes, broken edges and narrow roads. Local agencies find these late, because inspection is manual and rarely repeated." |
| 0:15–0:25 | Phone on a handlebar mount; the app's preflight screen (emulator screenshot) | "MARGATLAS turns an ordinary phone into a road survey tool: video, GNSS and motion, recorded hands-free and offline." |
| 0:25–0:40 | Dashboard *Agents* page: 14 agents, registered / operational / field-validated counts, the task timeline | "On one laptop, 14 deterministic agents process the survey: calibration, geometry, detection, tracking, positioning, verification. What you see is synthetic data, because our field pilot has not happened yet. Each blocked task says why: here, no asset model exists." |
| 0:40–0:55 | *Road map*, a hazard record: *Evidence verification* table (supporting / missing), engineer decision shown separately | "Every hazard comes with its evidence. A pothole seen in several frames, without vibration because the rider avoided it, is still a candidate. Vibration alone is never called a pothole. Only an engineer confirms." |
| 0:55–1:10 | *Road safety*: priority table with factor contributions; "Not assessed: waterlogging, drainage, signs" | "Priorities for two-wheeler riders and pedestrians are the sum of named factors, such as severity, a school nearby, or a problem that persists since the last survey. What we cannot see, we report as not assessed, never as absent." |
| 1:10–1:25 | *CoWorker*: "Why was this road assigned a high inspection priority?", then the Tamil question; the answer with [C1] citations; a refused crash-probability question | "Engineers ask in English or Tamil. Every answer cites the records, and the CoWorker refuses to state crash probabilities or approve anything." |
| 1:25–1:35 | *Downloads*: KMZ in Google Earth or QGIS; PDF report with the fingerprint | "Everything exports to GIS formats and a report draft for engineer sign-off, from one database snapshot." |
| 1:35–2:00 | Slide "What is measured / what is not" | "Measured: detection precision 0.58 and recall 0.48 on the public RDD2022 set, below our target; in simulation, offset-corrected positions are 1.7 m from the truth instead of 14 m for phone geotags. Not yet measured: anything in the field. Next: an authorised pilot with tape and RTK references. MARGATLAS supports engineers; it does not replace them, and we claim no crash reduction." |

Fallback: if the live stack fails, show `examples/e2e/` (GeoJSON / KMZ / PDF) and `docs/e2e/<date>/e2e_report.json`.

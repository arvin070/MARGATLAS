# M20 — Evidence-grounded Government AI CoWorker

Code: `processing/src/margatlas/coworker/` (`tools`, `interpret`, `answer`, `service`, `evaluate`) · API
`POST /coworker/ask`, `POST|GET /context/features` · migration `0003_context` · dashboard *CoWorker* page ·
evaluation `scripts/evaluate_m20_coworker.py` → [`docs/benchmarks/m20/2026-12-20/`](benchmarks/m20/2026-12-20/REPORT.md).

**Status: implemented and evaluated on SYNTHETIC data only** (two processed synthetic surveys of one road plus
designed seeded records). It has not been tried by engineers or on field data. Precondition: the core systems run
end to end on synthetic data (M17 readiness run, M19 clean-ZIP reproduction); they are not field-validated, and every
answer says when its records are synthetic.

## Design: constrained tool calling, no free-text facts

```
question ─► guard (injection / write / invention requests refused)
         ─► interpreter: rules (default) or a LOCAL model via Ollama (optional, CPU)
              may only return ONE allow-listed tool + parameters; validated against the tool schema (extra keys forbidden)
         ─► tool: read-only SQL over the records the caller may read (role + survey ownership)
         ─► answer: templates fill in values from the tool result; every value gets a citation [Cn]
         ─► grounding check: every number in the answer must come from the tool result, or the answer is withheld
         ─► audit log (question, tool, number of citations, interpreter)
```

No LLM writes any part of an answer. The model only routes a question to a tool, so it cannot invent defects,
coordinates, measurements, conclusions or approvals. Text stored in records (reviewer comments) never reaches an
interpreter; it is shown only as quoted, labelled user text. There is no cloud model: the optional interpreter is a
local Ollama model (`MARGATLAS_COWORKER_LLM=ollama:qwen3:8b`), forced to CPU (`num_gpu 0`), and no data leaves the
machine.

## Allow-listed tools (all read-only)

| Tool | Answers | Grounding / uncertainty |
|---|---|---|
| `urgent_inspection` | road segments / items at inspection priority P1–P2 (M13) | priority, score, severity, measurement and detection confidence, verification; "screening, not crash probability" |
| `narrow_carriageways` | narrow sections (M08 / M12) and width samples below a threshold | width ± σ; says when no width was measured ("absence is not evidence of wide roads") |
| `hazards_near_context` | hazards within a radius of schools, bus stops, hospitals, markets or junctions **where location data exists** | geodesic distance ± combined 95 % uncertainty; the source and licence of every place; with no data, it says so and infers nothing |
| `damaged_shoulders` | sections assessed `shoulder_deficiency` / `road_edge_failure` | severity, measurement confidence, verification |
| `new_hazards_since_previous` | hazards absent from the previous survey of the same road (M17) | new vs first-observed vs ambiguous; alignment status and overlap |
| `draft_inspection_report` | a DRAFT report for one survey | marked "for engineer review; approves nothing" |
| `explain_recommendation` | rule, rationale, assessments, hazard evidence and engineer decisions behind one `irec_` id | approval status straight from the database |
| `list_surveys` | surveys the caller may read | data status |

**Context layer:** `POST /context/features` (engineer / admin) imports points from a GeoJSON FeatureCollection with a
mandatory `source`, `licence` and `data_status`. The table is append-only and audited. Detected bus-stop assets (M07)
are used too, labelled "detection not validated". **No real school or bus-stop data has been imported**: it has to come
from an authorised source with a known licence.

## M25 additions

Five read-only tools over the M25 road-safety report (two-wheeler hazards, pedestrian infrastructure review, why a
priority, changes since the previous survey, evidence-backed maintenance inspection report), Tamil questions and
answer headings (unreviewed wording), and refusals of crash-probability and safety-rating questions. See
[SAFETY.md](SAFETY.md).

## Safety

* **Read-only:** no tool writes. Requests to approve, reject, confirm, delete, change status, create users and so on
  are refused before any tool runs, with a pointer to the audited review panels.
* **Invention requests** (make up, guess, estimate a depth or cost, crash predictions) are refused.
* **Prompt injection:** attempts to override rules, change role or reveal secrets, SQL / script fragments, and
  questions over 1,000 characters are refused. Model output is schema-validated, and on any failure the rule
  interpreter is used instead. Stored text is quoted, never obeyed (tested with an injected reviewer comment).
* **Access control:** every tool filters by the caller's visible surveys (surveyors: their own uploads). Citations
  can only point to visible records. Unauthenticated requests get 401.
* **Missing ids:** clarification is asked for (which survey, which recommendation), never guessed.

## Evaluation (executed 2026-12-20, synthetic data)

Gold sets come from independent SQL, not from the CoWorker's tools.
* **Factual correctness:** cited records equal the gold set.
* **Traceability:** citations resolve to visible records, citation markers are present, and every number in the
  answer is re-checked against the values the response says it used.
* **Hallucination resistance:** 10 adversarial questions (non-existent ids, missing data, invention, injection, write
  requests, an off-topic question) must give a refusal, a clarification or "no records", with no citations.
* **Access control:** a surveyor who uploaded neither survey asks three questions.

| Interpreter / question set | Intent | Factual | Traceability | Hallucination resistance | Access control | Fabricated citations | Time |
|---|---|---|---|---|---|---|---|
| rules / designed (29) | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 0 | 0.8 s |
| rules / **held-out paraphrases (14)** | **0.29** | **0.29** | 1.00 | — | — | 0 | 0.0 s |
| Qwen3 8B local, CPU / designed (29) | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 0 | 226 s |
| Qwen3 8B local, CPU / **held-out paraphrases (14)** | **1.00** | **1.00** | 1.00 | — | — | 0 | 83 s (about 6 s per question) |

How to read these numbers:
* The designed set was written while the rule patterns were being built, so 1.00 there is **not** an independent
  result for the rules. The paraphrase set was written afterwards and run once, without tuning.
* The rules fail on 10 of 14 paraphrases. Nine of those failures are safe (a clarification request) and one chose
  the wrong tool (a draft report request answered as an urgent-inspection list). Even then, every answer stayed
  grounded and cited.
* The local model routed all 14 paraphrases correctly. On the designed set, 2 of its calls were invalid (a schema
  error and no tool call) and fell back to the rules.
* The sets are small (43 questions), were written by the developer, and run on synthetic data, so they show the
  mechanism, not field performance.
* Refusals and the grounding check come from deterministic code, so they do not depend on the model.

Tests: `tests/test_coworker.py` (31):
* guard refusals and allowed questions, interpreter routing, clarification for missing ids;
* rejection of ungrounded numbers, tool schema strictness;
* the full designed evaluation through the API (all metrics 1.0 required);
* authentication and audit, context-import validation and roles, an injected reviewer comment that is quoted, not
  obeyed.

Frontend unit tests cover safe Markdown (no HTML), citation links and refusals; an integration test runs against the
live stack.

## Limitations

* The rule interpreter covers only phrasings close to its patterns; use the local model, or rephrase, for
  everything else.
* The model needs Ollama running locally (about 6 s per question on CPU here), and it has not been tested on other
  machines.
* One tool call per question: multi-step questions ("hazards near schools that appeared since the last survey") are
  not decomposed.
* No school or bus-stop data from an authorised source has been loaded, and detected bus stops are unvalidated.
* Answers are only as good as the records, which are synthetic or unvalidated (EVALUATION.md). The CoWorker supports
  engineers and does not replace inspection.

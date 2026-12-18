# How modules exchange data, preserve evidence and reproduce runs

## Flow

```
phone (M02) ──survey package──► ingest/validate (M01 validator) ──► processing runs (M03…M07)
                                        │                                   │ JSONL records + run.json
                                        ▼                                   ▼
                               validation_report.json              backend import (PostGIS)
                                                                            │
                                                     dashboard review ◄─────┘ ──► ReviewEvent (append-only)
                                                                            │
                                                                    exports (GeoJSON/KML/KMZ, reports)
```

## Rules

1. **Raw is read-only.** A survey package (`manifest.json` + files with SHA-256) is copied once into
   `$MARGATLAS_DATA_DIR/surveys/<survey_id>/` and never modified. The validator never writes into it;
   reports go elsewhere (`margatlas validate --report <path>`).
2. **Only validated packages are processed.** `margatlas validate` exit status 0 is the gate; its warnings
   become quality flags on derived records.
3. **Runs are directories.** Each processing step writes
   `$MARGATLAS_RUNS_DIR/<run_id>/` containing `run.json` (`RunRecord`) and output `*.jsonl` files.
   `RunRecord` stores module + version, git revision (`-dirty` if uncommitted changes), full parameters
   and their SHA-256, input path → SHA-256, output path → SHA-256, environment (Python, package versions,
   device cpu/cuda), random seed, start/end, status.
4. **Records are JSON Lines**, one contract record per line, with `contract` + `contract_version`.
   `margatlas records <files…>` validates them and rejects duplicate IDs within and across files.
5. **Derived IDs are deterministic** (`derived_id(prefix, run_id, key…)`), so re-running a RunRecord's
   parameters on the same inputs reproduces the same IDs; comparing output hashes verifies a re-run.
6. **Evidence is referenced, not copied.** `EvidenceReference` points to package-relative paths with
   `file_sha256` and time window/frame. Image crops for review are cached derivatives that can always be
   recreated from the raw video.
7. **Human decisions are append-only `ReviewEvent`s.** The current state of a record = immutable inferred
   record + replay of its review events. `human_verified` derived records reference those events.
8. **Synthetic never mixes with recorded.** Synthetic packages and anything derived from them carry
   `data_status: synthetic` / `SYNTHETIC_INPUT`; reports and exports must show that label.
9. **Evaluation splits** (later modules) are by survey/route, never by frame, so adjacent frames or
   repeated passes of the same road cannot leak between train and test.
10. **Privacy.** Video/location stay local (`sharing_scope: local_only`). Redaction status is part of the
   manifest; unredacted imagery is flagged and must be redacted before any sharing.

Implemented: rules 1–8 in M01/M03. M03 adds the importer (read-only store, `D/imports/` records) and the run
writer: `D/runs/<survey_id>/<run_id>/` with deterministic `run_id` = hash(module, version, manifest SHA-256,
parameters), outputs free of wall-clock times, and `margatlas verify-run` for byte-level reproduction.

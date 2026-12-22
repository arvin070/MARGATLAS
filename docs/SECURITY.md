# M18 — Privacy protection and security hardening

**Status: implemented and tested with automated tests on synthetic data (2026-12-20). There has been no external
penetration test or security review, and the system is not deployed with TLS.**

## Privacy: evidence imagery

| Measure | Implementation |
|---|---|
| Redaction by default | `GET /evidence/{id}` serves video frames redacted for every role that may see evidence (`margatlas.privacy.redact`); header `X-Redaction` states the mode |
| Focus redaction | when the evidence has its detection box (camera detections do), everything outside the box enlarged by 25 % is pixelated beyond recognition. This does not depend on any detector |
| Road-band fallback | frames without a box keep only the lower-central road band; the rest is pixelated |
| Face / plate detector layer | OpenCV Haar cascades when available. **Not active in the pinned environment:** opencv-python-headless 5.1 no longer contains `CascadeClassifier`. Reported as `detector=unavailable`; no detector recall has been measured |
| Originals | `?unredacted=true` only for `admin` (`evidence_unredacted` permission). Every access is audited (`evidence.access_unredacted`), and so is every refused attempt (`evidence.unredacted_denied`) |
| Exports | KMZ evidence files and report photographs are always redacted; originals never leave the evidence store in an export |
| Storage | packages and evidence are stored outside the database and never web-served; derived records hold references, not imagery |

Not done: a maintained face / plate detector (it needs a licensed model; adding one is a follow-up), measuring
redaction recall on labelled Indian road imagery, blurring inside the defect box beyond detector hits, and
redaction of the raw video itself (it stays in the restricted store).

## Access restrictions (role matrix in BACKEND.md)

Five roles. Unredacted imagery is admin-only; viewers get no evidence at all. Surveyors see only their own surveys:
other surveys answer 404, to avoid confirming that they exist. Review, approval, repair and intervention records are
limited to engineers and admins. User administration and the audit log are admin-only.

## Hardening

* **Sign-in throttling**: 5 failed attempts per username, or 20 per client address, within 15 minutes → `429` with
  `Retry-After`. Lockouts are audited (`auth.locked`).
* **Security headers** on every response: `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`,
  `Referrer-Policy: no-referrer`, `Permissions-Policy`, `Cross-Origin-Opener-Policy`, `Cache-Control: no-store`
  (API), plus a Content-Security-Policy for the dashboard (`default-src 'self'`; no third-party scripts, fonts or
  tiles).
* **Interactive API docs off** unless `MARGATLAS_API_DOCS=1`.
* **Models by registered id only** (audit finding F1, fixed 2026-12-22). The API never accepts a server path for a
  model. `damage_model` / `asset_model` must be a single path component (`[A-Za-z0-9][A-Za-z0-9_.-]{0,63}`) naming a
  directory with `model_card.json` in the model root (`MARGATLAS_MODEL_ROOT`, default `<data_dir>/models`), which
  only the operator fills. Malformed ids answer 422, unknown ids 404 without any path in the message, and the former
  `damage_model_dir` / `asset_model_dir` parameters 400 / 422. The dry-run plan, which hashes the weights, needs the
  `process` permission. A queued job stored with a legacy path fails permanently in the worker without reading it.
* Already present (M14): scrypt password hashes, 256-bit opaque tokens stored as SHA-256 with expiry and revocation,
  parameterised SQL (ORM), upload checksum and size limits, safe unzip (no traversal, no symlinks, member and size
  limits), path-safe evidence reads, append-only audit log and decision tables (database triggers), generic error
  messages for database errors.

## Audit logging

Audited events: sign-in (success, failure, lockout), logout, user creation, uploads (accepted, rejected,
duplicate), calibration registration, jobs (enqueue, failure, recovery, retry), reviews, recommendation approvals,
history decisions, interventions, exports (format and fingerprint), evidence access (redacted, unredacted, denied).
The table is append-only.

## Security tests (`processing/tests/test_security.py`, 8 tests, executed)

* **Authentication:** every protected route refuses missing and forged tokens (each route is enumerated from the
  app); expired and revoked tokens are refused.
* **Role escalation:** viewer or engineer creating admins, engineer reading the audit log, viewer reading evidence,
  engineer requesting originals, surveyor processing, analyst recording interventions.
* **Cross-user access:** a second surveyor gets 404 / empty results for another surveyor's survey, layers, record,
  export, jobs, overview and history.
* **Injection:** SQL-style probes in `bbox`, `type` and `survey_id` reach no SQL (422 or empty results; tables
  intact); oversized `limit` refused.
* **Throttling, headers and docs:** lockout after 5 failures, audited; headers present; `/docs` and
  `/openapi.json` disabled.
* **Redaction:** redacted frame by default (focus mode, detail outside the box removed); admin original audited;
  KMZ carries the redacted frame, not the original.

Plus `tests/test_privacy.py` (5: focus box preserved, outside unrecognisable, detector boxes blurred inside the
focus, road-band fallback, invalid inputs, detector availability reported honestly). The path-traversal, zip-slip,
oversize-upload and append-only tests are in `test_backend.py`.

## Static and dependency checks (executed 2026-12-20)

| Check | Result |
|---|---|
| Ruff `S` (Bandit rules) on `processing/src` | 26 findings, reviewed: 15 subprocess calls with argument lists (no shell; ffmpeg, ffprobe, git); 4 non-cryptographic `random` (augmentation, synthetic data); 2 SHA-1 used for dataset grouping, not security; 2 `xml.etree` parses of RDD2022 annotation files in offline training tools, not reachable from the API; 2 `urlopen` in the dataset range-download tool (https URLs from the documented source); 1 type-narrowing `assert`. No change needed for the API attack surface |
| `pip-audit` on the locked environment (184 packages) | no known vulnerabilities; the CPU builds of `torch` 2.16.0 and `torchvision` 0.29.1 could not be audited (not on PyPI under those tags) |
| `npm audit` (frontend) | 0 vulnerabilities |

## CoWorker (M20)

The assistant is read-only. A guard refuses injection, write and invention requests before any tool runs. A model
may only select a tool, and its output is schema-validated with a fallback to the rules. Stored text is quoted,
never obeyed. Every question is audited (`coworker.ask`). Tests: `tests/test_coworker.py`.

## Remaining risks

No TLS or reverse proxy, so deployment on a network requires one. Tokens live in browser `sessionStorage`, which
is exposed to any XSS (mitigated by the CSP and React escaping). There is no multi-factor authentication. Lockout is
per username and per address, so a distributed attacker can still try slowly. There is no backup or retention
automation. Synthetic tests do not replace an external review.

# M26 — Agent observability, fault recovery and optimisation

Code:
* `processing/src/margatlas/obs/`: `resources` (measurement), `logs` (structured redacted logs), `health`, `gpu`
  (VRAM-aware detector configuration);
* per-task telemetry in `agents/executor.py` (`TaskTelemetry`);
* model cache in `damage/model.py`;
* API `GET /agents`, `GET /agents/health`, `GET /surveys/{id}/agents`;
* dashboard *Agents* page (Agent Control Centre, `frontend/src/components/AgentControl.tsx`);
* benchmark `scripts/benchmark_m26.py`, with results in [`benchmarks/m26/2026-12-22/results.json`](benchmarks/m26/2026-12-22/results.json).

Tests: `tests/test_observability.py`; dashboard `tests/unit/agents.test.tsx`.

**Status: implemented. Measured on this laptop with SYNTHETIC packages: these are system measurements, not field
results.**

## What is recorded per task (`TaskTelemetry`, in the job's execution record and the checkpoint)

* **Identity and outcome:** agent id and version, MARGATLAS version, state, attempts (retries), failure reason and
  code.
* **Structure:** dependencies (required / used if available), input references (resolved inputs: run ids, files),
  output references, generated evidence references.
* **Tools:** every invocation, with its engine module, status and duration; model versions (model id / status,
  device) where a model ran.
* **Timing:** queue wait (ready → dispatched) and duration.
* **Resources, measured per attempt by a sampler thread:**
  * process CPU time (self and children, e.g. ffmpeg), as cores-equivalent;
  * process RSS at start, end and peak;
  * GPU memory of the process and of the device (`nvidia-smi`, every 1 s), or "not measured" with the reason.

  Process-level values are attributable to the task when `concurrent_tasks` is 1, which is the default.

## Agent Control Centre (dashboard *Agents*)

* **All registered agents in three separate tiers:**
  * *registered*: the class exists;
  * *operational*: its tools are installed here **and** it completed at least one task in a stored job the user may
    see;
  * *field validated*: validation evidence from field data. **0 today.**
* The health checks (engineers and admins).
* For the selected survey:
  * the job, the dependency graph and active tasks;
  * completed tasks; blocked, skipped, failed or cancelled tasks with their reasons;
  * a timeline and the measured resources;
  * agent results (outputs, redacted summaries) and the human review requests (task review reasons plus the M23
    `review_request` messages).

## Reliability and optimisation

| Control | Implementation |
|---|---|
| Structured logging | JSON lines to `<data_dir>/logs/agents.jsonl`: plan / task dispatched / retry / finished, CPU fallback, concurrency bound. Ids, states, durations and codes only. |
| No sensitive data in logs | Questions, answers, comments, credentials, evidence bytes and notes are removed; bearer tokens, e-mail addresses and `password=` / `token=` values are masked; home paths are pseudonymised (tested). The Control Centre's task summaries are redacted and size-capped the same way. |
| Health checks | database, worker leases, disk, memory, GPU (`nvidia-smi`), torch CUDA, ffmpeg / ffprobe, detector runtime, local LLM reachability, agent tools |
| Failure isolation, retry limits, checkpoints, interrupted-job recovery, idempotent reprocessing | M22 executor (per-task attempts, job-level retries, checkpoint resume). **Idempotent reprocessing was broken for the M24 verification run id and is now fixed** (see below). |
| Model caching | One loaded detector is kept per worker process (keyed by weights, size, mtime, input sizes, classes, backbone, device). Measured: the second request in the same process took 0.0000 s (1 load, 1 hit). Loading another model evicts the first. |
| GPU memory management | `release_models()` empties the cache and calls `torch.cuda.empty_cache()`. The `large_model` slot (M22) prevents two large models in one orchestration. |
| VRAM-aware configuration, CPU fallback | `obs.gpu.choose_detector_config` reads the actual VRAM. With CUDA it profiles one real forward pass and picks the largest batch within 80 % of free VRAM (max 8). A CUDA error during detection releases the GPU and reruns on the CPU (tested). |
| Bounded task concurrency | `max_workers` (default 1) is capped by cores and by **measured available RAM**, at a configured budget of 2 GiB per task plus a 2 GiB reserve (a configuration value, not a measurement) |
| No unnecessary LLM | Every agent is deterministic. The only model call is the CoWorker's optional question routing (M20). |

**GPU on this laptop:**
* `nvidia-smi`: NVIDIA GeForce RTX 3050 6 GB Laptop GPU, 6144 MiB total, 5789 MiB free at idle.
* torch is the locked **CPU-only** build (`2.16.0+cpu`), so the detector configuration is CPU, batch 1, with that
  reason.
* The CUDA profiling branch has **not been executed** here. Using the GPU needs the `vision-cuda` extra and the team's
  permission (M06 decision).

## Security controls

| Control | Where |
|---|---|
| Agent-specific tool permissions | M21 allow-lists, per capability since M22; refused calls are logged |
| Role-based access | `/agents/health` needs the new `agent_health` permission (admin, engineer; viewers get 403). Survey views need `read` plus survey visibility. |
| Audit events | existing job / review / export / CoWorker audit log; agent exports and questions audited (M21) |
| Sandboxed file handling | evidence paths are resolved inside the package; `../../etc/passwd` is reported `outside_package` and never opened (tested). Uploads use the M14 safe unzip. |
| Prompt injection protection | M20 guard for the only LLM-enabled agent (CoWorker); stored text is never sent to the model |
| Unauthorised survey access | every survey endpoint checks visibility (outsiders get 404; tested in M25 / M26) |

## Benchmark (2026-12-22, this laptop: 12 cores, 15.3 GiB RAM, CPU-only torch; SYNTHETIC packages)

| Workload | Wall time | Per km | Process peak RSS | Orchestration overhead |
|---|---|---|---|---|
| Sensors only, 180 s (1.33 km) | 2.7 s | 2.0 s/km | 231 MiB | 0.1 s |
| Video 640 × 360 + calibration, 60 s (0.37 km) | 14.3 s | 38.4 s/km | 313 MiB | 0.04 s |
| Video + **real** damage model `rddfrcnn-6c7e7729eeac` (CPU), 40 s (0.22 km) | 187.8 s | 875 s/km | 1296 MiB | 1.9 s |

* **Detection dominates.** 176.0 s wall and 1214 s CPU (about 6.9 cores); 0 detections on synthetic
  frames, so tracking was skipped.
* **GPU process memory:** 0 MiB in every task (no CUDA context, CPU-only torch).
* **Orchestration overhead:** wall time minus the sum of task durations, 0.04–1.9 s (≤ 1 %).
* **Reliability, 20 runs with injected transient tool faults (p = 0.3 per call, 3 attempts):**
  * 46 faults injected; 24 tasks recovered by retry;
  * 16 runs completed; 4 ended with a recorded FAILED task and its dependants blocked ("failed safely"); **0
    crashed or hung**.
* **Interrupted job:** cancelled after alignment, then resumed. Ingest and alignment were restored, not recomputed;
  the resume took 0.67 s.
  * The first benchmark run showed the resumed artefacts **differing** from an uninterrupted run. The cause was the
    M24 verification run id, which hashed timestamped `run.json` files.
  * It now uses the input run ids. After the fix the artefacts are identical (regression test added). Both runs are
    kept in `results.json`.
* **Determinism of the real detector:** the run id equals the M21 run (`run_CHCB6X6MMR7491B7GSWTR42RX9`), so the
  batching and cache changes did not alter its identity.

## Limitations

* Synthetic packages only.
* Per-task resources are process-level, so they are only clean with one task at a time.
* GPU memory is measured as 0 because the build is CPU-only; the CUDA path is untested on hardware.
* Ollama (CoWorker) runs in its own process, outside the orchestrator's large-model slot: the API and the worker
  could use the LLM and the detector at the same time. This was not profiled.
* No external log shipping or alerting.

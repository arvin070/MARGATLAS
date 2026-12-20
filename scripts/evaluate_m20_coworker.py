#!/usr/bin/env python3
"""M20 CoWorker evaluation on two SYNTHETIC surveys of the same road processed by the real pipeline (throw-away
PostgreSQL via scripts/dashboard_stack.py --seed-history) plus designed seeded records.

    cd processing && uv run --extra backend --extra reports python ../scripts/evaluate_m20_coworker.py \
        --out ../docs/benchmarks/m20/<date> [--ollama qwen3:8b]

Interpreters: rules (default) and, optionally, a LOCAL Ollama model forced to CPU (num_gpu 0). Sets: the designed
set (written while building the rules, so the rule result is not independent) and a held-out paraphrase set.
"""

from __future__ import annotations

import argparse
import json
import signal
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--ollama", help="local model name, e.g. qwen3:8b (CPU only)")
    a = ap.parse_args()
    from sqlalchemy import select

    from margatlas.backend.db import make_engine, sessions
    from margatlas.backend.models import RecommendationRow, Survey, User
    from margatlas.backend.security import hash_password
    from margatlas.coworker.evaluate import cases, paraphrase_cases, run_set, seed_extras
    from margatlas.coworker.interpret import OllamaInterpreter, RuleInterpreter
    from margatlas.coworker.service import ask as ask_fn
    from margatlas.coworker.tools import ToolContext

    tmp = Path(tempfile.mkdtemp(prefix="m20eval_"))
    proc = subprocess.Popen(
        [
            sys.executable,
            str(REPO / "scripts" / "dashboard_stack.py"),
            "--dir",
            str(tmp / "s"),
            "--port",
            "8798",
            "--seed-history",
        ],
        cwd=REPO / "processing",
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        for line in proc.stdout:
            if line.startswith("READY"):
                break
        st = json.loads((tmp / "s" / "stack.json").read_text())
        S = sessions(make_engine(st["database_url"]))
        A, B = st["synthetic_survey_id"], st["repeat_survey_id"]
        with S() as s:
            eng = s.scalars(select(User).where(User.username == "engineer")).one()
            s.add(
                User(
                    username="outsider",
                    password_hash=hash_password("not-used-in-eval-1"),
                    role="surveyor",
                    active=True,
                    created_at=datetime.now(UTC),
                )
            )
            s.commit()
        seed_extras(S, A, B, eng.id)
        with S() as s:
            users = {
                r: s.scalars(select(User).where(User.username == n)).one()
                for r, n in (("engineer", "engineer"), ("outsider", "outsider"))
            }
            rec = s.scalars(
                select(RecommendationRow).where(RecommendationRow.survey_id == B).order_by(RecommendationRow.id)
            ).first()
            s.expunge_all()

        def make_ask(interp):
            def ask(q, sid, role):
                with S() as s:
                    u = s.get(User, users[role].id)
                    vis = list(
                        s.scalars(
                            select(Survey.survey_id).where(
                                *([Survey.uploaded_by == u.id] if u.role == "surveyor" else [])
                            )
                        )
                    )
                    return ask_fn(ToolContext(s, u, vis, u.role in ("admin", "engineer", "analyst")), q, sid, interp)

            return ask

        interps = [RuleInterpreter()] + (
            [OllamaInterpreter(a.ollama, cpu_only=True, timeout_s=600)] if a.ollama else []
        )
        out = {
            "what": "M20 CoWorker evaluation on SYNTHETIC data (two processed surveys of one road + designed seeded records)",
            "created_utc": datetime.now(UTC).isoformat(timespec="seconds"),
            "surveys": {"A": A, "B": B},
            "results": {},
        }
        for it in interps:
            name = "rules" if isinstance(it, RuleInterpreter) else f"ollama:{a.ollama} (CPU)"
            for set_name, lst in (("designed", cases(rec.id)), ("paraphrase_held_out", paraphrase_cases(rec.id))):
                t0 = time.perf_counter()
                m = run_set(S, make_ask(it), users, {"A": A, "B": B}, rec.id, lst)
                m["seconds"] = round(time.perf_counter() - t0, 1)
                out["results"][f"{name} / {set_name}"] = m
                print(
                    name,
                    set_name,
                    {
                        k: m[k]
                        for k in (
                            "intent_accuracy",
                            "factual_correctness",
                            "traceability",
                            "hallucination_resistance",
                            "access_control",
                            "overall",
                        )
                    },
                    flush=True,
                )
        d = Path(a.out)
        d.mkdir(parents=True, exist_ok=True)
        (d / "results.json").write_text(json.dumps(out, indent=1, default=str) + "\n")
        lines = [
            "# M20 CoWorker evaluation (generated)",
            "",
            out["what"],
            "",
            "| Interpreter / set | Intent accuracy | Factual correctness | Traceability | Hallucination resistance | Access control | Fabricated citations | Overall | Seconds |",
            "|---|---|---|---|---|---|---|---|---|",
        ]
        for k, m in out["results"].items():
            lines.append(
                f"| {k} | {m['intent_accuracy']} | {m['factual_correctness']} | {m['traceability']} | {m['hallucination_resistance']} | "
                f"{m['access_control']} | {m['fabricated_citations']} | {m['overall']} | {m['seconds']} |"
            )
        lines += ["", "## Failed cases", ""]
        for k, m in out["results"].items():
            for c in m["cases"]:
                if not c["correct"]:
                    lines.append(
                        f"* {k}: `{c['id']}` expected {c['expected_tool'] or c['expect']}, got {c['tool'] or ('refusal' if c['refused'] else 'clarification / none')}"
                    )
        (d / "REPORT.md").write_text("\n".join(lines) + "\n")
    finally:
        proc.send_signal(signal.SIGINT)
        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            proc.kill()
        pgd = tmp / "s" / "pg"
        if (pgd / "postmaster.pid").exists():
            subprocess.run(["pg_ctl", "-D", str(pgd), "-m", "fast", "stop"], capture_output=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())

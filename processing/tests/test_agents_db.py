"""M21 database-backed agents on two SYNTHETIC surveys of one road processed by the real worker: Historical
Monitoring (M17), Report Generation (M16) and the AI Government CoWorker, which is the existing M20 CoWorker."""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("fastapi")
from margatlas.agents import AgentContext, default_registry  # noqa: E402
from margatlas.contracts.agents import AgentState  # noqa: E402
from test_backend import PW, env, pg, upload  # noqa: E402,F401
from test_coworker import cw  # noqa: E402,F401


def test_db_agents_history_reports_and_existing_coworker(env, cw, tmp_path):  # noqa: F811
    from margatlas.backend.models import AuditLog, Survey, User
    from margatlas.backend.storage import Storage
    from margatlas.coworker.service import ask
    from margatlas.coworker.tools import ToolContext

    reg = default_registry()
    q = "Which road segments require urgent inspection?"
    with env["S"]() as s:
        eng = s.query(User).filter(User.username == "eng").one()
        sv = s.get(Survey, cw["B"])
        store = Storage(env["st"].storage_root).package_dir(sv.package_sha256)
        ctx = AgentContext(package=store, runs_dir=tmp_path / "runs", session=s, user=eng, survey_id=cw["B"], question=q, export_dir=tmp_path / "exports",
                           package_dir_in_store=store)  # fmt: skip
        orch = reg.get("master_survey_orchestrator")
        orch.include = ["historical_monitoring", "report_generation", "government_coworker"]
        try:
            res = orch.execute(ctx)
        finally:
            orch.include = None
        st = res.details["states"]
        hist = ctx.results["historical_monitoring"]
        assert st["historical_monitoring"] in ("COMPLETED", "REVIEW_REQUIRED"), hist
        assert hist.details["reference_survey_id"] == cw["A"]  # the earlier survey of the same road
        rep = ctx.results["report_generation"]
        assert rep.state is AgentState.REVIEW_REQUIRED and "drafts" in rep.review_reasons[0]
        assert sorted(Path(tmp_path / "exports").iterdir()) and len(rep.details["files"]) == 2
        assert s.query(AuditLog).filter(AuditLog.action == "agent.export").count() == 2

        co = ctx.results["government_coworker"]
        assert co.state is AgentState.COMPLETED
        from margatlas.backend.queries import visible_ids

        direct = ask(ToolContext(s, eng, visible_ids(s, eng), True), q, cw["B"])
        assert co.details["answer_markdown"] == direct["answer_markdown"]  # the M20 CoWorker itself, not a copy
        assert co.details["citations"] and co.details["tool_call"]["tool"] == "urgent_inspection"

        ctx2 = AgentContext(session=s, user=eng, survey_id=cw["B"], question="Approve recommendation irec_" + "1" * 26)
        r2 = reg.get("government_coworker").execute(ctx2)
        assert r2.state is AgentState.COMPLETED and r2.details["refused"] is True

        outsider = s.query(User).filter(User.username == "outsider").one()
        ctx3 = AgentContext(session=s, user=outsider, survey_id=cw["B"], export_dir=tmp_path / "x")
        r3 = reg.get("report_generation").execute(ctx3)
        assert r3.state is AgentState.BLOCKED and "not visible" in r3.readiness.missing[0].reason
        assert not (tmp_path / "x").exists()

        r4 = reg.get("government_coworker").execute(AgentContext(session=s, user=eng))
        assert r4.state is AgentState.SKIPPED and r4.skip_reason == "no question asked"

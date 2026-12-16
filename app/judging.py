"""Apply rule judging to a finished run and recompute metrics (D4)."""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from .judges.rules import judge_case
from .models import EvalCase, Result, Run
from .runner import compute_metrics


def judge_run(session_factory: sessionmaker, run_id: int) -> dict:
    with session_factory() as session:
        run = session.get(Run, run_id)
        if run is None:
            raise ValueError(f"run not found: {run_id}")
        rows = session.scalars(select(Result).where(
            Result.run_id == run_id).order_by(Result.id)).all()
        cases = {c.id: c for c in session.scalars(select(EvalCase).where(
            EvalCase.dataset_id == run.dataset_id))}
        judged = 0
        for row in rows:
            if row.status not in ("completed", "pass", "fail"):
                continue  # error / pending stay as execution status
            case = cases.get(row.case_id)
            if case is None:
                continue
            verdict = judge_case(
                {"id": case.case_key, "suite": case.suite,
                 "input": case.input_json or {}, "expect": case.expect_json or {},
                 "tags": case.tags_json or []},
                row.output_json or {})
            attempts = (row.judge_json or {}).get("attempts")
            row.judge_json = {**verdict, "attempts": attempts,
                              "judged_at": datetime.now(timezone.utc).isoformat(),
                              "judge": "rules-v1"}
            row.status = "pass" if verdict["passed"] else "fail"
            row.failure_category = verdict["failure_category"]
            judged += 1
        session.flush()
        metrics = compute_metrics(session, run)
        # preserve runner duration across re-judging
        if (run.metrics_json or {}).get("duration_s") is not None:
            metrics["duration_s"] = run.metrics_json["duration_s"]
        if (run.metrics_json or {}).get("target_settings_applied"):
            metrics["target_settings_applied"] = \
                run.metrics_json["target_settings_applied"]
        run.metrics_json = metrics
        if metrics["errors"] and metrics["fail"]:
            run.status = "completed_with_errors"
        elif metrics["errors"]:
            run.status = "completed_with_errors"
        elif not metrics["pending"]:
            run.status = "completed"
        session.commit()
        failures = [{"case_id": r.case_key, "suite": r.suite,
                     "category": r.failure_category,
                     "failed_rules": (r.judge_json or {}).get("failed_rules", [])}
                    for r in rows if r.status == "fail"]
        return {"run_id": run.id, "name": run.name, "status": run.status,
                "judged": judged, "metrics": metrics, "failures": failures}

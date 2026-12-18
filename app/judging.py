"""Apply rule judging to a finished run and recompute metrics (D4)."""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from .judges.rules import JUDGE_VERSION, judge_case
from .snapshot import result_case_view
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
            EvalCase.dataset_id == run.dataset_id))} if run.dataset_id else {}
        has_snapshot = bool(run.snapshot_json)
        judged = 0
        for row in rows:
            if row.status not in ("completed", "pass", "fail"):
                continue  # error / pending stay as execution status
            view = result_case_view(row, cases.get(row.case_id), has_snapshot)
            verdict = judge_case(
                {"id": view["id"], "suite": view["suite"],
                 "input": view["input"], "expect": view["expect"],
                 "tags": view["tags"]},
                row.output_json or {})
            attempts = (row.judge_json or {}).get("attempts")
            # Re-judging appends a new determination; the previous verdict
            # is kept in history instead of being silently overwritten.
            history = list((row.judge_json or {}).get("history") or [])
            if (row.judge_json or {}).get("judged_at"):
                prev = {k: v for k, v in row.judge_json.items()
                        if k not in ("history", "attempts")}
                history.append(prev)
            row.judge_json = {**verdict, "attempts": attempts,
                              "judged_at": datetime.now(timezone.utc).isoformat(),
                              "judge": JUDGE_VERSION,
                              "expect_source": view["source"],
                              "history": history}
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
        run.gate_json = metrics.get("gate") or {}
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

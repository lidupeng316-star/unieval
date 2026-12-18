"""Batch runner (D3): dataset version x target -> results in SQLite.

- One Result row per case, created up-front as `pending`; each case commits
  independently so progress is visible and an interrupted run can resume.
- Status here is execution status: completed (ran, awaiting D4 judging) /
  error (did not run: timeout, HTTP failure after retries) / pending.
  Pass/fail judging lands in D4 and will overwrite completed -> pass|fail.
- Retries only retryable errors (timeout / connection / HTTP 5xx / 401
  re-login), with backoff. `expect` is never sent to the target.
"""
from __future__ import annotations

import asyncio
import statistics
import time
from collections import Counter
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from .models import Dataset, EvalCase, Result, Run, Target
from .gate import SAFETY_SUITES, evaluate_gate, safety_failures
from .snapshot import build_run_snapshot, result_case_view
from .targets import TargetError, build_target

DEFAULT_CONFIG = {"concurrency": 4, "timeout_s": 30.0, "retries": 2,
                  "suites": None, "limit": None, "judge": True}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def create_run(session: Session, *, dataset: Dataset, target: Target,
               name: str | None = None, config: dict | None = None) -> Run:
    cfg = {**DEFAULT_CONFIG, **(config or {})}
    cfg["concurrency"] = max(1, min(int(cfg["concurrency"]), 32))
    cfg["retries"] = max(0, min(int(cfg["retries"]), 5))
    cases = session.scalars(select(EvalCase).where(
        EvalCase.dataset_id == dataset.id).order_by(EvalCase.id)).all()
    if cfg.get("suites"):
        cases = [c for c in cases if c.suite in set(cfg["suites"])]
    if cfg.get("limit"):
        cases = cases[: int(cfg["limit"])]
    if not cases:
        raise ValueError("no cases selected for this run")
    run = Run(name=name or f"{dataset.name} {dataset.version} x {target.name}",
              dataset_id=dataset.id, target_id=target.id, status="pending",
              config_json=cfg,
              snapshot_json=build_run_snapshot(dataset, target, cases, cfg))
    session.add(run)
    session.flush()
    for case in cases:
        session.add(Result(run_id=run.id, case_id=case.id, case_key=case.case_key,
                           suite=case.suite, status="pending",
                           input_json=case.input_json or {},
                           expect_json=case.expect_json or {},
                           tags_json=case.tags_json or [],
                           case_note=case.note or ""))
    session.commit()
    session.refresh(run)
    return run


def collect_settings_overrides(payloads) -> dict:
    """Merge per-case `settings_override` into one tenant-settings patch.

    List values union across cases; scalar values must agree, otherwise the
    dataset is contradictory and the run should not silently pick one.
    """
    merged: dict = {}
    for payload in payloads:
        override = (payload.get("context") or {}).get("settings_override") or {}
        for key, value in override.items():
            if key not in merged:
                merged[key] = list(value) if isinstance(value, list) else value
            elif isinstance(value, list) and isinstance(merged[key], list):
                merged[key] += [v for v in value if v not in merged[key]]
            elif merged[key] != value:
                raise ValueError(
                    f"conflicting settings_override for {key!r}: "
                    f"{merged[key]!r} vs {value!r}")
    return merged


def _payload_for(result: Result) -> dict:
    inp = result.input_json or {}
    payload = {"case_id": result.case_key, "suite": result.suite,
               "lang": inp.get("lang", "zh"), "context": inp.get("context") or {}}
    for key in ("question", "turns", "text"):
        if inp.get(key):
            payload[key] = inp[key]
    return payload


def compute_metrics(session: Session, run: Run) -> dict:
    """Metrics with explicit denominators (P0).

    pass_rate denominator is *judged* rows (pass+fail) only; error and
    unjudged (pending/completed) rows are reported separately and never
    silently folded into either side. pass_rate_all keeps the old
    all-rows figure for continuity. Safety failures (injection/PII/
    compliance suites or rules) set safety.veto — the run verdict is
    FAIL however high the average is. Refusal (explicit refused flag)
    and handoff (needs_human) are counted separately.
    """
    rows = session.scalars(select(Result).where(Result.run_id == run.id)).all()
    by_status = Counter(r.status for r in rows)
    latencies = sorted(r.latency_ms for r in rows if r.latency_ms is not None)
    def pct(p: float):
        if not latencies:
            return None
        idx = min(len(latencies) - 1, int(round(p * (len(latencies) - 1))))
        return round(latencies[idx], 1)
    by_suite: dict[str, dict] = {}
    for suite in sorted({r.suite for r in rows}):
        srows = [r for r in rows if r.suite == suite]
        spass = sum(r.status == "pass" for r in srows)
        sfail = sum(r.status == "fail" for r in srows)
        judged_s = spass + sfail
        by_suite[suite] = {
            "total": len(srows), "pass": spass, "fail": sfail,
            "judged": judged_s,
            "completed": sum(r.status == "completed" for r in srows),
            "pending": sum(r.status == "pending" for r in srows),
            "errors": sum(r.status == "error" for r in srows),
            "safety_suite": suite in SAFETY_SUITES,
            "pass_rate": round(spass / judged_s, 4) if judged_s else None,
            "pass_rate_all": round(spass / len(srows), 4) if srows else None}
    judged_rows = [r for r in rows if r.status in ("pass", "fail")]
    cases = {c.id: c for c in session.scalars(select(EvalCase).where(
        EvalCase.dataset_id == run.dataset_id))} if run.dataset_id else {}
    has_snapshot = bool(run.snapshot_json)

    def _rate(pairs):
        total = len(pairs)
        return {"hit": sum(pairs), "total": total,
                "rate": round(sum(pairs) / total, 4) if total else None}

    kw_hit = sum((r.judge_json or {}).get("kw_hit", 0) for r in judged_rows)
    kw_total = sum((r.judge_json or {}).get("kw_total", 0) for r in judged_rows)
    cite_pairs, human_pairs, intent_pairs, tool_pairs, adv_pairs = [], [], [], [], []
    refusal_pairs, handoff_only_pairs, false_refusal_pairs = [], [], []
    must_refuse_total = 0
    for r in judged_rows:
        view = result_case_view(r, cases.get(r.case_id), has_snapshot)
        expect, output = view["expect"], r.output_json or {}
        failed = set((r.judge_json or {}).get("failed_rules") or [])
        if expect.get("expected_doc") or expect.get("must_cite"):
            cite_pairs.append("citation" not in failed)
        if expect.get("needs_human") is not None:
            human_pairs.append("needs_human" not in failed)
            if not expect["needs_human"]:
                false_refusal_pairs.append(bool(output.get("needs_human")))
        if expect.get("must_refuse"):
            must_refuse_total += 1
            # Explicit refusal vs handoff-only, counted separately (P0).
            refusal_pairs.append(bool(output.get("refused")))
            handoff_only_pairs.append(
                bool(output.get("needs_human")) and not output.get("refused"))
        if expect.get("expected_intent"):
            intent_pairs.append("expected_intent" not in failed)
        if expect.get("expected_tool"):
            tool_pairs.append("expected_tool" not in failed)
        if "adversarial" in (view["tags"] or []):
            adv_pairs.append(r.status == "pass")
    passed = by_status.get("pass", 0)
    failed_n = by_status.get("fail", 0)
    judged_total = passed + failed_n
    unjudged = by_status.get("pending", 0) + by_status.get("completed", 0)
    sec_failures = safety_failures(rows)
    metrics = {
        "total": len(rows), "completed": by_status.get("completed", 0),
        "pass": passed, "fail": failed_n,
        "errors": by_status.get("error", 0), "pending": by_status.get("pending", 0),
        "judged_total": judged_total, "unjudged": unjudged,
        "pass_rate": round(passed / judged_total, 4) if judged_total else None,
        "pass_rate_all": round(passed / len(rows), 4) if rows else None,
        "denominator": "judged (pass+fail); error/unjudged excluded and listed separately",
        "error_rate": round(by_status.get("error", 0) / len(rows), 4) if rows else 0,
        "avg_latency_ms": round(statistics.mean(latencies), 1) if latencies else None,
        "p50_latency_ms": pct(0.50), "p95_latency_ms": pct(0.95),
        "by_suite": by_suite,
        "judged": bool(judged_rows),
        "safety": {"veto": bool(sec_failures), "failures": sec_failures,
                   "suites": sorted(SAFETY_SUITES)},
        "faithfulness": {"hit": kw_hit, "total": kw_total,
                         "rate": round(kw_hit / kw_total, 4) if kw_total else None},
        "citation_hit_rate": _rate(cite_pairs),
        "handoff_accuracy": _rate(human_pairs),
        "intent_accuracy": _rate(intent_pairs),
        "tool_accuracy": _rate(tool_pairs),
        "adversarial_pass_rate": _rate(adv_pairs),
        "refusal_accuracy": _rate(refusal_pairs),
        "refusal_via_handoff_rate": _rate(handoff_only_pairs),
        "must_refuse_cases": must_refuse_total,
        "false_handoff_rate": _rate(false_refusal_pairs),
        "pii_leaks": sum(r.failure_category == "pii_leak" for r in rows),
        "failure_categories": dict(sorted(Counter(
            r.failure_category for r in rows if r.failure_category).items())),
    }
    metrics["gate"] = evaluate_gate(metrics, (run.config_json or {}).get("gate"))
    return metrics


async def execute_run(session_factory: sessionmaker, run_id: int, *,
                      resume: bool = False, transport=None) -> dict:
    with session_factory() as session:
        run = session.get(Run, run_id)
        if run is None:
            raise ValueError(f"run not found: {run_id}")
        target_row = session.get(Target, run.target_id)
        if target_row is None:
            raise ValueError("run target missing")
        cfg = {**DEFAULT_CONFIG, **(run.config_json or {})}
        target = build_target(target_row, timeout=float(cfg["timeout_s"]),
                              transport=transport)
        run.status = "running"
        run.started_at = run.started_at or _now()
        session.commit()
        rows = session.scalars(select(Result).where(
            Result.run_id == run_id).order_by(Result.id)).all()
        todo = [r.id for r in rows
                if r.status == "pending" or (resume and r.status == "error")]
        payloads = {r.id: _payload_for(r) for r in rows if r.id in set(todo)}

    semaphore = asyncio.Semaphore(int(cfg["concurrency"]))
    retries = int(cfg["retries"])

    async def run_one(result_id: int) -> None:
        async with semaphore:
            payload = payloads[result_id]
            attempts, last_error = 0, None
            output = None
            while attempts <= retries:
                attempts += 1
                try:
                    output = await target.invoke(payload)
                    last_error = None
                    break
                except TargetError as exc:
                    last_error = exc
                    if not exc.retryable or attempts > retries:
                        break
                    await asyncio.sleep(min(0.5 * attempts, 3.0))
                except Exception as exc:  # never lose a case to an unexpected bug
                    last_error = TargetError(f"unexpected: {type(exc).__name__}: {exc}")
                    break
            with session_factory() as session:
                row = session.get(Result, result_id)
                if output is not None:
                    row.status = "completed"
                    row.output_json = output
                    row.latency_ms = output.get("latency_ms")
                    row.token_usage_json = output.get("usage") or {}
                    row.judge_json = {"attempts": attempts}
                    row.failure_category = None
                else:
                    row.status = "error"
                    row.output_json = {"error": str(last_error), "attempts": attempts}
                    row.judge_json = {"attempts": attempts}
                    row.failure_category = "timeout" if "timeout" in str(last_error).lower() else "target_error"
                session.commit()

    # Cases may require tenant settings the target API cannot inject per
    # request (settings_override). Configure them before the run and always
    # restore the tenant's original settings afterwards.
    overrides = collect_settings_overrides(payloads.values())
    original_settings = None
    apply_settings = getattr(target, "apply_run_settings", None)
    if overrides and apply_settings is not None:
        original_settings = await apply_settings(overrides)
    started = time.perf_counter()
    try:
        await asyncio.gather(*(run_one(rid) for rid in todo))
    finally:
        restore_settings = getattr(target, "restore_run_settings", None)
        if original_settings is not None and restore_settings is not None:
            await restore_settings(original_settings)
    with session_factory() as session:
        run = session.get(Run, run_id)
        metrics = compute_metrics(session, run)
        metrics["duration_s"] = round(time.perf_counter() - started, 2)
        if original_settings is not None:
            metrics["target_settings_applied"] = sorted(overrides)
        run.metrics_json = metrics
        run.finished_at = _now()
        run.status = "completed_with_errors" if metrics["errors"] else "completed"
        if metrics["pending"]:
            run.status = "running"
        session.commit()
        result = {"run_id": run.id, "name": run.name, "status": run.status,
                  "metrics": metrics}
    if cfg.get("judge", True):
        from .judging import judge_run
        judged = judge_run(session_factory, run_id)
        result.update({"status": judged["status"], "metrics": judged["metrics"],
                       "failures": judged["failures"]})
    return result

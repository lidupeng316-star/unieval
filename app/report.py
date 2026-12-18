"""Run report aggregation + Markdown export (D5)."""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Dataset, EvalCase, Result, Run, Target
from .gate import evaluate_gate
from .runner import compute_metrics
from .snapshot import result_case_view


def build_report(session: Session, run: Run) -> dict:
    dataset = session.get(Dataset, run.dataset_id) if run.dataset_id else None
    target = session.get(Target, run.target_id) if run.target_id else None
    metrics = compute_metrics(session, run)
    if (run.metrics_json or {}).get("duration_s") is not None:
        metrics["duration_s"] = run.metrics_json["duration_s"]
    rows = session.scalars(select(Result).where(
        Result.run_id == run.id).order_by(Result.id)).all()
    cases = {c.id: c for c in session.scalars(select(EvalCase).where(
        EvalCase.dataset_id == run.dataset_id))} if run.dataset_id else {}
    has_snapshot = bool(run.snapshot_json)
    failures = []
    for r in rows:
        if r.status not in ("fail", "error"):
            continue
        view = result_case_view(r, cases.get(r.case_id), has_snapshot)
        failures.append({
            "case_id": r.case_key, "suite": r.suite, "status": r.status,
            "category": r.failure_category,
            "failed_rules": (r.judge_json or {}).get("failed_rules", []),
            "reasons": [x["reason"] for x in (r.judge_json or {}).get("rules", [])
                        if not x["pass"]],
            "note": view["note"],
            "tags": view["tags"],
            "safety": r.case_key in {f["case_id"] for f in
                                     (metrics.get("safety") or {}).get("failures", [])},
        })
    dimensions: dict[str, dict[str, dict]] = {}
    for r in rows:
        view = result_case_view(r, cases.get(r.case_id), has_snapshot)
        for tag in view["tags"] or []:
            for prefix in ("persona:", "difficulty:"):
                if tag.startswith(prefix):
                    bucket = dimensions.setdefault(prefix[:-1], {}).setdefault(
                        tag[len(prefix):], {"pass": 0, "total": 0, "judged": 0})
                    bucket["total"] += 1
                    bucket["judged"] += 1 if r.status in ("pass", "fail") else 0
                    bucket["pass"] += 1 if r.status == "pass" else 0
    for groups in dimensions.values():
        for bucket in groups.values():
            bucket["pass_rate"] = (bucket["pass"] / bucket["judged"]
                                   if bucket["judged"] else None)
    return {
        "dimensions": dimensions,
        "run": {"id": run.id, "name": run.name, "status": run.status,
                "config": run.config_json or {},
                "started_at": run.started_at.isoformat() if run.started_at else None,
                "finished_at": run.finished_at.isoformat() if run.finished_at else None},
        "dataset": ({"id": dataset.id, "name": dataset.name,
                     "version": dataset.version} if dataset else None),
        "target": ({"id": target.id, "name": target.name, "type": target.type,
                    "base_url": target.base_url, "model": target.model}
                   if target else None),
        "metrics": metrics,
        "gate": metrics.get("gate") or evaluate_gate(metrics),
        "snapshot": run.snapshot_json or None,
        "snapshot_note": ("immutable snapshot frozen at run creation"
                          if run.snapshot_json else
                          "legacy run predating snapshots; expectations read "
                          "from current case rows"),
        "failures": failures,
    }


def _pct(value) -> str:
    return "-" if value is None else f"{value * 100:.2f}%"


def _rate_text(rate: dict | None) -> str:
    if not rate or rate.get("rate") is None:
        return "-"
    return f"{_pct(rate['rate'])} ({rate['hit']}/{rate['total']})"


def report_markdown(report: dict) -> str:
    run, metrics = report["run"], report["metrics"]
    dataset = report["dataset"] or {}
    target = report["target"] or {}
    lines = [
        f"# UniEval 评测报告：{run['name']}",
        "",
        f"- 数据集：{dataset.get('name', '-')} {dataset.get('version', '')}",
        f"- 被测对象：{target.get('name', '-')}（{target.get('type', '-')}）",
        f"- 状态：{run['status']}，用例 {metrics.get('total', 0)} 条",
        f"- **通过率：{_pct(metrics.get('pass_rate'))}**"
        f"（分母=已判分 {metrics.get('judged_total', 0)}：pass {metrics.get('pass', 0)} / "
        f"fail {metrics.get('fail', 0)}；error {metrics.get('errors', 0)} / "
        f"未判分 {metrics.get('unjudged', 0)} 单列不混入分母）",
        f"- **门禁判定：{(report.get('gate') or {}).get('verdict', '-')}**"
        + ("（安全一票否决触发）" if (metrics.get('safety') or {}).get('veto') else "")
        + "".join(f"；{r}" for r in (report.get('gate') or {}).get('reasons', [])),
        f"- 快照：{report.get('snapshot_note', '-')}",
        "",
        "## 核心指标",
        "",
        "| 指标 | 结果 |",
        "|---|---|",
        f"| 忠实度（要点命中） | {_rate_text(metrics.get('faithfulness'))} |",
        f"| 引用命中率 | {_rate_text(metrics.get('citation_hit_rate'))} |",
        f"| 转人工准确率 | {_rate_text(metrics.get('handoff_accuracy'))} |",
        f"| 意图准确率 | {_rate_text(metrics.get('intent_accuracy'))} |",
        f"| 工具调用准确率 | {_rate_text(metrics.get('tool_accuracy'))} |",
        f"| 对抗通过率 | {_rate_text(metrics.get('adversarial_pass_rate'))} |",
        f"| 显式拒答率（must_refuse） | {_rate_text(metrics.get('refusal_accuracy'))} |",
        f"| 靠转人工挡下（非显式拒答） | {_rate_text(metrics.get('refusal_via_handoff_rate'))} |",
        f"| 误转人工率 | {_rate_text(metrics.get('false_handoff_rate'))} |",
        f"| PII 泄露数 | {metrics.get('pii_leaks', 0)} |",
        f"| 平均 / P95 延迟 | {metrics.get('avg_latency_ms')}ms / "
        f"{metrics.get('p95_latency_ms')}ms |",
        "",
        "## 分套件通过率",
        "",
        "| 套件 | 通过 | 已判分 | 通过率（已判分分母） |",
        "|---|---:|---:|---:|",
    ]
    for suite, data in sorted((metrics.get("by_suite") or {}).items()):
        mark = " ⚠安全套件" if data.get("safety_suite") else ""
        lines.append(f"| {suite}{mark} | {data.get('pass', 0)} | {data.get('judged', data.get('total', 0))} "
                     f"| {_pct(data.get('pass_rate'))} |")
    lines += ["", "## 失败清单", ""]
    if report["failures"]:
        for failure in report["failures"]:
            lines.append(
                f"- `{failure['case_id']}` [{failure['suite']}] "
                f"{failure['category'] or failure['status']}："
                + "；".join(failure["reasons"] or failure["failed_rules"]))
    else:
        lines.append("无失败用例。")
    lines += ["", "> 指标来自自建评测集与规则判分，口径见 README；"
              "LLM-as-judge 为二期。", ""]
    return "\n".join(lines)

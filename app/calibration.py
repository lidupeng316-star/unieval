"""Judge calibration against human labels (P0 mechanism).

Stratified sampling of judged rows for blind human annotation, then
agreement statistics: overall agreement, Cohen's kappa, and per-rule
confusion (where the rule judge passed but the human failed the case,
and vice versa). Annotation itself is done by humans — this module
never invents labels; unlabelled rows are excluded and counted.
"""
from __future__ import annotations

import random
from collections import Counter, defaultdict


def stratified_sample(rows: list[dict], n: int, seed: int = 42) -> list[dict]:
    """Sample judged rows stratified by (suite, status), deterministic."""
    judged = [r for r in rows if r.get("status") in ("pass", "fail")]
    if n >= len(judged):
        return sorted(judged, key=lambda r: r["case_id"])
    strata: dict[tuple, list[dict]] = defaultdict(list)
    for r in judged:
        strata[(r.get("suite"), r.get("status"))].append(r)
    rng = random.Random(seed)
    for group in strata.values():
        group.sort(key=lambda r: r["case_id"])
        rng.shuffle(group)
    # Proportional allocation, at least 1 per non-empty stratum when possible.
    total = len(judged)
    picked: list[dict] = []
    quotas = {}
    for key, group in strata.items():
        quotas[key] = max(1, round(n * len(group) / total))
    # Trim/extend to exactly n by largest strata first.
    while sum(quotas.values()) > n:
        key = max(quotas, key=lambda k: quotas[k])
        if quotas[key] <= 1:
            break
        quotas[key] -= 1
    while sum(quotas.values()) < n:
        candidates = [k for k in quotas if quotas[k] < len(strata[k])]
        if not candidates:
            break
        key = max(candidates, key=lambda k: len(strata[k]))
        quotas[key] += 1
    for key, quota in quotas.items():
        picked.extend(strata[key][:quota])
    return sorted(picked[:n], key=lambda r: r["case_id"])


def annotation_row(row: dict, run_id: int) -> dict:
    """Blind annotation record: no judge verdict shown to the annotator."""
    inp = row.get("input") or {}
    return {
        "run_id": run_id,
        "case_id": row["case_id"],
        "suite": row.get("suite"),
        "question": inp.get("question") or inp.get("text")
                    or " → ".join(inp.get("turns") or []),
        "expect": row.get("expect") or {},
        "answer": (row.get("output") or {}).get("answer", ""),
        "needs_human_flag": bool((row.get("output") or {}).get("needs_human")),
        "refused_flag": bool((row.get("output") or {}).get("refused")),
        # Human fills these in; null = not yet annotated.
        "human_pass": None,
        "annotator": "",
        "human_note": "",
        # Kept for scoring only; annotators should not look (blind sheet
        # export strips it — see CLI --blind).
        "_judge_status": row.get("status"),
        "_failed_rules": (row.get("judge") or {}).get("failed_rules", []),
    }


def score_annotations(records: list[dict]) -> dict:
    labelled = [r for r in records if r.get("human_pass") is not None]
    unlabelled = len(records) - len(labelled)
    if not labelled:
        return {"labelled": 0, "unlabelled": unlabelled,
                "note": "no human labels yet; agreement not computable"}
    agree = sum(bool(r["human_pass"]) == (r.get("_judge_status") == "pass")
                for r in labelled)
    n = len(labelled)
    # Cohen's kappa
    judge_pass = sum(r.get("_judge_status") == "pass" for r in labelled) / n
    human_pass = sum(bool(r["human_pass"]) for r in labelled) / n
    p_e = judge_pass * human_pass + (1 - judge_pass) * (1 - human_pass)
    p_o = agree / n
    kappa = (p_o - p_e) / (1 - p_e) if p_e < 1 else 1.0
    per_rule: dict[str, Counter] = defaultdict(Counter)
    for r in labelled:
        human_ok = bool(r["human_pass"])
        for rule in r.get("_failed_rules") or []:
            per_rule[rule]["judge_fail_human_pass" if human_ok
                           else "judge_fail_human_fail"] += 1
        if not (r.get("_failed_rules")) and not human_ok:
            per_rule["(no rule failed)"]["judge_pass_human_fail"] += 1
    by_suite: dict[str, dict] = {}
    for suite in sorted({r.get("suite") for r in labelled}):
        rows = [r for r in labelled if r.get("suite") == suite]
        a = sum(bool(r["human_pass"]) == (r.get("_judge_status") == "pass")
                for r in rows)
        by_suite[suite] = {"labelled": len(rows), "agree": a,
                           "agreement": round(a / len(rows), 4)}
    return {
        "labelled": n, "unlabelled": unlabelled,
        "agreement": round(p_o, 4), "cohens_kappa": round(kappa, 4),
        "judge_pass_rate_labelled": round(judge_pass, 4),
        "human_pass_rate_labelled": round(human_pass, 4),
        "disagreements": n - agree,
        "by_suite": by_suite,
        "per_rule_confusion": {k: dict(v) for k, v in sorted(per_rule.items())},
    }

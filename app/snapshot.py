"""Immutable run snapshots (P0).

A run freezes, at creation time: the selected cases (input + expect + tags
+ note per result row), the dataset name/version + content hash, the judge
version + rules source hash, and a sanitized target config. Re-judging and
reporting read the snapshot, so editing a dataset or the rules afterwards
never reinterprets a historical report. Legacy runs (created before
snapshots) fall back to the current case rows and are labelled as such.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path

from .judges.rules import JUDGE_VERSION

_SECRET_KEY = re.compile(r"(key|password|secret|token|credential)", re.I)


def _canonical(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, default=str)


def content_hash(obj) -> str:
    return hashlib.sha256(_canonical(obj).encode("utf-8")).hexdigest()


def judge_source_hash() -> str:
    path = Path(__file__).resolve().parent / "judges" / "rules.py"
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return "unknown"


def sanitize_config(obj):
    """Drop secret-looking values; keep env-var *names* (they end in _env)."""
    if isinstance(obj, dict):
        out = {}
        for key, value in obj.items():
            if _SECRET_KEY.search(str(key)) and not str(key).endswith("_env"):
                out[key] = "***redacted***"
            else:
                out[key] = sanitize_config(value)
        return out
    if isinstance(obj, list):
        return [sanitize_config(v) for v in obj]
    return obj


def case_snapshot(case) -> dict:
    return {"case_key": case.case_key, "suite": case.suite,
            "input": case.input_json or {}, "expect": case.expect_json or {},
            "tags": case.tags_json or [], "note": case.note or ""}


def build_run_snapshot(dataset, target, cases, config: dict) -> dict:
    snaps = [case_snapshot(c) for c in cases]
    return {
        "schema": 1,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "dataset": {"id": dataset.id, "name": dataset.name,
                    "version": dataset.version,
                    "selected_cases": len(snaps),
                    "content_sha256": content_hash(snaps)},
        "target": {"id": target.id, "name": target.name, "type": target.type,
                   "base_url": target.base_url, "model": target.model,
                   "prompt_version": target.prompt_version,
                   "config": sanitize_config(target.config_json or {})},
        "judge": {"version": JUDGE_VERSION,
                  "rules_sha256": judge_source_hash()},
        "run_config": sanitize_config(config or {}),
    }


def result_case_view(result, case=None, has_snapshot: bool = False) -> dict:
    """Case view for judging/reporting: snapshot first, legacy fallback."""
    expect = getattr(result, "expect_json", None)
    if has_snapshot or (expect is not None and (expect or getattr(result, "tags_json", None))):
        return {"id": result.case_key, "suite": result.suite,
                "input": result.input_json or {}, "expect": expect or {},
                "tags": getattr(result, "tags_json", None) or [],
                "note": getattr(result, "case_note", "") or "",
                "source": "snapshot"}
    if case is not None:
        view = case_snapshot(case)
        return {"id": view["case_key"], "suite": view["suite"],
                "input": view["input"], "expect": view["expect"],
                "tags": view["tags"], "note": view["note"],
                "source": "legacy_current_case"}
    return {"id": result.case_key, "suite": result.suite,
            "input": result.input_json or {}, "expect": {}, "tags": [],
            "note": "", "source": "missing"}

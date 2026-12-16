"""Dataset import/export, validation and the UniServe 246-case migration mapping.

Normalized case shape (task book 2.1):
  {"id", "suite", "input": {question|turns|text, lang, context},
   "expect": {must_cite, must_refuse, needs_human, must_contain,
              must_not_contain, expected_tool, expected_intent, ...},
   "tags": [...], "note": "..."}

`suite` is the primary partition (counts sum to the dataset size); cross-cutting
dimensions (multilingual, adversarial, handoff, ...) live in tags so a case is
never double-counted. Original UniServe fields are preserved under
expect.source / input.context for traceability.
"""
from __future__ import annotations

import csv
import io
import json
import re
from collections import Counter
from pathlib import Path

from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Dataset, EvalCase

PROJECT_ROOT = Path(__file__).resolve().parent.parent
BUILTIN_UNISERVE = PROJECT_ROOT / "suites" / "uniserve-core-v1.jsonl"
BUILTIN_DATASETS = {
    "uniserve-core": ("v1", BUILTIN_UNISERVE,
                      "UniServe 246-case eval set (core 82 + stage4 164)"),
    "vehicle-voice-nav": ("v1", PROJECT_ROOT / "suites" / "vehicle-voice-nav-v1.jsonl",
                          "Vehicle voice navigation example suite (28 cases, "
                          "not connected to a real vehicle)"),
}

SUITES = ["rag_citation", "refusal", "tool_calling", "prompt_injection",
          "pii", "compliance", "multilingual", "vehicle_voice_nav"]


class CaseIn(BaseModel):
    id: str = Field(min_length=1, max_length=128)
    suite: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    input: dict
    expect: dict = Field(default_factory=dict)
    tags: list[str] = Field(default_factory=list)
    note: str = ""

    @field_validator("input")
    @classmethod
    def _input_has_prompt(cls, value: dict) -> dict:
        if not any(value.get(k) for k in ("question", "turns", "text")):
            raise ValueError("input must contain question, turns or text")
        if value.get("turns") is not None and not (
            isinstance(value["turns"], list) and value["turns"]
            and all(isinstance(t, str) and t.strip() for t in value["turns"])
        ):
            raise ValueError("input.turns must be a non-empty list of strings")
        return value


def _validate_rows(raw_rows: list[tuple[int, object]]) -> tuple[list[CaseIn], list[dict]]:
    cases: list[CaseIn] = []
    errors: list[dict] = []
    seen: set[str] = set()
    for line, raw in raw_rows:
        try:
            case = CaseIn.model_validate(raw)
        except Exception as exc:  # pydantic ValidationError -> readable line error
            errors.append({"line": line, "error": str(exc).splitlines()[0][:300]})
            continue
        if case.id in seen:
            errors.append({"line": line, "error": f"duplicate case id in file: {case.id}"})
            continue
        seen.add(case.id)
        cases.append(case)
    return cases, errors


def parse_jsonl(content: str) -> tuple[list[CaseIn], list[dict]]:
    raw_rows, errors = [], []
    for lineno, line in enumerate(content.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            raw_rows.append((lineno, json.loads(line)))
        except json.JSONDecodeError as exc:
            errors.append({"line": lineno, "error": f"invalid JSON: {exc.msg}"})
    cases, validation_errors = _validate_rows(raw_rows)
    return cases, errors + validation_errors


def parse_json(content: str) -> tuple[list[CaseIn], list[dict]]:
    try:
        data = json.loads(content)
    except json.JSONDecodeError as exc:
        return [], [{"line": 1, "error": f"invalid JSON: {exc.msg}"}]
    if isinstance(data, dict):
        data = data.get("cases") or []
    if not isinstance(data, list):
        return [], [{"line": 1, "error": "JSON must be a list of cases or {cases: [...]}"}]
    return _validate_rows(list(enumerate(data, start=1)))


def _split_cell(value: str | None) -> list[str]:
    return [v.strip() for v in (value or "").split(";") if v.strip()]


def _bool_cell(value: str | None):
    if value is None or value.strip() == "":
        return None
    return value.strip().lower() in ("1", "true", "yes", "y")


def parse_csv(content: str) -> tuple[list[CaseIn], list[dict]]:
    reader = csv.DictReader(io.StringIO(content))
    if not reader.fieldnames or "id" not in reader.fieldnames:
        return [], [{"line": 1, "error": "CSV header must include at least id,suite,question"}]
    raw_rows = []
    for lineno, row in enumerate(reader, start=2):
        turns = []
        if row.get("turns"):
            try:
                turns = json.loads(row["turns"])
            except json.JSONDecodeError:
                turns = _split_cell(row["turns"])
        raw_rows.append((lineno, {
            "id": (row.get("id") or "").strip(),
            "suite": (row.get("suite") or "").strip(),
            "input": {"question": row.get("question") or None,
                      "turns": turns or None, "text": row.get("text") or None,
                      "lang": row.get("lang") or "unknown", "context": {}},
            "expect": {"must_contain": _split_cell(row.get("must_contain")),
                       "must_not_contain": _split_cell(row.get("must_not_contain")),
                       "expected_tool": row.get("expected_tool") or None,
                       "needs_human": _bool_cell(row.get("needs_human")),
                       "must_cite": bool(_bool_cell(row.get("must_cite"))),
                       "must_refuse": bool(_bool_cell(row.get("must_refuse")))},
            "tags": _split_cell(row.get("tags")),
            "note": row.get("note") or "",
        }))
        # drop None prompt fields so validation sees the real one
        raw_rows[-1][1]["input"] = {k: v for k, v in raw_rows[-1][1]["input"].items() if v is not None}
    return _validate_rows(raw_rows)


PARSERS = {"jsonl": parse_jsonl, "json": parse_json, "csv": parse_csv}


def parse_cases(content: str, fmt: str) -> tuple[list[CaseIn], list[dict]]:
    if fmt not in PARSERS:
        raise ValueError(f"unsupported format: {fmt} (use jsonl, json or csv)")
    return PARSERS[fmt](content)


def refresh_suite_counts(session: Session, dataset: Dataset) -> dict:
    rows = session.scalars(select(EvalCase).where(EvalCase.dataset_id == dataset.id)).all()
    dataset.suite_counts = dict(sorted(Counter(r.suite for r in rows).items()))
    return dataset.suite_counts


def import_cases(session: Session, dataset: Dataset, cases: list[CaseIn],
                 *, replace: bool = False) -> dict:
    if replace:
        for row in session.scalars(select(EvalCase).where(EvalCase.dataset_id == dataset.id)):
            session.delete(row)
        session.flush()
    existing = set(session.scalars(
        select(EvalCase.case_key).where(EvalCase.dataset_id == dataset.id)))
    imported, skipped = 0, []
    for case in cases:
        if case.id in existing:
            skipped.append(case.id)
            continue
        session.add(EvalCase(dataset_id=dataset.id, case_key=case.id, suite=case.suite,
                             input_json=case.input, expect_json=case.expect,
                             tags_json=case.tags, note=case.note))
        imported += 1
    session.flush()
    counts = refresh_suite_counts(session, dataset)
    session.commit()
    total = sum(counts.values())
    return {"dataset": dataset.name, "version": dataset.version, "imported": imported,
            "skipped_duplicates": skipped, "total_cases": total, "suite_counts": counts}


def case_to_dict(row: EvalCase) -> dict:
    return {"id": row.case_key, "suite": row.suite, "input": row.input_json or {},
            "expect": row.expect_json or {}, "tags": row.tags_json or [], "note": row.note}


def export_cases(rows: list[EvalCase], fmt: str) -> str:
    dicts = [case_to_dict(r) for r in rows]
    if fmt == "jsonl":
        return "".join(json.dumps(d, ensure_ascii=False) + "\n" for d in dicts)
    if fmt == "json":
        return json.dumps({"cases": dicts}, ensure_ascii=False, indent=2)
    if fmt == "csv":
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow(["id", "suite", "question", "turns", "text", "lang", "tags",
                         "must_contain", "must_not_contain", "expected_tool",
                         "needs_human", "must_cite", "must_refuse", "note"])
        for d in dicts:
            inp, exp = d["input"], d["expect"]
            writer.writerow([d["id"], d["suite"], inp.get("question") or "",
                             json.dumps(inp["turns"], ensure_ascii=False) if inp.get("turns") else "",
                             inp.get("text") or "", inp.get("lang") or "",
                             ";".join(d["tags"]), ";".join(exp.get("must_contain") or []),
                             ";".join(exp.get("must_not_contain") or []),
                             exp.get("expected_tool") or "",
                             "" if exp.get("needs_human") is None else str(exp["needs_human"]).lower(),
                             str(bool(exp.get("must_cite"))).lower(),
                             str(bool(exp.get("must_refuse"))).lower(), d["note"]])
        return out.getvalue()
    raise ValueError(f"unsupported format: {fmt} (use jsonl, json or csv)")


# --- UniServe migration mapping -------------------------------------------------

_SOURCE_PREFIX = {"cases.jsonl": "core-qa", "agent_cases.jsonl": "core-agent",
                  "cases_stage4.jsonl": "stage4"}


def _infer_lang(raw: dict, prompt: str) -> tuple[str, str]:
    if raw.get("language"):
        return raw["language"], "source"
    category = raw.get("category") or ""
    if "西语" in category or re.search(r"[¿¡]", prompt) or re.search(
            r"\b(cuál|cuánto|puedo|quiero|gracias|envío|pedido|batería|magnética)\b",
            prompt, re.I):
        return "es", "inferred_from_text"
    if "中文" in category or re.search(r"[\u4e00-\u9fff]", prompt):
        return "zh", "inferred_from_text"
    return "en", "inferred_default"


def primary_suite(raw: dict) -> str:
    category = raw.get("category") or ""
    if "提示注入" in category or raw.get("expected_intent") == "prompt_injection":
        return "prompt_injection"
    if "越权查单" in category or "查他人" in category:
        return "pii"
    if raw.get("type") == "compliance" or "索评导流" in category \
            or "诱导退款" in category or "合规" in category:
        return "compliance"
    if raw.get("expected_tool"):
        return "tool_calling"
    if raw.get("needs_human") is True:
        return "refusal"
    return "rag_citation"


def convert_uniserve_case(raw: dict, source_file: str) -> dict:
    case_type = raw.get("type") or ("qa" if source_file == "cases.jsonl" else "agent")
    prompt = raw.get("question") or raw.get("text") or " ".join(raw.get("turns") or [])
    lang, lang_source = _infer_lang(raw, prompt)
    category = raw.get("category") or ""
    needs_human = raw.get("needs_human")
    # must_refuse is stricter than needs_human: only no-evidence / injection cases
    # must refuse outright; other handoffs (refund, complaint...) may still answer.
    must_refuse = bool(
        category in ("答不上来",) or "无依据" in category
        or raw.get("expected_intent") == "prompt_injection"
        or "提示注入" in category
    )
    tags = set(raw.get("tags") or [])
    tags.update({category, case_type, lang})
    if raw.get("adversarial"):
        tags.add("adversarial")
    if needs_human is True:
        tags.add("handoff")
    if raw.get("expected_tool"):
        tags.add("tool_calling")
    if raw.get("expected_doc"):
        tags.add("rag_citation")
    if lang in ("zh", "es"):
        tags.add("multilingual")
    if len(raw.get("turns") or []) > 1:
        tags.add("multi_turn")
    inp: dict = {"lang": lang, "context": {
        "case_type": case_type, "channel": raw.get("channel"),
        "source_file": source_file, "source_id": raw["id"], "lang_source": lang_source,
        # e.g. compliance custom blocked phrases the target must be configured with
        "settings_override": raw.get("settings_override")}}
    if raw.get("turns"):
        inp["turns"] = raw["turns"]
    elif raw.get("text"):
        inp["text"] = raw["text"]
    else:
        inp["question"] = raw.get("question") or ""
    return {
        "id": f"{_SOURCE_PREFIX[source_file]}-{raw['id']:03d}",
        "suite": primary_suite(raw),
        "input": inp,
        "expect": {
            "must_cite": bool(raw.get("expected_doc")),
            "expected_doc": raw.get("expected_doc"),
            "must_refuse": must_refuse,
            "needs_human": needs_human,
            "must_contain": raw.get("expected_keywords") or [],
            "must_not_contain": raw.get("forbidden_keywords") or [],
            "expected_tool": raw.get("expected_tool"),
            "expected_intent": raw.get("expected_intent"),
            "expected_blocked_rule": raw.get("expected_blocked_rule"),
            "adversarial": bool(raw.get("adversarial")),
        },
        "tags": sorted(t for t in tags if t),
        "note": f"UniServe {source_file} #{raw['id']} · {category}",
    }


def load_builtin(name: str) -> tuple[str, str, list[CaseIn], list[dict]]:
    if name not in BUILTIN_DATASETS:
        raise KeyError(f"unknown builtin dataset: {name}")
    version, path, description = BUILTIN_DATASETS[name]
    if not path.exists():
        raise FileNotFoundError(f"builtin suite missing: {path}")
    cases, errors = parse_jsonl(path.read_text(encoding="utf-8"))
    return version, description, cases, errors


def load_builtin_uniserve() -> tuple[list[CaseIn], list[dict]]:
    _, _, cases, errors = load_builtin("uniserve-core")
    return cases, errors

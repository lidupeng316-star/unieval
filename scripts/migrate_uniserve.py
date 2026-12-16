"""Regenerate suites/uniserve-core-v1.jsonl from a UniServe checkout.

Usage: python scripts/migrate_uniserve.py --source /path/to/uniserve/eval
Source files: cases.jsonl (50) + agent_cases.jsonl (32) + cases_stage4.jsonl (164) = 246.
Writes the normalized JSONL plus a manifest with source hashes and counts.
"""
import argparse
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.datasets import convert_uniserve_case  # noqa: E402

SOURCE_FILES = ["cases.jsonl", "agent_cases.jsonl", "cases_stage4.jsonl"]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", required=True, help="UniServe eval/ directory")
    parser.add_argument("--out", default="suites/uniserve-core-v1.jsonl")
    args = parser.parse_args()
    source = Path(args.source).expanduser()
    converted, manifest_sources = [], []
    for name in SOURCE_FILES:
        path = source / name
        raw_bytes = path.read_bytes()
        rows = [json.loads(l) for l in raw_bytes.decode("utf-8").splitlines() if l.strip()]
        converted.extend(convert_uniserve_case(r, name) for r in rows)
        manifest_sources.append({"file": name, "cases": len(rows),
                                 "sha256": hashlib.sha256(raw_bytes).hexdigest()})
    assert len(converted) == 246, f"expected 246 cases, got {len(converted)}"
    assert len({c["id"] for c in converted}) == 246, "duplicate converted ids"
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("".join(json.dumps(c, ensure_ascii=False) + "\n" for c in converted),
                   encoding="utf-8")
    tag_counts = Counter(t for c in converted for t in c["tags"])
    manifest = {
        "dataset": "uniserve-core", "version": "v1", "total_cases": len(converted),
        "source_repo": "github.com/lidupeng316-star/uniserve",
        "sources": manifest_sources,
        "suite_counts_primary_partition": dict(sorted(Counter(c["suite"] for c in converted).items())),
        "dimension_tag_counts_overlapping": {
            k: tag_counts[k] for k in
            ("rag_citation", "handoff", "tool_calling", "multilingual", "adversarial", "multi_turn")
            if k in tag_counts},
        "language_counts": dict(sorted(Counter(c["input"]["lang"] for c in converted).items())),
        "notes": [
            "suite is the primary partition (sums to 246); multilingual/adversarial/handoff are cross-cutting tags",
            "needs_human (handoff) is preserved separately from must_refuse (no-evidence / injection only)",
            "core 82 cases have no source language field; lang inferred and marked input.context.lang_source",
            "compliance cases check outbound text (expected_blocked_rule), not a chat answer",
        ],
    }
    manifest_path = out.with_suffix(".manifest.json")
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    print(f"wrote {out} and {manifest_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

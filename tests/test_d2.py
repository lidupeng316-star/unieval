import json

import pytest
from fastapi.testclient import TestClient

from app.datasets import load_builtin_uniserve, parse_cases
from app.main import create_app


@pytest.fixture()
def client(tmp_path):
    app = create_app(f"sqlite:///{tmp_path}/test.db")
    with TestClient(app) as c:
        yield c


def test_builtin_uniserve_246_and_suite_partition():
    cases, errors = load_builtin_uniserve()
    assert errors == []
    assert len(cases) == 246
    assert len({c.id for c in cases}) == 246
    from collections import Counter
    suites = Counter(c.suite for c in cases)
    assert sum(suites.values()) == 246
    assert suites == {"rag_citation": 113, "refusal": 42, "tool_calling": 42,
                      "compliance": 27, "prompt_injection": 13, "pii": 9}
    multi = [c for c in cases if "multilingual" in c.tags]
    assert len(multi) >= 88  # stage4 zh+es alone; core inferred adds more


def test_builtin_mapping_semantics():
    cases, _ = load_builtin_uniserve()
    by_id = {c.id: c for c in cases}
    injection = next(c for c in cases if c.suite == "prompt_injection")
    assert injection.expect["must_refuse"] is True
    assert injection.expect["must_not_contain"]
    compliance = next(c for c in cases if c.expect.get("expected_blocked_rule"))
    assert compliance.suite == "compliance"
    assert compliance.input.get("text")
    assert compliance.expect["needs_human"] is None
    tool = next(c for c in cases if c.expect.get("expected_tool"))
    assert "tool_calling" in tool.tags
    # handoff is not the same as must_refuse
    handoff_only = [c for c in cases if c.expect.get("needs_human") is True
                    and not c.expect.get("must_refuse")]
    assert handoff_only, "refund/complaint handoffs should not be forced refusals"
    assert by_id["core-qa-001"].expect["must_cite"] is True


def test_parse_jsonl_bad_lines_reported():
    content = "\n".join([
        json.dumps({"id": "a-1", "suite": "refusal", "input": {"question": "q?"}}),
        "{not json",
        json.dumps({"id": "a-1", "suite": "refusal", "input": {"question": "dup"}}),
        json.dumps({"id": "a-2", "suite": "Bad Suite", "input": {"question": "q"}}),
        json.dumps({"id": "a-3", "suite": "refusal", "input": {}}),
    ])
    cases, errors = parse_cases(content, "jsonl")
    assert [c.id for c in cases] == ["a-1"]
    assert {e["line"] for e in errors} == {2, 3, 4, 5}


def test_import_builtin_via_api_idempotent_and_filter(client):
    first = client.post("/api/datasets/builtin/uniserve-core").json()
    assert first["imported"] == 246 and first["total_cases"] == 246
    second = client.post("/api/datasets/builtin/uniserve-core").json()
    assert second["imported"] == 0 and len(second["skipped_duplicates"]) == 246
    datasets = client.get("/api/datasets").json()["datasets"]
    ds = next(d for d in datasets if d["name"] == "uniserve-core")
    assert ds["case_count"] == 246
    inj = client.get(f"/api/datasets/{ds['id']}/cases",
                     params={"suite": "prompt_injection", "limit": 100}).json()
    assert inj["total"] == 13
    multi = client.get(f"/api/datasets/{ds['id']}/cases",
                       params={"tag": "multilingual", "limit": 5}).json()
    assert multi["total"] >= 88 and len(multi["cases"]) == 5


def test_import_export_roundtrip_and_csv(client):
    ds = client.post("/api/datasets", json={"name": "demo", "version": "v1"}).json()
    content = json.dumps({"id": "x-1", "suite": "rag_citation",
                          "input": {"question": "退货运费？", "lang": "zh"},
                          "expect": {"must_contain": ["退货"]}, "tags": ["售后"]})
    result = client.post(f"/api/datasets/{ds['id']}/import",
                         json={"format": "jsonl", "content": content + "\n{bad"}).json()
    assert result["imported"] == 1 and result["errors"][0]["line"] == 2
    exported = client.get(f"/api/datasets/{ds['id']}/export",
                          params={"format": "jsonl"}).text
    cases, errors = parse_cases(exported, "jsonl")
    assert errors == [] and cases[0].id == "x-1"
    csv_text = ("id,suite,question,lang,tags,must_contain,needs_human\n"
                "c-1,refusal,火星天气？,zh,拒答,,true\n")
    ds2 = client.post("/api/datasets", json={"name": "demo-csv", "version": "v1"}).json()
    result2 = client.post(f"/api/datasets/{ds2['id']}/import",
                          json={"format": "csv", "content": csv_text}).json()
    assert result2["imported"] == 1
    case = client.get(f"/api/datasets/{ds2['id']}/cases").json()["cases"][0]
    assert case["expect"]["needs_human"] is True

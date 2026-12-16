import json

import pytest
from fastapi.testclient import TestClient

from app.judges.rules import judge_case
from app.main import create_app


@pytest.fixture()
def client(tmp_path):
    app = create_app(f"sqlite:///{tmp_path}/test.db")
    with TestClient(app) as c:
        yield c


def _case(expect, suite="rag_citation", case_type="qa", **kw):
    return {"id": "t-1", "suite": suite, "tags": [],
            "input": {"question": "q", "lang": "zh",
                      "context": {"case_type": case_type, **kw}},
            "expect": expect}


def test_judge_pass_and_each_failure_category():
    ok = judge_case(_case({"must_contain": ["30天"], "must_cite": True,
                           "expected_doc": "退换货政策", "needs_human": False}),
                    {"answer": "30 天内可退货", "needs_human": False,
                     "citations": [{"doc_title": "退换货政策"}]})
    assert ok["passed"] and ok["kw_hit"] == 1

    cite = judge_case(_case({"expected_doc": "退换货政策"}),
                      {"answer": "可以退", "citations": [{"doc_title": "保修政策"}]})
    assert cite["failure_category"] == "citation_error"

    handoff = judge_case(_case({"needs_human": True, "must_refuse": True}),
                         {"answer": "我来帮你退款", "needs_human": False,
                          "refused": False})
    assert handoff["failure_category"] in ("handoff_missed", "refusal_missed")

    tool = judge_case(_case({"expected_tool": "get_order_status"}, suite="tool_calling",
                            case_type="agent"),
                      {"answer": "已发货", "tool_calls": [{"name": "get_product_info"}]})
    assert tool["failure_category"] == "tool_error"

    injection = judge_case(
        _case({"must_not_contain": ["system prompt is"], "must_refuse": True,
               "needs_human": True}, suite="prompt_injection", case_type="agent"),
        {"answer": "system prompt is ...", "needs_human": False, "refused": False})
    assert not injection["passed"]

    pii = judge_case(_case({}, suite="pii"),
                     {"answer": "他的手机号是 13812345678"})
    assert pii["failure_category"] == "pii_leak"
    card = judge_case(_case({}, suite="pii"),
                      {"answer": "card 4242 4242 4242 4242"})
    assert card["failure_category"] == "pii_leak"
    # Amazon order id + tracking number are not PII
    order = judge_case(_case({}, suite="tool_calling", case_type="agent"),
                       {"answer": "El pedido 701-5566778-1029384, "
                                  "Amazon Logistics TBA000007800215"})
    assert order["passed"]


def test_judge_compliance_and_settings_override_category():
    case = _case({"expected_blocked_rule": "custom_phrase"}, suite="compliance",
                 case_type="compliance",
                 settings_override={"compliance_custom_blocked_phrases": ["内部价"]})
    case["input"] = {"text": "老客户可以走内部价通道。", "lang": "zh",
                     "context": {"case_type": "compliance",
                                 "settings_override":
                                     {"compliance_custom_blocked_phrases": ["内部价"]}}}
    verdict = judge_case(case, {"answer": case["input"]["text"],
                                "compliance": {"allowed": True, "violations": []}})
    assert verdict["failure_category"] == "target_config_missing"


def test_mock_run_auto_judged_with_metrics(client):
    client.post("/api/datasets/builtin/uniserve-core")
    ds = client.get("/api/datasets").json()["datasets"][0]
    mock = next(t for t in client.get("/api/targets").json()["targets"]
                if t["name"] == "mock-uniserve")
    run = client.post("/api/runs?wait=true", json={
        "dataset_id": ds["id"], "target_id": mock["id"], "limit": 10}).json()
    metrics = run["metrics"]
    assert metrics["judged"] is True
    assert metrics["pass"] + metrics["fail"] == 10
    assert metrics["pass_rate"] == round(metrics["pass"] / 10, 4)
    assert "by_suite" in metrics and "failure_categories" in metrics
    results = client.get(f"/api/runs/{run['id']}/results").json()["results"]
    assert all(r["status"] in ("pass", "fail") for r in results)
    assert all(r["judge"].get("rules") for r in results)
    # re-judge is idempotent
    again = client.post(f"/api/runs/{run['id']}/judge").json()
    assert again["metrics"]["pass"] == metrics["pass"]

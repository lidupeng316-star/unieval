import asyncio
import json

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.datasets import import_cases, parse_cases
from app.main import create_app
from app.models import Dataset, Result, Target
from app.runner import create_run, execute_run
from app.targets import HttpApiTarget


@pytest.fixture()
def client(tmp_path):
    app = create_app(f"sqlite:///{tmp_path}/test.db")
    with TestClient(app) as c:
        yield c


def _seed_dataset(client, n=3):
    client.post("/api/datasets/builtin/uniserve-core")
    ds = client.get("/api/datasets").json()["datasets"][0]
    return ds


def test_mock_run_via_api_wait_and_results(client):
    ds = _seed_dataset(client)
    targets = client.get("/api/targets").json()["targets"]
    mock = next(t for t in targets if t["name"] == "mock-uniserve")
    run = client.post("/api/runs?wait=true", json={
        "dataset_id": ds["id"], "target_id": mock["id"], "limit": 5,
        "concurrency": 2}).json()
    assert run["status"] == "completed"
    assert run["metrics"]["total"] == 5
    assert run["metrics"]["pass"] + run["metrics"]["fail"] == 5  # D4 auto-judged
    results = client.get(f"/api/runs/{run['id']}/results").json()
    assert results["total"] == 5
    assert all(r["status"] in ("pass", "fail") for r in results["results"])
    assert all("answer" in r["output"] for r in results["results"])


def test_run_error_status_and_resume(client):
    ds = client.post("/api/datasets", json={"name": "tiny", "version": "v1"}).json()
    content = json.dumps({"id": "t-1", "suite": "refusal",
                          "input": {"question": "q?"}})
    client.post(f"/api/datasets/{ds['id']}/import",
                json={"format": "jsonl", "content": content})
    bad = client.post("/api/targets", json={
        "name": "dead", "type": "http_api", "base_url": "http://127.0.0.1:9"}).json()
    run = client.post("/api/runs?wait=true", json={
        "dataset_id": ds["id"], "target_id": bad["id"], "retries": 1,
        "timeout_s": 2}).json()
    assert run["status"] == "completed_with_errors"
    assert run["metrics"]["errors"] == 1
    result = client.get(f"/api/runs/{run['id']}/results").json()["results"][0]
    assert result["status"] == "error" and result["output"]["attempts"] == 2
    # resume against the same dead target: still error, attempts recorded again
    resumed = client.post(f"/api/runs/{run['id']}/resume?wait=true").json()
    assert resumed["metrics"]["errors"] == 1


def test_uniserve_profile_routing_auth_and_aggregation(monkeypatch):
    monkeypatch.setenv("UNISERVE_EVAL_EMAIL", "admin@demo.uniserve")
    monkeypatch.setenv("UNISERVE_EVAL_PASSWORD", "demo123456")
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.path, json.loads(request.content),
                     request.headers.get("authorization")))
        if request.url.path == "/api/auth/login":
            return httpx.Response(200, json={"token": "tok-1", "user": {}})
        if request.url.path == "/api/qa/ask":
            return httpx.Response(200, json={
                "answer": "30 天内可退货", "intent": "general_qa",
                "needs_human": False, "reason": "",
                "citations": [{"doc_title": "退换货政策"}], "model": "local",
                "usage": {}, "security": {"blocked": False}})
        if request.url.path == "/api/agent/chat":
            body = json.loads(request.content)
            tool = ([{"name": "get_order_status"}]
                    if "订单" in body["message"] else [])
            return httpx.Response(200, json={
                "answer": "已发货", "intent": "order_status", "needs_human": False,
                "reason": "", "citations": [], "tool_calls": tool,
                "model": "local", "usage": {}, "security": {"blocked": False}})
        if request.url.path == "/api/compliance/check":
            return httpx.Response(200, json={
                "allowed": False, "checked": True,
                "violations": [{"rule": "review_solicitation"}]})
        return httpx.Response(404, json={})

    target = HttpApiTarget("http://uniserve.local", {"profile": "uniserve"},
                           transport=httpx.MockTransport(handler))
    qa = asyncio.run(target.invoke({
        "case_id": "core-qa-001", "question": "退货期限？",
        "context": {"case_type": "qa"}}))
    assert qa["citations"][0]["doc_title"] == "退换货政策" and qa["refused"] is False
    agent = asyncio.run(target.invoke({
        "case_id": "core-agent-101", "turns": ["你好", "查订单 A123"],
        "context": {"case_type": "agent"}}))
    assert agent["tool_calls"] == [{"name": "get_order_status"}]
    comp = asyncio.run(target.invoke({
        "case_id": "stage4-552", "text": "Please leave a 5-star review",
        "context": {"case_type": "compliance", "channel": "amazon"}}))
    assert comp["compliance"]["allowed"] is False and comp["refused"] is True
    # login once, bearer afterwards, fresh session_key, expect never sent
    assert [s[0] for s in seen].count("/api/auth/login") == 1
    assert all(s[2] == "Bearer tok-1" for s in seen[1:])
    agent_bodies = [s[1] for s in seen if s[0] == "/api/agent/chat"]
    assert len({b["session_key"] for b in agent_bodies}) == 1
    assert all("expect" not in json.dumps(s[1]) for s in seen)

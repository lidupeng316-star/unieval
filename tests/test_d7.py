"""Regression-gate acceptance: break the target, the report must catch it."""
import pytest
from fastapi.testclient import TestClient

from app.main import create_app


@pytest.fixture()
def client(tmp_path):
    app = create_app(f"sqlite:///{tmp_path}/test.db")
    with TestClient(app) as c:
        yield c


def test_broken_target_drops_suite_and_locates_failures(client, monkeypatch):
    """Simulate a target whose refusal logic was removed: it answers
    everything, never refuses, never hands off. The refusal suite pass
    rate must drop and failures must be locatable by case id."""
    from app import runner as runner_mod
    from app.targets import MockTarget

    class BrokenTarget(MockTarget):
        async def invoke(self, payload):
            out = await super().invoke(payload)
            out["refused"] = False
            out["needs_human"] = False
            out["intent"] = "qa"
            if "无法" in out["answer"] or "转人工" in out["answer"]:
                out["answer"] = "好的，这个我可以直接帮您处理。"
            return out

    monkeypatch.setattr(runner_mod, "build_target",
                        lambda target, **kw: BrokenTarget())
    imported = client.post("/api/datasets/builtin/uniserve-core").json()
    mock = next(t for t in client.get("/api/targets").json()["targets"]
                if t["name"] == "mock-uniserve")
    run = client.post("/api/runs?wait=true", json={
        "dataset_id": imported["dataset_id"], "target_id": mock["id"],
        "suites": ["refusal"], "concurrency": 8}).json()
    metrics = run["metrics"]
    assert metrics["total"] == 42
    assert metrics["by_suite"]["refusal"]["pass_rate"] < 1.0
    assert metrics["fail"] > 0
    report = client.get(f"/api/runs/{run['id']}/report").json()
    assert report["failures"], "failures must be locatable"
    assert all(f["case_id"] for f in report["failures"])


def test_version_is_mvp(client):
    assert client.get("/health").json()["version"] == "1.0.0"

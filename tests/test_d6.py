import pytest
from fastapi.testclient import TestClient

from app.datasets import load_builtin
from app.main import create_app


@pytest.fixture()
def client(tmp_path):
    app = create_app(f"sqlite:///{tmp_path}/test.db")
    with TestClient(app) as c:
        yield c


def test_vehicle_suite_shape():
    version, _, cases, errors = load_builtin("vehicle-voice-nav")
    assert version == "v1" and errors == [] and len(cases) == 28
    assert all(c.suite == "vehicle_voice_nav" for c in cases)
    categories = {c.input["context"]["category"] for c in cases}
    assert {"意图识别", "POI搜索", "路线问答", "多轮上下文",
            "歧义澄清", "安全拒答"} <= categories
    assert sum(1 for c in cases if c.input.get("turns")) == 5
    assert all("未接真实车机" in c.note for c in cases)


def test_vehicle_mock_run_all_pass(client):
    imported = client.post("/api/datasets/builtin/vehicle-voice-nav").json()
    assert imported["imported"] == 28
    mock = next(t for t in client.get("/api/targets").json()["targets"]
                if t["name"] == "mock-uniserve")
    run = client.post("/api/runs?wait=true", json={
        "dataset_id": imported["dataset_id"], "target_id": mock["id"],
        "concurrency": 8}).json()
    assert run["metrics"]["total"] == 28
    assert run["metrics"]["fail"] == 0, run.get("failures")
    assert run["metrics"]["pass_rate"] == 1.0
    report = client.get(f"/api/runs/{run['id']}/report").json()
    assert report["metrics"]["by_suite"]["vehicle_voice_nav"]["pass"] == 28

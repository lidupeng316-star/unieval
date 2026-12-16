import pytest
from fastapi.testclient import TestClient

from app.main import create_app


@pytest.fixture()
def client(tmp_path):
    app = create_app(f"sqlite:///{tmp_path}/test.db")
    with TestClient(app) as c:
        yield c


def _mock_run(client, limit=12):
    client.post("/api/datasets/builtin/uniserve-core")
    ds = client.get("/api/datasets").json()["datasets"][0]
    mock = next(t for t in client.get("/api/targets").json()["targets"]
                if t["name"] == "mock-uniserve")
    return client.post("/api/runs?wait=true", json={
        "dataset_id": ds["id"], "target_id": mock["id"], "limit": limit}).json()


def test_report_endpoint_and_markdown(client):
    run = _mock_run(client)
    report = client.get(f"/api/runs/{run['id']}/report").json()
    assert report["run"]["id"] == run["id"]
    assert report["dataset"]["name"] == "uniserve-core"
    assert report["target"]["name"] == "mock-uniserve"
    assert report["metrics"]["total"] == 12
    assert isinstance(report["failures"], list)
    md = client.get(f"/api/runs/{run['id']}/report.md")
    assert md.status_code == 200
    assert "通过率" in md.text and "分套件通过率" in md.text
    assert client.get("/api/runs/9999/report").status_code == 404


def test_results_include_expect_and_tags_for_detail(client):
    run = _mock_run(client, limit=3)
    result = client.get(f"/api/runs/{run['id']}/results").json()["results"][0]
    assert "expect" in result and "tags" in result and "note" in result


def test_report_page_served(client):
    page = client.get("/")
    assert page.status_code == 200
    for marker in ("suiteChart", "runSelect", "失败清单", "用例详情", "demoBtn"):
        assert marker in page.text

import asyncio

import httpx

from app.targets import HttpApiTarget


def _target(handler):
    return HttpApiTarget(
        base_url="http://lightrag.test",
        config={"profile": "lightrag", "mode": "hybrid"},
        transport=httpx.MockTransport(handler))


def test_lightrag_query_mapping():
    def handler(request):
        assert request.url.path == "/query"
        return httpx.Response(200, json={
            "response": "Capacity is 10000mAh.",
            "references": [{"reference_id": "1",
                            "file_path": "磁吸充电宝 Magnetic Power Bank 10000mAh 产品资料"}]})
    out = asyncio.run(_target(handler).invoke({"question": "capacity?"}))
    assert out["answer"] == "Capacity is 10000mAh."
    assert out["citations"][0]["doc_title"].startswith("磁吸充电宝")
    assert out["refused"] is False


def test_lightrag_refusal_detection():
    def handler(request):
        return httpx.Response(200, json={
            "response": "Sorry, no relevant information was found.",
            "references": []})
    out = asyncio.run(_target(handler).invoke({"question": "unknown?"}))
    assert out["refused"] is True
    assert out["intent"] == "refusal"

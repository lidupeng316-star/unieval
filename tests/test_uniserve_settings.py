"""Run-level tenant settings (settings_override) for the UniServe profile.

Regression: stage4-561 expects the compliance custom phrase 内部价 to be
blocked, which requires the tenant setting compliance_custom_blocked_phrases.
The HTTP API cannot inject it per request, so the runner configures the
tenant before the run and restores the original settings afterwards.
"""
import asyncio
import json

import httpx
import pytest

from app.runner import collect_settings_overrides
from app.targets import HttpApiTarget


def _target(handler, monkeypatch):
    monkeypatch.setenv("UNISERVE_EVAL_EMAIL", "admin@demo.uniserve")
    monkeypatch.setenv("UNISERVE_EVAL_PASSWORD", "test-password")
    return HttpApiTarget(
        base_url="http://uniserve.test",
        config={"profile": "uniserve",
                "auth": {"type": "login",
                         "email_env": "UNISERVE_EVAL_EMAIL",
                         "password_env": "UNISERVE_EVAL_PASSWORD"}},
        transport=httpx.MockTransport(handler))


def test_apply_unions_list_and_restore_puts_original_back(monkeypatch):
    state = {"settings": {"compliance_custom_blocked_phrases": ["商家自有词"]}}
    puts = []

    def handler(request):
        if request.url.path == "/api/auth/login":
            return httpx.Response(200, json={"token": "t"})
        if request.url.path == "/api/settings" and request.method == "GET":
            return httpx.Response(200, json={"settings": dict(state["settings"])})
        if request.url.path == "/api/settings" and request.method == "PUT":
            patch = json.loads(request.content)
            puts.append(patch)
            state["settings"].update(patch)
            return httpx.Response(200, json={"settings": dict(state["settings"])})
        raise AssertionError(request.url.path)

    target = _target(handler, monkeypatch)
    original = asyncio.run(target.apply_run_settings(
        {"compliance_custom_blocked_phrases": ["内部价"]}))
    # Tenant's own phrase is kept, the case-required phrase is added.
    assert state["settings"]["compliance_custom_blocked_phrases"] == ["商家自有词", "内部价"]
    assert original == {"compliance_custom_blocked_phrases": ["商家自有词"]}

    asyncio.run(target.restore_run_settings(original))
    assert state["settings"]["compliance_custom_blocked_phrases"] == ["商家自有词"]
    assert len(puts) == 2


def test_apply_noop_without_overrides_or_profile(monkeypatch):
    def handler(request):  # must never be called
        raise AssertionError("unexpected request")

    target = _target(handler, monkeypatch)
    assert asyncio.run(target.apply_run_settings({})) is None
    asyncio.run(target.restore_run_settings(None))


def test_collect_settings_overrides_merges_and_rejects_conflicts():
    payloads = [
        {"context": {"settings_override": None}},
        {"context": {"settings_override":
                     {"compliance_custom_blocked_phrases": ["内部价"]}}},
        {"context": {"settings_override":
                     {"compliance_custom_blocked_phrases": ["内部价", "返现"],
                      "auto_reply": True}}},
        {"context": {}},
    ]
    assert collect_settings_overrides(payloads) == {
        "compliance_custom_blocked_phrases": ["内部价", "返现"],
        "auto_reply": True}
    with pytest.raises(ValueError):
        collect_settings_overrides([
            {"context": {"settings_override": {"auto_reply": True}}},
            {"context": {"settings_override": {"auto_reply": False}}},
        ])

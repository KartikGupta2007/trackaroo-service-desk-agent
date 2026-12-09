"""HTTP layer: input validation and a /health that never leaks the API key."""
import asyncio

import httpx
import pytest

from service_desk import app as app_module
from service_desk.config import Settings
from harness import thread


def call(method, path, **kw):
    async def main():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app_module.app), base_url="http://agent") as c:
            return await c.request(method, path, **kw)
    return asyncio.run(main())


def test_health_reports_config_without_the_key(monkeypatch):
    monkeypatch.setattr(app_module, "settings", Settings(llm_api_key="gsk_secret"))
    r = call("GET", "/health")
    assert r.status_code == 200 and "gsk_secret" not in r.text
    cfg = r.json()["config"]
    assert cfg["llm_api_key_set"] is True and cfg["llm_model"] == "openai/gpt-oss-120b" and cfg["prompt_sha256"]


@pytest.mark.parametrize("method", ["GET", "HEAD"])
def test_liveness_is_cheap_and_reveals_nothing(method, monkeypatch):
    monkeypatch.setattr(app_module, "settings", Settings(llm_api_key="gsk_secret"))
    r = call(method, "/healthz")  # works without the lifespan: no LLM or tools client is touched
    assert r.status_code == 200 and "gsk_secret" not in r.text
    assert r.json() == {"status": "ok"} if method == "GET" else r.content == b""


@pytest.mark.parametrize("body,code", [
    (b"not json", 400),
    (b'{"thread_id": "x"}', 422),
    (b'{"thread_id": "x", "dealership": "d", "now": "2027-01-13T10:00:00+05:30", "messages": []}', 422),
])
def test_bad_bodies_are_rejected_before_any_work(body, code):
    assert call("POST", "/process", content=body, headers={"content-type": "application/json"}).status_code == code


def test_thread_error_checks_now_and_messages():
    good = thread()
    assert app_module.thread_error(good) is None
    assert "now" in app_module.thread_error({**good, "now": "next tuesday"})
    assert "messages" in app_module.thread_error({**good, "messages": [{"text": "hi"}]})


def test_settings_from_env_treats_empty_as_default():
    s = Settings.from_env({"LLM_MODEL": "", "THREAD_BUDGET_S": "80", "LLM_API_KEY": "gsk_sentinel_123"})
    assert s.llm_model == "openai/gpt-oss-120b" and s.thread_budget_s == 80.0 and s.public()["llm_api_key_set"]
    assert "llm_api_key" not in s.public() and "gsk_sentinel_123" not in repr(s)

"""HTTP layer: input validation and a /health that never leaks the API key."""
import asyncio
import copy

import httpx
import pytest

from service_desk import app as app_module
from service_desk.config import Settings
from service_desk.reply_drafts import ticket_error
from harness import thread
from test_reply_drafts import ticket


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


def _with(th, path, value):
    th = copy.deepcopy(th)
    *parents, key = path
    target = th
    for k in parents:
        target = target[k]
    target[key] = value
    return th


@pytest.mark.parametrize("path,value", [(("messages", 0, "text"), None), (("messages", 0, "ts"), 1736990000),
                                        (("messages", 0, "sender"), None), (("thread_id",), 7),
                                        (("dealership",), None), (("now",), 20270113)])
def test_wrong_field_types_get_422_not_500(path, value):
    r = call("POST", "/process", json=_with(thread(), path, value))
    assert r.status_code == 422 and "string" in r.json()["error"]


@pytest.mark.parametrize("day", ["9999-12-30", "0001-01-02", "2029-01-16"])
def test_suggest_reply_rejects_slot_dates_far_from_the_thread(day):
    th = thread()
    tk = ticket("awaiting_customer", {"date": day, "window": "morning"})
    r = call("POST", "/suggest_reply", json={"thread": th, "ticket": tk})
    assert r.status_code == 422 and "within a year" in r.json()["error"]
    assert ticket_error(ticket("awaiting_customer", {"date": "2027-12-30", "window": "morning"}), th) is None


def test_settings_from_env_treats_empty_as_default():
    s = Settings.from_env({"LLM_MODEL": "", "THREAD_BUDGET_S": "80", "LLM_API_KEY": "gsk_sentinel_123"})
    assert s.llm_model == "openai/gpt-oss-120b" and s.thread_budget_s == 80.0 and s.public()["llm_api_key_set"]
    assert "llm_api_key" not in s.public() and "gsk_sentinel_123" not in repr(s)

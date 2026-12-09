"""Shared test helpers: the real mock-tools app runs in-process (ASGITransport); Groq is scripted
with httpx.MockTransport unless a test opts into the live API."""
import asyncio
import importlib.util
import json
from dataclasses import replace
from pathlib import Path

import httpx
from jsonschema import Draft202012Validator

from service_desk.config import Settings
from service_desk.llm_client import GroqClient
from service_desk.pipeline import process_thread
from service_desk.tools_client import ToolsClient

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("mock_tools_app", ROOT / "mock-tools" / "app.py")
mock = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mock)

TICKET_VALIDATOR = Draft202012Validator(json.loads((ROOT / "schema" / "ticket.schema.json").read_text()))
TEST_SETTINGS = Settings()  # code defaults, never the developer's environment
PHONE = "+918928043132"  # C0004, one vehicle: Maruti Dzire KA51JX1253
NOW = "2027-01-13T21:10:00+05:30"  # Wednesday

# Fresh Hindi phrasings (not from dev): brakes gave out on a flyover 3 days after a service and the
# customer asks for help now; and an ordinary planned pickup.
BRAKE_FAIL_HI = ("सुनिए, तीन दिन पहले ही आपके सर्विस सेंटर से गाड़ी ली थी। अभी फ्लाईओवर पर ब्रेक दबाया तो पैडल "
                 "नीचे तक चला गया, बड़ी मुश्किल से गाड़ी रोकी। अब चलाने की हिम्मत नहीं है, प्लीज़ किसी को अभी भेज दीजिए।")
PICKUP_HI = "नमस्ते, डिज़ायर की सर्विस करवानी है। शुक्रवार सुबह इंदिरानगर से गाड़ी उठवा लीजिए।"


def convo(*turns, phone=PHONE, tid="T1", dealership="Sharma Motors Service, Bengaluru"):
    """Thread from (sender, text) turns: "c" is the customer, "d" the dealer."""
    return {"thread_id": tid, "dealership": dealership, "now": NOW, "messages": [
        {"id": f"m{i}", "channel": "whatsapp", "sender": "customer" if who == "c" else "dealer", "phone": phone,
         "ts": NOW, "type": "text", "text": text} for i, (who, text) in enumerate(turns)]}


def thread(*texts, **kw):
    """Customer-only thread. The default text asks for the slot llm_out() books (Sat 16 afternoon)."""
    return convo(*(("c", t) for t in texts or ["Dzire ki service Saturday dopahar mein karwani hai"]), **kw)


def llm_out(**overrides):
    """A valid model reply: a clear booking of Sat 16 Jan afternoon for C0004's Dzire."""
    base = dict(intent="service_booking", intent_ambiguous=False, vehicle_reg=None, vehicle_model="Maruti Dzire",
                customer_name=None, issue_category="periodic_service", mood="neutral", positive_words=None,
                slot_requested=True, slot_date="2027-01-16", slot_window="afternoon", deadline_date=None,
                this_week=False, car_stuck=False, unsafe=False, help_now=False, escalation_reason="none",
                lead_interest="none", lead_evidence=[], injection=False, noise="none")
    return {**base, **overrides}


def raw(content, headers=None):
    return lambda: httpx.Response(200, headers=headers or {},
                                  json={"choices": [{"message": {"content": content}}],
                                        "usage": {"prompt_tokens": 900, "completion_tokens": 120}})


def ok(headers=None, **overrides):
    return raw(json.dumps(llm_out(**overrides)), headers)


def status(code, headers=None):
    return lambda: httpx.Response(code, headers=headers or {}, json={"error": {"message": "mock"}})


def server_tickets(tid="T1"):
    return [t for t in mock.TICKETS if t["thread_id"] == tid]


def two_car_customer():
    return next(c for c in mock.CUSTOMERS if len(c["vehicles"]) == 2 and len(c["phones"]) == 1)


class Harness:
    """Runs process_thread against the in-process mock tools and a scripted (or live) Groq."""

    def __init__(self, *responses, key="test-key", fail_paths=(), force_after_first_create=False, live=False,
                 **tools_kw):
        self.responses, self.key, self.fail_paths, self.live = responses, key, set(fail_paths), live
        self.force_after, self.tools_kw = force_after_first_create, {"backoff_s": 0.0, **tools_kw}
        self.llm_requests, self.sleeps, self.tool_paths = [], [], []

    def _clients(self):
        inner, harness = httpx.ASGITransport(app=mock.app), self

        class ToolsTransport(httpx.AsyncBaseTransport):
            async def handle_async_request(self, request):
                harness.tool_paths.append(request.url.path)
                if request.url.path in harness.fail_paths:
                    return httpx.Response(503, json={"error": "forced"})
                if request.url.path == "/create_ticket" and harness.force_after:
                    harness.force_after = False
                    request.headers["X-Test-Force-Fail"] = "after"
                return await inner.handle_async_request(request)

        def groq(request):
            self.llm_requests.append(json.loads(request.content))
            return self.responses[min(len(self.llm_requests), len(self.responses)) - 1]()

        async def sleep(seconds):
            self.sleeps.append(seconds)
            await asyncio.sleep(seconds)

        if self.live:
            llm = GroqClient.from_settings(Settings.from_env())
        else:
            llm = GroqClient("openai/gpt-oss-120b", self.key, transport=httpx.MockTransport(groq), sleep=sleep)
        return ToolsClient("http://mock-tools", transport=ToolsTransport(), **self.tools_kw), llm

    def run(self, th, n=1, concurrent=False, budget_s=None, trace=None):
        """Process th n times (sequentially or concurrently); every ticket must be schema-valid."""
        settings = TEST_SETTINGS if budget_s is None else replace(TEST_SETTINGS, thread_budget_s=budget_s)

        async def main():
            tools, llm = self._clients()
            try:
                jobs = [process_thread(th, tools, llm, settings, **({} if trace is None else {"trace": trace}))
                        for _ in range(n)]
                return await asyncio.gather(*jobs) if concurrent else [await j for j in jobs]
            finally:
                await tools.aclose()
                await llm.aclose()

        outs = asyncio.run(main())
        for o in outs:
            assert not list(TICKET_VALIDATOR.iter_errors(o)), o
        return outs

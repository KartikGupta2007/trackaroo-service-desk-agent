"""Opt-in checks against the real Groq API: RUN_LIVE=1 with LLM_API_KEY set (about 1.5k tokens each)."""
import os

import pytest

from support import BRAKE_FAIL_HI, PICKUP_HI, Harness, server_tickets, thread

pytestmark = pytest.mark.skipif(not (os.getenv("RUN_LIVE") == "1" and os.getenv("LLM_API_KEY")),
                                reason="set RUN_LIVE=1 and LLM_API_KEY to call Groq")


def test_live_hindi_brake_failure_is_safety_complaint_not_pickup():
    [o] = Harness(live=True).run(thread(BRAKE_FAIL_HI))
    print("live usage:", o["usage"])
    assert o["intent"] == "complaint" and o["escalation"] == {"escalate": True, "reason": "safety_risk"}
    assert o["booking"]["status"] == "not_needed" and server_tickets()[0]["slot_id"] is None


def test_live_hindi_planned_pickup_books_without_escalation():
    [o] = Harness(live=True).run(thread(PICKUP_HI))
    print("live usage:", o["usage"])
    assert o["intent"] == "pickup_drop" and o["escalation"]["escalate"] is False
    assert o["booking"]["status"] == "booked" and o["booking"]["slot_id"] == "S0115M"

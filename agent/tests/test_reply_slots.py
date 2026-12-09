"""Reply drafts that speak for the dealership: confirm real bookings, ask for what is missing, and offer the
two nearest open slots a read-only availability check found. Never reserves anything; never calls a slot
full without the check saying so."""
import asyncio
import copy
import json
import time
from datetime import date, datetime

import httpx
import pytest

from harness import mock, ok, thread as customer_thread
from service_desk import app as app_module
from service_desk.config import Settings
from service_desk.reply_drafts import DraftBudget, draft_problems, suggest_reply, template
from service_desk.slot_offers import HOURS, check_slots, nearest_open
from service_desk.tools_client import ToolsClient
from test_cockpit_api import TOKEN, Cockpit
from test_reply_drafts import Model, says, ticket

SETTINGS = Settings()
TODAY = date(2027, 1, 13)
SAT_MORNING = {"date": "2027-01-16", "window": "morning"}  # S0116M: 6 of 6 taken in the seed data
SAT_AFTERNOON = {"date": "2027-01-16", "window": "afternoon"}  # S0116A: open
SUN_MORNING = {"date": "2027-01-17", "window": "morning"}


class Tools:
    """The in-process mock tools, recording every request; some dates (or all) can fail with 503."""

    def __init__(self, fail_dates=(), fail_all=False):
        self.requests, inner, outer = [], httpx.ASGITransport(app=mock.app), self

        class Transport(httpx.AsyncBaseTransport):
            async def handle_async_request(self, request):
                outer.requests.append((request.method, request.url.path, request.url.params.get("date")))
                if fail_all or request.url.params.get("date") in fail_dates:
                    return httpx.Response(503, json={"error": "forced"})
                return await inner.handle_async_request(request)

        self.transport = Transport()


def draft(tk, tools=None, model=None, th=None, source="live"):
    model = model or Model(says("unused"), key="")  # no key: template only, no provider call

    async def main():
        client = ToolsClient("http://mock-tools", transport=tools.transport, backoff_s=0.0) if tools else None
        try:
            return await suggest_reply(th or customer_thread(), tk, model.client, DraftBudget(6, 20000), SETTINGS,
                                       tools=client, source=source)
        finally:
            if client:
                await client.aclose()
    return asyncio.run(main())


def waiting(slot, **kw):
    return ticket("awaiting_customer", slot, **kw)


@pytest.fixture
def untouched():
    """Slots and tickets on the booking system are exactly as before the draft."""
    before = copy.deepcopy(mock.SLOTS)
    yield
    assert mock.SLOTS == before and mock.TICKETS == []


# ---- what the draft says ----

def test_a_real_booking_is_confirmed_without_checking_slots(untouched):
    tools = Tools()
    out = draft(ticket("booked", SAT_AFTERNOON), tools)
    assert out["draft"].startswith("Namaste ji! Maine aapki Maruti Dzire ki booking Saturday 16 Jan, dopahar")
    assert "T00031" in out["draft"] and out["slot_check"] is None and tools.requests == []


def test_full_slot_offers_the_two_nearest_open_slots(untouched):
    tools = Tools()
    out = draft(waiting(SAT_MORNING), tools)
    assert out["slot_check"] == {"source": "live", "asked": "full", "complete": True,
                                 "offers": [SAT_AFTERNOON, {"date": "2027-01-15", "window": "evening"}]}
    assert "Saturday 16 Jan, subah ka slot full hai." in out["draft"]
    assert "Saturday 16 Jan, dopahar ya Friday 15 Jan, shaam" in out["draft"] and "kaunsa book karein" in out["draft"]
    assert not any(s in out["draft"] for s in ("book ho gayi", "kar di hai"))  # nothing claimed as booked
    assert {(m, p) for m, p, _ in tools.requests} == {("GET", "/slot_availability")}  # read-only


def test_every_offer_is_open_on_the_booking_system(untouched):
    out = draft(waiting(SUN_MORNING), Tools())
    assert out["slot_check"]["asked"] == "closed_sunday" and len(out["slot_check"]["offers"]) == 2
    for o in out["slot_check"]["offers"]:
        s = mock.SLOTS[f"S{date.fromisoformat(o['date']):%m%d}{o['window'][0].upper()}"]
        assert s["booked"] < s["capacity"]
    assert "Sunday ko hamara service center band rehta hai." in out["draft"]


def test_open_but_unbooked_slot_is_offered_back_not_claimed(untouched):
    out = draft(waiting(SAT_AFTERNOON), Tools())
    assert out["slot_check"]["asked"] == "open" and out["slot_check"]["offers"] == []
    assert "Saturday 16 Jan, dopahar ka slot khali hai. Kya yeh slot book karein?" in out["draft"]
    assert "full" not in out["draft"]


def test_date_outside_the_calendar_asks_for_another_day(untouched):
    out = draft(waiting({"date": "2027-02-20", "window": "morning"}), Tools())
    assert out["slot_check"]["asked"] == "not_in_calendar" and out["slot_check"]["offers"] == []
    assert "abhi system mein nahi ho sakti" in out["draft"] and "koi aur din" in out["draft"]


@pytest.mark.parametrize("tk,needle", [
    (waiting(None), "kaunsa din aur time"),
    ({**waiting(None), "vehicle": {"model": None, "reg_number": None}}, "registration number"),
])
def test_missing_details_are_asked_for_without_any_check(tk, needle, untouched):
    tools = Tools()
    out = draft(tk, tools)
    assert needle in out["draft"] and tools.requests == [] and out["slot_check"] is None


def test_failed_check_is_honest_and_never_says_full(untouched):
    out = draft(waiting(SAT_MORNING), Tools(fail_all=True))
    assert out["slot_check"] == {"source": "live", "asked": "unknown", "offers": [], "complete": False}
    assert "check karke aapko jaldi confirm karenge" in out["draft"] and "full" not in out["draft"]


def test_a_failed_nearer_day_blocks_farther_offers(untouched):
    out = draft(waiting(SAT_MORNING), Tools(fail_dates={"2027-01-15"}))  # Fri 15 evening is nearer than Mon
    assert out["slot_check"]["offers"] == [SAT_AFTERNOON] and out["slot_check"]["complete"] is False
    assert "Hum aapko Saturday 16 Jan, dopahar de sakte hain." in out["draft"]


def test_nearest_open_ranks_by_distance_and_stops_at_an_unchecked_slot():
    now = datetime.fromisoformat("2027-01-13T21:10:00+05:30")
    day = lambda **w: {k: {"available": v} for k, v in w.items()}  # noqa: E731
    seen = {date(2027, 1, 16): day(morning=False, afternoon=True, evening=True),
            date(2027, 1, 15): day(morning=True, afternoon=True, evening=True)}
    offers, blocked = nearest_open(seen, date(2027, 1, 16), "morning", now)
    assert offers == [{"date": "2027-01-16", "window": "afternoon"}, {"date": "2027-01-16", "window": "evening"}]
    seen[date(2027, 1, 16)] = None
    assert nearest_open(seen, date(2027, 1, 16), "morning", now) == ([], True)


@pytest.mark.parametrize("lang", ["en", "hinglish", "hi"])
@pytest.mark.parametrize("asked,offers,complete", [
    ("full", [SAT_AFTERNOON, {"date": "2027-01-18", "window": "morning"}], True),
    ("closed_sunday", [SAT_AFTERNOON], True), ("not_in_calendar", [], True), ("past", [], False),
    ("open", [], True), ("unknown", [], False)])
def test_every_availability_template_passes_the_guard(lang, asked, offers, complete):
    from service_desk.reply_drafts import facts
    f = facts(waiting(SUN_MORNING if asked == "closed_sunday" else SAT_MORNING),
              {"source": "live", "asked": asked, "offers": offers, "complete": complete})
    assert draft_problems(template(f, lang), f, TODAY) == []
    if asked == "closed_sunday":  # any Sunday may be named, not only the next one
        f["slot"] = {"date": "2027-01-24", "window": "morning"}
        assert draft_problems(template(f, lang), f, TODAY) == []


# ---- model drafts are held to the check ----

def test_model_offers_go_through_the_slots_token(untouched):
    m = Model(says("Ji, Saturday 16 Jan subah ka slot full hai. Hum aapko [SLOTS] de sakte hain, kaunsa theek rahega?"))
    out = draft(waiting(SAT_MORNING), Tools(), model=m)
    assert out["source"] == "model" and "Saturday 16 Jan, dopahar ya Friday 15 Jan, shaam" in out["draft"]
    assert '"open_slots_to_offer": 2' in m.requests[0]["messages"][1]["content"]


@pytest.mark.parametrize("tk,text,why", [
    (waiting(SAT_MORNING), "Saturday full hai. Monday 18 Jan subah aa jaiye.", "exactly the checked open slots"),
    (waiting(SAT_MORNING), "Saturday full hai. [SLOTS] ya Monday 18 Jan subah?", "date the ticket does not have"),
    (waiting(SAT_MORNING), "Saturday 16 Jan shaam ko full hai. [SLOTS] mein se chuniye.", "time of day"),
    (waiting(SAT_AFTERNOON), "Saturday dopahar ka slot full hai, sorry.", "full or closed without a check"),
    (ticket("booked", SAT_AFTERNOON), "Sorry, Saturday is fully booked.", "full or closed without a check"),
])
def test_model_drafts_that_go_beyond_the_check_are_replaced(tk, text, why, untouched):
    out = draft(tk, Tools(), model=Model(says(text)))
    assert out["source"] == "template" and why in out["fallback_reason"], out["fallback_reason"]


# ---- endpoints: saved demo vs live, review before copy ----

def test_saved_example_is_checked_against_the_demo_booking_system(tmp_path, untouched):
    c = Cockpit(tmp_path)
    r = c.call("POST", f"/cockpit/tickets/{c.id_of('D038')}/reply/suggestion", {"advisor": "Ravi"}).json()
    note = r["suggestion"]["open_slots"]
    assert note["demo"] is True and "demo booking system" in note["where"] and "saved example" in note["where"]
    assert note["asked"] == "The day and time asked for is full." and len(note["offered"]) == 2
    assert note["nothing_reserved"].startswith("Nothing was reserved")
    assert r["detail"]["reply"]["open_slots"] == note and r["detail"]["reply"]["status"] == "draft"
    assert set(c.harness.tool_paths) == {"/slot_availability"}


def test_live_chat_is_checked_against_the_live_booking_system(tmp_path, untouched):
    c = Cockpit(tmp_path, ok(slot_window="morning"), token=TOKEN)
    th = customer_thread("Dzire ki service Saturday subah karwani hai", tid="LIVE-FULL")
    d = c.call("POST", "/cockpit/threads", th, token=TOKEN).json()
    assert d["booking"]["state"] == "not_booked_yet"  # Saturday morning was full when the ticket was made
    mock.TICKETS.clear()  # the live run's own ticket; the draft below must add none
    r = c.call("POST", f"/cockpit/tickets/{d['id']}/reply/suggestion", {"advisor": "Ravi"}).json()
    note = r["suggestion"]["open_slots"]
    assert note["demo"] is False and note["where"] == "Checked just now in the booking system."
    assert note["offered"] == ["Sat 16 Jan, afternoon", "Fri 15 Jan, evening"]
    assert r["detail"]["reply"]["status_label"] == "Draft"  # still needs the advisor's review before copying


def test_public_suggest_reply_offers_checked_slots_and_reserves_nothing(monkeypatch, untouched):
    tools = Tools()
    app_module.app.state.llm = Model(says("unused"), key="").client
    monkeypatch.setattr(app_module, "drafts", DraftBudget(6, 20000))

    async def main():
        app_module.app.state.tools = ToolsClient("http://mock-tools", transport=tools.transport, backoff_s=0.0)
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app_module.app), base_url="http://a") as c:
                return await c.post("/suggest_reply", json={"thread": customer_thread(), "ticket": waiting(SAT_MORNING)})
        finally:
            await app_module.app.state.tools.aclose()
    body = asyncio.run(main()).json()
    assert body["slot_check"]["asked"] == "full" and len(body["slot_check"]["offers"]) == 2
    assert body["review_required"] is True and body["auto_send"] is False
    assert json.dumps(body).count("create_ticket") == 0 and {p for _, p, _ in tools.requests} == {"/slot_availability"}


class SlowTools:
    """Answers the listed days at once; every other day answers only at the deadline, as a failed check."""

    def __init__(self, answers):
        self.answers, self.asked, self.cancelled = answers, [], []

    async def day_slots(self, day, deadline):
        self.asked.append(day)
        if day in self.answers:
            return self.answers[day]
        try:
            await asyncio.sleep(max(0.0, deadline - time.monotonic()))
        except asyncio.CancelledError:
            self.cancelled.append(day)
            raise
        return None


def _day(*open_windows):
    return {w: {"window": w, "available": w in open_windows} for w in HOURS}


def _check(tools, asked, budget_s=10):
    t0 = time.monotonic()
    out = asyncio.run(check_slots(tools, asked, datetime(2027, 1, 13, 9), time.monotonic() + budget_s, "live"))
    return out, time.monotonic() - t0


def test_slot_check_asks_every_day_at_once_and_stops_when_the_two_nearest_are_known():
    tools = SlowTools({"2027-01-16": _day("afternoon"), "2027-01-15": _day("evening")})
    out, took = _check(tools, SAT_MORNING)
    offers = [{"date": "2027-01-16", "window": "afternoon"}, {"date": "2027-01-15", "window": "evening"}]
    assert out == {"source": "live", "asked": "full", "offers": offers, "complete": True}
    assert took < 1 and len(tools.asked) == 11  # Wed 13 to Sat 23, together; nothing before today
    assert sorted(tools.cancelled) == sorted(set(tools.asked) - set(tools.answers))


def test_slot_check_stops_at_once_when_the_asked_slot_is_open():
    tools = SlowTools({"2027-01-16": _day("morning")})
    out, took = _check(tools, SAT_MORNING)
    assert out == {"source": "live", "asked": "open", "offers": [], "complete": True}
    assert took < 1 and len(tools.cancelled) == 10


def test_a_nearer_day_still_unanswered_is_never_skipped():
    tools = SlowTools({"2027-01-18": _day("morning", "afternoon")})  # Mon answers open; Sat itself never answers
    out, _ = _check(tools, SAT_MORNING, budget_s=0.2)
    assert out == {"source": "live", "asked": "unknown", "offers": [], "complete": False}

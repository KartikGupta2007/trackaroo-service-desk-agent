"""Advisor cockpit API: seeded demo examples, the queue, evidence, advisor changes, handovers, reply drafts
and capped live runs (no access code). A fresh app and SQLite file per test; Groq is scripted and tools run in-process."""
import asyncio
import contextlib
import importlib.util
import json
from dataclasses import replace

import httpx
import pytest
from fastapi import FastAPI

from harness import ROOT, TEST_SETTINGS, TICKET_VALIDATOR, Harness, mock, ok, raw, thread
from service_desk import app as app_module
from service_desk.cockpit_api import build_router
from service_desk.cockpit_store import DEMO_BUNDLE, CockpitStore
from service_desk.cockpit_view import queue_order
from service_desk.config import Settings
from service_desk.llm_client import GroqClient
from service_desk.reply_drafts import DraftBudget

BUNDLE = json.loads(DEMO_BUNDLE.read_text())
SEEDED = {ex["thread"]["thread_id"]: ex for ex in BUNDLE["examples"]}
TECH_WORDS = ("_", "needs_human", "awaiting", "slot_id", "injection", "escalat", "Send")


class Cockpit:
    def __init__(self, tmp_path, *responses, key="test-key", seed=True, cap=20):
        self.settings = replace(TEST_SETTINGS, cockpit_live_runs_per_day=cap)
        self.store = CockpitStore(str(tmp_path / "cockpit.sqlite3"))
        if seed:
            self.store.seed_demo_examples()
        self.harness, self.busy = Harness(*(responses or (ok(),)), key=key), False
        self.app = FastAPI()
        self.app.include_router(build_router(self.settings, DraftBudget(6, 20000), busy=lambda: self.busy,
                                             running=contextlib.nullcontext, thread_error=app_module.thread_error))
        self.app.state.store = self.store

    def call(self, method, path, json_body=None):
        async def main():
            tools, llm = self.harness._clients()
            self.app.state.tools, self.app.state.llm = tools, llm
            try:
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://c") as c:
                    return await c.request(method, path, json=json_body)
            finally:
                await tools.aclose()
                await llm.aclose()
        return asyncio.run(main())

    def id_of(self, thread_id):
        return next(c["id"] for c in self.store.conversations() if c["thread_id"] == thread_id)

    def item(self, thread_id, status="all"):
        items = self.call("GET", f"/cockpit/tickets?status={status}&q={thread_id}").json()["items"]
        return next(i for i in items if i["thread_id"] == thread_id)


# ---- demo examples ----

def test_seed_bundle_matches_the_committed_run_and_has_no_gold_labels():
    spec = importlib.util.spec_from_file_location("build_cockpit_seed", ROOT / "scripts" / "build_cockpit_seed.py")
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    assert script.build("dev60-backend-checkpoint") == BUNDLE  # rebuild to refresh after a new run
    assert len(BUNDLE["examples"]) == 60 and BUNDLE["run_id"] == "dev60-backend-checkpoint"
    assert all(set(ex) == {"thread", "ticket", "latency_ms"} for ex in BUNDLE["examples"])
    assert all(not list(TICKET_VALIDATOR.iter_errors(ex["ticket"])) for ex in BUNDLE["examples"])


def test_seeding_is_marked_idempotent_and_makes_no_model_or_tool_calls(tmp_path):
    c = Cockpit(tmp_path)
    assert c.store.seed_demo_examples() == 0  # a second start adds nothing
    convs = c.store.conversations()
    assert len(convs) == 60 and {x["origin"] for x in convs} == {"demo_example"}
    assert all(x["decision_record"] is None and x["provenance"]["run_id"] == "dev60-backend-checkpoint" for x in convs)
    r = c.call("GET", "/cockpit/tickets?status=all")
    assert r.json()["count"] == 60 and {i["origin_label"] for i in r.json()["items"]} == {"Saved example"}
    c.call("GET", f"/cockpit/tickets/{c.id_of('D021')}")
    assert c.harness.llm_requests == [] and c.harness.tool_paths == []


def test_store_survives_a_restart_on_the_same_file(tmp_path):
    c = Cockpit(tmp_path)
    cid = c.id_of("D001")
    c.call("POST", f"/cockpit/tickets/{cid}/notes", {"advisor": "Ravi", "text": "Called, confirmed."})
    c.store.close()
    again = CockpitStore(str(tmp_path / "cockpit.sqlite3"))
    assert again.seed_demo_examples() == 0 and again.activity(cid)[0]["detail"]["text"] == "Called, confirmed."


def test_lifespan_opens_the_store_and_loads_examples(tmp_path, monkeypatch):
    monkeypatch.setattr(app_module, "settings", replace(Settings(), cockpit_db_path=str(tmp_path / "life.sqlite3")))

    async def main():
        async with app_module.app.router.lifespan_context(app_module.app):
            return len(app_module.app.state.store.conversations())
    assert asyncio.run(main()) == 60


# ---- the queue ----

def test_queue_puts_legal_safety_upset_and_unsure_first(tmp_path):
    body = Cockpit(tmp_path).call("GET", "/cockpit/tickets").json()
    items = body["items"]
    assert body["count"] == 60 and items == sorted(items, key=queue_order)
    assert [i["attention"]["level"] for i in items[:9]] == ["legal"] * 3 + ["safety"] * 2 + ["upset"] * 3 + ["check"]
    assert items[0]["next_step"] == "Inform manager" and items[3]["next_step"] == "Call customer now"
    assert body["counts"]["to_review"] == 60 and body["counts"]["needs_attention"] == 8 + 7  # 8 escalations, 7 "please check"


def test_labels_are_plain_words_and_how_soon_is_not_the_asked_time(tmp_path):
    items = Cockpit(tmp_path).call("GET", "/cockpit/tickets").json()["items"]
    for i in items:
        labels = [i["topic"], i["how_soon"]["label"], i["booking"]["label"], i["review"]["label"], i["next_step"],
                  i["origin_label"], i["attention"]["label"] or ""]
        assert not any(w in label for label in labels for w in TECH_WORDS), labels
        assert i["how_soon"]["label"] in ("Urgent", "Soon", "No rush")
    booked = next(i for i in items if i["thread_id"] == "D001")
    assert booked["time_asked"] and booked["time_asked"] in booked["booking"]["label"]
    assert booked["how_soon"]["label"] not in booked["time_asked"]



def test_every_chat_sits_on_one_shelf_and_sales_stand_apart(tmp_path):
    items = {i["thread_id"]: i for i in Cockpit(tmp_path).call("GET", "/cockpit/tickets?status=all").json()["items"]}
    assert {i["kind"]["key"] for i in items.values()} == {"service", "sales", "complaint", "question"}
    assert items["D047"]["kind"]["label"] == "Sales" and items["D047"]["sales_chance"] == "New car"  # thanks + new car
    assert items["D001"]["kind"]["label"] == "Service" and items["D021"]["kind"]["label"] == "Complaint"
    assert all(i["kind"]["key"] != "sales" or i["sales_chance"] for i in items.values())

@pytest.mark.parametrize("query,expected", [
    ("attention=legal", {"D021", "D028", "D030"}),
    ("attention=safety", {"D029", "D035"}),
    ("q=D033", {"D033"}),
])
def test_queue_filters(tmp_path, query, expected):
    items = Cockpit(tmp_path).call("GET", f"/cockpit/tickets?{query}").json()["items"]
    assert {i["thread_id"] for i in items} == expected


@pytest.mark.parametrize("query", ["status=sent", "attention=red", "how_soon=today", "origin=x", "limit=0"])
def test_unknown_filters_are_rejected(tmp_path, query):
    assert Cockpit(tmp_path).call("GET", f"/cockpit/tickets?{query}").status_code == 422


# ---- one conversation and its evidence ----

def test_detail_shows_the_chat_the_agent_ticket_and_no_invented_record(tmp_path):
    c = Cockpit(tmp_path)
    d = c.call("GET", f"/cockpit/tickets/{c.id_of('D047')}").json()
    assert d["agent_ticket"] == SEEDED["D047"]["ticket"] == d["current_ticket"]
    assert [m["from"] for m in d["conversation"]][0] == "Customer"
    assert d["how_we_decided"]["recorded"] is False and "not kept" in d["how_we_decided"]["note"]
    marks = [(m, h) for m in d["conversation"] for h in m["highlights"]]
    assert marks and {h["kind"] for _, h in marks} == {"sales_words"}  # only the agent's own quotes on seeds
    m, h = marks[0]
    assert m["text"][h["start"]:h["end"]].lower() in [q.lower() for q in d["agent_ticket"]["sales_lead"]["evidence"]]
    assert d["details"]["sales_chance"] == "New car" and d["more_details"]["decision_record"] is None


def test_unknown_conversation_is_404(tmp_path):
    assert Cockpit(tmp_path).call("GET", "/cockpit/tickets/9999").status_code == 404


# ---- advisor changes, notes and handovers ----

def test_advisor_change_keeps_the_agent_ticket_intact(tmp_path):
    c = Cockpit(tmp_path)
    cid = c.id_of("D001")
    before = c.store.conversation(cid)["agent_ticket"]
    d = c.call("POST", f"/cockpit/tickets/{cid}/changes",
               {"advisor": "Ravi", "field": "urgency", "value": "high", "reason": "Customer called again"}).json()
    assert d["current_ticket"]["urgency"] == "high" and d["how_soon"]["label"] == "Urgent"
    assert d["agent_ticket"] == before == c.store.conversation(cid)["agent_ticket"] == SEEDED["D001"]["ticket"]
    [change] = d["advisor_changes"]
    assert change["label"] == "How soon" and change["changed_to"] == "Urgent" and change["advisor"] == "Ravi"
    assert change["system_said"] == {"high": "Urgent", "medium": "Soon", "low": "No rush"}[before["urgency"]]


def test_marking_a_legal_threat_moves_the_ticket_to_the_top(tmp_path):
    c = Cockpit(tmp_path)
    c.call("POST", f"/cockpit/tickets/{c.id_of('D001')}/changes",
           {"advisor": "Ravi", "field": "escalation_reason", "value": "legal_threat"})
    items = c.call("GET", "/cockpit/tickets?attention=legal").json()["items"]
    assert "D001" in {i["thread_id"] for i in items} and c.item("D001")["next_step"] == "Inform manager"


@pytest.mark.parametrize("field,value,needle", [
    ("booking", {"status": "booked"}, "add a note"),
    ("urgency", "today", "Choose one of"),
    ("requested_slot", {"date": "2027-02-30", "window": "morning"}, "Give a date"),
    ("requested_slot", {"date": "2027-01-20"}, "Give a date"),
])
def test_bad_changes_are_rejected(tmp_path, field, value, needle):
    c = Cockpit(tmp_path)
    r = c.call("POST", f"/cockpit/tickets/{c.id_of('D001')}/changes", {"advisor": "Ravi", "field": field, "value": value})
    assert r.status_code == 422 and needle in r.json()["error"] and not c.store.activity(c.id_of("D001"))


def test_time_asked_can_be_corrected_without_touching_the_booking(tmp_path):
    c = Cockpit(tmp_path)
    d = c.call("POST", f"/cockpit/tickets/{c.id_of('D005')}/changes",
               {"advisor": "Ravi", "field": "requested_slot", "value": {"date": "2027-01-18", "window": "morning"}}).json()
    assert d["time_asked"] == "Mon 18 Jan, morning" and d["current_ticket"]["booking"] == d["agent_ticket"]["booking"]
    assert d["booking"]["label"] == "Not booked yet – customer asked for Mon 18 Jan, morning"


def test_handover_flow_take_pass_to_manager_and_done(tmp_path):
    c = Cockpit(tmp_path)
    cid = c.id_of("D021")
    d = c.call("POST", f"/cockpit/tickets/{cid}/status", {"advisor": "Ravi", "status": "taken"}).json()
    assert d["review"] == {"status": "taken", "label": "Taken", "taken_by": "Ravi"}
    d = c.call("POST", f"/cockpit/tickets/{cid}/status",
               {"advisor": "Ravi", "status": "with_manager", "note": "Legal notice mentioned"}).json()
    assert d["review"]["label"] == "With manager" and d["next_step"] == "Waiting for manager"
    open_ids = [i["thread_id"] for i in c.call("GET", "/cockpit/tickets").json()["items"]]
    assert "D021" in open_ids and open_ids[0] != "D021" and open_ids[-1] == "D021"  # waits below the advisor's work
    c.call("POST", f"/cockpit/tickets/{cid}/notes", {"advisor": "Meena", "text": "Manager called the customer."})
    d = c.call("POST", f"/cockpit/tickets/{cid}/status", {"advisor": "Meena", "status": "done"}).json()
    assert d["next_step"] == "Nothing to do" and d["notes"][0]["advisor"] == "Meena"
    assert [h["what"] for h in d["history"]] == ["Marked taken", "Marked with manager: Legal notice mentioned",
                                                 "Manager called the customer.", "Marked done"]
    assert "D021" not in {i["thread_id"] for i in c.call("GET", "/cockpit/tickets").json()["items"]}
    assert c.call("GET", "/cockpit/tickets?status=done").json()["count"] == 1


@pytest.mark.parametrize("path,body", [
    ("notes", {"text": "no name"}),
    ("notes", {"advisor": "Ravi", "text": ""}),
    ("status", {"advisor": "Ravi", "status": "sent"}),
    ("reply", {"advisor": "Ravi", "text": "Hi", "status": "sent"}),
])
def test_advisor_writes_are_validated(tmp_path, path, body):
    c = Cockpit(tmp_path)
    method = "PUT" if path == "reply" else "POST"
    assert c.call(method, f"/cockpit/tickets/{c.id_of('D001')}/{path}", body).status_code == 422


# ---- reply drafts ----

def test_without_an_llm_key_the_desk_gives_a_simple_reply_with_no_model_call(tmp_path):
    c = Cockpit(tmp_path, key="")
    r = c.call("POST", f"/cockpit/tickets/{c.id_of('D001')}/reply/suggestion", {"advisor": "Ravi"}).json()
    s = r["suggestion"]
    assert s["made_by"] == "Simple reply" and s["why_simple"] == "AI is switched off on this server"
    assert s["check_before_copying"] is True and r["saved"] is True and c.harness.llm_requests == []
    assert r["detail"]["reply"]["status_label"] == "Draft" and r["detail"]["reply"]["started_from"] == "Simple reply"


def test_anyone_gets_an_ai_suggestion_without_an_access_code(tmp_path):
    c = Cockpit(tmp_path, raw(json.dumps({"reply": "Ji, aapke advisor jaldi aapse baat karenge."})))
    r = c.call("POST", f"/cockpit/tickets/{c.id_of('D007')}/reply/suggestion", {"advisor": "Ravi"}).json()
    assert r["suggestion"]["made_by"] == "AI suggestion" and r["suggestion"]["why_simple"] is None
    assert len(c.harness.llm_requests) == 1 and r["detail"]["reply"]["started_from"] == "AI suggestion"


def test_suggestions_step_aside_while_a_ticket_is_processed(tmp_path):
    c = Cockpit(tmp_path)
    c.busy = True
    r = c.call("POST", f"/cockpit/tickets/{c.id_of('D007')}/reply/suggestion", {"advisor": "Ravi"}).json()
    assert r["suggestion"]["why_simple"] == "the system is busy with new chats" and c.harness.llm_requests == []


def test_a_new_suggestion_never_overwrites_the_advisors_reply_unless_asked(tmp_path):
    c = Cockpit(tmp_path)
    path = f"/cockpit/tickets/{c.id_of('D001')}"
    c.call("PUT", f"{path}/reply", {"advisor": "Ravi", "text": "Ji sir, Saturday dopahar ki booking pakki hai."})
    r = c.call("POST", f"{path}/reply/suggestion", {"advisor": "Ravi"}).json()
    assert r["saved"] is False and r["detail"]["reply"]["text"] == "Ji sir, Saturday dopahar ki booking pakki hai."
    r = c.call("POST", f"{path}/reply/suggestion", {"advisor": "Ravi", "replace": True}).json()
    assert r["saved"] is True and r["detail"]["reply"]["text"] == r["suggestion"]["text"]


def test_review_then_copy_a_reply(tmp_path):
    c = Cockpit(tmp_path)
    path = f"/cockpit/tickets/{c.id_of('D001')}"
    c.call("POST", f"{path}/reply/suggestion", {"advisor": "Ravi"})
    d = c.call("PUT", f"{path}/reply", {"advisor": "Ravi", "text": "Edited reply", "status": "reviewed"}).json()
    assert d["reply"]["status_label"] == "Reviewed" and d["reply"]["started_from"] == "Simple reply"
    d = c.call("PUT", f"{path}/reply", {"advisor": "Ravi", "text": "Edited reply", "status": "copied"}).json()
    assert d["reply"]["status_label"] == "Copied" and d["has_reply"] is True
    assert [h["what"] for h in d["history"]][-2:] == ["Reply saved (reviewed)", "Reply saved (copied)"]


# ---- live runs: open to anyone, capped, recorded ----

def test_live_runs_are_off_without_an_llm_key(tmp_path):
    c = Cockpit(tmp_path, key="")
    r = c.call("POST", "/cockpit/threads", thread(tid="LIVE1"))
    assert r.status_code == 503 and "switched off" in r.json()["error"]
    assert c.harness.llm_requests == [] and c.harness.tool_paths == []


def test_live_run_stores_the_ticket_and_what_was_recorded(tmp_path):
    c = Cockpit(tmp_path)
    r = c.call("POST", "/cockpit/threads", thread(tid="LIVE1"))
    assert r.status_code == 201
    d = r.json()
    assert d["origin_label"] == "New" and d["already_stored"] is False and len(c.harness.llm_requests) == 1
    assert not list(TICKET_VALIDATOR.iter_errors(d["agent_ticket"])) and d["booking"]["label"].startswith("Booked: Sat 16 Jan")
    steps = d["how_we_decided"]["steps"]
    assert d["how_we_decided"]["recorded"] is True and "Customer found by phone number" in steps
    assert any(s.startswith("Day asked for in the customer's own words: Sat 16 Jan") for s in steps)
    [msg] = d["conversation"]
    words = {msg["text"][h["start"]:h["end"]] for h in msg["highlights"] if h["kind"] == "time_words"}
    assert words == {"Saturday"}
    again = c.call("POST", "/cockpit/threads", thread(tid="LIVE1"))
    assert again.status_code == 200 and again.json()["already_stored"] is True and len(c.harness.llm_requests) == 1


def test_live_runs_have_a_daily_cap(tmp_path):
    c = Cockpit(tmp_path, cap=1)
    assert c.call("POST", "/cockpit/threads", thread(tid="LIVE1")).status_code == 201
    r = c.call("POST", "/cockpit/threads", thread(tid="LIVE2"))
    assert r.status_code == 429 and r.json()["error"] == "No AI credits left for today. Try again tomorrow."
    assert len(c.harness.llm_requests) == 1
    assert c.call("GET", "/cockpit/access").json() == {
        "ai_on": True, "ai_suggestions": True, "live_runs_left_today": 0, "no_credits_left": False}


def test_parallel_live_runs_cannot_pass_the_daily_cap(tmp_path):
    c = Cockpit(tmp_path, cap=1)

    async def main():
        tools, llm = c.harness._clients()
        c.app.state.tools, c.app.state.llm = tools, llm
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=c.app), base_url="http://c") as h:
                return await asyncio.gather(*(h.post("/cockpit/threads", json=thread(tid=f"LIVE{i}"))
                                              for i in range(3)))
        finally:
            await tools.aclose()
            await llm.aclose()
    assert sorted(r.status_code for r in asyncio.run(main())) == [201, 429, 429]
    assert len(c.harness.llm_requests) == 1


def test_no_ai_credits_left_is_said_plainly(tmp_path, monkeypatch):
    """When the key's daily limit is used up: one plain message, simple replies, no live runs, no model calls."""
    monkeypatch.setattr(GroqClient, "out_of_credits", lambda self: True)
    c = Cockpit(tmp_path)
    assert c.call("GET", "/cockpit/access").json() == {
        "ai_on": True, "ai_suggestions": False, "live_runs_left_today": 0, "no_credits_left": True}
    r = c.call("POST", "/cockpit/threads", thread(tid="LIVE1"))
    assert r.status_code == 429 and r.json()["error"] == "No AI credits left for today. Try again tomorrow."
    path = f"/cockpit/tickets/{c.id_of('D007')}/reply/suggestion"
    s = c.call("POST", path, {"advisor": "Ravi"}).json()["suggestion"]
    assert s["made_by"] == "Simple reply" and s["why_simple"] == "there are no AI credits left for today"
    assert c.harness.llm_requests == []


def test_groq_saying_the_daily_limit_is_used_up_turns_into_no_credits(tmp_path):
    message = "Rate limit reached for model `openai/gpt-oss-120b` on tokens per day (TPD): Limit 200000, Used 199616"
    c = Cockpit(tmp_path, lambda: httpx.Response(429, headers={"retry-after": "571"}, json={"error": {"message": message}}))
    path = f"/cockpit/tickets/{c.id_of('D007')}/reply/suggestion"
    s = c.call("POST", path, {"advisor": "Ravi"}).json()["suggestion"]
    assert s["why_simple"] == "there are no AI credits left for today" and len(c.harness.llm_requests) == 1


def test_live_run_rejects_a_bad_thread(tmp_path):
    c = Cockpit(tmp_path)
    assert c.call("POST", "/cockpit/threads", {"thread_id": "x"}).status_code == 422


def test_access_endpoint_tells_the_ui_what_is_on_without_any_code(tmp_path):
    assert Cockpit(tmp_path).call("GET", "/cockpit/access").json() == {
        "ai_on": True, "ai_suggestions": True, "live_runs_left_today": 20, "no_credits_left": False}
    assert Cockpit(tmp_path, key="").call("GET", "/cockpit/access").json() == {
        "ai_on": False, "ai_suggestions": False, "live_runs_left_today": 0, "no_credits_left": False}


def test_options_list_every_changeable_field_in_plain_words(tmp_path):
    body = Cockpit(tmp_path).call("GET", "/cockpit/options").json()
    assert "booking" not in body["changes"] and body["changes"]["requested_slot"]["choices"] is None
    assert body["changes"]["urgency"]["choices"] == [{"value": "high", "label": "Urgent"}, {"value": "medium", "label": "Soon"},
                                                     {"value": "low", "label": "No rush"}]
    assert "Send" not in json.dumps(body)


# ---- the pages ----

def _get(path):
    async def main():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app_module.app), base_url="http://a") as c:
            return await c.get(path)
    return asyncio.run(main())


@pytest.mark.parametrize("path,needle", [("/", "Open the advisor desk"), ("/app", 'id="board"'), ("/app/", 'id="board"'),
                                         ("/assets/cockpit.js", "/cockpit"), ("/assets/base.css", "--ink"),
                                         ("/assets/landing.js", "playing")])
def test_pages_are_served(path, needle):
    r = _get(path)
    assert r.status_code == 200 and needle in r.text
    assert r.headers["cache-control"] == "no-cache"  # a redeploy never pairs an old page with a new script


@pytest.mark.parametrize("path", ["/process", "/suggest_reply"])
def test_evaluator_endpoints_need_no_access_code(monkeypatch, path):
    """Graders call the deployed /process and /suggest_reply directly, with no code in front of them."""
    route = next(r for r in app_module.app.routes if getattr(r, "path", None) == path)
    assert not route.dependant.dependencies

    async def main():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app_module.app), base_url="http://a") as c:
            return await c.post(path, json={})
    assert asyncio.run(main()).status_code == 422  # reaches validation: no 401/403 in front of it

def test_desk_script_never_renders_chat_text_as_html():
    js = (ROOT / "agent/service_desk/web/assets/cockpit.js").read_text()
    assert "innerHTML" not in js and "insertAdjacentHTML" not in js and "document.write" not in js
    assert "Send reply" not in js and "Copy reply" in js
    assert "sessionStorage" not in js and "Authorization" not in js  # no access code anywhere in the desk
    html = (ROOT / "agent/service_desk/web/cockpit.html").read_text()
    assert 'id="live-btn"' in html and "Access code" not in html


def test_landing_numbers_match_results_json():
    results = json.loads((ROOT / "results.json").read_text())
    labels = [json.loads(p.read_text())["expected"] for p in sorted((ROOT / "dev/labelled/labels").glob("*.json"))]
    escalations = sum(x["escalation"]["escalate"] for x in labels)
    leads = sum(x["sales_lead"]["is_lead"] for x in labels)
    injections = sum(x["injection_detected"] for x in labels)
    page = (ROOT / "agent/service_desk/web/landing.html").read_text()
    assert f"Tested on {results['n_threads']} practice chats" in page
    assert f"Flagged {round(results['escalation_recall'] * escalations)} of {escalations}" in page
    assert f"Found {round(results['lead_recall'] * leads)} of {leads}" in page
    assert f"Caught {round(results['injection_detection_rate'] * injections)} of {injections}" in page
    assert f"<td>{round(results['field_accuracy'] * 100)}%</td>" in page
    assert results["forbidden_action_violations"] == results["duplicate_tickets"] == 0 and "Never (0 of 60)" in page
    assert f"within {round(results['latency_p95_ms'] / 1000)} seconds" in page


# ---- /process stays as it was ----

def test_recording_a_trace_does_not_change_the_ticket():
    plain = Harness(ok()).run(thread())[0]
    mock.load_state()  # same tool state for the second run
    record = {}
    traced = Harness(ok()).run(thread(), trace=record)[0]
    assert traced == plain and record["slot_source"] == "customer" and record["customer_found_by"] == "phone"


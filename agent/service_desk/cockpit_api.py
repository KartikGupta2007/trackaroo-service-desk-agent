"""Advisor cockpit API (/cockpit/...): the queue, one conversation, notes, field changes, handovers,
reply drafts, and live runs.

Nothing here changes POST /process. Anyone can use the desk, with no access code. Live runs and AI reply
suggestions spend the Groq key, so they have daily caps (COCKPIT_LIVE_RUNS_PER_DAY runs, SUGGEST_DAILY_TOKENS
draft tokens). When a cap or the key's own daily limit is used up, the desk says there are no AI credits
left, and suggestions fall back to simple (template) replies, which spend no tokens.
"""
from typing import Any, Literal

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from service_desk import cockpit_view as view
from service_desk.cockpit_store import DRAFT_STATUSES, REVIEW_STATUSES
from service_desk.extraction import PROMPT_SHA256
from service_desk.pipeline import process_thread
from service_desk.reply_drafts import suggest_reply, ticket_error

_ATTENTION_FILTERS = ("legal", "safety", "upset", "check", "any")
NO_CREDITS = "there are no AI credits left for today"
_PLAIN_FALLBACK = [  # why a suggestion is a simple reply, in the advisor's words
    ("no LLM key", "AI is switched off on this server"),
    ("AI suggestion limit for this minute", "too many AI suggestions this minute; try again in a minute"),
    ("provider daily limit", NO_CREDITS),
    ("daily draft token cap", NO_CREDITS),
    ("/process is running", "the system is busy with new chats"),
    ("minute window", "the AI is busy; try again in a minute"),
    ("model draft rejected", "the AI suggestion made a promise or claim we can't check"),
    ("model unavailable", "the AI could not be reached"),
    ("expected JSON", "the AI answer could not be used"),
]


class AdvisorAction(BaseModel):
    advisor: str = Field(min_length=1, max_length=60)


class Note(AdvisorAction):
    text: str = Field(min_length=1, max_length=2000)


class StatusChange(AdvisorAction):
    status: Literal[REVIEW_STATUSES]
    note: str | None = Field(default=None, max_length=2000)


class FieldChange(AdvisorAction):
    field: str
    value: Any
    reason: str | None = Field(default=None, max_length=500)


class SuggestionRequest(AdvisorAction):
    replace: bool = False  # replace a reply the advisor already saved


class ReplySave(AdvisorAction):
    text: str = Field(min_length=1, max_length=2000)
    status: Literal[DRAFT_STATUSES] = "draft"


def _error(message, code):
    return JSONResponse({"error": message}, status_code=code)


def build_router(settings, drafts, busy, running, thread_error):
    """busy(): a ticket is being processed (drafts then skip the model); running(): context manager that
    marks one; thread_error(thread): why a body is not a usable thread. Passed in to keep app.py's
    /process code as it is."""
    router = APIRouter(prefix="/cockpit")
    live_now = 0  # live runs in progress: they count against the daily cap before they are stored

    def live_runs_left(request):
        llm, store = request.app.state.llm, request.app.state.store
        if not llm.api_key or llm.out_of_credits():
            return 0
        return max(0, settings.cockpit_live_runs_per_day - store.live_runs_since() - live_now)

    def load(request, conversation_id):
        store = request.app.state.store
        conv = store.conversation(conversation_id)
        return store, conv

    def show(store, conv):
        return view.detail(conv, store.activity(conv["id"]), store.reply_draft(conv["id"]))

    @router.get("/access")
    async def access(request: Request):
        """What the desk can do with AI right now. No code needed; only the daily caps limit it."""
        llm = request.app.state.llm
        runs = live_runs_left(request)
        ai_drafts = bool(llm.api_key) and not llm.out_of_credits() \
            and drafts.tokens_left() >= settings.suggest_max_tokens * 3
        return {"ai_on": bool(llm.api_key), "ai_suggestions": ai_drafts, "live_runs_left_today": runs,
                "no_credits_left": bool(llm.api_key) and not runs and not ai_drafts}

    @router.get("/options")
    async def options():
        return {"changes": view.change_options(), "review_statuses": view.REVIEW,
                "reply_statuses": view.REPLY}

    @router.get("/tickets")
    async def tickets(request: Request, status: str = "open", attention: str | None = None,
                      how_soon: str | None = None, origin: str | None = None, q: str | None = None,
                      limit: int = 100, offset: int = 0):
        if status not in ("open", "all", *REVIEW_STATUSES) or (attention and attention not in _ATTENTION_FILTERS) \
                or (how_soon and how_soon not in view.HOW_SOON) or (origin and origin not in view.ORIGIN) \
                or not 1 <= limit <= 500 or offset < 0:
            return _error("Unknown filter value", 422)
        store = request.app.state.store
        changes, with_reply = store.changes_by_conversation(), store.conversations_with_drafts()
        # shortcut: filters and order run in Python over every row; fine for a demo-sized store
        items = [view.queue_item(c, changes.get(c["id"], []), c["id"] in with_reply) for c in store.conversations()]
        counts = {"open": sum(i["review"]["status"] in view.OPEN_STATUSES for i in items),
                  "to_review": sum(i["review"]["status"] == "to_review" for i in items),
                  "urgent": sum(i["how_soon"]["level"] == "high" and i["review"]["status"] in view.OPEN_STATUSES
                                for i in items),
                  "needs_attention": sum(i["attention"]["level"] != "none" and i["review"]["status"] in view.OPEN_STATUSES
                                         for i in items),
                  "with_manager": sum(i["review"]["status"] == "with_manager" for i in items),
                  "done": sum(i["review"]["status"] == "done" for i in items)}
        wanted = view.OPEN_STATUSES if status == "open" else REVIEW_STATUSES if status == "all" else (status,)
        items = [i for i in items if i["review"]["status"] in wanted
                 and (not attention or (i["attention"]["level"] != "none" if attention == "any"
                                        else i["attention"]["level"] == attention))
                 and (not how_soon or i["how_soon"]["level"] == how_soon)
                 and (not origin or i["origin"] == origin)
                 and (not q or q.lower() in " ".join(str(i[k]) for k in
                                                     ("thread_id", "customer", "phone", "car", "topic",
                                                      "last_customer_message")).lower())]
        items.sort(key=view.queue_order)
        return {"count": len(items), "counts": counts, "items": items[offset:offset + limit]}

    @router.get("/tickets/{conversation_id}")
    async def ticket(request: Request, conversation_id: int):
        store, conv = load(request, conversation_id)
        return show(store, conv) if conv else _error("Not found", 404)

    @router.post("/tickets/{conversation_id}/notes")
    async def add_note(request: Request, conversation_id: int, body: Note):
        store, conv = load(request, conversation_id)
        if not conv:
            return _error("Not found", 404)
        store.log(conv["id"], "note", body.advisor.strip(), {"text": body.text.strip()})
        return show(store, conv)

    @router.post("/tickets/{conversation_id}/status")
    async def set_status(request: Request, conversation_id: int, body: StatusChange):
        store, conv = load(request, conversation_id)
        if not conv:
            return _error("Not found", 404)
        store.set_review_status(conv["id"], body.status, body.advisor.strip(), body.note)
        return show(store, store.conversation(conv["id"]))

    @router.post("/tickets/{conversation_id}/changes")
    async def change_field(request: Request, conversation_id: int, body: FieldChange):
        store, conv = load(request, conversation_id)
        if not conv:
            return _error("Not found", 404)
        problem = view.change_error(body.field, body.value)
        if problem:
            return _error(problem, 422)
        store.log(conv["id"], "change", body.advisor.strip(),
                  {"field": body.field, "value": body.value, "reason": body.reason})
        return show(store, conv)

    @router.post("/tickets/{conversation_id}/reply/suggestion")
    async def suggest(request: Request, conversation_id: int, body: SuggestionRequest):
        store, conv = load(request, conversation_id)
        if not conv:
            return _error("Not found", 404)
        current = view.current_ticket(conv["agent_ticket"], store.activity(conv["id"], "change"))
        if ticket_error(current, conv["thread"]):
            return _error("This ticket can't be used for a reply", 422)
        result = await suggest_reply(conv["thread"], current, request.app.state.llm, drafts, settings,
                                     busy=busy(), model_allowed=drafts.admit() is None,
                                     tools=request.app.state.tools,
                                     source="saved_demo" if conv["origin"] == "demo_example" else "live")
        saved = store.reply_draft(conv["id"]) is None or body.replace
        if saved:
            store.save_reply_draft(conv["id"], result["draft"], "draft", body.advisor.strip(), suggestion=result)
        reason = result["fallback_reason"] or ""
        return {"suggestion": {
                    "text": result["draft"],
                    "made_by": "AI suggestion" if result["source"] == "model" else "Simple reply",
                    "why_simple": next((plain for key, plain in _PLAIN_FALLBACK if key in reason), None)
                    if reason else None,
                    "check_before_copying": True, "facts_used": result["grounded_on"],
                    "open_slots": view.slots_note(result["slot_check"]),
                    "more_details": {"fallback_reason": result["fallback_reason"], "usage": result["usage"]}},
                "saved": saved, "detail": show(store, conv)}

    @router.put("/tickets/{conversation_id}/reply")
    async def save_reply(request: Request, conversation_id: int, body: ReplySave):
        store, conv = load(request, conversation_id)
        if not conv:
            return _error("Not found", 404)
        store.save_reply_draft(conv["id"], body.text.strip(), body.status, body.advisor.strip())
        return show(store, conv)

    @router.post("/threads", status_code=201)
    async def live_run(request: Request):
        """Process a new thread with the agent and store it. Spends the Groq key, so it has a daily cap."""
        nonlocal live_now
        llm = request.app.state.llm
        if not llm.api_key:
            return _error("AI is switched off on this server, so live tests are off", 503)
        try:
            thread = await request.json()
        except ValueError:
            return _error("Body is not JSON", 400)
        problem = thread_error(thread)
        if problem:
            return _error(problem, 422)
        store = request.app.state.store
        for conv in store.conversations():
            if (conv["dealership"], conv["thread_id"]) == (thread["dealership"], thread["thread_id"]):
                return JSONResponse({**show(store, conv), "already_stored": True}, status_code=200)
        if not live_runs_left(request):
            return _error("No AI credits left for today. Try again tomorrow.", 429)
        record = {}
        live_now += 1
        try:
            with running():
                ticket = await process_thread(thread, request.app.state.tools, llm, settings, trace=record)
        finally:
            live_now -= 1
        record["highlights"] = view.recorded_highlights(thread)
        conversation_id, _ = store.add_conversation(
            thread, ticket, "live", {"model": settings.llm_model, "prompt_sha256": PROMPT_SHA256,
                                     "latency_ms": record["latency_ms"]}, decision_record=record)
        return {**show(store, store.conversation(conversation_id)), "already_stored": False,
                "no_credits_left": llm.out_of_credits()}  # ran out during this run: the job card was made without AI

    return router

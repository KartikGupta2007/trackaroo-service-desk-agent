"""Advisor cockpit API (/cockpit/...): the queue, one conversation, notes, field changes, handovers,
reply drafts, and gated live runs.

Nothing here changes POST /process. Live runs and AI reply suggestions spend the Groq key, so they need
COCKPIT_ACCESS_TOKEN (sent as "Authorization: Bearer <token>") and live runs have a daily cap. Without
access, visitors can browse, write notes and get simple (template) replies, which spend no tokens.
"""
import hmac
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
_PLAIN_FALLBACK = [  # why a suggestion is a simple reply, in the advisor's words
    ("live suggestions need advisor access", "AI suggestions need advisor access"),
    ("/process is running", "the system is busy with new chats"),
    ("daily draft token cap", "today's AI suggestion limit is used up"),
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

    def has_access(request):
        token = settings.cockpit_access_token
        scheme, _, given = request.headers.get("authorization", "").partition(" ")
        return bool(token) and scheme.lower() == "bearer" and hmac.compare_digest(given.encode(), token.encode())

    def load(request, conversation_id):
        store = request.app.state.store
        conv = store.conversation(conversation_id)
        return store, conv

    def show(store, conv):
        return view.detail(conv, store.activity(conv["id"]), store.reply_draft(conv["id"]))

    @router.get("/access")
    async def access(request: Request):
        allowed = has_access(request)
        left = max(0, settings.cockpit_live_runs_per_day - request.app.state.store.live_runs_since())
        return {"live_runs": allowed and left > 0, "live_runs_left_today": left if allowed else 0,
                "ai_suggestions": allowed}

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
        allowed = has_access(request)
        if allowed:
            wait = drafts.admit()
            if wait is not None:
                return JSONResponse({"error": "Too many AI suggestions just now; try again in a minute"},
                                    status_code=429, headers={"Retry-After": str(int(wait + 0.999))})
        current = view.current_ticket(conv["agent_ticket"], store.activity(conv["id"], "change"))
        if ticket_error(current, conv["thread"]):
            return _error("This ticket can't be used for a reply", 422)
        result = await suggest_reply(conv["thread"], current, request.app.state.llm, drafts, settings,
                                     busy=busy(), model_allowed=allowed, tools=request.app.state.tools,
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
        """Process a new thread with the agent and store it. Spends the Groq key: access + daily cap."""
        if not settings.cockpit_access_token:
            return _error("Live runs are switched off on this server", 403)
        if not has_access(request):
            return _error("Live runs need advisor access", 403)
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
        # shortcut: the cap is checked before the run, so parallel runs can pass it by a few; fine for a demo
        if store.live_runs_since() >= settings.cockpit_live_runs_per_day:
            return _error("Today's live-run limit is used up; try again tomorrow", 429)
        record = {}
        with running():
            ticket = await process_thread(thread, request.app.state.tools, request.app.state.llm, settings,
                                          trace=record)
        record["highlights"] = view.recorded_highlights(thread)
        conversation_id, _ = store.add_conversation(
            thread, ticket, "live", {"model": settings.llm_model, "prompt_sha256": PROMPT_SHA256,
                                     "latency_ms": record["latency_ms"]}, decision_record=record)
        return {**show(store, store.conversation(conversation_id)), "already_stored": False}

    return router

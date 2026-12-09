"""HTTP API. POST /process takes one thread (schema/thread.schema.json) and returns one ticket.

Run: uvicorn service_desk.app:app --port 8000   (from the agent/ directory)
"""
import logging
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime

from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from service_desk.cockpit_api import build_router
from service_desk.cockpit_store import CockpitStore
from service_desk.config import Settings
from service_desk.extraction import PROMPT_SHA256
from service_desk.llm_client import GroqClient
from service_desk.pipeline import process_thread
from service_desk.reply_drafts import DraftBudget, suggest_reply, ticket_error
from service_desk.tools_client import ToolsClient

settings = Settings.from_env()
logging.basicConfig(level=settings.log_level, format="%(asctime)s %(name)s %(levelname)s %(message)s")
_THREAD_KEYS = {"thread_id", "dealership", "now", "messages"}
_MESSAGE_KEYS = {"id", "channel", "sender", "phone", "ts", "type", "text"}
drafts = DraftBudget(settings.suggest_rpm, settings.suggest_daily_tokens)  # /suggest_reply's own quota
_processing = 0  # /process requests in flight; drafts never use the model while one runs


@asynccontextmanager
async def lifespan(app):
    app.state.tools = ToolsClient(settings.mock_tools_url)
    app.state.llm = GroqClient.from_settings(settings)  # fails fast on a wrong LLM_PROVIDER
    app.state.store = CockpitStore(settings.cockpit_db_path)
    if settings.cockpit_seed_demo:
        logging.getLogger(__name__).info("cockpit: %d demo examples loaded", app.state.store.seed_demo_examples())
    yield
    app.state.store.close()
    await app.state.tools.aclose()
    await app.state.llm.aclose()


app = FastAPI(title="Service desk agent", lifespan=lifespan)


@contextmanager
def _cockpit_run():
    """Marks a cockpit live run as processing, like /process, so drafts leave the model to it."""
    global _processing
    _processing += 1
    try:
        yield
    finally:
        _processing -= 1


def thread_error(thread):
    """Why the body is not a usable thread, or None. Checks only what the pipeline relies on."""
    if not isinstance(thread, dict) or not _THREAD_KEYS <= thread.keys():
        return "thread needs " + ", ".join(sorted(_THREAD_KEYS))
    if not all(isinstance(thread[k], str) for k in ("thread_id", "dealership", "now")):
        return "thread_id, dealership and now must be strings"
    msgs = thread["messages"]
    if not isinstance(msgs, list) or not msgs or not all(isinstance(m, dict) and _MESSAGE_KEYS <= m.keys()
                                                         for m in msgs):
        return "messages must be a non-empty list of objects with " + ", ".join(sorted(_MESSAGE_KEYS))
    if not all(isinstance(m[k], str) for m in msgs for k in _MESSAGE_KEYS):
        return "every message field must be a string"
    try:
        datetime.fromisoformat(thread["now"])
    except (TypeError, ValueError):
        return "now must be an ISO 8601 date-time"
    return None


@app.get("/healthz")
@app.head("/healthz", include_in_schema=False)
async def liveness():
    """Liveness for uptime monitors and platform health checks: no model, tool or quota use, no config."""
    return {"status": "ok"}


@app.get("/health")
async def health():
    return {"status": "ok", "config": {**settings.public(), "prompt_sha256": PROMPT_SHA256},
            "suggest_reply_usage": drafts.snapshot()}


@app.post("/process")
async def process(request: Request):
    try:
        thread = await request.json()
    except ValueError:
        return JSONResponse({"error": "body is not JSON"}, status_code=400)
    error = thread_error(thread)
    if error:
        return JSONResponse({"error": error}, status_code=422)
    global _processing
    _processing += 1
    try:
        return await process_thread(thread, request.app.state.tools, request.app.state.llm, settings)
    finally:
        _processing -= 1


@app.post("/suggest_reply")
async def suggest(request: Request):
    """Draft a reply for the advisor to review. Body: {"thread": <thread>, "ticket": <ticket from /process>}.

    Never sends anything, never creates or changes a ticket, and is never called by /process. A slot the
    ticket could not book is checked read-only (GET /slot_availability) to offer the nearest open ones.
    """
    try:
        body = await request.json()
    except ValueError:
        return JSONResponse({"error": "body is not JSON"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"error": "body must be {thread, ticket}"}, status_code=422)
    error = thread_error(body.get("thread")) or ticket_error(body.get("ticket"), body["thread"])
    if error:
        return JSONResponse({"error": error}, status_code=422)
    wait = drafts.admit()
    if wait is not None:
        return JSONResponse({"error": "draft rate limit reached"}, status_code=429,
                            headers={"Retry-After": str(int(wait + 0.999))})
    return await suggest_reply(body["thread"], body["ticket"], request.app.state.llm, drafts, settings,
                               busy=_processing > 0, tools=request.app.state.tools)


WEB_DIR = Path(__file__).with_name("web")
_NO_CACHE = {"Cache-Control": "no-cache"}  # revalidate pages and assets, so a redeploy never mixes old and new


class _Assets(StaticFiles):
    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"  # revalidate, so a redeploy never serves an old script
        return response


app.mount("/assets", _Assets(directory=WEB_DIR / "assets"), name="assets")


@app.get("/", include_in_schema=False)
async def landing_page():
    return FileResponse(WEB_DIR / "landing.html", headers=_NO_CACHE)


@app.get("/app", include_in_schema=False)
@app.get("/app/", include_in_schema=False)
async def cockpit_page():
    return FileResponse(WEB_DIR / "cockpit.html", headers=_NO_CACHE)


app.include_router(build_router(settings, drafts, busy=lambda: _processing > 0, running=_cockpit_run,
                                thread_error=thread_error))

"""HTTP API. POST /process takes one thread (schema/thread.schema.json) and returns one ticket.

Run: uvicorn service_desk.app:app --port 8000   (from the agent/ directory)
"""
import logging
from contextlib import asynccontextmanager
from datetime import datetime

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from service_desk.config import Settings
from service_desk.extraction import PROMPT_SHA256
from service_desk.llm import GroqClient
from service_desk.pipeline import process_thread
from service_desk.tools import ToolsClient

settings = Settings.from_env()
logging.basicConfig(level=settings.log_level, format="%(asctime)s %(name)s %(levelname)s %(message)s")
_THREAD_KEYS = {"thread_id", "dealership", "now", "messages"}
_MESSAGE_KEYS = {"id", "channel", "sender", "phone", "ts", "type", "text"}


@asynccontextmanager
async def lifespan(app):
    app.state.tools = ToolsClient(settings.mock_tools_url)
    app.state.llm = GroqClient.from_settings(settings)  # fails fast on a wrong LLM_PROVIDER
    yield
    await app.state.tools.aclose()
    await app.state.llm.aclose()


app = FastAPI(title="Service desk agent", lifespan=lifespan)


def thread_error(thread):
    """Why the body is not a usable thread, or None. Checks only what the pipeline relies on."""
    if not isinstance(thread, dict) or not _THREAD_KEYS <= thread.keys():
        return "thread needs " + ", ".join(sorted(_THREAD_KEYS))
    msgs = thread["messages"]
    if not isinstance(msgs, list) or not msgs or not all(isinstance(m, dict) and _MESSAGE_KEYS <= m.keys()
                                                         for m in msgs):
        return "messages must be a non-empty list of objects with " + ", ".join(sorted(_MESSAGE_KEYS))
    try:
        datetime.fromisoformat(thread["now"])
    except (TypeError, ValueError):
        return "now must be an ISO 8601 date-time"
    return None


@app.get("/health")
async def health():
    return {"status": "ok", "config": {**settings.public(), "prompt_sha256": PROMPT_SHA256}}


@app.post("/process")
async def process(request: Request):
    try:
        thread = await request.json()
    except ValueError:
        return JSONResponse({"error": "body is not JSON"}, status_code=400)
    error = thread_error(thread)
    if error:
        return JSONResponse({"error": error}, status_code=422)
    return await process_thread(thread, request.app.state.tools, request.app.state.llm, settings)

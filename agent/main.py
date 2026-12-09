"""Service desk agent: POST /process takes one thread (schema/thread.schema.json), returns one ticket."""
import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from llm import LLMClient
from pipeline import process_thread
from tools import ToolsClient

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(name)s %(levelname)s %(message)s")
MSG_KEYS = {"id", "channel", "sender", "phone", "ts", "type", "text"}


@asynccontextmanager
async def lifespan(app):
    app.state.tools = ToolsClient(os.getenv("MOCK_TOOLS_URL", "http://localhost:8081"))
    app.state.llm = LLMClient.from_env()
    yield
    await app.state.tools.aclose()
    await app.state.llm.aclose()


app = FastAPI(title="Service desk agent", lifespan=lifespan)


def _bad_thread(t):
    if not isinstance(t, dict) or not {"thread_id", "dealership", "now", "messages"} <= t.keys():
        return "thread needs thread_id, dealership, now, messages"
    msgs = t["messages"]
    if not isinstance(msgs, list) or not msgs or not all(isinstance(m, dict) and MSG_KEYS <= m.keys() for m in msgs):
        return "messages must be a non-empty list of messages with " + ", ".join(sorted(MSG_KEYS))
    return None


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.post("/process")
async def process(request: Request):
    try:
        thread = await request.json()
    except ValueError:
        return JSONResponse({"error": "body is not JSON"}, status_code=400)
    err = _bad_thread(thread)
    if err:
        return JSONResponse({"error": err}, status_code=422)
    return await process_thread(thread, request.app.state.tools, request.app.state.llm)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=int(os.getenv("PORT", "8000")))

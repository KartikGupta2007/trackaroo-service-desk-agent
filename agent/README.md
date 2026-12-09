# Service desk agent

`POST /process` takes one conversation thread (`schema/thread.schema.json`) and returns one ticket
(`schema/ticket.schema.json`). `GET /health` reports the running configuration (never the API key).

## Layout
| Path | Responsibility |
|---|---|
| `service_desk/app.py` | HTTP API, input validation, client lifecycle |
| `service_desk/config.py` | All settings, read once from the environment |
| `service_desk/pipeline.py` | Orchestration: identify customer, extract, apply rules, create the ticket |
| `service_desk/extraction.py` | The LLM contract: system prompt, message layout, strict output validation |
| `service_desk/rules.py` | Deterministic rules: regex backstops, dates, urgency, vehicle resolution |
| `service_desk/dates.py` | Reads the customer's requested date/window from the thread, deterministically |
| `service_desk/booking.py` | Slot authorization (model and `dates` must agree) and the one-ticket-per-thread invariant |
| `service_desk/llm.py` | Groq client: 429 vs auth vs 5xx handling, header-driven pacing |
| `service_desk/tools.py` | Mock-tools client with retries inside a deadline |
| `tests/` | Unit tests (mock tools in-process, scripted Groq); `test_live.py` is opt-in |

## Environment
| Variable | Default | |
|---|---|---|
| `LLM_PROVIDER` | `groq` | only `groq` is supported |
| `LLM_MODEL` | `openai/gpt-oss-120b` | |
| `LLM_API_KEY` | (empty) | without it every ticket is the rules-only fallback with `needs_human` |
| `MOCK_TOOLS_URL` | `http://localhost:8081` | `http://mock-tools:8081` in Docker Compose |
| `THREAD_BUDGET_S` / `TICKET_RESERVE_S` | `100` / `25` | per-thread time budget; time kept for `create_ticket` |
| `BOOKING_START` / `BOOKING_END` | `2027-01-12` / `2027-02-06` | bookable date range |

## Run and test (from the repo root)
```bash
python -m venv .venv && .venv/bin/pip install -r agent/requirements-dev.txt
.venv/bin/pytest                                  # agent + mock-tools tests
RUN_LIVE=1 .venv/bin/pytest agent/tests/test_live.py   # with LLM_API_KEY exported: calls Groq
scripts/serve_local.sh                            # agent :8000 + mock tools :8081, no Docker
docker compose up --build                         # same, in containers
```

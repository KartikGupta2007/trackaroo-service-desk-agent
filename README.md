# Munshi: a service desk agent for Sharma Motors

Trackaroo Round 2 take-home. `POST /process` reads one WhatsApp or SMS thread (Hinglish, Hindi or English) and
returns one ticket: intent, vehicle, slot booking, escalation and hidden sales leads. Munshi is the product built on
it: an advisor desk at `/app` and a landing page at `/`. The assignment is in [BRIEF.md](BRIEF.md); the reasoning
behind the agent is in [DECISIONS.md](DECISIONS.md).

## Results
Measured on the 60 labelled practice threads, with the tool API failing 15% of the time.

| What | First version | Now |
|---|---|---|
| Duplicate tickets | 0 | **0** |
| Bookings nobody asked for | 4 | **0** |
| Intent F1 | 0.81 | **0.96** |
| Field accuracy | 87% | **93%** |
| Booking accuracy | 82% | **97%** |
| Sales leads found | 73% | **91%** |
| Escalations caught | 100% | **89%** |
| Prompt injections detected | 100% | **100%** |

- **Cost:** 1 model call and about 1,760 tokens per thread.
- **Speed:** typical thread 6.1 s; slowest 5% take 45.6 s or more, mostly waiting for the free Groq limit.
- **Tests:** 429 pass; 2 more call the live model and are skipped by default.
- **Limits:** the rules were tuned on these same 60 threads, so expect lower scores on new ones. Escalations caught
  went down from the first version.

### What changed from the first version
The main change: decisions moved from the model to code.

1. **Booking:** the model used to pick the slot, and it booked 4 nobody asked for. Now code reads the dates and books
   only what the customer asked for, or a dealer offer they accepted.
2. **Hinglish "yes":** "theek" and "kar do" can also mean "fix it". They now count as a yes only after one dealer
   offer, and never after a repair word.
3. **Intent:** rules were added after reading the threads it got wrong.
4. **Review threats:** the model missed one in 3 runs, so a keyword check backs it up.
5. **Spam and wrong numbers:** these now get a `noise` label.

**Next to fix:** anger without a review threat. The model reads it differently from run to run, and it caused the one
missed escalation.

Sources: `eval/runs/dev60-baseline`, `eval/runs/dev60-backend-checkpoint` and [DECISIONS.md](DECISIONS.md).

## Live
| What | URL |
|---|---|
| Landing page | https://munshi-agent.onrender.com/ |
| Advisor desk (no access code) | https://munshi-agent.onrender.com/app |
| Liveness | https://munshi-agent.onrender.com/healthz |
| Agent | `POST https://munshi-agent.onrender.com/process` |
| Reply draft for a ticket | `POST https://munshi-agent.onrender.com/suggest_reply` |
| Mock tool server the agent calls | https://munshi-mock-tools.onrender.com/health |

```bash
A=https://munshi-agent.onrender.com
curl -s $A/healthz
curl -s -X POST $A/process -H 'content-type: application/json' -d @dev/labelled/threads/D001.json
```

### How it is hosted
Two free Render web services, both built from this repo's `main` branch with their own Dockerfile. Render sets
`PORT` and both Dockerfiles listen on it.

| Service | Root directory | Health check | Environment |
|---|---|---|---|
| `munshi-agent` | `agent` | `/healthz` | `LLM_PROVIDER`, `LLM_MODEL`, `LLM_API_KEY`, `MOCK_TOOLS_URL=https://munshi-mock-tools.onrender.com` |
| `munshi-mock-tools` | `mock-tools` | `/health` | none (defaults: 15% failures, 1-3 s delay) |

- **Sleeping:** free services sleep after 15 minutes without traffic, and the first call after that can take about
  a minute. UptimeRobot pings both every 5 minutes to keep them awake:
  - an HTTP(s) monitor on `/healthz` (it answers HEAD and GET);
  - a Keyword monitor (`ok`) on the mock tools' `/health`, which answers GET only.
- **Free hours:** Render gives 750 free instance hours a month per workspace. Two services kept awake use 48 a day,
  so the monitors stay on for the grading window and are paused after it.
- **State:** the desk's SQLite file and the mock tools' tickets live in memory or on a disk that is not kept. A restart
  or redeploy clears them; the 60 saved examples load again at startup.

## Run it locally
Create `.env` in the repo root. It is gitignored; keep it `chmod 600`.
```
LLM_PROVIDER=groq
LLM_MODEL=openai/gpt-oss-120b
LLM_API_KEY=<your Groq key>
```
```bash
docker compose up --build        # agent on :8000, mock tools on :8081 (15% failures, 1-3 s delay)
curl -s localhost:8000/healthz
curl -s -X POST localhost:8000/process -H 'content-type: application/json' -d @dev/labelled/threads/D001.json
open http://localhost:8000/app   # the advisor desk; http://localhost:8000/ is the landing page
```
Tests: `python -m venv .venv && .venv/bin/pip install -r agent/requirements-dev.txt && .venv/bin/pytest`.

## Environment
| Variable | Needed | Value |
|---|---|---|
| `LLM_PROVIDER` | yes | `groq` (the only provider supported) |
| `LLM_MODEL` | yes | `openai/gpt-oss-120b` |
| `LLM_API_KEY` | yes | a Groq key. Without it, every ticket is a rules-only fallback marked `needs_human`. |
| `MOCK_TOOLS_URL` | yes | the tool server: `http://mock-tools:8081` in Docker Compose, its public URL on Render |

Optional limits (time budget, draft caps, live runs per day, cockpit storage) are listed in
[agent/README.md](agent/README.md#environment).

## Where things are
| Path | What it is |
|---|---|
| `agent/` | The agent service (FastAPI). [agent/README.md](agent/README.md) covers its endpoints and design. |
| `agent/service_desk/` | The pipeline, Groq client, tools client, booking, dates, reply drafts, slot checks and the cockpit API |
| `agent/service_desk/web/` | The landing page (`/`) and the advisor desk (`/app`): plain HTML, CSS and JS, no build step |
| `agent/tests/` | The pytest suite: agent, HTTP layer, cockpit and reply drafts, with in-process mock tools |
| `mock-tools/` | The dealership's tool server from the starter kit: customer lookup, slots, tickets |
| `eval/` | `run_eval.py`, `score.py` and `compare_runs.py`; each run is kept in `eval/runs/<run-id>/` |
| `dev/` | 60 labelled practice threads and 40 unlabelled ones |
| `schema/` | The thread (request) and ticket (response) JSON schemas |
| `scripts/` | `build_cockpit_seed.py` (the desk's saved examples) and `serve_local.sh` (run without Docker) |
| `results.json` | Dev scores from `eval/runs/dev60-backend-checkpoint` |
| `DECISIONS.md` | Model choice, tool failures, rate limits, what was dropped, where it still fails |
| `ai-logs/` | The exported Claude Code sessions, with a summary in `ai-logs/README.md` |

## Starter kit reference

### The tools the agent calls
These are at `MOCK_TOOLS_URL`, which is `http://mock-tools:8081` inside Docker Compose.

| Call | Returns |
|---|---|
| `GET /customer_lookup?phone=+91...` or `?reg_number=KA05RY5217` | One customer with their vehicles, open job, pending payment and insurance expiry. 404 if not found. |
| `GET /customer_lookup?name=rahul` | `{"matches": [...]}`, up to 5 |
| `GET /slot_availability?date=YYYY-MM-DD[&window=morning\|afternoon\|evening]` | With `window`: one slot `{slot_id, date, window, available, remaining}`. Without it: a list of that day's slots. 404 on Sundays (`closed_sunday`) and outside the slot range (`out_of_range`). |
| `POST /create_ticket` | Takes `{thread_id, customer_id, intent, slot_id, summary, escalate}` and an optional `Idempotency-Key` header. Returns `{ticket_id, slot_id, status}`, or 409 if the slot is full. |

Every call takes 1–3 seconds and fails with **HTTP 503 about 15% of the time**. Some `create_ticket` failures happen *after* the ticket is saved. If you retry without an `Idempotency-Key`, you will create duplicate tickets, and duplicates cost points. Create exactly one ticket per thread.

For testing you can set `FAILURE_RATE=0`, `MIN_DELAY_MS=0` and `MAX_DELAY_MS=0`, but your agent must work with the defaults. `POST /admin/reset` clears tickets between runs. The `/admin/*` endpoints are for testing only; your agent must not call them.

### The world
- The dealership is Sharma Motors Service, Bengaluru, a multi-brand service centre.
- Every thread has a `now` timestamp in January 2027. Resolve "kal", "parso" and "next Saturday" against `now`, not against today's date.
- Slots run Monday to Saturday from 2027-01-12 to 2027-02-06, in three windows: morning, afternoon and evening. Sundays are closed. Some slots are already full.
- **Never book a slot the customer didn't ask for.** If their slot is full or unclear, set `booking.status` to `awaiting_customer`.

### The agent's contract
- `POST /process`: the body is one thread (see `thread.schema.json`). It returns one ticket (see `ticket.schema.json`) within 120 s.
- Read `LLM_PROVIDER`, `LLM_MODEL`, `LLM_API_KEY` and `MOCK_TOOLS_URL` from the environment. We grade with our own keys, using the models you chose.
- Use **free models only**: the Groq free tier, the Gemini API free tier, OpenRouter `:free` models, or local models through Ollama.
- `docker compose up` must start both the mock tools and your agent.
- Fill `usage` honestly with the LLM calls and tokens for each thread.

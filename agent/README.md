# Service desk agent

`POST /process` takes one conversation thread (`schema/thread.schema.json`) and returns one ticket
(`schema/ticket.schema.json`). `GET /health` reports the running configuration (never the API key) and the
`/suggest_reply` usage counters. `GET|HEAD /healthz` is a bare liveness check (`{"status": "ok"}`, no model, tool or
quota use) for uptime monitors such as UptimeRobot and for platform health checks.

`POST /suggest_reply` takes `{"thread": <thread>, "ticket": <the ticket /process returned>}` and returns a
reply **draft for the advisor to review**: `{draft, source: "model"|"template", fallback_reason,
review_required: true, auto_send: false, grounded_on, slot_check, language, usage}`. It never sends anything,
never creates or changes a ticket, and `/process` never calls it.
- Voice: the dealership employee writing to the customer in first person, in the customer's language. It
  confirms a real booking, asks for a missing day, time or car, or, when the ticket's slot was not booked,
  says what the booking system shows now and offers the two open slots nearest the one asked for.
- Slot check (`slot_check`): read-only `GET /slot_availability`, never `create_ticket`, so a draft reserves
  nothing. A slot is called full or closed only when the check saw it so; offers are only slots the check saw
  open, nearest first, and a day whose check failed stops any farther offer. If the check fails the draft says
  the advisor is checking and will confirm. In the cockpit, saved examples are labelled as checked against the
  demo booking system as it is now; new chats as checked in the live booking system.
- Grounding: the draft may state only the ticket's facts (booking status, slot, ticket number, escalation,
  sales interest). The thread is passed fenced as untrusted text, for tone and language only.
- Guard: every model draft is checked in code. It is replaced by a template built from the ticket when it
  promises money off, a waiver, free service, a refund or a payment change; names a price, a clock time, a
  date or a number that is not in the ticket or the dealer's own messages; claims a booking the ticket
  does not have; or repeats an instruction or a link.
- Quota: drafts share the provider key with `/process`, so they have their own caps (see Environment).
  They make no model call while a `/process` request runs, when the provider's minute window is low, or
  when the daily draft token cap is spent; they never wait on a 429. Over the per-minute cap the endpoint
  returns 429 with `Retry-After`.

## Advisor cockpit API (`/cockpit/...`)
Storage and endpoints for the advisor cockpit UI. `POST /process` is not changed by any of it.
- **Storage:** SQLite (`COCKPIT_DB_PATH`). The agent's ticket is stored once and never changed. Advisor notes,
  field changes, handovers and reply saves go in an append-only activity log beside it. Each conversation has
  one reply draft.
- **Hosting:** on Render (`https://munshi-agent.onrender.com`) the disk is ephemeral. The database is lost on every
  redeploy or restart. The demo examples are loaded again at startup, but advisor work saved on the server is gone.
- **Demo examples:** at startup the 60 conversations from `eval/runs/dev60-backend-checkpoint` load as
  "Saved example". They come from the bundle `service_desk/demo_data/`, rebuilt with
  `scripts/build_cockpit_seed.py`. Loading them makes no model or tool calls, and they carry no gold labels.
  Their "how we decided" record was not kept in that run, so the cockpit says so. It shows only the agent's
  answers and the sales words it quoted.
- **No access code:** anyone can browse, add notes, get AI reply suggestions and run live chats. Live runs and
  AI suggestions spend the Groq key, so they have daily caps (`COCKPIT_LIVE_RUNS_PER_DAY`, `SUGGEST_DAILY_TOKENS`;
  live runs still in progress count too). When a cap or Groq's own daily limit ("per day" in its 429) is used up,
  live runs return 429 "No AI credits left for today" and suggestions fall back to simple (template) replies.

| Endpoint | What it does |
|---|---|
| `GET /cockpit/access` | whether AI is on, AI suggestions are available, live runs left today, and `no_credits_left` |
| `GET /cockpit/options` | the fields an advisor may change, with their choices in plain words |
| `GET /cockpit/tickets?status=open\|all\|to_review\|taken\|with_manager\|done&attention=legal\|safety\|upset\|check\|any&how_soon=high\|medium\|low&origin=&q=` | the queue: legal, unsafe, upset and please-check first, then Urgent / Soon / No rush, oldest first; plus counts |
| `GET /cockpit/tickets/{id}` | the chat with highlights, plain fields, advisor changes, "how we decided", notes, history, the reply, `agent_ticket` (as returned) and `current_ticket` (with changes) |
| `POST /cockpit/tickets/{id}/notes` | `{advisor, text}` |
| `POST /cockpit/tickets/{id}/status` | `{advisor, status: to_review\|taken\|with_manager\|done, note?}`: take it, pass to manager, mark done |
| `POST /cockpit/tickets/{id}/changes` | `{advisor, field, value, reason?}` for topic, problem area, how soon, mood, needs manager, sales chance, day and time asked. Bookings can't be changed; add a note instead |
| `POST /cockpit/tickets/{id}/reply/suggestion` | `{advisor, replace?}`: a reply to review; it never overwrites a saved reply unless `replace` is set |
| `PUT /cockpit/tickets/{id}/reply` | `{advisor, text, status: draft\|reviewed\|copied}`: review and copy, never send |
| `POST /cockpit/threads` | live run (daily cap, no code): process a new thread and store it with what was recorded while deciding |

## Layout
| Path | Responsibility |
|---|---|
| `service_desk/app.py` | HTTP API, input validation, client lifecycle |
| `service_desk/config.py` | All settings, read once from the environment |
| `service_desk/pipeline.py` | Orchestration: identify customer, extract, apply rules, create the ticket |
| `service_desk/extraction.py` | The LLM contract: system prompt, message layout, strict output validation |
| `service_desk/risk_signals.py` | Regex backstops OR-ed with the model: injection, legal threats, public-review threats |
| `service_desk/vehicles.py` | Registration numbers; matching a vehicle mention to the customer's DB vehicles |
| `service_desk/urgency.py` | Urgency buckets from slot, deadline, insurance expiry and escalation |
| `service_desk/quotes.py` | Checks that words the model quotes are really the customer's |
| `service_desk/dates.py` | Reads the customer's requested date/window from the thread, deterministically; prompt calendar |
| `service_desk/booking.py` | Slot authorization (model and `dates` must agree) and the one-ticket-per-thread invariant |
| `service_desk/llm_client.py` | Groq client: 429 vs auth vs 5xx handling, header-driven pacing, one call at a time |
| `service_desk/tools_client.py` | Mock-tools client with retries inside a deadline |
| `service_desk/cockpit_store.py` | Cockpit SQLite storage: conversations, advisor activity, reply drafts, demo seeding |
| `service_desk/cockpit_view.py` | Plain-word labels, queue order, advisor changes on top of the agent ticket, highlights |
| `service_desk/cockpit_api.py` | `/cockpit/...` routes, access token and live-run cap |
| `service_desk/web/` | Landing page (`/`) and advisor desk (`/app`): plain HTML, CSS and JS, no build step |
| `service_desk/demo_data/` | Saved dev examples for the cockpit (built by `scripts/build_cockpit_seed.py`) |
| `service_desk/reply_drafts.py` | `/suggest_reply`: grounded drafts, the deterministic draft guard, templates, draft quota |
| `service_desk/slot_offers.py` | Read-only availability check for drafts: asked slot open, full or closed; two nearest open slots |
| `tests/` | Unit tests: `harness.py` runs the mock tools in-process and scripts Groq; `test_live.py` is opt-in |

## Environment
| Variable | Default | |
|---|---|---|
| `LLM_PROVIDER` | `groq` | only `groq` is supported |
| `LLM_MODEL` | `openai/gpt-oss-120b` | |
| `LLM_API_KEY` | (empty) | without it every ticket is the rules-only fallback with `needs_human` |
| `MOCK_TOOLS_URL` | `http://localhost:8081` | `http://mock-tools:8081` in Docker Compose |
| `THREAD_BUDGET_S` / `TICKET_RESERVE_S` | `100` / `25` | per-thread time budget; time kept for `create_ticket` |
| `BOOKING_START` / `BOOKING_END` | `2027-01-12` / `2027-02-06` | bookable date range |
| `SUGGEST_RPM` | `6` | `/suggest_reply` requests per rolling minute (then 429) |
| `SUGGEST_DAILY_TOKENS` | `20000` | model tokens per rolling 24 h for drafts (10% of Groq's free 200K/day); then templates |
| `SUGGEST_MIN_WINDOW_TOKENS` | `3000` | no draft model call when the provider's minute window has less left |
| `SUGGEST_MAX_TOKENS` | `400` | completion cap per draft |
| `COCKPIT_DB_PATH` | `<tmp>/service-desk-cockpit.sqlite3` | cockpit SQLite file (ephemeral on Render) |
| `COCKPIT_SEED_DEMO` | `1` | load the saved dev examples at startup |
| `COCKPIT_LIVE_RUNS_PER_DAY` | `20` | cap on cockpit live runs per rolling 24 h |

## Setup and run (from the repo root)
Create `.env` in the repo root (it is gitignored; keep it `chmod 600`):
```
LLM_PROVIDER=groq
LLM_MODEL=openai/gpt-oss-120b
LLM_API_KEY=<your Groq key>
```
```bash
docker compose up --build                         # agent :8000 + mock tools :8081 (15% failures, 1-3 s delay)
curl -s localhost:8000/health
curl -s -X POST localhost:8000/process -H 'content-type: application/json' -d @dev/labelled/threads/D001.json
```

## Test and evaluate (from the repo root)
```bash
python -m venv .venv && .venv/bin/pip install -r agent/requirements-dev.txt
.venv/bin/pytest                                  # agent + mock-tools tests
RUN_LIVE=1 .venv/bin/pytest agent/tests/test_live.py   # with LLM_API_KEY exported: calls Groq
scripts/serve_local.sh                            # agent :8000 + mock tools :8081, no Docker
```
Eval runs (each in its own folder, never overwritten; raw outputs, config with git commit, score and report):
```bash
docker compose up -d --build
FAILURE_RATE=0.15 MIN_DELAY_MS=1000 MAX_DELAY_MS=3000 \
  .venv/bin/python eval/run_eval.py --run-id <new-id>          # resets the mock tools, runs dev/labelled
.venv/bin/python eval/compare_runs.py eval/runs/<before> eval/runs/<after>
```
The env variables only label the run's config; the failure settings themselves come from `docker-compose.yml`.
`results.json` in the repo root is `score.py --json` output from the run named in its `run_id`.
Capacity math for the hidden set, the rate-limit strategy and the known failures are in `DECISIONS.md`.

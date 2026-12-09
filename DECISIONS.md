# Decisions

## Model
Groq `openai/gpt-oss-120b` (free tier), `reasoning_effort=low`, temperature 0, JSON mode, **one call per thread**. One
call must read Hinglish, Hindi and voice transcripts and fill about 20 fields. We did not compare smaller models on dev.
The model only reads. Code validates its JSON and decides booking, escalation, urgency and customer matching.

## Tickets and tool failures
Each thread gets **at most one ticket**: no duplicates, because every retry and re-post of a thread uses the same
idempotency key, `sha256(dealership|thread_id)`. Tool calls retry a limited number of times. If the tool server fails
on every retry, the agent cannot confirm a ticket. It returns a schema-valid ticket with `ticket_id: null` and
`needs_human: true`. A later re-post finds the same ticket, if the server saved one. Dev, 15% tool failures: 0 duplicates.

## Rate limits
- **429:** the client waits for `retry-after`, else backs off, while the 100 s thread budget allows. Then it falls back
  to a rules-only ticket with `needs_human`. **401/403:** no retry. **5xx:** one retry.
- **Pacing:** the client reads Groq's remaining-token headers and waits, instead of spending a request on a 429.
  The checkpoint run waited for the whole minute window (p95 45.6 s). It now waits only for the tokens it is short
  of (the window refills steadily) and sends one model call at a time. Not re-measured, to keep the frozen numbers.
- **`/suggest_reply`** has its own caps (6/min, 20K tokens/day). It never calls the model while `/process` runs.
- **200 hidden threads on one free key** (limits: 30 RPM, 1K RPD, 8K TPM, 200K TPD; measured 1,763 tokens and 1 call
  per thread). Requests are fine. Tokens per minute allow about 4.5 threads/min, so 200 threads take 45 min or more.
  **The daily token limit is uncertain:**
  - If every prompt token counts, 200 threads need about 353K tokens, and the key runs out after about 113 threads.
    Later threads then get rules-only tickets.
  - Groq says cached tokens do not count. It reported 1,024–1,280 of our 1,464 prompt tokens as cached. That would
    make 200 threads fit, but the rate-limit headers did not confirm it.

  We plan for the worse case. Next step: about 1K tokens per thread.

## Tried and dropped
- **Trusting the model's slot.** The baseline booked 4 slots nobody asked for. Now code reads the dates, and the model
  must agree with the customer's request or an accepted dealer offer. Since then: 0 unauthorized bookings.
- **Checking slot availability before booking.** `create_ticket` is the authority; when the slot is full it returns
  409. (Reply drafts do check availability, read-only, after the ticket exists: see below.)
- **Model-only escalation for review threats.** It missed one in 3 runs; a regex backstop was added.
- **"theek" / "kar do" as acceptance.** They also mean "fix it". Now only after one dealer offer, never after a repair word.
- **Abstaining on spam and wrong numbers.** These now get a `noise` label instead.

## Advisor desk and replies
- **No access code anywhere.** `/process`, `/suggest_reply` and the desk at `/app` are open, so graders can try it all.
  Daily caps protect the Groq key instead: 20 live runs from the desk and 20K draft tokens. When a cap or Groq's own
  daily limit is used up, the desk says "No AI credits left for today" and gives simple replies. AI replies are
  written only when the advisor clicks the button, never on opening a chat.
- **Replies are never sent.** The advisor ticks "I have read this reply" before Copy works. A model draft that names a
  price, a date or a booking the ticket does not have is replaced by a template built from the ticket.
- **Unbooked slots:** the draft checks availability with read-only `GET /slot_availability` and offers the two open
  slots nearest the one asked for. It says "full" only when the check saw it full; if the check fails it says the
  advisor will confirm. Saved examples are labelled as checked against the demo booking system as it is now.
- **The 60 saved dev examples** are loaded at startup so the desk works without spending tokens. Their notes are lost
  when the server restarts (Render's disk is not kept).
- **Hosting:** two free Render services (agent and mock tools), kept awake by UptimeRobot during grading so a cold
  start never eats a thread's 100 s budget. Free hours cover about 15 days of both running, so the pings are paused
  after grading.

## Dev results and where it still fails
`eval/runs/dev60-backend-checkpoint`: intent F1 0.961, field accuracy 0.928, **escalation recall 0.889**, lead recall
0.909. Expect lower on hidden data: we wrote the intent rules after reading dev failures (previous run: 0.807 / 0.883).
- **Full or deferred slots:** the model sometimes drops the slot, and 3 tickets abstain.
- **Anger without a review threat** changes from run to run (1 missed escalation). Mood is the weakest field.
- **Shared slots:** two threads want the last place in one slot.
- **Not read:** Hindi number words in dates and dd/mm dates.

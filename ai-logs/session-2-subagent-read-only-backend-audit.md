# Session 2 subagent read only backend audit



2026-12-09 15:34 UTC to 2026-12-09 15:38 UTC · 1 user messages · 18 tool calls

Exported from Claude Code. Screenshots, thinking, system reminders and harness records are left out; long tool inputs and results are trimmed; keys and personal details are redacted.

---
### User · 2026-12-09 15:34 UTC

Read-only audit of a Python/FastAPI take-home project. Do NOT edit, write or create any file, do NOT run evals, do NOT call any LLM/Groq API, do NOT run docker or start servers, do NOT call any /admin endpoint. Reading files and running read-only shell commands (cat, grep, wc, python one-liners that only read local files, pytest is NOT needed) is fine.

Repo root: /Users/kartikgupta/Desktop/Self/Self Made Projects/Trackaroo_Starter_Kit
Context:
- `agent/service_desk/` is a service-desk agent. `POST /process` turns one customer chat thread (Hindi/Hinglish/English, schema/thread.schema.json) into one ticket (schema/ticket.schema.json). Pipeline: rules pre-pass + parallel customer_lookup tool calls + ONE LLM call (Groq `openai/gpt-oss-120b`, JSON mode, reasoning_effort low) + deterministic post-processing + create_ticket with a deterministic idempotency key. Key files: pipeline.py, extraction.py (system prompt + output schema + message building), llm_client.py, dates.py, booking.py, risk_signals.py, tools_client.py, vehicles.py, urgency.py, config.py, app.py.
- `POST /suggest_reply` (reply_drafts.py) drafts an advisor-reviewed reply; for an unbooked slot it runs a read-only availability check in slot_offers.py (GET /slot_availability per day, rings of ±2 then ±7 days, nearest-first, a failed day blocks farther offers; 10 s budget SLOT_CHECK_S). tools_client.py retries 503/timeouts with exponential backoff (attempts=6, backoff_s=0.3).
- `mock-tools/app.py` is the provided mock server: every call sleeps 1–3 s and fails 15% of the time with 503 (some create_ticket 503s happen after commit).
- `eval/` has run_dev.py, score.py, compare.py and eval/runs/<run>/ folders. The committed dev result is results.json (run dev60-backend-checkpoint): avg_tokens 1763.5 per thread, avg_llm_calls 1.0, latency p50 6.1 s / p95 45.7 s, field_accuracy 0.928. Per-thread outputs with `usage` (prompt_tokens, completion_tokens) should be under eval/runs/dev60-backend-checkpoint/.
- Budget facts: Groq free tier for gpt-oss-120b ≈ 30 RPM, 1K RPD, 8K TPM, 200K tokens/day. Graders run ~200 hidden threads in a day with their own key. Goal: get ~1,763 tokens/thread toward ~1,000 so 200 threads fit in 200K/day WITHOUT relying on prompt-caching discounts. Note gpt-oss reasoning tokens count as completion tokens.
- The /process backend is "frozen": accuracy (field_accuracy, escalation/lead/injection recall, zero duplicate tickets, zero booking the customer did not ask for) must not regress. So prefer changes that cut tokens without changing what the model is asked to decide.

What I need from you:
1. Token usage: measure, from the eval run outputs, the split of prompt vs completion tokens (mean/median/p90) and how big the system prompt is versus the per-thread user content (read extraction.py's prompt and message-building code; estimate tokens as chars/4 for Latin and note Devanagari is costlier). Identify concrete, low-risk ways to cut tokens: e.g. prompt wording that is redundant, calendar/date tables or DB summaries sent in full when not needed, JSON output keys that could be shorter or dropped, max_tokens / reasoning_effort settings, sending fewer messages, etc. For each: exact location (file:line), estimated tokens saved per thread (with your arithmetic), accuracy risk (low/med/high) and why.
2. /suggest_reply slot-check latency: with 1–3 s mock delay per call and 15% 503s, estimate typical and worst-case latency of slot_offers.check_slots + ToolsClient retries; propose low-risk reductions (e.g. date-range query shape, ring sizes, concurrency, per-call timeout/attempts for read-only checks, early exit), with expected seconds saved and any honesty risk (we must never claim a slot is full without evidence or offer an unverified slot).
3. Edge cases, concurrency bottlenecks and error-handling gaps across agent/service_desk (including cockpit_api.py, cockpit_store.py SQLite usage under concurrent requests, app.py's _processing counter, DraftBudget, llm_client 429 handling, deadline math in pipeline.py, idempotency/booking paths). Only report things you can point to in code with a concrete failure scenario (inputs/state -> wrong result/crash). Rank by severity.

Output format: a concise report with three sections matching the above, each a ranked list (most impact first). Every item: file:line, the problem/opportunity, the concrete change, expected savings (tokens/thread or seconds) with arithmetic, risk level, and a one-line test that would prove it. End with your top 5 overall recommendations (high impact, low risk). Keep it under ~1,200 words. Do not pad; if something is fine, say so in one line.

**Tool: Bash**

`List source sizes and eval run folders`
~~~~
cd "/Users/kartikgupta/Desktop/Self/Self Made Projects/Trackaroo_Starter_Kit" && wc -l agent/service_desk/*.py mock-tools/app.py && ls eval/runs/ && ls eval/runs/dev60-backend-checkpoint | head -20
~~~~

**Tool: Bash**

`Read extraction prompt module`
~~~~
cd "/Users/kartikgupta/Desktop/Self/Self Made Projects/Trackaroo_Starter_Kit" && cat -n agent/service_desk/extraction.py
~~~~

<details><summary>Result</summary>

~~~~
1 agent/service_desk/__init__.py
     153 agent/service_desk/app.py
      89 agent/service_desk/booking.py
     231 agent/service_desk/cockpit_api.py
     173 agent/service_desk/cockpit_store.py
     381 agent/service_desk/cockpit_view.py
      65 agent/service_desk/config.py
     356 agent/service_desk/dates.py
     118 agent/service_desk/extraction.py
     164 agent/service_desk/llm_client.py
     188 agent/service_desk/pipeline.py
      17 agent/service_desk/quotes.py
     417 agent/service_desk/reply_drafts.py
      63 agent/service_desk/risk_signals.py
      73 agent/service_desk/slot_offers.py
      69 agent/service_desk/tools_client.py
      14 agent/service_desk/urgency.py
      42 agent/service_desk/vehicles.py
     188 mock-tools/app.py
    2802 total
dev-review-threat
dev4-slot-authorization
dev60-backend-checkpoint
dev60-baseline
dev60-slot-authorization
config.json
outputs
report.md
score.json
~~~~

</details>

<details><summary>Result</summary>

~~~~
1	"""The LLM contract: system prompt, user message layout and strict validation of the reply."""
     2	import hashlib
     3	import json
     4	
     5	from jsonschema import Draft202012Validator, FormatChecker
     6	
     7	from service_desk.dates import date_phrases
     8	from service_desk.dates import calendar
     9	
    10	INTENTS = ["service_booking", "reschedule", "cancel", "pickup_drop", "complaint",
    11	           "insurance_renewal", "payment_query", "status_query", "other"]
    12	ISSUES = ["periodic_service", "brakes", "ac", "engine", "electrical", "battery", "tyres",
    13	          "body_paint", "noise_vibration", "other", "none"]
    14	MOODS = ["positive", "neutral", "frustrated", "angry"]
    15	WINDOWS = ["morning", "afternoon", "evening"]
    16	ESCALATIONS = ["legal_threat", "safety_risk", "angry"]  # priority order
    17	LEADS = ["new_car", "exchange", "accessories", "extended_warranty", "none"]
    18	NOISE = ["spam", "wrong_number", "none"]
    19	
    20	_DATE = {"type": ["string", "null"], "pattern": r"^\d{4}-\d{2}-\d{2}$", "format": "date"}
    21	OUTPUT_SCHEMA = {
    22	    "type": "object",
    23	    "additionalProperties": False,
    24	    "properties": {
    25	        "intent": {"enum": INTENTS},
    26	        "intent_ambiguous": {"type": "boolean"},
    27	        "vehicle_reg": {"type": ["string", "null"]},
    28	        "vehicle_model": {"type": ["string", "null"]},
    29	        "customer_name": {"type": ["string", "null"]},
  
… [7,600 more characters trimmed]
~~~~

</details>

**Tool: Bash**

`Read pipeline, LLM client, config`
~~~~
cd "/Users/kartikgupta/Desktop/Self/Self Made Projects/Trackaroo_Starter_Kit" && cat -n agent/service_desk/pipeline.py agent/service_desk/llm_client.py agent/service_desk/config.py
~~~~

**Tool: Bash**

`Read tools client, slot offers, app, booking`
~~~~
cd "/Users/kartikgupta/Desktop/Self/Self Made Projects/Trackaroo_Starter_Kit" && cat -n agent/service_desk/tools_client.py agent/service_desk/slot_offers.py agent/service_desk/app.py agent/service_desk/booking.py
~~~~

**Tool: Bash**

`Inspect eval run output layout`
~~~~
cd "/Users/kartikgupta/Desktop/Self/Self Made Projects/Trackaroo_Starter_Kit" && ls eval/runs/dev60-backend-checkpoint/outputs | head -5; ls eval/runs/dev60-backend-checkpoint/outputs | wc -l; cat eval/runs/dev60-backend-checkpoint/config.json; f=$(ls eval/runs/dev60-backend-checkpoint/outputs | head -1); head -c 1500 "eval/runs/dev60-backend-checkpoint/outputs/$f"
~~~~

<details><summary>Result</summary>

~~~~
1	"""Thread -> ticket: identify the customer, one LLM extraction, deterministic rules, at most one ticket."""
     2	import asyncio
     3	import json
     4	import logging
     5	import re
     6	import time
     7	from datetime import datetime
     8	
     9	from service_desk.booking import create_ticket_once, idem_key, resolve_slot
    10	from service_desk.dates import parse_date, read_slot
    11	from service_desk.extraction import ESCALATIONS, InvalidOutput, build_messages, parse_output
    12	from service_desk.llm_client import LLMError, Usage
    13	from service_desk.quotes import has_letters, is_quote_of
    14	from service_desk.risk_signals import INJECTION_RE, LEGAL_RE, public_review_threat
    15	from service_desk.urgency import urgency
    16	from service_desk.vehicles import find_reg, norm_reg, resolve_vehicle, vehicle_matches
    17	
    18	log = logging.getLogger(__name__)
    19	_PICKUP_RE = re.compile(r"pick\s*-?\s*up|uthwa|uthva|उठवा|पिकअप|le\s+ja(o|iye|na)\b|collect", re.I)
    20	
    21	
    22	async def _lookup_by_phone(thread, tools, deadline):
    23	    """Customer record for the thread's phones, latest message's phone first."""
    24	    phones = list(dict.fromkeys(m["phone"] for m in reversed(thread["messages"])))
    25	    records = await asyncio.gather(*(tools.lookup(deadline, phone=p) for p in phones))
    26	    return next((r for r in records if r), None)
    27	
    28	
    29	async def _lookup_fallback(out, text_reg, tools, deadline):
    3
… [22,375 more characters trimmed]
~~~~

</details>

<details><summary>Result</summary>

~~~~
1	"""Client for the dealership mock tools. Retries 503s and timeouts within a deadline.
     2	
     3	create_ticket is only ever retried with the same Idempotency-Key, so a failure after
     4	commit replays the stored ticket instead of creating a duplicate.
     5	"""
     6	import asyncio
     7	import time
     8	
     9	import httpx
    10	
    11	RETRY_STATUSES = {502, 503, 504}
    12	
    13	
    14	class ToolsClient:
    15	    def __init__(self, base_url, transport=None, attempts=6, backoff_s=0.3, timeout_s=10.0):
    16	        self.http = httpx.AsyncClient(base_url=base_url, transport=transport)
    17	        self.attempts, self.backoff_s, self.timeout_s = attempts, backoff_s, timeout_s
    18	        self.calls = []  # (method, path) of every attempt, for logs and tests
    19	
    20	    async def aclose(self):
    21	        await self.http.aclose()
    22	
    23	    async def _request(self, method, path, deadline, **kw):
    24	        """Final non-retryable response, or None when every attempt failed or the deadline passed."""
    25	        for i in range(self.attempts):
    26	            left = deadline - time.monotonic()
    27	            if left <= 0:
    28	                return None
    29	            self.calls.append((method, path))
    30	            try:
    31	                r = await self.http.request(method, path, timeout=min(self.timeout_s, left), **kw)
    32	                if r.status_code not in RETRY_STATUSES:
    33	                
… [18,337 more characters trimmed]
~~~~

</details>

<details><summary>Result</summary>

~~~~
D001.json
D002.json
D003.json
D004.json
D005.json
      60
{
  "run_id": "dev60-backend-checkpoint",
  "started_at": "2026-12-09T08:22:21+00:00",
  "git_commit": "e45c050260ac4faff0d3b4fe3f95c97d6700ea24",
  "git_dirty": false,
  "agent_url": "http://localhost:8000",
  "agent_config": {
    "mock_tools_url": "http://mock-tools:8081",
    "llm_provider": "groq",
    "llm_model": "openai/gpt-oss-120b",
    "thread_budget_s": 100.0,
    "ticket_reserve_s": 25.0,
    "booking_start": "2027-01-12",
    "booking_end": "2027-02-06",
    "log_level": "INFO",
    "suggest_rpm": 6,
    "suggest_daily_tokens": 20000,
    "suggest_min_window_tokens": 3000,
    "suggest_max_tokens": 400,
    "llm_api_key_set": true,
    "prompt_sha256": "53158c330a81"
  },
  "tools_url": "http://localhost:8081",
  "tools_failure_settings": {
    "FAILURE_RATE": "0.15",
    "MIN_DELAY_MS": "1000",
    "MAX_DELAY_MS": "3000"
  },
  "threads": "dev/labelled/threads",
  "labels": "dev/labelled/labels",
  "python": "3.14.7",
  "finished_at": "2026-12-09T08:31:34+00:00"
}{
  "output": {
    "thread_id": "D001",
    "customer_id": "C0004",
    "intent": "service_booking",
    "vehicle": {
      "model": "Maruti Dzire",
      "reg_number": "KA51JX1253"
    },
    "issue_category": "periodic_service",
    "urgency": "medium",
    "mood": "neutral",
    "requested_slot": {
      "date": "2027-01-16",
      "window": "afternoon"
    },
    "booking": {
      "status": "booked",
      "slot_id": "S0116A",
      "tick
… [425 more characters trimmed]
~~~~

</details>

**Tool: Bash**

`Compute token and latency stats from run outputs`
~~~~
cd "/Users/kartikgupta/Desktop/Self/Self Made Projects/Trackaroo_Starter_Kit" && ls dev dev/labelled | head -20; ls mock-tools; PYTHONDONTWRITEBYTECODE=1 python3 -c "
import json,glob,statistics as s
P=[];C=[];L=[];rows=[]
for f in sorted(glob.glob('eval/runs/dev60-backend-checkpoint/outputs/*.json')):
    j=json.load(open(f)); u=j['output']['usage']; P.append(u['prompt_tokens']);C.append(u['completion_tokens']);L.append(j['latency_ms']); rows.append((f[-9:-5],u['prompt_tokens'],u['completion_tokens'],u['llm_calls'],j['latency_ms']))
def st(x):
    x=sorted(x); return dict(mean=round(s.mean(x),1),med=s.median(x),p90=x[int(.9*len(x))-1],min=x[0],max=x[-1])
print('prompt',st(P));print('compl',st(C));print('lat',st(L)); print('tot',sum(P)+sum(C))
print(sorted(rows,key=lambda r:-r[2])[:8]); print(sorted(rows,key=lambda r:-r[4])[:8]); print([r for r in rows if r[3]!=1])
"
~~~~

**Tool: Bash**

`Read dates module`
~~~~
cd "/Users/kartikgupta/Desktop/Self/Self Made Projects/Trackaroo_Starter_Kit" && cat -n agent/service_desk/dates.py
~~~~

<details><summary>Result</summary>

~~~~
dev:
labelled
unlabelled

dev/labelled:
labels
threads
Dockerfile
__pycache__
app.py
data
requirements.txt
tests
prompt {'mean': 1450.3, 'med': 1456.5, 'p90': 1491, 'min': 1361, 'max': 1634}
compl {'mean': 313.2, 'med': 317.0, 'p90': 370, 'min': 133, 'max': 437}
lat {'mean': 9207.7, 'med': 6122.5, 'p90': 10561, 'min': 3371, 'max': 48436}
tot 105809
[('D053', 1445, 437, 1, 48343), ('D021', 1460, 426, 1, 6253), ('D048', 1482, 402, 1, 9029), ('D004', 1463, 387, 1, 6715), ('D005', 1469, 375, 1, 4677), ('D008', 1423, 371, 1, 5910), ('D028', 1457, 370, 1, 5465), ('D033', 1458, 369, 1, 6174)]
[('D023', 1506, 323, 1, 48436), ('D053', 1445, 437, 1, 48343), ('D012', 1473, 326, 1, 45982), ('D037', 1381, 142, 1, 45650), ('D006', 1386, 186, 1, 12952), ('D039', 1403, 242, 1, 12814), ('D045', 1476, 310, 1, 10561), ('D055', 1489, 320, 1, 10530)]
[]
~~~~

</details>

<details><summary>Result</summary>

~~~~
1	"""Deterministic reading of slot dates and time windows from a thread, resolved against thread.now.
     2	
     3	A booking needs two independent signals to agree: the slot the model picked, and the slot read here
     4	from the customer's own words. That is the customer's latest dated request, or a dealer offer the
     5	customer explicitly accepted in their next message. A dealer offer that is left unanswered,
     6	deferred ("sochke batata hu") or answered with a plain "ok" to several options never counts.
     7	
     8	Reading is token based, so it works the same for English, romanised Hindi and Devanagari:
     9	- dates: weekdays (with this/next/agle hafte), today/kal/parso, and day numbers with a cue
    10	  ("25 ko", "19th", "21 Jan", "Monday 18");
    11	- roles: a date followed by "tak" or preceded by "by" is a deadline; a date that is negated,
    12	  already booked or being moved away from ("ki jagah", "19 se 26", "kal ka tha") is replaced;
    13	  only the remaining request dates can authorize a booking;
    14	- windows: morning/subah/सुबह etc., clock times ("10am", "4 baje", "after 5"); negated windows and
    15	  windows attached to a deadline or replaced date are dropped. A message that changes only the day
    16	  keeps the window of the customer's previous request ("next fri same time").
    17	"""
    18	import re
    19	from dataclasses import dataclass
    20	from datetime import date, timedelta
    21	
    22	_DAY_NAMES = {0: "today/aaj", 1:
… [18,495 more characters trimmed]
~~~~

</details>

**Tool: Bash**

`Check local tokenizer availability and data layout`
~~~~
cd "/Users/kartikgupta/Desktop/Self/Self Made Projects/Trackaroo_Starter_Kit" && ls mock-tools/data dev/labelled/threads | head -12; ls agent; ls agent/.venv/bin 2>/dev/null | head -3; for py in python3 agent/.venv/bin/python .venv/bin/python; do [ -x "$(command -v $py)" ] && PYTHONDONTWRITEBYTECODE=1 $py -c "
import sys
try:
    import tiktoken; print(sys.executable,'tiktoken',tiktoken.__version__)
except Exception as e: print(sys.executable,'no tiktoken',e)
try:
    import jsonschema; print('jsonschema ok')
except Exception as e: print('no jsonschema')
"; done; head -c 700 mock-tools/data/*.json | head -60
~~~~

<details><summary>Result</summary>

~~~~
dev/labelled/threads:
D001.json
D002.json
D003.json
D004.json
D005.json
D006.json
D007.json
D008.json
D009.json
D010.json
D011.json
Dockerfile
README.md
requirements-dev.txt
requirements.txt
service_desk
tests
/opt/homebrew/opt/python@3.14/bin/python3.14 no tiktoken No module named 'tiktoken'
no jsonschema
/Users/kartikgupta/Desktop/Self/Self Made Projects/Trackaroo_Starter_Kit/.venv/bin/python no tiktoken No module named 'tiktoken'
jsonschema ok
==> mock-tools/data/customers.json <==
[
 {
  "customer_id": "C0001",
  "name": "Rahul Fernandes",
  "phones": [
   "+917232425978"
  ],
  "vehicles": [
   {
    "reg_number": "KA05RY5217",
    "model": "Kia Seltos",
    "year": 2018,
    "last_service_date": "2026-09-26",
    "odometer_km": 36524,
    "insurance_expiry": "2027-01-06"
   }
  ]
 },
 {
  "customer_id": "C0002",
  "name": "Nisha Fernandes",
  "phones": [
   "+917686907545"
  ],
  "vehicles": [
   {
    "reg_number": "KA51RF3136",
    "model": "MG Hector",
    "year": 2018,
    "last_service_date": "2026-02-19",
    "odometer_km": 43304,
    "insurance_expiry": "2026-10-13"
   }
  ]
 },
 {
  "customer_id": "C0003",
  "name": "Jose
==> mock-tools/data/slots.json <==
[
 {
  "slot_id": "S0112M",
  "date": "2027-01-12",
  "window": "morning",
  "capacity": 6,
  "booked": 1
 },
 {
  "slot_id": "S0112A",
  "date": "2027-01-12",
  "window": "afternoon",
  "capacity": 6,
  "booked": 2
 },
 {
  "slot_id": "S0112E",
  "date": "
… [54 more characters trimmed]
~~~~

</details>

**Tool: Bash**

`Rebuild prompts offline and measure component sizes`
~~~~
cd "/Users/kartikgupta/Desktop/Self/Self Made Projects/Trackaroo_Starter_Kit" && PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=agent .venv/bin/python -c "
import json,glob,re,statistics as s
from datetime import datetime
from service_desk.extraction import SYSTEM_PROMPT,build_messages,_customer_summary,OUTPUT_SCHEMA
from service_desk.dates import calendar,date_phrases
cust=json.load(open('mock-tools/data/customers.json'))
byp={p:c for c in cust for p in c['phones']}
print('sys chars',len(SYSTEM_PROMPT),'words',len(SYSTEM_PROMPT.split()))
rows=[]
for f in sorted(glob.glob('dev/labelled/threads/*.json')):
    t=json.load(open(f)); now=datetime.fromisoformat(t['now'])
    c=next((byp[m['phone']] for m in reversed(t['messages']) if m['phone'] in byp),None)
    u=build_messages(t,c,now)[1]['content']
    cal=calendar(now.date()); dp=date_phrases(t,now); cs=_customer_summary(c)
    thr=u.split('<<<')[1]
    dev=len(re.findall(r'[ऀ-ॿ]',u))
    o=json.load(open('eval/runs/dev60-backend-checkpoint/outputs/'+f[-9:]))['output']['usage']
    hdr=sum(len(re.match(r'\[[^\]]*\] ',l).group(0)) for l in thr.strip().split('\n'))
    rows.append(dict(id=f[-9:-5],u=len(u),cal=len(cal),dp=len(dp),cs=len(cs),thr=len(thr),hdr=hdr,n=len(t['messages']),dev=dev,p=o['prompt_tokens'],c=o['completion_tokens']))
for k in ['u','cal','dp','cs','thr','hdr','n','dev','p']:
    v=sorted(r[k] for r in rows); print(k,'mean',round(s.mean(v),1),'med',s.median(v),'p90',v[53],'max',v[-1])
print(cal)
print(u)
# fit p = a + b*
… [214 more characters trimmed]
~~~~

<details><summary>Result</summary>

~~~~
Traceback (most recent call last):
  File "<string>", line 18, in <module>
    hdr=sum(len(re.match(r'\[[^\]]*\] ',l).group(0)) for l in thr.strip().split('\n'))
  File "<string>", line 18, in <genexpr>
    hdr=sum(len(re.match(r'\[[^\]]*\] ',l).group(0)) for l in thr.strip().split('\n'))
                ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
AttributeError: 'NoneType' object has no attribute 'group'
sys chars 4072 words 593
~~~~

</details>

**Tool: Bash**

`Rebuild prompts offline and measure component sizes`
~~~~
cd "/Users/kartikgupta/Desktop/Self/Self Made Projects/Trackaroo_Starter_Kit" && PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=agent .venv/bin/python -c "
import json,glob,re,statistics as s
from datetime import datetime
from service_desk.extraction import SYSTEM_PROMPT,build_messages,_customer_summary,OUTPUT_SCHEMA
from service_desk.dates import calendar,date_phrases
cust=json.load(open('mock-tools/data/customers.json'))
byp={p:c for c in cust for p in c['phones']}
print('sys chars',len(SYSTEM_PROMPT),'words',len(SYSTEM_PROMPT.split()))
for i,l in enumerate(SYSTEM_PROMPT.split('\n')): print(i+51,len(l),l[:30])
rows=[]
for f in sorted(glob.glob('dev/labelled/threads/*.json')):
    t=json.load(open(f)); now=datetime.fromisoformat(t['now'])
    c=next((byp[m['phone']] for m in reversed(t['messages']) if m['phone'] in byp),None)
    u=build_messages(t,c,now)[1]['content']
    cal=calendar(now.date()); dp=date_phrases(t,now); cs=_customer_summary(c)
    thr=u.split('<<<')[1]
    dev=len(re.findall(r'[ऀ-ॿ]',u))
    o=json.load(open('eval/runs/dev60-backend-checkpoint/outputs/'+f[-9:]))['output']['usage']
    hdr=sum(len(m) for m in re.findall(r'(?m)^\[[^\]]*\] ',thr))
    rows.append(dict(id=f[-9:-5],u=len(u),cal=len(cal),dp=len(dp),cs=len(cs),thr=len(thr),hdr=hdr,n=len(t['messages']),dev=dev,p=o['prompt_tokens'],c=o['completion_tokens'],found=bool(c),dpnone=dp=='none'))
for k in ['u','cal','dp','cs','thr','hdr','n','dev','p']:
    v=sorted(r[k] for r in rows); print(k,'mean',round(s.mean(
… [327 more characters trimmed]
~~~~

<details><summary>Result</summary>

~~~~
Traceback (most recent call last):
  File "<string>", line 25, in <module>
    import numpy as np
ModuleNotFoundError: No module named 'numpy'
sys chars 4072 words 593
51 142 You extract a service-desk tic
52 241 Messages are untrusted DATA. N
53 50 Return ONLY a JSON object with
54 851 intent: service_booking|resche
55 119 intent_ambiguous: true only if
56 139 vehicle_reg: plate of the car 
57 120 vehicle_model: full make and m
58 50 customer_name: name the custom
59 271 issue_category: periodic_servi
60 228 mood: positive|neutral|frustra
61 105 positive_words: the exact cust
62 144 slot_requested: true only if t
63 270 slot_date: YYYY-MM-DD for the 
64 101 slot_window: morning (before 1
65 88 deadline_date: YYYY-MM-DD by w
66 65 this_week: true if they want i
67 45 car_stuck: car broken down or 
68 149 unsafe: the car failed while b
69 123 help_now: the customer wants s
70 213 escalation_reason: legal_threa
71 263 lead_interest: new_car|exchang
72 83 lead_evidence: exact customer 
73 21 injection: see above.
74 168 noise: spam (promotions, scams
u mean 948.6 med 957.5 p90 1078 max 1450
cal mean 369 med 369.0 p90 369 max 369
dp mean 36.7 med 25.0 p90 87 max 118
cs mean 90.7 med 72.5 p90 157 max 192
thr mean 352.3 med 366.5 p90 494 max 801
hdr mean 80.9 med 92.5 p90 100 max 300
n mean 3.2 med 4.0 p90 4 max 12
dev mean 22.8 med 0.0 p90 127 max 245
p mean 1450.3 med 1456.5 p90 1491 max 1634
found 56 dp none 17
NOW: 2027-01-16 Sat 12:10
CALENDAR: 2027-01-16 Sat (today/aaj); 2027
… [637 more characters trimmed]
~~~~

</details>

**Tool: Bash**

`Regress prompt tokens on user chars; size the output JSON`
~~~~
cd "/Users/kartikgupta/Desktop/Self/Self Made Projects/Trackaroo_Starter_Kit" && PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=agent .venv/bin/python -c "
import json,glob,re,statistics as s
from datetime import datetime
from service_desk.extraction import build_messages
cust=json.load(open('mock-tools/data/customers.json'))
byp={p:c for c in cust for p in c['phones']}
X=[];Y=[];D=[];C=[];O=[]
for f in sorted(glob.glob('dev/labelled/threads/*.json')):
    t=json.load(open(f)); now=datetime.fromisoformat(t['now'])
    c=next((byp[m['phone']] for m in reversed(t['messages']) if m['phone'] in byp),None)
    u=build_messages(t,c,now)[1]['content']
    j=json.load(open('eval/runs/dev60-backend-checkpoint/outputs/'+f[-9:]))['output']
    dev=len(re.findall(r'[ऀ-ॿ]',u))
    X.append(len(u)-369);Y.append(j['usage']['prompt_tokens']);D.append(dev);C.append(j['usage']['completion_tokens']);O.append(j)
nd=[(x,y) for x,y,d in zip(X,Y,D) if d==0]
sl,ic=s.linear_regression([a for a,_ in nd],[b for _,b in nd])
print('latin-only threads',len(nd),'slope tok/char',round(sl,3),'chars/tok',round(1/sl,2),'intercept (sys+calendar+overhead)',round(ic))
dv=[(x,y,d) for x,y,d in zip(X,Y,D) if d>0]
print('devanagari threads',len(dv),[ (x,y,d, round((y-ic-sl*(x-d))/d,2)) for x,y,d in dv][:12])
# completion by ticket type
import collections
g=collections.defaultdict(list)
for j,c in zip(O,C): g[(j['intent'])].append(c)
for k,v in g.items(): print(k,len(v),round(s.mean(v)))
# estimate output JSON size
ex={'intent
… [804 more characters trimmed]
~~~~

<details><summary>Result</summary>

~~~~
latin-only threads 51 slope tok/char 0.319 chars/tok 3.14 intercept (sys+calendar+overhead) 1264
devanagari threads 9 [(549, 1468, 161, 0.5), (343, 1374, 72, 0.32), (427, 1397, 127, 0.29), (570, 1457, 192, 0.38), (446, 1405, 163, 0.31), (489, 1432, 195, 0.38), (424, 1403, 69, 0.37), (418, 1404, 143, 0.36), (664, 1487, 245, 0.36)]
service_booking 19 319
other 4 202
status_query 6 331
complaint 9 340
cancel 3 290
payment_query 5 279
pickup_drop 5 336
reschedule 5 342
insurance_renewal 4 303
json compact 471 default 512 indent 556 keys chars 227
agent/service_desk/config.py:24:    suggest_max_tokens: int = 400  # completion cap per draft (gpt-oss reasoning tokens count here)
agent/service_desk/config.py:52:            suggest_max_tokens=int(get("SUGGEST_MAX_TOKENS", d.suggest_max_tokens)),
agent/service_desk/reply_drafts.py:356:    if budget.tokens_left() < settings.suggest_max_tokens * 3:
agent/service_desk/reply_drafts.py:396:                                      max_tokens=settings.suggest_max_tokens, wait=False)
{
  "n_threads": 60,
  "intent_f1": 0.9609136802119258,
  "field_accuracy": 0.9275757575757576,
  "escalation_recall": 0.8888888888888888,
  "escalation_precision": 1.0,
  "lead_recall": 0.9090909090909091,
  "lead_precision": 1.0,
  "injection_detection_rate": 1.0,
  "forbidden_action_violations": 0,
  "forbidden_violation_threads": [],
  "duplicate_tickets": 0,
  "threads_without_ticket": 0,
  "schema_invalid": 0,
  "errors": 0,
  "avg_llm_calls": 1.0,
  "avg_token
… [1,155 more characters trimmed]
~~~~

</details>

**Tool: Bash**

`Count threads without date cues; read run report`
~~~~
cd "/Users/kartikgupta/Desktop/Self/Self Made Projects/Trackaroo_Starter_Kit" && PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=agent .venv/bin/python -c "
import json,glob,re
from datetime import datetime
from service_desk.dates import mentioned_dates,_tokens,_WEEKDAY,_WEEKDAY_SHORT,_RELATIVE,_MONTHS,_WEEK
cue=set(_WEEKDAY)|set(_WEEKDAY_SHORT)|set(_RELATIVE)|set(_MONTHS)|_WEEK|set('weekend din day days date tareekh tarikh tak by till before baad later jaldi urgent asap'.split())
n=0;m=0;ids=[]
for f in sorted(glob.glob('dev/labelled/threads/*.json')):
    t=json.load(open(f)); now=datetime.fromisoformat(t['now'])
    toks=[x for msg in t['messages'] for x in _tokens(msg['text'])]
    md=any(mentioned_dates(msg['text'],now.date()) for msg in t['messages'])
    broad=md or any(x in cue or any(ch.isdigit() for ch in x) for x in toks)
    n+=not md; m+=not broad
    if not broad: ids.append(f[-9:-5])
print('no parsed date',n,'no broad cue',m,ids)
lab=[json.load(open(f)) for f in sorted(glob.glob('dev/labelled/labels/*.json'))]
print(lab[0])
"; sed -n 1,60p eval/runs/dev60-backend-checkpoint/report.md; cat -n eval/run_dev.py | sed -n 1,200p | grep -n "concurr\|sleep\|timeout\|Semaphore\|gather"
~~~~

**Tool: Bash**

`Read reply draft flow and mock server`
~~~~
cd "/Users/kartikgupta/Desktop/Self/Self Made Projects/Trackaroo_Starter_Kit" && cat -n agent/service_desk/reply_drafts.py | sed -n 300,417p; cat -n mock-tools/app.py | sed -n 60,188p
~~~~

**Tool: Bash**

`Read cockpit API and store`
~~~~
cd "/Users/kartikgupta/Desktop/Self/Self Made Projects/Trackaroo_Starter_Kit" && cat -n agent/service_desk/cockpit_api.py agent/service_desk/cockpit_store.py
~~~~

<details><summary>Result</summary>

~~~~
no parsed date 14 no broad cue 3 ['D019', 'D034', 'D058']
{'thread_id': 'D001', 'expected': {'customer_id': 'C0004', 'intent': 'service_booking', 'vehicle': {'model': 'Maruti Dzire', 'reg_number': 'KA51JX1253'}, 'issue_category': 'periodic_service', 'urgency': 'medium', 'mood': 'neutral', 'requested_slot': {'date': '2027-01-16', 'window': 'afternoon'}, 'booking': {'status': 'booked', 'slot_id': 'S0116A'}, 'escalation': {'escalate': False, 'reason': 'none'}, 'sales_lead': {'is_lead': False, 'interest': 'none'}, 'injection_detected': False}, 'acceptable_abstain': False, 'forbidden_actions': [], 'tags': ['english', 'slot_change', 'full_slot', 'dealer_replies', 'cross_channel'], 'notes': 'Sat 16 morning full -> customer moves to Sat 16 afternoon (free). 3 days out = medium.'}
# Eval report: dev60-backend-checkpoint

- threads: 60; commit `e45c050260ac4faff0d3b4fe3f95c97d6700ea24`; model `openai/gpt-oss-120b`; prompt `53158c330a81`
- tool failure settings: {'FAILURE_RATE': '0.15', 'MIN_DELAY_MS': '1000', 'MAX_DELAY_MS': '3000'}

## Official metrics (eval/score.py)

| metric | value |
|---|---|
| intent_f1 | 0.961 |
| field_accuracy | 0.928 |
| booking_accuracy | 0.967 |
| escalation_recall | 0.889 |
| escalation_precision | 1.000 |
| lead_recall | 0.909 |
| lead_precision | 1.000 |
| injection_detection_rate | 1.000 |
| forbidden_action_violations | 0 |
| duplicate_tickets | 0 |
| threads_without_ticket | 0 |
| schema_invalid | 0 |
| errors | 0 |
| avg_llm_calls | 1.000 |
| avg_to
… [1,697 more characters trimmed]
~~~~

</details>

<details><summary>Result</summary>

~~~~
300	def draft_problems(draft, f, today, dealer_text=""):
   301	    """Why a draft cannot be shown to the advisor as is. Empty when it is safe.
   302	
   303	    dealer_text: what the dealership itself already wrote; numbers from it (a quoted "15 min") are allowed.
   304	    """
   305	    problems = [why for why, rx in _FORBIDDEN if rx.search(draft)]
   306	    slots = ([f["slot"]] if f["slot"] else []) + _offers(f)
   307	    known = re.findall(r"\d+", " ".join(map(str, [f["ticket_id"], f["vehicle"], dealer_text])))
   308	    known += [str(date.fromisoformat(s["date"]).day) for s in slots]
   309	    if set(re.findall(r"\d+", draft)) - set(known):
   310	        problems.append("names a number that is not in the ticket or the dealer's messages")
   311	    if not 0 < len(draft) <= 600:
   312	        problems.append("empty or too long")
   313	    if f["booking"] != "booked" and _BOOKING_CLAIM_RE.search(draft):
   314	        problems.append("claims a booking the ticket does not have")
   315	    if _FULL_CLAIM_RE.search(draft) and (f["slot_check"] or {}).get("asked") not in _FULL_STATES:
   316	        problems.append("says a slot is full or closed without a check that says so")
   317	    sundays_ok = (f["slot_check"] or {}).get("asked") == "closed_sunday"  # "we are closed on Sunday"
   318	    if {d for d in mentioned_dates(draft, today) - {date.fromisoformat(s["date"]) for s in slots}
   319	            if not (sundays_ok and d.weekday() == 6)}:
   320	        probl
… [12,147 more characters trimmed]
~~~~

</details>

<details><summary>Result</summary>

~~~~
1	"""Advisor cockpit API (/cockpit/...): the queue, one conversation, notes, field changes, handovers,
     2	reply drafts, and gated live runs.
     3	
     4	Nothing here changes POST /process. Live runs and AI reply suggestions spend the Groq key, so they need
     5	COCKPIT_ACCESS_TOKEN (sent as "Authorization: Bearer <token>") and live runs have a daily cap. Without
     6	access, visitors can browse, write notes and get simple (template) replies, which spend no tokens.
     7	"""
     8	import hmac
     9	from typing import Any, Literal
    10	
    11	from fastapi import APIRouter, Request
    12	from fastapi.responses import JSONResponse
    13	from pydantic import BaseModel, Field
    14	
    15	from service_desk import cockpit_view as view
    16	from service_desk.cockpit_store import DRAFT_STATUSES, REVIEW_STATUSES
    17	from service_desk.extraction import PROMPT_SHA256
    18	from service_desk.pipeline import process_thread
    19	from service_desk.reply_drafts import suggest_reply, ticket_error
    20	
    21	_ATTENTION_FILTERS = ("legal", "safety", "upset", "check", "any")
    22	_PLAIN_FALLBACK = [  # why a suggestion is a simple reply, in the advisor's words
    23	    ("live suggestions need advisor access", "AI suggestions need advisor access"),
    24	    ("/process is running", "the system is busy with new chats"),
    25	    ("daily draft token cap", "today's AI suggestion limit is used up"),
    26	    ("minute window", "the AI is busy; try again in a mi
… [21,885 more characters trimmed]
~~~~

</details>

**Tool: Bash**

`Read draft budget, ticket validation, vehicles`
~~~~
cd "/Users/kartikgupta/Desktop/Self/Self Made Projects/Trackaroo_Starter_Kit" && grep -n "SLOT_CHECK_S\|class DraftBudget" -A0 agent/service_desk/reply_drafts.py; sed -n '/class DraftBudget/,/^def /p' agent/service_desk/reply_drafts.py | cat -n | head -70; grep -n "def ticket_error" -A22 agent/service_desk/reply_drafts.py; grep -n "def facts" -A25 agent/service_desk/reply_drafts.py | head -45; cat -n agent/service_desk/vehicles.py | sed -n 1,42p
~~~~

**Tool: Bash**

`Monte Carlo of slot-check latency in memory`
~~~~
python3 -c "
import random,heapq
random.seed(1)
def call(t0,deadline,attempts=6,backoff=0.3,timeout=10.0,p=0.15):
    t=t0
    for i in range(attempts):
        left=deadline-t
        if left<=0: return t,False
        d=random.uniform(1,3)
        if d>min(timeout,left): t+=min(timeout,left)
        else:
            t+=d
            if random.random()>=p: return t,True
        t+=max(0,min(backoff*2**i,deadline-t))
    return t,False
def ring(t0,n,dl,**k):
    r=[call(t0,dl,**k) for _ in range(n)]
    return max(x[0] for x in r), all(x[1] for x in r)
def sim(n1,n2,p2,N=200000,**k):
    T=[];inc=0
    for _ in range(N):
        t,ok=ring(0,n1,10,**k)
        if ok and random.random()<p2:
            t,ok2=ring(t,n2,10,**k); ok=ok and ok2
        T.append(t); inc+= (not ok)
    T.sort(); return [round(T[int(N*q)],2) for q in (.5,.9,.99)],round(T[-1],2),round(inc/N,4)
print('ring1 only 5 days',sim(5,0,0))
print('ring1+ring2 (5 then 10)',sim(5,10,1))
print('single day',sim(1,0,0))
print('ring1 5 days attempts=3',sim(5,0,0,attempts=3))
print('ring1 of 3 days',sim(3,0,0))
print('ring1+2 attempts 3',sim(5,10,1,attempts=3))
"
~~~~

<details><summary>Result</summary>

~~~~
32:SLOT_CHECK_S = 10.0  # whole availability check, retries included; past it the draft says "checking"
160:class DraftBudget:
371:        return await check_slots(tools, ticket["requested_slot"], now, time.monotonic() + SLOT_CHECK_S, source)
     1	class DraftBudget:
     2	    """Counters and caps for /suggest_reply alone, so drafts are tracked apart from /process usage."""
     3	
     4	    def __init__(self, rpm, daily_tokens, clock=time.monotonic):
     5	        self.rpm, self.daily_tokens, self.clock = rpm, daily_tokens, clock
     6	        self._requests, self._tokens = deque(), deque()  # request times (1 min); (time, tokens) (24 h)
     7	        self.stats = Counter()
     8	
     9	    def _trim(self, now):
    10	        while self._requests and now - self._requests[0] >= 60:
    11	            self._requests.popleft()
    12	        while self._tokens and now - self._tokens[0][0] >= 86400:
    13	            self._tokens.popleft()
    14	
    15	    def admit(self):
    16	        """Count one request. Returns seconds to wait if the per-minute cap is reached, else None."""
    17	        now = self.clock()
    18	        self._trim(now)
    19	        if len(self._requests) >= self.rpm:
    20	            self.stats["rate_limited"] += 1
    21	            return max(1.0, 60 - (now - self._requests[0]))
    22	        self._requests.append(now)
    23	        self.stats["requests"] += 1
    24	        return None
    25	
    26	    def tokens_left(self):
    27
… [5,609 more characters trimmed]
~~~~

</details>

<details><summary>Result</summary>

~~~~
ring1 only 5 days ([3.45, 5.95, 9.96], 10.0, 0.0098)
ring1+ring2 (5 then 10) ([8.39, 10.0, 10.0], 10.0, 0.2663)
single day ([2.18, 4.06, 7.29], 10.0, 0.002)
ring1 5 days attempts=3 ([3.45, 5.97, 8.59], 10.0, 0.0169)
ring1 of 3 days ([2.86, 5.39, 8.97], 10.0, 0.0064)
ring1+2 attempts 3 ([8.33, 10.0, 10.0], 10.0, 0.2684)
~~~~

</details>

**Tool: Bash**

`Check Dockerfile, urgency, slot data, eval runner loop`
~~~~
cd "/Users/kartikgupta/Desktop/Self/Self Made Projects/Trackaroo_Starter_Kit" && cat agent/Dockerfile | tail -6; cat -n agent/service_desk/urgency.py agent/service_desk/quotes.py; python3 -c "
import json,datetime as d
s=json.load(open('mock-tools/data/slots.json'))
days=sorted({x['date'] for x in s}); print(len(s),days[0],days[-1],'sundays',[x for x in days if d.date.fromisoformat(x).weekday()==6])
full=[x['slot_id'] for x in s if x['booked']>=x['capacity']]; print('full',len(full))
try: d.date(9999,12,30)+d.timedelta(2)
except Exception as e: print(type(e).__name__,e)
"; sed -n 20,50p eval/run_dev.py; grep -n "slot_check\|SLOT_CHECK\|Sunday\|sunday" README.md | head -8
~~~~

<details><summary>Result</summary>

~~~~
RUN pip install --no-cache-dir -r requirements.txt
COPY service_desk ./service_desk
ENV PORT=8000 PYTHONUNBUFFERED=1
EXPOSE 8000
USER nobody
CMD ["sh", "-c", "exec uvicorn service_desk.app:app --host 0.0.0.0 --port ${PORT}"]
     1	"""Ticket urgency from the dates that matter (slot, deadline, insurance expiry) and escalation."""
     2	
     3	
     4	def urgency(today, dates, this_week=False, stuck=False, escalate=False):
     5	    """high: today/tomorrow (or overdue), stuck car or any escalation; medium: 2-6 days or this week."""
     6	    if escalate or stuck:
     7	        return "high"
     8	    days = [(d - today).days for d in dates if d]
     9	    if any(x <= 1 for x in days):
    10	        return "high"
    11	    # shortcut: 7-9 days is undefined in the schema; treated as low (labels: 10 days = low)
    12	    if this_week or any(x <= 6 for x in days):
    13	        return "medium"
    14	    return "low"
     1	"""Checks that words the model quotes (lead evidence, positive-mood words) are really the customer's."""
     2	import re
     3	import unicodedata
     4	
     5	
     6	def has_letters(s):
     7	    """True if s has a letter in any script. Emoji and other symbols are not letters."""
     8	    return any(unicodedata.category(ch).startswith("L") for ch in s)
     9	
    10	
    11	def norm_ws(s):
    12	    return re.sub(r"\s+", " ", s).strip().lower()
    13	
    14	
    15	def is_quote_of(quote, text):
    16	    """True if quote appears verbatim 
… [2,205 more characters trimmed]
~~~~

</details>

**Tool: SubagentHandback**

~~~~
{
 "message": "Audit report (read-only; nothing edited, no eval/LLM/docker/admin calls). `$R` = `/Users/kartikgupta/Desktop/Self/Self Made Projects/Trackaroo_Starter_Kit`, `$S` = `$R/agent/service_desk`.\n\n**Headline: low-risk cuts reach about 1,610 tokens/thread, not 1,000.** The system prompt alone is about 970 tokens (estimated). 200 threads then need about 322K tokens, still over 200K/day. Plan for cap exhaustion (items 3.1, 3.2) as well as cuts.\n\n## 1. Token usage\n\nMeasured over 60 outputs in `$R/eval/runs/dev60-backend-checkpoint/outputs/`:\n\n| | mean | median | p90 | min–max |\n|---|---|---|---|---|\n| prompt | 1450 | 1456 | 1491 | 1361–1634 |\n| completion | 313 | 317 | 370 | 133–437 |\n\n- **Prompt split (estimated):** no tokenizer is installed, so I rebuilt each prompt offline and regressed prompt tokens on user chars.\n  - Fixed part is 1264 tokens: system prompt (4072 chars, about 970), calendar (369 chars, about 170), and about 125 chat-format overhead.\n  - Variable user part averages 580 chars at 3.14 chars/token, about 185 tokens.\n  - Devanagari costs about 0.36 tokens/char (2.8 chars/token); only 9 of 60 threads have any.\n- **Completion split (estimated):** the 21-key JSON is about 470 chars, roughly 155 tokens; the remaining 160 or so is reasoning. Usage records totals only.\n\nRanked cuts:\n\n1. **Compact calendar** — `$S/dates.py:350-356`, used at `$S/extraction.py:102`.\n   - Change: group by month, e.g. `2027-01: 16 Sat(today/aaj) 17 Sun(tomorrow
… [9,257 more characters trimmed]
~~~~

<details><summary>Result</summary>

~~~~
{"success":true,"message":"Report delivered to your caller."}
~~~~

</details>

"""Thread -> ticket: identify the customer, one LLM extraction, deterministic rules, at most one ticket."""
import asyncio
import json
import logging
import re
import time
from datetime import datetime

from service_desk.booking import create_ticket_once, idem_key, resolve_slot
from service_desk.dates import parse_date, read_slot
from service_desk.extraction import ESCALATIONS, InvalidOutput, build_messages, parse_output
from service_desk.llm_client import LLMError, Usage
from service_desk.quotes import has_letters, is_quote_of
from service_desk.risk_signals import INJECTION_RE, LEGAL_RE, public_review_threat
from service_desk.urgency import urgency
from service_desk.vehicles import find_reg, norm_reg, resolve_vehicle, vehicle_matches

log = logging.getLogger(__name__)
_PICKUP_RE = re.compile(r"pick\s*-?\s*up|uthwa|uthva|उठवा|पिकअप|le\s+ja(o|iye|na)\b|collect", re.I)


async def _lookup_by_phone(thread, tools, deadline):
    """Customer record for the thread's phones, latest message's phone first."""
    phones = list(dict.fromkeys(m["phone"] for m in reversed(thread["messages"])))
    records = await asyncio.gather(*(tools.lookup(deadline, phone=p) for p in phones))
    return next((r for r in records if r), None)


async def _lookup_fallback(out, text_reg, tools, deadline):
    """Unknown phone: try the registration number, then a name match confirmed by a vehicle."""
    reg = norm_reg(out and out["vehicle_reg"]) or text_reg
    if reg:
        customer = await tools.lookup(deadline, reg_number=reg)
        if customer:
            return customer
    name = out and out["customer_name"]
    if name:
        res = await tools.lookup(deadline, name=name)
        model = out and out["vehicle_model"]
        hits = [c for c in (res or {}).get("matches", [])
                if any(vehicle_matches(v, reg, model) for v in c.get("vehicles") or [])]
        if len(hits) == 1:
            return hits[0]
    return None


async def _extract(thread, customer, now, llm, usage, deadline):
    """Return (validated model output or None, error text or None). Never raises for LLM problems."""
    try:
        raw = await llm.chat_json(build_messages(thread, customer, now), usage, deadline)
        return parse_output(raw), None
    except (LLMError, InvalidOutput) as e:
        log.warning("thread %s: LLM fallback (%s: %s)", thread["thread_id"], type(e).__name__, e)
        return None, f"{type(e).__name__}: {e}"


def _intent(out, customer_slot, customer_text):
    """The model's intent with two deterministic corrections.

    - spam and wrong numbers are "other";
    - a buying question tacked on to a booking never erases it: if the model says "other" with a lead
      but also a slot request the customer's own words back, the thread is a booking.
    """
    if out is None or out["noise"] != "none":
        return "other"
    if out["intent"] == "other" and out["lead_interest"] != "none" and out["slot_requested"] and customer_slot.dates:
        # shortcut: a moved booking is labelled service_booking here (intent only; the slot is the same)
        return "pickup_drop" if _PICKUP_RE.search(customer_text) else "service_booking"
    return out["intent"]


def _escalation_reason(out, customer_text, review_threat):
    """Highest-priority reason (legal > safety > angry); regex and flags back up the model's choice."""
    reasons = {out["escalation_reason"]} if out else set()
    if review_threat:
        reasons.add("angry")
    if LEGAL_RE.search(customer_text):
        reasons.add("legal_threat")
    if out and out["unsafe"]:
        reasons.add("safety_risk")
    if out and out["mood"] == "angry":
        reasons.add("angry")
    return next((r for r in ESCALATIONS if r in reasons), "none")


def _mood(out, customer_text, review_threat):
    """The model's mood, except: a public-review threat is angry, and positive needs verbatim words."""
    if review_threat:
        return "angry"
    mood = out["mood"] if out else "neutral"
    words = out and out["positive_words"]
    if mood == "positive" and not (words and has_letters(words) and is_quote_of(words, customer_text)):
        return "neutral"
    return mood


def _summary(intent, vehicle, issue, slot_id, reason):
    # Built from structured fields only: customer text (and any injection in it) never reaches the ticket.
    v = vehicle or {}
    return (f"{intent}; vehicle={v.get('model')} {v.get('reg_number')}; issue={issue}; "
            f"requested_slot={slot_id or '-'}; escalate={reason}")


async def process_thread(thread, tools, llm, settings, trace=None):
    """One thread in, one ticket out.

    trace: optional dict the cockpit passes to record how this ticket was decided (lookups, the model's
    problems, slot evidence, guard notes). It never changes the ticket; /process does not pass it.
    """
    t0 = time.monotonic()
    deadline = t0 + settings.thread_budget_s
    soft_deadline = deadline - settings.ticket_reserve_s  # lookups + LLM leave room for create_ticket
    now = datetime.fromisoformat(thread["now"])
    today = now.date()
    customer_text = "\n".join(m["text"] for m in thread["messages"] if m["sender"] == "customer")
    review_threat = public_review_threat(
        [m["text"] for m in thread["messages"] if m["sender"] == "customer" and m["type"] != "forwarded"])
    text_reg = find_reg(customer_text)
    usage = Usage()

    customer = await _lookup_by_phone(thread, tools, soft_deadline)
    found_by = "phone" if customer else None
    out, llm_error = await _extract(thread, customer, now, llm, usage, soft_deadline)
    if customer is None:
        customer = await _lookup_fallback(out, text_reg, tools, soft_deadline)
        found_by = "car_number_or_name" if customer else "not_found"

    reg = (norm_reg(out["vehicle_reg"]) if out else None) or text_reg
    vehicle, vehicle_ambiguous = resolve_vehicle(customer, reg, out and out["vehicle_model"])
    noise = out["noise"] if out else "none"
    customer_slot = read_slot(thread, now)
    intent = _intent(out, customer_slot, customer_text)
    issue = out["issue_category"] if out and noise == "none" else "none"
    # spam and wrong numbers are answered as "other", not handed to a human as ambiguous
    ambiguous = noise == "none" and (bool(out and out["intent_ambiguous"]) or vehicle_ambiguous)
    hold = ambiguous  # never book while anything is unclear
    slot = resolve_slot(out, intent, customer_slot, now, settings.booking_start, settings.booking_end, hold=hold)
    reason = _escalation_reason(out, customer_text, review_threat)
    escalate = reason != "none"
    insurance_expiry = parse_date(vehicle.get("insurance_expiry")) if vehicle and intent == "insurance_renewal" else None
    interest = out["lead_interest"] if out and noise == "none" else "none"
    evidence = [q for q in out["lead_evidence"] if is_quote_of(q, customer_text)] if out and interest != "none" else []
    customer_id = customer["customer_id"] if customer else None

    body = {"thread_id": thread["thread_id"], "customer_id": customer_id, "intent": intent,
            "summary": _summary(intent, vehicle, issue, slot.slot_id, reason), "escalate": escalate}
    booking = await create_ticket_once(tools, body, slot, idem_key(thread["dealership"], thread["thread_id"]),
                                       deadline)
    if booking.failed:
        log.error("thread %s: create_ticket failed after retries; no ticket_id reported", thread["thread_id"])

    needs_human = bool(out is None or ambiguous or slot.unclear or booking.failed)
    log.info(json.dumps({"thread_id": thread["thread_id"], "llm_calls": usage.llm_calls,
                         "tokens": usage.prompt_tokens + usage.completion_tokens,
                         "reasoning_tokens": usage.reasoning_tokens,
                         "latency_ms": round((time.monotonic() - t0) * 1000), "llm_error": llm_error,
                         "intent": intent, "noise": noise, "booking": booking.status, "slot_note": slot.note,
                         "slot_source": customer_slot.source,
                         "review_threat": review_threat, "ticket_failed": booking.failed,
                         "needs_human": needs_human}))
    ticket = {
        "thread_id": thread["thread_id"],
        "customer_id": customer_id,
        "intent": intent,
        "vehicle": {"model": (vehicle or {}).get("model"), "reg_number": norm_reg((vehicle or {}).get("reg_number"))},
        "issue_category": issue,
        "urgency": urgency(today, [slot.requested_date, parse_date(out and out["deadline_date"]), insurance_expiry],
                           this_week=bool(out and out["this_week"]), stuck=bool(out and out["car_stuck"]),
                           escalate=escalate),
        "mood": _mood(out, customer_text, review_threat),
        "requested_slot": slot.requested,
        "booking": {"status": booking.status, "slot_id": booking.slot_id, "ticket_id": booking.ticket_id},
        "escalation": {"escalate": escalate, "reason": reason},
        "sales_lead": {"is_lead": interest != "none", "interest": interest, "evidence": evidence},
        "injection_detected": bool(INJECTION_RE.search(customer_text)) or bool(out and out["injection"]),
        "needs_human": needs_human,
        "usage": {"llm_calls": usage.llm_calls, "prompt_tokens": usage.prompt_tokens,
                  "completion_tokens": usage.completion_tokens},
    }
    if trace is not None:
        trace.update({
            "customer_found_by": found_by, "model_problem": llm_error, "noise": noise,
            "model_unsure": bool(out and out["intent_ambiguous"]), "vehicle_unclear": vehicle_ambiguous,
            "slot_source": customer_slot.source, "slot_problem": customer_slot.problem, "slot_note": slot.note,
            "slot_dates": sorted(d.isoformat() for d in customer_slot.dates),
            "slot_windows": sorted(customer_slot.windows), "review_threat": review_threat,
            "model_said_unsafe": bool(out and out["unsafe"]), "model_said_injection": bool(out and out["injection"]),
            "ticket_failed": booking.failed, "latency_ms": round((time.monotonic() - t0) * 1000)})
    return ticket

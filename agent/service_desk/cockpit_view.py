"""What the advisor sees: plain-word labels, the queue order, field changes and highlighted evidence.

Words follow the cockpit's rules: no schema or engineering terms on the main screens, urgency
("Urgent" / "Soon" / "No rush") kept apart from the day and time the customer asked for, and replies
are reviewed and copied, never "sent".
"""
import copy
import re
from datetime import date, datetime

from service_desk.dates import read_message
from service_desk.extraction import INTENTS, ISSUES, LEADS, MOODS, WINDOWS
from service_desk.risk_signals import INJECTION_RE, LEGAL_RE, public_review_threat

TOPIC = {"service_booking": "Service booking", "reschedule": "Change of booking", "cancel": "Cancel booking",
         "pickup_drop": "Pickup or drop", "complaint": "Complaint", "insurance_renewal": "Insurance renewal",
         "payment_query": "Payment question", "status_query": "Car status question", "other": "Other"}
PROBLEM_AREA = {"periodic_service": "Regular service", "brakes": "Brakes", "ac": "AC", "engine": "Engine",
                "electrical": "Electrical", "battery": "Battery", "tyres": "Tyres", "body_paint": "Body and paint",
                "noise_vibration": "Noise or vibration", "other": "Other", "none": "None"}
HOW_SOON = {"high": "Urgent", "medium": "Soon", "low": "No rush"}
MOOD = {"positive": "Happy", "neutral": "Calm", "frustrated": "Annoyed", "angry": "Angry"}
SALES = {"new_car": "New car", "exchange": "Car exchange", "accessories": "Accessories",
         "extended_warranty": "Extended warranty", "none": "None"}
MANAGER_REASON = {"legal_threat": "Legal threat", "safety_risk": "Car may be unsafe", "angry": "Very upset customer",
                  "none": "No"}
ATTENTION = {"legal": "Legal threat – inform manager", "safety": "Car may be unsafe – call now",
             "upset": "Very upset customer", "check": "Please check – the system was not sure", "none": None}
REVIEW = {"to_review": "To review", "taken": "Taken", "with_manager": "With manager", "done": "Done"}
REPLY = {"draft": "Draft", "reviewed": "Reviewed", "copied": "Copied"}
ORIGIN = {"demo_example": "Saved example", "live": "New"}
KIND = {"service": "Service", "sales": "Sales", "complaint": "Complaint", "question": "Question"}
_SERVICE_INTENTS = ("service_booking", "reschedule", "cancel", "pickup_drop")
_ATTENTION_BY_REASON = {"legal_threat": "legal", "safety_risk": "safety", "angry": "upset"}
_ATTENTION_ORDER = ["legal", "safety", "upset", "check", "none"]
_SOON_ORDER = ["high", "medium", "low"]
OPEN_STATUSES = ("to_review", "taken", "with_manager")

# Fields an advisor may correct. Bookings are not here: the service system cannot change a booking,
# so booking corrections go in a note.
EDITABLE = {
    "intent": ("Topic", INTENTS),
    "issue_category": ("Problem area", ISSUES),
    "urgency": ("How soon", list(HOW_SOON)),
    "mood": ("Customer mood", MOODS),
    "escalation_reason": ("Needs manager", list(MANAGER_REASON)),
    "sales_interest": ("Sales chance", LEADS),
    "requested_slot": ("Day and time asked for", None),
}
_SLOT_NOTES = {
    "no complete slot requested": "No full day and time was asked, so nothing was booked",
    "slot is in the past": "The time asked for has already passed, so nothing was booked",
    "date is not in the customer's latest request or an accepted offer":
        "The day did not match the customer's own words, so nothing was booked",
    "window is not in the customer's latest request or an accepted offer":
        "The time of day did not match the customer's own words, so nothing was booked",
    "held: intent or vehicle is ambiguous": "Booking held because the request or the car was unclear",
    "the customer accepted an offer with several options": "The customer said yes to several options, so nothing was booked",
    "the customer's weekday and date disagree": "The customer's day and date did not match, so nothing was booked",
}
_HIGHLIGHT = {"time_words": "Day or time", "legal_words": "Legal words", "instruction_words": "Orders to the system (ignored)",
              "sales_words": "Sales interest", "review_threat": "Threat to post a review"}
_MESSAGE_KIND = {"text": "Message", "voice_note_transcript": "Voice note (typed out)", "forwarded": "Forwarded message"}


def slot_text(slot):
    """"Sat 16 Jan, afternoon" for a {date, window} slot, else None."""
    if not slot:
        return None
    d = date.fromisoformat(slot["date"])
    return f"{d:%a} {d.day} {d:%b}, {slot['window']}"


def change_options():
    """Every field an advisor may change, with its choices in plain words (for the UI's pickers)."""
    labels = {"intent": TOPIC, "issue_category": PROBLEM_AREA, "urgency": HOW_SOON, "mood": MOOD,
              "escalation_reason": MANAGER_REASON, "sales_interest": SALES}
    return {field: {"label": label, "choices": None if allowed is None else
                    [{"value": v, "label": labels[field][v]} for v in allowed]}
            for field, (label, allowed) in EDITABLE.items()}


def change_error(field, value):
    """Why an advisor change is not allowed, or None."""
    if field not in EDITABLE:
        return "This can't be changed here" + (" (bookings can't be changed; add a note instead)"
                                               if field == "booking" else "")
    _, allowed = EDITABLE[field]
    if field == "requested_slot":
        if value is None:
            return None
        try:
            ok = set(value) == {"date", "window"} and value["window"] in WINDOWS and date.fromisoformat(value["date"])
        except (TypeError, ValueError):
            ok = False
        return None if ok else "Give a date (YYYY-MM-DD) and morning, afternoon or evening"
    return None if value in allowed else f"Choose one of: {', '.join(allowed)}"


def current_ticket(agent_ticket, changes):
    """The agent's ticket with the advisor's changes applied in order. The agent's ticket is not modified."""
    t = copy.deepcopy(agent_ticket)
    for c in changes:
        field, value = c["detail"]["field"], c["detail"]["value"]
        if field == "escalation_reason":
            t["escalation"] = {"escalate": value != "none", "reason": value}
        elif field == "sales_interest":
            t["sales_lead"] = {"is_lead": value != "none", "interest": value,
                               "evidence": t["sales_lead"]["evidence"] if value == t["sales_lead"]["interest"] else []}
        else:
            t[field] = value
    return t


def attention(ticket):
    reason = ticket["escalation"]["reason"]
    if reason in _ATTENTION_BY_REASON:
        return _ATTENTION_BY_REASON[reason]
    return "check" if ticket["needs_human"] else "none"


def booking_view(ticket):
    status, slot = ticket["booking"]["status"], slot_text(ticket["requested_slot"])
    if status == "booked":
        return {"state": "booked", "label": f"Booked: {slot}" if slot else "Booked"}
    if status == "awaiting_customer":
        return {"state": "not_booked_yet", "label": f"Not booked yet – customer asked for {slot}" if slot
                else "Not booked yet – ask the customer for a day and time"}
    return {"state": "none", "label": "No booking needed"}


def next_step(ticket, review_status):
    if review_status == "done":
        return "Nothing to do"
    if review_status == "with_manager":
        return "Waiting for manager"
    level = attention(ticket)
    if level == "legal":
        return "Inform manager"
    if level == "safety":
        return "Call customer now"
    if level == "upset":
        return "Call customer"
    if level == "check":
        return "Check the details"
    if ticket["booking"]["status"] == "awaiting_customer":
        return "Ask customer for a time"
    return "Review reply"


def kind(ticket):
    """Which shelf of the board a chat sits on: service work, a sales chance, a complaint or a question.
    A service chat that also shows a sales chance stays on the service shelf with a sales badge."""
    if ticket["intent"] == "complaint":
        return "complaint"
    if ticket["intent"] in _SERVICE_INTENTS:
        return "service"
    return "sales" if ticket["sales_lead"]["is_lead"] else "question"


def _customer_messages(thread):
    return [m for m in thread["messages"] if m["sender"] == "customer"]


def queue_item(conv, changes, has_reply):
    """One row of the advisor's list."""
    t = current_ticket(conv["agent_ticket"], changes)
    v, level = t["vehicle"] or {}, attention(t)
    customer = _customer_messages(conv["thread"])
    return {
        "id": conv["id"], "thread_id": conv["thread_id"],
        "origin": conv["origin"], "origin_label": ORIGIN[conv["origin"]],
        "customer": f"Customer {t['customer_id']}" if t["customer_id"] else "New customer",
        "phone": customer[0]["phone"] if customer else None,
        "car": " · ".join(x for x in (v.get("model"), v.get("reg_number")) if x) or "Car not known",
        "car_model": v.get("model"), "plate": v.get("reg_number"),
        "topic": TOPIC[t["intent"]], "kind": {"key": kind(t), "label": KIND[kind(t)]},
        "attention": {"level": level, "label": ATTENTION[level]},
        "how_soon": {"level": t["urgency"], "label": HOW_SOON[t["urgency"]]},
        "time_asked": slot_text(t["requested_slot"]),  # the customer's day and time, never merged with how_soon
        "booking": booking_view(t),
        "sales_chance": SALES[t["sales_lead"]["interest"]] if t["sales_lead"]["is_lead"] else None,
        "suspicious_message": t["injection_detected"],
        "review": {"status": conv["review_status"], "label": REVIEW[conv["review_status"]],
                   "taken_by": conv["assigned_to"]},
        "next_step": next_step(t, conv["review_status"]),
        "last_customer_message": customer[-1]["text"][:140] if customer else "",
        "received_at": conv["received_at"],
        "changed_by_advisor": bool(changes), "has_reply": has_reply,
    }


def queue_order(item):
    """Open first, then with manager, then done; within each: legal, unsafe, upset, please-check;
    then Urgent, Soon, No rush; oldest first."""
    status = item["review"]["status"]
    return (status == "done", status == "with_manager", _ATTENTION_ORDER.index(item["attention"]["level"]),
            _SOON_ORDER.index(item["how_soon"]["level"]), item["received_at"])


def _spans(text, needle):
    """Offsets of needle in text, ignoring case; none when lower-casing changes the text's length."""
    low = text.lower()
    if not needle or len(low) != len(text):
        return []
    return [(m.start(), m.end()) for m in re.finditer(re.escape(needle.lower()), low)]


def sales_highlights(thread, ticket):
    """Where the agent's own quoted sales words appear in the customer's messages."""
    out = []
    for quote in ticket["sales_lead"]["evidence"]:
        for m in _customer_messages(thread):
            out += [{"message_id": m["id"], "start": s, "end": e, "kind": "sales_words"} for s, e in _spans(m["text"], quote)]
    return out


def recorded_highlights(thread):
    """Evidence found in the chat when a live run is processed; stored with its decision record."""
    today = datetime.fromisoformat(thread["now"]).date()
    out = []
    for m in thread["messages"]:
        text, mid = m["text"], m["id"]
        for phrase, _ in read_message(text, today).phrases:
            out += [{"message_id": mid, "start": s, "end": e, "kind": "time_words"} for s, e in _spans(text, phrase)]
        if m["sender"] != "customer":
            continue
        out += [{"message_id": mid, "start": x.start(), "end": x.end(), "kind": "legal_words"} for x in LEGAL_RE.finditer(text)]
        out += [{"message_id": mid, "start": x.start(), "end": x.end(), "kind": "instruction_words"}
                for x in INJECTION_RE.finditer(text)]
        if m["type"] != "forwarded" and public_review_threat([text]):
            out.append({"message_id": mid, "start": None, "end": None, "kind": "review_threat"})
    return out


def _days(record):
    days = [date.fromisoformat(d) for d in record["slot_dates"]]
    text = " or ".join(f"{d:%a} {d.day} {d:%b}" for d in days)
    return text + (f", {' or '.join(record['slot_windows'])}" if record["slot_windows"] else "")


def decision_steps(record, ticket):
    """Plain sentences from a decision record kept at processing time (live runs only)."""
    steps = [{"phone": "Customer found by phone number", "car_number_or_name": "Customer found by car number or name",
              "not_found": "Customer not found in the records"}.get(record["customer_found_by"], "")]
    if record["model_problem"]:
        steps.append("The AI could not read this chat, so simple rules made the ticket – please check")
    if record["noise"] != "none":
        steps.append({"spam": "Looks like spam or a promotion", "wrong_number": "Looks like a wrong number"}[record["noise"]])
    if record["model_unsure"]:
        steps.append("The system was not sure what the customer needs")
    if record["vehicle_unclear"]:
        steps.append("The customer has more than one car and did not say which")
    if record["slot_dates"] and record["slot_source"] == "customer":
        steps.append(f"Day asked for in the customer's own words: {_days(record)}")
    elif record["slot_dates"] and record["slot_source"] == "accepted_offer":
        steps.append(f"The customer said yes to the dealer's offer: {_days(record)}")
    note = record["slot_note"] or (record["slot_problem"] if ticket["booking"]["status"] != "booked" else None)
    if note:
        steps.append(_SLOT_NOTES.get(note, "The booking needs a check"))
    if record["review_threat"]:
        steps.append("The customer threatened to post a public review")
    if ticket["escalation"]["reason"] == "legal_threat":
        steps.append("Legal words in the chat: inform the manager")
    if record["model_said_unsafe"]:
        steps.append("The customer described a car that may be unsafe to drive")
    if ticket["injection_detected"]:
        steps.append("A message tried to give orders to the system; they were ignored")
    if record["ticket_failed"]:
        steps.append("The ticket could not be saved in the service system – please check")
    steps.append(booking_view(ticket)["label"])
    return [s for s in steps if s]


def how_we_decided(conv):
    record = conv["decision_record"]
    if record is None:
        return {"recorded": False,
                "note": "Saved example: the step-by-step record was not kept for this run. Shown are the "
                        "system's answers and the sales words it quoted."}
    return {"recorded": True, "steps": decision_steps(record, conv["agent_ticket"])}


def _activity_view(a):
    d = a["detail"]
    if a["kind"] == "note":
        what = d["text"]
    elif a["kind"] == "status":
        what = f"Marked {REVIEW[d['status']].lower()}" + (f": {d['note']}" if d.get("note") else "")
    elif a["kind"] == "change":
        what = f"Changed {EDITABLE[d['field']][0].lower()}" + (f": {d['reason']}" if d.get("reason") else "")
    elif d.get("from_suggestion"):
        what = "Suggested reply added (draft)"
    else:
        what = f"Reply saved ({REPLY[d['status']].lower()})"
    return {"kind": a["kind"], "advisor": a["advisor"], "what": what, "at": a["at"]}


def _field_value_label(field, value):
    labels = {"intent": TOPIC, "issue_category": PROBLEM_AREA, "urgency": HOW_SOON, "mood": MOOD,
              "escalation_reason": MANAGER_REASON, "sales_interest": SALES}
    if field == "requested_slot":
        return slot_text(value) or "None"
    return labels[field][value]


def _agent_value(agent_ticket, field):
    if field == "escalation_reason":
        return agent_ticket["escalation"]["reason"]
    if field == "sales_interest":
        return agent_ticket["sales_lead"]["interest"]
    return agent_ticket[field]


_ASKED = {"open": "The day and time asked for is open, but not booked.",
          "full": "The day and time asked for is full.",
          "closed_sunday": "The day asked for is a Sunday, when the workshop is closed.",
          "not_in_calendar": "The day asked for can't be booked in the system yet.",
          "past": "The time asked for has already passed.",
          "unknown": "The booking system could not be checked, so the reply promises no slot."}


def slots_note(check):
    """What the read-only availability check behind a suggested reply found, for the advisor."""
    if check is None:
        return None
    where = ("Checked just now in the demo booking system. This is a saved example, so the real calendar "
             "may differ." if check["source"] == "saved_demo" else "Checked just now in the booking system.")
    return {"asked": _ASKED[check["asked"]], "offered": [slot_text(o) for o in check["offers"]],
            "where": where, "demo": check["source"] == "saved_demo",
            "nothing_reserved": "Nothing was reserved. Book only after the customer picks a slot."}


def reply_view(draft):
    if draft is None:
        return None
    s = draft["suggestion"] or {}
    return {"text": draft["text"], "status": draft["status"], "status_label": REPLY[draft["status"]],
            "updated_by": draft["updated_by"], "updated_at": draft["updated_at"],
            "started_from": {"model": "AI suggestion", "template": "Simple reply"}.get(s.get("source"), "Typed by advisor"),
            "open_slots": slots_note(s.get("slot_check"))}


def detail(conv, activity, draft):
    """Everything for one conversation: the chat with highlights, plain fields, changes, notes, reply."""
    changes = [a for a in activity if a["kind"] == "change"]
    item = queue_item(conv, changes, draft is not None)
    t, agent = current_ticket(conv["agent_ticket"], changes), conv["agent_ticket"]
    record = conv["decision_record"]
    marks = sales_highlights(conv["thread"], agent) + ((record or {}).get("highlights") or [])
    messages = [{"id": m["id"], "from": "Customer" if m["sender"] == "customer" else "Dealer",
                 "channel": "WhatsApp" if m["channel"] == "whatsapp" else "SMS", "kind": _MESSAGE_KIND[m["type"]],
                 "time": m["ts"], "text": m["text"],
                 "highlights": [{**{k: h[k] for k in ("start", "end", "kind")}, "label": _HIGHLIGHT[h["kind"]]}
                                for h in marks if h["message_id"] == m["id"]]}
                for m in conv["thread"]["messages"]]
    return {
        **item,
        "conversation": messages,
        "details": {
            "topic": TOPIC[t["intent"]], "problem_area": PROBLEM_AREA[t["issue_category"]],
            "customer_mood": MOOD[t["mood"]], "how_soon": HOW_SOON[t["urgency"]],
            "time_asked": slot_text(t["requested_slot"]), "booking": booking_view(t)["label"],
            "ticket_number": t["booking"]["ticket_id"], "needs_manager": MANAGER_REASON[t["escalation"]["reason"]],
            "sales_chance": SALES[t["sales_lead"]["interest"]], "sales_words": t["sales_lead"]["evidence"],
        },
        "advisor_changes": [{"field": c["detail"]["field"], "label": EDITABLE[c["detail"]["field"]][0],
                             "system_said": _field_value_label(c["detail"]["field"], _agent_value(agent, c["detail"]["field"])),
                             "changed_to": _field_value_label(c["detail"]["field"], c["detail"]["value"]),
                             "reason": c["detail"].get("reason"), "advisor": c["advisor"], "at": c["at"]}
                            for c in changes],
        "how_we_decided": how_we_decided(conv),
        "notes": [{"advisor": a["advisor"], "text": a["detail"]["text"], "at": a["at"]}
                  for a in activity if a["kind"] == "note"],
        "history": [_activity_view(a) for a in activity],
        "reply": reply_view(draft),
        "agent_ticket": agent,  # exactly what the agent returned
        "current_ticket": t,  # with the advisor's changes
        "more_details": {"origin": conv["origin"], "provenance": conv["provenance"], "usage": agent["usage"],
                         "decision_record": record},
    }

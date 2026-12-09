"""Slot authorization and the one-ticket-per-thread invariant.

- A slot is booked only when the model's slot and the slot read deterministically from the
  customer's own words (service_desk.dates) agree, and nothing about the thread is ambiguous.
  Otherwise the ticket is created with slot_id null.
- One Idempotency-Key per (dealership, thread_id): retries, re-posts and concurrent duplicates all
  land on the same server ticket.
- No slot_availability pre-check: create_ticket decides (409 full, 404 unknown slot). A pre-check
  would report "full" for a slot this thread already took, breaking recovery on re-post.
- A ticket_id or a "booked" status is reported only when the server returned it.
"""
import hashlib
from dataclasses import dataclass
from datetime import date

from service_desk.dates import slot_in_past
from service_desk.rules import parse_date

BOOKING_INTENTS = {"service_booking", "reschedule", "pickup_drop"}


@dataclass(frozen=True)
class SlotRequest:
    requested: dict | None = None  # {"date", "window"} the customer finally asked for
    slot_id: str | None = None  # only for a bookable date: inside the window, not a Sunday
    unclear: bool = False  # a booking-type ask with no complete, valid slot
    requested_date: date | None = None  # valid future date, even without a window (for urgency)
    note: str | None = None  # why the slot is unclear or held, for logs


@dataclass(frozen=True)
class Booking:
    status: str  # booked | awaiting_customer | not_needed
    slot_id: str | None
    ticket_id: str | None
    failed: bool  # create_ticket never succeeded within the retries/deadline


def idem_key(dealership, thread_id):
    return hashlib.sha256(f"{dealership}|{thread_id}".encode()).hexdigest()[:40]


def _slot_problem(out, day, window, evidence, now):
    """Why the model's slot cannot be booked, or None when the customer's own words back it."""
    if not out["slot_requested"] or day is None or window is None:
        return "no complete slot requested"
    if slot_in_past(day, window, now):
        return "slot is in the past"
    if evidence.problem:
        return evidence.problem
    if day not in evidence.dates:
        return "date is not in the customer's latest request or an accepted offer"
    if window not in evidence.windows:
        return "window is not in the customer's latest request or an accepted offer"
    return None


def resolve_slot(out, intent, evidence, now, booking_start, booking_end, hold=False):
    """Authorize the model's slot against the customer's words, then derive the slot_id.

    The full date is validated before deriving the year-less slot_id (S + MMDD + M/A/E).
    hold=True (ambiguous intent or vehicle) keeps the request on the ticket but books nothing.
    """
    if not out or intent not in BOOKING_INTENTS or out["help_now"]:  # emergency help is not a booking
        return SlotRequest()
    day, window = parse_date(out["slot_date"]), out["slot_window"]
    problem = _slot_problem(out, day, window, evidence, now)
    if problem:
        known = day if day in evidence.dates else next(iter(evidence.dates)) if len(evidence.dates) == 1 else None
        return SlotRequest(unclear=True, requested_date=known if known and known >= now.date() else None,
                           note=problem)
    slot_id = None
    if not hold and day.weekday() != 6 and booking_start <= day <= booking_end:
        slot_id = f"S{day:%m%d}{window[0].upper()}"
    return SlotRequest(requested={"date": day.isoformat(), "window": window}, slot_id=slot_id,
                       requested_date=day, note="held: intent or vehicle is ambiguous" if hold else None)


async def create_ticket_once(tools, body, slot, key, deadline):
    """Create the thread's single ticket, booking slot.slot_id when there is one and it is free."""
    result, ticket = "skipped", None
    if slot.slot_id:
        result, ticket = await tools.create_ticket({**body, "slot_id": slot.slot_id}, key, deadline)
    if result in ("skipped", "full", "unknown_slot"):  # a 409/404 stores no key: same key is safe
        result, ticket = await tools.create_ticket({**body, "slot_id": None}, key, deadline)
    if ticket and ticket.get("slot_id"):  # booked now, or an earlier booking recovered by replay
        return Booking("booked", ticket["slot_id"], ticket["ticket_id"], failed=False)
    status = "awaiting_customer" if slot.requested or slot.unclear else "not_needed"
    return Booking(status, None, ticket["ticket_id"] if ticket else None, failed=result == "failed")

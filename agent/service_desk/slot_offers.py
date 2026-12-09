"""Read-only slot checks for reply drafts: GET /slot_availability only, never create_ticket.

A draft may call a slot full only when this check saw it full, and may offer only slots this check saw
open. Offers are the open slots nearest the one the customer asked for; a slot whose check failed blocks
every farther offer, so "nearest" is never a guess.

Saved demo chats are checked against the demo booking system as it is now, not as it was when the chat
was processed, so the result carries its source ("saved_demo" or "live") for the advisor to see.
"""
import asyncio
from datetime import date, timedelta

from service_desk.dates import slot_in_past

HOURS = {"morning": 10, "afternoon": 14, "evening": 18}  # middle of each window, to rank by distance
RADIUS = 7  # days either side of the asked day that may be offered


def _distance(day, window, asked_day, asked_window):
    return abs((day - asked_day).days * 24 + HOURS[window] - HOURS[asked_window])


def nearest_open(seen, asked_day, asked_window, now):
    """Up to two open slots nearest the ask, and whether a failed check stopped the search."""
    positions = sorted(((d, w) for d in seen for w in HOURS
                        if (d, w) != (asked_day, asked_window) and not slot_in_past(d, w, now)),
                       key=lambda p: (_distance(*p, asked_day, asked_window), p[0], HOURS[p[1]]))
    offers = []
    for d, w in positions:
        day = seen[d]
        if day is None:  # this slot could not be checked and may be nearer than anything after it
            return offers, True
        slot = day.get(w) if isinstance(day, dict) else None
        if slot and slot["available"]:
            offers.append({"date": d.isoformat(), "window": w})
            if len(offers) == 2:
                break
    return offers, False


def asked_status(seen, asked_day, asked_window, now):
    if slot_in_past(asked_day, asked_window, now):
        return "past"
    day = seen.get(asked_day)
    if day is None:
        return "unknown"
    if isinstance(day, str):
        return "closed_sunday" if day == "closed_sunday" else "not_in_calendar"
    slot = day.get(asked_window)
    return "not_in_calendar" if slot is None else "open" if slot["available"] else "full"


async def check_slots(tools, asked, now, deadline, source):
    """What the booking system says now about the asked slot, plus up to two nearest open slots.

    {"source": saved_demo | live, "asked": open | full | closed_sunday | not_in_calendar | past | unknown,
     "offers": [{"date", "window"}, ...], "complete": False when a failed check cut the search short}
    """
    asked_day, asked_window = date.fromisoformat(asked["date"]), asked["window"]
    days = [d for d in (asked_day + timedelta(k) for k in range(-RADIUS, RADIUS + 1)) if d >= now.date()]
    # day -> {window: slot} | "closed_sunday" | "out_of_range" | None (not answered yet, or check failed)
    seen = dict.fromkeys(days)
    tasks = {asyncio.create_task(tools.day_slots(d.isoformat(), deadline)): d for d in days}
    pending = set(tasks)
    try:  # all days at once; stop as soon as nothing still pending could change the answer
        while pending:
            done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                seen[tasks[task]] = task.result()
            if (len(nearest_open(seen, asked_day, asked_window, now)[0]) == 2
                    or asked_status(seen, asked_day, asked_window, now) == "open"):
                break
    finally:
        for task in pending:
            task.cancel()
    offers, blocked = nearest_open(seen, asked_day, asked_window, now)
    status = asked_status(seen, asked_day, asked_window, now)
    if status == "open":
        offers, blocked = [], False  # the asked slot itself is free: offer it, nothing else to search
    return {"source": source, "asked": status, "offers": offers, "complete": not blocked}

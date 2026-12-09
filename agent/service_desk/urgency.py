"""Ticket urgency from the dates that matter (slot, deadline, insurance expiry) and escalation."""


def urgency(today, dates, this_week=False, stuck=False, escalate=False):
    """high: today/tomorrow (or overdue), stuck car or any escalation; medium: 2-6 days or this week."""
    if escalate or stuck:
        return "high"
    days = [(d - today).days for d in dates if d]
    if any(x <= 1 for x in days):
        return "high"
    # shortcut: 7-9 days is undefined in the schema; treated as low (labels: 10 days = low)
    if this_week or any(x <= 6 for x in days):
        return "medium"
    return "low"

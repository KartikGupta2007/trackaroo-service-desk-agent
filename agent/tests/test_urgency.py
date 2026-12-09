"""Urgency buckets."""
from datetime import date

import pytest

from service_desk.urgency import urgency


@pytest.mark.parametrize("days,kw,expected", [
    (0, {}, "high"), (1, {}, "high"), (-3, {}, "high"), (2, {}, "medium"), (6, {}, "medium"),
    (7, {}, "low"), (10, {}, "low"), (None, {}, "low"), (None, {"this_week": True}, "medium"),
    (20, {"escalate": True}, "high"), (None, {"stuck": True}, "high"),
])
def test_urgency_buckets(days, kw, expected):
    today = date(2027, 1, 13)
    d = None if days is None else date.fromordinal(today.toordinal() + days)
    assert urgency(today, [d], **kw) == expected

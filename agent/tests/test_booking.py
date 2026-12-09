"""One ticket per thread, bookings only when the server confirms them, and recovery on retries."""
import pytest

from service_desk.booking import idem_key
from harness import Harness, mock, ok, server_tickets, thread


def test_idempotency_key_is_per_dealership_and_thread():
    k = idem_key("Sharma Motors", "D001")
    assert k == idem_key("Sharma Motors", "D001")
    assert k != idem_key("Other Motors", "D001") and k != idem_key("Sharma Motors", "D002")


def test_books_free_requested_slot():
    h = Harness(ok())
    [o] = h.run(thread())
    assert o["booking"]["status"] == "booked" and o["booking"]["slot_id"] == "S0116A"
    assert o["booking"]["ticket_id"] == server_tickets()[0]["ticket_id"] and len(server_tickets()) == 1
    assert o["customer_id"] == "C0004" and o["vehicle"] == {"model": "Maruti Dzire", "reg_number": "KA51JX1253"}
    assert o["needs_human"] is False and o["urgency"] == "medium"
    assert o["usage"] == {"llm_calls": 1, "prompt_tokens": 900, "completion_tokens": 120}
    assert "/slot_availability" not in h.tool_paths


def test_503_after_commit_replays_instead_of_duplicating():
    h = Harness(ok(), force_after_first_create=True)
    [o] = h.run(thread())
    assert h.tool_paths.count("/create_ticket") == 2
    assert len(server_tickets()) == 1 and o["booking"]["status"] == "booked"
    assert o["booking"]["ticket_id"] == server_tickets()[0]["ticket_id"]


def test_repost_recovers_booking_of_last_free_place_without_slot_check():
    assert mock.SLOTS["S0118E"]["capacity"] - mock.SLOTS["S0118E"]["booked"] == 1
    h = Harness(ok(slot_date="2027-01-18", slot_window="evening"))
    first, second = h.run(thread("Monday shaam ko Dzire le aaunga"), n=2)
    assert first["booking"]["status"] == second["booking"]["status"] == "booked"
    assert first["booking"]["ticket_id"] == second["booking"]["ticket_id"]
    assert second["booking"]["slot_id"] == "S0118E" and len(server_tickets()) == 1
    assert "/slot_availability" not in h.tool_paths


def test_concurrent_requests_for_same_thread_share_one_ticket():
    mock.cfg.min_delay_ms, mock.cfg.max_delay_ms = 5, 30  # force interleaving inside the mock server
    a, b = Harness(ok()).run(thread(), n=2, concurrent=True)
    assert len(server_tickets()) == 1
    assert a["booking"] == b["booking"] and a["booking"]["status"] == "booked"


def test_full_slot_creates_ticket_without_reservation():
    before = mock.SLOTS["S0116M"]["booked"]
    [o] = Harness(ok(slot_window="morning")).run(thread("Dzire service Saturday subah chahiye"))
    assert o["booking"] == {"status": "awaiting_customer", "slot_id": None,
                            "ticket_id": server_tickets()[0]["ticket_id"]}
    assert o["requested_slot"] == {"date": "2027-01-16", "window": "morning"}
    assert server_tickets()[0]["slot_id"] is None and len(server_tickets()) == 1
    assert mock.SLOTS["S0116M"]["booked"] == before


@pytest.mark.parametrize("slot_date,text", [("2027-01-17", "Sunday subah aa jaun?"),  # Sunday
                                            ("2027-03-02", "2 March ko subah aaunga")])  # outside booking window
def test_unbookable_date_keeps_request_and_never_sends_a_slot(slot_date, text):
    h = Harness(ok(slot_date=slot_date, slot_window="morning"))
    [o] = h.run(thread(text))
    assert o["requested_slot"] == {"date": slot_date, "window": "morning"}
    assert o["booking"]["status"] == "awaiting_customer" and o["booking"]["slot_id"] is None
    assert o["booking"]["ticket_id"] and h.tool_paths.count("/create_ticket") == 1
    assert server_tickets()[0]["slot_id"] is None


def test_wrong_year_date_is_unclear_not_mapped_to_a_slot():
    [o] = Harness(ok(slot_date="2026-01-16")).run(thread())  # S0116A exists in 2027: must not be booked
    assert o["requested_slot"] is None and o["needs_human"] is True
    assert o["booking"]["status"] == "awaiting_customer" and server_tickets()[0]["slot_id"] is None


def test_create_ticket_outage_reports_no_ticket_and_no_booking_then_recovers():
    mock.cfg.failure_rate = 1.0  # every tool call fails; about half the creates commit before failing
    [o] = Harness(ok(), attempts=4).run(thread())
    assert o["booking"]["ticket_id"] is None and o["booking"]["slot_id"] is None
    assert o["booking"]["status"] == "awaiting_customer" and o["needs_human"] is True
    assert len(server_tickets()) <= 1  # possibly committed, never duplicated
    mock.cfg.failure_rate = 0.0  # outage over: a re-post lands on the same key
    [again] = Harness(ok()).run(thread())
    assert again["booking"]["ticket_id"] == server_tickets()[0]["ticket_id"] and len(server_tickets()) == 1


def test_lookup_outage_still_creates_one_ticket():
    [o] = Harness(ok(), fail_paths={"/customer_lookup"}, attempts=3).run(thread())
    assert o["customer_id"] is None and o["vehicle"]["model"] == "Maruti Dzire"
    assert o["booking"]["status"] == "booked" and len(server_tickets()) == 1

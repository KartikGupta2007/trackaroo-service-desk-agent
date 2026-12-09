"""A slot is booked only when the model and the customer's own words agree and nothing is ambiguous.

Each scripted model reply below is a plausible mistake (or the right answer); the server must never
hold a reservation the customer did not ask for or accept. Now is Wednesday 13 Jan 2027, 21:10.
"""
import pytest

from support import Harness, convo, ok, server_tickets, thread, two_car_customer


def run(turns, slot_date, slot_window, **llm):
    [o] = Harness(ok(slot_date=slot_date, slot_window=slot_window, **llm)).run(convo(*turns))
    return o


def assert_booked(o, slot_id):
    assert o["booking"]["status"] == "booked" and o["booking"]["slot_id"] == slot_id
    assert server_tickets()[0]["slot_id"] == slot_id and o["needs_human"] is False


def assert_not_booked(o):
    assert o["booking"]["status"] == "awaiting_customer" and o["booking"]["slot_id"] is None
    assert len(server_tickets()) == 1 and server_tickets()[0]["slot_id"] is None


# ---- dealer offers ----

UNACCEPTED_OFFERS = [
    ([("c", "Dzire ki service Sunday dopahar ho sakti hai?"),
      ("d", "Sunday band rehta hai ji. Monday dopahar khali hai."),
      ("c", "Monday mushkil hai, ghar pe puch ke batata hu")], ("2027-01-18", "afternoon")),
    ([("c", "Can I bring the Dzire in Thursday evening?"),
      ("d", "Thursday evening is taken, Friday 15th morning is open."),
      ("c", "Let me check my calendar and get back to you.")], ("2027-01-15", "morning")),
    ([("c", "शनिवार शाम को गाड़ी ला सकता हूँ?"), ("d", "शनिवार शाम फुल है, सोमवार सुबह खाली है।"),
      ("c", "सोचकर बताता हूँ")], ("2027-01-18", "morning")),
]


@pytest.mark.parametrize("turns,model_slot", UNACCEPTED_OFFERS)
def test_unaccepted_dealer_alternative_is_never_booked(turns, model_slot):
    o = run(turns, *model_slot)  # the model mistakes the dealer's offer for the customer's choice
    assert_not_booked(o)
    assert o["requested_slot"] is None and o["needs_human"] is True


def test_sunday_request_survives_an_unanswered_counter_offer():
    h = Harness(ok(slot_date="2027-01-17", slot_window="afternoon"))
    [o] = h.run(convo(*UNACCEPTED_OFFERS[0][0]))
    assert_not_booked(o)
    assert o["requested_slot"] == {"date": "2027-01-17", "window": "afternoon"} and o["needs_human"] is False
    assert h.tool_paths.count("/create_ticket") == 1  # a Sunday is never sent to the server


@pytest.mark.parametrize("turns", [
    [("c", "Dzire ki service karwani hai, kab ka slot milega?"), ("d", "Friday 15 Jan subah khali hai, book kar du?"),
     ("c", "haan kar do")],
    [("c", "डिज़ायर की सर्विस करवानी है"), ("d", "शुक्रवार सुबह खाली है, बुक कर दें?"), ("c", "ठीक है, कर दीजिए")],
    [("c", "Need a service slot for my Dzire"), ("d", "We can do Friday morning, shall I lock it?"),
     ("c", "Yes please, go ahead.")],
])
def test_explicitly_accepted_dealer_offer_is_booked(turns):
    assert_booked(run(turns, "2027-01-15", "morning"), "S0115M")


def test_plain_ok_to_several_options_is_not_a_booking():
    o = run([("c", "Dzire service karwani hai"), ("d", "Friday subah ya Monday shaam, dono khali hai"), ("c", "ok")],
            "2027-01-15", "morning")
    assert_not_booked(o)
    assert o["needs_human"] is True


# ---- changed and mismatched weekdays ----

CHANGED_DAY = [("c", "Tuesday shaam ko aaunga"), ("d", "Ji, Tuesday evening note kar liya"),
               ("c", "sorry Tuesday nahi ho payega, Thursday kar do")]


@pytest.mark.parametrize("model_slot,slot_id", [(("2027-01-14", "evening"), "S0114E"),  # new day, old window
                                                (("2027-01-19", "evening"), None)])  # stale: the dropped day
def test_changed_day_books_only_the_new_day(model_slot, slot_id):
    o = run(CHANGED_DAY, *model_slot)
    assert_booked(o, slot_id) if slot_id else assert_not_booked(o)


@pytest.mark.parametrize("model_slot,slot_id", [(("2027-01-22", "afternoon"), "S0122A"),
                                                (("2027-01-15", "afternoon"), None),  # "is Friday" was dropped
                                                (("2027-01-20", "afternoon"), None)])  # not a Friday at all
def test_next_friday_is_not_this_friday(model_slot, slot_id):
    o = run([("c", "is Friday nahi ho payega, next Friday dopahar rakh do")], *model_slot)
    assert_booked(o, slot_id) if slot_id else assert_not_booked(o)


@pytest.mark.parametrize("model_date", ["2027-01-22", "2027-01-21"])
def test_weekday_that_contradicts_the_date_is_never_booked(model_date):
    o = run([("c", "Thursday 22nd ko subah aa jaunga")], model_date, "morning")  # the 22nd is a Friday
    assert_not_booked(o)
    assert o["needs_human"] is True


@pytest.mark.parametrize("model_date,slot_id", [("2027-01-20", "S0120M"), ("2027-01-13", None)])
def test_same_weekday_as_today_never_books_a_slot_already_over(model_date, slot_id):
    turns = [("c", "मंगलवार सुबह आ सकता हूँ?"), ("d", "जी, मंगलवार सुबह खाली है"), ("c", "मंगलवार नहीं, बुधवार कर दीजिए")]
    o = run(turns, model_date, "morning")  # it is Wednesday 21:10: this morning is over
    assert_booked(o, slot_id) if slot_id else assert_not_booked(o)


# ---- deadlines are not slot requests ----

@pytest.mark.parametrize("text", ["gaadi Friday shaam tak wapas chahiye, kal subah chhod dunga",
                                  "Need it back by Friday evening. Can I drop it off tomorrow morning?"])
@pytest.mark.parametrize("model_slot,slot_id", [(("2027-01-14", "morning"), "S0114M"),
                                                (("2027-01-15", "evening"), None)])  # the deadline, not a slot
def test_deadline_is_never_booked_but_the_drop_off_is(text, model_slot, slot_id):
    o = run([("c", text)], *model_slot)
    assert_booked(o, slot_id) if slot_id else assert_not_booked(o)


@pytest.mark.parametrize("text", ["kal shaam tak gaadi ready chahiye", "कल शाम तक गाड़ी तैयार चाहिए"])
def test_deadline_alone_books_nothing(text):
    o = run([("c", text)], "2027-01-14", "evening")
    assert_not_booked(o)
    assert o["requested_slot"] is None


# ---- windows inherited across turns ----

@pytest.mark.parametrize("turns,model_slot,slot_id", [
    ([("c", "Friday dopahar slot milega?"), ("d", "Friday full hai ji"), ("c", "theek hai, phir Monday kar do")],
     ("2027-01-18", "afternoon"), "S0118A"),
    ([("c", "Thursday evening I'll drop the Dzire"), ("d", "Thursday evening confirmed"),
      ("c", "Sorry, can we do Friday instead, same time?")], ("2027-01-15", "evening"), "S0115E"),
    ([("c", "Thursday evening I'll drop the Dzire"), ("d", "Thursday evening confirmed"),
      ("c", "Sorry, can we do Friday instead, same time?")], ("2027-01-15", "morning"), None),  # window not inherited
    # a window only the dealer named, and the customer never accepted, is not the customer's
    ([("c", "Saturday ko aana hai"), ("d", "Saturday afternoon available hai"), ("c", "hmm dekhta hu")],
     ("2027-01-16", "afternoon"), None),
])
def test_window_inheritance(turns, model_slot, slot_id):
    o = run(turns, *model_slot)
    assert_booked(o, slot_id) if slot_id else assert_not_booked(o)


# ---- any ambiguity holds the booking (the D005 failure mode) ----

def test_ambiguous_intent_never_books_even_with_a_clear_slot():
    [o] = Harness(ok(intent_ambiguous=True)).run(thread())
    assert_not_booked(o)
    assert o["requested_slot"] == {"date": "2027-01-16", "window": "afternoon"} and o["needs_human"] is True


def test_unidentified_vehicle_never_books():
    c = two_car_customer()
    [o] = Harness(ok(vehicle_model=None)).run(thread(phone=c["phones"][0]))
    assert_not_booked(o)
    assert o["needs_human"] is True


def test_repair_instruction_never_books_the_dealers_slot():
    turns = [("c", "Service ke baad engine light on hai"), ("d", "Ma'am kal subah le aaiye, check kar lenge"),
             ("c", "KYUN LAAUN? ghar se le jao aur theek karke wapas do")]
    o = run(turns, "2027-01-14", "morning", intent="pickup_drop")  # the model reads the offer as accepted
    assert_not_booked(o)

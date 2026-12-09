"""Deterministic date and window reading, resolved against a fixed now (Wednesday 13 Jan 2027)."""
from datetime import date, datetime

import pytest

from service_desk.dates import calendar, date_phrases, read_message, read_slot, slot_in_past
from harness import NOW, convo

TODAY = datetime.fromisoformat(NOW).date()  # Wednesday


def d(day, month=1):
    return date(2027, month, day)


@pytest.mark.parametrize("text,dates", [
    ("fri dopahar ho jayega?", {d(15)}),
    ("next fri rakh do", {d(22)}),  # next calendar week, not the coming Friday
    ("is friday aa jaungi", {d(15)}),
    ("agle hafte budhvar ko", {d(20)}),
    ("Thursday next week works", {d(21)}),
    ("wednesday morning?", {d(13), d(20)}),  # same weekday as today: either one
    ("parso subah", {d(15)}),
    ("day after tomorrow evening", {d(15)}),
    ("tmrw 11am", {d(14)}),
    ("कल शाम को आऊँगा", {d(14)}),
    ("सोमवार सुबह रख दीजिए", {d(18)}),
    ("25 ko dopahar", {d(25)}),
    ("on the 19th, evening", {d(19)}),
    ("Monday 18th evening", {d(18)}),
    ("Thursday the 21st", {d(21)}),
    ("2 March ko", {d(2, 3)}),
    ("5 tareekh", {d(5, 2)}),  # day already past this month: next month
])
def test_resolves_date_phrases_against_now(text, dates):
    assert read_message(text, TODAY).requests == dates


@pytest.mark.parametrize("text", [
    "Sat sri akal ji, gaadi theek chal rahi hai",
    "3rd free service kab due hai?",
    "aaj kal bahut traffic hai",
    "around 10 baje call karna",
    "odometer 74k cross, pickup Rs 299",
    "next week kabhi bhi",
    "1st service ke baad se awaaz aa rahi hai",
])
def test_ignores_words_and_numbers_that_are_not_dates(text):
    assert read_message(text, TODAY).requests == set()


@pytest.mark.parametrize("text,dates", [
    ("Saturday ko booked hai, usko Monday kar do", {d(18)}),  # existing booking is moved away from
    ("service 19 ko hai, 21 kar do", {d(21)}),
    ("19 se 26 shift kar do", {d(26)}),
    ("Tuesday ki jagah Thursday", {d(14)}),
    ("instead of Friday, make it Saturday", {d(16)}),
    ("mera slot kal ka tha, ab Monday chahiye", {d(18)}),
    ("Friday nahi ho payega, Saturday chalega", {d(16)}),
    ("मंगलवार नहीं, गुरुवार कर दीजिए", {d(14)}),
    ("Saturday ko shaadi hai aur Saturday ko booked hai, Sunday kar do", {d(17)}),  # ruled out anywhere in msg
])
def test_replaced_dates_are_not_requests(text, dates):
    assert read_message(text, TODAY).requests == dates


@pytest.mark.parametrize("text", ["Friday shaam tak chahiye", "need it back by Saturday",
                                  "Monday se pehle ho jaye", "शुक्रवार तक गाड़ी चाहिए"])
def test_deadlines_are_not_requests(text):
    r = read_message(text, TODAY)
    assert r.requests == set() and r.windows == set()


@pytest.mark.parametrize("text,windows", [
    ("subah 10 baje", {"morning"}),
    ("around 11:30 am", {"morning"}),
    ("after 5", {"evening"}),
    ("4pm", {"evening"}),
    ("2 baje", {"afternoon"}),
    ("dopahar nahi, shaam ko", {"evening"}),
    ("दोपहर में नहीं आ पाऊँगा, सुबह ठीक है", {"morning"}),
    ("tonight", {"evening"}),
    ("Friday shaam tak chahiye, kal subah chhod dunga", {"morning"}),  # the deadline's window is not asked for
])
def test_windows(text, windows):
    assert read_message(text, TODAY).windows == windows


@pytest.mark.parametrize("text,conflict", [("Thursday 22nd ko subah", True), ("Friday 22nd ko subah", False),
                                           ("kal 15 Jan", True), ("kal 14 Jan", False)])
def test_weekday_and_date_must_agree(text, conflict):
    assert read_message(text, TODAY).conflict is conflict


def _slot(*turns):
    ev = read_slot(convo(*turns), datetime.fromisoformat(NOW))
    return sorted(ev.dates), sorted(ev.windows), ev.source, ev.problem


def test_accepted_offer_counts():
    assert _slot(("c", "service kab ho sakti hai?"), ("d", "Friday subah khali hai, book karu?"),
                 ("c", "haan kar do")) == ([d(15)], ["morning"], "accepted_offer", None)


def test_deferred_offer_leaves_the_customer_request():
    assert _slot(("c", "Saturday shaam?"), ("d", "Saturday full, Monday shaam khali hai"),
                 ("c", "sochke batata hu")) == ([d(16)], ["evening"], "customer", None)


def test_plain_ok_to_several_options_is_a_problem():
    dates, _, source, problem = _slot(("c", "service karwani hai"), ("d", "Friday subah ya Monday shaam?"), ("c", "ok"))
    assert source == "accepted_offer" and problem


def test_choosing_a_window_from_the_dealers_question():
    assert _slot(("c", "20 ko aana hai"), ("d", "Morning, afternoon ya evening?"),
                 ("c", "evening")) == ([d(20)], ["evening"], "accepted_offer", None)


def test_window_carries_over_when_only_the_day_changes():
    assert _slot(("c", "Friday dopahar slot milega?"), ("d", "Friday full hai ji"),
                 ("c", "phir Monday kar do"))[:2] == ([d(18)], ["afternoon"])


def test_forwarded_text_is_not_the_customers_request():
    th = convo(("c", "Offer valid till Sunday! Book a Saturday morning slot now"), ("c", "Tuesday subah aaunga"))
    th["messages"][0]["type"] = "forwarded"
    assert read_slot(th, datetime.fromisoformat(NOW)).dates == {d(19)}


def test_slot_in_past():
    now = datetime.fromisoformat(NOW)  # 21:10
    assert slot_in_past(d(13), "evening", now) and slot_in_past(d(12), "morning", now)
    assert not slot_in_past(d(14), "morning", now)


def test_date_phrases_for_the_prompt():
    th = convo(("c", "fri dopahar?"), ("d", "Friday afternoon available"), ("c", "is friday nahi, next fri"))
    assert date_phrases(th, datetime.fromisoformat(NOW)) == (
        '"fri"=2027-01-15 Fri; "friday"=2027-01-15 Fri; "next fri"=2027-01-22 Fri')


# ---- repair instructions are not acceptance ----

@pytest.mark.parametrize("reply", [
    "kyun laaun? ghar se le jao aur theek karke wapas do",
    "pehle gaadi sahi karo phir baat karna",
    "आप ही ले जाइए और ठीक करके वापस दीजिए",
    "theek ho jayega na kal tak?",
    "gaadi theek kar do jaldi",  # "kar do" naming a repair
    "pehle AC saaf kar do",
])
def test_repair_instruction_does_not_accept_a_dealer_offer(reply):
    dates, windows, source, _ = _slot(("c", "engine light on hai service ke baad"),
                                      ("d", "Ma'am kal subah le aaiye, check kar lenge"), ("c", reply))
    assert (dates, source) == ([], "none")


@pytest.mark.parametrize("reply", ["theek hai", "haan thik h", "ठीक है, ले आऊँगा", "sahi hai, aa jaunga"])
def test_plain_agreement_still_accepts(reply):
    assert _slot(("c", "service karwani hai"), ("d", "kal subah khali hai"), ("c", reply))[:3] == (
        [d(14)], ["morning"], "accepted_offer")


@pytest.mark.parametrize("reply", ["kar do", "haan ji kar dijiye", "jaldi kar do", "कर दीजिए", "book kar do please"])
def test_kar_do_right_after_a_single_offer_accepts_it(reply):
    assert _slot(("c", "service karwani hai"), ("d", "Friday subah khali hai, book karu?"), ("c", reply))[:3] == (
        [d(15)], ["morning"], "accepted_offer")


def test_kar_do_does_not_pick_between_several_options():
    assert _slot(("c", "service karwani hai"), ("d", "Friday subah ya Monday shaam?"), ("c", "kar do"))[2] == "none"


def test_kar_do_with_no_offer_before_it_is_nothing():
    assert _slot(("c", "service karwani hai"), ("d", "Ji, gaadi ka number bhejiye"), ("c", "kar do"))[2] == "none"


def test_calendar_labels_relative_days():
    cal = calendar(date(2027, 1, 13)).split("; ")
    assert len(cal) == 21 and cal[0] == "2027-01-13 Wed (today/aaj)" and cal[1] == "2027-01-14 Thu (tomorrow/kal)"
    assert cal[4] == "2027-01-17 Sun"

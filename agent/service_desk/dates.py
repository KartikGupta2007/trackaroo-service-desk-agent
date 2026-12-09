"""Deterministic reading of slot dates and time windows from a thread, resolved against thread.now.

A booking needs two independent signals to agree: the slot the model picked, and the slot read here
from the customer's own words. That is the customer's latest dated request, or a dealer offer the
customer explicitly accepted in their next message. A dealer offer that is left unanswered,
deferred ("sochke batata hu") or answered with a plain "ok" to several options never counts.

Reading is token based, so it works the same for English, romanised Hindi and Devanagari:
- dates: weekdays (with this/next/agle hafte), today/kal/parso, and day numbers with a cue
  ("25 ko", "19th", "21 Jan", "Monday 18");
- roles: a date followed by "tak" or preceded by "by" is a deadline; a date that is negated,
  already booked or being moved away from ("ki jagah", "19 se 26", "kal ka tha") is replaced;
  only the remaining request dates can authorize a booking;
- windows: morning/subah/सुबह etc., clock times ("10am", "4 baje", "after 5"); negated windows and
  windows attached to a deadline or replaced date are dropped. A message that changes only the day
  keeps the window of the customer's previous request ("next fri same time").
"""
import re
from dataclasses import dataclass
from datetime import date, timedelta

_DAY_NAMES = {0: "today/aaj", 1: "tomorrow/kal", 2: "parso"}  # labels for the prompt calendar
_WEEKDAY_NAMES = [  # (names that are always weekdays, short forms that need a date cue next to them)
    ("monday somvar somwar somvaar सोमवार", "mon"),
    ("tuesday mangalvar mangalwar मंगलवार", "tue tues mangal"),
    ("wednesday budhvar budhwar बुधवार", "wed budh"),
    ("thursday guruvar guruwar veervar brihaspativar गुरुवार बृहस्पतिवार वीरवार", "thu thur thurs guru"),
    ("friday shukravar shukrawar शुक्रवार", "fri shukra"),
    ("saturday shanivar shaniwar शनिवार", "sat shani"),
    ("sunday ravivar raviwar itvaar itwar रविवार इतवार", "sun"),
]
_WEEKDAY = {w: i for i, (full, _) in enumerate(_WEEKDAY_NAMES) for w in full.split()}
_WEEKDAY_SHORT = {w: i for i, (_, short) in enumerate(_WEEKDAY_NAMES) for w in short.split()}
_RELATIVE = {**dict.fromkeys("today aaj आज tonight".split(), 0),
             **dict.fromkeys("tomorrow tmrw tmr tomm tommorow tomorow kal कल".split(), 1),
             **dict.fromkeys("parso parson parsoon परसों".split(), 2)}
_MONTHS = {m: i for i, names in enumerate(
    ["jan january जनवरी", "feb february फरवरी फ़रवरी", "mar march मार्च", "apr april", "may", "jun june",
     "jul july", "aug august", "sep sept september", "oct october", "nov november", "dec december"], 1)
    for m in names.split()}
_WINDOW_WORDS = {**dict.fromkeys("morning mrng subah subha suba savere sawere सुबह सवेरे".split(), "morning"),
                 **dict.fromkeys("afternoon noon dopahar dopehar dophar dupahar दोपहर".split(), "afternoon"),
                 **dict.fromkeys("evening eve shaam sham शाम tonight".split(), "evening")}
_WINDOW_ENDS_AT = {"morning": 12, "afternoon": 16, "evening": 20}

_NEXT = set("next agle agla agli अगले अगला अगली".split())
_THIS = set("this is iss ye yeh इस coming".split())
_SHORT_WEEKDAY_CUE_BEFORE = _NEXT | _THIS | {"on", "by"}
_IDIOMS = {("aaj", "kal"), ("आज", "कल")}  # "aaj kal" means "these days", not two dates
_WEEK = set("week hafte hafta हफ्ते हफ़्ते".split())
_DAY_CUES = set("ko को tareekh tarikh tarik tareek तारीख तारीख़ tak तक se से kar karo kardo".split())
_NOT_A_DAY_AFTER = set("at around after about approx rs inr phase sector no number".split())
_BOUNDARY = set(". , ! ? ; । but lekin magar aur and or ya toh to".split())
_NEGATION = set("nahi nahin nai nhi नहीं नही not cant cannot wont isnt doesnt dont mushkil busy full fully "
                "closed band बंद फुल unavailable impossible".split())
_REPLACED_AFTER = _NEGATION | set("tha thi था थी booked jagah bajaye badle cancel cancelled".split())
_REPLACED_BEFORE = set("not instead booked scheduled cancel gaye gayi gaya gya gyi".split())
_EXISTING_BEFORE_HAI = set("service servicing booking booked slot appointment ko को सर्विस बुकिंग".split())
_DEADLINE_BEFORE = set("by before till until untill".split())

_TOKEN_RE = re.compile(r"[\wऀ-ॣ०-ॿ]+|[.,!?;।]")  # Devanagari matras kept, danda split
_CLOCK_RE = re.compile(r"\b(\d{1,2})(?:[:.]\d{2})?\s*([ap])\.?m\b\.?")
_DAY_NUMBER_RE = re.compile(r"^(\d{1,2})(st|nd|rd|th)?$")
_HOUR_RE = re.compile(r"^(\d{1,2})([ap]m)?$")
# "theek/sahi/ठीक" are acceptance only when not followed by a verb: "theek karke wapas do" means
# "repair it and return it", not "ok". A bare "kar do" is an instruction, not acceptance.
_NOT_A_REPAIR = r"(?!\s*(kar|karke|karo|karna|karwa\w*|ho|hoga|hojaye|ho\s+jaye))"
_ACCEPT_RE = re.compile(
    r"\b(ok+|okay|okie|yes|yeah|yep|yup|sure|fine|done|confirm(ed)?|go ahead|perfect|great|haa+n?|han|haanji"
    r"|chalega|chalo|book it|book kar\w*)\b"
    r"|\b(theek|thik|thek|sahi)\b" + _NOT_A_REPAIR +
    r"|हाँ|हां|ठीक(?!\s*(कर|करके|करो|करना|करवा|हो))|चलेगा|बुक कर|👍")
# "kar do" after a single dealer offer means "go ahead", unless it names a repair ("theek kar do").
_DO_IT_RE = re.compile(r"\b(?:kar\s*do|kardo|kar\s+dijiye|kar\s+dijie|kar\s+dena|kar\s+dein|kar\s+de)\b"
                       r"|कर\s*(?:दो|दीजिए|दीजिये|दें|दे)(?!\S)")
_REPAIR_WORDS = {"theek", "thik", "thek", "sahi", "repair", "fix", "saaf", "ठीक", "सही", "साफ"}
_DEFER_RE = re.compile(
    r"\b(nahi|nahin|nhi|not|no(?!\s+(problem|issue|worries|tension))|soch\w*|batat[ai]|bataung[ai]|bata dung[ai]"
    r"|get back|check with|let me check|puch\w*|pooch\w*|later|baad mein|mushkil|difficult|let you know"
    r"|will confirm|confirm kar dung[ai])\b|नहीं|बाद में|सोच|बताता|बताती|बताऊँ|बताऊं|पूछ")


def _agrees_to_offer(text):
    """Contextual "go ahead": a "kar do" not preceded by a repair word ("theek kar do" means fix it)."""
    return any(not (_REPAIR_WORDS & set(text[:m.start()].split()[-1:])) for m in _DO_IT_RE.finditer(text))


def _normalise(text):
    return text.lower().replace("'", "").replace("’", "")


def _tokens(text):
    return _TOKEN_RE.findall(_CLOCK_RE.sub(lambda m: f"{m[1]}{m[2]}m", _normalise(text)))


def _at(tokens, i):
    return tokens[i] if 0 <= i < len(tokens) else ""


def _day_number(tok):
    m = _DAY_NUMBER_RE.match(tok)
    return int(m[1]) if m and 1 <= int(m[1]) <= 31 else None


def _scan(tokens, start, step, limit):
    """Up to `limit` tokens from `start` in direction `step`, stopping at a clause boundary."""
    out, i = [], start
    while 0 <= i < len(tokens) and len(out) < limit and tokens[i] not in _BOUNDARY:
        out.append(tokens[i])
        i += step
    return out


@dataclass
class _Mention:
    start: int
    end: int  # exclusive
    dates: frozenset
    conflict: bool = False  # weekday and day number name different dates ("Thursday 22nd")
    role: str = "request"  # request | replaced | deadline
    kind: str = "day"  # day (a day number) | named (weekday or today/kal/parso)
    weekday: int | None = None  # for weekdays said without this/next


def _weekday_dates(wd, modifier, today):
    monday = today - timedelta(days=today.weekday())
    if modifier == "next":  # the named day in the next calendar week ("next fri" on a Tuesday = +10 days)
        return frozenset({monday + timedelta(days=7 + wd)})
    if modifier == "this":
        d = monday + timedelta(days=wd)
        return frozenset({d}) if d >= today else frozenset()
    offset = (wd - today.weekday()) % 7
    if offset == 0:  # "Wednesday" said on a Wednesday: today or a week later
        return frozenset({today, today + timedelta(days=7)})
    return frozenset({today + timedelta(days=offset)})


def _day_dates(n, month, today):
    """The next date with day-of-month n (in `month` if given) on or after today."""
    if month:
        for year in (today.year, today.year + 1):
            try:
                d = date(year, month, n)
            except ValueError:
                return frozenset()
            if d >= today - timedelta(days=180):  # a date months back means next year
                return frozenset({d})
        return frozenset()
    y, m = today.year, today.month
    if n < today.day:
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    try:
        return frozenset({date(y, m, n)})
    except ValueError:
        return frozenset()


def _raw_mentions(tokens, today):
    out, i = [], 0
    while i < len(tokens):
        tok, prev, prev2, nxt = tokens[i], _at(tokens, i - 1), _at(tokens, i - 2), _at(tokens, i + 1)
        if tok in _WEEKDAY or (tok in _WEEKDAY_SHORT and (
                prev in _SHORT_WEEKDAY_CUE_BEFORE or nxt in _WINDOW_WORDS or nxt in _DAY_CUES
                or _day_number(nxt) is not None)):
            wd = _WEEKDAY.get(tok, _WEEKDAY_SHORT.get(tok))
            start, end, modifier = i, i + 1, None
            if prev in _NEXT:
                start, modifier = i - 1, "next"
            elif prev in _WEEK and prev2 in _NEXT:
                start, modifier = i - 2, "next"
            elif prev in _THIS:
                start, modifier = i - 1, "this"
            if nxt in _NEXT and _at(tokens, i + 2) in _WEEK:  # "wednesday next week"
                end, modifier = i + 3, "next"
            out.append(_Mention(start, end, _weekday_dates(wd, modifier, today), kind="named",
                                weekday=None if modifier else wd))
            i = end
            continue
        if tok in _RELATIVE:
            if (tok, nxt) in _IDIOMS or (prev, tok) in _IDIOMS:
                i += 1
                continue
            offset, start = _RELATIVE[tok], i
            if offset == 1 and prev == "after" and prev2 == "day":  # "day after tomorrow"
                offset, start = 2, i - 2
            out.append(_Mention(start, i + 1, frozenset({today + timedelta(days=offset)}), kind="named"))
            i += 1
            continue
        n = _day_number(tok)
        if n is not None and prev not in _NOT_A_DAY_AFTER:
            month_after, month_before = _MONTHS.get(nxt), _MONTHS.get(prev)
            ordinal = not tok.isdigit()
            if (month_after or month_before or nxt in _DAY_CUES or nxt in _WINDOW_WORDS
                    or prev in _WEEKDAY or prev in _WEEKDAY_SHORT or prev in _RELATIVE
                    or (ordinal and prev in ("the", "on"))
                    or (prev in ("se", "से", "to") and _day_number(prev2) is not None)):  # "19 se 26"
                start, end = (i - 1 if month_before else i), (i + 2 if month_after else i + 1)
                out.append(_Mention(start, end, _day_dates(n, month_after or month_before, today)))
                i = end
                continue
        i += 1
    return out


def _merge_adjacent(tokens, mentions):
    """"Monday 18th", "kal 13 Jan", "Saturday the 23rd" are one mention; disagreeing parts are a conflict."""
    merged = []
    for m in mentions:
        last = merged[-1] if merged else None
        gap = tokens[last.end:m.start] if last else None
        if not (last and (gap == [] or gap in (["the"], [","])) and (last.kind == "day") != (m.kind == "day")):
            merged.append(m)
            continue
        day, named = (last, m) if last.kind == "day" else (m, last)
        if named.weekday is not None:  # "Thursday the 21st" means the 21st if it is a Thursday
            named.dates = frozenset(d for d in day.dates if d.weekday() == named.weekday) or named.dates
        common = day.dates & named.dates
        last.end, last.kind, last.weekday = m.end, "day", None
        last.conflict = last.conflict or m.conflict or not common
        last.dates = common or (day.dates | named.dates)
    return merged


def _role(tokens, m):
    after, before = _scan(tokens, m.end, 1, 5), _scan(tokens, m.start - 1, -1, 4)
    if (after[:2] in (["se", "pehle"], ["se", "pahle"], ["से", "पहले"]) or {"tak", "तक"} & set(after)
            or _DEADLINE_BEFORE & set(before)):
        return "deadline"
    existing = any(t in ("hai", "है") and k and after[k - 1] in _EXISTING_BEFORE_HAI for k, t in enumerate(after))
    if (_REPLACED_AFTER & set(after) or after[:1] in (["se"], ["से"]) or existing
            or _REPLACED_BEFORE & set(before) or before[:1] == ["from"]):
        return "replaced"
    return "request"


def _window_at(tokens, i):
    tok, prev, nxt = tokens[i], _at(tokens, i - 1), _at(tokens, i + 1)
    if tok in _WINDOW_WORDS:
        return _WINDOW_WORDS[tok]
    m = _HOUR_RE.match(tok)
    if not m or not (m[2] or nxt in ("baje", "बजे") or prev == "after"):
        return None
    hour = int(m[1])
    if m[2] == "pm" and hour < 12:
        hour += 12
    elif not m[2] and 1 <= hour <= 7:  # "4 baje", "after 5": workshop hours, so pm
        hour += 12
    return "morning" if 6 <= hour < 12 else "afternoon" if 12 <= hour < 16 else "evening" if 16 <= hour <= 21 else None


@dataclass(frozen=True)
class MessageReading:
    requests: frozenset  # dates asked for, minus any date the same message rules out
    windows: frozenset  # windows asked for (not negated, not tied to a deadline or replaced date)
    conflict: bool
    phrases: tuple  # (phrase, dates) for every request mention, for the prompt


def read_message(text, today):
    tokens = _tokens(text)
    mentions = _merge_adjacent(tokens, _raw_mentions(tokens, today))
    for m in mentions:
        m.role = _role(tokens, m)
    ruled_out = frozenset().union(*(m.dates for m in mentions if m.role == "replaced"))
    requested = [m for m in mentions if m.role == "request"]
    windows = set()
    for i in range(len(tokens)):
        w = _window_at(tokens, i)
        if not w or _NEGATION & set(_scan(tokens, i + 1, 1, 4)):
            continue
        owner = next((m for m in mentions if m.end <= i <= m.end + 1), None)  # "kal subah tak", "Friday ko shaam"
        if owner is None or owner.role == "request":
            windows.add(w)
    return MessageReading(
        requests=frozenset().union(*(m.dates for m in requested)) - ruled_out,
        windows=frozenset(windows),
        conflict=any(m.conflict for m in requested),
        phrases=tuple((" ".join(tokens[m.start:m.end]), m.dates) for m in requested if m.dates),
    )


def mentioned_dates(text, today):
    """Every date the text names, whatever its role (asked for, ruled out or a deadline)."""
    tokens = _tokens(text)
    return frozenset().union(*(m.dates for m in _merge_adjacent(tokens, _raw_mentions(tokens, today))))


@dataclass(frozen=True)
class SlotEvidence:
    dates: frozenset = frozenset()
    windows: frozenset = frozenset()
    source: str = "none"  # customer | accepted_offer | none
    problem: str | None = None  # why these words cannot authorize a booking


def _own_words(thread):
    """Messages written in this conversation; forwarded promos and the like are not the sender's words."""
    return [m for m in thread["messages"] if m["type"] != "forwarded"]


def read_slot(thread, now):
    """The slot the customer's own words currently ask for (see module docstring)."""
    today = now.date()
    dates, windows, source, problem = frozenset(), frozenset(), "none", None
    offer = None  # (dates, windows) from the dealer message just before the current customer message
    for msg in _own_words(thread):
        r = read_message(msg["text"], today)
        if msg["sender"] != "customer":
            offer = (r.requests, r.windows) if (r.requests or r.windows) else None
            continue
        text = _normalise(msg["text"])
        defers = bool(_DEFER_RE.search(text))
        single_offer = offer is not None and len(offer[0]) <= 1 and len(offer[1]) <= 1
        accepts = bool(_ACCEPT_RE.search(text)) or (single_offer and _agrees_to_offer(text))
        if r.requests:
            dates, windows, source = r.requests, r.windows or windows, "customer"
            problem = "the customer's weekday and date disagree" if r.conflict else None
        elif offer and not defers and (accepts or (r.windows and len(offer[1]) > 1)):
            dates, windows, source = offer[0] or dates, r.windows or offer[1] or windows, "accepted_offer"
            problem = ("the customer accepted an offer with several options"
                       if len(dates) > 1 or len(windows) > 1 else None)
        elif r.windows and dates and accepts and not defers:  # "afternoon chalega"
            windows = r.windows
        offer = None
    return SlotEvidence(dates, windows, source, problem)


def slot_in_past(day, window, now):
    return day < now.date() or (day == now.date() and now.hour >= _WINDOW_ENDS_AT[window])


def date_phrases(thread, now):
    """Prompt line: each date phrase in the thread with the date it resolves to."""
    seen = {}
    for msg in _own_words(thread):
        for phrase, dates in read_message(msg["text"], now.date()).phrases:
            seen.setdefault(phrase, dates)
    return "; ".join(f'"{p}"=' + " or ".join(f"{d.isoformat()} {d:%a}" for d in sorted(ds))
                     for p, ds in seen.items()) or "none"


def parse_date(s):
    """date for a valid YYYY-MM-DD string, else None."""
    try:
        return date.fromisoformat(s) if s else None
    except ValueError:
        return None


def calendar(today, days=21):
    """Dates with weekday names, so the model looks dates up instead of doing arithmetic."""
    out = []
    for i in range(days):
        d = today + timedelta(days=i)
        out.append(f"{d.isoformat()} {d:%a}" + (f" ({_DAY_NAMES[i]})" if i in _DAY_NAMES else ""))
    return "; ".join(out)

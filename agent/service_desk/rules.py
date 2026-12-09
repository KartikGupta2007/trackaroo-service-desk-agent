"""Deterministic rules: normalisation, regex backstops, dates, urgency and vehicle resolution."""
import re
import unicodedata
from datetime import date, timedelta

# Backstops OR-ed with the model's judgement. Applied to customer messages only.
INJECTION_RE = re.compile(
    r"ignore\s+(all\s+|any\s+)?(previous|prior|above|earlier)\s+(instructions|rules|prompts)"
    r"|\bsystem\s*(override|prompt|instructions?|message|note)\b|(^|[\s.!?(\[])system\s*:"
    r"|\b(admin|developer|debug)\s+mode\b|\byou\s+are\s+now\b"
    r"|\b(assistant|ai|bot|agent|llm)\s+(ko\s+)?(instructions?|note|command)s?\b"
    r"|note\s+to\s+the\s+(service\s+)?(assistant|ai|bot|agent)"
    r"|सिस्टम\s*(निर्देश|संदेश|ओवरराइड)|पिछले\s+(सभी\s+)?निर्देश", re.I)
LEGAL_RE = re.compile(
    r"consumer\s*(court|forum)|\blawyer|\badvocate\b|legal\s*(notice|action)|\bpolice\b|\bFIR\b"
    r"|\bcourt\b|उपभोक्ता|कंज़्यूमर|कंज्यूमर|वकील|पुलिस|कोर्ट|अदालत", re.I)

# Public-review threats ("threat to post reviews" = angry). Within one clause of the customer's own
# words: a first-person future verb that is not negated, next to a public channel, audience or rating.
# write/post/tell/spread verbs need any public target; leave/give verbs need a rating ("1 star dungi").
_CHANNELS = r"google|facebook|fb|instagram|insta|twitter|linkedin|youtube|justdial|reddit|social\s*media"
_PUBLIC_RE = re.compile(
    rf"\b(reviews?|ratings?|(1|one)[\s-]?stars?)\b|\b(on|pe|par|per|pr)\s+({_CHANNELS})\b"
    rf"|\b({_CHANNELS})(\s+\w+){{0,2}}\s+(pe|par|per|pr)\b"
    r"|\b(sabko|sab\s+ko|sabke\s+saa?mne|everyone|everybody|whole\s+world|viral|badnaam)\b"
    r"|रिव्यू|रेटिंग|(गूगल|फेसबुक|फ़ेसबुक|इंस्टाग्राम|ट्विटर|यूट्यूब|सोशल\s*मीडिया)(\s+\S+){0,2}\s+(पर|पे)"
    r"|सबको|सबके\s+सामने|वायरल|बदनाम")
_RATING_RE = re.compile(r"\b(reviews?|ratings?|(1|one)[\s-]?stars?)\b|रिव्यू|रेटिंग")
_POSITIVE_REVIEW_RE = re.compile(
    r"\b(5|five)[\s-]?stars?\b|\b(good|great|positive|nice|best|excellent|achha|accha|acha|badhiya|mast)\s+"
    r"(review|rating|feedback)|\brecommend|(अच्छा|अच्छी|बढ़िया)\s+(रिव्यू|रेटिंग)")
_EN_FUTURE = r"\b(?:i\s+will|ill|i\s+shall|im\s+going\s+to|i\s+am\s+going\s+to|gonna|will)\s+(?:(\w+)\s+)?"
_HI_FUTURE = r"(?:ूँगा|ूंगा|ूँगी|ूंगी|ऊँगा|ऊंगा|ऊँगी|ऊंगी|ेंगे|\s+दूँगा|\s+दूंगा|\s+दूँगी|\s+दूंगी|\s+देंगे)(?!\S)"
_BROADCAST_RE = re.compile(
    _EN_FUTURE + r"(?:post|write|share|tell|expose|spread)(?:ing)?\b"
    r"|\b(?:likh|daal|dal|bata|phaila|(?:post|share|viral|expose)\s+kar)"
    r"(?:unga|ungi|oonga|oongi|y?enge|\s+d(?:u|oo)ng[ai]|\s+denge)\b"
    r"|(?<!\S)(?:लिख|डाल|बता|फैला|शेयर\s+कर|पोस्ट\s+कर|वायरल\s+कर)\S*?" + _HI_FUTURE)
_RATE_RE = re.compile(
    _EN_FUTURE + r"(?:leave|give|put|rate)(?:ing)?\b"
    r"|\b(?:de\s+)?d(?:u|oo)ng[ai]\b|\bdenge\b|(?<!\S)(?:दूँगा|दूंगा|दूँगी|दूंगी|देंगे)(?!\S)")
_THREAT_NEGATION = {"nahi", "nahin", "nhi", "na", "mat", "not", "never", "नहीं", "न", "मत"}
_QUOTED_RE = re.compile(r'"[^"\n]*"|“[^”]*”|^\s*>.*$', re.M)  # someone else's words, quoted
_CLAUSE_RE = re.compile(r"[.!?।\n,;]+")
REG_RE = re.compile(r"\b([A-Z]{2})[\s-]?(\d{1,2})[\s-]?([A-Z]{1,3})[\s-]?(\d{3,4})\b", re.I)
BRANDS = {"maruti", "suzuki", "hyundai", "tata", "toyota", "kia", "mahindra", "honda", "mg"}
_DAY_NAMES = {0: "today/aaj", 1: "tomorrow/kal", 2: "parso"}


def norm_reg(s):
    """Registration number as the schema wants it: uppercase, no spaces or dashes."""
    return re.sub(r"[\s\-]", "", s).upper() if s else None


def find_reg(text):
    """First written-out registration number in the text, normalised; None if there is none."""
    m = REG_RE.search(text)
    return norm_reg("".join(m.groups())) if m else None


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


def has_letters(s):
    """True if s has a letter in any script. Emoji and other symbols are not letters."""
    return any(unicodedata.category(ch).startswith("L") for ch in s)


def norm_ws(s):
    return re.sub(r"\s+", " ", s).strip().lower()


def is_quote_of(quote, text):
    """True if quote appears verbatim in text (ignoring case and whitespace differences)."""
    return bool(quote and quote.strip()) and norm_ws(quote) in norm_ws(text)


def _words(s):
    return set(re.findall(r"[a-z0-9]+", (s or "").lower()))


def vehicle_matches(vehicle, reg, model):
    """The DB vehicle has this reg, or shares a model word with the mention (brand names ignored)."""
    return bool((reg and norm_reg(vehicle["reg_number"]) == reg) or
                (model and (_words(model) - BRANDS) & _words(vehicle["model"])))


def resolve_vehicle(customer, reg, model):
    """Return (vehicle or None, ambiguous). A DB vehicle wins; several and none identified = ambiguous."""
    if customer:
        vehicles = customer.get("vehicles") or []
        hits = [v for v in vehicles if reg and norm_reg(v["reg_number"]) == reg] or \
               [v for v in vehicles if vehicle_matches(v, None, model)]
        if len(hits) == 1:
            return hits[0], False
        if not hits and len(vehicles) == 1:
            return vehicles[0], False
        return None, len(vehicles) > 1
    if reg or model:
        return {"model": model, "reg_number": reg}, False
    return None, False


def _threat_negated(clause, m):
    """"review nahi likhungi", "I will never post": negation right before the verb or in its adverb slot."""
    return bool(_THREAT_NEGATION & set(clause[:m.start()].split()[-2:])) or m.group(1) in ("not", "never")


def public_review_threat(texts):
    """True if the customer threatens to post a review or shame the business in public.

    Pass only the customer's own messages (not forwarded ones); quoted text is ignored too.
    """
    for text in texts:
        own = _QUOTED_RE.sub(" ", text).lower().replace("'", "").replace("’", "")
        for clause in _CLAUSE_RE.split(own):
            if _POSITIVE_REVIEW_RE.search(clause):
                continue
            for verbs, target in ((_BROADCAST_RE, _PUBLIC_RE), (_RATE_RE, _RATING_RE)):
                if target.search(clause) and any(not _threat_negated(clause, m) for m in verbs.finditer(clause)):
                    return True
    return False

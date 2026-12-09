"""Deterministic backstops OR-ed with the model's judgement: prompt injection, legal threats and
public-review threats. Apply them to the customer's own messages only."""
import re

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

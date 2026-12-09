"""Checks that words the model quotes (lead evidence, positive-mood words) are really the customer's."""
import re
import unicodedata


def has_letters(s):
    """True if s has a letter in any script. Emoji and other symbols are not letters."""
    return any(unicodedata.category(ch).startswith("L") for ch in s)


def norm_ws(s):
    return re.sub(r"\s+", " ", s).strip().lower()


def is_quote_of(quote, text):
    """True if quote appears verbatim in text (ignoring case and whitespace differences)."""
    return bool(quote and quote.strip()) and norm_ws(quote) in norm_ws(text)

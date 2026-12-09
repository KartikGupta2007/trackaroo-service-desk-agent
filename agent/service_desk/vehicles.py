"""Vehicle identity: registration numbers, and matching a mention to the customer's DB vehicles."""
import re

REG_RE = re.compile(r"\b([A-Z]{2})[\s-]?(\d{1,2})[\s-]?([A-Z]{1,3})[\s-]?(\d{3,4})\b", re.I)
BRANDS = {"maruti", "suzuki", "hyundai", "tata", "toyota", "kia", "mahindra", "honda", "mg"}


def norm_reg(s):
    """Registration number as the schema wants it: uppercase, no spaces or dashes."""
    return re.sub(r"[\s\-]", "", s).upper() if s else None


def find_reg(text):
    """First written-out registration number in the text, normalised; None if there is none."""
    m = REG_RE.search(text)
    return norm_reg("".join(m.groups())) if m else None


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

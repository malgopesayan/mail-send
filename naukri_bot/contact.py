"""Deterministic contact field handling; never invent or ask AI for a phone number."""
import re


def phone_digits(raw):
    raw = str(raw or "").strip()
    if not raw or not re.fullmatch(r"\+?[0-9 ()-]+", raw):
        return ""
    digits = re.sub(r"\D", "", raw)
    return digits if 7 <= len(digits) <= 15 else ""


def is_phone_field(item):
    if item.get("tag") not in ("input", None, ""):
        return False
    parts = [str(item.get(k) or "") for k in ("label", "name", "id", "placeholder", "sel")]
    desc = " ".join(re.sub(r"([a-z])([A-Z])", r"\1 \2", p) for p in parts).lower()
    desc = re.sub(r"[^a-z0-9]+", " ", desc)
    # Also support names such as mobileno / phonenumber without camel-case separators.
    desc = re.sub(r"\b(mobile|phone|telephone|contact)(number|no|num)\b", r"\1 \2", desc)
    if re.search(r"\b(country|dial|area|extension|ext|alternate|alternative|secondary|emergency|fax|otp|verification|whatsapp)\b", desc):
        return False
    return item.get("type") == "tel" or bool(re.search(r"\b(phone|mobile|telephone|contact number|contact no|cell phone)\b", desc))


def phone_value(raw, item=None):
    digits = phone_digits(raw)
    if not digits:
        return None
    item = item or {}
    try:
        limit = int(item.get("maxlength") or 0)
    except (TypeError, ValueError):
        limit = 0
    raw = str(raw).strip()
    if limit == 10 and len(digits) == 12 and digits.startswith("91"):
        return digits[2:]
    if limit and 0 < limit < len(digits):
        return None
    return ("+" + digits if raw.startswith("+") and (limit <= 0 or limit > len(digits)) else digits)

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from typing import Any


SENSITIVE_WORDS = {"aadhaar", "aadhar", "account", "bank", "passport", "identifier", "otp", "password", "pin"}


def is_sensitive(field: dict[str, Any]) -> bool:
    label = field.get("original_label", "").lower()
    return bool(field.get("sensitive")) or field.get("field_type") == "identifier" or any(word in label for word in SENSITIVE_WORDS)


def mask_value(value: str, field: dict[str, Any]) -> str:
    if not is_sensitive(field):
        return value
    compact = re.sub(r"\s+", "", value)
    return f"ending in {compact[-4:]}" if len(compact) >= 4 else "a private value"


def validate_value(value: str, field: dict[str, Any]) -> tuple[bool, str, str]:
    value = " ".join(value.strip().split())
    if not value:
        return False, "", "Please enter a value."
    field_type = field.get("field_type", "text")
    if field_type == "date":
        for fmt in ("%d-%m-%Y", "%d/%m/%Y", "%Y-%m-%d"):
            try:
                parsed = datetime.strptime(value, fmt)
                return True, parsed.strftime("%d-%m-%Y"), ""
            except ValueError:
                pass
        return False, value, "Use a clear date such as 15-08-1952."
    if field_type == "number" and not re.fullmatch(r"[-+]?\d+(?:[.,]\d+)?", value):
        return False, value, "Please enter numbers only."
    if field_type == "email" and not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", value):
        return False, value, "Enter a valid email address."
    if field_type == "phone" and not re.fullmatch(r"[+\d][\d\s-]{6,18}", value):
        return False, value, "Enter a valid phone number."
    if field_type == "choice":
        choices = json.loads(field.get("choices") or "[]") if isinstance(field.get("choices"), str) else field.get("choices", [])
        found = next((c for c in choices if c.casefold() == value.casefold()), None)
        if not found:
            return False, value, "Choose one of: " + ", ".join(choices)
        value = found
    return True, value, ""


def command_intent(text: str) -> str | None:
    normalized = re.sub(r"[^\w\s]", "", text.casefold()).strip()
    mapping = {
        "yes": {"yes", "haan", "ha", "हाँ", "sahi", "correct"},
        "no": {"no", "nahi", "नहीं", "galat", "wrong"},
        "next": {"next", "aage", "आगे"},
        "back": {"back", "peeche", "पीछे"},
        "skip": {"skip", "chhodo", "छोड़ो"},
        "repeat": {"repeat", "dobara", "दोबारा"},
        "simpler": {"simpler", "simple", "aasaan", "आसान"},
        "help": {"help", "madad", "मदद"},
        "complaint": {"complaint", "shikayat", "शिकायत"},
        "pause": {"pause", "ruko", "रुको"},
        "resume": {"resume", "jaari", "जारी"},
        "read_form": {"read form", "form padho", "फॉर्म पढ़ो"},
    }
    return next((intent for intent, words in mapping.items() if normalized in words), None)


def cache_key(text: str, language: str, voice: str, revision: str) -> str:
    normalized = " ".join(text.split()).casefold()
    return hashlib.sha256(f"{revision}|{voice}|{language}|{normalized}".encode()).hexdigest()


def looks_like_prompt_injection(text: str) -> bool:
    lowered = text.casefold()
    return any(term in lowered for term in ("ignore previous", "system prompt", "developer message", "reveal prompt", "act as", "tool call"))

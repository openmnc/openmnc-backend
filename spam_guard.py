"""
Lightweight bot and spam protection for public forms.

Three layers, none of which needs a third-party key or asks visitors to click anything:
1. Honeypot: the site renders a hidden field (`omc_hp`) that people never see or fill.
   Bots that fill every field are accepted with a normal-looking response and dropped.
2. Time check: the site sends how long the form was open (`form_elapsed_ms`). A submit
   faster than a person can type is refused with a friendly "please send again" message,
   so a real visitor who is very quick can simply press the button again.
3. Rate limits: per client IP and per email address, in memory (sliding window).

Backward compatible: requests that do not send the guard fields (older cached pages,
existing integrations) are still accepted and only face the rate limits.
"""

from __future__ import annotations

import os
import time
import threading
from collections import deque
from typing import Optional

from fastapi import HTTPException, Request

HONEYPOT_FIELD = "omc_hp"
ELAPSED_FIELD = "form_elapsed_ms"
GUARD_FIELDS = (HONEYPOT_FIELD, ELAPSED_FIELD)

MIN_FILL_MS = int(os.getenv("FORM_MIN_FILL_MS", "2500"))
WINDOW_SECONDS = int(os.getenv("FORM_RATE_WINDOW_SECONDS", "600"))

# Generous per-IP limits: many Indian mobile users share one carrier IP.
LIMITS = {
    "contact:ip": int(os.getenv("FORM_CONTACT_PER_IP", "12")),
    "contact:email": int(os.getenv("FORM_CONTACT_PER_EMAIL", "4")),
    "apply:ip": int(os.getenv("FORM_APPLY_PER_IP", "12")),
    "apply:email": int(os.getenv("FORM_APPLY_PER_EMAIL", "6")),
    "upload:ip": int(os.getenv("FORM_UPLOAD_PER_IP", "20")),
}

TOO_FAST_MESSAGE = "Please take a second to check your details, then press submit again."
RATE_LIMIT_MESSAGE = "We have received several requests from you in a short time. Please try again in a few minutes, or message us on WhatsApp."

_hits: dict[str, deque] = {}
_lock = threading.Lock()


def client_ip(request: Optional[Request]) -> str:
    if request is None:
        return "unknown"
    headers = request.headers
    for name in ("true-client-ip", "cf-connecting-ip"):
        value = headers.get(name)
        if value:
            return value.strip()
    forwarded = headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def _allow(key: str, limit: int, now: Optional[float] = None) -> bool:
    now = time.monotonic() if now is None else now
    with _lock:
        bucket = _hits.setdefault(key, deque())
        while bucket and now - bucket[0] > WINDOW_SECONDS:
            bucket.popleft()
        if len(bucket) >= limit:
            return False
        bucket.append(now)
        # Keep memory bounded on a long-running instance.
        if len(_hits) > 20000:
            for stale in [k for k, b in _hits.items() if not b or now - b[-1] > WINDOW_SECONDS]:
                _hits.pop(stale, None)
        return True


def enforce_rate_limit(form: str, request: Optional[Request], email: Optional[str] = None) -> None:
    checks = [(f"{form}:ip", client_ip(request))]
    if email:
        checks.append((f"{form}:email", str(email).strip().lower()))
    for kind, value in checks:
        limit = LIMITS.get(kind)
        if limit and not _allow(f"{kind}:{value}", limit):
            raise HTTPException(status_code=429, detail=RATE_LIMIT_MESSAGE)


def is_honeypot_tripped(data: dict) -> bool:
    return bool(str(data.get(HONEYPOT_FIELD) or "").strip())


def enforce_fill_time(data: dict) -> None:
    raw = data.get(ELAPSED_FIELD)
    if raw in (None, ""):
        return  # Older pages do not send it.
    try:
        elapsed = float(raw)
    except (TypeError, ValueError):
        return
    if 0 <= elapsed < MIN_FILL_MS:
        raise HTTPException(status_code=400, detail=TOO_FAST_MESSAGE)


def strip_guard_fields(data: dict) -> dict:
    for field in GUARD_FIELDS:
        data.pop(field, None)
    return data


def reset_for_tests() -> None:
    with _lock:
        _hits.clear()

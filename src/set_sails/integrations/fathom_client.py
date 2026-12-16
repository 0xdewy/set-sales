"""Fathom API client and Standard Webhooks verifier. Raw transcripts are never written to disk."""

from __future__ import annotations

import base64
import hashlib
import hmac
import time
from datetime import datetime
from typing import Protocol

import httpx

BASE_URL = "https://api.fathom.ai/external/v1"
TOLERANCE_SECONDS = 300


def verify_fathom_webhook(
    secret: str, webhook_id: str, webhook_timestamp: str, raw_body: bytes, signature_header: str,
    now: float | None = None,
) -> bool:
    if not secret or not webhook_id or not signature_header:
        return False
    try:
        key = base64.b64decode(secret.removeprefix("whsec_"))
        ts = int(webhook_timestamp)
    except (ValueError, TypeError):
        return False
    if not key:
        return False
    if abs((time.time() if now is None else now) - ts) > TOLERANCE_SECONDS:
        return False
    signed = f"{webhook_id}.{webhook_timestamp}.".encode() + raw_body
    expected = base64.b64encode(hmac.new(key, signed, hashlib.sha256).digest()).decode()
    for entry in signature_header.split():
        version, _, sig = entry.partition(",")
        if version == "v1" and hmac.compare_digest(expected, sig):
            return True
    return False


class FathomClient(Protocol):
    async def list_meetings(self, created_after: datetime, recorded_by: list[str]) -> list[dict]:
        """Meetings with transcripts, in the same shape as the webhook payload."""
        ...


class HttpFathomClient:
    def __init__(self, api_key: str, http: httpx.AsyncClient | None = None):
        self.http = http or httpx.AsyncClient(
            base_url=BASE_URL, headers={"X-Api-Key": api_key}, timeout=30
        )

    async def list_meetings(self, created_after: datetime, recorded_by: list[str]) -> list[dict]:
        params: dict = {"created_after": created_after.isoformat(), "include_transcript": "true",
                        "include_crm_matches": "true", "recorded_by[]": recorded_by}
        out: list[dict] = []
        while True:
            resp = await self.http.get("/meetings", params=params)
            resp.raise_for_status()
            page = resp.json()
            out += page.get("items", [])
            if not page.get("next_cursor"):
                return out
            params["cursor"] = page["next_cursor"]

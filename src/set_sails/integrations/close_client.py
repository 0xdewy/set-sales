"""Close CRM REST client. Close is the live source of truth for lead state."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import time
from datetime import datetime, timedelta
from typing import Any, Protocol

import httpx

BASE_URL = "https://api.close.com/api/v1"
# Close cannot filter meetings by start time across leads, so list recently created ones
# and filter on starts_at/ends_at client-side.
MEETING_LOOKBACK = timedelta(days=60)


def verify_close_webhook(
    secret: str, timestamp: str, raw_body: bytes, sig_hash: str,
    tolerance_seconds: int | None = None,
) -> bool:
    if not secret or not sig_hash:
        return False
    if tolerance_seconds is not None:
        try:
            ts_int = int(timestamp)
        except (TypeError, ValueError):
            return False
        if abs(time.time() - ts_int) > tolerance_seconds:
            return False
    try:
        key = bytes.fromhex(secret)
    except ValueError:
        return False
    if not key:
        return False
    expected = hmac.new(key, timestamp.encode("utf-8") + raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, sig_hash)


def parse_dt(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


class CloseClient(Protocol):
    async def get_lead(self, lead_id: str) -> dict: ...
    async def find_lead_by_email(self, email: str) -> str | None: ...
    async def update_lead_custom_fields(self, lead_id: str, fields: dict) -> dict: ...
    async def list_meetings(
        self, starts_after: datetime, ends_before: datetime | None = None, lead_id: str | None = None
    ) -> list[dict]: ...
    async def list_recent_activities(self, lead_id: str, limit: int = 15) -> list[dict]: ...
    async def create_note(self, lead_id: str, note: str) -> dict: ...
    async def send_email(
        self, lead_id: str, contact_id: str | None, to: list[str], subject: str, body_text: str,
        sender: str | None = None,
    ) -> dict: ...
    async def send_sms(
        self, lead_id: str, contact_id: str | None, local_phone: str | None, remote_phone: str,
        text: str,
    ) -> dict: ...
    async def create_custom_activity(
        self, lead_id: str, custom_activity_type_id: str, fields: dict
    ) -> dict: ...
    async def update_opportunity(
        self, opportunity_id: str, status_id: str | None = None, value_cents: int | None = None,
        note: str | None = None,
    ) -> dict: ...
    async def create_task(self, lead_id: str, assigned_to: str, text: str, due_date: str) -> dict: ...
    async def get_activity_report(self, org_id: str, date_start: str, date_end: str) -> dict: ...
    async def get_me(self) -> dict: ...
    async def list_users(self) -> list[dict]: ...
    async def list_opportunity_statuses(self) -> list[dict]: ...
    async def list_lead_custom_fields(self) -> list[dict]: ...
    async def create_lead_custom_field(self, name: str, field_type: str) -> dict: ...
    async def list_custom_activity_types(self) -> list[dict]: ...
    async def create_webhook(self, url: str, events: list[dict]) -> dict: ...


def _custom(fields: dict) -> dict:
    return {f"custom.{k}": v for k, v in fields.items()}


READ_ONLY_POST_PATHS = frozenset({"/data/search/", "/report/activity/"})


class HttpCloseClient:
    def __init__(self, api_key: str, http: httpx.AsyncClient | None = None, read_only: bool = True):
        self.read_only = read_only
        self.http = http or httpx.AsyncClient(
            base_url=BASE_URL, auth=(api_key, ""), timeout=30
        )

    async def _req(self, method: str, path: str, **kw: Any) -> dict:
        if self.read_only and not (
            method == "GET" or (method == "POST" and path in READ_ONLY_POST_PATHS)
        ):
            raise PermissionError(
                f"CloseClient is in read-only mode; blocked {method} {path}"
            )
        for attempt in range(4):
            resp = await self.http.request(method, path, **kw)
            if resp.status_code != 429 and resp.status_code < 500 or attempt == 3:
                resp.raise_for_status()
                return resp.json()
            raw_retry = resp.headers.get("Retry-After")
            try:
                delay = max(0.0, float(raw_retry)) if raw_retry is not None else float(2**attempt)
            except ValueError:
                delay = float(2**attempt)
            await asyncio.sleep(delay)
        raise AssertionError("unreachable")

    async def get_lead(self, lead_id: str) -> dict:
        return await self._req("GET", f"/lead/{lead_id}/")

    async def find_lead_by_email(self, email: str) -> str | None:
        # Lead search goes through Advanced Filtering: lead -> contact -> contact_email.
        email_q = {
            "type": "field_condition",
            "field": {"type": "regular_field", "object_type": "contact_email", "field_name": "email"},
            "condition": {"type": "text", "mode": "exact_value", "value": email},
        }
        query = {
            "type": "and",
            "queries": [
                {"type": "object_type", "object_type": "lead"},
                {
                    "type": "has_related", "this_object_type": "lead",
                    "related_object_type": "contact",
                    "related_query": {
                        "type": "has_related", "this_object_type": "contact",
                        "related_object_type": "contact_email", "related_query": email_q,
                    },
                },
            ],
        }
        body = {"query": query, "_fields": {"lead": ["id"]}, "_limit": 1}
        data = (await self._req("POST", "/data/search/", json=body)).get("data", [])
        return data[0]["id"] if data else None

    async def update_lead_custom_fields(self, lead_id: str, fields: dict) -> dict:
        return await self._req("PUT", f"/lead/{lead_id}/", json=_custom(fields))

    async def list_meetings(
        self, starts_after: datetime, ends_before: datetime | None = None, lead_id: str | None = None
    ) -> list[dict]:
        params: dict[str, Any] = {"_limit": 100, "_skip": 0}
        if lead_id:
            params |= {"lead_id": lead_id, "_order_by": "-activity_at",
                       "activity_at__gte": starts_after.isoformat()}
        else:
            params["date_created__gte"] = (starts_after - MEETING_LOOKBACK).isoformat()
        out: list[dict] = []
        while True:
            page = await self._req("GET", "/activity/meeting/", params=params)
            out += page.get("data", [])
            if not page.get("has_more"):
                break
            params["_skip"] += params["_limit"]
        return [
            m for m in out
            if m.get("starts_at") and parse_dt(m["starts_at"]) >= starts_after
            and (ends_before is None or (m.get("ends_at") and parse_dt(m["ends_at"]) <= ends_before))
        ]

    async def list_recent_activities(self, lead_id: str, limit: int = 15) -> list[dict]:
        page = await self._req("GET", "/activity/", params={"lead_id": lead_id, "_limit": limit})
        return page.get("data", [])

    async def create_note(self, lead_id: str, note: str) -> dict:
        return await self._req("POST", "/activity/note/", json={"lead_id": lead_id, "note": note})

    async def send_email(
        self, lead_id: str, contact_id: str | None, to: list[str], subject: str, body_text: str,
        sender: str | None = None,
    ) -> dict:
        body = {"lead_id": lead_id, "contact_id": contact_id, "to": to, "subject": subject,
                "body_text": body_text, "sender": sender, "status": "outbox"}
        return await self._req("POST", "/activity/email/", json=body)

    async def send_sms(
        self, lead_id: str, contact_id: str | None, local_phone: str | None, remote_phone: str,
        text: str,
    ) -> dict:
        body = {"lead_id": lead_id, "contact_id": contact_id, "local_phone": local_phone,
                "remote_phone": remote_phone, "text": text, "status": "outbox"}
        return await self._req("POST", "/activity/sms/", json=body)

    async def create_custom_activity(
        self, lead_id: str, custom_activity_type_id: str, fields: dict
    ) -> dict:
        body = {"lead_id": lead_id, "custom_activity_type_id": custom_activity_type_id,
                **_custom(fields)}
        return await self._req("POST", "/activity/custom/", json=body)

    async def update_opportunity(
        self, opportunity_id: str, status_id: str | None = None, value_cents: int | None = None,
        note: str | None = None,
    ) -> dict:
        body = {k: v for k, v in
                {"status_id": status_id, "value": value_cents, "note": note}.items()
                if v is not None}
        return await self._req("PUT", f"/opportunity/{opportunity_id}/", json=body)

    async def create_task(self, lead_id: str, assigned_to: str, text: str, due_date: str) -> dict:
        body = {"_type": "lead", "lead_id": lead_id, "assigned_to": assigned_to, "text": text,
                "date": due_date}
        return await self._req("POST", "/task/", json=body)

    async def get_activity_report(self, org_id: str, date_start: str, date_end: str) -> dict:
        # The documented endpoint takes the org from the API key; org_id is kept for the contract.
        body = {
            "type": "overview",
            "datetime_range": {"start": date_start, "end": date_end},
            "metrics": [
                "calls.outbound.all.count", "emails.sent.all.count", "sms.sent.all.count",
                "opportunities.created.all.count", "opportunities.won.all.count",
                "opportunities.value_won.one_time.sum_value",
            ],
        }
        return await self._req("POST", "/report/activity/", json=body)

    async def get_me(self) -> dict:
        return await self._req("GET", "/me/")

    async def _get_all(self, path: str, params: dict[str, Any] | None = None, limit: int = 100) -> list[dict]:
        """Paginate through a Close list endpoint until has_more is False."""
        q: dict[str, Any] = {"_limit": limit, "_skip": 0, **(params or {})}
        out: list[dict] = []
        while True:
            page = await self._req("GET", path, params=q)
            out.extend(page.get("data", []))
            if not page.get("has_more"):
                break
            q["_skip"] += q["_limit"]
        return out

    async def list_users(self) -> list[dict]:
        return await self._get_all("/user/")

    async def list_opportunity_statuses(self) -> list[dict]:
        return await self._get_all("/status/opportunity/")

    async def list_lead_custom_fields(self) -> list[dict]:
        return await self._get_all("/custom_field/lead/")

    async def create_lead_custom_field(self, name: str, field_type: str) -> dict:
        return await self._req("POST", "/custom_field/lead/", json={"name": name, "type": field_type})

    async def list_custom_activity_types(self) -> list[dict]:
        return await self._get_all("/custom_activity/")

    async def list_opportunities(
        self, status_id: str | None = None, limit: int = 50, order_by: str = "-date_updated",
    ) -> list[dict]:
        params: dict[str, Any] = {"_limit": limit, "_order_by": order_by}
        if status_id:
            params["status_id"] = status_id
        return (await self._req("GET", "/opportunity/", params=params)).get("data", [])

    async def search_leads_with_custom_activity(
        self, custom_activity_type_id: str, limit: int = 25, since_iso: str | None = None,
    ) -> list[dict]:
        """Read-only /data/search/ for leads that have a given custom activity type."""
        rel_queries: list[dict[str, Any]] = [{
            "type": "field_condition",
            "field": {"type": "regular_field", "object_type": "activity.custom_activity",
                      "field_name": "custom_activity_type_id"},
            "condition": {"type": "term", "values": [custom_activity_type_id]},
        }]
        if since_iso:
            rel_queries.append({
                "type": "field_condition",
                "field": {"type": "regular_field", "object_type": "activity.custom_activity",
                          "field_name": "date_created"},
                "condition": {"type": "moment_range",
                              "on_or_after": {"type": "fixed_utc", "value": since_iso}},
            })
        body = {
            "query": {
                "type": "and",
                "queries": [
                    {"type": "object_type", "object_type": "lead"},
                    {
                        "type": "has_related", "this_object_type": "lead",
                        "related_object_type": "activity.custom_activity",
                        "related_query": {"type": "and", "queries": rel_queries},
                    },
                ],
            },
            "_fields": {"lead": ["id", "display_name"]},
            "_limit": limit,
            "sort": [{"direction": "desc", "field": {
                "type": "regular_field", "object_type": "lead", "field_name": "date_updated"}}],
        }
        return (await self._req("POST", "/data/search/", json=body)).get("data", [])

    async def list_custom_activities(
        self, lead_id: str, custom_activity_type_id: str, limit: int = 10,
        since_iso: str | None = None,
    ) -> list[dict]:
        """Close requires lead_id whenever custom_activity_type_id is filtered."""
        params: dict[str, Any] = {
            "lead_id": lead_id, "custom_activity_type_id": custom_activity_type_id, "_limit": limit,
        }
        if since_iso:
            params["date_created__gte"] = since_iso
        return (await self._req("GET", "/activity/custom/", params=params)).get("data", [])

    async def list_emails(
        self, *, user_id: str | None = None, lead_id: str | None = None,
        since_iso: str | None = None, limit: int = 50,
    ) -> list[dict]:
        params: dict[str, Any] = {"_limit": limit}
        if user_id:
            params["user_id"] = user_id
        if lead_id:
            params["lead_id"] = lead_id
        if since_iso:
            params["date_created__gte"] = since_iso
        return (await self._req("GET", "/activity/email/", params=params)).get("data", [])

    async def list_sms(
        self, *, user_id: str | None = None, lead_id: str | None = None,
        since_iso: str | None = None, limit: int = 50,
    ) -> list[dict]:
        params: dict[str, Any] = {"_limit": limit}
        if user_id:
            params["user_id"] = user_id
        if lead_id:
            params["lead_id"] = lead_id
        if since_iso:
            params["date_created__gte"] = since_iso
        return (await self._req("GET", "/activity/sms/", params=params)).get("data", [])

    async def create_webhook(self, url: str, events: list[dict]) -> dict:
        return await self._req("POST", "/webhook/", json={"url": url, "events": events})

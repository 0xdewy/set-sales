"""No-show recovery buckets (10-day -> 1-month -> 3-month) and cadence auto-cancel."""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import select

from set_sails.agents import rep_agent
from set_sails.db.models import CallCard, ScheduledJob, utcnow
from set_sails.deps import Deps
from set_sails.integrations.close_client import parse_dt
from set_sails.scheduler import cancel_jobs, schedule_job
from set_sails.schemas.webhooks import CloseEvent
from set_sails.workflows.post_call import CANCELED

NEXT = {"ten_day": ("one_month", "1_month"), "one_month": ("three_month", "3_month")}


async def cancel_cadence(deps: Deps, lead_id: str) -> int:
    return await cancel_jobs(deps, f"touch:{lead_id}:", f"escalate:{lead_id}:")


async def handle_no_show(deps: Deps, lead_id: str, rep_slug: str,
                         now: datetime | None = None) -> str:
    now = now or utcnow()
    wf = deps.ws.workflows
    await deps.close.create_custom_activity(lead_id, wf.close_custom_activity_types["no_show"], {})
    lead = await deps.close.get_lead(lead_id)
    count = int(lead.get(f"custom.{wf.close_custom_fields.no_show_count}") or 0) + 1
    await cancel_cadence(deps, lead_id)
    key = "ten_day" if count == 1 else "one_month" if count == 2 else "three_month"
    await enter_bucket(deps, lead_id, rep_slug, key, now, no_show_count=count)
    return key


async def enter_bucket(deps: Deps, lead_id: str, rep_slug: str, key: str, now: datetime,
                       no_show_count: int | None = None) -> None:
    wf = deps.ws.workflows
    b = getattr(wf.no_show.buckets, key)
    cf = wf.close_custom_fields
    fields = {cf.follow_up_bucket: b.code,
              cf.follow_up_date: (now + timedelta(days=b.duration_days)).date().isoformat()}
    if no_show_count is not None:
        fields[cf.no_show_count] = no_show_count
    # Only lead custom fields change; the Opportunity's real sales stage is left alone.
    await deps.close.update_lead_custom_fields(lead_id, fields)
    payload = {"lead_id": lead_id, "rep_slug": rep_slug, "bucket": b.code}
    for idx, days in enumerate(b.touch_offsets_days):
        await schedule_job(deps, f"touch:{lead_id}:{b.code}:{idx}", "followup_touch",
                           now + timedelta(days=days), payload, revive=True)
    if key in NEXT:
        next_key, label = NEXT[key]
        await schedule_job(deps, f"escalate:{lead_id}:{label}", "bucket_escalate",
                           now + timedelta(days=b.duration_days),
                           {**payload, "to": next_key}, revive=True)


async def run_bucket_escalate(deps: Deps, job: ScheduledJob, now: datetime | None = None) -> None:
    now = now or utcnow()
    p = job.payload_json
    future_meetings = [
        m for m in await deps.close.list_meetings(starts_after=now, lead_id=p["lead_id"])
        if m.get("status") not in {"canceled", "cancelled", "declined"}
    ]
    if future_meetings:
        return  # a call is booked: stop escalating
    await cancel_cadence(deps, p["lead_id"])
    await enter_bucket(deps, p["lead_id"], p["rep_slug"], p["to"], now)


async def run_followup_touch(deps: Deps, job: ScheduledJob) -> None:
    p = job.payload_json
    warmup = p["bucket"] == deps.ws.workflows.no_show.buckets.booked_warmup.code
    await rep_agent.draft_and_enqueue(
        deps, lead_id=p["lead_id"], rep_slug=p["rep_slug"], channel="email",
        purpose="warmup" if warmup else "followup_touch", bucket=p["bucket"],
        next_call_booked=warmup, trigger_id=f"{job.dedupe_key}@{int(job.run_at.timestamp())}")


async def _rep_for(deps: Deps, close_user_id: str | None, lead_id: str) -> str | None:
    if close_user_id and (rep := deps.ws.roster.rep_by(close_user_id=close_user_id)):
        return rep.slug
    async with deps.sessions() as s:
        return await s.scalar(select(CallCard.rep_slug).where(CallCard.lead_id == lead_id)
                              .order_by(CallCard.created_at.desc()).limit(1))


async def handle_close_event(deps: Deps, ev: CloseEvent, now: datetime | None = None) -> None:
    now = now or utcnow()
    d = ev.data
    lead_id = ev.lead_id or d.get("lead_id")
    if not lead_id:
        return
    if ev.name == "activity.meeting.created":
        if d.get("status") not in CANCELED and d.get("starts_at") and parse_dt(d["starts_at"]) > now:
            await cancel_cadence(deps, lead_id)
    elif ev.name in ("activity.email.created", "activity.sms.created") and d.get("direction") in (
            "incoming", "inbound"):  # Close SMS uses "inbound"
        await cancel_cadence(deps, lead_id)
        rep_slug = await _rep_for(deps, d.get("user_id") or ev.user_id, lead_id)
        if rep_slug:
            channel = "email" if ev.object_type == "activity.email" else "sms"
            await rep_agent.draft_and_enqueue(
                deps, lead_id=lead_id, rep_slug=rep_slug, channel=channel,
                purpose="inbound_reply", trigger_id=d.get("id") or ev.id,
                inbound_text=d.get("body_text") or d.get("text"))

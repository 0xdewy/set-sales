"""Post-call watcher, Fathom ingestion and the missed-call prompt."""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta

from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError

from set_sails.agents import rep_agent
from set_sails.compaction.pipeline import compact
from set_sails.db.models import CallCard, ScheduledJob, utcnow
from set_sails.deps import Deps
from set_sails.integrations import slack_app
from set_sails.integrations.close_client import parse_dt
from set_sails.scheduler import cancel_jobs, schedule_job
from set_sails.schemas.webhooks import FathomMeeting

log = logging.getLogger(__name__)
MAX_MEETING = timedelta(hours=3)
CARD_MATCH_WINDOW = timedelta(minutes=90)
CANCELED = {"canceled", "declined-by-org", "declined-by-lead"}
LEAD_ID = re.compile(r"lead_[A-Za-z0-9]+")


async def poll_meetings(deps: Deps, now: datetime | None = None) -> int:
    """Arm a post_call_check for every external meeting ending in [now-2h, now+1h]."""
    now = now or utcnow()
    grace = timedelta(minutes=deps.ws.workflows.post_call.fathom_grace_minutes)
    meetings = await deps.close.list_meetings(
        starts_after=now - timedelta(hours=2) - MAX_MEETING, ends_before=now + timedelta(hours=1))
    armed = 0
    for m in meetings:
        ends = parse_dt(m["ends_at"])
        rep = deps.ws.roster.rep_by(close_user_id=m.get("user_id"))
        external = [a.get("email") for a in m.get("attendees", []) if not a.get("user_id")]
        if m.get("status") in CANCELED:
            await cancel_jobs(deps, f"post_call:{m['id']}")
            continue
        if ends < now - timedelta(hours=2) or not m.get("lead_id") or not external or rep is None:
            continue
        await schedule_job(deps, f"post_call:{m['id']}", "post_call_check", ends + grace, {
            "meeting_id": m["id"], "lead_id": m["lead_id"], "rep_slug": rep.slug,
            "ends_at": m["ends_at"], "title": m.get("title"), "attendee_emails": external})
        armed += 1
    return armed


async def _has_card(deps: Deps, meeting_id: str, lead_id: str, ends: datetime) -> bool:
    async with deps.sessions() as s:
        return await s.scalar(select(CallCard.id).where(or_(
            CallCard.meeting_id == meeting_id,
            (CallCard.lead_id == lead_id)
            & CallCard.created_at.between(ends - CARD_MATCH_WINDOW, ends + CARD_MATCH_WINDOW),
        )).limit(1)) is not None


async def run_post_call_check(deps: Deps, job: ScheduledJob) -> None:
    p = job.payload_json
    if p.get("cancelled_by_fathom"):
        return
    ends = parse_dt(p["ends_at"])
    if await _has_card(deps, p["meeting_id"], p["lead_id"], ends):
        return
    rep = deps.ws.roster.rep(p["rep_slug"])
    window_start = ends - MAX_MEETING
    acts = await deps.close.list_recent_activities(p["lead_id"])
    if any("fathom.video" in str(a) and a.get("date_created")
           and parse_dt(a["date_created"]) >= window_start for a in acts):
        # Native Fathom->Close sync beat our webhook: pull this call's recording ourselves.
        for raw in await deps.fathom.list_meetings(window_start, [rep.email]):
            m = FathomMeeting.model_validate(raw)
            invitee_emails = {i.email.lower() for i in m.calendar_invitees if i.email}
            attendee_emails = {str(e).lower() for e in p.get("attendee_emails") or [] if e}
            if (m.recording_start_time and parse_dt(m.recording_start_time) >= window_start
                    and invitee_emails & attendee_emails
                    and await handle_fathom_recording(deps, m)):
                return
        # No recording for this call after all: fall through and prompt the rep.
    if await _has_card(deps, p["meeting_id"], p["lead_id"], ends):
        return
    if not (deps.slack_ready and rep.slack_user_id):
        return
    resp = await deps.slack.chat_postMessage(
        channel=rep.slack_user_id, text="Missed call? No Fathom recording yet.",
        blocks=slack_app.call_outcome_blocks(
            {"id": p["meeting_id"], "title": p.get("title")}, p["lead_id"], rep.slug))
    job.payload_json = {**p, "slack_channel": resp["channel"], "slack_ts": resp["ts"],
                        "prompt_sent_at": utcnow().isoformat()}


async def _find_lead(deps: Deps, m: FathomMeeting) -> str | None:
    for c in (m.crm_matches or {}).get("contacts") or []:
        if found := LEAD_ID.search(c.get("record_url") or ""):
            return found.group()
    for inv in m.calendar_invitees:
        if inv.is_external and inv.email and (lead := await deps.close.find_lead_by_email(inv.email)):
            return lead
    return None


async def _set_prompt(deps: Deps, meeting_id: str, text: str, **flags) -> bool:
    """Replace an open missed-call prompt with `text` and record `flags` on the job."""
    slack_target: tuple[str, str] | None = None
    async with deps.sessions() as s:
        job = await s.scalar(select(ScheduledJob).where(
            ScheduledJob.dedupe_key == f"post_call:{meeting_id}"))
        if job is None or job.status == "running":
            return False
        p = job.payload_json
        open_prompt = p.get("slack_ts") and not (
            p.get("answered") or p.get("expired") or p.get("cancelled_by_fathom"))
        if open_prompt and p.get("slack_channel"):
            slack_target = (p["slack_channel"], p["slack_ts"])
        job.payload_json = {**p, **flags}
        job.status = "completed"
        await s.commit()
    if slack_target and deps.slack_ready:
        try:
            await deps.slack.chat_update(channel=slack_target[0], ts=slack_target[1], text=text,
                                         blocks=slack_app.call_outcome_done_blocks(text))
        except Exception:
            log.exception("slack chat_update failed for meeting %s", meeting_id)
    return bool(slack_target)


async def handle_fathom_recording(
    deps: Deps, m: FathomMeeting, now: datetime | None = None
) -> CallCard | None:
    now = now or utcnow()
    rid = str(m.recording_id)
    async with deps.sessions() as s:
        if existing := await s.scalar(select(CallCard).where(CallCard.fathom_recording_id == rid)):
            return existing
    rep = deps.ws.roster.rep_by(email=m.recorded_by.email)
    lead_id = await _find_lead(deps, m) if rep else None
    if rep is None or lead_id is None:
        log.warning("fathom recording %s: no rep or lead match, skipped", rid)
        return None

    card = await compact(deps, m)
    started = parse_dt(m.recording_start_time) if m.recording_start_time else now
    meetings = await deps.close.list_meetings(starts_after=started - timedelta(hours=2),
                                              lead_id=lead_id)
    past = [x for x in meetings if parse_dt(x["starts_at"]) <= now]
    match = min(past, key=lambda x: abs(parse_dt(x["starts_at"]) - started), default=None)
    future = sorted((x for x in meetings if parse_dt(x["starts_at"]) > now and x.get("status") not in CANCELED),
                    key=lambda x: x["starts_at"])

    row = CallCard(lead_id=lead_id, meeting_id=match["id"] if match else None,
                   fathom_recording_id=rid, rep_slug=rep.slug, call_type=card.call_type,
                   outcome=card.outcome, fathom_url=m.share_url or m.url,
                   card_json=card.model_dump())
    async with deps.sessions() as s:
        s.add(row)
        try:
            await s.commit()
        except IntegrityError:  # concurrent replay of the same recording
            await s.rollback()
            return await s.scalar(select(CallCard).where(CallCard.fathom_recording_id == rid))

    await deps.close.create_note(lead_id, (
        f"Call summary: {card.summary_2_sentences}\nPackage: {card.package_discussed}\n"
        f"Pricing: {card.pricing_finances}\nRecording: {row.fathom_url}"))
    if match:
        await _set_prompt(deps, match["id"], "🎥 Fathom recording arrived — prompt cancelled",
                          cancelled_by_fathom=True)

    await rep_agent.draft_post_call_followup(deps, lead_id, rep.slug, row, bool(future))
    if future:
        await schedule_warmup(deps, lead_id, rep.slug, future[0], now)
    return row


async def schedule_warmup(deps: Deps, lead_id: str, rep_slug: str, meeting: dict,
                          now: datetime) -> None:
    b = deps.ws.workflows.no_show.buckets.booked_warmup
    starts = parse_dt(meeting["starts_at"])
    for idx, hours in enumerate(b.touch_offsets_hours_before_call):
        run_at = starts - timedelta(hours=hours)
        if run_at > now:
            await schedule_job(deps, f"touch:{lead_id}:{b.code}:{idx}", "followup_touch", run_at,
                               {"lead_id": lead_id, "rep_slug": rep_slug, "bucket": b.code,
                                "meeting_id": meeting["id"]}, revive=True)


async def handle_call_outcome(deps: Deps, outcome: str, value: dict, actor: str) -> None:
    """Rep-confirmed outcome from the missed-call prompt. Applies to Close immediately."""
    from set_sails.workflows import no_show

    lead_id, types = value["lead_id"], deps.ws.workflows.close_custom_activity_types
    if outcome == "no_show":
        await no_show.handle_no_show(deps, lead_id, value["rep_slug"])
    elif outcome == "cancelled":
        await deps.close.create_custom_activity(lead_id, types["cancellation"], {})
    elif outcome == "happened":
        await deps.close.create_custom_activity(lead_id, types["strategy_call"], {})
    else:
        await deps.close.create_note(lead_id, "Closer marked this call as rescheduled.")
    label = slack_app.OUTCOMES[outcome]
    await _set_prompt(deps, value["meeting_id"], f"✔️ Marked *{label}* by <@{actor}>",
                      answered=outcome)


async def expire_prompts(deps: Deps, now: datetime | None = None) -> None:
    now = now or utcnow()
    expiry = timedelta(hours=deps.ws.workflows.post_call.prompt_expiry_hours)
    async with deps.sessions() as s:
        jobs = (await s.scalars(select(ScheduledJob).where(
            ScheduledJob.job_type == "post_call_check", ScheduledJob.status == "completed",
            ScheduledJob.run_at >= now - expiry - timedelta(days=1)))).all()
    for job in jobs:
        p = job.payload_json
        if (p.get("prompt_sent_at") and not (p.get("answered") or p.get("expired")
                                             or p.get("cancelled_by_fathom"))
                and parse_dt(p["prompt_sent_at"]) < now - expiry):
            await _set_prompt(deps, p["meeting_id"], "⌛ Prompt expired", expired=True)

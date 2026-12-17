"""Rep EOD (auto-derived from Close + SQLite) and the PM agent's CEO brief."""

from __future__ import annotations

from collections import Counter
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from set_sails.agents import pm_agent
from set_sails.approvals.queue import OUTBOUND
from set_sails.db.models import (
    ApprovalItem,
    CallCard,
    EodReport,
    FeedbackEvent,
    ScheduledJob,
    utcnow,
)
from set_sails.deps import Deps
from set_sails.integrations import slack_app
from set_sails.schemas.reports import CeoBriefInputs, RepEodMetrics
from set_sails.workflows.post_call import CANCELED

STALE_APPROVAL = timedelta(hours=4)


async def _upsert_report(deps: Deps, report_date: str, rep_slug: str | None, report_type: str,
                         **values) -> EodReport:
    async with deps.sessions() as s:
        stmt = select(EodReport).where(
            EodReport.report_date == report_date, EodReport.report_type == report_type,
            EodReport.rep_slug.is_(None) if rep_slug is None else EodReport.rep_slug == rep_slug)
        row = await s.scalar(stmt)
        if row is None:
            row = EodReport(report_date=report_date, rep_slug=rep_slug, report_type=report_type)
            s.add(row)
        for k, v in values.items():
            setattr(row, k, v)
        try:
            await s.commit()
        except IntegrityError:
            await s.rollback()
            row = await s.scalar(stmt)
            if row is None:
                raise
            for k, v in values.items():
                setattr(row, k, v)
            await s.commit()
        return row


async def rep_eod_metrics(
    deps: Deps, rep_slug: str, report_date: str,
    meetings_cache: list[dict] | None = None,
) -> RepEodMetrics:
    rep = deps.ws.roster.rep(rep_slug)
    start = datetime.combine(date.fromisoformat(report_date), time(), ZoneInfo(rep.timezone))
    end = start + timedelta(days=1)
    if meetings_cache is not None:
        from set_sails.integrations.close_client import parse_dt

        meetings = [
            m for m in meetings_cache
            if m.get("user_id") == rep.close_user_id
            and m.get("starts_at")
            and start <= parse_dt(m["starts_at"]) < end
        ]
    else:
        meetings = (
            [m for m in await deps.close.list_meetings(starts_after=start, ends_before=end)
             if m.get("user_id") == rep.close_user_id]
            if deps.close_ready else []
        )
    async with deps.sessions() as s:
        cards = await s.scalar(select(func.count()).select_from(CallCard).where(
            CallCard.rep_slug == rep_slug, CallCard.created_at.between(start, end)))
        sent = await s.scalar(select(func.count()).select_from(ApprovalItem).where(
            ApprovalItem.rep_slug == rep_slug, ApprovalItem.action_type.in_(OUTBOUND),
            ApprovalItem.status == "approved", ApprovalItem.decided_at.between(start, end)))
        pending = await s.scalar(select(func.count()).select_from(ApprovalItem).where(
            ApprovalItem.rep_slug == rep_slug, ApprovalItem.status == "pending"))
    return RepEodMetrics(
        meetings_scheduled=len(meetings),
        meetings_completed=sum(m.get("status") == "completed" for m in meetings),
        meetings_canceled=sum(m.get("status") in CANCELED for m in meetings),
        call_cards=cards, sends_approved=sent, approvals_pending=pending)


async def run_rep_eod(deps: Deps, job: ScheduledJob) -> EodReport:
    p = job.payload_json
    rep = deps.ws.roster.rep(p["rep_slug"])
    metrics = (await rep_eod_metrics(deps, rep.slug, p["report_date"])).model_dump()
    row = await _upsert_report(deps, p["report_date"], rep.slug, "rep_eod", metrics_json=metrics)
    if deps.slack_ready and rep.slack_user_id:
        resp = await deps.slack.chat_postMessage(
            channel=rep.slack_user_id, text=f"EOD {p['report_date']}",
            blocks=slack_app.eod_blocks(rep.name, p["report_date"], metrics, row.id))
        return await _upsert_report(deps, p["report_date"], rep.slug, "rep_eod", status="sent",
                                    slack_ts=resp["ts"])
    return row


async def add_eod_note(deps: Deps, report_id: str, note: str) -> None:
    async with deps.sessions() as s:
        row = await s.get(EodReport, report_id)
        if row is None:
            return
        row.notes_text = note
        await s.commit()


async def ceo_brief_inputs(
    deps: Deps, report_date: str, now: datetime,
    date_start: str | None = None, date_end: str | None = None,
) -> CeoBriefInputs:
    day = datetime.combine(date.fromisoformat(report_date), time(), ZoneInfo("UTC"))
    start_iso = date_start or day.isoformat()
    end_iso = date_end or (day + timedelta(days=1)).isoformat()
    async with deps.sessions() as s:
        eods = (await s.scalars(select(EodReport).where(
            EodReport.report_date == report_date, EodReport.report_type == "rep_eod"))).all()
        stale = (await s.scalars(select(ApprovalItem).where(
            ApprovalItem.status == "pending", ApprovalItem.created_at < now - STALE_APPROVAL))).all()
        touches = (await s.scalars(select(ScheduledJob).where(
            ScheduledJob.job_type == "followup_touch", ScheduledJob.status == "pending"))).all()
        feedback = (await s.scalars(select(FeedbackEvent).where(
            FeedbackEvent.created_at >= now - timedelta(days=7)))).all()
    cold: dict[str, set] = {}
    for j in touches:
        cold.setdefault(j.payload_json["bucket"], set()).add(j.payload_json["lead_id"])
    report = (
        await deps.close.get_activity_report(deps.settings.close_org_id, start_iso, end_iso)
        if deps.close_ready else {"note": "Close CRM not connected yet"}
    )
    return CeoBriefInputs(
        report_date=report_date,
        rep_eods=[{"rep": e.rep_slug, "metrics": e.metrics_json, "note": e.notes_text}
                  for e in eods],
        close_activity_report=report,
        stale_approvals=[{"summary": a.summary, "rep": a.rep_slug,
                          "age_hours": round((now - a.created_at).total_seconds() / 3600, 1)}
                         for a in stale],
        cold_deals_by_bucket={k: len(v) for k, v in cold.items()},
        weekly_feedback_tags=dict(Counter(f.reason_tag for f in feedback)))


async def run_ceo_brief(deps: Deps, job: ScheduledJob) -> EodReport:
    report_date = job.payload_json["report_date"]
    inputs = await ceo_brief_inputs(deps, report_date, utcnow())
    brief = await pm_agent.ceo_brief(deps, inputs.model_dump())
    row = await _upsert_report(deps, report_date, None, "ceo_brief", status="generated",
                               metrics_json=inputs.model_dump(), notes_text=brief)
    if deps.slack_ready and deps.settings.slack_ceo_channel_id:
        resp = await deps.slack.chat_postMessage(
            channel=deps.settings.slack_ceo_channel_id,
            text=f"*CEO Daily Brief, {report_date}*\n\n{brief}")
        return await _upsert_report(deps, report_date, None, "ceo_brief", status="sent",
                                    slack_ts=resp["ts"])
    return row

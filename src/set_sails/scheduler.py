"""Async polling loop over the `scheduled_jobs` table."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from set_sails.db.models import ScheduledJob, utcnow
from set_sails.deps import Deps

log = logging.getLogger(__name__)
MAX_ATTEMPTS = 3
TICK_SECONDS = 15


async def schedule_job(
    deps: Deps, dedupe_key: str, job_type: str, run_at: datetime, payload: dict,
    revive: bool = False,
) -> ScheduledJob:
    """Upsert by dedupe_key. A pending job is moved to the new time. A finished job is left
    alone unless `revive` is set, which re-arms it (e.g. a lead re-entering a bucket)."""
    async with deps.sessions() as s:
        job = await s.scalar(select(ScheduledJob).where(ScheduledJob.dedupe_key == dedupe_key))
        if job is None:
            job = ScheduledJob(dedupe_key=dedupe_key, job_type=job_type, run_at=run_at,
                               payload_json=payload)
            s.add(job)
            try:
                await s.commit()
                return job
            except IntegrityError:
                await s.rollback()
                job = await s.scalar(select(ScheduledJob).where(ScheduledJob.dedupe_key == dedupe_key))
                if job is None:
                    raise
        if job.status == "pending" or (revive and job.status != "running"):
            job.run_at, job.payload_json, job.status, job.attempts = run_at, payload, "pending", 0
        await s.commit()
        return job


async def recover_stale_jobs(deps: Deps) -> int:
    """Re-queue jobs left in `running` if the process crashed or restarted mid-run."""
    async with deps.sessions() as s:
        res = await s.execute(
            update(ScheduledJob).where(ScheduledJob.status == "running").values(status="pending")
        )
        await s.commit()
        return res.rowcount


async def cancel_jobs(deps: Deps, *prefixes: str) -> int:
    async with deps.sessions() as s:
        n = 0
        for prefix in prefixes:
            res = await s.execute(
                update(ScheduledJob)
                .where(ScheduledJob.dedupe_key.startswith(prefix), ScheduledJob.status == "pending")
                .values(status="cancelled")
            )
            n += res.rowcount
        await s.commit()
        return n


async def _dispatch(deps: Deps, job: ScheduledJob) -> None:
    from set_sails.workflows import no_show, post_call, reporting, voice_learning

    handlers = {
        "post_call_check": post_call.run_post_call_check,
        "followup_touch": no_show.run_followup_touch,
        "bucket_escalate": no_show.run_bucket_escalate,
        "rep_eod": reporting.run_rep_eod,
        "ceo_brief": reporting.run_ceo_brief,
        "weekly_voice_diff": voice_learning.run_weekly_voice_diff,
    }
    await handlers[job.job_type](deps, job)


async def run_due_jobs(deps: Deps, now: datetime | None = None) -> int:
    now = now or utcnow()
    async with deps.sessions() as s:
        due = (await s.scalars(
            select(ScheduledJob).where(ScheduledJob.status == "pending", ScheduledJob.run_at <= now)
            .order_by(ScheduledJob.run_at)
        )).all()
    ran = 0
    for job in due:
        async with deps.sessions() as s:  # atomic claim
            res = await s.execute(update(ScheduledJob).where(
                ScheduledJob.id == job.id, ScheduledJob.status == "pending").values(status="running"))
            await s.commit()
        if res.rowcount == 0:
            continue
        try:
            await _dispatch(deps, job)
            status, err, run_at = "completed", None, job.run_at
        except Exception as e:  # noqa: BLE001 - recorded on the job, retried with backoff
            log.exception("job %s failed", job.dedupe_key)
            job.attempts += 1
            err = f"{type(e).__name__}: {e}"
            status = "failed" if job.attempts >= MAX_ATTEMPTS else "pending"
            run_at = now + timedelta(minutes=2 ** job.attempts)
        async with deps.sessions() as s:
            await s.execute(update(ScheduledJob).where(ScheduledJob.id == job.id).values(
                status=status, last_error=err, attempts=job.attempts, run_at=run_at,
                payload_json=job.payload_json))
            await s.commit()
        ran += 1
    return ran


async def ensure_recurring_jobs(deps: Deps, now: datetime | None = None) -> None:
    """Arm the next rep EOD, CEO brief and weekly voice-diff runs."""
    now = now or utcnow()
    for rep in deps.ws.roster.reps:
        if not rep.active:
            continue
        local = now.astimezone(ZoneInfo(rep.timezone))
        run = local.replace(hour=rep.eod_hour_local, minute=0, second=0, microsecond=0)
        if run <= local:
            run += timedelta(days=1)
        day = run.date().isoformat()
        await schedule_job(deps, f"rep_eod:{rep.slug}:{day}", "rep_eod", run,
                           {"rep_slug": rep.slug, "report_date": day})
    hour = deps.ws.workflows.reporting.ceo_brief_hour_utc
    run = now.replace(hour=hour, minute=0, second=0, microsecond=0)
    if run <= now:
        run += timedelta(days=1)
    day = run.date().isoformat()
    await schedule_job(deps, f"ceo_brief:{day}", "ceo_brief", run, {"report_date": day})
    days_until_monday = (7 - now.weekday()) % 7
    monday = (now + timedelta(days=days_until_monday)).replace(
        hour=hour, minute=0, second=0, microsecond=0)
    if monday <= now:
        monday += timedelta(days=7)
    await schedule_job(deps, f"weekly_voice_diff:{monday.date()}", "weekly_voice_diff", monday, {})


async def run_forever(deps: Deps) -> None:
    from set_sails.approvals.queue import release_snoozed
    from set_sails.workflows.post_call import expire_prompts, poll_meetings

    await recover_stale_jobs(deps)
    last_poll = 0.0
    loop = asyncio.get_running_loop()
    while True:
        try:
            interval = deps.ws.workflows.post_call.meeting_poll_interval_seconds
            if deps.settings.close_api_key and loop.time() - last_poll >= interval:
                await poll_meetings(deps)
                last_poll = loop.time()
            await expire_prompts(deps)
            await release_snoozed(deps)
            if deps.settings.close_api_key or deps.slack_ready:
                await ensure_recurring_jobs(deps)
            await run_due_jobs(deps)
        except Exception:  # noqa: BLE001 - keep the loop alive; each failure is logged
            log.exception("scheduler tick failed")
        await asyncio.sleep(TICK_SECONDS)

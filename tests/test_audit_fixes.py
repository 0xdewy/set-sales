"""Regression tests for workflow timing, crash recovery, webhook retries, and safety guards."""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import select

from set_sails.approvals import queue
from set_sails.db.models import ScheduledJob, utcnow
from set_sails.main import create_app
from set_sails.mcp_server.server import build_mcp
from set_sails.scheduler import ensure_recurring_jobs, recover_stale_jobs, run_due_jobs
from set_sails.workflows import revenue
from set_sails.workflows.post_call import poll_meetings
from tests.conftest import MANAGER_SLACK, fathom_payload, meeting
from tests.test_phase1_foundation import _fathom_sig


async def test_recover_stale_running_jobs_on_startup(deps):
    async with deps.sessions() as s:
        s.add(ScheduledJob(dedupe_key="stuck:1", job_type="post_call_check",
                           run_at=utcnow() - timedelta(minutes=1), status="running",
                           payload_json={}))
        await s.commit()
    assert await recover_stale_jobs(deps) == 1
    async with deps.sessions() as s:
        job = await s.scalar(select(ScheduledJob).where(ScheduledJob.dedupe_key == "stuck:1"))
    assert job.status == "pending"


async def test_monday_before_hour_arms_same_day_weekly_voice_diff(deps):
    monday_morning = datetime(2026, 12, 14, 10, 0, tzinfo=UTC)  # Monday before 23:00 UTC
    await ensure_recurring_jobs(deps, monday_morning)
    async with deps.sessions() as s:
        job = await s.scalar(select(ScheduledJob).where(
            ScheduledJob.job_type == "weekly_voice_diff"))
    assert job is not None
    assert job.dedupe_key == "weekly_voice_diff:2026-12-14"
    assert job.run_at == datetime(2026, 12, 14, 23, 0, tzinfo=UTC)


async def test_canceled_meeting_cancels_armed_post_call_prompt(deps):
    now = utcnow()
    m = meeting(starts=now - timedelta(minutes=50))
    deps.close.meetings.append(m)
    assert await poll_meetings(deps, now) == 1
    m["status"] = "canceled"
    assert await poll_meetings(deps, now) == 0
    assert await run_due_jobs(deps, now + timedelta(minutes=30)) == 0
    assert not deps.slack.posted


async def test_failed_webhook_releases_delivery_for_retry(deps):
    deps.close.meetings.append(meeting())
    orig_complete = deps.llm.complete_json
    attempts = {"n": 0}

    async def flaky_complete(*args, **kw):
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise RuntimeError("transient llm error")
        return await orig_complete(*args, **kw)

    deps.llm.complete_json = flaky_complete
    app = create_app(deps, run_scheduler=False)
    body = json.dumps(fathom_payload()).encode()
    secret = deps.settings.fathom_webhook_secret
    ts = str(int(time.time()))
    headers = {"webhook-id": "msg_retry", "webhook-timestamp": ts,
               "webhook-signature": _fathom_sig(secret, "msg_retry", ts, body)}

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
            first = await client.post("/webhooks/fathom", content=body, headers=headers)
            assert first.status_code == 500
            retry = await client.post("/webhooks/fathom", content=body, headers=headers)
            assert retry.status_code == 200 and retry.json()["call_card_id"]


async def test_mcp_pipeline_brief_calls_close_report_once(deps):
    mcp = build_mcp(deps)
    await mcp.call_tool("get_pipeline_brief", {})
    assert len(deps.close.called("get_activity_report")) == 1


async def test_deposit_approval_succeeds_without_slack_and_rejects_non_positive(deps):
    with pytest.raises(ValueError, match="positive"):
        await revenue.record_deal_event(deps, lead_id="lead_1", rep_slug="alex_rivera",
                                        event_type="deposit", amount_cents=0)
    deps.settings.slack_bot_token = ""
    dep = await revenue.record_deal_event(deps, lead_id="lead_1", rep_slug="alex_rivera",
                                          event_type="deposit", amount_cents=100000)
    done = await queue.approve_item(deps, dep.id, MANAGER_SLACK)
    assert done.status == "approved" and not deps.slack.scheduled

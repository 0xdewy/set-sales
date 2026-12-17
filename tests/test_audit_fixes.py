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


def test_audit_null_speaker_email_case_deepseek_and_slack_clip(deps):
    from set_sails.compaction.pipeline import transcript_text
    from set_sails.db.models import ApprovalItem
    from set_sails.integrations.llm_client import DEEPSEEK_DEFAULT_MODEL
    from set_sails.integrations.slack_app import _preview, edit_modal
    from set_sails.schemas.webhooks import FathomMeeting

    assert DEEPSEEK_DEFAULT_MODEL == "deepseek-chat"

    rep = deps.ws.roster.reps[0]
    assert deps.ws.roster.rep_by(email=rep.email.upper()) is rep

    m = FathomMeeting.model_validate({
        "recording_id": 999,
        "title": "Test",
        "url": "https://fathom.video/calls/999",
        "recorded_by": {"email": rep.email.upper()},
        "transcript": [{"timestamp": "00:01", "speaker": None, "text": "Hello"}],
    })
    assert "?: Hello" in transcript_text(m)

    long_item = ApprovalItem(
        id="appr_1", idempotency_key="k", lead_id="lead_1", rep_slug=rep.slug,
        action_type="send_email", approver_role="rep", summary="Long",
        payload_json={"to": ["a@b.com"], "subject": "Hi", "body": "x" * 4500},
    )
    assert len(_preview(long_item)) <= 2950
    modal = edit_modal(long_item)
    assert len(modal["blocks"][-1]["element"]["initial_value"]) <= 3000


async def test_audit_mcp_auth_close_replay_stale_approvals_and_clawback_bounds(deps):
    import hashlib
    import hmac
    import time
    from httpx import ASGITransport, AsyncClient
    from set_sails.approvals import queue
    from set_sails.db.models import ApprovalItem, CommissionPayout
    from set_sails.integrations.close_client import verify_close_webhook
    from set_sails.main import create_app
    from set_sails.workflows import revenue

    # 1. Close webhook timestamp freshness
    secret, old_ts, body = "ab" * 32, str(int(time.time()) - 400), b"{}"
    sig = hmac.new(bytes.fromhex(secret), old_ts.encode() + body, hashlib.sha256).hexdigest()
    assert not verify_close_webhook(secret, old_ts, body, sig, tolerance_seconds=300)

    # 2. Stale executing approval recovery
    async with deps.sessions() as s:
        s.add(ApprovalItem(
            id="appr_stuck", idempotency_key="stuck_1", lead_id="lead_1",
            rep_slug=deps.ws.roster.reps[0].slug, action_type="send_email",
            approver_role="rep", summary="Stuck", status="executing", payload_json={},
        ))
        await s.commit()
    recovered = await queue.recover_stale_approvals(deps)
    assert recovered == 1
    async with deps.sessions() as s:
        row = await s.get(ApprovalItem, "appr_stuck")
        assert row.status == "failed" and "Interrupted" in (row.error_message or "")

    # 3. Clawback bounds & no clawback-of-clawback
    async with deps.sessions() as s:
        s.add(ApprovalItem(
            id="appr_p1", idempotency_key="p1_key", lead_id="lead_1",
            rep_slug=deps.ws.roster.reps[0].slug, action_type="log_closed_won",
            approver_role="manager", summary="Closed won", status="approved", payload_json={},
        ))
        parent = CommissionPayout(
            id="pay_1", approval_item_id="appr_p1", lead_id="lead_1",
            rep_slug=deps.ws.roster.reps[0].slug, event_type="closed_won",
            deal_amount_cents=100000, rate_percent=10.0, payout_cents=10000,
            setter_payout_cents=0, payout_status="approved_for_payroll", rule_snapshot_json={},
        )
        s.add(parent)
        await s.commit()
    with pytest.raises(ValueError, match="exceed"):
        await revenue.record_deal_event(
            deps, rep_slug=None, event_type="clawback", amount_cents=200000, parent_payout_id="pay_1"
        )

    # 4. /mcp requires auth (503 when ADMIN_PASSWORD unset, 401 when set)
    app = create_app(deps, run_scheduler=False)
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            r_unset = await client.get("/mcp")
            assert r_unset.status_code == 503
            deps.settings.admin_password = "secret-password"
            r_unauth = await client.get("/mcp")
            assert r_unauth.status_code == 401

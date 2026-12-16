from datetime import timedelta

import pytest
from sqlalchemy import select

from set_sails.approvals import queue
from set_sails.db.models import CommissionPayout, ScheduledJob, SentResource, utcnow
from set_sails.scheduler import run_due_jobs
from set_sails.schemas.webhooks import CloseEvent
from set_sails.workflows import revenue
from set_sails.workflows.no_show import handle_close_event
from set_sails.workflows.post_call import handle_call_outcome
from set_sails.workflows.resource_matcher import pick_resources
from tests.conftest import CARD, MANAGER_SLACK, REP_SLACK

CLICK = {"meeting_id": "acti_meet1", "lead_id": "lead_1", "rep_slug": "alex_rivera"}


async def _jobs(deps, status="pending") -> dict[str, ScheduledJob]:
    async with deps.sessions() as s:
        rows = (await s.scalars(select(ScheduledJob).where(ScheduledJob.status == status))).all()
    return {j.dedupe_key: j for j in rows}


async def test_first_no_show_enters_ten_day_bucket(deps):
    await handle_call_outcome(deps, "no_show", CLICK, REP_SLACK)
    lead = deps.close.leads["lead_1"]
    assert lead["custom.cf_follow_up_bucket"] == "10_day_future_close"
    assert lead["custom.cf_no_show_count"] == 1
    assert lead["custom.cf_follow_up_date"] == (utcnow() + timedelta(days=10)).date().isoformat()
    assert deps.close.called("create_custom_activity")[0]["custom_activity_type_id"] == "actitype_noshow"
    assert not deps.close.called("update_opportunity")  # real sales stage preserved
    jobs = await _jobs(deps)
    assert sorted(jobs) == ["escalate:lead_1:1_month",
                            *(f"touch:lead_1:10_day_future_close:{i}" for i in range(3))]


async def test_second_no_show_moves_to_one_month_and_cancels_old_touches(deps):
    await handle_call_outcome(deps, "no_show", CLICK, REP_SLACK)
    await handle_call_outcome(deps, "no_show", CLICK, REP_SLACK)
    assert deps.close.leads["lead_1"]["custom.cf_follow_up_bucket"] == "1_month_close"
    pending, cancelled = await _jobs(deps), await _jobs(deps, "cancelled")
    assert sorted(pending) == ["escalate:lead_1:3_month",
                               *(f"touch:lead_1:1_month_close:{i}" for i in range(3))]
    assert "touch:lead_1:10_day_future_close:1" in cancelled


async def test_ten_day_escalation_fires_into_one_month(deps):
    await handle_call_outcome(deps, "no_show", CLICK, REP_SLACK)
    await run_due_jobs(deps, utcnow() + timedelta(days=10, minutes=1))
    assert deps.close.leads["lead_1"]["custom.cf_follow_up_bucket"] == "1_month_close"
    assert "touch:lead_1:1_month_close:1" in await _jobs(deps)
    # The day-0 touches drafted emails into the approval queue, never sent them.
    assert not deps.close.called("send_email")


@pytest.mark.parametrize("direction,cancels", [("incoming", True), ("outgoing", False)])
async def test_inbound_email_cancels_cadence(deps, direction, cancels):
    await handle_call_outcome(deps, "no_show", CLICK, REP_SLACK)
    ev = CloseEvent(id="ev_1", object_type="activity.email", action="created", lead_id="lead_1",
                    data={"id": "acti_in", "direction": direction, "user_id": "user_abc123",
                          "body_text": "Can we talk Friday?"})
    await handle_close_event(deps, ev)
    left = [k for k in await _jobs(deps) if k.startswith(("touch:lead_1", "escalate:lead_1"))]
    assert (left == []) is cancels
    if cancels:
        async with deps.sessions() as s:
            from set_sails.db.models import ApprovalItem
            item = await s.scalar(select(ApprovalItem).where(
                ApprovalItem.idempotency_key == "email:lead_1:acti_in"))
        assert item.status == "pending"


async def test_resource_matcher_never_repeats_sent_resource(deps):
    picks = await pick_resources(deps, "lead_1", [CARD], "10_day_future_close")
    first_id = picks[0].id
    assert first_id in {"dea_roi_50k_to_350k", "dea_test_triple_income", "dea_roi_chris_salary"}
    async with deps.sessions() as s:
        s.add(SentResource(lead_id="lead_1", resource_id=first_id))
        await s.commit()
    picks = await pick_resources(deps, "lead_1", [CARD], "10_day_future_close")
    assert first_id not in [r.id for r in picks] and len(picks) == 2


async def test_revenue_role_separation_and_append_only_ledger(deps):
    dep = await revenue.record_deal_event(deps, lead_id="lead_1", rep_slug="alex_rivera",
                                          event_type="deposit", amount_cents=150000,
                                          opportunity_id="oppo_1")
    assert dep.approver_role == "manager"
    assert deps.slack.posted[-1]["channel"] == "C_PM"
    with pytest.raises(queue.ForbiddenApproverError):
        await queue.approve_item(deps, dep.id, REP_SLACK)
    done = await queue.approve_item(deps, dep.id, MANAGER_SLACK)
    assert done.status == "approved", done.error_message
    assert deps.close.called("create_task")[0]["text"] == "Call prospect about onboarding"
    assert deps.slack.scheduled and deps.slack.scheduled[0]["channel"] == REP_SLACK

    won = await revenue.record_deal_event(deps, lead_id="lead_1", rep_slug="alex_rivera",
                                          event_type="closed_won", amount_cents=600000,
                                          opportunity_id="oppo_1", setter_slug="sam_setter")
    with pytest.raises(queue.ForbiddenApproverError):
        await queue.approve_item(deps, won.id, REP_SLACK)
    await queue.approve_item(deps, won.id, "jordan_pm")
    assert [c["status_id"] for c in deps.close.called("update_opportunity")] == [
        "stat_deposit", "stat_won"]

    async with deps.sessions() as s:
        won_row = await s.scalar(select(CommissionPayout).where(
            CommissionPayout.event_type == "closed_won"))
    assert (won_row.rate_percent, won_row.payout_cents, won_row.setter_payout_cents) == (12.0, 72000, 12000)
    assert won_row.rule_snapshot_json["version"] == "2026-01"

    # A manager logs the clawback; it is charged to the rep on the original payout.
    claw = await revenue.record_deal_event(deps, rep_slug=None, event_type="clawback",
                                           amount_cents=600000, parent_payout_id=won_row.id)
    assert claw.rep_slug == "alex_rivera" and claw.lead_id == "lead_1"
    with pytest.raises(queue.ForbiddenApproverError):
        await queue.approve_item(deps, claw.id, REP_SLACK)
    await queue.approve_item(deps, claw.id, MANAGER_SLACK)

    async with deps.sessions() as s:
        rows = (await s.scalars(select(CommissionPayout).order_by(CommissionPayout.created_at))).all()
    assert [r.event_type for r in rows] == ["deposit", "closed_won", "clawback"]
    assert rows[0].payout_cents == 7500 and rows[0].payout_status == "pending_full_close"
    claw_row = rows[2]
    assert claw_row.parent_payout_id == won_row.id
    assert (claw_row.deal_amount_cents, claw_row.payout_cents) == (-600000, -72000)
    assert rows[1].payout_cents == 72000  # original row untouched

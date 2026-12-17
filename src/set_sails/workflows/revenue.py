"""Deposits, closed-won and clawbacks, gated by manager approval, with an append-only ledger."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy.exc import IntegrityError

from set_sails.approvals import queue
from set_sails.config import Commissions
from set_sails.db.models import ApprovalItem, CommissionPayout, utcnow
from set_sails.deps import Deps

ACTION = {"deposit": "log_deposit", "closed_won": "log_closed_won", "clawback": "log_clawback"}
REMINDER_HOUR_LOCAL = 9


def parse_money_to_cents(value: object) -> int | None:
    """Normalize Close money formats ('$200.00' string, 8640.0 float dollars, or None) to cents."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return round(float(value) * 100)
    cleaned = str(value).strip().replace("$", "").replace(",", "")
    if not cleaned:
        return None
    try:
        return round(float(cleaned) * 100)
    except ValueError:
        return None


def compute_commission(
    c: Commissions, event_type: str, amount_cents: int, setter_slug: str | None = None,
    parent: CommissionPayout | None = None,
) -> dict:
    """Pure payout math. Clawbacks reverse the parent's rate on the refunded amount."""
    if event_type == "clawback":
        assert parent is not None, "clawback needs parent_payout_id"
        if parent.event_type == "clawback":
            raise ValueError("cannot claw back a clawback payout")
        if amount_cents > parent.deal_amount_cents:
            raise ValueError("clawback amount_cents cannot exceed parent deal_amount_cents")
        deal = -abs(amount_cents)
        share = abs(deal) / parent.deal_amount_cents if parent.deal_amount_cents else 0
        return {
            "deal_amount_cents": deal, "rate_percent": parent.rate_percent,
            "payout_cents": round(deal * parent.rate_percent / 100),
            "setter_payout_cents": -round(parent.setter_payout_cents * share),
            "payout_status": "clawed_back",
            "rule_snapshot_json": {**parent.rule_snapshot_json, "clawback_of": parent.id},
        }
    if event_type == "deposit":
        rule = c.rules.deposit
        rate, status, snap = rule.rate_percent, rule.payout_status, rule.model_dump()
        setter_payout = 0
    else:
        rule = c.rules.closed_won
        tier = next((t for t in rule.tiers
                     if t.min_cents <= amount_cents and (t.max_cents is None or amount_cents <= t.max_cents)),
                    None)
        if tier is None:
            raise ValueError(f"no commission tier for {amount_cents} cents")
        rate, status = tier.rate_percent, "approved_for_payroll"
        snap = {"tier": tier.model_dump(), "setter_split_percent": rule.setter_split_percent,
                "split_mode": rule.split_mode}
        setter_payout = round(amount_cents * rule.setter_split_percent / 100) if setter_slug else 0
        if setter_slug and rule.split_mode == "deducted":
            rate -= rule.setter_split_percent
    return {
        "deal_amount_cents": amount_cents, "rate_percent": rate,
        "payout_cents": round(amount_cents * rate / 100), "setter_payout_cents": setter_payout,
        "payout_status": status,
        "rule_snapshot_json": {"version": c.version, "currency": c.currency,
                               "event_type": event_type, "rule": snap},
    }


async def _parent(deps: Deps, payout_id: str | None) -> CommissionPayout:
    async with deps.sessions() as s:
        parent = await s.get(CommissionPayout, payout_id) if payout_id else None
    if parent is None:
        raise ValueError(f"unknown parent_payout_id {payout_id!r}")
    return parent


async def record_deal_event(
    deps: Deps, *, rep_slug: str | None, event_type: str, amount_cents: int,
    lead_id: str | None = None, opportunity_id: str | None = None,
    parent_payout_id: str | None = None, setter_slug: str | None = None,
) -> ApprovalItem:
    """Compute a preview and queue a manager-only approval item.
    A clawback is always charged to the rep on the original payout."""
    parent = None
    if event_type == "clawback":
        parent = await _parent(deps, parent_payout_id)
        if parent.event_type == "clawback":
            raise ValueError("cannot claw back a clawback payout")
        rep_slug = parent.rep_slug
        lead_id, opportunity_id = lead_id or parent.lead_id, opportunity_id or parent.opportunity_id
        setter_slug = setter_slug or parent.setter_slug
    else:
        deps.ws.roster.rep(rep_slug or "")
    if setter_slug and setter_slug == rep_slug:
        setter_slug = None
    if not lead_id:
        raise ValueError("lead_id is required")
    if amount_cents <= 0:
        raise ValueError("amount_cents must be positive")
    preview = compute_commission(deps.ws.commissions, event_type, amount_cents, setter_slug, parent)
    payload = {"event_type": event_type, "lead_id": lead_id, "opportunity_id": opportunity_id,
               "amount_cents": amount_cents, "setter_slug": setter_slug,
               "parent_payout_id": parent_payout_id,
               "preview": {k: preview[k] for k in ("rate_percent", "payout_cents",
                                                   "setter_payout_cents")}}
    label = event_type.replace("_", " ").title()
    return await queue.enqueue(
        deps, idempotency_key=f"rev:{event_type}:{lead_id}:{opportunity_id}:{amount_cents}",
        action_type=ACTION[event_type], rep_slug=rep_slug, lead_id=lead_id,
        summary=f"{label} ${amount_cents / 100:,.2f} on {lead_id} by {rep_slug}", payload=payload)


def next_business_day(d: date) -> date:
    d += timedelta(days=1)
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return d


async def execute_revenue(deps: Deps, item: ApprovalItem, p: dict) -> dict:
    """Runs once, after a manager approves. Writes exactly one ledger row."""
    from set_sails.workflows.no_show import cancel_cadence

    event, lead_id, opp = p["event_type"], p["lead_id"], p.get("opportunity_id")
    wf = deps.ws.workflows
    if event in ("deposit", "closed_won"):
        if opp:
            await deps.close.update_opportunity(
                opp, status_id=wf.close_opportunity_statuses[event], value_cents=p["amount_cents"])
        if type_id := wf.close_custom_activity_types.get(event):
            await deps.close.create_custom_activity(lead_id, type_id, {})
    if event == "deposit" and wf.deposit.create_next_day_onboarding_task:
        rep = deps.ws.roster.rep(item.rep_slug)
        tz = ZoneInfo(rep.timezone)
        due = next_business_day(utcnow().astimezone(tz).date())
        await deps.close.create_task(lead_id, rep.close_user_id, wf.deposit.onboarding_task_text,
                                     due.isoformat())
        if wf.deposit.remind_closer_in_slack and deps.slack_ready and rep.slack_user_id:
            post_at = datetime.combine(due, time(REMINDER_HOUR_LOCAL), tz)
            await deps.slack.chat_scheduleMessage(
                channel=rep.slack_user_id, post_at=int(post_at.timestamp()),
                text=f"Reminder: {wf.deposit.onboarding_task_text} ({lead_id})")

    parent = await _parent(deps, p["parent_payout_id"]) if event == "clawback" else None
    calc = compute_commission(deps.ws.commissions, event, p["amount_cents"], p.get("setter_slug"),
                              parent)
    row = CommissionPayout(approval_item_id=item.id, parent_payout_id=p.get("parent_payout_id"),
                           lead_id=lead_id, opportunity_id=opp, rep_slug=item.rep_slug,
                           event_type=event, setter_slug=p.get("setter_slug"), **calc)
    async with deps.sessions() as s:
        s.add(row)
        try:
            await s.commit()
        except IntegrityError as e:
            raise RuntimeError(f"payout already recorded for approval {item.id}") from e
    await deps.tracker.export({c.name: getattr(row, c.name) for c in row.__table__.columns})
    await cancel_cadence(deps, lead_id)
    return {"payout_id": row.id, "payout_cents": row.payout_cents}

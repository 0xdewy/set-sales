"""Approval queue: the single draft surface. Nothing outbound or revenue-related runs
without a decision here. Slack, MCP and REST all call these same functions."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from set_sails.db.models import ApprovalItem, DraftDiff, FeedbackEvent, SentResource, utcnow
from set_sails.deps import Deps
from set_sails.integrations import slack_app

log = logging.getLogger(__name__)

OUTBOUND = {"send_email", "send_sms"}
REVENUE = {"log_deposit", "log_closed_won", "log_clawback"}
SNOOZE = timedelta(hours=4)


class NotFoundError(Exception):
    pass


class ForbiddenApproverError(Exception):
    pass


class AlreadyDecidedError(Exception):
    pass


async def enqueue(
    deps: Deps, *, idempotency_key: str, action_type: str, rep_slug: str, lead_id: str | None,
    summary: str, payload: dict,
) -> ApprovalItem:
    """Create a pending item and post its Slack card. Replays return the existing item."""
    assert action_type in OUTBOUND | REVENUE, action_type
    async with deps.sessions() as s:
        existing = await s.scalar(
            select(ApprovalItem).where(ApprovalItem.idempotency_key == idempotency_key))
        if existing:
            return existing
        item = ApprovalItem(
            idempotency_key=idempotency_key, action_type=action_type,
            approver_role="manager" if action_type in REVENUE else "rep",
            rep_slug=rep_slug, lead_id=lead_id, summary=summary[:256], payload_json=payload,
            original_text=payload.get("body") or payload.get("text"),
        )
        s.add(item)
        try:
            await s.commit()
        except IntegrityError:
            await s.rollback()
            return await s.scalar(
                select(ApprovalItem).where(ApprovalItem.idempotency_key == idempotency_key))
    await post_card(deps, item)
    return item


async def post_card(deps: Deps, item: ApprovalItem) -> None:
    if not deps.slack_ready:
        return
    channel = (deps.settings.slack_pm_channel_id if item.approver_role == "manager"
               else deps.ws.roster.rep(item.rep_slug).slack_user_id)
    if not channel:
        return
    resp = await deps.slack.chat_postMessage(
        channel=channel, text=item.summary, blocks=slack_app.approval_blocks(item))
    async with deps.sessions() as s:
        await s.execute(update(ApprovalItem).where(ApprovalItem.id == item.id).values(
            slack_channel=resp["channel"], slack_ts=resp["ts"]))
        await s.commit()
    item.slack_channel, item.slack_ts = resp["channel"], resp["ts"]


async def _get(deps: Deps, item_id: str) -> ApprovalItem:
    async with deps.sessions() as s:
        item = await s.get(ApprovalItem, item_id)
    if not item:
        raise NotFoundError(item_id)
    return item


async def _claim(deps: Deps, item: ApprovalItem, actor: str, **values) -> None:
    if item.approver_role == "manager" and actor not in deps.ws.roster.manager_ids:
        raise ForbiddenApproverError(actor)
    async with deps.sessions() as s:
        result = await s.execute(
            update(ApprovalItem)
            .where(ApprovalItem.id == item.id, ApprovalItem.status.in_(["pending", "snoozed"]))
            .values(decided_by=actor, decided_at=utcnow(), **values)
        )
        if result.rowcount == 0:
            raise AlreadyDecidedError(item.id)
        await s.commit()


async def _finish(deps: Deps, item_id: str, **values) -> ApprovalItem:
    async with deps.sessions() as s:
        await s.execute(update(ApprovalItem).where(ApprovalItem.id == item_id).values(**values))
        await s.commit()
        item = await s.get(ApprovalItem, item_id)
    if item.slack_channel and item.slack_ts and deps.slack_ready:
        try:
            await deps.slack.chat_update(
                channel=item.slack_channel, ts=item.slack_ts, text=item.summary,
                blocks=slack_app.decided_blocks(item))
        except Exception:
            log.exception("slack chat_update failed after finishing approval %s", item_id)
    return item


def _pilot_blocked(deps: Deps, rep_slug: str) -> bool:
    return deps.settings.pilot_draft_only or deps.ws.roster.rep(rep_slug).pilot_draft_only


async def approve_item(
    deps: Deps, item_id: str, actor: str, edited_payload: dict | None = None
) -> ApprovalItem:
    item = await _get(deps, item_id)
    await _claim(deps, item, actor, status="executing")
    payload = {**item.payload_json, **(edited_payload or {})}
    try:
        result = await _execute(deps, item, payload)
    except Exception as e:  # noqa: BLE001 - surfaced on the item and its Slack card
        log.exception("approval %s failed", item_id)
        return await _finish(deps, item_id, status="failed", payload_json=payload,
                             error_message=f"{type(e).__name__}: {e}")
    return await _finish(deps, item_id, status="approved", payload_json=payload,
                         execution_result_json=result)


async def _execute(deps: Deps, item: ApprovalItem, payload: dict) -> dict:
    if item.action_type in REVENUE:
        from set_sails.workflows.revenue import execute_revenue

        return await execute_revenue(deps, item, payload)

    approved_text = payload.get("body") if item.action_type == "send_email" else payload.get("text")
    if item.original_text is not None and approved_text != item.original_text:
        async with deps.sessions() as s:
            s.add(DraftDiff(rep_slug=item.rep_slug, approval_item_id=item.id,
                            original_text=item.original_text, approved_text=approved_text))
            await s.commit()

    if _pilot_blocked(deps, item.rep_slug):
        return {"sent": False, "blocked_by": "pilot_draft_only"}

    if item.action_type == "send_email":
        resp = await deps.close.send_email(
            lead_id=item.lead_id, contact_id=payload.get("contact_id"), to=payload["to"],
            subject=payload["subject"], body_text=payload["body"], sender=payload.get("sender"))
    else:
        resp = await deps.close.send_sms(
            lead_id=item.lead_id, contact_id=payload.get("contact_id"),
            local_phone=payload.get("local_phone"), remote_phone=payload["remote_phone"],
            text=payload["text"])
    if payload.get("resource_id"):
        async with deps.sessions() as s:
            s.add(SentResource(lead_id=item.lead_id, resource_id=payload["resource_id"]))
            try:
                await s.commit()
            except IntegrityError:
                await s.rollback()
    return {"sent": True, "close_activity_id": resp.get("id")}


async def reject_item(deps: Deps, item_id: str, actor: str) -> ApprovalItem:
    item = await _get(deps, item_id)
    await _claim(deps, item, actor, status="rejected")
    return await _finish(deps, item_id)


async def snooze_item(
    deps: Deps, item_id: str, actor: str, until: datetime | None = None
) -> ApprovalItem:
    item = await _get(deps, item_id)
    await _claim(deps, item, actor, status="snoozed", snooze_until=until or utcnow() + SNOOZE)
    return await _finish(deps, item_id)


async def decide(
    deps: Deps, item_id: str, decision: str, actor: str, edited_subject: str | None = None,
    edited_body: str | None = None,
) -> ApprovalItem:
    """Shared entry point for MCP and REST."""
    if decision == "reject":
        return await reject_item(deps, item_id, actor)
    if decision == "snooze":
        return await snooze_item(deps, item_id, actor)
    item = await _get(deps, item_id)
    edits: dict = {}
    if edited_subject is not None:
        edits["subject"] = edited_subject
    if edited_body is not None:
        edits["text" if item.action_type == "send_sms" else "body"] = edited_body
    return await approve_item(deps, item_id, actor, edits or None)


async def recover_stale_approvals(deps: Deps) -> int:
    """Mark approvals left in `executing` after a crash/restart as failed for manual review."""
    async with deps.sessions() as s:
        res = await s.execute(
            update(ApprovalItem)
            .where(ApprovalItem.status == "executing")
            .values(
                status="failed",
                error_message="Interrupted by server restart — verify in Close before retrying",
            )
        )
        await s.commit()
        return res.rowcount


async def release_snoozed(deps: Deps, now: datetime | None = None) -> None:
    """Return snoozed items to pending once their snooze ends, and restore their buttons."""
    now = now or utcnow()
    async with deps.sessions() as s:
        items = (await s.scalars(select(ApprovalItem).where(
            ApprovalItem.status == "snoozed", ApprovalItem.snooze_until <= now))).all()
        for item in items:
            item.status = "pending"
        await s.commit()
    for item in items:
        if item.slack_channel and item.slack_ts and deps.slack_ready:
            try:
                await deps.slack.chat_update(channel=item.slack_channel, ts=item.slack_ts,
                                             text=item.summary, blocks=slack_app.approval_blocks(item))
            except Exception:
                log.exception("slack chat_update failed releasing snoozed approval %s", item.id)


async def record_feedback(
    deps: Deps, *, rep_slug: str, approval_item_id: str | None, rating: str, reason_tag: str,
    comment: str | None = None, scope_suggestion: str | None = None,
) -> None:
    async with deps.sessions() as s:
        s.add(FeedbackEvent(rep_slug=rep_slug, approval_item_id=approval_item_id, rating=rating,
                            reason_tag=reason_tag, comment=comment,
                            scope_suggestion=scope_suggestion))
        await s.commit()

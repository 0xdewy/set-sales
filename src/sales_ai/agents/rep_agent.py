"""Shared closer drafting worker. Loads a rep's voice.md and live Close context per job.
Drafts always land in the approval queue; this module never sends anything."""

from __future__ import annotations

import json

from sqlalchemy import select

from sales_ai.approvals import queue
from sales_ai.db.models import ApprovalItem, CallCard
from sales_ai.deps import Deps
from sales_ai.workflows.resource_matcher import pick_resources

SYSTEM = """You write {channel} messages for a sales closer, in their voice.

## Closer voice guide
{voice}

## Message writing examples
{writing}

## Resource picking examples
{picking}

Hard rules:
- Match the closer's voice. Keep it short.
- Never use em-dashes (—) or any banned phrase from the voice guide.
- For a post-call recap, restate the package and pricing discussed.
- Include at most one resource, only if it fits naturally. Use its exact URL.
- End with one clear, low-friction call to action.
Return JSON only: {shape}"""

SHAPES = {
    "email": '{"subject": str, "body": str, "resource_id": str | null}',
    "sms": '{"text": str, "resource_id": str | null}',
}
PURPOSES = {
    "post_call_recap": "Recap today's call and move to the next step.",
    "followup_touch": "Value-add follow-up for a prospect who has not booked or replied.",
    "warmup": "Warm the prospect up before their booked follow-up call to make sure they show.",
    "inbound_reply": "Reply to the prospect's latest message below.",
    "manual": "Follow-up requested by the closer.",
}


async def _context(deps: Deps, lead_id: str) -> tuple[dict, list[dict], list[dict]]:
    lead = await deps.close.get_lead(lead_id)
    acts = await deps.close.list_recent_activities(lead_id, limit=15)
    recent = [a for a in acts if a.get("_type") in ("Email", "Note", "SMS")][:5]
    async with deps.sessions() as s:
        cards = (await s.scalars(select(CallCard).where(CallCard.lead_id == lead_id)
                                 .order_by(CallCard.created_at.desc()).limit(3))).all()
    return lead, recent, [c.card_json for c in cards]


async def draft_message(
    deps: Deps, *, lead_id: str, rep_slug: str, channel: str, purpose: str,
    next_call_booked: bool = False, bucket: str | None = None, goal_hint: str | None = None,
    inbound_text: str | None = None,
) -> tuple[dict, dict]:
    """Returns (draft, lead). draft has subject/body or text, plus resource_id."""
    rep = deps.ws.roster.rep(rep_slug)
    lead, recent, cards = await _context(deps, lead_id)
    stage = bucket or (cards[0]["call_type"] if cards else None)
    resources = await pick_resources(deps, lead_id, cards, stage)
    system = SYSTEM.format(
        channel=channel, voice=deps.ws.text(rep.voice_file),
        writing=deps.ws.text("skills/message_writing.md"),
        picking=deps.ws.text("skills/resource_picking.md"), shape=SHAPES[channel])
    user = json.dumps({
        "task": PURPOSES[purpose], "goal_hint": goal_hint, "inbound_message": inbound_text,
        "closer_name": rep.name, "lead": {k: lead.get(k) for k in ("display_name", "contacts")},
        "recent_activity": recent, "call_cards": cards, "next_call_booked": next_call_booked,
        "follow_up_bucket": bucket,
        "candidate_resources": [r.model_dump() for r in resources],
    }, default=str)
    draft = await deps.llm.complete_json(deps.settings.llm_model_closer, system, user)
    if draft.get("resource_id") not in {r.id for r in resources}:
        draft["resource_id"] = None
    return draft, lead


def _recipient(lead: dict, channel: str) -> tuple[str | None, str | None]:
    for c in lead.get("contacts", []):
        items = c.get("emails" if channel == "email" else "phones") or []
        if items:
            return c.get("id"), items[0]["email" if channel == "email" else "phone"]
    return None, None


async def draft_and_enqueue(
    deps: Deps, *, lead_id: str, rep_slug: str, channel: str, purpose: str, trigger_id: str,
    **kw,
) -> ApprovalItem:
    rep = deps.ws.roster.rep(rep_slug)
    draft, lead = await draft_message(deps, lead_id=lead_id, rep_slug=rep_slug, channel=channel,
                                      purpose=purpose, **kw)
    contact_id, to = _recipient(lead, channel)
    if to is None:
        raise ValueError(f"lead {lead_id} has no contact {channel}")
    name = lead.get("display_name") or lead_id
    if channel == "email":
        payload = {"contact_id": contact_id, "to": [to], "subject": draft["subject"],
                   "body": draft["body"], "sender": f'"{rep.name}" <{rep.email}>'}
    else:
        payload = {"contact_id": contact_id, "remote_phone": to, "local_phone": None,
                   "text": draft["text"]}
    payload["resource_id"] = draft.get("resource_id")
    return await queue.enqueue(
        deps, idempotency_key=f"{channel}:{lead_id}:{trigger_id}",
        action_type=f"send_{channel}", rep_slug=rep_slug, lead_id=lead_id,
        summary=f"{channel.upper()} to {name} ({purpose.replace('_', ' ')})", payload=payload)


async def draft_post_call_followup(
    deps: Deps, lead_id: str, rep_slug: str, call_card: CallCard, next_call_booked: bool
) -> ApprovalItem:
    return await draft_and_enqueue(
        deps, lead_id=lead_id, rep_slug=rep_slug, channel="email", purpose="post_call_recap",
        trigger_id=call_card.id, next_call_booked=next_call_booked)

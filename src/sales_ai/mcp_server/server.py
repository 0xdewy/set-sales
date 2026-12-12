"""MCP server: same backend and approval queue as Slack, for Antigravity, Claude and OpenAI.
Ad-hoc CRM search belongs to the official Close MCP, not here."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Literal

from mcp.server.mcpserver import MCPServer
from sqlalchemy import select

from sales_ai.agents import rep_agent
from sales_ai.approvals import queue
from sales_ai.db.models import ApprovalItem, CallCard, EodReport, utcnow
from sales_ai.deps import Deps
from sales_ai.schemas.approvals import ApprovalOut
from sales_ai.workflows import reporting, revenue


def _out(item: ApprovalItem) -> dict:
    return ApprovalOut.model_validate(item).model_dump(mode="json")


def build_mcp(deps: Deps) -> MCPServer:
    mcp = MCPServer("sales-ai")

    @mcp.tool()
    async def list_approvals(rep_slug: str | None = None, status: str = "pending") -> list[dict]:
        """List approval queue items with previews."""
        q = select(ApprovalItem).where(ApprovalItem.status == status)
        if rep_slug:
            q = q.where(ApprovalItem.rep_slug == rep_slug)
        async with deps.sessions() as s:
            return [_out(i) for i in (await s.scalars(q.order_by(ApprovalItem.created_at))).all()]

    @mcp.tool()
    async def decide_approval(
        item_id: str, decision: Literal["approve", "reject", "snooze"], actor: str,
        edited_body: str | None = None, edited_subject: str | None = None,
    ) -> dict:
        """Approve, reject or snooze an item via the same atomic executor as Slack."""
        return _out(await queue.decide(deps, item_id, decision, actor, edited_subject, edited_body))

    @mcp.tool()
    async def get_lead_context(lead_id: str) -> dict:
        """Live Close lead, recent activities, and stored Call Cards."""
        async with deps.sessions() as s:
            cards = (await s.scalars(select(CallCard).where(CallCard.lead_id == lead_id)
                                     .order_by(CallCard.created_at.desc()))).all()
        return {"lead": await deps.close.get_lead(lead_id),
                "recent_activities": await deps.close.list_recent_activities(lead_id),
                "call_cards": [{"fathom_url": c.fathom_url, "created_at": c.created_at.isoformat(),
                                **c.card_json} for c in cards]}

    @mcp.tool()
    async def draft_followup(lead_id: str, rep_slug: str, channel: Literal["email", "sms"],
                             goal_hint: str | None = None) -> dict:
        """Draft a follow-up into the approval queue. Never sends."""
        item = await rep_agent.draft_and_enqueue(
            deps, lead_id=lead_id, rep_slug=rep_slug, channel=channel, purpose="manual",
            goal_hint=goal_hint, trigger_id=f"mcp:{utcnow().isoformat()}")
        return _out(item)

    @mcp.tool()
    async def record_deal_event(
        lead_id: str, rep_slug: str, event_type: Literal["deposit", "closed_won", "clawback"],
        amount_cents: int, opportunity_id: str | None = None,
        parent_payout_id: str | None = None, setter_slug: str | None = None,
    ) -> dict:
        """Preview commission and queue a manager-only approval."""
        item = await revenue.record_deal_event(
            deps, lead_id=lead_id, rep_slug=rep_slug, event_type=event_type,
            amount_cents=amount_cents, opportunity_id=opportunity_id,
            parent_payout_id=parent_payout_id, setter_slug=setter_slug)
        return _out(item)

    @mcp.tool()
    async def get_eod_status(report_date: str | None = None) -> dict:
        """Rep EOD reports for a date (default today, UTC) and the latest CEO brief."""
        report_date = report_date or utcnow().date().isoformat()
        async with deps.sessions() as s:
            eods = (await s.scalars(select(EodReport).where(
                EodReport.report_date == report_date, EodReport.report_type == "rep_eod"))).all()
            brief = await s.scalar(select(EodReport).where(EodReport.report_type == "ceo_brief")
                                   .order_by(EodReport.report_date.desc()).limit(1))
        return {"report_date": report_date,
                "rep_eods": [{"rep_slug": e.rep_slug, "status": e.status,
                              "metrics": e.metrics_json, "note": e.notes_text} for e in eods],
                "latest_ceo_brief": brief and {"report_date": brief.report_date,
                                               "brief": brief.notes_text}}

    @mcp.tool()
    async def get_pipeline_brief(date_start: str | None = None,
                                 date_end: str | None = None) -> dict:
        """Close reporting metrics plus stale approvals and follow-up bucket counts."""
        today = utcnow().date()
        date_end = date_end or (today + timedelta(days=1)).isoformat()
        date_start = date_start or today.isoformat()
        inputs = await reporting.ceo_brief_inputs(deps, date.fromisoformat(date_start[:10])
                                                  .isoformat(), utcnow())
        report = await deps.close.get_activity_report(deps.settings.close_org_id, date_start,
                                                      date_end)
        return {"close_activity_report": report, "stale_approvals": inputs.stale_approvals,
                "cold_deals_by_bucket": inputs.cold_deals_by_bucket}

    return mcp


def main() -> None:
    """stdio entry point (`sales-ai-mcp`)."""
    import asyncio

    from sales_ai.main import build_deps

    deps = asyncio.run(build_deps())
    build_mcp(deps).run("stdio")

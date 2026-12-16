import json
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from set_sails.approvals.queue import ForbiddenApproverError
from set_sails.db.models import EodReport, utcnow
from set_sails.mcp_server.server import build_mcp
from set_sails.scheduler import ensure_recurring_jobs, run_due_jobs, schedule_job
from set_sails.workflows.reporting import add_eod_note
from tests.conftest import MANAGER_SLACK, REP_SLACK, make_deps, meeting
from tests.test_phase3_workflows_and_commissions import _jobs


async def test_eod_auto_derived_and_ceo_brief_posted(deps):
    deps.close.meetings += [meeting(), meeting("acti_m2", status="canceled")]
    now = utcnow()
    await ensure_recurring_jobs(deps, now)
    armed = {k.split(":")[0]: j for k, j in (await _jobs(deps)).items()}
    assert set(armed) == {"rep_eod", "ceo_brief", "weekly_voice_diff"}
    # Run today's EOD (rep-local date) through the scheduler.
    today = now.astimezone(ZoneInfo("America/New_York")).date().isoformat()
    await schedule_job(deps, f"rep_eod:alex_rivera:{today}", "rep_eod", now,
                       {"rep_slug": "alex_rivera", "report_date": today})
    await run_due_jobs(deps, now)

    async with deps.sessions() as s:
        eod = await s.scalar(select(EodReport).where(EodReport.report_date == today))
    assert eod.status == "sent"
    assert eod.metrics_json["meetings_scheduled"] == 2
    assert eod.metrics_json["meetings_completed"] == 1 and eod.metrics_json["meetings_canceled"] == 1
    card = deps.slack.posted[-1]
    assert card["channel"] == REP_SLACK
    assert card["blocks"][1]["elements"][0]["action_id"] == "eod:add_note"
    await add_eod_note(deps, eod.id, "Two proposals out.")

    from set_sails.db.models import ScheduledJob
    from set_sails.workflows.reporting import run_ceo_brief
    job = ScheduledJob(dedupe_key="x", job_type="ceo_brief", run_at=now, status="running",
                       payload_json={"report_date": eod.report_date})
    await run_ceo_brief(deps, job)
    brief_in = json.loads(deps.llm.calls[-1]["user"])
    assert deps.llm.calls[-1]["model"] == deps.settings.llm_model_pm
    assert brief_in["close_activity_report"] == deps.close.report
    assert brief_in["rep_eods"][0]["note"] == "Two proposals out."
    assert deps.slack.posted[-1]["channel"] == "C_CEO"
    assert "Wins & Cash" in deps.slack.posted[-1]["text"]


def _data(result):
    assert not result.is_error, result.content
    if result.structured_content is not None:
        return result.structured_content.get("result", result.structured_content)
    parsed = [json.loads(c.text) for c in result.content]
    return parsed[0] if len(parsed) == 1 and isinstance(parsed[0], (dict, list)) else parsed


async def test_all_mcp_tools_end_to_end_in_memory(workspace):
    deps = await make_deps(workspace, "sqlite+aiosqlite://")
    mcp = build_mcp(deps)
    assert {t.name for t in await mcp.list_tools()} == {
        "list_approvals", "decide_approval", "get_lead_context", "draft_followup",
        "record_deal_event", "get_eod_status", "get_pipeline_brief"}

    draft = _data(await mcp.call_tool("draft_followup", {
        "lead_id": "lead_1", "rep_slug": "alex_rivera", "channel": "email"}))
    assert draft["status"] == "pending" and not deps.close.called("send_email")
    listed = _data(await mcp.call_tool("list_approvals", {"rep_slug": "alex_rivera"}))
    assert [i["id"] for i in listed] == [draft["id"]]
    decided = _data(await mcp.call_tool("decide_approval", {
        "item_id": draft["id"], "decision": "approve", "actor": REP_SLACK,
        "edited_body": "Edited via MCP"}))
    assert decided["status"] == "approved"
    assert deps.close.called("send_email")[0]["body_text"] == "Edited via MCP"

    ctx = _data(await mcp.call_tool("get_lead_context", {"lead_id": "lead_1"}))
    assert ctx["lead"]["id"] == "lead_1"

    deal = _data(await mcp.call_tool("record_deal_event", {
        "lead_id": "lead_1", "rep_slug": "alex_rivera", "event_type": "closed_won",
        "amount_cents": 400000}))
    assert deal["approver_role"] == "manager" and deal["payload_json"]["preview"]["payout_cents"] == 40000
    with pytest.raises(Exception, match="decide_approval") as denied:
        await mcp.call_tool("decide_approval", {
            "item_id": deal["id"], "decision": "approve", "actor": REP_SLACK})
    assert isinstance(denied.value.__cause__, ForbiddenApproverError)
    ok = _data(await mcp.call_tool("decide_approval", {
        "item_id": deal["id"], "decision": "approve", "actor": MANAGER_SLACK}))
    assert ok["status"] == "approved"

    eod = _data(await mcp.call_tool("get_eod_status", {}))
    assert eod["rep_eods"] == [] and eod["latest_ceo_brief"] is None
    brief = _data(await mcp.call_tool("get_pipeline_brief", {}))
    assert brief["close_activity_report"] == deps.close.report
    await deps.sessions.kw["bind"].dispose()

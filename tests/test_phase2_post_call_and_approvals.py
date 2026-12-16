import asyncio
import json
import time
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import func, select

from set_sails.approvals import queue
from set_sails.db.models import ApprovalItem, CallCard, DraftDiff, ScheduledJob, SentResource, utcnow
from set_sails.main import create_app
from set_sails.scheduler import run_due_jobs
from set_sails.schemas.webhooks import FathomMeeting
from set_sails.workflows.post_call import handle_fathom_recording, poll_meetings
from tests.conftest import REP_SLACK, fathom_payload, meeting
from tests.test_phase1_foundation import _fathom_sig


async def _count(deps, model, *where):
    async with deps.sessions() as s:
        return await s.scalar(select(func.count()).select_from(model).where(*where))


async def test_fathom_webhook_creates_one_card_and_one_draft(deps, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    before = set(tmp_path.rglob("*"))
    deps.close.meetings.append(meeting())
    app = create_app(deps, run_scheduler=False)
    body = json.dumps(fathom_payload()).encode()
    secret = deps.settings.fathom_webhook_secret

    async def post(wid: str) -> httpx.Response:
        ts = str(int(time.time()))
        headers = {"webhook-id": wid, "webhook-timestamp": ts,
                   "webhook-signature": _fathom_sig(secret, wid, ts, body)}
        return await client.post("/webhooks/fathom", content=body, headers=headers)

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
            r = await post("msg_1")
            assert r.status_code == 200 and r.json()["call_card_id"]
            assert (await post("msg_1")).json() == {"status": "duplicate"}
            assert (await post("msg_2")).status_code == 200  # new delivery, same recording
            bad = await client.post("/webhooks/fathom", content=body, headers={
                "webhook-id": "x", "webhook-timestamp": "1", "webhook-signature": "v1,x"})
            assert bad.status_code == 401

    async with deps.sessions() as s:
        cards = (await s.scalars(select(CallCard))).all()
    assert len(cards) == 1
    assert cards[0].fathom_url == "https://fathom.video/share/123"
    assert cards[0].meeting_id == "acti_meet1" and cards[0].lead_id == "lead_1"
    assert await _count(deps, ApprovalItem, ApprovalItem.action_type == "send_email") == 1
    # Package and pricing reach the drafter; the summary note lands on the Close lead.
    assert "Growth package" in deps.llm.calls[-1]["user"]
    assert deps.close.called("create_note")
    # Only SQLite files were written: no raw transcript on disk.
    new = {p.name for p in set(tmp_path.rglob("*")) - before}
    assert all(n.startswith("test.db") for n in new), new


async def test_missed_call_prompt_then_late_fathom_cancels_it(deps):
    now = utcnow()
    m = meeting(starts=now - timedelta(minutes=50))
    deps.close.meetings.append(m)
    assert await poll_meetings(deps, now) == 1
    ends = now - timedelta(minutes=5)

    assert await run_due_jobs(deps, ends + timedelta(minutes=24)) == 0
    assert await run_due_jobs(deps, ends + timedelta(minutes=26)) == 1
    prompt = deps.slack.posted[-1]
    assert prompt["channel"] == REP_SLACK
    actions = [e["action_id"] for e in prompt["blocks"][1]["elements"]]
    assert actions == ["call_outcome:no_show", "call_outcome:cancelled",
                       "call_outcome:rescheduled", "call_outcome:happened"]

    await handle_fathom_recording(deps, FathomMeeting.model_validate(
        fathom_payload(start=now - timedelta(minutes=50))))
    update = deps.slack.updated[-1]
    assert update["ts"] == "1.0" and "Fathom recording arrived" in update["text"]
    async with deps.sessions() as s:
        job = await s.scalar(select(ScheduledJob).where(
            ScheduledJob.dedupe_key == f"post_call:{m['id']}"))
    assert job.status == "completed" and job.payload_json["cancelled_by_fathom"]


async def _email_item(deps) -> ApprovalItem:
    return await queue.enqueue(
        deps, idempotency_key="email:lead_1:t1", action_type="send_email", rep_slug="alex_rivera",
        lead_id="lead_1", summary="EMAIL to Sam",
        payload={"to": ["sam@prospect.com"], "subject": "Recap", "body": "Original body",
                 "contact_id": "cont_1", "resource_id": "dea_roi_50k_to_350k"})


async def test_concurrent_double_approve_sends_once(deps):
    item = await _email_item(deps)
    deps.close.send_delay = 0.05
    results = await asyncio.gather(
        queue.approve_item(deps, item.id, REP_SLACK), queue.approve_item(deps, item.id, REP_SLACK),
        return_exceptions=True)
    assert sum(isinstance(r, queue.AlreadyDecidedError) for r in results) == 1
    assert len(deps.close.called("send_email")) == 1
    done = next(r for r in results if isinstance(r, ApprovalItem))
    assert done.status == "approved" and done.execution_result_json["sent"]
    assert await _count(deps, SentResource, SentResource.resource_id == "dea_roi_50k_to_350k") == 1
    with pytest.raises(queue.AlreadyDecidedError):
        await queue.approve_item(deps, item.id, REP_SLACK)


async def test_edit_before_approve_records_diff_and_sends_edit(deps):
    item = await _email_item(deps)
    await queue.decide(deps, item.id, "approve", REP_SLACK, edited_body="Edited body")
    assert deps.close.called("send_email")[0]["body_text"] == "Edited body"
    async with deps.sessions() as s:
        diff = await s.scalar(select(DraftDiff))
    assert (diff.original_text, diff.approved_text) == ("Original body", "Edited body")


async def test_pilot_draft_only_blocks_send(deps):
    deps.settings.pilot_draft_only = True
    item = await _email_item(deps)
    done = await queue.approve_item(deps, item.id, REP_SLACK)
    assert done.status == "approved" and done.execution_result_json["sent"] is False
    assert not deps.close.called("send_email")


async def test_old_fathom_link_on_lead_does_not_hide_missed_call(deps):
    now = utcnow()
    deps.close.activities["lead_1"] = [{
        "_type": "Note", "note": "Recording: https://fathom.video/share/old",
        "date_created": (now - timedelta(days=3)).isoformat()}]
    deps.close.meetings.append(meeting(starts=now - timedelta(minutes=50)))
    await poll_meetings(deps, now)
    await run_due_jobs(deps, now + timedelta(minutes=30))
    assert deps.slack.posted and "call_outcome:no_show" in str(deps.slack.posted[-1]["blocks"])


async def test_fresh_fathom_link_without_recording_still_prompts(deps):
    now = utcnow()
    deps.close.activities["lead_1"] = [{
        "_type": "Note", "note": "https://fathom.video/share/new",
        "date_created": now.isoformat()}]
    deps.close.meetings.append(meeting(starts=now - timedelta(minutes=50)))
    await poll_meetings(deps, now)
    await run_due_jobs(deps, now + timedelta(minutes=30))
    assert deps.slack.posted and "call_outcome:no_show" in str(deps.slack.posted[-1]["blocks"])

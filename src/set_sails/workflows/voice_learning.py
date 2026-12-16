"""Weekly learning loop. Suggestions go to humans in Slack; the server never writes to Git."""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select, update

from set_sails.agents import pm_agent
from set_sails.db.models import DraftDiff, FeedbackEvent, ScheduledJob, utcnow
from set_sails.deps import Deps


async def run_weekly_voice_diff(deps: Deps, job: ScheduledJob | None = None) -> None:
    if not deps.slack_ready:
        return
    now = utcnow()
    for rep in deps.ws.roster.reps:
        if not rep.active or not rep.slack_user_id:
            continue
        async with deps.sessions() as s:
            diffs = (await s.scalars(select(DraftDiff).where(
                DraftDiff.rep_slug == rep.slug, DraftDiff.processed_at.is_(None)))).all()
        if not diffs:
            continue
        snippet = await pm_agent.voice_snippet(deps, rep.name, [
            {"draft": d.original_text, "approved": d.approved_text} for d in diffs])
        await deps.slack.chat_postMessage(
            channel=rep.slack_user_id,
            text=f"Your edits this week suggest these updates. Paste into `{rep.voice_file}` "
                 f"if they look right:\n\n{snippet}")
        async with deps.sessions() as s:
            await s.execute(update(DraftDiff).where(DraftDiff.id.in_([d.id for d in diffs]))
                            .values(processed_at=now))
            await s.commit()

    async with deps.sessions() as s:
        events = (await s.scalars(select(FeedbackEvent).where(
            FeedbackEvent.created_at >= now - timedelta(days=7)))).all()
    if events and deps.settings.slack_pm_channel_id:
        report = await pm_agent.feedback_report(deps, [
            {"rep": e.rep_slug, "rating": e.rating, "reason_tag": e.reason_tag,
             "comment": e.comment, "scope_suggestion": e.scope_suggestion} for e in events])
        await deps.slack.chat_postMessage(channel=deps.settings.slack_pm_channel_id,
                                          text=f"*Weekly draft quality report*\n\n{report}")

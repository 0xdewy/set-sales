"""Slack Bolt app: DMs, Block Kit approval cards, edit and feedback modals, /deal command.

Block builders are plain functions so workflows can post cards with any AsyncWebClient."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from slack_bolt.async_app import AsyncApp

    from set_sails.db.models import ApprovalItem
    from set_sails.deps import Deps

OUTCOMES = {"no_show": "No-Show", "cancelled": "Cancelled", "rescheduled": "Rescheduled",
            "happened": "Happened (No Fathom)"}
REASON_TAGS = ["wrong_resource", "bad_tone", "wrong_numbers", "missing_reference", "bad_eod",
               "other"]
STATUS_ICON = {"approved": "✅", "rejected": "🚫", "snoozed": "💤", "failed": "⚠️",
               "cancelled": "🚫"}


def _section(text: str) -> dict:
    return {"type": "section", "text": {"type": "mrkdwn", "text": text}}


def _context(text: str) -> dict:
    return {"type": "context", "elements": [{"type": "mrkdwn", "text": text}]}


def _button(action_id: str, text: str, value: str, style: str | None = None) -> dict:
    b = {"type": "button", "action_id": action_id, "text": {"type": "plain_text", "text": text},
         "value": value}
    return b | ({"style": style} if style else {})


def call_outcome_blocks(meeting: dict, lead_id: str, rep_slug: str) -> list[dict]:
    value = json.dumps({"meeting_id": meeting["id"], "lead_id": lead_id, "rep_slug": rep_slug})
    title = meeting.get("title") or "your call"
    return [
        _section(f"No Fathom recording yet for *{title}*. What happened?"),
        {"type": "actions", "elements": [
            _button(f"call_outcome:{k}", label, value) for k, label in OUTCOMES.items()]},
    ]


def call_outcome_done_blocks(text: str) -> list[dict]:
    return [_context(text)]


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _preview(item: ApprovalItem) -> str:
    p = item.payload_json
    if item.action_type == "send_email":
        raw = f"*To:* {', '.join(p.get('to', []))}\n*Subject:* {p.get('subject')}\n\n{p.get('body')}"
        return _clip(raw, 2950)
    if item.action_type == "send_sms":
        return _clip(f"*To:* {p.get('remote_phone')}\n\n{p.get('text')}", 2950)
    preview = p.get("preview", {})
    return (f"*Amount:* ${p['amount_cents'] / 100:,.2f}  *Payout preview:* "
            f"${preview.get('payout_cents', 0) / 100:,.2f} ({preview.get('rate_percent')}%)")


def approval_blocks(item: ApprovalItem) -> list[dict]:
    buttons = [_button("approval:approve", "Approve", item.id, "primary")]
    if item.action_type in ("send_email", "send_sms"):
        buttons.append(_button("approval:edit", "Edit", item.id))
    buttons += [_button("approval:reject", "Reject", item.id, "danger"),
                _button("approval:snooze", "Snooze", item.id),
                _button("approval:flag_feedback", "Flag", item.id)]
    return [_section(f"*{item.summary}*"), _section(_preview(item)),
            {"type": "actions", "elements": buttons}]


def decided_blocks(item: ApprovalItem) -> list[dict]:
    when = item.decided_at.strftime("%H:%M UTC") if item.decided_at else ""
    line = f"{STATUS_ICON.get(item.status, '')} {item.status.capitalize()} by <@{item.decided_by}> at {when}"
    result = item.execution_result_json or {}
    if item.status == "approved" and item.action_type in ("send_email", "send_sms"):
        line += " - Sent via Close" if result.get("sent") else " - Not sent (pilot draft-only)"
    if item.status == "failed":
        line += f" - {item.error_message}"
    return [_section(f"*{item.summary}*"), _section(_preview(item)), _context(line)]


def edit_modal(item: ApprovalItem) -> dict:
    p = item.payload_json
    blocks = []
    if item.action_type == "send_email":
        blocks.append({"type": "input", "block_id": "subject", "label": {
            "type": "plain_text", "text": "Subject"}, "element": {
            "type": "plain_text_input", "action_id": "value", "initial_value": p.get("subject", "")}})
    blocks.append({"type": "input", "block_id": "body", "label": {
        "type": "plain_text", "text": "Message"}, "element": {
        "type": "plain_text_input", "action_id": "value", "multiline": True,
        "initial_value": _clip(str(p.get("body") or p.get("text") or ""), 3000)}})
    return {"type": "modal", "callback_id": "approval_edit_modal", "private_metadata": item.id,
            "title": {"type": "plain_text", "text": "Edit draft"},
            "submit": {"type": "plain_text", "text": "Approve & send"}, "blocks": blocks}


def _options(values: list[str]) -> list[dict]:
    return [{"text": {"type": "plain_text", "text": v}, "value": v} for v in values]


def feedback_modal(item_id: str) -> dict:
    def select(block_id: str, label: str, values: list[str], optional: bool = False) -> dict:
        return {"type": "input", "block_id": block_id, "optional": optional,
                "label": {"type": "plain_text", "text": label},
                "element": {"type": "static_select", "action_id": "value",
                            "options": _options(values)}}

    return {"type": "modal", "callback_id": "approval_feedback_modal", "private_metadata": item_id,
            "title": {"type": "plain_text", "text": "Flag feedback"},
            "submit": {"type": "plain_text", "text": "Save"},
            "blocks": [
                select("rating", "Rating", ["good", "bad"]),
                select("reason_tag", "Reason", REASON_TAGS),
                select("scope", "Fix belongs in", ["rep_voice", "global_skill"], optional=True),
                {"type": "input", "block_id": "comment", "optional": True,
                 "label": {"type": "plain_text", "text": "Comment"},
                 "element": {"type": "plain_text_input", "action_id": "value", "multiline": True}},
            ]}


def eod_blocks(rep_name: str, report_date: str, metrics: dict, report_id: str) -> list[dict]:
    lines = "\n".join(f"• {k.replace('_', ' ')}: *{v}*" for k, v in metrics.items())
    return [_section(f"*EOD for {rep_name}, {report_date}* (auto-derived from Close)\n{lines}"),
            {"type": "actions", "elements": [_button("eod:add_note", "Add note", report_id)]}]


def eod_note_modal(report_id: str) -> dict:
    return {"type": "modal", "callback_id": "eod_note_modal", "private_metadata": report_id,
            "title": {"type": "plain_text", "text": "EOD note"},
            "submit": {"type": "plain_text", "text": "Save"},
            "blocks": [{"type": "input", "block_id": "note",
                        "label": {"type": "plain_text", "text": "Anything leadership should know?"},
                        "element": {"type": "plain_text_input", "action_id": "value",
                                    "multiline": True}}]}


def _val(view: dict, block_id: str) -> str | None:
    el = view["state"]["values"].get(block_id, {}).get("value", {})
    return el.get("value") if "value" in el else (el.get("selected_option") or {}).get("value")


def parse_deal_command(text: str) -> dict:
    """`/deal deposit|won <lead_id> <amount_usd> [opportunity_id] [setter=<slug>]`
    `/deal clawback <payout_id> <amount_usd>`"""
    parts = text.split()
    if len(parts) < 3 or parts[0] not in ("deposit", "won", "clawback"):
        raise ValueError(parse_deal_command.__doc__)
    kind = {"deposit": "deposit", "won": "closed_won", "clawback": "clawback"}[parts[0]]
    out: dict = {"event_type": kind, "amount_cents": round(float(parts[2].lstrip("$")) * 100)}
    if kind == "clawback":
        return out | {"parent_payout_id": parts[1]}
    out["lead_id"] = parts[1]
    for extra in parts[3:]:
        if extra.startswith("setter="):
            out["setter_slug"] = extra.removeprefix("setter=")
        else:
            out["opportunity_id"] = extra
    return out


def register_handlers(app: AsyncApp, deps: Deps) -> None:
    from set_sails.approvals import queue
    from set_sails.workflows import post_call, reporting, revenue

    async def _decide(fn, body, client, *args):
        try:
            await fn(deps, body["actions"][0]["value"], body["user"]["id"], *args)
        except (queue.ForbiddenApproverError, queue.AlreadyDecidedError) as e:
            await client.chat_postEphemeral(
                channel=body["channel"]["id"], user=body["user"]["id"],
                text=f"Not applied: {type(e).__name__}")

    @app.action("approval:approve")
    async def _approve(ack, body, client):
        await ack()
        await _decide(queue.approve_item, body, client)

    @app.action("approval:reject")
    async def _reject(ack, body, client):
        await ack()
        await _decide(queue.reject_item, body, client)

    @app.action("approval:snooze")
    async def _snooze(ack, body, client):
        await ack()
        await _decide(queue.snooze_item, body, client)

    @app.action("approval:edit")
    async def _edit(ack, body, client):
        await ack()
        item = await queue._get(deps, body["actions"][0]["value"])
        await client.views_open(trigger_id=body["trigger_id"], view=edit_modal(item))

    @app.view("approval_edit_modal")
    async def _edit_submit(ack, body, view):
        await ack()
        item = await queue._get(deps, view["private_metadata"])
        edits = {"text" if item.action_type == "send_sms" else "body": _val(view, "body")}
        if item.action_type == "send_email":
            edits["subject"] = _val(view, "subject")
        try:
            await queue.approve_item(deps, item.id, body["user"]["id"], edits)
        except (queue.ForbiddenApproverError, queue.AlreadyDecidedError):
            pass

    @app.action("approval:flag_feedback")
    async def _flag(ack, body, client):
        await ack()
        await client.views_open(trigger_id=body["trigger_id"],
                                view=feedback_modal(body["actions"][0]["value"]))

    @app.view("approval_feedback_modal")
    async def _flag_submit(ack, view):
        await ack()
        item = await queue._get(deps, view["private_metadata"])
        await queue.record_feedback(
            deps, rep_slug=item.rep_slug, approval_item_id=item.id, rating=_val(view, "rating"),
            reason_tag=_val(view, "reason_tag"), comment=_val(view, "comment"),
            scope_suggestion=_val(view, "scope"))

    for outcome in OUTCOMES:
        @app.action(f"call_outcome:{outcome}")
        async def _outcome(ack, body, outcome=outcome):
            await ack()
            await post_call.handle_call_outcome(
                deps, outcome, json.loads(body["actions"][0]["value"]), body["user"]["id"])

    @app.action("eod:add_note")
    async def _eod_note(ack, body, client):
        await ack()
        await client.views_open(trigger_id=body["trigger_id"],
                                view=eod_note_modal(body["actions"][0]["value"]))

    @app.view("eod_note_modal")
    async def _eod_note_submit(ack, view):
        await ack()
        await reporting.add_eod_note(deps, view["private_metadata"], _val(view, "note") or "")

    @app.command("/deal")
    async def _deal(ack, command, respond):
        await ack()
        rep = deps.ws.roster.rep_by(slack_user_id=command["user_id"])
        is_manager = command["user_id"] in deps.ws.roster.manager_ids
        try:
            args = parse_deal_command(command.get("text", ""))
            if rep is None and not (is_manager and args["event_type"] == "clawback"):
                await respond("Only reps log deals. Managers may log clawbacks.")
                return
            item = await revenue.record_deal_event(
                deps, rep_slug=rep.slug if rep else None, **args)
        except (ValueError, KeyError) as e:
            await respond(f"Could not log deal: {e}")
            return
        await respond(f"Queued for manager approval: {item.summary}")


def build_slack_app(deps: Deps) -> AsyncApp:
    from slack_bolt.async_app import AsyncApp

    app = AsyncApp(token=deps.settings.slack_bot_token,
                   signing_secret=deps.settings.slack_signing_secret)
    register_handlers(app, deps)
    return app

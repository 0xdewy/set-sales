"""Fathom transcript -> structured Call Card. Fathom keeps the full transcript at `fathom_url`."""

from __future__ import annotations

import json

from set_sails.deps import Deps
from set_sails.integrations.llm_client import resolve_model
from set_sails.schemas.call_card import CallCardSchema
from set_sails.schemas.webhooks import FathomMeeting

SYSTEM = """You compress a sales call transcript into a Call Card.
Return JSON only, matching this schema exactly:
{schema}

Rules:
- Use only facts stated in the transcript. Never invent numbers, names or commitments.
- goals and pains: short snake_case keywords. Prefer these tags when they fit: {tags}.
- package_discussed: the package or offer named on the call ("none" if none).
- pricing_finances: deposit, payment plan and total price as stated ("not discussed" if none).
- verbatim_quotes: up to 3 short exact prospect quotes.
- Keep the whole card under 450 tokens."""


def transcript_text(meeting: FathomMeeting) -> str:
    return "\n".join(
        f"[{t.get('timestamp', '')}] {(t.get('speaker') or {}).get('display_name', '?')}: {t.get('text', '')}"
        for t in meeting.transcript or [])


async def compact(deps: Deps, meeting: FathomMeeting) -> CallCardSchema:
    tags = sorted({t for r in deps.ws.matrix.resources for t in r.pain_tags + r.goal_tags})
    system = SYSTEM.format(schema=json.dumps(CallCardSchema.model_json_schema()),
                           tags=", ".join(tags))
    user = f"Call title: {meeting.title}\n\nTranscript:\n{transcript_text(meeting)}"
    model = resolve_model(deps.settings, deps.settings.llm_model_closer)
    data = await deps.llm.complete_json(model, system, user, max_tokens=700)
    return CallCardSchema.model_validate(data)

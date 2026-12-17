"""Org-wide PM agent on the stronger model: CEO brief and weekly feedback synthesis."""

from __future__ import annotations

import json

from set_sails.deps import Deps
from set_sails.integrations.llm_client import resolve_model

BRIEF_SYSTEM = """You are the sales PM writing the CEO's daily brief for Slack.
Use only the data given. Be concise. Use these sections in order:
Wins & Cash, Show Rate & Pipeline, Bottlenecks, Rep Highlights, Weekly Quality Flags.
Return JSON only: {"brief_markdown": str}"""

VOICE_SYSTEM = """Each pair below is a draft written for a sales closer and the text they approved
after editing. Find the recurring edits. Write a short Markdown snippet the closer can paste into
their voice.md (new rules, banned phrases, signature phrases). Only include patterns that recur.
Return JSON only: {"voice_md_snippet": str}"""

FEEDBACK_SYSTEM = """Summarise this week's flagged-draft feedback for sales leadership.
Group by reason tag and say whether each fix belongs in a rep's voice.md or in
workspace/skills/. Return JSON only: {"report_markdown": str}"""


async def _pm(deps: Deps, system: str, data: dict, key: str) -> str:
    model = resolve_model(deps.settings, deps.settings.llm_model_pm)
    out = await deps.llm.complete_json(model, system,
                                       json.dumps(data, default=str))
    return out[key]


async def ceo_brief(deps: Deps, inputs: dict) -> str:
    return await _pm(deps, BRIEF_SYSTEM, inputs, "brief_markdown")


async def voice_snippet(deps: Deps, rep_name: str, pairs: list[dict]) -> str:
    return await _pm(deps, VOICE_SYSTEM, {"closer": rep_name, "edits": pairs}, "voice_md_snippet")


async def feedback_report(deps: Deps, events: list[dict]) -> str:
    return await _pm(deps, FEEDBACK_SYSTEM, {"feedback": events}, "report_markdown")

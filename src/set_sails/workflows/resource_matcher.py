"""Deterministic pre-filter that picks candidate assets from matrix.yaml for the drafter."""

from __future__ import annotations

from sqlalchemy import select

from set_sails.config import Resource
from set_sails.db.models import SentResource
from set_sails.deps import Deps


async def pick_resources(
    deps: Deps, lead_id: str, cards: list[dict], stage: str | None, top: int = 2,
    context_text: str | None = None,
) -> list[Resource]:
    async with deps.sessions() as s:
        sent = set(await s.scalars(
            select(SentResource.resource_id).where(SentResource.lead_id == lead_id)))
    pains = {p for c in cards for p in c.get("pains", [])}
    goals = {g for c in cards for g in c.get("goals", [])}
    low_ctx = (context_text or "").lower()

    def _tag_in_ctx(tag: str) -> bool:
        return bool(low_ctx) and tag.replace("_", " ") in low_ctx

    def score(r: Resource) -> int:
        tag_score = (2 * len(pains & set(r.pain_tags)) + len(goals & set(r.goal_tags))
                     + (1 if stage in r.stage_fit else 0))
        ctx_score = (sum(1 for t in r.pain_tags if _tag_in_ctx(t))
                     + sum(1 for t in r.goal_tags if _tag_in_ctx(t))) if low_ctx else 0
        return tag_score + ctx_score

    candidates = [r for r in deps.ws.matrix.resources if r.id not in sent]
    return sorted(candidates, key=score, reverse=True)[:top]

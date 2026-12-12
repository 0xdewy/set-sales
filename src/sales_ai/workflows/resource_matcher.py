"""Deterministic pre-filter that picks candidate assets from matrix.yaml for the drafter."""

from __future__ import annotations

from sqlalchemy import select

from sales_ai.config import Resource
from sales_ai.db.models import SentResource
from sales_ai.deps import Deps


async def pick_resources(
    deps: Deps, lead_id: str, cards: list[dict], stage: str | None, top: int = 2
) -> list[Resource]:
    async with deps.sessions() as s:
        sent = set(await s.scalars(
            select(SentResource.resource_id).where(SentResource.lead_id == lead_id)))
    pains = {p for c in cards for p in c.get("pains", [])}
    goals = {g for c in cards for g in c.get("goals", [])}

    def score(r: Resource) -> int:
        return (2 * len(pains & set(r.pain_tags)) + len(goals & set(r.goal_tags))
                + (1 if stage in r.stage_fit else 0))

    candidates = [r for r in deps.ws.matrix.resources if r.id not in sent]
    return sorted(candidates, key=score, reverse=True)[:top]

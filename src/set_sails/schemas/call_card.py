from typing import Literal

from pydantic import BaseModel, Field


class CallCardSchema(BaseModel):
    call_type: Literal["strategy_call", "follow_up", "closing", "other"]
    outcome: Literal["completed", "deposit", "closed_won", "lost", "follow_up_needed"]
    goals: list[str] = Field(max_length=5)
    pains: list[str] = Field(max_length=5)
    objections: list[str] = Field(max_length=5)
    package_discussed: str
    pricing_finances: str
    budget_timeline: str
    commitments: list[str] = Field(max_length=5)
    next_call_booked: bool
    verbatim_quotes: list[str] = Field(max_length=3)
    summary_2_sentences: str

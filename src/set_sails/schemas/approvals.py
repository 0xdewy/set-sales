from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict


class ApprovalOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    action_type: str
    approver_role: str
    rep_slug: str
    lead_id: str | None
    status: str
    summary: str
    payload_json: dict
    decided_by: str | None
    decided_at: datetime | None
    execution_result_json: dict | None
    error_message: str | None
    snooze_until: datetime | None
    created_at: datetime


class DecideRequest(BaseModel):
    decision: Literal["approve", "reject", "snooze"]
    actor: str
    edited_body: str | None = None
    edited_subject: str | None = None

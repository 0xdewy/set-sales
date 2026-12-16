"""Webhook payload shapes. Fields not used by the engine are kept loosely in `data`."""

from typing import Any

from pydantic import BaseModel, ConfigDict


class CloseEvent(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str
    object_type: str
    action: str
    lead_id: str | None = None
    user_id: str | None = None
    data: dict[str, Any] = {}

    @property
    def name(self) -> str:
        return f"{self.object_type}.{self.action}"


class CloseWebhook(BaseModel):
    model_config = ConfigDict(extra="allow")

    subscription_id: str | None = None
    event: CloseEvent


class FathomInvitee(BaseModel):
    model_config = ConfigDict(extra="allow")

    name: str | None = None
    email: str | None = None
    is_external: bool = False


class FathomUser(BaseModel):
    model_config = ConfigDict(extra="allow")

    name: str | None = None
    email: str


class FathomMeeting(BaseModel):
    """Fathom "new meeting content ready" webhook body (also the /meetings list item)."""

    model_config = ConfigDict(extra="allow")

    recording_id: int | str
    url: str
    share_url: str | None = None
    title: str | None = None
    recording_start_time: str | None = None
    recording_end_time: str | None = None
    calendar_invitees: list[FathomInvitee] = []
    recorded_by: FathomUser
    transcript: list[dict[str, Any]] | None = None
    default_summary: dict[str, Any] | None = None
    crm_matches: dict[str, Any] | None = None

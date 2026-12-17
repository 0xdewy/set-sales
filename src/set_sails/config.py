"""Environment settings and validated loaders for the Git-tracked `workspace/` config."""

from __future__ import annotations

from functools import cached_property
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "sqlite+aiosqlite:///./data/set_sails.db"
    workspace_dir: Path = Path("./workspace")

    close_api_key: str = ""
    close_org_id: str = ""
    close_webhook_secret: str = ""
    close_read_only: bool = True

    fathom_api_key: str = ""
    fathom_webhook_secret: str = ""

    slack_bot_token: str = ""
    slack_signing_secret: str = ""
    slack_app_token: str = ""
    slack_ceo_channel_id: str = ""
    slack_pm_channel_id: str = ""

    llm_provider: Literal["openai", "anthropic", "deepseek"] = "openai"
    llm_base_url: str | None = None
    llm_model_closer: str = "gpt-4.1-mini"
    llm_model_pm: str = "gpt-4.1"
    llm_api_key: str = ""
    deepseek_api_key: str = ""

    @property
    def active_llm_key(self) -> str:
        return self.llm_api_key or self.deepseek_api_key

    @property
    def uses_deepseek(self) -> bool:
        return self.llm_provider == "deepseek" or (
            not self.llm_api_key and bool(self.deepseek_api_key)
        )

    admin_password: str = ""
    pilot_draft_only: bool = True


# --- workspace/reps/roster.yaml ---------------------------------------------


class Manager(BaseModel):
    slug: str
    name: str
    slack_user_id: str


class Rep(BaseModel):
    slug: str
    name: str
    email: str
    close_user_id: str
    slack_user_id: str
    timezone: str
    eod_hour_local: int
    voice_file: str
    pilot_draft_only: bool = False
    active: bool = True


class Roster(BaseModel):
    managers: list[Manager]
    reps: list[Rep]

    @property
    def manager_ids(self) -> set[str]:
        """Actors allowed to approve revenue events: manager Slack IDs and slugs (MCP)."""
        return {m.slack_user_id for m in self.managers} | {m.slug for m in self.managers}

    def rep(self, slug: str) -> Rep:
        for r in self.reps:
            if r.slug == slug:
                return r
        raise KeyError(f"unknown rep {slug!r}")

    def rep_by(self, **kw: str) -> Rep | None:
        for r in self.reps:
            if all(
                (str(getattr(r, k) or "").lower() == str(v or "").lower() if k == "email" else getattr(r, k) == v)
                for k, v in kw.items()
            ):
                return r
        return None


# --- workspace/playbooks/workflows.yaml -------------------------------------


class PostCallCfg(BaseModel):
    fathom_grace_minutes: int
    meeting_poll_interval_seconds: int
    prompt_expiry_hours: int


class WarmupBucket(BaseModel):
    code: str
    touch_offsets_hours_before_call: list[int]


class Bucket(BaseModel):
    code: str
    duration_days: int
    touch_offsets_days: list[int]


class Buckets(BaseModel):
    booked_warmup: WarmupBucket
    ten_day: Bucket
    one_month: Bucket
    three_month: Bucket


class NoShowCfg(BaseModel):
    buckets: Buckets


class DepositCfg(BaseModel):
    create_next_day_onboarding_task: bool
    onboarding_task_text: str
    remind_closer_in_slack: bool


class CustomFields(BaseModel):
    follow_up_bucket: str
    follow_up_date: str
    no_show_count: str


class ReportingCfg(BaseModel):
    ceo_brief_hour_utc: int


class Workflows(BaseModel):
    post_call: PostCallCfg
    no_show: NoShowCfg
    deposit: DepositCfg
    close_custom_fields: CustomFields
    close_opportunity_statuses: dict[str, str]
    close_custom_activity_types: dict[str, str]
    reporting: ReportingCfg


# --- workspace/playbooks/commissions.yaml -----------------------------------


class Tier(BaseModel):
    min_cents: int
    max_cents: int | None
    rate_percent: float


class DepositRule(BaseModel):
    rate_percent: float
    payout_status: str


class ClosedWonRule(BaseModel):
    tiers: list[Tier]
    setter_split_percent: float
    split_mode: Literal["additive", "deducted"]


class CommissionRules(BaseModel):
    deposit: DepositRule
    closed_won: ClosedWonRule


class Commissions(BaseModel):
    version: str
    currency: str
    basis: Literal["cash_collected", "contract_value"] = "cash_collected"
    rules: CommissionRules


# --- workspace/resources/matrix.yaml ----------------------------------------


class Resource(BaseModel):
    id: str
    title: str
    url: str
    format: str
    pain_tags: list[str]
    goal_tags: list[str]
    stage_fit: list[str]
    pitch_angle: str


class Matrix(BaseModel):
    resources: list[Resource]


class Workspace:
    """Read-only view of `workspace/`. The server never writes here."""

    def __init__(self, root: Path):
        self.root = Path(root)

    def _yaml(self, rel: str) -> dict:
        return yaml.safe_load((self.root / rel).read_text())

    def text(self, rel: str) -> str:
        return (self.root / rel).read_text()

    @cached_property
    def roster(self) -> Roster:
        return Roster.model_validate(self._yaml("reps/roster.yaml"))

    @cached_property
    def workflows(self) -> Workflows:
        return Workflows.model_validate(self._yaml("playbooks/workflows.yaml"))

    @cached_property
    def commissions(self) -> Commissions:
        return Commissions.model_validate(self._yaml("playbooks/commissions.yaml"))

    @cached_property
    def matrix(self) -> Matrix:
        return Matrix.model_validate(self._yaml("resources/matrix.yaml"))

    def reload(self) -> None:
        for name in ("roster", "workflows", "commissions", "matrix"):
            self.__dict__.pop(name, None)

    def validate(self) -> None:
        for name in ("roster", "workflows", "commissions", "matrix"):
            getattr(self, name)

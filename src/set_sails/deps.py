"""Injected dependencies. Production wires HTTP clients; tests inject fakes."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from sqlalchemy.ext.asyncio import async_sessionmaker

from set_sails.config import Settings, Workspace
from set_sails.integrations.close_client import CloseClient
from set_sails.integrations.fathom_client import FathomClient
from set_sails.integrations.llm_client import LLMClient


class TrackerExporter(Protocol):
    """Hook for management's closer/commission tracker once the target tool is confirmed."""

    async def export(self, payout: dict) -> None: ...


class NullTrackerExporter:
    async def export(self, payout: dict) -> None:
        return None


@dataclass
class Deps:
    settings: Settings
    ws: Workspace
    sessions: async_sessionmaker
    close: CloseClient
    fathom: FathomClient
    llm: LLMClient
    slack: Any  # slack_sdk AsyncWebClient (chat_postMessage, chat_update, chat_scheduleMessage, views_open)
    tracker: TrackerExporter = field(default_factory=NullTrackerExporter)

    @property
    def slack_ready(self) -> bool:
        return bool(self.settings.slack_bot_token.removeprefix("xoxb-"))

    @property
    def close_ready(self) -> bool:
        from set_sails.integrations.close_client import HttpCloseClient

        return bool(self.settings.close_api_key) or not isinstance(self.close, HttpCloseClient)

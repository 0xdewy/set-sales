"""Injected dependencies. Production wires HTTP clients; tests inject fakes."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from sqlalchemy.ext.asyncio import async_sessionmaker

from sales_ai.config import Settings, Workspace
from sales_ai.integrations.close_client import CloseClient
from sales_ai.integrations.fathom_client import FathomClient
from sales_ai.integrations.llm_client import LLMClient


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

"""Provider-neutral JSON completion. Model tier is chosen by the caller."""

from __future__ import annotations

import json
from typing import Protocol

from set_sails.config import Settings


class LLMClient(Protocol):
    async def complete_json(self, model: str, system: str, user: str, max_tokens: int = 1500) -> dict:
        ...


def _parse(text: str) -> dict:
    text = text.strip().removeprefix("```json").removeprefix("```").removesuffix("```")
    return json.loads(text)


class OpenAILLMClient:
    def __init__(self, api_key: str, base_url: str | None = None):
        from openai import AsyncOpenAI

        self.client = AsyncOpenAI(api_key=api_key, base_url=base_url or None)

    async def complete_json(self, model: str, system: str, user: str, max_tokens: int = 1500) -> dict:
        resp = await self.client.chat.completions.create(
            model=model, max_tokens=max_tokens, response_format={"type": "json_object"},
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
        )
        return _parse(resp.choices[0].message.content or "{}")


class AnthropicLLMClient:
    def __init__(self, api_key: str):
        from anthropic import AsyncAnthropic

        self.client = AsyncAnthropic(api_key=api_key)

    async def complete_json(self, model: str, system: str, user: str, max_tokens: int = 1500) -> dict:
        resp = await self.client.messages.create(
            model=model, max_tokens=max_tokens, system=system,
            messages=[{"role": "user", "content": user}],
        )
        return _parse("".join(b.text for b in resp.content if b.type == "text"))


DEEPSEEK_BASE_URL = "https://api.deepseek.com/v1"
DEEPSEEK_DEFAULT_MODEL = "deepseek-flash"


def make_llm_client(settings: Settings) -> LLMClient:
    if settings.llm_provider == "anthropic":
        return AnthropicLLMClient(settings.llm_api_key)
    if settings.uses_deepseek:
        return OpenAILLMClient(
            settings.deepseek_api_key or settings.llm_api_key,
            base_url=settings.llm_base_url or DEEPSEEK_BASE_URL,
        )
    return OpenAILLMClient(settings.llm_api_key, base_url=settings.llm_base_url)


def resolve_model(settings: Settings, configured_model: str) -> str:
    """Map OpenAI default model names to DeepSeek when auto-routing via DEEPSEEK_API_KEY."""
    if settings.uses_deepseek and configured_model.startswith(("gpt-", "o1", "o3")):
        return DEEPSEEK_DEFAULT_MODEL
    return configured_model

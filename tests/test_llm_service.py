import json
from typing import Any

import pytest

from app.config import Settings
from app.exceptions import LLMUnavailableError
from app.services.llm_service import (
    ANALYSIS_SCHEMA,
    Completion,
    LLMProvider,
    LLMService,
    Message,
    ProviderError,
    parse_analysis,
)
from tests.factories import sample_analysis

VALID = json.dumps(sample_analysis())


def settings(**overrides: Any) -> Settings:
    return Settings(_env_file=None, llm_max_retries=2, **overrides)  # type: ignore[call-arg]


class ScriptedProvider(LLMProvider):
    """Returns (or raises) the scripted replies in order."""

    name = "scripted"

    def __init__(self, replies: list[str | Exception], label: str = "scripted") -> None:
        super().__init__(model=f"{label}-model", api_key="test", settings=settings())
        self.name = label  # type: ignore[misc]
        self.replies = list(replies)
        self.calls: list[list[Message]] = []

    async def complete(
        self, system: str, messages: list[Message], schema: dict[str, Any], schema_name: str
    ) -> Completion:
        self.calls.append(list(messages))
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return Completion(text=reply, tokens_in=1000, tokens_out=500)


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    async def instant(_: float) -> None:
        return None

    monkeypatch.setattr("app.services.llm_service.asyncio.sleep", instant)


async def test_valid_reply_is_returned_with_usage() -> None:
    provider = ScriptedProvider([VALID])
    result = await LLMService(settings(), [provider]).analyse("https://acme.test/", "content")

    assert result.analysis.brand.name == "Acme Plumbing"
    assert (result.usage.provider, result.usage.calls) == ("scripted", 1)
    assert (result.usage.tokens_in, result.usage.tokens_out) == (1000, 500)
    assert "<website_content>\ncontent\n</website_content>" in provider.calls[0][0].text


async def test_invalid_reply_gets_one_repair_attempt_with_errors() -> None:
    broken = sample_analysis()
    broken["seo_improvements"]["recommended_title"] = "x" * 90
    provider = ScriptedProvider([json.dumps(broken), VALID])

    result = await LLMService(settings(), [provider]).analyse("https://acme.test/", "content")

    assert result.usage.calls == 2
    repair_turn = provider.calls[1]
    assert [message.role for message in repair_turn] == ["user", "assistant", "user"]
    assert "seo_improvements.recommended_title" in repair_turn[2].text


async def test_falls_back_after_failed_repair() -> None:
    primary = ScriptedProvider(["not json", "{}"], label="primary")
    fallback = ScriptedProvider([VALID], label="fallback")

    result = await LLMService(settings(), [primary, fallback]).analyse("https://acme.test/", "c")

    assert result.usage.provider == "fallback"
    assert result.usage.calls == 3
    assert result.usage.tokens_in == 3000  # usage from failed attempts is still counted
    assert len(result.usage.failures) == 1


async def test_retryable_errors_are_retried() -> None:
    provider = ScriptedProvider(
        [ProviderError("rate limited", retryable=True, retry_after=1), VALID]
    )
    result = await LLMService(settings(), [provider]).analyse("https://acme.test/", "c")
    assert result.usage.calls == 2


async def test_non_retryable_error_moves_to_fallback() -> None:
    primary = ScriptedProvider([ProviderError("bad key", retryable=False)], label="primary")
    fallback = ScriptedProvider([VALID], label="fallback")
    result = await LLMService(settings(), [primary, fallback]).analyse("https://acme.test/", "c")
    assert len(primary.calls) == 1
    assert result.usage.provider == "fallback"


async def test_all_providers_failing_raises_unavailable() -> None:
    error = ProviderError("server error", retryable=True)
    provider = ScriptedProvider([error, error, error])
    with pytest.raises(LLMUnavailableError):
        await LLMService(settings(), [provider]).analyse("https://acme.test/", "c")
    assert len(provider.calls) == 3


async def test_no_configured_provider() -> None:
    service = LLMService.from_settings(settings())
    assert service.configured_providers == []
    with pytest.raises(LLMUnavailableError, match="No LLM provider"):
        await service.analyse("https://acme.test/", "c")


def test_providers_built_from_available_keys() -> None:
    service = LLMService.from_settings(settings(openai_api_key="sk-test"))
    assert service.configured_providers == ["openai:gpt-6-luna"]


def test_fenced_json_is_accepted() -> None:
    assert parse_analysis(f"```json\n{VALID}\n```").brand.name == "Acme Plumbing"


def test_response_schema_is_strict() -> None:
    def check(node: Any) -> None:
        if isinstance(node, dict):
            if node.get("type") == "object":
                assert node["additionalProperties"] is False
                assert node["required"] == list(node["properties"])
            for key, value in node.items():
                assert key not in {"$ref", "$defs", "maxLength", "default"}
                check(value)
        elif isinstance(node, list):
            for item in node:
                check(item)

    check(ANALYSIS_SCHEMA)
    # Field names that collide with JSON Schema keywords must survive the clean-up.
    supporting = ANALYSIS_SCHEMA["properties"]["seo_improvements"]["properties"]["supporting_content"]
    assert set(supporting["items"]["properties"]) == {"type", "title", "reason"}

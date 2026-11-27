import asyncio
import copy
import logging
import random
import re
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, ClassVar, Literal

from pydantic import BaseModel, ValidationError

from app.config import Settings
from app.exceptions import LLMUnavailableError
from app.prompts import ANALYSIS_PROMPT, REPAIR_PROMPT, SYSTEM_PROMPT
from app.schemas import LLMAnalysis

logger = logging.getLogger(__name__)

RETRYABLE_STATUSES = {408, 409, 429, 500, 502, 503, 504}
# Constraints that strict structured-output modes reject or handle inconsistently.
# They stay enforced by Pydantic after the reply comes back.
UNSUPPORTED_SCHEMA_KEYS = {"title", "default", "examples", "minLength", "maxLength", "minItems", "maxItems"}


@dataclass(frozen=True)
class Message:
    role: Literal["user", "assistant"]
    text: str


@dataclass(frozen=True)
class Completion:
    text: str
    tokens_in: int
    tokens_out: int


class ProviderError(Exception):
    def __init__(self, message: str, *, retryable: bool, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retryable = retryable
        self.retry_after = retry_after


class OutputValidationError(Exception):
    pass


class LLMProvider(ABC):
    """One LLM vendor. Implementations translate SDK errors into ProviderError."""

    name: ClassVar[str]

    def __init__(self, model: str, api_key: str, settings: Settings) -> None:
        self.model = model
        self.settings = settings

    @abstractmethod
    async def complete(
        self, system: str, messages: list[Message], schema: dict[str, Any], schema_name: str
    ) -> Completion: ...


def _is_transient(exc: Exception) -> bool:
    name = type(exc).__name__.lower()
    return any(word in name for word in ("timeout", "connect", "network", "remoteprotocol"))


def _retry_after(headers: Any) -> float | None:
    try:
        value = headers.get("retry-after") if headers is not None else None
        return float(value) if value else None
    except (TypeError, ValueError):
        return None


class GeminiProvider(LLMProvider):
    name = "gemini"

    def __init__(self, model: str, api_key: str, settings: Settings) -> None:
        super().__init__(model, api_key, settings)
        from google import genai
        from google.genai import types

        self._types = types
        self._client = genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(timeout=int(settings.llm_timeout_seconds * 1000)),
        )

    async def complete(
        self, system: str, messages: list[Message], schema: dict[str, Any], schema_name: str
    ) -> Completion:
        from google.genai import errors

        types = self._types
        contents = [
            types.Content(
                role="model" if message.role == "assistant" else "user",
                parts=[types.Part(text=message.text)],
            )
            for message in messages
        ]
        config = types.GenerateContentConfig(
            system_instruction=system,
            temperature=self.settings.llm_temperature,
            max_output_tokens=self.settings.llm_max_output_tokens,
            response_mime_type="application/json",
            response_json_schema=schema,
            thinking_config=types.ThinkingConfig(
                thinking_level=types.ThinkingLevel(self.settings.llm_reasoning_effort.upper())
            ),
        )
        try:
            response = await self._client.aio.models.generate_content(
                model=self.model, contents=contents, config=config
            )
        except errors.APIError as exc:
            retry_after = _retry_after(getattr(getattr(exc, "response", None), "headers", None))
            raise ProviderError(
                f"Gemini API error {exc.code}: {exc.message}",
                retryable=exc.code in RETRYABLE_STATUSES,
                retry_after=retry_after,
            ) from exc
        except Exception as exc:
            raise ProviderError(f"Gemini request failed: {exc!r}", retryable=_is_transient(exc)) from exc

        usage = response.usage_metadata
        tokens_in = (usage.prompt_token_count or 0) if usage else 0
        # Thinking tokens are billed as output.
        tokens_out = ((usage.candidates_token_count or 0) + (usage.thoughts_token_count or 0)) if usage else 0
        text = response.text or ""
        if not text:
            reason = response.candidates[0].finish_reason if response.candidates else "no candidates"
            raise ProviderError(f"Gemini returned no text (finish reason: {reason}).", retryable=False)
        return Completion(text=text, tokens_in=tokens_in, tokens_out=tokens_out)


class OpenAIProvider(LLMProvider):
    name = "openai"

    def __init__(self, model: str, api_key: str, settings: Settings) -> None:
        super().__init__(model, api_key, settings)
        from openai import AsyncOpenAI

        # Retries are handled by LLMService so both providers behave the same way.
        self._client = AsyncOpenAI(
            api_key=api_key, timeout=settings.llm_timeout_seconds, max_retries=0
        )

    async def complete(
        self, system: str, messages: list[Message], schema: dict[str, Any], schema_name: str
    ) -> Completion:
        import openai

        try:
            # Current OpenAI models are reasoning models, where reasoning effort replaces
            # temperature as the knob, so temperature is not sent here.
            response = await self._client.responses.create(
                model=self.model,
                instructions=system,
                input=[{"role": message.role, "content": message.text} for message in messages],
                text={
                    "format": {
                        "type": "json_schema",
                        "name": schema_name,
                        "schema": schema,
                        "strict": True,
                    }
                },
                reasoning={"effort": self.settings.llm_reasoning_effort},
                max_output_tokens=self.settings.llm_max_output_tokens,
            )
        except openai.APIStatusError as exc:
            raise ProviderError(
                f"OpenAI API error {exc.status_code}: {exc.message}",
                retryable=exc.status_code in RETRYABLE_STATUSES,
                retry_after=_retry_after(exc.response.headers),
            ) from exc
        except (openai.APITimeoutError, openai.APIConnectionError) as exc:
            raise ProviderError(f"OpenAI request failed: {exc!r}", retryable=True) from exc
        except Exception as exc:
            raise ProviderError(f"OpenAI request failed: {exc!r}", retryable=_is_transient(exc)) from exc

        usage = response.usage
        if response.status == "incomplete":
            logger.warning("openai response incomplete", extra={"details": str(response.incomplete_details)})
        return Completion(
            text=response.output_text or "",
            tokens_in=usage.input_tokens if usage else 0,
            tokens_out=usage.output_tokens if usage else 0,
        )


PROVIDERS: dict[str, type[LLMProvider]] = {
    GeminiProvider.name: GeminiProvider,
    OpenAIProvider.name: OpenAIProvider,
}


def build_response_schema(model: type[BaseModel]) -> dict[str, Any]:
    """Pydantic JSON schema reshaped for strict structured-output modes.

    $refs are inlined, every object is closed and lists all of its properties as
    required, and unsupported keywords are dropped.
    """
    schema = model.model_json_schema()
    definitions = schema.pop("$defs", {})

    def walk(node: Any, *, is_properties: bool = False) -> Any:
        if isinstance(node, list):
            return [walk(item) for item in node]
        if not isinstance(node, dict):
            return node
        if is_properties:
            return {name: walk(value) for name, value in node.items()}
        if "$ref" in node:
            resolved = walk(copy.deepcopy(definitions[node["$ref"].split("/")[-1]]))
            siblings = walk({k: v for k, v in node.items() if k != "$ref"})
            return {**resolved, **siblings}
        if isinstance(node.get("allOf"), list) and len(node["allOf"]) == 1:
            merged = {**node["allOf"][0], **{k: v for k, v in node.items() if k != "allOf"}}
            return walk(merged)

        result = {
            key: walk(value, is_properties=key == "properties")
            for key, value in node.items()
            if key not in UNSUPPORTED_SCHEMA_KEYS
        }
        if result.get("type") == "object" and "properties" in result:
            result["additionalProperties"] = False
            result["required"] = list(result["properties"])
        return result

    return walk(schema)


ANALYSIS_SCHEMA = build_response_schema(LLMAnalysis)


@dataclass
class LLMUsage:
    provider: str = ""
    model: str = ""
    tokens_in: int = 0
    tokens_out: int = 0
    latency_ms: int = 0
    calls: int = 0
    failures: list[str] = field(default_factory=list)


@dataclass
class AnalysisResult:
    analysis: LLMAnalysis
    usage: LLMUsage


def parse_analysis(text: str) -> LLMAnalysis:
    cleaned = text.strip()
    fenced = re.match(r"^```(?:json)?\s*(.*?)\s*```$", cleaned, re.S)
    if fenced:
        cleaned = fenced.group(1)
    return LLMAnalysis.model_validate_json(cleaned)


def describe_validation_error(exc: ValidationError, limit: int = 15) -> str:
    lines = []
    for error in exc.errors()[:limit]:
        location = ".".join(str(part) for part in error["loc"]) or "(root)"
        lines.append(f"- {location}: {error['msg']}")
    if exc.error_count() > limit:
        lines.append(f"- ...and {exc.error_count() - limit} more")
    return "\n".join(lines)


class LLMService:
    def __init__(self, settings: Settings, providers: list[LLMProvider]) -> None:
        self._settings = settings
        self._providers = providers

    @classmethod
    def from_settings(cls, settings: Settings) -> "LLMService":
        keys = {
            "gemini": settings.gemini_api_key,
            "openai": settings.openai_api_key,
        }
        chain = [(settings.llm_provider, settings.llm_model)]
        if settings.fallback_provider:
            chain.append((settings.fallback_provider, settings.fallback_model))

        providers: list[LLMProvider] = []
        for name, model in dict.fromkeys(chain):
            key = keys.get(name)
            if key is None:
                logger.warning("llm provider skipped: no API key", extra={"provider": name})
                continue
            providers.append(PROVIDERS[name](model, key.get_secret_value(), settings))
        return cls(settings, providers)

    @property
    def configured_providers(self) -> list[str]:
        return [f"{provider.name}:{provider.model}" for provider in self._providers]

    def ensure_available(self) -> None:
        if not self._providers:
            raise LLMUnavailableError(
                "No LLM provider is configured. Set GEMINI_API_KEY or OPENAI_API_KEY."
            )

    async def analyse(self, url: str, content: str) -> AnalysisResult:
        self.ensure_available()
        usage = LLMUsage()
        prompt = ANALYSIS_PROMPT.format(url=url, content=content)
        for provider in self._providers:
            try:
                analysis = await self._analyse_with(provider, prompt, usage)
            except (ProviderError, OutputValidationError) as exc:
                usage.failures.append(f"{provider.name}: {exc}")
                logger.warning(
                    "llm provider failed",
                    extra={"provider": provider.name, "model": provider.model, "error": str(exc)},
                )
                continue
            usage.provider, usage.model = provider.name, provider.model
            return AnalysisResult(analysis=analysis, usage=usage)

        error = LLMUnavailableError(
            "The analysis service could not produce a valid result. Please try again shortly."
        )
        error.details = usage.failures  # for logs and benchmarks; never sent to clients
        raise error

    async def _analyse_with(self, provider: LLMProvider, prompt: str, usage: LLMUsage) -> LLMAnalysis:
        messages = [Message("user", prompt)]
        # The first reply plus one repair attempt that feeds the validation errors back.
        for attempt in range(2):
            completion = await self._complete_with_retries(provider, messages, usage)
            try:
                return parse_analysis(completion.text)
            except ValidationError as exc:
                problems = describe_validation_error(exc)
            logger.info(
                "llm output failed validation",
                extra={"provider": provider.name, "attempt": attempt + 1, "problems": problems},
            )
            messages = [
                *messages,
                Message("assistant", completion.text or "{}"),
                Message("user", REPAIR_PROMPT.format(errors=problems)),
            ]
        raise OutputValidationError("output failed validation after a repair attempt")

    async def _complete_with_retries(
        self, provider: LLMProvider, messages: list[Message], usage: LLMUsage
    ) -> Completion:
        max_retries = self._settings.llm_max_retries
        for attempt in range(max_retries + 1):
            started = time.perf_counter()
            try:
                async with asyncio.timeout(self._settings.llm_timeout_seconds):
                    completion = await provider.complete(
                        SYSTEM_PROMPT, messages, ANALYSIS_SCHEMA, "website_analysis"
                    )
            except TimeoutError as exc:
                error = ProviderError(f"{provider.name} timed out", retryable=True)
                error.__cause__ = exc
            except ProviderError as exc:
                error = exc
            else:
                usage.calls += 1
                usage.latency_ms += int((time.perf_counter() - started) * 1000)
                usage.tokens_in += completion.tokens_in
                usage.tokens_out += completion.tokens_out
                return completion

            usage.calls += 1
            usage.latency_ms += int((time.perf_counter() - started) * 1000)
            if not error.retryable or attempt == max_retries:
                raise error
            delay = error.retry_after or min(2**attempt, 8) + random.uniform(0, 0.5)
            logger.info(
                "retrying llm call",
                extra={"provider": provider.name, "attempt": attempt + 1, "delay_s": round(delay, 2)},
            )
            await asyncio.sleep(min(delay, 20))
        raise AssertionError("unreachable")

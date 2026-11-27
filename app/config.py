from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

ProviderName = Literal["gemini", "openai"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
    )

    llm_provider: ProviderName = "gemini"
    llm_model: str = "gemini-3.5-flash-lite"
    fallback_provider: ProviderName | None = "openai"
    fallback_model: str = "gpt-6-luna"

    gemini_api_key: SecretStr | None = None
    openai_api_key: SecretStr | None = None

    llm_temperature: float = Field(0.2, ge=0, le=2)
    llm_timeout_seconds: float = Field(60, gt=0)
    llm_max_retries: int = Field(2, ge=0, le=5)
    llm_max_output_tokens: int = Field(8000, ge=1000)
    llm_reasoning_effort: Literal["low", "medium", "high"] = "low"

    fetch_timeout_seconds: float = Field(10, gt=0)
    fetch_max_bytes: int = Field(2_000_000, gt=0)
    fetch_max_redirects: int = Field(5, ge=0, le=10)
    fetch_extra_pages: int = Field(3, ge=0, le=3)
    fetch_user_agent: str = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/140.0 Safari/537.36 LinkAnalysisBot/1.0"
    )
    content_char_budget: int = Field(16_000, ge=2_000)
    allow_nonstandard_ports: bool = False

    cache_ttl_seconds: int = Field(3600, ge=0)
    cache_max_entries: int = Field(256, ge=1)
    cors_origins: str = "*"
    log_level: str = "INFO"

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()

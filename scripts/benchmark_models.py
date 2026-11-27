"""Run real websites through each configured LLM and record what actually happens.

Each site is fetched once and the same extracted content is sent to every model, so the
comparison is fair. For each run it records latency, token usage reported by the API,
cost computed from list prices, whether the output passed schema validation, and two
cheap grounding checks. It does not score insight quality; that still needs a human read.

Usage:
    python -m scripts.benchmark_models
    python -m scripts.benchmark_models --models gemini:gemini-3.5-flash-lite openai:gpt-6-luna
    python -m scripts.benchmark_models --sites https://example.com --repeats 2
"""

import argparse
import asyncio
import json
import re
import statistics
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.config import Settings
from app.exceptions import AppError
from app.schemas import LLMAnalysis
from app.services.llm_service import PROVIDERS, LLMService
from app.services.website_extractor import ExtractedSite, WebsiteExtractor
from app.utils.http_client import build_http_client

DEFAULT_SITES = [
    "https://www.python.org",  # non-profit / open source
    "https://basecamp.com",  # established SaaS
    "https://plausible.io",  # small SaaS
    "https://www.pizzeriadelfina.com",  # local restaurant group
    "https://www.tartinebakery.com",  # local bakery
]

DEFAULT_MODELS = [
    "gemini:gemini-3.5-flash-lite",
    "gemini:gemini-3.8-flash",
    "openai:gpt-6-luna",
    "openai:gpt-6.1-terra",
]

# USD per 1M tokens, standard tier, from the providers' pricing pages (checked 2026-11-27).
PRICES: dict[str, tuple[float, float]] = {
    "gemini-3.5-flash-lite": (0.30, 2.50),
    "gemini-3.8-flash": (0.75, 3.75),  # introductory rate until 2026-12-31, then 1.50 / 7.50
    "gemini-4-hydrogen": (1.50, 7.50),
    "gpt-6-luna": (0.10, 0.50),
    "gpt-6.1-terra": (1.00, 5.00),
    "gpt-6.1-sol": (2.00, 10.00),
}

RESULTS_PATH = Path("docs/benchmark_results.json")


def cost_usd(model: str, tokens_in: int, tokens_out: int) -> float | None:
    price = PRICES.get(model)
    if price is None:
        return None
    return round((tokens_in * price[0] + tokens_out * price[1]) / 1_000_000, 6)


def grounding_checks(analysis: LLMAnalysis, site_text: str) -> dict[str, Any]:
    """Proxy checks only: does the output refer to things that are really on the site?"""
    text = site_text.lower()

    def appears(phrase: str) -> bool:
        words = [w for w in re.findall(r"[a-z0-9]+", phrase.lower()) if len(w) > 3]
        if not words:
            return phrase.lower() in text
        return sum(word in text for word in words) / len(words) >= 0.5

    claimed = [s for s in analysis.top_services if s.source == "website_content"]
    return {
        "brand_name_on_site": analysis.brand.name.lower() in text,
        "services_claimed_from_site": len(claimed),
        "claimed_services_found_in_text": sum(appears(s.name) for s in claimed),
        "competitors": len(analysis.competitor_analysis.competitors),
        "title_length": len(analysis.seo_improvements.recommended_title),
        "meta_description_length": len(analysis.seo_improvements.meta_description),
    }


async def run_one(
    settings: Settings, provider_name: str, model: str, site: ExtractedSite, key: str
) -> dict[str, Any]:
    provider = PROVIDERS[provider_name](model, key, settings)
    service = LLMService(settings, [provider])
    content = site.to_prompt_text(settings.content_char_budget)
    record: dict[str, Any] = {"site": site.url, "provider": provider_name, "model": model}
    try:
        result = await service.analyse(site.url, content)
    except AppError as exc:
        record.update(valid=False, error="; ".join(exc.details) or exc.message)
        return record
    usage = result.usage
    record.update(
        valid=True,
        latency_ms=usage.latency_ms,
        llm_calls=usage.calls,
        repaired=usage.calls > 1,
        tokens_in=usage.tokens_in,
        tokens_out=usage.tokens_out,
        cost_usd=cost_usd(model, usage.tokens_in, usage.tokens_out),
        grounding=grounding_checks(result.analysis, site.searchable_text),
        brand=result.analysis.brand.name,
        output=result.analysis.model_dump(),
    )
    return record


def summarise(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    summary = []
    for model in dict.fromkeys(r["model"] for r in records):
        runs = [r for r in records if r["model"] == model]
        ok = [r for r in runs if r["valid"]]
        row: dict[str, Any] = {
            "model": model,
            "runs": len(runs),
            "valid": len(ok),
            "first_try_valid": sum(not r["repaired"] for r in ok),
        }
        if ok:
            row.update(
                median_latency_ms=int(statistics.median(r["latency_ms"] for r in ok)),
                max_latency_ms=max(r["latency_ms"] for r in ok),
                avg_tokens_in=int(statistics.mean(r["tokens_in"] for r in ok)),
                avg_tokens_out=int(statistics.mean(r["tokens_out"] for r in ok)),
            )
            costs = [r["cost_usd"] for r in ok if r["cost_usd"] is not None]
            if costs:
                row["avg_cost_usd"] = round(statistics.mean(costs), 5)
        summary.append(row)
    return summary


def print_table(summary: list[dict[str, Any]]) -> None:
    print("\n| Model | Valid | First-try valid | Median latency | Avg tokens in / out | Avg cost |")
    print("|---|---|---|---|---|---|")
    for row in summary:
        latency = f"{row['median_latency_ms'] / 1000:.1f} s" if "median_latency_ms" in row else "-"
        tokens = f"{row['avg_tokens_in']:,} / {row['avg_tokens_out']:,}" if "avg_tokens_in" in row else "-"
        cost = f"${row['avg_cost_usd']:.4f}" if "avg_cost_usd" in row else "-"
        print(
            f"| {row['model']} | {row['valid']}/{row['runs']} | {row['first_try_valid']} "
            f"| {latency} | {tokens} | {cost} |"
        )


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--sites", nargs="+", default=DEFAULT_SITES)
    parser.add_argument("--models", nargs="+", default=DEFAULT_MODELS, help="provider:model pairs")
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--output", type=Path, default=RESULTS_PATH)
    args = parser.parse_args()

    settings = Settings(llm_max_retries=1)
    keys = {"gemini": settings.gemini_api_key, "openai": settings.openai_api_key}
    targets = []
    for item in args.models:
        provider_name, _, model = item.partition(":")
        if provider_name not in PROVIDERS or not model:
            parser.error(f"unknown model spec '{item}', expected provider:model")
        if keys.get(provider_name) is None:
            print(f"skipping {item}: no API key for {provider_name}")
            continue
        targets.append((provider_name, model, keys[provider_name].get_secret_value()))  # type: ignore[union-attr]
    if not targets:
        print("No API keys found. Set GEMINI_API_KEY and/or OPENAI_API_KEY in .env.")
        return 1

    sites: list[ExtractedSite] = []
    async with build_http_client(
        user_agent=settings.fetch_user_agent, timeout_seconds=settings.fetch_timeout_seconds
    ) as client:
        extractor = WebsiteExtractor(client, settings)
        for url in args.sites:
            try:
                sites.append(await extractor.extract(url))
                print(f"extracted {url}")
            except AppError as exc:
                print(f"skipping {url}: {exc.message}")

    records: list[dict[str, Any]] = []
    for site in sites:
        for provider_name, model, key in targets:
            for _ in range(args.repeats):
                record = await run_one(settings, provider_name, model, site, key)
                status = "ok" if record["valid"] else f"FAILED ({record.get('error')})"
                print(f"{model:24} {site.url:40} {record.get('latency_ms', '-')} ms  {status}")
                records.append(record)

    summary = summarise(records)
    print_table(summary)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(
            {
                "run_at": datetime.now(UTC).isoformat(timespec="seconds"),
                "prices_usd_per_million": {m: PRICES.get(m) for _, m, _ in targets},
                "settings": {
                    "content_char_budget": settings.content_char_budget,
                    "reasoning_effort": settings.llm_reasoning_effort,
                    "temperature": settings.llm_temperature,
                },
                "summary": summary,
                "runs": records,
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    print(f"\nSaved {len(records)} runs to {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

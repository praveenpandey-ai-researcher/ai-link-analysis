import logging
from urllib.parse import urlsplit

from app.config import Settings
from app.schemas import AnalysisSections, LinkAnalysisResponse, ResponseMeta
from app.services.competitor_service import refine_competitors
from app.services.llm_service import LLMService
from app.services.website_extractor import WebsiteExtractor
from app.utils.cache import TTLCache
from app.utils.validators import DEFAULT_PORTS, normalise_url, resolve_public_addresses

logger = logging.getLogger(__name__)


class LinkAnalysisService:
    """validate -> extract -> analyse -> post-process, with caching by normalised URL."""

    def __init__(
        self,
        settings: Settings,
        extractor: WebsiteExtractor,
        llm: LLMService,
        cache: TTLCache[LinkAnalysisResponse],
    ) -> None:
        self._settings = settings
        self._extractor = extractor
        self._llm = llm
        self._cache = cache

    async def analyse(self, raw_url: str) -> LinkAnalysisResponse:
        url = normalise_url(raw_url, allow_nonstandard_ports=self._settings.allow_nonstandard_ports)
        # Cheap checks first, in a fixed order: a restricted address is always reported as
        # such, and a missing LLM fails before the site is fetched.
        parts = urlsplit(url)
        await resolve_public_addresses(parts.hostname or "", parts.port or DEFAULT_PORTS[parts.scheme])
        self._llm.ensure_available()
        response, reused = await self._cache.get_or_create(url, lambda: self._run(url))
        if reused:
            logger.info("served from cache", extra={"url": url})
            return response.model_copy(update={"meta": response.meta.model_copy(update={"cached": True})})
        return response

    async def _run(self, url: str) -> LinkAnalysisResponse:
        site =await self._extractor.extract(url)
        content = site.to_prompt_text(self._settings.content_char_budget)
        result = await self._llm.analyse(site.url, content)
        analysis, usage = result.analysis, result.usage

        competitors = refine_competitors(
            analysis.competitor_analysis.competitors,
            brand_name=analysis.brand.name,
            site_url=site.url,
            site_text=site.searchable_text,
        )
        sections = AnalysisSections(
            competitor_analysis=analysis.competitor_analysis.model_copy(
                update={"competitors": competitors}
            ),
            target_search_queries=analysis.target_search_queries,
            seo_improvements=analysis.seo_improvements,
            top_services=analysis.top_services,
            target_audience=analysis.target_audience,
        )
        logger.info(
            "analysis complete",
            extra={
                "url": url,
                "provider": usage.provider,
                "model": usage.model,
                "tokens_in": usage.tokens_in,
                "tokens_out": usage.tokens_out,
                "latency_ms": usage.latency_ms,
                "llm_calls": usage.calls,
            },
        )
        return LinkAnalysisResponse(
            website=url,
            brand=analysis.brand,
            analysis=sections,
            meta=ResponseMeta(
                provider=usage.provider,
                model=usage.model,
                tokens_in=usage.tokens_in,
                tokens_out=usage.tokens_out,
                latency_ms=usage.latency_ms,
                llm_calls=usage.calls,
                cached=False,
                pages_analysed=site.page_urls,
                content_chars=len(content),
            ),
        )

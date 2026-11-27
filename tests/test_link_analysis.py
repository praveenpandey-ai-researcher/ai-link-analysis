import asyncio
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import httpx
import pytest
import respx

from app.main import create_app, get_analysis_service
from app.schemas import Competitor, SEARCH_VOLUME_NOTE
from app.services.analysis_service import LinkAnalysisService
from app.services.competitor_service import name_key, refine_competitors
from app.services.llm_service import LLMService, ProviderError
from app.services.website_extractor import WebsiteExtractor
from app.utils.cache import TTLCache
from app.utils.http_client import build_http_client
from tests.factories import ScriptedProvider, sample_analysis, test_settings

SITE = "https://acmeplumbing.co.uk/"
HTML = {"content-type": "text/html; charset=utf-8"}
HOME_PAGE = """<html lang="en"><head><title>Acme Plumbing | Leeds plumbers</title>
<meta name="description" content="Emergency plumbing and boiler repair across Leeds."></head>
<body><main><h1>Plumbing across Leeds</h1>
<p>We repair boilers and fit bathrooms for homeowners and landlords.</p>
<p>Unlike Pimlico Plumbers, we never charge a call-out fee.</p></main></body></html>"""


@dataclass
class Harness:
    client: httpx.AsyncClient
    provider: ScriptedProvider
    service: LinkAnalysisService


@pytest.fixture
async def harness() -> AsyncIterator[Harness]:
    settings = test_settings(fetch_extra_pages=0, llm_max_retries=0)
    provider = ScriptedProvider([])
    async with build_http_client(user_agent="test", timeout_seconds=5) as outbound:
        service = LinkAnalysisService(
            settings=settings,
            extractor=WebsiteExtractor(outbound, settings),
            llm=LLMService(settings, [provider]),
            cache=TTLCache(ttl_seconds=60, max_entries=10),
        )
        app = create_app(settings)
        app.dependency_overrides[get_analysis_service] = lambda: service
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield Harness(client=client, provider=provider, service=service)


def analysis_with_competitors() -> str:
    data = sample_analysis()
    competitors = data["competitor_analysis"]["competitors"]
    competitors.append(dict(competitors[0], name="Acme Plumbing Ltd"))  # the brand itself
    competitors.append(dict(competitors[0], name="Pimlico Plumbers Ltd."))  # duplicate
    for competitor in competitors:
        competitor["source"] = "website_content"  # the model claims everything is on the site
    return json.dumps(data)


@respx.mock
async def test_successful_analysis(harness: Harness) -> None:
    respx.get(SITE).respond(200, headers=HTML, text=HOME_PAGE)
    harness.provider.replies = [analysis_with_competitors()]

    response = await harness.client.post("/link-analysis", json={"url": "acmeplumbing.co.uk"})

    assert response.status_code == 200
    body = response.json()
    assert body["success"] is True
    assert body["website"] == SITE
    assert body["brand"]["name"] == "Acme Plumbing"
    analysis = body["analysis"]
    assert set(analysis) == {
        "competitor_analysis", "target_search_queries", "search_volume_note",
        "seo_improvements", "top_services", "target_audience",
    }
    assert analysis["search_volume_note"] == SEARCH_VOLUME_NOTE
    assert len(analysis["target_search_queries"]) == 5
    assert len(analysis["top_services"]) == 5

    competitors = analysis["competitor_analysis"]["competitors"]
    assert [c["name"] for c in competitors] == ["Pimlico Plumbers", "Dyno Plumbing", "HomeServe"]
    assert [c["source"] for c in competitors] == ["website_content", "ai_suggested", "ai_suggested"]
    assert competitors[2]["website"] == "https://homeserve.com/"

    meta = body["meta"]
    assert meta["cached"] is False
    assert (meta["provider"], meta["tokens_in"], meta["tokens_out"]) == ("scripted", 1000, 500)
    assert meta["pages_analysed"] == [SITE]
    assert response.headers["x-request-id"]

    prompt = harness.provider.calls[0][0].text
    assert "Emergency plumbing and boiler repair across Leeds." in prompt


@respx.mock
async def test_repeat_request_is_served_from_cache(harness: Harness) -> None:
    route = respx.get(SITE).respond(200, headers=HTML, text=HOME_PAGE)
    harness.provider.replies = [json.dumps(sample_analysis())]

    first = await harness.client.post("/link-analysis", json={"url": SITE})
    second = await harness.client.post("/link-analysis", json={"url": "HTTPS://AcmePlumbing.co.uk"})

    assert first.json()["meta"]["cached"] is False
    assert second.json()["meta"]["cached"] is True
    assert route.call_count == 1
    assert len(harness.provider.calls) == 1


@respx.mock
async def test_concurrent_requests_share_one_analysis(harness: Harness) -> None:
    route = respx.get(SITE).respond(200, headers=HTML, text=HOME_PAGE)
    harness.provider.replies = [json.dumps(sample_analysis())]

    responses = await asyncio.gather(
        *(harness.client.post("/link-analysis", json={"url": SITE}) for _ in range(3))
    )

    assert [r.status_code for r in responses] == [200, 200, 200]
    assert sorted(r.json()["meta"]["cached"] for r in responses) == [False, True, True]
    assert route.call_count == 1


@respx.mock
async def test_failures_are_not_cached(harness: Harness) -> None:
    route = respx.get(SITE).mock(
        side_effect=[httpx.Response(500, headers=HTML), httpx.Response(200, headers=HTML, text=HOME_PAGE)]
    )
    harness.provider.replies = [json.dumps(sample_analysis())]

    first = await harness.client.post("/link-analysis", json={"url": SITE})
    second = await harness.client.post("/link-analysis", json={"url": SITE})

    assert (first.status_code, second.status_code) == (502, 200)
    assert route.call_count == 2


@pytest.mark.parametrize(
    ("payload", "status", "code"),
    [
        ({"url": "ftp://example.com"}, 422, "invalid_url"),
        ({"url": "https://user:pw@example.com"}, 422, "invalid_url"),
        ({"url": "http://127.0.0.1/admin"}, 400, "blocked_address"),
        ({"url": "http://169.254.169.254/latest/meta-data"}, 400, "blocked_address"),
        ({"url": "https://internal.example.com"}, 400, "blocked_address"),
        ({"url": ""}, 422, "invalid_request"),
        ({}, 422, "invalid_request"),
    ],
)
async def test_invalid_input(
    harness: Harness, payload: dict[str, Any], status: int, code: str
) -> None:
    response = await harness.client.post("/link-analysis", json=payload)
    body = response.json()
    assert response.status_code == status
    assert body["success"] is False
    assert body["error"]["code"] == code
    assert body["request_id"] == response.headers["x-request-id"]
    assert harness.provider.calls == []


@respx.mock
@pytest.mark.parametrize(
    ("mock", "status", "code"),
    [
        ({"side_effect": httpx.ConnectError("refused")}, 502, "site_unreachable"),
        ({"side_effect": httpx.ReadTimeout("slow")}, 504, "site_timeout"),
        ({"return_value": httpx.Response(404, headers=HTML)}, 502, "site_error_status"),
        ({"return_value": httpx.Response(403, headers=HTML)}, 502, "site_blocked"),
        (
            {"return_value": httpx.Response(200, headers={"content-type": "application/pdf"})},
            422,
            "unsupported_content",
        ),
        (
            {"return_value": httpx.Response(200, headers=HTML, text="<html><body></body></html>")},
            422,
            "empty_page",
        ),
    ],
)
async def test_site_errors(harness: Harness, mock: dict[str, Any], status: int, code: str) -> None:
    respx.get(SITE).mock(**mock)
    response = await harness.client.post("/link-analysis", json={"url": SITE})
    assert response.status_code == status
    assert response.json()["error"]["code"] == code


@respx.mock
@pytest.mark.parametrize(
    ("url", "status", "code"),
    [("http://169.254.169.254/latest", 400, "blocked_address"), (SITE, 503, "llm_unavailable")],
)
async def test_without_llm_blocked_address_still_wins_and_site_is_not_fetched(
    harness: Harness, url: str, status: int, code: str
) -> None:
    route = respx.get(SITE).respond(200, headers=HTML, text=HOME_PAGE)
    harness.service._llm = LLMService(test_settings(), [])

    response = await harness.client.post("/link-analysis", json={"url": url})

    assert (response.status_code, response.json()["error"]["code"]) == (status, code)
    assert route.call_count == 0


@respx.mock
async def test_llm_failure_returns_503(harness: Harness) -> None:
    respx.get(SITE).respond(200, headers=HTML, text=HOME_PAGE)
    harness.provider.replies = [ProviderError("upstream down", retryable=False)]

    response = await harness.client.post("/link-analysis", json={"url": SITE})

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "llm_unavailable"
    assert "upstream down" not in response.text  # provider details stay in the logs


async def test_unknown_route_returns_json_error(harness: Harness) -> None:
    response = await harness.client.get("/does-not-exist")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


async def test_openapi_documents_error_responses(harness: Harness) -> None:
    spec = (await harness.client.get("/openapi.json")).json()
    responses = spec["paths"]["/link-analysis"]["post"]["responses"]
    assert {"200", "400", "422", "502", "503", "504"} <= set(responses)


def competitor(name: str, website: str | None = None) -> Competitor:
    return Competitor(
        name=name, website=website, main_service="x", target_market="x",
        strengths=["x"], weaknesses=["x"], source="website_content", confidence="low",
    )


def test_refine_competitors_drops_brand_by_domain_and_bad_urls() -> None:
    refined = refine_competitors(
        [
            competitor("Acme Group", "https://www.acmeplumbing.co.uk/about"),
            competitor("Rival", "http://localhost"),
            competitor("Other", "https://other.com"),
            competitor("Other Co", "https://www.other.com"),
        ],
        brand_name="Acme Plumbing",
        site_url=SITE,
        site_text="",
    )
    assert [(c.name, c.website, c.source) for c in refined] == [
        ("Rival", None, "ai_suggested"),
        ("Other", "https://other.com/", "ai_suggested"),
    ]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("Acme, Inc.", "acme"), ("ACME Ltd", "acme"), ("Acme Pvt. Ltd.", "acme"), ("Co-op", "op")],
)
def test_name_key(raw: str, expected: str) -> None:
    assert name_key(raw) == expected


async def test_ttl_cache_expiry_and_lru() -> None:
    now = [0.0]
    cache: TTLCache[str] = TTLCache(ttl_seconds=10, max_entries=2, clock=lambda: now[0])
    cache.set("a", "1")
    cache.set("b", "2")
    assert cache.get("a") == "1"  # touch a, so b is now the oldest
    cache.set("c", "3")
    assert (cache.get("a"), cache.get("b"), cache.get("c")) == ("1", None, "3")
    now[0] = 11
    assert cache.get("a") is None


async def test_ttl_cache_disabled_when_ttl_is_zero() -> None:
    cache: TTLCache[str] = TTLCache(ttl_seconds=0, max_entries=2)

    async def make() -> str:
        return "value"

    assert await cache.get_or_create("k", make) == ("value", False)
    assert await cache.get_or_create("k", make) == ("value", False)
    assert len(cache) == 0

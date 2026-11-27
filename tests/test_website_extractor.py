from collections.abc import AsyncIterator

import pytest
import respx

from app.config import Settings
from app.exceptions import (
    EmptyPageError,
    SiteBlockedError,
    UnsupportedContentError,
    UpstreamStatusError,
)
from app.services.website_extractor import WebsiteExtractor
from app.utils.http_client import build_http_client

HTML = {"content-type": "text/html; charset=utf-8"}

HOME_PAGE = """
<!doctype html>
<html lang="en">
<head>
  <title>Acme Plumbing | Emergency Plumbers in Leeds</title>
  <meta name="description" content="24/7 emergency plumbing and boiler repair in Leeds.">
  <meta name="keywords" content="plumber leeds, boiler repair">
  <meta property="og:site_name" content="Acme Plumbing">
  <link rel="canonical" href="/">
  <script type="application/ld+json">
    {"@context": "https://schema.org", "@graph": [
      {"@type": "Plumber", "name": "ignored type"},
      {"@type": "LocalBusiness", "name": "Acme Plumbing Ltd", "telephone": "+44 113 000 0000",
       "areaServed": "Leeds"}
    ]}
  </script>
  <script>var tracking = "should never appear";</script>
  <style>.x { color: red }</style>
</head>
<body>
  <div id="cookie-banner">We use cookies to improve your experience.</div>
  <header><nav>
    <a href="/">Home</a>
    <a href="/about-us">About us</a>
    <a href="/services/">Our services</a>
    <a href="/blog/2024/news">News</a>
    <a href="https://other-site.com/services">Partner services</a>
    <a href="mailto:hello@acmeplumbing.co.uk">Email us</a>
  </nav></header>
  <main>
    <h1>Fast, reliable plumbing across Leeds</h1>
    <h2>Boiler repair</h2>
    <p>We repair and service all major boiler brands, usually the same day.</p>
    <p>We repair and service all major boiler brands, usually the same day.</p>
    <h2>Bathroom installation</h2>
    <p>Full bathroom design and fitting for homes and landlords.</p>
    <div style="display: none">Hidden promo text</div>
  </main>
  <footer>
    <address>12 Canal Street, Leeds LS1 4AB</address>
    <a href="tel:+441130000000">Call now</a>
    <a href="https://www.linkedin.com/company/acme-plumbing">LinkedIn</a>
    <p>Copyright Acme Plumbing. All rights reserved.</p>
  </footer>
</body>
</html>
"""

ABOUT_PAGE = """<html><head><title>About Acme</title></head><body><main>
<h1>About Acme</h1><p>Family-run since 1998, we have fitted over 4,000 bathrooms.</p>
<p>Fast, reliable plumbing across Leeds</p>
</main></body></html>"""


@pytest.fixture
async def extractor() -> AsyncIterator[WebsiteExtractor]:
    settings = Settings(_env_file=None, fetch_extra_pages=3)  # type: ignore[call-arg]
    async with build_http_client(user_agent="test", timeout_seconds=5) as client:
        yield WebsiteExtractor(client, settings)


@respx.mock
async def test_extracts_metadata_structure_and_contacts(extractor: WebsiteExtractor) -> None:
    respx.get("https://acmeplumbing.co.uk/").respond(200, headers=HTML, text=HOME_PAGE)
    respx.get("https://acmeplumbing.co.uk/about-us").respond(200, headers=HTML, text=ABOUT_PAGE)
    respx.get("https://acmeplumbing.co.uk/services/").respond(404, headers=HTML, text="missing")

    site = await extractor.extract("https://acmeplumbing.co.uk/")
    home = site.home

    assert home.title == "Acme Plumbing | Emergency Plumbers in Leeds"
    assert home.meta_description.startswith("24/7 emergency plumbing")
    assert home.meta_keywords == "plumber leeds, boiler repair"
    assert home.open_graph == {"site_name": "Acme Plumbing"}
    assert home.canonical_url == "https://acmeplumbing.co.uk/"
    assert home.lang == "en"
    assert home.headings["h1"] == ["Fast, reliable plumbing across Leeds"]
    assert home.headings["h2"] == ["Boiler repair", "Bathroom installation"]
    assert home.json_ld == [
        {"@type": "LocalBusiness", "name": "Acme Plumbing Ltd", "telephone": "+44 113 000 0000",
         "areaServed": "Leeds"}
    ]
    assert home.emails == ["hello@acmeplumbing.co.uk"]
    assert home.phones == ["+441130000000"]
    assert home.addresses == ["12 Canal Street, Leeds LS1 4AB"]
    assert home.social_links == {"LinkedIn": "https://www.linkedin.com/company/acme-plumbing"}

    text = "\n".join(home.text_lines)
    assert text.count("We repair and service") == 1
    for unwanted in ("should never appear", "color: red", "cookies", "Hidden promo", "Copyright"):
        assert unwanted not in text

    # The about page was fetched; the 404 services page and off-site links were skipped.
    assert site.page_urls == ["https://acmeplumbing.co.uk/", "https://acmeplumbing.co.uk/about-us"]


@respx.mock
async def test_prompt_text_respects_budget_and_puts_metadata_first(
    extractor: WebsiteExtractor,
) -> None:
    respx.get("https://acmeplumbing.co.uk/").respond(200, headers=HTML, text=HOME_PAGE)
    respx.get("https://acmeplumbing.co.uk/about-us").respond(200, headers=HTML, text=ABOUT_PAGE)
    respx.get("https://acmeplumbing.co.uk/services/").respond(404)

    site = await extractor.extract("https://acmeplumbing.co.uk/")
    prompt = site.to_prompt_text(2000)

    assert len(prompt) <= 2000
    assert prompt.index("Title:") < prompt.index("Headings on") < prompt.index("Page text:")
    assert "Contact emails: hello@acmeplumbing.co.uk" in prompt
    # Lines already shown for the home page are not repeated for the about page.
    assert prompt.count("Fast, reliable plumbing across Leeds") <= 2
    assert "Family-run since 1998" in prompt


@respx.mock
@pytest.mark.parametrize("status", [401, 403, 429])
async def test_refused_access_is_reported_as_blocked(
    extractor: WebsiteExtractor, status: int
) -> None:
    respx.get("https://example.com/").respond(status, headers=HTML, text="nope")
    with pytest.raises(SiteBlockedError):
        await extractor.extract("https://example.com/")


@respx.mock
async def test_cloudflare_challenge_is_reported_as_blocked(extractor: WebsiteExtractor) -> None:
    challenge = "<html><head><title>Just a moment...</title></head><body>Checking</body></html>"
    respx.get("https://example.com/").respond(
        503, headers={**HTML, "server": "cloudflare", "cf-mitigated": "challenge"}, text=challenge
    )
    with pytest.raises(SiteBlockedError):
        await extractor.extract("https://example.com/")


@respx.mock
@pytest.mark.parametrize("status", [404, 500])
async def test_error_status(extractor: WebsiteExtractor, status: int) -> None:
    respx.get("https://example.com/").respond(status, headers=HTML, text="error")
    with pytest.raises(UpstreamStatusError):
        await extractor.extract("https://example.com/")


@respx.mock
async def test_javascript_only_page_is_reported_as_empty(extractor: WebsiteExtractor) -> None:
    shell = '<html><head><title>App</title></head><body><div id="root"></div></body></html>'
    respx.get("https://example.com/").respond(200, headers=HTML, text=shell)
    with pytest.raises(EmptyPageError):
        await extractor.extract("https://example.com/")


@respx.mock
async def test_non_html_without_content_type(extractor: WebsiteExtractor) -> None:
    respx.get("https://example.com/").respond(200, content=b'{"json": true}')
    with pytest.raises(UnsupportedContentError):
        await extractor.extract("https://example.com/")


@respx.mock
async def test_extra_pages_disabled(extractor: WebsiteExtractor) -> None:
    extractor._settings = Settings(_env_file=None, fetch_extra_pages=0)  # type: ignore[call-arg]
    respx.get("https://acmeplumbing.co.uk/").respond(200, headers=HTML, text=HOME_PAGE)
    site = await extractor.extract("https://acmeplumbing.co.uk/")
    assert site.extra_pages == []

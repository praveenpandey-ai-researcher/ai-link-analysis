import asyncio
import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx
from bs4 import BeautifulSoup, Tag

from app.config import Settings
from app.exceptions import (
    AppError,
    EmptyPageError,
    SiteBlockedError,
    UnsupportedContentError,
    UpstreamStatusError,
)
from app.utils.http_client import FetchedPage, fetch_html
from app.utils.validators import normalise_url

logger = logging.getLogger(__name__)

STRIP_TAGS = ("script", "style", "noscript", "svg", "iframe", "template", "canvas", "object", "embed")
BOILERPLATE_PATTERN = re.compile(r"cookie|consent|gdpr|onetrust|cc-window|newsletter-popup", re.I)
CHALLENGE_MARKERS = (
    "just a moment...",
    "attention required! | cloudflare",
    "checking your browser",
    "cf-browser-verification",
    "challenge-platform",
    "access denied",
)
KEY_PAGE_PATTERN = re.compile(
    r"about|company|who-we-are|our-story|services|solutions|what-we-do|products|offerings"
    r"|capabilities|industries|platform|features",
    re.I,
)
SKIP_EXTENSIONS = (".pdf", ".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg", ".zip", ".mp4", ".xml")
EMAIL_PATTERN = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,24}\b")
SOCIAL_DOMAINS = {
    "linkedin.com": "LinkedIn",
    "twitter.com": "X",
    "x.com": "X",
    "facebook.com": "Facebook",
    "instagram.com": "Instagram",
    "youtube.com": "YouTube",
    "tiktok.com": "TikTok",
    "github.com": "GitHub",
}
JSON_LD_TYPES = {
    "organization", "corporation", "localbusiness", "professionalservice", "store", "brand",
    "product", "service", "website", "softwareapplication", "restaurant", "medicalbusiness",
    "educationalorganization", "ngo", "offer",
}
JSON_LD_KEYS = (
    "@type", "name", "legalName", "alternateName", "description", "slogan", "url", "email",
    "telephone", "address", "areaServed", "foundingDate", "sameAs", "brand", "category",
    "offers", "priceRange", "serviceType", "knowsAbout",
)
MIN_MEANINGFUL_CHARS = 80


def _pick_parser() -> str:
    # lxml is faster and more forgiving; fall back to the stdlib parser where its
    # compiled extension cannot load (some locked-down Windows machines block it).
    try:
        import lxml.etree  # noqa: F401
    except ImportError:
        return "html.parser"
    return "lxml"


HTML_PARSER = _pick_parser()


@dataclass
class PageContent:
    url: str
    title: str = ""
    meta_description: str = ""
    meta_keywords: str = ""
    open_graph: dict[str, str] = field(default_factory=dict)
    canonical_url: str = ""
    lang: str = ""
    headings: dict[str, list[str]] = field(default_factory=dict)
    nav_links: list[tuple[str, str]] = field(default_factory=list)
    text_lines: list[str] = field(default_factory=list)
    json_ld: list[dict[str, Any]] = field(default_factory=list)
    emails: list[str] = field(default_factory=list)
    phones: list[str] = field(default_factory=list)
    addresses: list[str] = field(default_factory=list)
    social_links: dict[str, str] = field(default_factory=dict)

    @property
    def text_length(self) -> int:
        return sum(len(line) for line in self.text_lines)


@dataclass
class ExtractedSite:
    url: str
    home: PageContent
    extra_pages: list[PageContent] = field(default_factory=list)

    @property
    def pages(self) -> list[PageContent]:
        return [self.home, *self.extra_pages]

    @property
    def page_urls(self) -> list[str]:
        return [page.url for page in self.pages]

    @property
    def searchable_text(self) -> str:
        """All visible text, used for checking whether a name appears on the site."""
        parts: list[str] = []
        for page in self.pages:
            parts += [page.title, page.meta_description, *page.text_lines]
            parts += [text for text, _ in page.nav_links]
            parts += [heading for items in page.headings.values() for heading in items]
        return "\n".join(parts)

    def to_prompt_text(self, char_budget: int) -> str:
        """Render the site for the LLM: metadata and structure first, body text last."""
        home = self.home
        header: list[str] = [f"URL: {self.url}"]
        _add(header, "Title", home.title)
        _add(header, "Meta description", home.meta_description)
        _add(header, "Meta keywords", home.meta_keywords)
        _add(header, "Language", home.lang)
        _add(header, "Canonical URL", home.canonical_url)
        for key, value in home.open_graph.items():
            _add(header, f"og:{key}", value)

        emails = _unique(email for page in self.pages for email in page.emails)
        phones = _unique(phone for page in self.pages for phone in page.phones)
        addresses = _unique(address for page in self.pages for address in page.addresses)
        socials: dict[str, str] = {}
        for page in self.pages:
            socials.update({k: v for k, v in page.social_links.items() if k not in socials})
        _add(header, "Contact emails", ", ".join(emails[:5]))
        _add(header, "Contact phones", ", ".join(phones[:5]))
        _add(header, "Addresses", " | ".join(addresses[:3]))
        _add(header, "Social profiles", ", ".join(f"{k}: {v}" for k, v in socials.items()))

        structured_by_key = {
            json.dumps(item, sort_keys=True, ensure_ascii=False): item
            for page in self.pages
            for item in page.json_ld
        }
        structured = list(structured_by_key.values())
        if structured:
            header.append("Structured data (JSON-LD): " + json.dumps(structured, ensure_ascii=False)[:2500])

        nav = _unique(text for text, _ in home.nav_links)
        _add(header, "Navigation", " | ".join(nav[:40]))

        for page in self.pages:
            outline = [
                f"{level.upper()}: {heading}"
                for level in ("h1", "h2", "h3")
                for heading in page.headings.get(level, [])
            ]
            if outline:
                header.append(f"\nHeadings on {page.url}:\n" + "\n".join(outline[:40]))

        rendered = "\n".join(header)
        if len(rendered) > char_budget * 0.45:
            rendered = _cut(rendered, int(char_budget * 0.45))

        # Share the remaining budget between pages; the home page gets the largest slice and
        # any slice a short page does not use is carried over to the next one.
        remaining = char_budget - len(rendered)
        seen: set[str] = set()
        blocks: list[str] = []
        pages = self.pages
        for index, page in enumerate(pages):
            pages_left = len(pages) - index
            share = remaining // 2 if index == 0 and pages_left > 1 else remaining // pages_left
            lines = [line for line in page.text_lines if line.lower() not in seen]
            seen.update(line.lower() for line in lines)
            body = _cut("\n".join(lines), max(share - 60, 0))
            if body:
                block = f"\n--- Page text: {page.url} ---\n{body}"
                blocks.append(block)
                remaining -= len(block)
        return (rendered + "".join(blocks))[:char_budget]


def _add(lines: list[str], label: str, value: str) -> None:
    if value:
        lines.append(f"{label}: {value}")


def _unique(items: Any) -> list[str]:
    return list(dict.fromkeys(item for item in items if item))


def _cut(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    cut = text[:limit]
    newline = cut.rfind("\n")
    return cut[:newline] if newline > limit * 0.7 else cut


def _clean(text: str | None) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


class WebsiteExtractor:
    def __init__(self, client: httpx.AsyncClient, settings: Settings) -> None:
        self._client = client
        self._settings = settings

    async def extract(self, url: str) -> ExtractedSite:
        fetched = await self._fetch(url)
        self._raise_for_status(fetched)
        home = parse_html(fetched)
        if home.text_length + len(home.title) + len(home.meta_description) < MIN_MEANINGFUL_CHARS:
            raise EmptyPageError(
                "The page has almost no readable text. It may be rendered with JavaScript, "
                "which this service does not execute."
            )

        site = ExtractedSite(url=fetched.final_url, home=home)
        candidates = select_key_pages(home, fetched.final_url, self._settings.fetch_extra_pages)
        if candidates:
            results = await asyncio.gather(
                *(self._fetch_extra(candidate) for candidate in candidates)
            )
            site.extra_pages = [page for page in results if page is not None]
        logger.info(
            "extracted site",
            extra={"url": site.url, "pages": len(site.pages), "truncated": fetched.truncated},
        )
        return site

    async def _fetch(self, url: str) -> FetchedPage:
        settings = self._settings
        return await fetch_html(
            self._client,
            url,
            max_bytes=settings.fetch_max_bytes,
            max_redirects=settings.fetch_max_redirects,
            total_timeout=settings.fetch_timeout_seconds * 2,
            allow_nonstandard_ports=settings.allow_nonstandard_ports,
        )

    async def _fetch_extra(self, url: str) -> PageContent | None:
        # Secondary pages are a bonus; any failure just means less context.
        try:
            fetched = await self._fetch(url)
            self._raise_for_status(fetched)
            return parse_html(fetched)
        except AppError as exc:
            logger.info("skipped extra page", extra={"url": url, "reason": exc.code})
            return None

    @staticmethod
    def _raise_for_status(page: FetchedPage) -> None:
        head = page.content[:20_000].decode(page.encoding or "utf-8", errors="ignore").lower()
        challenged = page.headers.get("cf-mitigated") == "challenge" or any(
            marker in head for marker in CHALLENGE_MARKERS[:5]
        )
        if page.status_code in (401, 403, 429) or (page.status_code == 503 and challenged):
            raise SiteBlockedError(
                f"The website refused automated access (HTTP {page.status_code})."
            )
        if page.status_code >= 400:
            raise UpstreamStatusError(f"The website returned HTTP {page.status_code}.")
        if challenged and len(head) < 15_000:
            raise SiteBlockedError("The website returned a bot-protection challenge page.")
        if not page.content.strip():
            raise EmptyPageError("The website returned an empty response.")
        if not page.content_type:
            sniff = page.content[:512].lstrip().lower()
            if not sniff.startswith((b"<!doctype html", b"<html", b"<head", b"<!--", b"<body")):
                raise UnsupportedContentError("The response does not look like an HTML page.")


def parse_html(fetched: FetchedPage) -> PageContent:
    soup = BeautifulSoup(fetched.content, HTML_PARSER, from_encoding=fetched.encoding)
    page = PageContent(url=fetched.final_url)
    base_url = fetched.final_url

    if soup.title:
        page.title = _clean(soup.title.get_text())
    page.meta_description = _meta(soup, name="description")
    page.meta_keywords = _meta(soup, name="keywords")
    for tag in soup.find_all("meta", attrs={"property": re.compile(r"^og:", re.I)}):
        key = str(tag.get("property", ""))[3:].lower()
        value = _clean(str(tag.get("content", "")))
        if key in {"title", "description", "site_name", "type", "locale"} and value:
            page.open_graph[key] = value[:300]
    canonical = soup.find("link", rel="canonical")
    if isinstance(canonical, Tag) and canonical.get("href"):
        page.canonical_url = urljoin(base_url, str(canonical["href"]))
    html_tag = soup.find("html")
    if isinstance(html_tag, Tag):
        page.lang = str(html_tag.get("lang", ""))[:20]

    # Structured data and contact details are read before boilerplate is removed, because
    # they usually live in scripts and footers.
    page.json_ld = _extract_json_ld(soup)
    _extract_contacts(soup, page, base_url)
    for tag in soup(STRIP_TAGS):
        tag.decompose()
    _remove_boilerplate(soup)

    for level in ("h1", "h2", "h3"):
        headings = _unique(_clean(tag.get_text(" ")) for tag in soup.find_all(level))
        page.headings[level] = [heading[:200] for heading in headings if len(heading) > 1][:25]

    page.nav_links = _extract_nav_links(soup, base_url)
    for tag in soup.find_all(["footer", "nav"]):
        tag.decompose()

    body = soup.find("main") or soup.find(attrs={"role": "main"}) or soup.body or soup
    page.text_lines = _visible_lines(body)
    if sum(map(len, page.text_lines)) < 200 and body is not soup.body and soup.body:
        page.text_lines = _visible_lines(soup.body)
    return page


def _meta(soup: BeautifulSoup, **attrs: str) -> str:
    for key, value in attrs.items():
        tag = soup.find("meta", attrs={key: re.compile(f"^{value}$", re.I)})
        if isinstance(tag, Tag):
            return _clean(str(tag.get("content", "")))[:500]
    return ""


def _extract_json_ld(soup: BeautifulSoup) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for script in soup.find_all("script", type=re.compile("ld\\+json", re.I)):
        try:
            data = json.loads(script.get_text(), strict=False)
        except (json.JSONDecodeError, ValueError):
            continue
        stack = data if isinstance(data, list) else [data]
        while stack:
            node = stack.pop(0)
            if not isinstance(node, dict):
                continue
            if isinstance(node.get("@graph"), list):
                stack.extend(node["@graph"])
            types = node.get("@type", [])
            type_names = {str(t).lower() for t in (types if isinstance(types, list) else [types])}
            if type_names & JSON_LD_TYPES:
                items.append({key: node[key] for key in JSON_LD_KEYS if key in node})
    return items[:8]


def _extract_contacts(soup: BeautifulSoup, page: PageContent, base_url: str) -> None:
    emails: list[str] = []
    phones: list[str] = []
    for link in soup.find_all("a", href=True):
        href = str(link["href"]).strip()
        lowered = href.lower()
        if lowered.startswith("mailto:"):
            emails.append(href[7:].split("?")[0].strip())
        elif lowered.startswith("tel:"):
            phones.append(_clean(href[4:]))
        elif lowered.startswith(("http://", "https://", "//")):
            host = (urlsplit(urljoin(base_url, href)).hostname or "").removeprefix("www.")
            for domain, platform in SOCIAL_DOMAINS.items():
                if (host == domain or host.endswith("." + domain)) and platform not in page.social_links:
                    page.social_links[platform] = urljoin(base_url, href)

    text = soup.get_text(" ")
    emails += EMAIL_PATTERN.findall(text)
    page.emails = _unique(
        email.lower() for email in emails
        if EMAIL_PATTERN.fullmatch(email) and not email.lower().endswith((".png", ".jpg", ".webp"))
    )[:5]
    page.phones = _unique(phones)[:5]
    page.addresses = _unique(_clean(tag.get_text(" ")) for tag in soup.find_all("address"))[:3]


def _remove_boilerplate(soup: BeautifulSoup) -> None:
    doomed: list[Tag] = []
    for tag in soup.find_all(True):
        if not isinstance(tag, Tag) or tag.attrs is None:
            continue
        marker = " ".join(
            [str(tag.get("id", "")), " ".join(tag.get("class") or []), str(tag.get("aria-label", ""))]
        )
        style = str(tag.get("style", "")).replace(" ", "").lower()
        if (
            BOILERPLATE_PATTERN.search(marker)
            or tag.has_attr("hidden")
            or tag.get("aria-hidden") == "true"
            or "display:none" in style
            or "visibility:hidden" in style
        ):
            doomed.append(tag)
    for tag in doomed:
        if not tag.decomposed:
            tag.decompose()


def _extract_nav_links(soup: BeautifulSoup, base_url: str) -> list[tuple[str, str]]:
    containers = soup.find_all(["nav", "header"]) or [soup]
    links: dict[str, str] = {}
    for container in containers:
        for link in container.find_all("a", href=True):
            text = _clean(link.get_text(" ")) or _clean(str(link.get("title", "")))
            href = str(link["href"]).strip()
            if not text or len(text) > 60 or href.startswith(("#", "mailto:", "tel:", "javascript:")):
                continue
            links.setdefault(text, urljoin(base_url, href))
    return list(links.items())[:80]


def _visible_lines(root: Tag | BeautifulSoup) -> list[str]:
    lines: list[str] = []
    seen: set[str] = set()
    for raw in root.get_text("\n").splitlines():
        line = _clean(raw)
        key = line.lower()
        if len(line) < 3 or key in seen or not re.search(r"[^\W\d_]", line):
            continue
        seen.add(key)
        lines.append(line)
    return lines


def _site_key(url: str) -> str:
    return (urlsplit(url).hostname or "").removeprefix("www.")


def select_key_pages(home: PageContent, home_url: str, limit: int) -> list[str]:
    """Pick up to `limit` same-site pages most likely to describe the business."""
    if limit <= 0:
        return []
    site = _site_key(home_url)
    home_path = urlsplit(home_url).path.rstrip("/")
    scored: dict[str, int] = {}
    for text, href in home.nav_links:
        parts = urlsplit(href)
        if parts.scheme not in ("http", "https") or _site_key(href) != site:
            continue
        path = parts.path.rstrip("/")
        if not path or path == home_path or path.lower().endswith(SKIP_EXTENSIONS):
            continue
        match = KEY_PAGE_PATTERN.search(path) or KEY_PAGE_PATTERN.search(text)
        if not match:
            continue
        # Prefer shallow pages such as /about over /blog/2024/about-our-new-office.
        score = 10 - path.count("/") * 2 + (3 if KEY_PAGE_PATTERN.search(path) else 0)
        clean_url = urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
        try:
            clean_url = normalise_url(clean_url)
        except AppError:
            continue
        scored[clean_url] = max(score, scored.get(clean_url, -100))

    ranked = sorted(scored, key=lambda url: -scored[url])
    chosen: list[str] = []
    seen_topics: set[str] = set()
    for url in ranked:
        topic = (KEY_PAGE_PATTERN.search(urlsplit(url).path) or KEY_PAGE_PATTERN.search(url))
        key = topic.group(0).lower() if topic else url
        if key in seen_topics:
            continue
        seen_topics.add(key)
        chosen.append(url)
        if len(chosen) == limit:
            break
    return chosen

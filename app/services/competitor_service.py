import re
from urllib.parse import urlsplit

from app.exceptions import AppError
from app.schemas import Competitor
from app.utils.validators import normalise_url

LEGAL_SUFFIXES = re.compile(
    r"\b(inc|incorporated|ltd|limited|llc|llp|plc|corp|corporation|co|company|gmbh|ag|sa|pvt|private)\b\.?",
    re.I,
)


def name_key(name: str) -> str:
    """Compare-friendly form of a company name: 'Acme, Inc.' -> 'acme'."""
    cleaned = LEGAL_SUFFIXES.sub(" ", name.lower())
    return re.sub(r"[^a-z0-9]+", "", cleaned)


def site_key(url: str | None) -> str | None:
    if not url:
        return None
    host = urlsplit(url if "://" in url else f"https://{url}").hostname or ""
    return host.removeprefix("www.") or None


def clean_website(url: str | None) -> str | None:
    if not url:
        return None
    try:
        return normalise_url(url)
    except AppError:
        return None


def mentioned_on_site(name: str, site_text: str) -> bool:
    if len(name) < 3:
        return False
    return re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", site_text, re.I) is not None


def refine_competitors(
    competitors: list[Competitor], *, brand_name: str, site_url: str, site_text: str
) -> list[Competitor]:
    """Remove the brand itself and duplicates, and set `source` from evidence.

    The model's own source label is not trusted: a competitor only counts as coming from
    the website if its name actually appears in the extracted text.
    """
    brand = name_key(brand_name)
    brand_site = site_key(site_url)
    seen_names: set[str] = set()
    seen_sites: set[str] = set()
    refined: list[Competitor] = []

    for competitor in competitors:
        key = name_key(competitor.name)
        website = clean_website(competitor.website)
        domain = site_key(website)
        if not key or key == brand or (domain and domain == brand_site):
            continue
        if key in seen_names or (domain and domain in seen_sites):
            continue
        seen_names.add(key)
        if domain:
            seen_sites.add(domain)

        source = "website_content" if mentioned_on_site(competitor.name, site_text) else "ai_suggested"
        refined.append(competitor.model_copy(update={"website": website, "source": source}))
    return refined

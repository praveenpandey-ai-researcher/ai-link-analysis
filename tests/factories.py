from typing import Any

from app.config import Settings
from app.services.llm_service import Completion, LLMProvider, Message


def test_settings(**overrides: Any) -> Settings:
    """Settings that ignore the developer's local .env file."""
    return Settings(_env_file=None, **overrides)  # type: ignore[call-arg]


test_settings.__test__ = False  # type: ignore[attr-defined]


class ScriptedProvider(LLMProvider):
    """Returns (or raises) the scripted replies in order."""

    name = "scripted"

    def __init__(self, replies: list[str | Exception], label: str = "scripted") -> None:
        super().__init__(model=f"{label}-model", api_key="test", settings=test_settings())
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


def sample_analysis(brand: str = "Acme Plumbing") -> dict[str, Any]:
    """A valid LLMAnalysis payload that tests can tweak."""

    def service(name: str, source: str = "website_content") -> dict[str, str]:
        return {
            "name": name,
            "description": f"{name} for homes and landlords.",
            "target_industry": "Residential property",
            "target_customer": "Homeowners",
            "main_benefit": "Fast local response",
            "source": source,
        }

    def competitor(name: str, website: str | None) -> dict[str, Any]:
        return {
            "name": name,
            "website": website,
            "main_service": "Emergency plumbing",
            "target_market": "Homeowners in Leeds",
            "strengths": ["Large engineer network"],
            "weaknesses": ["Higher call-out fees"],
            "source": "website_content",
            "confidence": "medium",
        }

    return {
        "brand": {
            "name": brand,
            "category": "Plumbing services",
            "summary": "A Leeds plumbing company offering emergency repairs and installations.",
        },
        "competitor_analysis": {
            "brand_overview": "Local, family-run plumber focused on same-day repairs.",
            "main_category": "Plumbing services",
            "main_products_services": ["Boiler repair", "Bathroom installation"],
            "competitors": [
                competitor("Pimlico Plumbers", "https://www.pimlicoplumbers.com"),
                competitor("Dyno Plumbing", None),
                competitor("HomeServe", "homeserve.com"),
            ],
            "comparison_table": [
                {"attribute": "Brand Name", "your_brand": brand, "competitor": "Pimlico Plumbers"},
                {"attribute": "Main Service", "your_brand": "Boiler repair", "competitor": "Plumbing"},
                {"attribute": "Target Market", "your_brand": "Leeds homes", "competitor": "UK-wide"},
            ],
            "strengths": ["Same-day local service"],
            "opportunities": ["Publish customer reviews"],
        },
        "target_search_queries": [
            {
                "query": f"emergency plumber leeds {i}",
                "platforms": ["Google"],
                "intent": "Service Search",
                "business_relevance": "Matches the core emergency service.",
                "target_audience": "Homeowners",
            }
            for i in range(5)
        ],
        "seo_improvements": {
            "primary_keyword": "emergency plumber leeds",
            "secondary_keywords": ["boiler repair leeds", "bathroom fitters leeds"],
            "long_tail_keywords": ["24 hour emergency plumber in leeds", "same day boiler repair"],
            "business_keywords": ["plumbing company"],
            "recommended_title": "Emergency Plumber Leeds | Same-Day Repairs | Acme",
            "title_structure": "Primary Keyword | Benefit | Brand",
            "meta_description": (
                "Acme Plumbing offers 24/7 emergency plumbing, boiler repair and bathroom "
                "installation across Leeds. Call for a same-day visit."
            ),
            "supporting_content": [
                {"type": "service_page", "title": "Boiler repair", "reason": "High intent."},
                {"type": "faq", "title": "Plumbing FAQs", "reason": "Answers common questions."},
                {"type": "location_page", "title": "Plumber in Headingley", "reason": "Local SEO."},
            ],
        },
        "top_services": [
            service("Boiler repair"),
            service("Bathroom installation"),
            service("Emergency call-outs"),
            service("Leak detection"),
            service("Landlord safety checks", "inferred"),
        ],
        "target_audience": {
            "primary_audience": ["Homeowners in Leeds"],
            "secondary_audience": ["Landlords"],
            "industries": ["Residential property"],
            "business_types": ["Letting agents"],
            "customer_profiles": ["Homeowner with a broken boiler who needs help today"],
            "geographic_focus": "Leeds, UK",
            "customer_needs": ["Fast response"],
            "interests": ["Home improvement"],
            "marketing_segments": [
                {"segment": "Homeowners", "business_type": "Households", "requirement": "Repairs"},
                {"segment": "Landlords", "business_type": "Property owners", "requirement": "Compliance"},
                {"segment": "Agents", "business_type": "Letting agents", "requirement": "Reliable trades"},
            ],
        },
    }

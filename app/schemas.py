"""Request, response and LLM output models.

LLMAnalysis is the contract the model must fill. Its JSON schema is sent to the
provider's structured-output mode, and the reply is validated against it again here.
The API response wraps it with server-side fields the model never produces.
"""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=600)]
ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
Confidence = Literal["low", "medium", "high"]
Platform = Literal["Google", "Facebook", "Instagram", "LinkedIn", "X"]

SEARCH_VOLUME_NOTE = (
    "Search volumes and rankings are not included. They need a keyword data source "
    "such as Google Keyword Planner, which this service does not use."
)


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class BrandProfile(StrictModel):
    name: ShortText = Field(description="Brand or company name as shown on the website.")
    category: ShortText = Field(description="Main business category, e.g. 'Project management software'.")
    summary: Text = Field(description="Two or three sentence overview of what the business does.")


class Competitor(StrictModel):
    name: ShortText
    website: str | None = Field(description="Homepage URL if known with confidence, otherwise null.")
    main_service: ShortText
    target_market: ShortText
    strengths: list[ShortText] = Field(min_length=1, max_length=5)
    weaknesses: list[ShortText] = Field(
        min_length=1, max_length=5, description="Gaps or weaknesses relative to the analysed brand."
    )
    source: Literal["ai_suggested", "website_content"] = Field(
        description="'website_content' only if the competitor is named on the analysed site."
    )
    confidence: Confidence


class ComparisonRow(StrictModel):
    attribute: ShortText = Field(description="e.g. Brand Name, Main Service, Target Market, Key Strength, Opportunity.")
    your_brand: ShortText
    competitor: ShortText = Field(description="Value for the closest competitor.")


class CompetitorAnalysis(StrictModel):
    brand_overview: Text
    main_category: ShortText
    main_products_services: list[ShortText] = Field(min_length=1, max_length=10)
    competitors: list[Competitor] = Field(max_length=8)
    comparison_table: list[ComparisonRow] = Field(min_length=3, max_length=10)
    strengths: list[ShortText] = Field(
        min_length=1, max_length=8, description="The analysed brand's competitive advantages."
    )
    opportunities: list[ShortText] = Field(
        min_length=1, max_length=8, description="Ways the brand could improve its market positioning."
    )


class SearchQuery(StrictModel):
    query: ShortText
    platforms: list[Platform] = Field(min_length=1, max_length=5)
    intent: ShortText = Field(description="e.g. Service Search, Comparison, Inspiration, B2B Search.")
    business_relevance: Text
    target_audience: ShortText


class SupportingContent(StrictModel):
    type: Literal[
        "service_page", "industry_page", "faq", "blog_post", "location_page", "article",
        "case_study", "comparison_page", "other",
    ]
    title: ShortText
    reason: Text


class SEOImprovements(StrictModel):
    primary_keyword: ShortText
    secondary_keywords: list[ShortText] = Field(min_length=2, max_length=10)
    long_tail_keywords: list[ShortText] = Field(min_length=2, max_length=10)
    business_keywords: list[ShortText] = Field(min_length=1, max_length=10)
    recommended_title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=15, max_length=70)] = Field(
        description="SEO title, ideally 50-60 characters and never over 70, containing the primary keyword."
    )
    title_structure: ShortText = Field(description="Pattern used, e.g. 'Primary Keyword | Benefit | Brand'.")
    meta_description: Annotated[str, StringConstraints(strip_whitespace=True, min_length=70, max_length=170)] = Field(
        description="Human-friendly summary, ideally 140-160 characters and never over 170."
    )
    supporting_content: list[SupportingContent] = Field(min_length=3, max_length=10)


class Service(StrictModel):
    name: ShortText
    description: Text
    target_industry: ShortText
    target_customer: ShortText
    main_benefit: ShortText
    source: Literal["website_content", "inferred"] = Field(
        description="'website_content' if the site offers it; 'inferred' for a recommendation."
    )


class MarketingSegment(StrictModel):
    segment: ShortText
    business_type: ShortText
    requirement: ShortText = Field(description="What this segment needs from the business.")


class TargetAudience(StrictModel):
    primary_audience: list[ShortText] = Field(min_length=1, max_length=6)
    secondary_audience: list[ShortText] = Field(max_length=6)
    industries: list[ShortText] = Field(max_length=10)
    business_types: list[ShortText] = Field(max_length=10)
    customer_profiles: list[Text] = Field(min_length=1, max_length=6)
    geographic_focus: ShortText | None = Field(
        description="Location focus if the site states or clearly implies one, otherwise null."
    )
    customer_needs: list[ShortText] = Field(
        min_length=1, max_length=10, description="Customer needs and challenges."
    )
    interests: list[ShortText] = Field(max_length=10)
    marketing_segments: list[MarketingSegment] = Field(min_length=3, max_length=8)


class LLMAnalysis(StrictModel):
    """Everything the model is asked to produce, in one structured reply."""

    brand: BrandProfile
    competitor_analysis: CompetitorAnalysis
    target_search_queries: list[SearchQuery] = Field(min_length=5, max_length=5)
    seo_improvements: SEOImprovements
    top_services: list[Service] = Field(min_length=5, max_length=5)
    target_audience: TargetAudience


class LinkAnalysisRequest(BaseModel):
    url: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2048)] = Field(
        description="Public website URL. A missing scheme defaults to https.",
        examples=["https://www.python.org"],
    )


class AnalysisSections(StrictModel):
    competitor_analysis: CompetitorAnalysis
    target_search_queries: list[SearchQuery]
    search_volume_note: str = SEARCH_VOLUME_NOTE
    seo_improvements: SEOImprovements
    top_services: list[Service]
    target_audience: TargetAudience


class ResponseMeta(StrictModel):
    provider: str
    model: str
    tokens_in: int
    tokens_out: int
    latency_ms: int = Field(description="Total LLM time, including any repair or fallback calls.")
    llm_calls: int
    cached: bool
    pages_analysed: list[str]
    content_chars: int


class LinkAnalysisResponse(StrictModel):
    success: Literal[True] = True
    website: str
    brand: BrandProfile
    analysis: AnalysisSections
    meta: ResponseMeta


class ErrorDetail(BaseModel):
    code: str
    message: str


class ErrorResponse(BaseModel):
    success: Literal[False] = False
    error: ErrorDetail
    request_id: str | None = None

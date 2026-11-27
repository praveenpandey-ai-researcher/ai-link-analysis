from collections.abc import Callable
from typing import Any

import pytest
from pydantic import ValidationError

from app.schemas import LLMAnalysis
from tests.factories import sample_analysis


def test_sample_analysis_is_valid() -> None:
    analysis = LLMAnalysis.model_validate(sample_analysis())
    assert analysis.brand.name == "Acme Plumbing"
    assert len(analysis.target_search_queries) == 5


def _set(path: str, value: Any) -> Callable[[dict[str, Any]], None]:
    def apply(data: dict[str, Any]) -> None:
        *parents, last = path.split(".")
        node: Any = data
        for key in parents:
            node = node[int(key)] if key.isdigit() else node[key]
        node[int(last) if last.isdigit() else last] = value

    return apply


@pytest.mark.parametrize(
    "mutate",
    [
        _set("seo_improvements.recommended_title", "x" * 71),
        _set("seo_improvements.meta_description", "Too short."),
        _set("target_search_queries.0.platforms", ["TikTok"]),
        _set("target_search_queries", []),
        _set("top_services.0.source", "guessed"),
        _set("competitor_analysis.competitors.0.confidence", "certain"),
        _set("brand.unexpected", "extra fields are rejected"),
        _set("brand.name", "   "),
    ],
)
def test_invalid_payloads_are_rejected(mutate: Callable[[dict[str, Any]], None]) -> None:
    data = sample_analysis()
    mutate(data)
    with pytest.raises(ValidationError):
        LLMAnalysis.model_validate(data)

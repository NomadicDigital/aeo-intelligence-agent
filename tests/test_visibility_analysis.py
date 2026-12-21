from unittest.mock import MagicMock

import pytest

from agents import visibility_analysis as visibility_module
from agents.visibility_analysis import visibility_analysis


def _stub_llm(monkeypatch, responses=None, side_effect=None):
    """Each response is the answer's text, or an exception to raise for that question."""
    llm = MagicMock()
    if side_effect:
        llm.invoke.side_effect = side_effect
    else:
        llm.invoke.side_effect = [
            r if isinstance(r, Exception) else MagicMock(content=r) for r in responses
        ]
    monkeypatch.setattr(visibility_module, "ChatAnthropic", MagicMock(return_value=llm))
    return llm


def test_visibility_analysis_scores_prospect_and_competitor_mentions(monkeypatch):
    _stub_llm(monkeypatch, responses=[
        "Acme Co is a great choice for widgets.",
        "Widget Corp is the market leader.",
    ])

    state = {
        "business_name": "Acme Co",
        "competitors": ["Widget Corp"],
        "core_queries": ["best widget maker", "leading widget company"],
    }

    result = visibility_analysis(state)

    assert result["prospect_visibility"]["total_prospect_score"] == 50.0
    assert result["prospect_visibility"]["query_breakdown"] == {
        "best widget maker": 1,
        "leading widget company": 0,
    }
    assert result["competitor_visibility"]["Widget Corp"] == 50.0
    assert "errors" not in result
    # The model is recorded with the results. Web search is a setting of the audit, so this step doesn't change it
    assert result["visibility_model"] == visibility_module.VISIBILITY_MODEL
    assert "web_search" not in result


def test_visibility_analysis_never_claims_a_search_it_cannot_do(monkeypatch):
    llm = _stub_llm(monkeypatch, responses=["Acme Co"])

    with pytest.raises(NotImplementedError):
        visibility_analysis({
            "business_name": "Acme Co", "competitors": ["Widget Corp"], "core_queries": ["q1"], "web_search": True,
        })

    llm.invoke.assert_not_called()


def test_visibility_analysis_counts_aliases_and_ignores_partial_words(monkeypatch):
    _stub_llm(monkeypatch, responses=[
        "QuickBooks is a popular choice.",
        "Intuit owns several products, and Sage Group (SG) has a residential package.",
    ])

    result = visibility_analysis({
        "business_name": "Intuit QuickBooks",
        "brand_aliases": ["QuickBooks"],
        "competitors": ["Sage Group (SG)", "Resi"],
        "core_queries": ["question one", "question two"],
    })

    assert result["prospect_visibility"]["query_breakdown"] == {"question one": 1, "question two": 0}
    assert result["competitor_visibility"] == {"Sage Group (SG)": 50.0, "Resi": 0.0}


def test_visibility_analysis_scores_only_the_answered_questions(monkeypatch):
    _stub_llm(monkeypatch, responses=[
        "Acme Co is a great choice.",
        RuntimeError("rate limited"),
        "Acme Co or Widget Corp.",
        "",
    ])

    result = visibility_analysis({
        "business_name": "Acme Co",
        "competitors": ["Widget Corp"],
        "core_queries": ["q1", "q2", "q3", "q4"],
    })

    # Two of the four questions were answered, and both answers mention Acme Co
    assert result["prospect_visibility"]["total_prospect_score"] == 100.0
    assert result["competitor_visibility"] == {"Widget Corp": 50.0}
    assert result["prospect_visibility"]["query_breakdown"] == {"q1": 1, "q3": 1}
    assert result["prospect_visibility"]["failed_queries"] == {
        "q2": "rate limited",
        "q4": "the model returned no text",
    }
    assert len(result["errors"]) == 2


def test_visibility_analysis_reports_no_score_when_every_question_fails(monkeypatch):
    _stub_llm(monkeypatch, side_effect=RuntimeError("rate limited"))

    state = {
        "business_name": "Acme Co",
        "competitors": ["Widget Corp"],
        "core_queries": ["best widget maker"],
    }

    result = visibility_analysis(state)

    assert result["prospect_visibility"]["total_prospect_score"] is None
    assert result["prospect_visibility"]["query_breakdown"] == {}
    assert result["competitor_visibility"] == {}
    assert "errors" in result
    assert "rate limited" in result["errors"][0]


def test_visibility_analysis_handles_no_queries():
    state = {
        "business_name": "Acme Co",
        "competitors": ["Widget Corp"],
        "core_queries": [],
    }

    result = visibility_analysis(state)

    assert result["prospect_visibility"]["total_prospect_score"] == 0
    assert result["competitor_visibility"] == {"Widget Corp": 0}

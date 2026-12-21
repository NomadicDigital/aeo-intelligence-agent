import json
from unittest.mock import MagicMock

import pytest

from agents import report as report_module
from agents.report import KeyImprovement, ReportOutput, calculate_score, report, score_breakdown
from agents.visibility_analysis import VISIBILITY_MODEL
from audit_limits import audit_limits
from citations import citation_evidence, score_citations, score_found


def test_calculate_score_combines_signals():
    score = calculate_score(
        llms_txt=True,
        llms_full_text=False,
        schema=True,
        robots_txt=True,
        prospect_visibility_score=50,
    )

    # 1 (llms) + 3 (schema) + 2 (robots) + (50/100)*4 (visibility) = 8
    assert score == 8


def test_calculate_score_gives_no_robots_points_when_all_ai_crawlers_blocked():
    score = calculate_score(
        llms_txt=False,
        llms_full_text=False,
        schema=False,
        robots_txt=True,
        prospect_visibility_score=0,
        blocked_ai_crawlers=5,
    )

    assert score == 0


def test_calculate_score_scales_robots_points_by_crawlers_allowed():
    score = calculate_score(
        llms_txt=False,
        llms_full_text=False,
        schema=True,
        robots_txt=True,
        prospect_visibility_score=0,
        blocked_ai_crawlers=1,
    )

    # 3 (schema) + 2 * 4/5 (robots, 4 of 5 AI crawlers allowed)
    assert score == 4.6


@pytest.mark.parametrize("visibility, shown, shown_before", [
    (87.5, "9.5", "10"),  # the first web search audit: one question missed, but shown as 10/10
    (62.5, "8.5", "8"),  # Python rounds halves to the nearest even number, so this went down
    (50, "8", "8"),  # never 8.0
    (100, "10", "10"),
    (100 / 3, "7.3", "7"),
])
def test_calculate_score_keeps_one_decimal_place_when_needed(visibility, shown, shown_before):
    inputs = dict(
        llms_txt=True, llms_full_text=False, schema=True, robots_txt=True, prospect_visibility_score=visibility,
    )

    assert str(calculate_score(**inputs)) == shown
    assert str(calculate_score(**inputs, decimals=0)) == shown_before


def test_score_breakdown_separates_technical_and_visibility_points():
    technical, visibility = score_breakdown(
        llms_txt=True,
        llms_full_text=False,
        schema=True,
        robots_txt=True,
        prospect_visibility_score=50,
    )

    assert (technical, visibility) == (6, 2)


def _extraction(**overrides):
    defaults = dict(
        key_improvements=[KeyImprovement(title="Do X", description="Because Y")],
        high_level_summary="Summary",
        visibility_insight="Insight",
        quick_win="Win",
    )
    defaults.update(overrides)
    return MagicMock(**defaults)


def _stub_llm(monkeypatch, extraction=None, side_effect=None):
    structured_llm = MagicMock()
    if side_effect:
        structured_llm.invoke.side_effect = side_effect
    else:
        structured_llm.invoke.return_value = extraction
    llm = MagicMock()
    llm.with_structured_output.return_value = structured_llm
    monkeypatch.setattr(report_module, "ChatAnthropic", MagicMock(return_value=llm))
    return structured_llm


def _base_state(**overrides):
    state = {
        "business_name": "Acme Co",
        "description": "Widgets",
        "competitors": ["Widget Corp"],
        "core_queries": ["best widget maker"],
        "input_url": "https://example.com",
        "robots_txt": {"exists": True},
        "llms_txt": {"exists": False},
        "llms_full_txt": {"exists": False},
        "schema": {"exists": True, "schema_type": ["Organization"]},
        "prospect_visibility": {"total_prospect_score": 0},
        "competitor_visibility": {},
        "visibility_model": VISIBILITY_MODEL,
        "web_search": False,
    }
    state.update(overrides)
    return state


WEB_SEARCHES = {"best widget maker": {
    "status": "searched", "found": [], "citations": [{"url": "https://example.com/widgets", "title": "Widgets", "cited_text": "Quote"}],
}}

DRAFT = {
    "high_level_summary": "Summary",
    "key_improvements": [{"title": "Do X", "description": "Because Y"}],
    "visibility_insight": "Insight",
    "quick_win": "Win",
}


def _searched_state():
    citations = score_citations("https://example.com", {"best widget maker": 0}, WEB_SEARCHES)
    return _base_state(
        web_search=True, country="GB", web_searches=WEB_SEARCHES, citations=citations,
        found_in_search=score_found("https://example.com", citations["cited"], WEB_SEARCHES),
    )


def test_report_returns_a_draft_and_no_pdf(monkeypatch):
    _stub_llm(monkeypatch, extraction=_extraction())

    assert report(_base_state()) == {"overall_score": 5, "draft": DRAFT}


def test_report_uses_the_calculated_score_not_the_models(monkeypatch):
    # The model returns a score anyway: it must not reach the result or the draft
    structured_llm = _stub_llm(monkeypatch, extraction=_extraction(overall_score=2))

    result = report(_base_state(prospect_visibility={"total_prospect_score": 100}))

    # 3 (schema) + 2 (robots) + 4 (visibility) = 9
    assert result == {"overall_score": 9, "draft": DRAFT}
    assert "9/10" in structured_llm.invoke.call_args.args[0][1]["content"]
    assert "overall_score" not in ReportOutput.model_fields


def test_report_prompt_gives_the_score_to_one_decimal_place(monkeypatch):
    structured_llm = _stub_llm(monkeypatch, extraction=_extraction())

    result = report(_base_state(llms_txt={"exists": True}, prospect_visibility={"total_prospect_score": 87.5}))

    assert result["overall_score"] == 9.5
    user = structured_llm.invoke.call_args.args[0][1]["content"]
    assert "**Overall score:** 9.5/10 (to one decimal place), made up of:" in user


def test_report_retries_structured_output_on_validation_error(monkeypatch):
    structured_llm = _stub_llm(monkeypatch, side_effect=[ValueError("missing quick_win"), _extraction()])

    result = report(_base_state())

    assert structured_llm.invoke.call_count == 2
    assert result == {"overall_score": 5, "draft": DRAFT}


def test_report_keeps_the_calculated_score_after_exhausting_retries(monkeypatch):
    _stub_llm(monkeypatch, side_effect=ValueError("missing quick_win"))

    result = report(_base_state())

    assert "missing quick_win" in result["errors"][0]
    assert result["overall_score"] == 5
    assert "draft" not in result


def test_report_skips_the_model_when_research_failed(monkeypatch):
    structured_llm = _stub_llm(monkeypatch, extraction=_extraction())

    result = report(_base_state(business_name="", competitors=[]))

    structured_llm.invoke.assert_not_called()
    assert "draft" not in result
    assert "research did not return" in result["errors"][0]


def test_report_skips_the_model_when_every_question_failed(monkeypatch):
    structured_llm = _stub_llm(monkeypatch, extraction=_extraction())

    result = report(_base_state(prospect_visibility={
        "total_prospect_score": None,
        "query_breakdown": {},
        "failed_queries": {"best widget maker": "rate limited"},
    }))

    structured_llm.invoke.assert_not_called()
    assert "draft" not in result
    assert "all 1 visibility questions failed" in result["errors"][0]


def test_report_prompt_includes_the_breakdown_and_the_limits_of_the_audit(monkeypatch):
    structured_llm = _stub_llm(monkeypatch, extraction=_extraction())

    report(_base_state(
        llms_txt={"exists": True},
        prospect_visibility={"total_prospect_score": 50, "query_breakdown": {"q1": 1, "q2": 0}},
    ))

    system, user = [message["content"] for message in structured_llm.invoke.call_args.args[0]]
    assert "Technical points: 6/6" in user
    assert "Visibility points: 2/4" in user
    assert f"one model's training data ({VISIBILITY_MODEL}, web search off), not live AI search" in user
    assert "Only the submitted page was read" in user
    assert "Competitor websites weren't audited" in user
    assert "Some paths may still be blocked" in user
    assert "asking the same questions again can't show whether a change worked" in user
    assert "A file that wasn't found may still exist" in user
    assert "Never call it a technical score" in system
    assert "Never present them as all AI search" in system
    assert "Never state or suggest a cause that wasn't measured" in system
    assert "Present recommendations as things to test" in system


def test_report_asks_the_api_to_enforce_the_output_format(monkeypatch):
    _stub_llm(monkeypatch, extraction=_extraction())

    report(_base_state())

    llm = report_module.ChatAnthropic.return_value
    llm.with_structured_output.assert_called_once_with(ReportOutput, method="json_schema")


def test_report_prompt_has_the_citation_data_only_when_web_search_was_on(monkeypatch):
    structured_llm = _stub_llm(monkeypatch, extraction=_extraction())

    report(_base_state())
    assert "cited" not in structured_llm.invoke.call_args.args[0][1]["content"]

    state = _searched_state()
    result = report(state)

    user = structured_llm.invoke.call_args.args[0][1]["content"]
    assert json.dumps(citation_evidence(state)) in user
    assert '"business_website_cited_in_percent_of_answers": 100.0' in user
    assert '"country_search_results_were_localised_to": "GB"' in user
    assert "only mentions are part of the overall score" in user
    assert result["overall_score"] == 5  # cited in every answer, but still 0 visibility points


def test_report_is_told_not_to_suggest_outreach_to_competitors_only_when_web_search_was_on(monkeypatch):
    structured_llm = _stub_llm(monkeypatch, extraction=_extraction())

    report(_searched_state())
    system = structured_llm.invoke.call_args.args[0][0]["content"]
    assert "Cited websites may belong to competitors" in system
    assert "Never suggest outreach to, or partnerships with, a competitor's website" in system

    report(_base_state())
    assert "outreach" not in structured_llm.invoke.call_args.args[0][0]["content"]


def test_the_limits_say_what_web_search_answers_cannot_show():
    limits = " ".join(audit_limits("model-x", True))

    for other in ("ChatGPT", "Perplexity", "Gemini", "Google AI Overviews", "the Claude app"):
        assert other in limits
    assert "model-x, through the Claude API with web search on" in limits
    assert "Results can change from day to day" in limits
    assert "not why it was chosen" in limits
    assert "can't show why a website wasn't found" in limits
    assert "training data" not in limits


def test_report_prompt_contains_every_shared_limit(monkeypatch):
    structured_llm = _stub_llm(monkeypatch, extraction=_extraction())

    report(_searched_state())

    user = structured_llm.invoke.call_args.args[0][1]["content"]
    for limit in audit_limits(VISIBILITY_MODEL, True):
        assert limit in user
    assert "with web search on" in user

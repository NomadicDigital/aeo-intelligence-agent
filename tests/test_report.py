from unittest.mock import MagicMock

from agents import report as report_module
from agents.report import ReportOutput, calculate_score, report, score_breakdown
from agents.visibility_analysis import VISIBILITY_MODEL, WEB_SEARCH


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

    # 3 (schema) + 2 * 4/5 (robots, 4 of 5 AI crawlers allowed) = 4.6 -> 5
    assert score == 5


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
        key_improvements="1. Do X\n2. Do Y",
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
    }
    state.update(overrides)
    return state


def test_report_success_generates_pdf(monkeypatch):
    _stub_llm(monkeypatch, extraction=_extraction())
    monkeypatch.setattr(report_module, "generate_pdf", MagicMock(return_value="/tmp/report.pdf"))

    result = report(_base_state())

    assert result["overall_score"] == 5
    assert result["pdf_path"] == "/tmp/report.pdf"
    assert "errors" not in result


def test_report_uses_the_calculated_score_not_the_models(monkeypatch):
    # The model returns a score anyway: it must not reach the result or the PDF
    structured_llm = _stub_llm(monkeypatch, extraction=_extraction(overall_score=2))
    generate_pdf = MagicMock(return_value="/tmp/report.pdf")
    monkeypatch.setattr(report_module, "generate_pdf", generate_pdf)

    result = report(_base_state(prospect_visibility={"total_prospect_score": 100}))

    # 3 (schema) + 2 (robots) + 4 (visibility) = 9
    assert result["overall_score"] == 9
    assert generate_pdf.call_args.kwargs["overall_score"] == 9
    assert "9/10" in structured_llm.invoke.call_args.args[0][1]["content"]
    assert "overall_score" not in ReportOutput.model_fields


def test_report_retries_structured_output_on_validation_error(monkeypatch):
    extraction = _extraction()
    structured_llm = _stub_llm(monkeypatch, side_effect=[ValueError("missing quick_win"), extraction])
    monkeypatch.setattr(report_module, "generate_pdf", MagicMock(return_value="/tmp/report.pdf"))

    result = report(_base_state())

    assert structured_llm.invoke.call_count == 2
    assert result["overall_score"] == 5
    assert result["pdf_path"] == "/tmp/report.pdf"


def test_report_keeps_the_calculated_score_after_exhausting_retries(monkeypatch):
    _stub_llm(monkeypatch, side_effect=ValueError("missing quick_win"))

    result = report(_base_state())

    assert "errors" in result
    assert result["overall_score"] == 5
    assert "pdf_path" not in result


def test_report_captures_pdf_generation_failure(monkeypatch):
    _stub_llm(monkeypatch, extraction=_extraction())
    monkeypatch.setattr(report_module, "generate_pdf", MagicMock(side_effect=RuntimeError("weasyprint failed")))

    result = report(_base_state())

    assert result["overall_score"] == 5
    assert "pdf_path" not in result
    assert "errors" in result
    assert "weasyprint failed" in result["errors"][0]


def test_report_skips_llm_and_pdf_when_research_failed(monkeypatch):
    structured_llm = _stub_llm(monkeypatch, extraction=_extraction())
    generate_pdf = MagicMock(return_value="/tmp/report.pdf")
    monkeypatch.setattr(report_module, "generate_pdf", generate_pdf)

    result = report(_base_state(business_name="", competitors=[]))

    structured_llm.invoke.assert_not_called()
    generate_pdf.assert_not_called()
    assert "pdf_path" not in result
    assert "research did not return" in result["errors"][0]


def test_report_skips_llm_and_pdf_when_every_question_failed(monkeypatch):
    structured_llm = _stub_llm(monkeypatch, extraction=_extraction())
    generate_pdf = MagicMock(return_value="/tmp/report.pdf")
    monkeypatch.setattr(report_module, "generate_pdf", generate_pdf)

    result = report(_base_state(prospect_visibility={
        "total_prospect_score": None,
        "query_breakdown": {},
        "failed_queries": {"best widget maker": "rate limited"},
    }))

    structured_llm.invoke.assert_not_called()
    generate_pdf.assert_not_called()
    assert "pdf_path" not in result
    assert "all 1 visibility questions failed" in result["errors"][0]


def test_report_prompt_includes_the_breakdown_and_the_limits_of_the_audit(monkeypatch):
    structured_llm = _stub_llm(monkeypatch, extraction=_extraction())
    generate_pdf = MagicMock(return_value="/tmp/report.pdf")
    monkeypatch.setattr(report_module, "generate_pdf", generate_pdf)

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

    # The PDF names the model and web search status that were actually used
    assert generate_pdf.call_args.kwargs["visibility_model"] == VISIBILITY_MODEL
    assert generate_pdf.call_args.kwargs["web_search"] is WEB_SEARCH


def test_report_asks_the_api_to_enforce_the_output_format(monkeypatch):
    _stub_llm(monkeypatch, extraction=_extraction())
    monkeypatch.setattr(report_module, "generate_pdf", MagicMock(return_value="/tmp/report.pdf"))

    report(_base_state())

    llm = report_module.ChatAnthropic.return_value
    llm.with_structured_output.assert_called_once_with(ReportOutput, method="json_schema")

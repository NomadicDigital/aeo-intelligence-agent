from unittest.mock import MagicMock

from agents import render_pdf as render_pdf_module
from agents.render_pdf import render_pdf

STATE = {
    "business_name": "Acme Co",
    "input_url": "https://example.com",
    "audit_date": "2026-12-21T11:27:51+00:00",
    "overall_score": 5,
    "draft": {
        "high_level_summary": "Summary",
        "key_improvements": [{"title": "Do X", "description": "Because Y"}],
        "visibility_insight": "Insight",
        "quick_win": "Win",
    },
    "robots_txt": {"exists": True},
    "llms_txt": {"exists": False},
    "llms_full_txt": {"exists": False},
    "schema": {"exists": True},
    "prospect_visibility": {"total_prospect_score": 50.0, "query_breakdown": {"q1": 1, "q2": 0}},
    "competitor_visibility": {"Widget Corp": 50.0},
    "visibility_model": "model-x",
    "web_search": True,
    "country": "GB",
    "citations": {"prospect_citation_rate": 50.0},
    "found_in_search": {"prospect_found_rate": 50.0},
}


def test_render_pdf_uses_the_draft_and_what_the_audit_recorded(monkeypatch):
    generate_pdf = MagicMock(return_value="/tmp/report.pdf")
    monkeypatch.setattr(render_pdf_module, "generate_pdf", generate_pdf)

    assert render_pdf(STATE) == {"pdf_path": "/tmp/report.pdf"}

    # The model, web search settings and date are the audit's own, not today's settings
    expected = {key: value for key, value in STATE.items() if key != "draft"}
    assert generate_pdf.call_args.kwargs == {**expected, **STATE["draft"]}


def test_render_pdf_captures_a_pdf_generation_failure(monkeypatch):
    monkeypatch.setattr(render_pdf_module, "generate_pdf", MagicMock(side_effect=RuntimeError("weasyprint failed")))

    assert render_pdf(STATE) == {"errors": ["PDF generation failed: weasyprint failed"]}

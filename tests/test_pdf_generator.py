from unittest.mock import MagicMock

import pytest

import pdf_generator


@pytest.fixture
def render(monkeypatch, tmp_path):
    """Returns the HTML that generate_pdf would turn into a PDF."""
    html = MagicMock()
    monkeypatch.setattr(pdf_generator, "HTML", html)
    monkeypatch.setattr(pdf_generator, "REPORTS_DIR", tmp_path)

    def _render(prospect_visibility):
        pdf_generator.generate_pdf(
            business_name="Acme Co",
            input_url="https://example.com",
            overall_score=5,
            high_level_summary="Summary",
            key_improvements=[],
            visibility_insight="Insight",
            quick_win="Win",
            robots_txt={"exists": True},
            llms_txt={"exists": False},
            llms_full_txt={"exists": False},
            schema={"exists": True},
            prospect_visibility=prospect_visibility,
            competitor_visibility={"Widget Corp": 50.0},
        )
        return html.call_args.kwargs["string"]

    return _render


def test_pdf_shows_how_many_questions_failed(render):
    html = render({
        "total_prospect_score": 50.0,
        "query_breakdown": {"q1": 1, "q2": 0},
        "failed_queries": {"q3": "rate limited"},
    })

    assert "2 QUERIES SCORED · 1 FAILED" in html


def test_pdf_does_not_mention_failures_when_there_are_none(render):
    html = render({"total_prospect_score": 50.0, "query_breakdown": {"q1": 1, "q2": 0}, "failed_queries": {}})

    assert "2 BENCHMARK QUERIES" in html
    assert "FAILED" not in html

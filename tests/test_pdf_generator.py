from unittest.mock import MagicMock

import pytest

import pdf_generator
import weasyprint  # must come after pdf_generator, which sets its library path on macOS
from weasyprint.urls import URLFetcher


@pytest.fixture
def render(monkeypatch, tmp_path):
    """Returns the HTML that generate_pdf would turn into a PDF."""
    html = MagicMock()
    monkeypatch.setattr(pdf_generator, "HTML", html)
    monkeypatch.setattr(pdf_generator, "REPORTS_DIR", tmp_path)

    def _render(prospect_visibility, business_name="Acme Co", input_url="https://example.com", web_search=False,
                audit_date="2026-12-21T11:27:51+00:00", overall_score=5, found=True):
        pdf_generator.generate_pdf(
            business_name=business_name,
            input_url=input_url,
            overall_score=overall_score,
            high_level_summary="Summary",
            key_improvements=[],
            visibility_insight="Insight",
            quick_win="Win",
            robots_txt={"exists": found},
            llms_txt={"exists": False},
            llms_full_txt={"exists": False},
            schema={"exists": found},
            prospect_visibility=prospect_visibility,
            competitor_visibility={"Widget Corp": 50.0},
            visibility_model="model-x",
            web_search=web_search,
            audit_date=audit_date,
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

    assert "2 QUERIES SCORED" in html
    assert "FAILED" not in html


def test_pdf_presents_recommendations_as_tests_not_fixes(render):
    html = render({"total_prospect_score": 50.0, "query_breakdown": {"q1": 1, "q2": 0}, "failed_queries": {}})
    body = html[html.index("<body>"):]

    assert "What to test, in priority order." in body
    assert "What to fix" not in body
    assert "the fixes implemented" not in body
    # llms-full.txt couldn't be fetched, which doesn't prove that it doesn't exist
    assert "not found" in body


def test_pdf_says_robots_txt_and_schema_were_not_found_rather_than_missing(render):
    html = render({"total_prospect_score": 50.0, "query_breakdown": {"q1": 1}, "failed_queries": {}}, found=False)
    body = html[html.index("<body>"):]

    assert body.count('<span class="check__status">not found</span>') == 4
    assert "missing" not in body


@pytest.mark.parametrize("overall_score, result", [(7, "Strong"), (6, "Mixed"), (4, "Mixed"), (3, "Weak")])
def test_pdf_score_label_covers_the_whole_audit(render, overall_score, result):
    html = render(
        {"total_prospect_score": 50.0, "query_breakdown": {"q1": 1}, "failed_queries": {}}, overall_score=overall_score,
    )

    assert f'<div class="score-verdict">{result} result on the checks in this audit</div>' in html


@pytest.mark.parametrize("web_search, expected", [(False, "off"), (True, "on")])
def test_pdf_states_the_model_and_web_search_status(render, web_search, expected):
    html = render(
        {"total_prospect_score": 50.0, "query_breakdown": {"q1": 1, "q2": 0}, "failed_queries": {}},
        web_search=web_search,
    )

    assert f"Model: model-x · Web search: {expected}" in html


def test_pdf_shows_the_audit_date_not_the_date_it_was_created(render):
    html = render(
        {"total_prospect_score": 50.0, "query_breakdown": {"q1": 1}, "failed_queries": {}},
        audit_date="2020-02-01T23:30:00+00:00",
    )

    assert "<dt>AUDITED</dt><dd class=\"muted\">01 February 2020</dd>" in html


@pytest.mark.parametrize("business_name, input_url", [
    ("QuickBooks UK", "https://quickbooks.intuit.com/uk/"),
    (
        "The Worshipful Company of Chartered Accountants, Bookkeepers and Payroll Professionals",
        "https://www.worshipful-company-of-chartered-accountants.example.co.uk/services/" + "a" * 120,
    ),
])
def test_page_1_text_stays_inside_the_page(render, business_name, input_url):
    html = render(
        {"total_prospect_score": 50.0, "query_breakdown": {"q1": 1, "q2": 0}, "failed_queries": {}},
        business_name=business_name,
        input_url=input_url,
    )

    # Checks where the text is drawn: clipped text is still in the HTML and the PDF
    # Only data: URLs (the logo) are loaded, not the web fonts, so the test stays offline
    fetcher = URLFetcher(allowed_protocols=["data"])
    page = weasyprint.HTML(string=html, url_fetcher=fetcher).render().pages[0]
    lines = [box for box in page._page_box.descendants() if hasattr(box, "text") and box.text.strip()]
    assert "".join(input_url.split()) in "".join(line.text for line in lines).replace(" ", "")
    assert [line.text for line in lines if line.position_x + line.width > page.width] == []

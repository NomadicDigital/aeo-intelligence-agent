from unittest.mock import MagicMock

import pytest

import pdf_generator
from audit_limits import web_search_limits
import weasyprint  # must come after pdf_generator, which sets its library path on macOS
from weasyprint.urls import URLFetcher


@pytest.fixture
def render(monkeypatch, tmp_path):
    """Returns the HTML that generate_pdf would turn into a PDF."""
    html = MagicMock()
    monkeypatch.setattr(pdf_generator, "HTML", html)
    monkeypatch.setattr(pdf_generator, "REPORTS_DIR", tmp_path)

    def _render(prospect_visibility, business_name="Acme Co", input_url="https://example.com", web_search=False,
                audit_date="2026-12-21T11:27:51+00:00", overall_score=5, found=True, country=None, citations=None, found_rate=50.0):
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
            country=country,
            citations=citations,
            found_in_search={"prospect_found_rate": found_rate} if citations else None,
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


@pytest.mark.parametrize("overall_score, width", [(9.5, 95), (8, 80), (10, 100)])
def test_pdf_shows_the_score_as_it_was_calculated(render, overall_score, width):
    html = render(VISIBILITY, overall_score=overall_score)

    assert f'<div class="score-num">{overall_score}</div>' in html
    assert f'<div class="score-fill" style="width:{width}%"></div>' in html


@pytest.mark.parametrize("overall_score, result", [
    (7, "Strong"), (6.9, "Mixed"), (6, "Mixed"), (4, "Mixed"), (3.9, "Weak"), (3, "Weak"),
])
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


def _pages(html):
    # Only data: URLs (the logo) are loaded, not the web fonts, so the test stays offline
    fetcher = URLFetcher(allowed_protocols=["data"])
    return weasyprint.HTML(string=html, url_fetcher=fetcher).render().pages


def _lines(page):
    """Where each line of text is drawn. Clipped text is still in the HTML and the PDF, so those can't show it."""
    return [box for box in page._page_box.descendants(placeholders=True) if hasattr(box, "text") and box.text.strip()]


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

    page, *_ = _pages(html)
    lines = _lines(page)
    assert "".join(input_url.split()) in "".join(line.text for line in lines).replace(" ", "")
    assert [line.text for line in lines if line.position_x + line.width > page.width] == []


VISIBILITY = {"total_prospect_score": 50.0, "query_breakdown": {"q1": 1, "q2": 0, "q3": 1, "q4": 0}, "failed_queries": {}}


def _citations(*domains, rate=25.0, not_searched=("q4",)):
    return {
        "prospect_citation_rate": rate,
        "answered_without_searching": list(not_searched),
        "cited_domains": [{"domain": name, "questions": count} for name, count in domains],
    }


def test_pdf_says_robots_txt_does_not_block_the_whole_site_rather_than_allowed(render):
    html = render(VISIBILITY)

    assert '<span class="check__status">not blocked site-wide</span>' in html
    assert ">allowed<" not in html


def test_pdf_has_a_page_about_citations_when_web_search_was_on(render):
    html = render(
        VISIBILITY, input_url="https://www.acme.com/uk/", web_search=True, country="GB",
        citations=_citations(("widget.com", 3), ("shop.acme.com", 1), ("notacme.com", 1)), found_rate=75.0,
    )

    assert '<div class="stat__value">GB</div>' in html
    assert '<div class="stat__value">3 of 4</div>' in html  # answers that used web search
    assert '<div class="stat__value">25%</div>' in html
    assert "The audited site is acme.com and its subdomains. Neither percentage is part of the overall score." in html
    assert '<div class="stat__value">75%</div>' in html
    assert "of answers found the audited site in a search" in html
    assert '<span class="bar__name">widget.com</span><span class="bar__pct">3 of 4 answers</span>' in html
    # Only the prospect's own site is highlighted: its row here and its visibility bar on page 1
    assert html.count('<div class="bar bar--self">') == 2
    for limit in web_search_limits("model-x"):
        assert limit in html
    assert [f"0{number} / 03" in html for number in (1, 2, 3)] == [True] * 3


def test_pdf_has_no_page_about_citations_when_web_search_was_off(render):
    html = render(VISIBILITY)
    body = html[html.index("<body>"):]

    assert "cited" not in body.lower()
    assert "01 / 02" in body and "02 / 02" in body
    assert len(_pages(html)) == 2


def test_pdf_handles_answers_that_cite_nothing(render):
    html = render(VISIBILITY, web_search=True, citations=_citations(rate=0.0, not_searched=("q1", "q2", "q3", "q4")))

    assert "No websites were cited." in html
    assert '<div class="stat__value">0 of 4</div>' in html
    assert '<div class="stat__value">not set</div>' in html  # no country was given


def test_citations_page_text_stays_inside_the_page(render):
    # Worst case: a long audited site, a long business name and more long domains than the page shows
    long = "a-very-long-subdomain-for-a-comparison-site.accounting-software-reviews-for-small-businesses.example"
    pages = _pages(render(
        VISIBILITY, web_search=True, country="GB",
        business_name="The Worshipful Company of Chartered Accountants, Bookkeepers and Payroll Professionals",
        input_url=f"https://{long}.co.uk/uk/",
        citations=_citations(*[(f"{number}.{long}.co.uk", 1) for number in range(15)]),
    ))

    assert len(pages) == 3
    lines = _lines(pages[1])
    drawn = "".join(line.text for line in lines).replace(" ", "")
    assert f"6.{long}.co.uk" in drawn and f"7.{long}.co.uk" not in drawn
    assert "7OF15SHOWN" in drawn
    assert [line.text for line in lines if line.position_x + line.width > pages[1].width] == []
    # The footer is fixed to the bottom of the page, so the rest must end above it
    footer_top = min(line.position_y for line in lines if "CONFIDENTIAL" in line.text)
    content = [line for line in lines if line.position_y < footer_top]
    assert "found in a search." in " ".join(line.text for line in content)
    assert max(line.position_y + line.height for line in content) < footer_top
    [limits] = [
        box for box in pages[1]._page_box.descendants() if box.element is not None and box.element.get("class") == "insight"
    ]
    assert limits.position_y + limits.margin_height() < footer_top  # the shaded box as well as its text

import pytest

from citations import domain, is_on_site, is_under_path, score_citations, score_found

SITE = "https://quickbooks.intuit.com/uk/"


def _searches(*cited, found=(), status="searched"):
    return {
        "status": status, "queries": ["query"], "error_codes": [],
        "found": [{"url": url, "title": "Title"} for url in found],
        "citations": [{"url": url, "title": "Title", "cited_text": "Quote"} for url in cited],
    }


@pytest.mark.parametrize("url, expected", [
    ("https://quickbooks.intuit.com/uk/accounting/", True),
    ("https://quickbooks.intuit.com/us/", True),  # another market, but the same site
    ("http://WWW.QuickBooks.Intuit.com:443/", True),
    ("https://community.quickbooks.intuit.com/", True),
    ("https://turbotax.intuit.com/", False),
    ("https://notquickbooks.intuit.com/", False),
    ("https://intuit.com/quickbooks.intuit.com/", False),
    ("https://quickbooks.intuit.com.example.com/", False),
    ("https://example.com/?u=https://quickbooks.intuit.com/", False),
    ("not a url", False),
    ("https://[broken/", False),
])
def test_only_the_audited_hostname_and_its_subdomains_match(url, expected):
    assert is_on_site(url, SITE) is expected


def test_www_is_ignored_on_the_audited_site_too():
    assert is_on_site("https://sage.com/en-gb/", "https://www.sage.com/")
    assert domain("https://www.sage.com/en-gb/") == "sage.com"


@pytest.mark.parametrize("url, expected", [
    ("https://quickbooks.intuit.com/uk", True),
    ("https://quickbooks.intuit.com/uk/vat/?a=1", True),
    ("https://quickbooks.intuit.com/ukraine/", False),
    ("https://quickbooks.intuit.com/us/", False),
    ("https://quickbooks.intuit.com/learn-support/en-uk/", False),
    ("https://community.quickbooks.intuit.com/uk/", False),  # another hostname, so not the audited path
])
def test_pages_under_the_audited_path(url, expected):
    assert is_under_path(url, SITE) is expected


def test_every_page_is_under_the_path_when_a_whole_site_was_audited():
    assert is_under_path("https://acme.com/blog/", "https://www.acme.com")


def test_citations_are_counted_once_per_question_and_kept_apart_from_mentions():
    uk, us = "https://quickbooks.intuit.com/uk/", "https://quickbooks.intuit.com/us/"
    scores = score_citations(SITE, {"q1": 1, "q2": 1, "q3": 0, "q4": 0}, {
        "q1": _searches(uk, uk + "#prices", us, "https://www.xero.com/a", "https://xero.com/b"),
        "q2": _searches("https://www.xero.com/a", "https://gov.uk/"),
        "q3": _searches(uk),
        "q4": _searches(status="answered without searching"),
    })

    assert scores == {
        "prospect_citation_rate": 50.0,
        "cited": {"q1": 1, "q2": 0, "q3": 1, "q4": 0},
        "mentioned_not_cited": ["q2"],
        "cited_not_mentioned": ["q3"],
        "answered_without_searching": ["q4"],
        "prospect_pages": [
            {"url": uk, "questions": 2, "under_audited_path": True},
            {"url": us, "questions": 1, "under_audited_path": False},
        ],
        # Ties are in alphabetical order, so the same audit always gives the same result
        "cited_domains": [
            {"domain": "quickbooks.intuit.com", "questions": 2},
            {"domain": "xero.com", "questions": 2},
            {"domain": "gov.uk", "questions": 1},
        ],
    }


def test_a_page_found_in_search_but_not_cited_does_not_count():
    scores = score_citations(SITE, {"q1": 0}, {"q1": _searches("https://gov.uk/", found=[SITE])})

    assert scores["prospect_citation_rate"] == 0
    assert scores["prospect_pages"] == []
    assert scores["cited_domains"] == [{"domain": "gov.uk", "questions": 1}]


def test_failed_questions_are_left_out():
    scores = score_citations(SITE, {"q1": 0}, {"q1": _searches(SITE), "q2": _searches(status="failed")})

    assert scores["prospect_citation_rate"] == 100.0
    assert scores["cited"] == {"q1": 1}


def test_nothing_is_measured_when_every_question_failed():
    scores = score_citations(SITE, {}, {"q1": _searches(status="failed")})

    assert scores["prospect_citation_rate"] is None
    assert score_found(SITE, {}, {"q1": _searches(status="failed")})["prospect_found_rate"] is None


def test_found_but_not_cited_is_kept_apart_from_never_found():
    page, other = "https://quickbooks.intuit.com/us/", "https://turbotax.intuit.com/"
    searches = {
        "q1": _searches(page, found=[other, page]),
        "q2": _searches("https://gov.uk/", found=["https://community.quickbooks.intuit.com/", "https://gov.uk/"]),
        "q3": _searches("https://gov.uk/", found=["https://gov.uk/", other]),  # a sister brand isn't the site
        "q4": _searches(status="answered without searching"),
        "q5": _searches(found=[page], status="failed"),  # not answered, so not counted
    }

    assert score_found(SITE, {"q1": 1, "q2": 0, "q3": 0, "q4": 0}, searches) == {
        "prospect_found_rate": 50.0,
        "found": {"q1": 1, "q2": 1, "q3": 0, "q4": 0},
        "found_not_cited": ["q2"],
        "searched_not_found": ["q3"],  # q4 never searched, so its site can't have been missed
    }

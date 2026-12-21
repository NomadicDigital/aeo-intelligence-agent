from unittest.mock import MagicMock

import pytest

from agents import reviewer as reviewer_module
from agents.reviewer import ReviewOutput, build_evidence, flagged_claims, reviewer, unchecked_text
from audit_limits import audit_limits
from citations import citation_evidence, score_citations, score_found

DRAFT = {
    "high_level_summary": 'Acme was named in 1 of 2 answers, including "best widget maker".',
    "key_improvements": [{"title": "Test a widget guide", "description": "Acme wasn't named for repairs."}],
    "visibility_insight": "Acme trails Widget Corp.",
    "quick_win": "Test the guide first.",
}


def _state(**overrides):
    state = {
        "input_url": "https://example.com",
        "business_name": "Acme Co",
        "brand_aliases": ["Acme"],
        "description": "Widgets",
        "competitors": ["Widget Corp"],
        "core_queries": ["best widget maker", "widget repairs", "cheap widgets"],
        "robots_txt": {"exists": True, "allowed_ai_crawlers": ["GPTBot"], "blocked_ai_crawlers": ["ClaudeBot"]},
        "llms_txt": {"exists": False},
        "llms_full_txt": {"exists": False},
        "schema": {"exists": True, "schema_type": ["Organization"]},
        "prospect_visibility": {
            "total_prospect_score": 50.0,
            "query_breakdown": {"best widget maker": 1, "widget repairs": 0},
            "failed_queries": {"cheap widgets": "rate limited"},
        },
        "competitor_visibility": {"Widget Corp": 100.0},
        "raw_answers": {"best widget maker": "Acme or Widget Corp", "widget repairs": "Widget Corp"},
        "visibility_model": "model-x",
        "web_search": False,
        "overall_score": 7,
        "draft": DRAFT,
    }
    state.update(overrides)
    return state


@pytest.fixture
def model(monkeypatch):
    """The reviewer's structured model. By default it returns no claims."""
    llm = MagicMock()
    monkeypatch.setattr(reviewer_module, "ChatAnthropic", MagicMock(return_value=llm))
    structured = llm.with_structured_output.return_value
    structured.invoke.return_value = ReviewOutput(claims=[])
    return structured


def _claims(*claims):
    return ReviewOutput(claims=[{"quote": q, "evidence": "Because", "verdict": v} for q, v in claims])


def test_reviewer_returns_a_verdict_for_each_claim_and_changes_nothing_else(model):
    model.invoke.return_value = _claims(
        ("Acme trails Widget Corp.", "supported"),
        ("Acme wasn't named for repairs.", "contradicted"),
        ("Test the guide first.", "unsupported"),
    )
    state = _state()

    result = reviewer(state)

    # Only the review is returned, so the draft and score can't change
    assert list(result) == ["review"]
    assert state == _state()
    review = result["review"]
    assert review["status"] == "reviewed"
    assert review["claims"][0] == {
        "quote": "Acme trails Widget Corp.", "evidence": "Because", "verdict": "supported", "quote_in_draft": True,
    }
    assert [c["verdict"] for c in flagged_claims(review)] == ["contradicted", "unsupported"]


@pytest.mark.parametrize("quote", [
    "Acme leads Widget Corp.",  # invented
    "acme trails widget corp.",  # not the exact words
    "Acme trails Widget Corp. Acme wasn't named for repairs.",  # two fields joined together
    " ",
])
def test_a_quote_that_is_not_in_the_draft_is_flagged_even_if_supported(model, quote):
    model.invoke.return_value = _claims((quote, "supported"), ('including "best widget maker"', "supported"))

    review = reviewer(_state())["review"]

    assert [c["quote_in_draft"] for c in review["claims"]] == [False, True]
    assert [c["quote"] for c in flagged_claims(review)] == [quote]


def test_a_failed_review_is_not_a_pass(model):
    model.invoke.side_effect = RuntimeError("overloaded")

    review = reviewer(_state())["review"]

    assert review["status"] == "not reviewed"
    assert review["claims"] == []
    assert review["error"] == "overloaded"
    assert model.invoke.call_count == 1  # one paid call, never retried here


def test_a_review_with_no_claims_is_not_a_pass(model):
    review = reviewer(_state())["review"]

    assert review["status"] == "not reviewed"
    assert "no claims" in review["error"]


def test_the_reviewer_sees_all_the_evidence_and_the_draft(model):
    reviewer(_state())

    system, user = [message["content"] for message in model.invoke.call_args.args[0]]
    for expected in (
        '"technical_points_out_of_6": 4.6',  # 3 (schema) + 2 * 4/5 (one crawler blocked)
        '"visibility_points_out_of_4": 2.0',
        '"overall_score_out_of_10": 7',
        '"ClaudeBot"',
        '"Organization"',
        '"Widget Corp": 100.0',
        '"widget repairs": "Widget Corp"',  # a raw answer
        '"cheap widgets": "rate limited"',  # a failed question
        DRAFT["high_level_summary"],  # exactly as written, without escaped quotation marks
        DRAFT["key_improvements"][0]["description"],
    ):
        assert expected in user
    for limit in audit_limits("model-x", False):
        assert limit in user


def test_the_reviewer_gets_the_same_citation_data_as_the_report(model):
    questions = ["best widget maker", "widget repairs"]
    searches = {question: {
        "status": "searched",
        "found": [{"url": "https://example.com/widgets", "title": "Title"}],
        "citations": [{"url": "https://www.widget.com/a", "title": "Title", "cited_text": "Quote"}],
    } for question in questions}
    citations = score_citations("https://example.com", {question: 1 for question in questions}, searches)
    state = _state(
        web_search=True, country="GB", web_searches=searches, citations=citations,
        found_in_search=score_found("https://example.com", citations["cited"], searches),
    )

    assert build_evidence(state)["websites_cited_in_the_answers"] == citation_evidence(state)
    assert "websites_cited_in_the_answers" not in build_evidence(_state())

    reviewer(state)
    user = model.invoke.call_args.args[0][1]["content"]
    assert '"widget.com": 2' in user
    assert '"business_website_found_in_search_for_percent_of_answers": 100.0' in user
    for limit in audit_limits("model-x", True):
        assert limit in user


def test_the_reviewer_asks_the_api_to_enforce_the_output_format(model):
    reviewer(_state())

    assert reviewer_module.ChatAnthropic.call_args.kwargs["model"] == "claude-sonnet-5"
    llm = reviewer_module.ChatAnthropic.return_value
    llm.with_structured_output.assert_called_once_with(ReviewOutput, method="json_schema")


def _unchecked(insight, *quotes, **other_fields):
    """What is left unchecked in a draft that only has text in the fields given."""
    draft = {"high_level_summary": "", "key_improvements": [], "visibility_insight": insight, "quick_win": "", **other_fields}
    return unchecked_text(draft, [{"quote": quote} for quote in quotes])


def test_the_skipped_zoho_books_claim_is_shown():
    # The exact text and quotes from a live audit. Zoho Books was tied, not ahead, and nothing showed it was skipped
    insight = (
        "At 50.0% visibility, QuickBooks UK was mentioned less often than Xero and Wave (87.5% each) and Zoho Books "
        "(50.0%, tied), but more often than Sage 50 (37.5%) and FreshBooks (25.0%) in the answers tested."
    )

    assert _unchecked(
        insight,
        "At 50.0% visibility, QuickBooks UK was mentioned less often than Xero and Wave (87.5% each)",
        "but more often than Sage 50 (37.5%) and FreshBooks (25.0%) in the answers tested",
    ) == [("Visibility insight", "and Zoho Books (50.0%, tied)")]


def test_a_fully_covered_draft_has_nothing_unchecked():
    draft_quotes = [
        DRAFT["high_level_summary"], DRAFT["visibility_insight"], DRAFT["quick_win"],
        DRAFT["key_improvements"][0]["title"], DRAFT["key_improvements"][0]["description"],
    ]

    assert unchecked_text(DRAFT, [{"quote": quote} for quote in draft_quotes]) == []


def test_overlapping_quotes_cover_their_combined_text():
    assert _unchecked("Acme trails Xero and Sage today.", "Acme trails Xero", "trails Xero and Sage", "Xero") == [
        ("Visibility insight", "today."),
    ]


def test_each_quote_covers_one_place():
    text = "Acme leads. Xero trails. Acme leads."

    # Quoted once, so the repeat wasn't checked
    assert _unchecked(text, "Acme leads.", "Xero trails.") == [("Visibility insight", "Acme leads.")]
    # Quoted twice, so both were
    assert _unchecked(text, "Acme leads.", "Xero trails.", "Acme leads.") == []
    # The same applies when the repeat is in another field
    assert _unchecked("Acme leads.", "Acme leads.", quick_win="Acme leads.") == [("Test first", "Acme leads.")]
    # Repeating a quote more often than its text appears covers nothing else
    assert _unchecked("Acme leads. Xero trails.", "Acme leads.", "Acme leads.") == [("Visibility insight", "Xero trails.")]


@pytest.mark.parametrize("gap, shown", [
    (", and ", None),
    (" \u2014 while the ", None),
    ("; ", None),
    (" and 3 ", "and 3"),  # a number is never ignored
    (" (50%) ", "(50%)"),
    (" because ", "because"),  # a cause is a claim
    (" not ", "not"),
])
def test_only_punctuation_and_joining_words_are_ignored(gap, shown):
    expected = [("Visibility insight", shown)] if shown else []

    assert _unchecked(f"Acme leads{gap}Xero trails", "Acme leads", "Xero trails") == expected


def test_a_quote_that_is_not_in_the_draft_covers_nothing():
    assert _unchecked("Acme leads.", "Acme wins.", " ") == [("Visibility insight", "Acme leads.")]

import json
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

import audit
import main as api
import pdf_generator
from agents import render_pdf as render_pdf_module
from agents import report as report_module
from agents import research as research_module
from agents import reviewer as reviewer_module
from agents import technical_audit as technical_module
from agents import visibility_analysis as visibility_module
from agents.report import ReportOutput, build_user_prompt
from agents.render_pdf import render_pdf
from agents.research import ResearchExtraction
from agents.reviewer import ReviewOutput, build_evidence
from state import initial_state
from web_search_responses import found, query, real_response, response, text

URL = "https://quickbooks.intuit.com/uk/"
QUESTIONS_FILE = Path(__file__).parent.parent / "questions" / "quickbooks_uk.txt"


@pytest.fixture
def pipeline(monkeypatch, tmp_path):
    """
    The real graph with every external call replaced. Returns the visibility
    model's stub, so a test can set the answers.
    """
    page = MagicMock(markdown="content", raw_html='<script type="application/ld+json">{"@type": "Organization"}</script>')
    page.metadata.status_code = 200
    monkeypatch.setattr(research_module, "get_crawler_app", lambda: MagicMock(scrape=MagicMock(return_value=page)))

    def structured_model(output):
        llm = MagicMock()
        llm.with_structured_output.return_value.invoke.return_value = output
        return MagicMock(return_value=llm)

    monkeypatch.setattr(research_module, "ChatAnthropic", structured_model(ResearchExtraction(
        business_name="Intuit QuickBooks",
        brand_aliases=["QuickBooks"],
        parent_company="Intuit",
        description="Accounting software",
        competitors=["Xero", "Sage"],
        core_queries=["generated question"],
    )))
    monkeypatch.setattr(report_module, "ChatAnthropic", structured_model(ReportOutput(
        key_improvements=[{"title": "First", "description": "One"}, {"title": "Second", "description": "Two"}],
        high_level_summary="Summary", visibility_insight="Insight", quick_win="Win",
    )))
    monkeypatch.setattr(reviewer_module, "ChatAnthropic", structured_model(ReviewOutput(claims=[
        {"quote": "Summary", "evidence": "Matches the score", "verdict": "supported"},
        {"quote": "Win", "evidence": "Nothing shows this", "verdict": "unsupported"},
    ])))
    robots = MagicMock(status_code=200, text="User-agent: *\nDisallow: /cart/\n")
    monkeypatch.setattr(technical_module.requests, "get", MagicMock(return_value=robots))

    pdf_path = tmp_path / "report.pdf"
    pdf_path.write_bytes(b"%PDF-1.4")
    monkeypatch.setattr(render_pdf_module, "generate_pdf", MagicMock(return_value=str(pdf_path)))
    monkeypatch.setattr(audit, "OUTPUTS_DIR", tmp_path / "outputs")
    monkeypatch.setattr(api, "API_KEY", None)

    visibility_llm = MagicMock()
    visibility_llm.invoke.return_value = MagicMock(content="Try QuickBooks or Xero.")
    monkeypatch.setattr(visibility_module, "ChatAnthropic", MagicMock(return_value=visibility_llm))
    return visibility_llm


def _saved_audits():
    return [json.loads(path.read_text()) for path in audit.OUTPUTS_DIR.glob("*.json")]


def test_run_saves_the_audit_with_the_fixed_questions(pipeline, tmp_path):
    questions = tmp_path / "questions.txt"
    questions.write_text("# comment\n\nq1\nq2\nq3\n")
    pipeline.invoke.side_effect = [
        MagicMock(content="Try QuickBooks or Xero."),
        MagicMock(content="Try Xero."),
        RuntimeError("rate limited"),
    ]

    assert audit.main(["run", URL, "--questions", str(questions)]) == 0

    [saved] = _saved_audits()
    assert saved.pop("date")
    draft = {
        "high_level_summary": "Summary",
        "key_improvements": [{"title": "First", "description": "One"}, {"title": "Second", "description": "Two"}],
        "visibility_insight": "Insight",
        "quick_win": "Win",
    }
    review = saved.pop("review")
    assert review["status"] == "reviewed"
    assert review["reviewed_draft"] == draft
    assert saved == {
        "status": "pending",
        "decision": None,
        "score_decimals": 1,
        "errors": ["LLM response failed for query: q3: rate limited"],
        "original_draft": draft,
        "draft": draft,
        "url": URL,
        "model": visibility_module.VISIBILITY_MODEL,
        "web_search": False,
        "country": None,
        "web_searches": {},
        "business_name": "Intuit QuickBooks",
        "brand_aliases": ["QuickBooks"],
        "description": "Accounting software",
        "competitors": ["Xero", "Sage"],
        "questions": ["q1", "q2", "q3"],
        "answers": {"q1": "Try QuickBooks or Xero.", "q2": "Try Xero."},
        "failures": {"q3": "rate limited"},
        "technical_audit": {
            "llms_txt": True,
            "llms_full_txt": True,
            "schema": True,
            "robots_txt": True,
            "blocked_ai_crawlers": [],
            "allowed_ai_crawlers": technical_module.AI_CRAWLERS,
            "unmentioned_ai_crawlers": [],
            "schema_types": ["Organization"],
        },
        "scores": {
            "overall_score": 8,  # 1 (llms) + 3 (schema) + 2 (robots) + 50% of 4 (visibility)
            "prospect_visibility": 50.0,
            "competitor_visibility": {"Xero": 100.0, "Sage": 0.0},
            "mentioned": {"q1": 1, "q2": 0},
        },
    }
    render_pdf_module.generate_pdf.assert_not_called()


def test_run_shows_the_flagged_claims(pipeline, capsys):
    audit.main(["run", URL])

    output = capsys.readouterr().out
    assert "checked 2 claims and flagged 1" in output
    assert 'UNSUPPORTED: "Win"' in output
    assert '"Summary"' not in output
    # Two titles, two descriptions and the visibility insight aren't quoted
    assert "Parts of the draft the reviewer didn't check: 5." in output


def test_run_says_when_the_draft_was_not_reviewed(pipeline, capsys):
    reviewer_module.ChatAnthropic.side_effect = RuntimeError("overloaded")

    audit.main(["run", URL])

    assert "NOT REVIEWED: overloaded" in capsys.readouterr().out


def test_run_with_web_search_saves_the_settings_and_searches(pipeline, capsys):
    pipeline.bind_tools.return_value.invoke.side_effect = [real_response()]

    assert audit.main(["run", URL, "--web-search", "--country", "gb"]) == 0

    pipeline.invoke.assert_not_called()  # only the model with the search tool was asked
    [saved] = _saved_audits()
    assert (saved["web_search"], saved["country"]) == (True, "GB")
    assert saved["answers"]["generated question"].startswith("Based on the search results")
    searches = saved["web_searches"]["generated question"]
    assert searches["queries"] == ["Making Tax Digital Income Tax sole trader software"]
    assert "encrypted" not in json.dumps(saved)
    assert "web search on (GB)" in capsys.readouterr().out


@pytest.mark.parametrize("options, problem", [
    (["--country", "GB"], "--country needs --web-search"),
    (["--web-search", "--country", "Britain"], "not a two-letter ISO country code"),
    (["--web-search", "--country", "UK"], "the United Kingdom is GB"),
])
def test_run_rejects_a_country_it_cannot_use_before_calling_anything(pipeline, capsys, options, problem):
    with pytest.raises(SystemExit):
        audit.main(["run", URL, *options])

    assert problem in capsys.readouterr().err
    research_module.ChatAnthropic.assert_not_called()


def test_run_uses_the_fixed_competitors_in_place_of_the_generated_ones(pipeline, tmp_path):
    competitors = tmp_path / "competitors.txt"
    competitors.write_text("# brands\n\nSage\nZoho\nSage\n")
    pipeline.invoke.return_value = MagicMock(content="Try Sage Payroll or Zoho Invoice.")

    assert audit.main(["run", URL, "--competitors", str(competitors)]) == 0

    [saved] = _saved_audits()
    assert saved["competitors"] == ["Sage", "Zoho"]
    # A brand name counts whichever of its products the answer names
    assert saved["scores"]["competitor_visibility"] == {"Sage": 100.0, "Zoho": 100.0}


def test_run_uses_the_fixed_competitors_even_if_none_were_generated(pipeline, tmp_path):
    research_module.ChatAnthropic.return_value.with_structured_output.return_value.invoke.return_value.competitors = []
    competitors = tmp_path / "competitors.txt"
    competitors.write_text("Sage\n")

    assert audit.main(["run", URL, "--competitors", str(competitors)]) == 0


def test_run_rejects_an_empty_competitors_file_before_calling_anything(pipeline, tmp_path):
    empty = tmp_path / "competitors.txt"
    empty.write_text("# only a comment\n")

    with pytest.raises(ValueError, match="contains no competitors"):
        audit.main(["run", URL, "--competitors", str(empty)])

    research_module.ChatAnthropic.assert_not_called()


def test_run_uses_the_generated_competitors_by_default(pipeline):
    audit.main(["run", URL])

    assert _saved_audits()[0]["competitors"] == ["Xero", "Sage"]


def test_run_uses_the_generated_questions_by_default(pipeline):
    audit.main(["run", URL])

    assert _saved_audits()[0]["questions"] == ["generated question"]


def test_run_saves_the_failures_but_no_score_when_every_question_fails(pipeline):
    pipeline.invoke.side_effect = RuntimeError("rate limited")

    assert audit.main(["run", URL]) == 1

    [saved] = _saved_audits()
    assert saved["failures"] == {"generated question": "rate limited"}
    assert saved["scores"]["overall_score"] is None
    assert saved["scores"]["prospect_visibility"] is None


def test_run_saves_nothing_when_no_questions_were_asked(pipeline):
    # Research finds no competitors, so the graph skips the visibility step
    research_module.ChatAnthropic.return_value.with_structured_output.return_value.invoke.return_value.competitors = []

    assert audit.main(["run", URL]) == 1

    pipeline.invoke.assert_not_called()
    assert _saved_audits() == []


def test_rescore_applies_changes_to_a_saved_audit_without_calling_any_api(pipeline, monkeypatch, capsys):
    audit.main(["run", URL])
    [path] = audit.OUTPUTS_DIR.glob("*.json")
    for module in (research_module, visibility_module, report_module):
        monkeypatch.setattr(module, "ChatAnthropic", MagicMock(side_effect=AssertionError("API called")))
    monkeypatch.setattr(technical_module.requests, "get", MagicMock(side_effect=AssertionError("API called")))
    capsys.readouterr()

    assert audit.main(["rescore", str(path)]) == 0
    output = capsys.readouterr().out
    assert "Visibility: 100.0%" in output
    assert "Same as the saved scores." in output

    # Without the alias, "QuickBooks" no longer counts as "Intuit QuickBooks"
    saved = json.loads(path.read_text())
    saved["brand_aliases"] = []
    path.write_text(json.dumps(saved))

    audit.main(["rescore", str(path)])
    output = capsys.readouterr().out
    assert "Visibility: 0.0%" in output
    assert "Changed." in output


def test_api_returns_a_pdf_and_saves_no_audit(pipeline):
    response = TestClient(api.app).post("/generate_report", json={"url": URL})

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/pdf"
    assert not audit.OUTPUTS_DIR.exists()
    reviewer_module.ChatAnthropic.assert_not_called()


def test_api_returns_422_when_every_question_fails(pipeline):
    pipeline.invoke.side_effect = RuntimeError("rate limited")

    response = TestClient(api.app).post("/generate_report", json={"url": URL})

    assert response.status_code == 422
    assert "visibility could not be measured" in response.json()["detail"]


def test_api_returns_422_when_the_draft_cannot_be_written(pipeline):
    structured_llm = report_module.ChatAnthropic.return_value.with_structured_output.return_value
    structured_llm.invoke.side_effect = RuntimeError("overloaded")

    response = TestClient(api.app).post("/generate_report", json={"url": URL})

    assert response.status_code == 422
    assert response.json()["detail"] == "Report LLM response failed: overloaded"


def test_api_returns_422_when_the_pdf_cannot_be_created(pipeline):
    render_pdf_module.generate_pdf.side_effect = RuntimeError("weasyprint failed")

    response = TestClient(api.app).post("/generate_report", json={"url": URL})

    assert response.status_code == 422
    assert response.json()["detail"] == "PDF generation failed: weasyprint failed"


def test_load_questions_rejects_an_empty_file(tmp_path):
    empty = tmp_path / "questions.txt"
    empty.write_text("# only a comment\n")

    with pytest.raises(ValueError, match="no questions"):
        audit.load_lines(empty, "questions")


def test_quickbooks_uk_questions_are_non_branded():
    questions = audit.load_lines(QUESTIONS_FILE, "questions")

    assert len(questions) == 8
    assert not any(name in " ".join(questions).lower() for name in ("quickbooks", "intuit"))


def test_quickbooks_uk_competitors_are_brands_and_not_the_prospect():
    competitors = audit.load_lines(QUESTIONS_FILE.with_name("quickbooks_uk_competitors.txt"), "competitors")

    assert competitors == ["Xero", "Sage", "FreeAgent", "Wave", "Zoho", "FreshBooks"]


# --------------------------------------------------
# Citations: only when web search is on
# --------------------------------------------------

UK_PAGE = "https://quickbooks.intuit.com/uk/accounting/"


@pytest.fixture
def searched(pipeline, tmp_path, capsys):
    """The path of a pending audit with web search on. Its two answers cite QuickBooks once and mention it once."""
    pipeline.bind_tools.return_value.invoke.side_effect = [
        response(query(), found(UK_PAGE), text("This one does VAT.", UK_PAGE, "https://www.gov.uk/vat"), searches=1),
        response(query(), found(UK_PAGE), text("Try QuickBooks.", "https://www.gov.uk/mtd"), searches=1),
    ]
    questions = tmp_path / "questions.txt"
    questions.write_text("q1\nq2\n")
    assert audit.main(["run", URL, "--questions", str(questions), "--web-search", "--country", "GB"]) == 0
    capsys.readouterr()
    [path] = audit.OUTPUTS_DIR.glob("*.json")
    return path


def test_citations_are_saved_with_the_scores_but_do_not_change_the_overall_score(searched):
    scores = _read(searched)["scores"]

    assert scores["citations"] == {
        "prospect_citation_rate": 50.0,
        "cited": {"q1": 1, "q2": 0},
        "mentioned_not_cited": ["q2"],
        "cited_not_mentioned": ["q1"],
        "answered_without_searching": [],
        "prospect_pages": [{"url": UK_PAGE, "questions": 1, "under_audited_path": True}],
        "cited_domains": [{"domain": "gov.uk", "questions": 2}, {"domain": "quickbooks.intuit.com", "questions": 1}],
    }
    assert scores["found_in_search"] == {
        "prospect_found_rate": 100.0,
        "found": {"q1": 1, "q2": 1},
        "found_not_cited": ["q2"],
        "searched_not_found": [],
    }
    assert scores["mentioned"] == {"q1": 0, "q2": 1}
    assert scores["overall_score"] == 8  # 1 (llms) + 3 (schema) + 2 (robots) + 50% of 4 (mentions only)


def test_rescore_recalculates_citations_without_calling_any_api(searched, monkeypatch, capsys):
    for module in (research_module, visibility_module, report_module, reviewer_module):
        monkeypatch.setattr(module, "ChatAnthropic", MagicMock(side_effect=AssertionError("API called")))
    monkeypatch.setattr(technical_module.requests, "get", MagicMock(side_effect=AssertionError("API called")))

    assert audit.main(["rescore", str(searched)]) == 0
    output = capsys.readouterr().out
    assert "The site is quickbooks.intuit.com and its subdomains." in output
    assert "Answers whose searches found it: 100.0%" in output
    assert "Answers that cite it: 50.0%" in output
    assert "Searched, but the site wasn't found: none" in output
    assert "Found but not cited: 1\n  q2" in output
    assert "Mentioned but not cited: 1\n  q2" in output
    assert "Cited but not mentioned: 1\n  q1" in output
    assert f"{UK_PAGE} (under the audited path, answers: 1)" in output
    assert "  2  gov.uk\n  1  quickbooks.intuit.com" in output
    assert "Same as the saved scores." in output

    saved = _read(searched)
    saved["web_searches"]["q1"]["citations"] = []
    searched.write_text(json.dumps(saved))
    audit.main(["rescore", str(searched)])
    output = capsys.readouterr().out
    assert "Answers that cite it: 0.0%" in output
    assert "Changed." in output


def test_an_audit_saved_before_found_in_search_was_added_shows_it_and_can_be_approved(searched, person, capsys):
    saved = _read(searched)
    del saved["scores"]["found_in_search"]
    searched.write_text(json.dumps(saved))

    audit.main(["rescore", str(searched)])
    output = capsys.readouterr().out
    assert "Answers whose searches found it: 100.0%" in output
    assert "Same as the saved scores." in output

    assert person(searched, "approve", "Fine") == 0
    assert "Answers whose searches found it: 100.0%" in capsys.readouterr().out
    assert render_pdf_module.generate_pdf.call_args.kwargs["found_in_search"]["prospect_found_rate"] == 100.0


def test_approval_is_blocked_if_the_searches_saved_with_an_audit_no_longer_match(searched, person, capsys):
    saved = _read(searched)
    saved["web_searches"]["q1"]["found"] = []
    searched.write_text(json.dumps(saved))

    assert person(searched, "approve") == 1

    assert "the text is out of date" in capsys.readouterr().out


def test_the_saved_audit_gives_the_same_citation_evidence_and_pdf_as_the_live_one(pipeline, monkeypatch, tmp_path):
    pipeline.bind_tools.return_value.invoke.side_effect = [real_response(), response(text("Try QuickBooks."))]
    live = audit.local_app.invoke(initial_state(URL, ["q1", "q2"], web_search=True, country="GB"))
    saved = audit.state_from_audit(json.loads(json.dumps(audit.build_audit(live))))

    assert build_evidence(live)["websites_cited_in_the_answers"]["answers_that_used_web_search"] == 1
    assert build_evidence(saved) == build_evidence(live)
    assert build_user_prompt(saved, 8, 6, 2) == build_user_prompt(live, 8, 6, 2)

    html = MagicMock()
    monkeypatch.setattr(pdf_generator, "HTML", html)
    monkeypatch.setattr(pdf_generator, "REPORTS_DIR", tmp_path)
    monkeypatch.setattr(render_pdf_module, "generate_pdf", pdf_generator.generate_pdf)
    assert "pdf_path" in render_pdf(live)
    assert "pdf_path" in render_pdf(saved)
    from_live, from_saved = [call.kwargs["string"] for call in html.call_args_list]
    assert "MOST-CITED DOMAINS" in from_live
    assert from_saved == from_live


def test_review_shows_the_citations_and_the_answers_that_did_not_search(pipeline, person, capsys):
    pipeline.bind_tools.return_value.invoke.side_effect = [
        response(query(), found(UK_PAGE), text("Try QuickBooks.", UK_PAGE), searches=1),
        response(text("Try Xero.")),
    ]
    audit.save_audit(audit.build_audit(audit.local_app.invoke(
        initial_state(URL, ["q1", "q2"], web_search=True, country="GB"),
    )))
    [path] = audit.OUTPUTS_DIR.glob("*.json")

    person(path)

    output = capsys.readouterr().out
    assert "Answers that cite it: 50.0%" in output
    assert "Answered without searching the web: 1\n  q2" in output
    assert "  1  quickbooks.intuit.com" in output
    assert "asked directly with web search on (GB)" in output


def test_an_edited_draft_is_reviewed_with_the_saved_citations(searched, person, editor):
    _claims_all_supported()
    editor(lambda draft: draft.update(quick_win="Test one page"))

    assert person(searched, "edit", "yes", "approve") == 0

    assert '"gov.uk": 2' in _review_model().invoke.call_args.args[0][1]["content"]
    kwargs = render_pdf_module.generate_pdf.call_args.kwargs
    assert (kwargs["country"], kwargs["citations"]) == ("GB", _read(searched)["scores"]["citations"])


def test_a_half_point_is_kept_in_the_file_the_terminal_and_the_pdf(pipeline, person, tmp_path, capsys):
    questions = tmp_path / "questions.txt"
    questions.write_text("\n".join(f"q{number}" for number in range(8)))
    pipeline.invoke.side_effect = [MagicMock(content="Try QuickBooks.")] * 7 + [MagicMock(content="Try Xero.")]

    audit.main(["run", URL, "--questions", str(questions)])

    [path] = audit.OUTPUTS_DIR.glob("*.json")
    assert _read(path)["scores"]["overall_score"] == 9.5
    assert "Overall score: 9.5/10" in capsys.readouterr().out
    assert build_evidence(audit.state_from_audit(_read(path)))["scores"]["overall_score_out_of_10"] == 9.5
    assert person(path, "approve", "Fine") == 0
    assert "Overall score: 9.5/10" in capsys.readouterr().out
    assert render_pdf_module.generate_pdf.call_args.kwargs["overall_score"] == 9.5


def test_an_audit_saved_with_a_whole_number_score_keeps_it(pipeline, person, tmp_path, capsys):
    questions = tmp_path / "questions.txt"
    questions.write_text("\n".join(f"q{number}" for number in range(8)))
    pipeline.invoke.side_effect = [MagicMock(content="Try QuickBooks.")] * 7 + [MagicMock(content="Try Xero.")]
    audit.main(["run", URL, "--questions", str(questions)])
    [path] = audit.OUTPUTS_DIR.glob("*.json")
    saved = _read(path)
    del saved["score_decimals"]  # as saved before scores had a decimal place
    saved["scores"]["overall_score"] = 10
    path.write_text(json.dumps(saved))
    capsys.readouterr()

    audit.main(["rescore", str(path)])
    output = capsys.readouterr().out
    assert "Overall score: 10/10" in output
    assert "Same as the saved scores." in output

    assert person(path, "approve", "Fine") == 0  # its draft says 10/10, so the PDF must too
    assert render_pdf_module.generate_pdf.call_args.kwargs["overall_score"] == 10


def test_an_audit_saved_before_web_search_was_added_can_still_be_approved(pending, person, capsys):
    saved = _read(pending)
    assert "citations" not in saved["scores"]  # adding it would block the approval of every older audit
    del saved["country"], saved["web_searches"]
    pending.write_text(json.dumps(saved))

    assert audit.main(["rescore", str(pending)]) == 0
    output = capsys.readouterr().out
    assert "Same as the saved scores." in output
    assert "cite" not in output

    assert person(pending, "approve", "Fine") == 0


# --------------------------------------------------
# review: approve, edit or reject
# --------------------------------------------------

@pytest.fixture
def pending(pipeline, capsys):
    """The path of a saved audit that is waiting for a decision, with one flagged claim ("Win")."""
    assert audit.main(["run", URL]) == 0
    capsys.readouterr()
    [path] = audit.OUTPUTS_DIR.glob("*.json")
    return path


@pytest.fixture
def person(monkeypatch):
    """Runs the review command as a person who types the given answers. Running out of answers is Ctrl+C."""
    def _review(path, *answers):
        monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
        monkeypatch.setattr(sys.stdout, "isatty", lambda: True, raising=False)
        monkeypatch.setattr("builtins.input", MagicMock(side_effect=[*answers, KeyboardInterrupt]))
        return audit.main(["review", str(path)])
    return _review


@pytest.fixture
def editor(monkeypatch):
    """Replaces the text editor. Each function given changes the draft the way one editing session would."""
    def _set(*changes):
        remaining = list(changes)

        def run(command, check):
            file = Path(command[-1])
            draft = json.loads(file.read_text())
            remaining.pop(0)(draft)
            file.write_text(json.dumps(draft))
        monkeypatch.setattr(audit.subprocess, "run", run)
    return _set


def _read(path):
    return json.loads(path.read_text())


def _change(path, **fields):
    path.write_text(json.dumps({**_read(path), **fields}))


def _review_model():
    return reviewer_module.ChatAnthropic.return_value.with_structured_output.return_value


def _claims_all_supported():
    _review_model().invoke.return_value = ReviewOutput(
        claims=[{"quote": "Insight", "evidence": "Matches", "verdict": "supported"}]
    )


def test_a_saved_audit_gives_the_same_evidence_and_pdf_as_a_live_one(pipeline, monkeypatch, tmp_path):
    pipeline.invoke.side_effect = [MagicMock(content="Try QuickBooks."), RuntimeError("rate limited")]
    live = audit.local_app.invoke(initial_state(URL, ["q1", "q2"]))
    saved = audit.state_from_audit(json.loads(json.dumps(audit.build_audit(live))))

    assert build_evidence(saved) == build_evidence(live)

    html = MagicMock()
    monkeypatch.setattr(pdf_generator, "HTML", html)
    monkeypatch.setattr(pdf_generator, "REPORTS_DIR", tmp_path)
    monkeypatch.setattr(render_pdf_module, "generate_pdf", pdf_generator.generate_pdf)
    assert "pdf_path" in render_pdf(live)
    assert "pdf_path" in render_pdf(saved)
    from_live, from_saved = [call.kwargs["string"] for call in html.call_args_list]
    assert from_saved == from_live


def test_review_shows_the_draft_the_flags_and_what_the_reviewer_cannot_check(pipeline, person, capsys):
    pipeline.invoke.side_effect = [MagicMock(content="Try QuickBooks."), RuntimeError("rate limited")]
    audit.save_audit(audit.build_audit(audit.local_app.invoke(initial_state(URL, ["q1", "q2"]))))
    [path] = audit.OUTPUTS_DIR.glob("*.json")

    assert person(path) == 1  # Ctrl+C at the first question

    output = capsys.readouterr().out
    for expected in (
        "Summary:\nSummary",
        'UNSUPPORTED: "Win"',
        "Brand name: Intuit QuickBooks",
        "Also counted as the brand: QuickBooks",
        "Competitors: Xero, Sage",
        "Failed questions: 1\n  q2 (rate limited)",
        f"Model: {visibility_module.VISIBILITY_MODEL}, asked directly with web search off",
        "still pending",
    ):
        assert expected in output
    assert _read(path)["status"] == "pending"
    render_pdf_module.generate_pdf.assert_not_called()


def test_review_shows_unchecked_text_without_changing_the_file_or_blocking_approval(pending, person, capsys):
    before = pending.read_text()

    person(pending)

    output = capsys.readouterr().out
    section = output[output.index("NOT CHECKED BY THE REVIEWER"):output.index("CHECK THESE YOURSELF")]
    assert 'Visibility insight: "Insight"' in section
    assert 'Change 1 title: "First"' in section
    assert '"Win"' not in section
    assert pending.read_text() == before

    assert person(pending, "approve", "Fine") == 0


def test_an_unreviewed_draft_has_no_unchecked_section(pipeline, person, capsys):
    _review_model().invoke.side_effect = RuntimeError("overloaded")
    audit.main(["run", URL])
    [path] = audit.OUTPUTS_DIR.glob("*.json")

    person(path)

    output = capsys.readouterr().out
    assert "NOT REVIEWED: overloaded" in output
    assert "NOT CHECKED BY THE REVIEWER" not in output
    assert "didn't check" not in output


def test_approving_a_flagged_draft_needs_a_reason_and_creates_the_pdf(pending, person):
    before = _read(pending)

    # An empty reason is asked for again
    assert person(pending, "approve", "  ", "I checked it by hand") == 0

    saved = _read(pending)
    assert saved["status"] == "approved"
    decision = saved["decision"]
    assert decision.pop("time")
    assert decision == {
        "outcome": "approved",
        "reason": "I checked it by hand",
        "pdf_path": render_pdf_module.generate_pdf.return_value,
    }
    assert saved["original_draft"] == saved["draft"] == before["draft"]
    kwargs = render_pdf_module.generate_pdf.call_args.kwargs
    assert kwargs["overall_score"] == before["scores"]["overall_score"]
    assert kwargs["audit_date"] == before["date"]


def test_approving_a_draft_with_no_flags_needs_no_reason(pipeline, person):
    _claims_all_supported()
    audit.main(["run", URL])
    [path] = audit.OUTPUTS_DIR.glob("*.json")

    assert person(path, "approve") == 0

    assert _read(path)["decision"]["reason"] is None


def test_approving_a_draft_that_was_not_reviewed_needs_a_reason(pipeline, person, capsys):
    _review_model().invoke.side_effect = RuntimeError("overloaded")
    audit.main(["run", URL])
    [path] = audit.OUTPUTS_DIR.glob("*.json")

    assert person(path, "approve") == 1  # no reason given
    assert _read(path)["status"] == "pending"
    render_pdf_module.generate_pdf.assert_not_called()

    assert person(path, "approve", "Checked by hand") == 0
    assert "NOT REVIEWED: overloaded" in capsys.readouterr().out
    assert _read(path)["decision"]["reason"] == "Checked by hand"


def test_rejecting_records_a_reason_and_creates_no_pdf(pending, person):
    assert person(pending, "reject", "", "Wrong competitors") == 0

    saved = _read(pending)
    assert saved["status"] == saved["decision"]["outcome"] == "rejected"
    assert saved["decision"]["reason"] == "Wrong competitors"
    assert saved["decision"]["pdf_path"] is None
    render_pdf_module.generate_pdf.assert_not_called()


@pytest.mark.parametrize("answers", [("approve", "Fine"), ("reject", "Bad")])
def test_a_decided_audit_cannot_be_decided_again(pending, person, capsys, answers):
    person(pending, *answers)
    decided = pending.read_text()
    render_pdf_module.generate_pdf.reset_mock()

    assert person(pending, "approve", "Changed my mind") == 1

    assert "already" in capsys.readouterr().err
    assert pending.read_text() == decided
    render_pdf_module.generate_pdf.assert_not_called()


def test_an_audit_decided_in_another_window_is_not_overwritten(pending, person, monkeypatch):
    def decide_elsewhere(question):
        _change(pending, status="rejected")
        return "Fine"
    monkeypatch.setattr(audit, "ask_reason", decide_elsewhere)

    with pytest.raises(SystemExit, match="decided somewhere else"):
        person(pending, "approve")

    assert _read(pending)["status"] == "rejected"
    render_pdf_module.generate_pdf.assert_not_called()


@pytest.mark.parametrize("failure", [RuntimeError("weasyprint failed"), KeyboardInterrupt()])
def test_a_failed_pdf_leaves_the_audit_pending(pending, person, failure):
    before = _read(pending)
    render_pdf_module.generate_pdf.side_effect = failure

    assert person(pending, "approve", "Fine") == 1

    assert _read(pending) == before


def test_an_edit_is_reviewed_again_and_the_original_is_kept(pending, person, editor):
    original = _read(pending)["draft"]
    _claims_all_supported()

    def change(draft):
        draft["quick_win"] = "Test one page"
        draft["key_improvements"].reverse()
    editor(change)

    assert person(pending, "edit", "yes", "approve") == 0

    saved = _read(pending)
    assert saved["original_draft"] == original
    assert saved["draft"]["quick_win"] == "Test one page"
    assert [c["title"] for c in saved["draft"]["key_improvements"]] == ["Second", "First"]
    assert saved["review"]["reviewed_draft"] == saved["draft"]
    # The reviewer and the PDF both got the edited text
    assert "Test one page" in _review_model().invoke.call_args.args[0][1]["content"]
    assert render_pdf_module.generate_pdf.call_args.kwargs["quick_win"] == "Test one page"


def test_editing_warns_about_the_paid_call_before_anything_happens(pending, person, monkeypatch, capsys):
    before = pending.read_text()
    calls = _review_model().invoke.call_count
    monkeypatch.setattr(audit.subprocess, "run", MagicMock(side_effect=AssertionError("editor opened")))

    person(pending, "edit", "no")

    assert "paid API call" in capsys.readouterr().out
    assert _review_model().invoke.call_count == calls
    assert pending.read_text() == before


def test_an_edited_draft_cannot_be_approved_until_a_review_succeeds(pending, person, editor, capsys):
    _review_model().invoke.side_effect = RuntimeError("overloaded")
    editor(lambda draft: draft.update(quick_win="Test one page"))

    assert person(pending, "edit", "yes", "approve") == 1

    assert "must be reviewed before it can be approved" in capsys.readouterr().out
    saved = _read(pending)
    assert (saved["status"], saved["draft"]["quick_win"]) == ("pending", "Test one page")  # the edit isn't lost
    render_pdf_module.generate_pdf.assert_not_called()

    # Saving the same text again retries the review
    _review_model().invoke.side_effect = None
    _claims_all_supported()
    editor(lambda draft: None)
    assert person(pending, "edit", "yes", "approve") == 0


def test_closing_the_editor_without_changes_makes_no_paid_call(pending, person, editor):
    before = pending.read_text()
    calls = _review_model().invoke.call_count
    editor(lambda draft: None)

    person(pending, "edit", "yes")

    assert _review_model().invoke.call_count == calls
    assert pending.read_text() == before


@pytest.mark.parametrize("change, problem", [
    (lambda draft: draft.update(overall_score=10), "overall_score"),
    (lambda draft: draft["key_improvements"].pop(), "Keep all 2 changes"),
    (lambda draft: draft.update(quick_win=" "), "No text can be left empty"),
    (lambda draft: draft.pop("quick_win"), "quick_win"),
])
def test_an_edit_cannot_change_the_score_or_drop_text(pending, person, editor, capsys, change, problem):
    before = pending.read_text()
    calls = _review_model().invoke.call_count
    editor(change)

    person(pending, "edit", "yes", "cancel")

    assert problem in capsys.readouterr().out
    assert _review_model().invoke.call_count == calls
    assert pending.read_text() == before


def test_a_draft_changed_in_the_file_loses_its_review(pending, person, capsys):
    _change(pending, draft={**_read(pending)["draft"], "quick_win": "Guaranteed growth"})

    assert person(pending, "approve") == 1

    assert "NOT REVIEWED: the draft has changed" in capsys.readouterr().out
    render_pdf_module.generate_pdf.assert_not_called()


def test_approval_and_editing_are_blocked_when_the_scores_have_changed(pending, person, monkeypatch, capsys):
    # The scoring code changes after the draft was written
    monkeypatch.setattr(audit, "calculate_score", lambda *inputs, **options: 3)

    assert person(pending, "approve", "edit") == 1

    assert capsys.readouterr().out.count("the text is out of date") == 3  # on opening, then for each attempt
    assert _read(pending)["status"] == "pending"
    render_pdf_module.generate_pdf.assert_not_called()

    assert person(pending, "reject", "Out of date") == 0


def test_an_audit_without_a_draft_is_saved_with_its_error_but_cannot_be_approved(pipeline, person, capsys):
    report_module.ChatAnthropic.return_value.with_structured_output.return_value.invoke.side_effect = RuntimeError("overloaded")

    assert audit.main(["run", URL]) == 1

    [path] = audit.OUTPUTS_DIR.glob("*.json")
    saved = _read(path)
    assert (saved["status"], saved["draft"], saved["review"]) == ("no draft", None, None)
    assert saved["errors"] == ["Report LLM response failed: overloaded"]
    _review_model().invoke.assert_not_called()

    assert person(path, "approve", "Fine") == 1
    assert "Report LLM response failed: overloaded" in capsys.readouterr().err
    render_pdf_module.generate_pdf.assert_not_called()


@pytest.mark.parametrize("stdin, stdout", [(False, True), (True, False)])
def test_review_refuses_to_run_without_a_terminal(pending, monkeypatch, capsys, stdin, stdout):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: stdin, raising=False)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: stdout, raising=False)
    monkeypatch.setattr("builtins.input", MagicMock(side_effect=AssertionError("asked for input")))

    assert audit.main(["review", str(pending)]) == 1

    assert "interactive terminal" in capsys.readouterr().err
    assert _read(pending)["status"] == "pending"


def test_there_is_no_flag_to_skip_the_decision(pending):
    with pytest.raises(SystemExit):
        audit.main(["review", str(pending), "--yes"])


def test_audits_saved_before_drafts_were_kept_can_be_rescored_but_not_approved(pending, person, capsys):
    saved = _read(pending)
    old_fields = ("url", "date", "model", "web_search", "business_name", "brand_aliases", "competitors",
                  "questions", "answers", "failures", "scores")
    old_technical = ("llms_txt", "llms_full_txt", "schema", "robots_txt", "blocked_ai_crawlers")
    pending.write_text(json.dumps({
        **{field: saved[field] for field in old_fields},
        "technical_audit": {field: saved["technical_audit"][field] for field in old_technical},
    }))

    assert audit.main(["rescore", str(pending)]) == 0
    assert "Same as the saved scores." in capsys.readouterr().out

    assert person(pending, "approve", "Fine") == 1
    assert "before drafts were kept" in capsys.readouterr().err

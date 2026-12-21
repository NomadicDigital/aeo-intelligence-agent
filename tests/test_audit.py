import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

import audit
import main as api
from agents import render_pdf as render_pdf_module
from agents import report as report_module
from agents import research as research_module
from agents import reviewer as reviewer_module
from agents import technical_audit as technical_module
from agents import visibility_analysis as visibility_module
from agents.report import ReportOutput
from agents.research import ResearchExtraction
from agents.reviewer import ReviewOutput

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
        key_improvements=[], high_level_summary="Summary", visibility_insight="Insight", quick_win="Win",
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
    assert saved == {
        "url": URL,
        "model": visibility_module.VISIBILITY_MODEL,
        "web_search": False,
        "business_name": "Intuit QuickBooks",
        "brand_aliases": ["QuickBooks"],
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
        },
        "scores": {
            "overall_score": 8,  # 1 (llms) + 3 (schema) + 2 (robots) + 50% of 4 (visibility)
            "prospect_visibility": 50.0,
            "competitor_visibility": {"Xero": 100.0, "Sage": 0.0},
            "mentioned": {"q1": 1, "q2": 0},
        },
    }
    # The PDF shows the same score as the saved audit
    assert render_pdf_module.generate_pdf.call_args.kwargs["overall_score"] == 8


def test_run_shows_the_flagged_claims(pipeline, capsys):
    audit.main(["run", URL])

    output = capsys.readouterr().out
    assert "checked 2 claims and flagged 1" in output
    assert 'UNSUPPORTED: "Win"' in output
    assert '"Summary"' not in output


def test_run_says_when_the_draft_was_not_reviewed(pipeline, capsys):
    reviewer_module.ChatAnthropic.side_effect = RuntimeError("overloaded")

    audit.main(["run", URL])

    assert "NOT REVIEWED: overloaded" in capsys.readouterr().out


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
        audit.load_questions(empty)


def test_quickbooks_uk_questions_are_non_branded():
    questions = audit.load_questions(QUESTIONS_FILE)

    assert len(questions) == 8
    assert not any(name in " ".join(questions).lower() for name in ("quickbooks", "intuit"))

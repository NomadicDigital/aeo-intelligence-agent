import pytest

from graph import build_graph


DRAFT = {"high_level_summary": "Summary", "key_improvements": [], "visibility_insight": "", "quick_win": ""}


def _build_stub_graph(call_log, draft=DRAFT, local=False):
    """
    Builds the real graph from graph.py with stub nodes, so the fan-out/fan-in
    topology can be asserted without touching any external API.
    """
    def stub_research(state):
        call_log.append("research")
        return {}

    def stub_technical_audit(state):
        call_log.append("technical_audit")
        return {"schema": {"exists": True}}

    def stub_visibility_analysis(state):
        call_log.append("visibility_analysis")
        return {"prospect_visibility": {"total_prospect_score": 10}}

    def stub_report(state):
        call_log.append("report")
        return {"overall_score": 5, "draft": draft}

    def stub_reviewer(state):
        call_log.append("reviewer")
        return {"review": {"status": "reviewed"}}

    def stub_render_pdf(state):
        call_log.append("render_pdf")
        return {"pdf_path": "report.pdf"}

    return build_graph(
        local=local,
        research_node=stub_research,
        technical_audit_node=stub_technical_audit,
        visibility_analysis_node=stub_visibility_analysis,
        report_node=stub_report,
        reviewer_node=stub_reviewer,
        render_pdf_node=stub_render_pdf,
    )


def _base_state(**overrides):
    state = {
        "input_url": "https://example.com",
        "email": "",
        "errors": [],
        "business_name": "Acme Co",
        "description": "Widgets",
        "competitors": ["Widget Corp"],
        "core_queries": ["best widget maker"],
        "raw_html": "<html></html>",
        "llms_txt": {},
        "llms_full_txt": {},
        "robots_txt": {},
        "schema": {},
        "prospect_visibility": {},
        "competitor_visibility": {},
        "overall_score": 0,
        "draft": None,
        "review": None,
        "pdf_path": "",
    }
    state.update(overrides)
    return state


@pytest.mark.parametrize("local, after_the_draft", [
    (False, ["render_pdf"]),  # the API has no reviewer
    (True, ["reviewer"]),  # a local audit has no PDF until a person approves it
])
def test_each_node_runs_exactly_once(local, after_the_draft):
    call_log = []

    _build_stub_graph(call_log, local=local).invoke(_base_state())

    # The two analysis nodes run in parallel, so either can come first
    assert call_log[0] == "research"
    assert sorted(call_log[1:3]) == ["technical_audit", "visibility_analysis"]
    assert call_log[3:] == ["report", *after_the_draft]


def test_failed_research_skips_straight_to_report():
    call_log = []
    app = _build_stub_graph(call_log, draft=None)

    app.invoke(_base_state(business_name=""))

    assert "technical_audit" not in call_log
    assert "visibility_analysis" not in call_log
    assert call_log.count("report") == 1


@pytest.mark.parametrize("local", [False, True])
def test_nothing_runs_after_the_report_without_a_draft(local):
    call_log = []

    result = _build_stub_graph(call_log, draft=None, local=local).invoke(_base_state())

    assert call_log[-1] == "report"
    assert result["pdf_path"] == ""

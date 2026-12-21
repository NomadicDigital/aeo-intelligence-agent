# CLAUDE.md

A URL goes in; a scored AI search visibility report comes out as a PDF. It is a
LangGraph pipeline behind a FastAPI endpoint, used for lead generation.

## Flow

```
main.py                        POST /generate_report: runs the graph, returns the PDF
  └─ research                  scrapes the site, extracts name, competitors, questions   (Firecrawl + Haiku 4.5)
       ├─ technical_audit      checks robots.txt, llms.txt, llms-full.txt, schema        (no model)
       └─ visibility_analysis  asks each question, counts who is mentioned               (Haiku 4.5, no web search)
            └─ report          waits for both, scores, writes the text                   (Sonnet 5)
                 └─ pdf_generator.py   fills templates/report.html, renders the PDF      (no model)
```

Code is in `src/aeo_agent/`. Each node is `agents/<name>.py`; `graph.py` wires
them and `state.py` defines the state they share. The two middle nodes run in
parallel. If research fails, both are skipped and the API returns 422, no PDF.

## Commands

Run from the repo root, with the virtualenv active.

| | |
|---|---|
| install | `pip install -r requirements-dev.txt`; on macOS also `brew install pango`, which WeasyPrint needs |
| configure | `cp .env.example .env`, then fill in the keys |
| run | `uvicorn main:app --reload --app-dir src/aeo_agent`; if `INTERNAL_API_KEY` is set, requests need an `X-API-Key` header |
| tests | `LANGSMITH_TRACING=false python -m pytest -q`; without the prefix, a `.env` with tracing on sends test runs to LangSmith |
| smoke test | `python -m pytest tests/test_pipeline_smoke.py -v -s`; **calls live, paid APIs** (Firecrawl, Anthropic), so the normal test run skips it |

## Rules

1. Code sets the score; the model only explains it.
2. A failed model call is never counted as "not mentioned".
3. Brand matching must handle name variants, e.g. "QuickBooks" for "Intuit QuickBooks".
4. Nothing goes to a prospect until I've approved it.
5. Say what was measured: which model, whether web search was on, and how many
   questions. Never present one model's answers as all AI search.
6. Tests mock every external API. Never weaken or skip a test to make it pass.
7. Never commit secrets or client reports.
8. Work on a branch, never on `main`: a push to `main` deploys to Cloud Run
   automatically (`cloudbuild.yaml`). Never merge; I do that.

## Known gaps

The code breaks these rules today. Delete each line when its gap is fixed.

- **Rule 4:** `generate_report()` in `main.py` returns the PDF straight to the caller, with no approval step.
- **Rule 7:** `test_report.pdf` in the repo root is a real business's report, and it is committed.

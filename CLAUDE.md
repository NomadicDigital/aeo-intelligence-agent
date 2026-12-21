# CLAUDE.md

A URL goes in; a scored AI search visibility report comes out as a PDF. It is a
LangGraph pipeline behind a FastAPI endpoint, used for lead generation. A local
command, `audit.py`, runs the same audit with a review and an approval step.

## Flow

```
main.py                        POST /generate_report: runs the graph, returns the PDF
  └─ research                  scrapes the site, extracts name, competitors, questions   (Firecrawl + Haiku 4.5)
       ├─ technical_audit      checks robots.txt, llms.txt, llms-full.txt, schema        (no model)
       └─ visibility_analysis  asks each question, counts who is mentioned               (Haiku 4.5, web search off)
            └─ report          waits for both, scores, writes a draft                    (Sonnet 5)
                 └─ render_pdf         pdf_generator.py fills templates/report.html      (no model)

audit.py run                   same steps up to report, then no PDF
  └─ reviewer                  checks each claim in the draft against the evidence       (Sonnet 5)
       └─ outputs/*.json       saved as pending
            └─ audit.py review   a person approves, edits or rejects; only approval runs render_pdf

mcp_server.py                  local MCP server: Claude reads, compares and starts audits (never approves them)
```

Code is in `src/aeo_agent/`. Each node is `agents/<name>.py`; `graph.py` wires
them and `state.py` defines the state they share. The two middle nodes run in
parallel. If research fails, both are skipped and the API returns 422, no PDF.
`audit_limits.py` lists what the audit didn't measure, for both report and reviewer.

`mcp_server.py` reads `outputs/` and scores with `audit.py`. Its stdout carries messages to Claude,
so nothing in it may print. `start_audit` runs `audit.py run` in the background, one at a time, and
logs to `outputs/jobs/`. It must never get a tool that approves, edits, rejects or creates a PDF.
The `/audit-summary` skill (`.claude/skills/audit-summary/SKILL.md`) briefs you on a saved audit using only its read-only tools.

Local audits can turn on web search with `--web-search`. The API never does.
- **Off:** measures what the model says from its training data.
- **On:** measures what it says and which websites it cites when it can search the web.
  `web_search.py` asks and reads the response; `citations.py` counts citations by
  domain, and whether searches found the site. Both are separate from mentions and
  never part of the score.

## Commands

Run from the repo root, with the virtualenv active.

| | |
|---|---|
| install | `pip install -r requirements-dev.txt`; on macOS also `brew install pango`, which WeasyPrint needs |
| configure | `cp .env.example .env`, then fill in the keys |
| run | `uvicorn main:app --reload --app-dir src/aeo_agent`; if `INTERNAL_API_KEY` is set, requests need an `X-API-Key` header |
| local audit | `python src/aeo_agent/audit.py run URL --questions questions/quickbooks_uk.txt`; **calls live, paid APIs** |
| fixed competitors | add `--competitors questions/quickbooks_uk_competitors.txt` to the local audit; one brand per line ("Sage", not "Sage 50") |
| with web search | add `--web-search --country GB` to the local audit; up to three paid searches for each question |
| approve | `python src/aeo_agent/audit.py review outputs/FILE.json`; needs a person at a terminal, and editing makes a paid call |
| MCP server | Claude Code starts it from `.mcp.json`; check it with `/mcp`. `start_audit` **calls live, paid APIs** and is off unless `AEO_ALLOW_PAID_AUDITS=1` is in `.env` |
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

- **Rule 4:** the live API has no approval step: `generate_report()` in `main.py` returns the PDF straight to the caller. Local audits do have one.

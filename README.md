# AEO Intelligence Agent

**Automated agentic AI search visibility auditing — from a URL to a scored PDF report**

<img src="assets/nomadic-logo.png" alt="Nomadic Digital Logo" height="80" />

---

## Example Output

![Example Audit - RSC](assets/example-audit-output.png)

## The Problem

Search behaviour is shifting. ChatGPT, Claude, and Perplexity now answer questions that would previously have driven Google clicks — but most businesses have no idea whether they appear in those answers. Traditional SEO tools measure crawler signals; none of them measure whether an AI actually *mentions* your business when a potential customer asks a relevant question.

There is no Google Search Console equivalent for answer engines.

## The Solution

A multi-agent pipeline that takes a URL, autonomously researches the business, runs live visibility tests across Claude and returns a scored PDF report with a technical audit checklist, competitor comparison, and concrete recommendations — in under 90 seconds.

Built as a lead-generation tool for a digital agency's AEO consulting practice: the report demonstrates a prospect's visibility gap and creates the natural next step.

## The Impact

Through the API, audits that took half a day now take under 90 seconds. They are used for lead generation.




---

## Pipeline Architecture

```
START
  └─▶ [research]
        ├─▶ [technical_audit]     ─┐
        └─▶ [visibility_analysis]  ┴─▶ [report]
                                          ├─ API ────▶ [render_pdf] ──▶ END
                                          └─ local ──▶ [reviewer] ──▶ END ──▶ saved as pending ──▶ a person decides ──▶ PDF
```

`technical_audit` and `visibility_analysis` fan out from `research` in parallel; LangGraph's fan-in gate holds `report` until both branches complete, then passes a merged state. `report` writes a draft. What happens next depends on how the audit was started:

- **API:** the draft goes straight into a PDF. There is no review or approval.
- **Local command:** a second model checks the draft, and the audit is saved as pending. There is no PDF until a person approves it.

### What each agent does

**research** — Scrapes the target URL via Firecrawl, uses Claude to extract business name, description, and key competitors, and generates 5–8 non-branded test queries a prospect might ask an AI assistant.

**technical_audit** — Checks `robots.txt` for explicit AI crawler rules across 5 major bots (GPTBot, ClaudeBot, PerplexityBot, Google-Extended, OAI-SearchBot); probes for `llms.txt` and `llms-full.txt`; parses structured schema markup (JSON-LD) from raw HTML.

**visibility_analysis** — Uses Claude as the measurement instrument. Each generated query is fired as a real conversation; the agent checks whether the business (and each competitor) appears in the response. Produces a per-query breakdown and an aggregate visibility score. Local audits can turn on web search, which also records the sources each answer cites (see [What each mode measures](#what-each-mode-measures)).

**report** — Calculates the score in code, to one decimal place, then synthesises all signals into a draft via an LLM prompt. The model explains the score but can't change it.

**reviewer** (local only) — Checks each claim in the draft against the audit's evidence and marks it supported, unsupported or contradicted. It can't change the draft or the score. Code checks that every claim it quotes is really in the draft. If the review fails, the draft counts as not reviewed, never as passed.

**render_pdf** — Puts the draft into a branded PDF (score circle, tech checklist, visibility bar chart, first-test callout) using WeasyPrint + Jinja2. It calls no model. The API returns the PDF as a binary `FileResponse` and stores nothing.

---

## Stack

| Layer | Technology |
|---|---|
| Orchestration | [LangGraph](https://github.com/langchain-ai/langgraph) |
| LLM | Claude Haiku 4.5 (research, visibility) and Sonnet 5 (report, reviewer) via LangChain Anthropic |
| Web scraping | [Firecrawl](https://firecrawl.dev) |
| PDF generation | WeasyPrint + Jinja2 |
| API | FastAPI + Pydantic |
| Auth | X-API-Key header, CORS allowlist |
| Claude integration | MCP server over stdio, with the official [Python SDK](https://py.sdk.modelcontextprotocol.io/) (local only) |
| Containerisation | Docker (python:3.14-slim) |
| Deployment | Google Cloud Run (scale-to-zero) |
| CI/CD | Google Cloud Build (push-to-main trigger: test → build → deploy) |
| Secrets | GCP Secret Manager |
| Observability | LangSmith (EU endpoint) |
| Frontend | Astro + Netlify Functions (server-side API key proxy) |

---

## Production Architecture

```
Browser
  └─▶ Netlify Function          (adds X-API-Key, proxies request)
        └─▶ Cloud Run            (FastAPI container, scale-to-zero)
              └─▶ LangGraph pipeline
                    └─▶ PDF binary  ──▶ streamed back to browser download
```

The PDF is generated in-container and returned as a `FileResponse` — no object storage, no persistence. Cloud Run's scale-to-zero means cost is purely request-based. The Netlify Function acts as a server-side proxy so the internal API key is never exposed to the browser.

Secrets (API keys, internal auth token) are injected at runtime from GCP Secret Manager — never baked into the image or stored in plaintext.

---

## Hard Problems Solved

**1. LangGraph fan-out / fan-in race condition**

An early version chained the analysis nodes (`technical_audit → visibility_analysis → report`) but also kept a direct `technical_audit → report` edge. The report node fired as soon as the technical audit finished, before visibility analysis had run, and nothing errored. The first fix removed the stray edge, which left the pipeline sequential. The second restored real parallelism: the router after research returns a list of node names, so both analysis nodes run in the same step, and a single list-based edge (`add_edge(["technical_audit", "visibility_analysis"], "report")`) makes report wait for both. Separate edges into report would also work while each branch is one node, but if a branch grew to two nodes, report would fire early and then run again. A topology test runs the real graph with stub nodes and asserts each node runs exactly once.

**2. WeasyPrint's system-level pango dependency**

WeasyPrint requires `libpango` for PDF rendering — it is not a pip dependency and is not bundled with the wheel. On macOS, this required setting `DYLD_LIBRARY_PATH=/opt/homebrew/lib` *before* the WeasyPrint import (the dynamic linker reads it at import time, not at call time). On Linux/Docker, it required `apt-get install libpango-1.0-0 libpangoft2-1.0-0` in the Dockerfile. Neither failure mode produces a helpful error message — both surface as cryptic `OSError: cannot load library` crashes.

**3. Cloud Run module resolution**

The FastAPI app lives at `src/aeo_agent/main.py` and uses bare imports (`from graph import app`). Running `uvicorn src.aeo_agent.main:app` from `/app` caused `ModuleNotFoundError` because Python's module resolution starts from the working directory, not the file's location. Fixed with uvicorn's `--app-dir src/aeo_agent` flag, which inserts that path at the front of `sys.path` before import — no package restructuring required.

**4. CI/CD auth without service account keys**

The first pipeline ran on GitHub Actions and authenticated to GCP with a service account JSON key stored as a GitHub secret. It was replaced with Google Cloud Build, which runs inside GCP under the Cloud Build service account, so no key is stored outside GCP. The trigger fires on every push to `main`, runs the tests, then builds and deploys to Cloud Run.

**5. Using the LLM as the measurement instrument**

Measuring AI visibility means asking: *does this AI mention my client when answering a relevant question?* The most direct way to test that is to actually ask the AI. The `visibility_analysis` agent fires each query against Claude and checks for brand name mentions in the response. This is deliberately naïve — it measures one model, not all answer engines — but it is the only approach that captures the real signal (what the AI says) rather than a proxy (crawl access, structured data). The PDF names the model, says whether web search was on and gives the number of questions scored.

---

## What Each Mode Measures

| | Web search off (default, and always in the API) | Web search on (`--web-search`, local audits only) |
|---|---|---|
| **What it asks** | What does the model say from its training? | What does the model say, and which websites does it cite, when it can search the web? |
| **Mentions** | Counted | Counted, in the final answer only |
| **Citations** | None: there are no sources | Counted separately, and never part of the score |
| **Can a website change show up?** | No, not until a newer model is trained on it | It can, but results also change from day to day, so one repeat can't prove the change worked |

Both ask one model, Claude Haiku 4.5, through the API. Neither shows what ChatGPT, Perplexity, Gemini, Google AI Overviews or the Claude app would say.

With web search on:

- **Claude decides whether to search.** The question is sent exactly as written, with no instruction to search, no brand name and no list of preferred sites. Each question is recorded as searched, answered without searching, or failed.
- **A question fails** if every search returned an error or the answer wasn't finished. It is left out of the percentages, not counted as "not mentioned".
- **A citation counts for the prospect** if it links to the audited hostname or a subdomain of it. For `quickbooks.intuit.com`, that excludes `turbotax.intuit.com`. Pages that a search found but the answer didn't cite aren't counted.
- **Found in search is counted separately.** A site that was found but not cited is a different problem from one that no search returned. Neither changes the score, and the audit can't show the reason for either.
- **A citation shows which source was used, not why it was chosen.**

---

## Deliberate Tradeoffs

**Cloud Run over a persistent server** — AEO audits are bursty and low-volume. A scale-to-zero container means £0 at idle; the cold-start penalty (~2–3s) is immaterial against a 60–90s pipeline.

**Claude as judge over crawl-based visibility** — Scraping AI search results is fragile (paywalls, bot detection, rapidly changing UIs). Querying a model directly is simpler and more repeatable. The tradeoff is what it measures: one model's answers. By default they come from its training data, and local audits can turn on web search. Neither is what people see in AI search products, which use other models and their own search. Multi-model support is the natural next step.

**FileResponse over object storage** — Reports are single-use and user-specific. Storing them in GCS or S3 adds infrastructure, access-control complexity, and a retention policy for no user benefit. Generating in-container and streaming the binary response is simpler and has the same UX outcome.

**A saved file over a LangGraph checkpointer** — A local audit waits for approval as a JSON file, which survives a restart, can be read by a person and needs no database. The pipeline has already finished by then, so there is no paused graph to resume.

**MCP over more commands** — `audit.py` is best for running and approving an audit. Questions about the results are open-ended, and each new one would need another command or flag. With MCP, Claude picks the tool and explains the result, and the same server works in Claude Code and the desktop app. The tradeoff is that a model is now choosing what to call, so the limits are enforced in code, not left to its judgement.

**Cloud Build over GitHub Actions** — Native GCP auth eliminates the credential bootstrapping problem entirely. The cost is vendor lock-in on the CI side, which is acceptable here since the entire stack is already GCP.

**Netlify Function proxy over public API** — Exposing the Cloud Run URL directly in frontend JavaScript would expose the internal API key. A thin server-side function adds one network hop but keeps secrets off the client permanently.

---

## Repo Structure

```
src/aeo_agent/
├── agents/
│   ├── research.py             # Business intelligence via Firecrawl + Claude
│   ├── technical_audit.py      # robots.txt, llms.txt, schema markup checks
│   ├── visibility_analysis.py  # Claude-as-judge visibility scoring
│   ├── report.py               # Scoring + LLM synthesis into a draft
│   ├── reviewer.py             # Checks the draft's claims (local only)
│   └── render_pdf.py           # Turns a draft into a PDF
├── templates/
│   └── report.html             # Jinja2 PDF template
├── audit.py                    # Local command: run, approve and re-score audits
├── audit_limits.py             # What the audit didn't measure, shared by report and reviewer
├── brand_matching.py           # Whole-word brand and alias matching
├── citations.py                # Which websites the answers cite, and whether search found the prospect's
├── graph.py                    # LangGraph pipeline definition
├── main.py                     # FastAPI entry point, auth, CORS
├── mcp_server.py               # Lets Claude read, compare and start audits (local only)
├── pdf_generator.py            # WeasyPrint rendering
├── state.py                    # Shared AgentState schema
└── web_search.py               # Asks a question with web search on and records the searches
questions/
├── quickbooks_uk.txt           # Fixed questions for repeatable audits
└── quickbooks_uk_competitors.txt  # Fixed competitors, by brand name
tests/
├── test_api.py                 # FastAPI endpoint tests (mocked)
├── test_audit.py               # Local command + full pipeline tests (mocked)
├── test_brand_matching.py      # Brand and alias matching tests
├── test_citations.py           # Citation matching and counting tests
├── test_graph.py               # Graph topology tests
├── test_mcp_server.py          # MCP tools through an in-memory client, and the real server started once
├── test_pdf_generator.py       # PDF template tests
├── test_render_pdf.py          # PDF node unit tests
├── test_report.py              # Scoring and report agent unit tests
├── test_research.py            # Research agent unit tests
├── test_reviewer.py            # Reviewer unit tests
├── test_technical_audit.py     # Technical audit unit tests
├── test_visibility_analysis.py # Visibility agent unit tests
├── test_web_search.py          # Reading web search responses
├── web_search_responses.py     # Builds responses for the web search tests
├── fixtures/                   # A real web search response, without its encrypted content
└── test_pipeline_smoke.py      # Full end-to-end smoke test (excluded from CI)
.mcp.json                       # Tells Claude Code how to start the MCP server
Dockerfile                      # python:3.14-slim + pango
cloudbuild.yaml                 # Test → build → push → Cloud Run deploy
```

---

## Running Locally

**1. Install dependencies**

```bash
pip install -r requirements-dev.txt   # app dependencies, pytest and the MCP SDK
brew install pango          # macOS only — required by WeasyPrint
```

**2. Configure environment**

```bash
cp .env.example .env
# Add FIRECRAWL_API_KEY and ANTHROPIC_API_KEY
```

**3. Start the API**

```bash
uvicorn main:app --reload --app-dir src/aeo_agent
```

**4. Generate a report**

```bash
curl -X POST http://localhost:8000/generate_report \
  -H "Content-Type: application/json" \
  -d '{"url": "https://example.com"}' \
  --output report.pdf
```

**5. Run, approve and re-score audits (local only)**

```bash
# Audit a URL with a fixed set of questions (calls paid APIs)
python src/aeo_agent/audit.py run https://quickbooks.intuit.com/uk/ --questions questions/quickbooks_uk.txt

# The same audit with fixed competitors and web search on, localised to the UK (costs more)
python src/aeo_agent/audit.py run https://quickbooks.intuit.com/uk/ --questions questions/quickbooks_uk.txt \
  --competitors questions/quickbooks_uk_competitors.txt --web-search --country GB

# Read the draft and its review, then type approve, edit or reject
python src/aeo_agent/audit.py review outputs/<file>.json

# Re-score a saved audit without calling any API
python src/aeo_agent/audit.py rescore outputs/<file>.json
```

`run` saves the questions, raw answers, failures, scores, draft and review as JSON in `outputs/`. It doesn't create a PDF. Without `--questions` it generates new questions each time, and without `--competitors` new competitors, so use fixed files to compare audits over time. List competitors by brand ("Sage", not "Sage 50"): a name only matches answers that contain all of it. The API never saves audits.

`--web-search` allows up to three searches for each question, at $10 per 1,000 searches plus the tokens for the results. `--country` takes a two-letter ISO code (the United Kingdom is `GB`) and only works with `--web-search`. The audit file also saves each question's search queries, pages found, citations and error codes.

`review` needs an interactive terminal, and has no flag to skip the decision:

- **approve** creates the PDF. If a claim is flagged or the draft wasn't reviewed, you must give a reason.
- **edit** opens the draft in `$EDITOR`. You can reword any text and reorder the changes to test, but not change the score. The edited draft is then reviewed again, which is a paid API call.
- **reject** records your reason and creates no PDF.

The decision, time, reason, original draft and final draft are saved in the audit file. A decided audit can't be decided again. If the scoring code has changed since the draft was written, the audit can only be rejected.

The reviewer is a model and can miss things. It also can't check its own inputs, such as the brand names and competitors, so `review` lists those for you to check. It also shows any draft text the reviewer didn't quote, under "NOT CHECKED BY THE REVIEWER".

---

## Using It From Claude

An [MCP](https://modelcontextprotocol.io) server lets Claude use the saved audits in a conversation: "Compare my last two QuickBooks audits" or "Which question stopped mentioning us, and what did the answer say?" It runs on your machine and reads the files in `outputs/`. The live API doesn't use it.

| Tool | What it does | Costs money? |
|---|---|---|
| `list_audits` | Lists each audit's ID, business, date, status, score and whether web search was on | No |
| `get_audit` | Scores, results for each question, competitors, most-cited domains, technical checks, the draft and its review | No |
| `compare_audits` | What changed between two audits, by question and competitor | No |
| `get_answer` | One question's full answer, searches, pages found and citations | No |
| `start_audit` | Starts `audit.py run` in the background and returns a job ID | **Yes**, so it is off by default |
| `get_audit_progress` | Says whether that audit is running, finished or failed | No |

Every audit result says which model was asked, whether web search was on, how many questions were answered and what the audit can't show.

`compare_audits` only compares questions answered in both audits and competitor names in both. It re-scores both with the same code and rounding, and warns if the model, web search, country, questions, brand names or competitors differ. One run of each can't prove a trend, and it says so.

### Set it up

Install the dependencies as in step 1 above, into a virtualenv at `.venv`.

**Claude Code in VS Code**

1. Open this folder and start a new conversation. `.mcp.json` already describes the server.
2. Approve the `aeo-audits` server when asked.
3. Type `/mcp` and check that `aeo-audits` shows as connected.

**Claude Code in a terminal:** run `claude` in this folder, approve the server when asked, then check it with `/mcp`.

**Claude desktop app**

1. Open Settings → Developer → Edit Config, which opens `claude_desktop_config.json`.
2. Add this, with the full path to your copy of the repo in both places. The app doesn't start in this folder, so relative paths fail.

   ```json
   {
     "mcpServers": {
       "aeo-audits": {
         "command": "/full/path/to/aeo-intelligence-agent/.venv/bin/python",
         "args": ["/full/path/to/aeo-intelligence-agent/src/aeo_agent/mcp_server.py"]
       }
     }
   }
   ```

3. Quit the app completely and open it again.

Neither config needs an API key. The server reads `.env` itself.

### Summarise an audit

The `audit-summary` skill turns a saved audit into a briefing of about 250 words: the result, what was measured, what changed since the last comparable audit, what needs checking and what to test next. In Claude Code, ask for it or type the command:

```
Summarise the latest QuickBooks audit
/audit-summary QuickBooks
/audit-summary
```

You can give a business name or an audit ID. Without one, it uses the newest audit. It only reads saved audits: it can't start or approve one, and if a draft is pending it gives you the `review` command to run yourself. The briefing is for internal use, because approval covers the audit's draft and not this summary.

The skill is one file of instructions, [`SKILL.md`](.claude/skills/audit-summary/SKILL.md). The MCP server supplies the data and does all the scoring.

### Starting audits

To turn on `start_audit`, add `AEO_ALLOW_PAID_AUDITS=1` to `.env` and reconnect the server. Claude Code then asks you before every audit, even in auto mode. Question and competitor files must already be in `questions/`.

One audit runs at a time, and it carries on if you close Claude. Its output goes to `outputs/jobs/<job ID>.log`. There is no tool to cancel one. The limit doesn't cover audits you start yourself in a terminal.

### What it can't do

It can't approve, edit or reject an audit, or create a PDF. A finished audit is still pending, and Claude gives you the `review` command to run yourself. Approval is there so that a person reads the report before a client does. If it were a tool, one "yes, go ahead" in a chat could stand in for reading it.

It also only opens files that `list_audits` lists: tools take an ID, never a path. Saved answers and page titles come from the web, so the tool descriptions tell Claude to treat them as data, not instructions. That lowers the risk of a page misleading Claude but can't remove it, which is another reason the paid tool asks first and approval isn't a tool.

---

Built solo. Questions welcome — [LinkedIn](https://www.linkedin.com/in/matt-hall-ai) · matt@nomadicdigital.co.uk
# AEO Intelligence Assistant - System Architecture

## 1. System Flow Diagram

```mermaid
graph TD
    START((START)) --> Research[Research Node]

    Research -- Scrape Failed --> Report[Report Node]

    Research --> Tech[Technical Audit Node]
    Research --> Vis[Visibility Analysis Node]

    Tech --> Report
    Vis --> Report

    Report -- API --> PDF[PDF Node]
    PDF --> END((END))

    Report -- Local audit --> Reviewer[Reviewer Node]
    Reviewer --> END

    Report -- No draft --> END
```

A local audit ends without a PDF. It is saved as pending until a person approves, edits or rejects it (see section 7).

---

## 2. Design Principles

### Fault Tolerance

Node failures should not terminate the workflow. Errors are captured in shared state. If there is no report, the API returns them in a 422 response and the local command prints them.

### Parallel Execution

Technical auditing and visibility analysis run concurrently to reduce overall execution time and improve user-facing latency. This is increasingly important for future planned use-cases of the app.

### Separation of Concerns

Each node owns a specific subset of the state and is responsible for a specific task.

### Deterministic State Management

All nodes communicate exclusively through `AgentState`, providing predictable execution, traceability, and easier debugging.

---

## 3. Data Model (AgentState)

The `AgentState` acts as the shared memory of the pipeline.

A strictly typed schema ensures consistency across all workflow stages. The `errors` field uses `operator.add` as a reducer, allowing multiple parallel nodes to append error messages without overwriting one another.

```python
from typing import TypedDict, List, Dict, Any, Annotated, Optional
import operator


class AgentState(TypedDict):
    # Input
    input_url: str
    fixed_queries: List[str]
    fixed_competitors: List[str]
    email: str  # not used
    audit_date: str
    web_search: bool
    country: Optional[str]

    # System State
    errors: Annotated[List[str], operator.add]

    # Research
    business_name: str
    brand_aliases: List[str]
    description: str
    competitors: List[str]
    core_queries: List[str]
    raw_html: Optional[str]

    # Technical Audit
    llms_txt: Dict[str, Any]
    llms_full_txt: Dict[str, Any]
    robots_txt: Dict[str, Any]
    schema: Dict[str, Any]

    # Visibility Analysis
    prospect_visibility: Dict[str, Any]
    competitor_visibility: Dict[str, int]
    raw_answers: Dict[str, str]
    web_searches: Dict[str, Dict[str, Any]]
    citations: Optional[Dict[str, Any]]
    found_in_search: Optional[Dict[str, Any]]
    visibility_model: str

    # Report
    overall_score: float
    draft: Optional[Dict[str, Any]]

    # Reviewer (local audits only)
    review: Optional[Dict[str, Any]]

    # PDF (API only)
    pdf_path: str
```

---

## 4. State Ownership

Each node is responsible for updating a distinct portion of the shared state.

| Node                | State Fields Updated                                                                                  |
| ------------------- | ----------------------------------------------------------------------------------------------------- |
| Research            | `business_name`, `brand_aliases`, `description`, `competitors`, `core_queries`, `raw_html`            |
| Technical Audit     | `llms_txt`, `llms_full_txt`, `robots_txt`, `schema`                                                   |
| Visibility Analysis | `prospect_visibility`, `competitor_visibility`, `raw_answers`, `visibility_model`, `web_searches`, `citations`, `found_in_search` |
| Report              | `overall_score`, `draft`                                                                              |
| Reviewer            | `review`                                                                                              |
| PDF                 | `pdf_path`                                                                                            |

The input fields are set once when the audit starts and no node changes them. The API always sets `web_search` to off.

Any node can also add to `errors`, except the Reviewer, which records its error in `review`.

This ownership model enables safe parallel execution without state collisions.

---

## 5. Nodes (Worker Processes)

### Research Node

Responsible for:

* Extracting brand identity information
* Generating business descriptions
* Identifying competitors
* Building core visibility search queries

Updates:

* `business_name`
* `description`
* `competitors`
* `core_queries`

---

### Technical Audit Node

Responsible for:

* Evaluating `llms.txt`
* Evaluating `robots.txt`
* Inspecting technical metadata
* Assessing AI crawler accessibility

All operations are wrapped in error handling to prevent workflow failure.

Updates:

* `llms_txt`
* `llms_full_txt`
* `robots_txt`
* `schema`

---

### Visibility Analysis Node

Responsible for:

* Asking one model each question directly, exactly as written
* Evaluating prospect visibility
* Comparing visibility against identified competitors
* If web search is on, recording what was searched for, found and cited

What it measures depends on `web_search`:

* **Off:** what the model says from its training data
* **On:** what the model says, and which websites it cites, when it can search the web

With web search on, `web_search.py` adds Claude's search tool (at most three searches for each question, localised to `country` if there is one) and reads the response:

* Claude decides whether to search. Each question is recorded as `searched`, `answered without searching` or `failed`.
* A failed search arrives inside a successful response, so the code looks for it. If every search failed, or the answer wasn't finished, the question is failed and excluded from every percentage.
* If the API pauses a long response, it is sent back so Claude can continue, up to a fixed number of requests.
* Only the text after the last search result is the answer. It is saved as plain text, so mentions are scored the same way in both modes.

`citations.py` then counts, for the answered questions, how many cite the audited hostname or a subdomain of it, and how many cite each other domain. It also counts the answered questions whose search results included the audited site, which separates "found but not cited" from "never found". Neither is part of the overall score.

All operations are wrapped in error handling to prevent workflow failure.

Updates:

* `prospect_visibility`
* `competitor_visibility`
* `raw_answers`
* `visibility_model`
* `web_searches`
* `citations` and `found_in_search` (only if web search is on)

---

### Report Node

Responsible for:

* Aggregating outputs from all previous stages
* Calculating the score in code, to one decimal place
* Writing the draft: the report's text, without a PDF

If research failed or every visibility question failed, it writes no draft and returns an error instead. No PDF can be created without a draft.

Updates:

* `overall_score`
* `draft`

---

### Reviewer Node (local audits only)

Responsible for:

* Listing each factual claim in the draft with a verdict (supported, unsupported or contradicted) and the evidence
* Checking in code that every quoted claim is really in the draft

It can't change the draft or the score. If the call fails or returns no claims, the draft is recorded as "not reviewed", never as passed. It gets the audit's limits from `audit_limits.py`, the same list the Report Node uses. If web search was on, both also get the same citation and search data, from `citation_evidence()` in `citations.py`.

Updates:

* `review`

---

### PDF Node

Turns a draft into a PDF. It calls no model or API. In the API it runs as part of the graph. For a local audit, `audit.py review` calls it after approval.

Updates:

* `pdf_path`

---

## 6. Execution Flow

### Stage 1: Entry Point

Workflow execution begins at the **Research Node**.

---

### Stage 2: Research Validation & Routing

The workflow evaluates the state after research completes.

#### Success Path

If sufficient research data is collected:

* Continue to Technical Audit
* Continue to Visibility Analysis

Both nodes execute concurrently.

#### Failure Path

If the website cannot be scraped or analysed:

* Skip analysis stages
* Route directly to the Report Node, which returns an error and writes no draft
* No PDF or failure report is created: the API returns a 422 with the errors, and the local command prints them

---

### Stage 3: Parallel Analysis

The following nodes run independently and concurrently:

* Technical Audit Node
* Visibility Analysis Node

This reduces overall workflow latency while maintaining separation of concerns.

---

### Stage 4: Fan-In & Report Generation

Execution pauses until all active analysis branches have completed.

The Report Node then:

1. Collects all state updates
2. Calculates the score
3. Writes the draft

---

### Stage 5: PDF or Review

```text
API:    Report → PDF → END
Local:  Report → Reviewer → END
```

The API returns the PDF in its response and deletes the file. Nothing is emailed.

---

## 7. Local Approval

`audit.py run` saves the audit as JSON in `outputs/`. The `status` field shows where it is:

| Status     | Meaning                                                                        |
| ---------- | ------------------------------------------------------------------------------ |
| `pending`  | Has a draft and is waiting for a decision                                      |
| `no draft` | The draft couldn't be written. The error is saved and it can't be approved     |
| `approved` | A person approved it. The approval is saved before the PDF is created          |
| `rejected` | A person rejected it. There is no PDF                                          |

`audit.py review` rebuilds the pipeline's state from the file, so the Reviewer and PDF nodes run on a saved audit exactly as they do in the graph.

* A review only counts for the exact text it checked. An edited draft needs a new, successful review before it can be approved.
* Approving a flagged draft, or an original draft that wasn't reviewed, needs a written reason.
* Draft text that no reviewer quote covers is listed for the person to read. Code works this out when the audit is shown. It doesn't block approval.
* The audit is re-scored first. If the scores differ from the saved ones, the text is out of date and approval is blocked. Citations and search results are recalculated too, from the saved searches. A measurement added to the code after an audit was saved is shown, but doesn't block approval. `score_decimals` records how the score was rounded: audits saved without it keep their whole-number score, because their draft quotes it.
* If the PDF can't be created, the audit goes back to `pending`.

The pause is a saved file, not a LangGraph checkpointer: the graph has already finished, and a file survives a restart and is easy to inspect.

---

## 8. MCP Server (local only)

`mcp_server.py` gives Claude access to the saved audits. It is a layer on top of `audit.py`: it isn't part of the graph and the API doesn't use it.

```text
Claude Code or desktop app
  └─ starts mcp_server.py as a local process, and exchanges messages over stdin and stdout
       ├─ list_audits, get_audit, compare_audits, get_answer ──▶ read outputs/*.json, scored by audit.py
       └─ start_audit ──▶ a separate `audit.py run` process ──▶ outputs/jobs/<job ID>.log
            └─ get_audit_progress ──▶ reads that log ──▶ gives the person the `audit.py review` command
```

**Reading**

* Tools return data and never print: stdout carries the messages to Claude, so a stray print could break the connection.
* A tool takes an audit ID, which must match a file directly inside `outputs/`. It can't open any other path.
* A question that failed, or that wasn't measured, is `null`, never "no".
* A draft that isn't approved is labelled as not approved.

**Comparing**

* Both audits are cut down to the questions answered in both and the competitor names in both, then scored by `score_audit()` with the same rounding. The saved files don't change.
* The saved scores are shown too. They can differ: an audit saved as 10/10 before scores had a decimal place may really be 9.5.

**Starting an audit**

* It is off unless `AEO_ALLOW_PAID_AUDITS=1` is in the environment or `.env`. The code checks this, so it doesn't depend on Claude.
* The tool isn't marked read-only, and is marked as needing a person's answer, so Claude Code asks every time.
* The command is a list of arguments, never a line for a shell to read. The URL, country and file names are checked first.
* The audit's process holds a file lock, `outputs/jobs/running.lock`, until it ends. The operating system frees it even after a crash. This works across several Claude apps, each of which starts its own server.
* The log is the only record of a job, so progress still works after the server restarts. API keys are removed from any reason or error shown.

**Not a tool: approving, editing, rejecting and creating a PDF.** Approval means a person has read the draft. `audit.py review` needs an interactive terminal for that reason, and a tool would go around it.

---

## 9. Architectural Benefits

### Scalability

Additional analysis nodes can be introduced without modifying existing node responsibilities.

### Extensibility

Future workflow stages such as CRM logging, Slack notifications, database persistence, or competitor deep-dives can be added as independent nodes.

### Reliability

Error aggregation allows the workflow to continue operating even when individual analysis components fail.

### Observability

The shared state model provides a complete execution trace, making debugging and monitoring straightforward when integrated with LangSmith.

### Performance

Parallel execution minimizes overall runtime by allowing independent analyses to run simultaneously.

```
```
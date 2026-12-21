from datetime import datetime
from typing import TypedDict, List, Dict, Any, Annotated, Optional
import operator

class AgentState(TypedDict):
    # Input
    input_url: str
    fixed_queries: List[str]  # used in place of the generated questions, if given
    fixed_competitors: List[str]  # used in place of the generated competitors, if given
    email: str
    audit_date: str  # when the audit started, in ISO 8601 format
    web_search: bool  # whether the visibility questions are asked with web search on
    country: Optional[str]  # two-letter code that search results are localised to, or None

    # System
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

    # Visibility agent
    prospect_visibility: Dict[str, Any]
    competitor_visibility: Dict[str, int]
    raw_answers: Dict[str, str]
    web_searches: Dict[str, Dict[str, Any]]  # for each question: what was searched for, found and cited
    citations: Optional[Dict[str, Any]]  # which websites the answers cite, or None if web search was off
    found_in_search: Optional[Dict[str, Any]]  # whether searches returned the prospect's site, or None if web search was off
    visibility_model: str

    # Report Agent
    overall_score: float  # out of 10, to one decimal place
    draft: Optional[Dict[str, Any]]  # the report's text, or None if it wasn't written

    # Reviewer (local audits only)
    review: Optional[Dict[str, Any]]

    # PDF
    pdf_path: str


def initial_state(
    input_url: str,
    fixed_queries: Optional[List[str]] = None,
    web_search: bool = False,
    country: Optional[str] = None,
    fixed_competitors: Optional[List[str]] = None,
) -> AgentState:
    """The starting state for one audit, shared by the API and the local command."""
    return {
        "input_url": input_url,
        "fixed_queries": fixed_queries or [],
        "fixed_competitors": fixed_competitors or [],
        "email": "",
        "audit_date": datetime.now().astimezone().isoformat(timespec="seconds"),
        "web_search": web_search,
        "country": country,
        "errors": [],
        "business_name": "",
        "brand_aliases": [],
        "description": "",
        "competitors": [],
        "core_queries": [],
        "llms_txt": {},
        "llms_full_txt": {},
        "robots_txt": {},
        "schema": {},
        "prospect_visibility": {},
        "competitor_visibility": {},
        "raw_answers": {},
        "web_searches": {},
        "citations": None,
        "found_in_search": None,
        "visibility_model": "",
        "raw_html": None,
        "overall_score": 0,
        "draft": None,
        "review": None,
        "pdf_path": "",
    }

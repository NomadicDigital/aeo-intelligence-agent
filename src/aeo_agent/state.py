from typing import TypedDict, List, Dict, Any, Annotated, Optional
import operator

class AgentState(TypedDict):
    # Input
    input_url: str
    fixed_queries: List[str]  # used in place of the generated questions, if given
    email: str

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

    # Report Agent
    overall_score: int
    high_level_summary: str
    key_improvements: List[Dict[str, str]]
    visibility_insight: str
    quick_win: str
    pdf_path: str


def initial_state(input_url: str, fixed_queries: Optional[List[str]] = None) -> AgentState:
    """The starting state for one audit, shared by the API and the local command."""
    return {
        "input_url": input_url,
        "fixed_queries": fixed_queries or [],
        "email": "",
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
        "raw_html": None,
        "key_improvements": [],
        "visibility_insight": "",
        "quick_win": "",
        "overall_score": 0,
        "high_level_summary": "",
        "pdf_path": "",
    }

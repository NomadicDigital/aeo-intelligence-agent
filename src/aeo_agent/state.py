from typing import TypedDict, List, Dict, Any, Annotated, Optional
import operator

class AgentState(TypedDict):
    # Input
    input_url: str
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

    # Report Agent
    overall_score: int
    high_level_summary: str
    key_improvements: List[Dict[str, str]]
    visibility_insight: str
    quick_win: str
    pdf_path: str
import logging

from pdf_generator import generate_pdf
from state import AgentState

logger = logging.getLogger(__name__)


def render_pdf(state: AgentState) -> AgentState:
    """
    Turns a finished draft into a PDF. It calls no model or API and reads
    everything from the state, so it can also run long after the audit.
    """
    try:
        pdf_path = generate_pdf(
            business_name=state["business_name"],
            input_url=state["input_url"],
            overall_score=state["overall_score"],
            **state["draft"],
            robots_txt=state["robots_txt"],
            llms_txt=state["llms_txt"],
            llms_full_txt=state["llms_full_txt"],
            schema=state["schema"],
            prospect_visibility=state["prospect_visibility"],
            competitor_visibility=state["competitor_visibility"],
            visibility_model=state["visibility_model"],
            web_search=state["web_search"],
            country=state["country"],
            citations=state["citations"],
            found_in_search=state["found_in_search"],
            audit_date=state["audit_date"],
        )
    except Exception as e:
        logger.error("PDF generation failed: %s", e)
        return {"errors": [f"PDF generation failed: {e}"]}
    logger.info("PDF saved to: %s", pdf_path)
    return {"pdf_path": pdf_path}

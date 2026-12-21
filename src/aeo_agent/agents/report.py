from state import AgentState
import logging
from typing import List
from pydantic import BaseModel, Field
from langchain_anthropic import ChatAnthropic
from pdf_generator import generate_pdf
from agents.technical_audit import AI_CRAWLERS
from agents.visibility_analysis import VISIBILITY_MODEL, WEB_SEARCH

logger = logging.getLogger(__name__)

MAX_REPORT_ATTEMPTS = 3


class KeyImprovement(BaseModel):
    title: str = Field(description="A punchy 3-6 word title for this change to test")
    description: str = Field(description="1-2 sentences: the change to test and the audit result that prompted it. Don't promise or predict an effect on visibility.")


class ReportOutput(BaseModel):
    key_improvements: List[KeyImprovement] = Field(description="Exactly 3 changes worth testing on the website, the most worthwhile test first.")
    high_level_summary: str = Field(description="1 concise paragraph giving a high level summary of the measured results and what the overall score is made of")
    visibility_insight: str = Field(description="1 sentence comparing the prospect's visibility to the competitors' in the answers tested, without explaining the difference")
    quick_win: str = Field(description="Concisely describe the one change to test first, starting with the word 'Test'")


# What the report may and may not say. The audit measures how often one model
# mentions a brand; it doesn't measure why.
REPORT_RULES = """
Follow these rules in every field:
- Only state what the audit data shows.
- The overall score covers technical checks and visibility. Never call it a technical score.
- The results describe the answers one model gave to these questions. Never present them as all AI search.
- Never state or suggest a cause that wasn't measured, for the prospect or its competitors, even with words such as "likely" or "suggests".
- Present recommendations as things to test. Never say or imply that they will improve visibility.
- Never suggest a way of measuring a change that the limits of the audit rule out.
- Say AI crawlers are "not blocked from the whole site", never that nothing is blocked. Say a file was "not found", never that it doesn't exist.
"""


def score_breakdown(llms_txt, llms_full_text, schema, robots_txt, prospect_visibility_score, blocked_ai_crawlers=0):
    """
    This function calculates the two parts of the score from the outputs of the Technical Audit & Visbility analysis
    agents: technical points (out of 6) and visibility points (out of 4).
    """
    technical = 0
    if llms_txt or llms_full_text:
        technical+=1
    if schema:
        technical+=3
    if robots_txt:
        # Only award the robots.txt points for AI crawlers it lets in
        allowed_share = (len(AI_CRAWLERS) - blocked_ai_crawlers) / len(AI_CRAWLERS)
        technical+=2 * allowed_share
    visibility = (prospect_visibility_score / 100)*4
    return technical, visibility


def calculate_score(*args, **kwargs):
    """
    The overall score out of 10, from the same inputs as score_breakdown. It is the only source of the score: the
    model explains it but can't change it.
    """
    return round(sum(score_breakdown(*args, **kwargs)))


def build_user_prompt(state, overall_score, technical_points, visibility_points) -> str:
    """Gives the model the audit's results, how the score is made up and what the audit didn't measure."""
    visibility = state['prospect_visibility']
    robots_txt = state['robots_txt']
    if WEB_SEARCH:
        answer_source = f"The answers came from one model, {VISIBILITY_MODEL}, with web search on."
        retest = "Answers can vary between runs, so one repeat of these questions can't prove a change worked."
    else:
        answer_source = (
            f"The answers came from one model's training data ({VISIBILITY_MODEL}, web search off), not live AI search."
        )
        retest = (
            "New or changed website content can't affect these answers, so asking the same questions again can't show "
            "whether a change worked. That needs AI search with web search on."
        )
    return f"""
        Here is the data for your analysis:

        **Business:** {state['business_name']}
        **Description:** {state['description']}

        **Robots.txt:** Exists: {robots_txt.get('exists')} | AI crawlers not blocked from the whole site: {robots_txt.get('allowed_ai_crawlers', [])} | AI crawlers blocked from the whole site: {robots_txt.get('blocked_ai_crawlers', [])}
        **LLMs.txt:** Found: {state['llms_txt'].get('exists')}
        **LLMs-full.txt:** Found: {state['llms_full_txt'].get('exists')}
        **Schema:** Exists: {state['schema'].get('exists')} | Types found: {state['schema'].get('schema_type', [])}

        **Prospect's visibility:** {visibility.get('total_prospect_score')}% of answered questions
        **Mentioned in each answer (1 = yes, 0 = no):** {visibility.get('query_breakdown', {})}
        **Questions that failed and are excluded from every percentage:** {len(visibility.get('failed_queries', {}))}
        **Competitor visibility:** {state['competitor_visibility']}

        **Overall score:** {overall_score}/10, rounded from:
        - Technical points: {technical_points:g}/6 (schema 3, robots.txt access for AI crawlers 2, llms.txt or llms-full.txt 1)
        - Visibility points: {visibility_points:g}/4

        **Limits of this audit:**
        - {answer_source}
        - {retest}
        - Only the submitted page was read, not the whole site.
        - Competitor websites weren't audited.
        - The robots.txt check only looks for a block on the whole site. Some paths may still be blocked.
        - A file that wasn't found may still exist: the server may have returned an error.

        Please generate the report based on this data. The overall score is final: explain what
        led to it, and never state or suggest a different score.
        """


def invoke_structured_report_with_retry(structured_llm, messages, max_attempts=MAX_REPORT_ATTEMPTS):
    """
    Claude occasionally omits a required field (e.g. quick_win) from the
    structured report output, which raises a pydantic validation error.
    Retry a few times before giving up.
    """
    last_error = None
    for attempt in range(1, max_attempts + 1):
        try:
            return structured_llm.invoke(messages)
        except Exception as e:
            last_error = e
            logger.warning("Structured report extraction attempt %d/%d failed: %s", attempt, max_attempts, e)
    raise last_error

def report(state:AgentState) -> AgentState:
    """
    Main report node of the Agentic model. It takes the inputs from the other 3 nodes, generating an overall report
    to be used to support AEO lead generation
    """
    
    errors = []

    # Step 0: Research failed, so there is nothing to report on. Return without a
    # PDF so the API responds with a 422 rather than an empty report.
    research_fields = ('business_name', 'description', 'competitors', 'core_queries')
    if not all(state.get(field) for field in research_fields):
        return {"errors": ["Report skipped: research did not return the business details."]}

    # Every visibility question failed, so there is no visibility to report. A PDF
    # here would show 0% for a brand that was never measured.
    visibility = state.get('prospect_visibility', {})
    failed_queries = visibility.get('failed_queries', {})
    if failed_queries and visibility.get('total_prospect_score') is None:
        return {"errors": [
            f"Report skipped: all {len(failed_queries)} visibility questions failed, "
            "so visibility could not be measured."
        ]}

    # Step 1: Calculate the score
    score_inputs = (
        state.get('llms_txt', {}).get('exists', False),
        state.get('llms_full_txt', {}).get('exists', False),
        state.get('schema', {}).get('exists', False),
        state.get('robots_txt', {}).get('exists', False),
        state.get('prospect_visibility', {}).get('total_prospect_score', 0),
        len(state.get('robots_txt', {}).get('blocked_ai_crawlers', [])),
    )
    overall_score = calculate_score(*score_inputs)

    try:
        llm = ChatAnthropic(model="claude-sonnet-5", max_tokens=4000)
        # json_schema makes the API enforce the format. With the default, tool calling,
        # Sonnet sometimes returned key_improvements as text and the report failed.
        structured_llm = llm.with_structured_output(ReportOutput, method="json_schema")
        system_prompt = (
                """
                You're an AEO (Answer Engine Optimisation) expert, synthesising data in an AEO (Answer Engine Optimisation) project. 
                You have been passed numerous data points about a prospect's business, website and current AEO visibility. I've also included information about their competitor's performance. 
                Please analyse the data and produce a report based on the prospect's current optimisation levels and potential improvements.
                """
                + REPORT_RULES
            )
        
        user_prompt = build_user_prompt(state, overall_score, *score_breakdown(*score_inputs))

        logger.info("Passing context data into structured Claude model")
        extraction: ReportOutput = invoke_structured_report_with_retry(structured_llm, [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt}
        ])

        logger.info("Report extraction successful: overall_score=%s", overall_score)
        logger.debug(
            "Report fields: key_improvements=%s high_level_summary=%s visibility_insight=%s quick_win=%s",
            extraction.key_improvements,
            extraction.high_level_summary,
            extraction.visibility_insight,
            extraction.quick_win,
        )

        result = {
            "overall_score": overall_score,
            "high_level_summary": extraction.high_level_summary,
            "key_improvements": extraction.key_improvements,
            "visibility_insight": extraction.visibility_insight,
            "quick_win": extraction.quick_win,
        }

        try:
            pdf_path = generate_pdf(
                business_name=state["business_name"],
                input_url=state["input_url"],
                overall_score=overall_score,
                high_level_summary=extraction.high_level_summary,
                key_improvements=extraction.key_improvements,
                visibility_insight=extraction.visibility_insight,
                quick_win=extraction.quick_win,
                robots_txt=state.get("robots_txt", {}),
                llms_txt=state.get("llms_txt", {}),
                llms_full_txt=state.get("llms_full_txt", {}),
                schema=state.get("schema", {}),
                prospect_visibility=state.get("prospect_visibility", {}),
                competitor_visibility=state.get("competitor_visibility", {}),
                visibility_model=VISIBILITY_MODEL,
                web_search=WEB_SEARCH,
            )
            logger.info("PDF saved to: %s", pdf_path)
            result["pdf_path"] = pdf_path
        except Exception as e:
            logger.error("PDF generation failed: %s", e)
            result["errors"] = [f"PDF generation failed: {str(e)}"]

        return result
        

    except Exception as e:
        error_msg = f"Report LLM response failed: {str(e)}"
        logger.error(error_msg)
        return {
            "overall_score": overall_score,
            "errors": [error_msg]
        }
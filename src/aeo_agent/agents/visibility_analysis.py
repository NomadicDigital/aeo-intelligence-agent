from state import AgentState
import logging
from typing import Any, Dict, List
from brand_matching import is_mentioned
from citations import score_citations, score_found
from langchain_anthropic import ChatAnthropic
from web_search import ask_with_web_search, web_search_tool

logger = logging.getLogger(__name__)

# The model that is asked, as stated in the PDF, the report prompt and saved audits.
VISIBILITY_MODEL = "claude-haiku-4-5-20251001"


def score_answers(
    business_name: str,
    brand_aliases: List[str],
    competitors: List[str],
    answers: Dict[str, str],
    failures: Dict[str, str],
) -> Dict[str, Any]:
    """
    Works out visibility percentages from the questions that were answered. Failed
    questions are listed but not scored: no answer is not the same as "not
    mentioned". If every question failed there is nothing to measure, so the score
    is None rather than 0.
    """
    prospect_names = [business_name, *brand_aliases]
    query_breakdown = {
        question: int(is_mentioned(prospect_names, answer))
        for question, answer in answers.items()
    }

    if answers:
        prospect_score = sum(query_breakdown.values()) / len(answers) * 100
        competitor_scores = {
            comp: sum(is_mentioned([comp], answer) for answer in answers.values()) / len(answers) * 100
            for comp in competitors
        }
    elif failures:
        prospect_score = None
        competitor_scores = {}
    else:
        # No questions were asked at all
        prospect_score = 0
        competitor_scores = {comp: 0 for comp in competitors}

    return {
        "prospect_visibility": {
            "total_prospect_score": prospect_score,
            "query_breakdown": query_breakdown,
            "failed_queries": failures,
        },
        "competitor_visibility": competitor_scores,
    }


def visibility_analysis(state:AgentState) -> AgentState:
    """
    Asks the model each question and scores how often the prospect and its
    competitors are mentioned in the answers. If the audit has web search on, the
    model can search before it answers, and what it searched is recorded.
    """
    answers = {}
    failures = {}
    web_searches = {}
    web_search = state.get('web_search', False)
    llm = ChatAnthropic(model=VISIBILITY_MODEL, temperature=0)
    if web_search:
        llm = llm.bind_tools([web_search_tool(state.get('country'))])
    for query in state['core_queries']:
        try:
            logger.debug("Querying visibility for: %s", query)
            if web_search:
                answer, failure, web_searches[query] = ask_with_web_search(llm, query)
                if failure:
                    raise ValueError(failure)
            else:
                answer = llm.invoke([{"role": "user", "content": query}]).content
            logger.debug("Response: %s", answer)
            if not isinstance(answer, str) or not answer.strip():
                raise ValueError("the model returned no text")
            answers[query] = answer
        except Exception as e:
            logger.error("LLM response failed for query: %s: %s", query, e)
            failures[query] = str(e)

    final_update = score_answers(
        state['business_name'],
        state.get('brand_aliases', []),
        state['competitors'],
        answers,
        failures,
    )

    final_update['raw_answers'] = answers
    final_update['web_searches'] = web_searches
    if web_search:
        mentioned = final_update['prospect_visibility']['query_breakdown']
        citations = score_citations(state['input_url'], mentioned, web_searches)
        final_update['citations'] = citations
        final_update['found_in_search'] = score_found(state['input_url'], citations['cited'], web_searches)
    # Saved with the results, so a PDF made later states what was really used
    final_update['visibility_model'] = VISIBILITY_MODEL

    if failures:
        final_update['errors'] = [
            f"LLM response failed for query: {query}: {error}" for query, error in failures.items()
        ]

    return final_update

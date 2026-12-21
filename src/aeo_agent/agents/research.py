from state import AgentState
import logging
import os
import re
from dotenv import load_dotenv
from firecrawl import Firecrawl
from pydantic import BaseModel, Field
from typing import Dict, Any, List, Optional
import time
import random
from langchain_anthropic import ChatAnthropic

load_dotenv()

logger = logging.getLogger(__name__)

RETRYABLE_STATUSES = {408, 429, 500, 502, 503, 504}
MAX_SCRAPE_RETRIES = 5

_crawler_app = None


def get_crawler_app() -> Firecrawl:
    """
    Lazily constructs the Firecrawl client so importing this module doesn't
    require FIRECRAWL_API_KEY to be set (e.g. in tests).
    """
    global _crawler_app
    if _crawler_app is None:
        _crawler_app = Firecrawl(api_key=os.getenv("FIRECRAWL_API_KEY"))
    return _crawler_app

class ResearchExtraction(BaseModel):
    business_name: str = Field(description="The formal or highly recognizable name of the business.")
    brand_aliases: List[str] = Field(description="Other names people commonly use for this exact brand, such as a short form or abbreviation (e.g. 'BA' for 'British Airways'). If the business name includes a country, legal or product suffix, always include the core brand name without it (e.g. 'Vodafone' for 'Vodafone UK'), unless what is left is an ordinary word or phrase (e.g. not 'Diabetes' for 'Diabetes UK'). Every alias must identify this brand on its own. Never include a parent company, a sister brand or a generic term (e.g. not 'IAG', 'Iberia' or 'airline' for 'British Airways'). Return an empty list if there are none.")
    parent_company: Optional[str] = Field(default=None, description="The company that owns this brand, if it is a different entity from the brand itself (e.g. 'IAG' for 'British Airways'). Otherwise null.")
    description: str = Field(description="A 2-3 sentence summary of what the business does, their target market, and value proposition.")
    competitors: List[str] = Field(description="Identify 3-5 key competitors in their space based on the scraped content. Give the brand name people would normally say, not one edition or product of that brand (e.g. 'Sage', not 'Sage 50').")
    core_queries: List[str] = Field(description="List 5-8 conversational search queries prospects would use to find this service on LLMS. Do not mention the brand, instead let it be non-branded queries. (e.g., 'What is the best custom software agency in London?')")

LEGAL_SUFFIX = re.compile(r"[,\s]+(inc|ltd|limited|llc|plc|corp|corporation)\.?$")


def clean_aliases(aliases: List[str], parent_company: Optional[str]) -> List[str]:
    """
    Drops blank aliases and any alias that is just the parent company's name, in
    case the model lists it despite being told not to. Counting "Intuit" as a
    mention of QuickBooks would overstate its visibility.
    """
    def normalise(name):
        return LEGAL_SUFFIX.sub("", name.strip().lower())

    parent = normalise(parent_company or "")
    return [a.strip() for a in aliases if a.strip() and normalise(a) != parent]


def request_with_retry(url, max_retries=MAX_SCRAPE_RETRIES):
    """
    Re-scrapes the URL after a retryable status, waiting with exponential backoff
    and jitter before each attempt. Firecrawl's Document doesn't expose the target
    site's response headers, so a Retry-After header can't be honoured here.
    """
    for attempt in range(max_retries):
        time.sleep(min(2 ** attempt, 30) + random.random())
        resp = get_crawler_app().scrape(url, formats=['markdown', 'rawHtml'])
        if resp.metadata.status_code not in RETRYABLE_STATUSES:
            return resp
    return resp

def scrape_url(url) -> str:
    """
    Orchestrates the scraping action and classifies errors into system exceptions
    vs. operational state errors as per system design.
    """
    data = get_crawler_app().scrape(url, formats=['markdown', "rawHtml"])
    status_code = data.metadata.status_code
    if status_code == 200:
        return data
    elif status_code in {401, 402}:
        raise Exception(f"System error. The crawler returned a status code of {status_code}")
    # Operational failures (403, 404) → append to errors, return state
    elif status_code in {403, 404}:
        return None
    elif status_code in RETRYABLE_STATUSES:
        data = request_with_retry(url)
        if data.metadata.status_code == 200:
            return data
        else:
            return None


def research(state:AgentState) -> AgentState:
    """
    The main Research Node in our LangGraph execution.
    Analyses the target website, runs structured extraction, and returns state updates.
    """
    logger.info("Starting research node for %s", state['input_url'])

    # Initialise Firecrawl and scrape the URL
    try:
        data = scrape_url(state['input_url'])
    except Exception as e:
        error_msg = f"Could not scrape {state['input_url']}: {str(e)}"
        logger.error(error_msg)
        return {"errors": [error_msg]}

    # PATH 1: Scrape Failed
    if data is None:
        error_msg = f"Could not scrape {state['input_url']}"
        logger.error(error_msg)
        return {"errors": [error_msg]}

    #PATH 2: Scrape succeeded, pass to LLM
    try:
        llm = ChatAnthropic(model="claude-haiku-4-5-20251001", temperature=0)
        structured_llm = llm.with_structured_output(ResearchExtraction)
        system_prompt = (
                """
                You're an leading market research assistant, acting as the main researcher in an AEO (Answer Engine Optimisation) project.
                You have been passed a raw markdown file from a Firecrawl scrape. Please analyse the content and extract key business details.
                Use your internal knowledge base to identify competitors if the the scraped text doesn't list them explicitly
                """
            )

        user_prompt = (
            f"Here is some scraped data from the website:\n\n"
            f"Website title: {data.metadata.title}\n"
            f"Description: {data.metadata.description}\n\n"
            f"Content:\n{data.markdown[:20000]}"
        )

        logger.debug("Parsing scraped content with structured Claude model: %s", data.markdown[:2000])
        extraction: ResearchExtraction = structured_llm.invoke([
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt}
        ])

        logger.info(
            "Research extraction successful: business=%s aliases=%s competitors=%s",
            extraction.business_name,
            extraction.brand_aliases,
            extraction.competitors,
        )

        return {
            "business_name": extraction.business_name,
            "brand_aliases": clean_aliases(extraction.brand_aliases, extraction.parent_company),
            "description": extraction.description,
            "competitors": state.get("fixed_competitors") or extraction.competitors,
            "core_queries": state.get("fixed_queries") or extraction.core_queries,
            "raw_html": data.raw_html
        }

    except Exception as e:
        error_msg = f"LLM response failed for {state['input_url']}: {str(e)}"
        logger.error(error_msg)
        return {"errors": [error_msg]}
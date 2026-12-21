from state import AgentState
import logging
from typing import Dict, List
from urllib.parse import urlsplit
import requests
from bs4 import BeautifulSoup
import json

logger = logging.getLogger(__name__)

AI_CRAWLERS = ["GPTBot", "ClaudeBot", "Google-Extended", "PerplexityBot", "OAI-SearchBot"]
TIMEOUT_TIME = 10
HEADERS = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'}

def strip_comments(robots_txt_contents: str) -> str:
    """
    Function for stripping commented out lines from the Robots.txt file
    """
    lines = [l for l in robots_txt_contents.splitlines() if not l.strip().startswith('#')]
    return '\n'.join(lines)


def parse_robot_groups(robots_txt_contents) -> Dict[str, List[str]]:
    """
    Maps each user-agent, in lower case, to its Allow and Disallow lines.

    Consecutive User-agent lines share the rules that follow them, and a crawler
    named in several groups gets the rules from all of them (RFC 9309). Blank
    lines, comments and other directives such as Sitemap don't end a group.
    """
    groups = {}
    current_agents = []
    reading_rules = False
    for line in robots_txt_contents.splitlines():
        line = line.split('#', 1)[0].strip()
        directive, _, value = line.partition(':')
        directive, value = directive.strip().lower(), value.strip()
        if directive == 'user-agent':
            if reading_rules:
                # A User-agent line after some rules starts a new group
                current_agents, reading_rules = [], False
            current_agents.append(value.lower())
            groups.setdefault(value.lower(), [])
        elif directive in ('allow', 'disallow'):
            reading_rules = True
            for agent in current_agents:
                groups[agent].append(f"{directive}: {value}")
    return groups


def find_robot_rule(agent, robots_txt_contents) -> str:
    """
    Function for finding the current rule (Allow or Disallow) for a user_agent in a
    Robots.txt files contents. Returning the string. A crawler's own group takes
    priority over the "*" group, which is only used if the crawler isn't named.

    Only returns "Disallow" for a full site block (Disallow: /).
    Partial path disallows mean the crawler can still access the rest of the
    site, so those are treated as "Allow".
    """
    groups = parse_robot_groups(robots_txt_contents)
    rules = groups.get(agent.lower(), groups.get('*', []))
    for rule in rules:
        if rule == 'disallow: /':
            return "Disallow"  # full site block
        if rule.startswith('allow: /'):
            return "Allow"
    # Partial disallows only — crawler can still access most of the site
    if any(rule.startswith('disallow:') for rule in rules):
        return "Allow"
    return "Unknown"


def check_robots_txt(input_url) -> Dict:
    """
    Function for checking the website's Robots.txt file for initial existance. If it exists, 
    we store the raw contents and then check for any explicit rules for LLMBots.

    Crawlers only read robots.txt at the root of the host, so any path in the
    input URL is ignored.
    """
    parts = urlsplit(input_url)
    robots_url = f"{parts.scheme}://{parts.netloc}/robots.txt"
    blocked_crawlers, allowed_crawlers, unmentioned_crawlers = [],[],[]
    
    # Step 1: Fetch robots.txt
    try:
        r = requests.get(robots_url, timeout=TIMEOUT_TIME, headers=HEADERS)
    except requests.exceptions.Timeout:
        error_msg = f"Robots timed out"
        return {
            "robots_txt": {
                "exists": False
            },
            "errors": [error_msg]
        }

    # Step 2: Handle failure cases
    if r.status_code == 404:
        return {
            "robots_txt": {
                "exists": False
            }
        }
    
    elif r.status_code != 200:
        error_msg = f"Robots response failed for with status code: {r.status_code}"
        logger.error(error_msg)
        return {
            "robots_txt": {
                "exists": False
            },
            "errors": [error_msg]
        }

    # Step 3: If exists, check each AI crawler
    robots_txt_contents = strip_comments(r.text)
    for crawler in AI_CRAWLERS:
        rule = find_robot_rule(crawler, robots_txt_contents)
        if rule == 'Allow':
            allowed_crawlers.append(crawler)
        elif rule == 'Disallow':
            blocked_crawlers.append(crawler)
        else:
            unmentioned_crawlers.append(crawler)
    return {
        "robots_txt": {
            "exists": True,
            "raw_content": robots_txt_contents,
            "blocked_ai_crawlers": blocked_crawlers,
            "allowed_ai_crawlers": allowed_crawlers,
            "unmentioned_ai_crawlers": unmentioned_crawlers
        }
    }
    
def check_llm_files(input_url, file_name, state_key):
    """
    Function for checking the website's LLMs.txt and LLMS-full file for initial existance. If it exists, 
    we store the raw contents.
    """
    clean_url = input_url.rstrip('/')
    llm_file_url = f"{clean_url}/{file_name}"
    # Step 1: Fetch file
    try:
        r = requests.get(llm_file_url, timeout=TIMEOUT_TIME)
    except requests.exceptions.Timeout:
        error_msg = f"{file_name} timed out"
        return {
            f"{state_key}": {
                "exists": False
            },
            "errors": [error_msg]
        }
    
    # Step 2: Handle failure cases
    if r.status_code == 404:
        return {
            f"{state_key}": {
                "exists": False
            }
        }
    
    elif r.status_code != 200:
        error_msg = f"{file_name} response failed for with status code: {r.status_code}"
        logger.error(error_msg)
        return {
            f"{state_key}": {
                "exists": False
            },
            "errors": [error_msg]
        }
    
    file_contents = r.text
    return {
        f"{state_key}":
        {
            "exists": True,
            "raw_content": file_contents
            }
        }

def check_for_schema(raw_html) -> Dict:
    """
    Function for checking the website's RAW Html output for Schema. If it exists, 
    we store the types in the state.
    """
    # Step 1: Parse HTML with BeautifulSoup
    parsed_html = BeautifulSoup(raw_html, "html.parser")
    schemas = parsed_html.find_all('script', type='application/ld+json')
    found_schemas = []
    for schema in schemas:
        try:
            data = json.loads(schema.string)
            if isinstance(data, dict):
                if '@graph' in data:
                    # Handle @graph pattern
                    for item in data['@graph']:
                        schema_type = item.get('@type')
                        if schema_type:
                            if isinstance(schema_type, list):
                                found_schemas.extend(schema_type)
                            else:
                                found_schemas.append(schema_type)
                elif '@type' in data:
                    # Handle single object pattern
                    schema_type = data.get('@type')
                    if schema_type:
                        if isinstance(schema_type, list):
                            found_schemas.extend(schema_type)
                        else:
                            found_schemas.append(schema_type)
            elif isinstance(data, list):
                # Handle array of schema objects
                for item in data:
                    schema_type = item.get('@type')
                    if schema_type:
                        if isinstance(schema_type, list):
                            found_schemas.extend(schema_type)
                        else:
                            found_schemas.append(schema_type)
        except (json.JSONDecodeError, AttributeError):
            continue
    if found_schemas:
        found_schemas = list(set(found_schemas))
        return {
            "schema": 
            {
                "exists": True,
                "schema_type": found_schemas
            }
        }
    else:
        return {
            "schema":
            {
                "exists": False
            }
        }
    
def strip_errors(d):
    """
    Helper function to remove any 'errors' from the other states.
    """
    return {k: v for k, v in d.items() if k != "errors"}

def technical_audit(state:AgentState) -> AgentState:
    """
    The main Technical Node in our LangGraph execution.
    Extracts key data including robots.txt, llms-txt and Schema to provide as a key input to measure a 
    website's overall AEO optimisations levels.
    """
    extracted_robots_txt = check_robots_txt(state['input_url'])
    extracted_llms_txt = check_llm_files(state['input_url'], 'llms.txt', 'llms_txt')
    extracted_llms_full_txt = check_llm_files(state['input_url'], 'llms-full.txt', 'llms_full_txt')
    extracted_schema = check_for_schema(state['raw_html'])
    errors = []
    for result in [extracted_robots_txt, extracted_llms_txt, extracted_llms_full_txt, extracted_schema]:
        if "errors" in result:
            errors.extend(result["errors"])
    final_update = {
        **strip_errors(extracted_robots_txt),
        **strip_errors(extracted_llms_txt),
        **strip_errors(extracted_llms_full_txt),
        **strip_errors(extracted_schema),
    }
    logger.debug("Technical audit result: %s", final_update)
    if errors:
        final_update["errors"] = errors
    return final_update
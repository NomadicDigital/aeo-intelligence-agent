"""
Asks a question with Claude's web search tool on, and records what was searched for, found and cited.
Nothing here tells Claude to search: whether it chooses to is part of what is being measured.
"""
from typing import Any, Dict, List, Optional, Tuple

MAX_SEARCHES = 3  # for each question; the API counts searches across paused requests too
MAX_REQUESTS = 5  # for each question: the first, then one for each time the API pauses

SEARCHED = "searched"
NOT_SEARCHED = "answered without searching"
FAILED = "failed"


def web_search_tool(country: Optional[str]) -> Dict[str, Any]:
    """The tool settings. The newer tool versions filter results with code, which Haiku 4.5 doesn't support."""
    tool = {"type": "web_search_20250305", "name": "web_search", "max_uses": MAX_SEARCHES}
    if country:
        tool["user_location"] = {"type": "approximate", "country": country}
    return tool


def _is_result(block: Dict[str, Any]) -> bool:
    return block["type"] == "web_search_tool_result"


def _final_answer_blocks(blocks: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The text blocks after the last search result, or all of them if there was no search."""
    results = [position for position, block in enumerate(blocks) if _is_result(block)]
    start = results[-1] + 1 if results else 0
    return [block for block in blocks[start:] if block["type"] == "text"]


def read_searches(blocks: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Picks out what to save from a response: the search queries, the pages found, the
    pages cited in the final answer and any error codes. The encrypted content is left out.
    """
    # A search that worked has a list of pages, which can be empty. One that failed has a single error instead.
    results = [block["content"] for block in blocks if _is_result(block)]
    worked = [content for content in results if isinstance(content, list)]
    queries = [
        block["input"].get("query", "") for block in blocks
        if block["type"] == "server_tool_use" and block["name"] == "web_search"
    ]
    return {
        "status": SEARCHED if worked else FAILED if queries or results else NOT_SEARCHED,
        "queries": queries,
        "found": [{"url": page["url"], "title": page["title"]} for pages in worked for page in pages],
        "citations": [
            {"url": citation["url"], "title": citation["title"], "cited_text": citation["cited_text"]}
            for block in _final_answer_blocks(blocks)
            for citation in block.get("citations") or []
        ],
        "error_codes": [content["error_code"] for content in results if not isinstance(content, list)],
    }


def ask_with_web_search(llm, question: str) -> Tuple[Optional[str], Optional[str], Dict[str, Any]]:
    """
    Asks one question exactly as written. Returns the answer, the reason it failed (one
    of the two is always None) and the record of its searches, which is kept either way.
    """
    messages = [{"role": "user", "content": question}]
    blocks = []
    usage = {"requests": 0, "searches": 0, "input_tokens": 0, "output_tokens": 0}
    stop_reason = None
    failure = None

    try:
        while usage["requests"] < MAX_REQUESTS:
            response = llm.invoke(messages)
            # An answer with no search or citations comes back as plain text
            is_text = isinstance(response.content, str)
            blocks += [{"type": "text", "text": response.content}] if is_text else response.content
            reported = response.response_metadata["usage"]
            usage["requests"] += 1
            usage["searches"] += (reported.get("server_tool_use") or {}).get("web_search_requests") or 0
            usage["input_tokens"] += reported["input_tokens"]
            usage["output_tokens"] += reported["output_tokens"]
            stop_reason = response.response_metadata["stop_reason"]
            if stop_reason != "pause_turn":
                break
            messages.append(response)  # sent back as it came, so Claude can carry on
    except Exception as e:
        failure = str(e) or type(e).__name__

    searches = {**read_searches(blocks), "usage": usage}
    answer = "".join(block["text"] for block in _final_answer_blocks(blocks))
    if not failure:
        if searches["status"] == FAILED:
            failure = f"every web search failed: {', '.join(searches['error_codes']) or 'no result'}"
        elif stop_reason != "end_turn":  # cut off by max_tokens, still paused or refused
            failure = f"the answer wasn't finished: {stop_reason}"
        elif not answer.strip():
            failure = "the model returned no text"
    if failure:
        return None, failure, {**searches, "status": FAILED}
    return answer, None, searches

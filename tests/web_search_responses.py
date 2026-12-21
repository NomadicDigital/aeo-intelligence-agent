"""
Responses for the web search tests. The fixture is a real response from Haiku 4.5, with
its encrypted fields replaced. The builders make the same blocks for cases it doesn't
cover. The error block's structure comes from Anthropic's docs.
"""
import json
from pathlib import Path

from langchain_core.messages import AIMessage

FIXTURE = Path(__file__).parent / "fixtures" / "web_search_response.json"


def real_response():
    return AIMessage(**json.loads(FIXTURE.read_text(encoding="utf-8")))


def response(*blocks, stop_reason="end_turn", searches=0):
    """langchain-anthropic returns a single text block without citations as plain text, so this does too."""
    content = list(blocks)
    if len(content) == 1 and content[0]["type"] == "text" and "citations" not in content[0]:
        content = content[0]["text"]
    usage = {"input_tokens": 100, "output_tokens": 10, "server_tool_use": {"web_search_requests": searches}}
    return AIMessage(content=content, response_metadata={"stop_reason": stop_reason, "usage": usage})


def text(words, *cited_urls):
    block = {"type": "text", "text": words}
    if cited_urls:
        block["citations"] = [
            {"type": "web_search_result_location", "url": url, "title": "Title", "cited_text": "Quote",
             "encrypted_index": "encrypted-index"} for url in cited_urls
        ]
    return block


def query(words="query"):
    return {"type": "server_tool_use", "id": "srvtoolu_1", "name": "web_search", "input": {"query": words},
            "caller": {"type": "direct"}}


def found(*urls):
    return {"type": "web_search_tool_result", "tool_use_id": "srvtoolu_1", "caller": {"type": "direct"}, "content": [
        {"type": "web_search_result", "url": url, "title": "Title", "page_age": None,
         "encrypted_content": "encrypted-content"} for url in urls
    ]}


def search_error(code):
    return {"type": "web_search_tool_result", "tool_use_id": "srvtoolu_1",
            "content": {"type": "web_search_tool_result_error", "error_code": code}}

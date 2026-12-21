import json
from unittest.mock import MagicMock

import pytest
from anthropic.types import Message
from langchain_anthropic import ChatAnthropic

import web_search
from web_search import ask_with_web_search, web_search_tool
from web_search_responses import FIXTURE, found, query, real_response, response, search_error, text

QUESTION = "best widget maker"


def _ask(*responses):
    """Returns the answer, the failure, the searches and the stub model."""
    llm = MagicMock()
    llm.invoke.side_effect = responses
    return (*ask_with_web_search(llm, QUESTION), llm)


def test_a_real_response_is_split_into_the_answer_and_its_searches():
    answer, failure, searches, llm = _ask(real_response())

    assert failure is None
    # The whole answer, joined as Claude wrote it, without the "I'll search for..." before the search
    assert answer.startswith("Based on the search results, here's what you need to know")
    assert answer.endswith("fits the way you work and meets HMRC's requirements.")
    assert "\n- Monzo Business Account comes with Making Tax Digital software built in as standard\n- My Tax" in answer
    assert searches["status"] == "searched"
    assert searches["queries"] == ["Making Tax Digital Income Tax sole trader software"]
    assert len(searches["found"]) == 10
    assert searches["found"][2] == {
        "url": "https://www.sage.com/en-gb/making-tax-digital/", "title": "Free Making Tax Digital Software",
    }
    assert len(searches["citations"]) == 9
    assert searches["citations"][1] == {
        "url": "https://www.sage.com/en-gb/making-tax-digital/",
        "title": "Free Making Tax Digital Software",
        "cited_text": "Sage offers a completely free Making Tax Digital software; the Sage Sole Trader free plan is for "
                      "non-VAT registered sole traders and landlords. ",
    }
    assert searches["error_codes"] == []
    assert searches["usage"] == {"requests": 1, "searches": 1, "input_tokens": 11525, "output_tokens": 541}
    assert "encrypted" in FIXTURE.read_text()
    assert "encrypted" not in json.dumps(searches)


def test_the_question_is_asked_exactly_as_written():
    *_, llm = _ask(real_response())

    llm.invoke.assert_called_once_with([{"role": "user", "content": QUESTION}])


def test_the_tool_only_limits_the_searches_and_sets_the_country():
    tool = {"type": "web_search_20250305", "name": "web_search", "max_uses": 3}

    assert web_search_tool(None) == tool
    assert web_search_tool("GB") == {**tool, "user_location": {"type": "approximate", "country": "GB"}}


def test_an_answer_without_a_search_is_recorded_as_one():
    answer, failure, searches, _ = _ask(response(text("Try Acme.")))

    assert (answer, failure) == ("Try Acme.", None)
    assert searches["status"] == "answered without searching"
    assert (searches["queries"], searches["found"], searches["citations"]) == ([], [], [])


def test_a_search_that_finds_nothing_still_counts_as_a_search():
    answer, failure, searches, _ = _ask(response(query(), found(), text("I found nothing."), searches=1))

    assert (answer, failure) == ("I found nothing.", None)
    assert searches["status"] == "searched"


def test_hitting_the_search_limit_after_a_search_worked_is_not_a_failure():
    answer, failure, searches, _ = _ask(response(
        query("one"), found("https://acme.com/"), query("two"), search_error("max_uses_exceeded"),
        text("Try Acme.", "https://acme.com/"), searches=1,
    ))

    assert (answer, failure) == ("Try Acme.", None)
    assert searches["status"] == "searched"
    assert searches["queries"] == ["one", "two"]
    assert searches["error_codes"] == ["max_uses_exceeded"]


def test_a_question_fails_if_every_search_failed_even_if_there_is_an_answer():
    answer, failure, searches, _ = _ask(response(
        query(), search_error("unavailable"), query(), search_error("too_many_requests"), text("I couldn't search."),
    ))

    assert answer is None
    assert failure == "every web search failed: unavailable, too_many_requests"
    assert searches["status"] == "failed"


def test_only_the_answer_after_the_last_search_is_used():
    answer, _, searches, _ = _ask(response(
        text("Let me look at Widget Corp.", "https://widget.com/"), query(), found("https://widget.com/"),
        text("One more search."), query(), found("https://acme.com/"),
        text("Try "), text("Acme", "https://acme.com/"), text("."), searches=2,
    ))

    assert answer == "Try Acme."
    assert [page["url"] for page in searches["found"]] == ["https://widget.com/", "https://acme.com/"]
    assert [citation["url"] for citation in searches["citations"]] == ["https://acme.com/"]


@pytest.mark.parametrize("stop_reason", ["max_tokens", "refusal"])
def test_an_unfinished_answer_is_a_failure(stop_reason):
    answer, failure, searches, _ = _ask(response(
        query(), found("https://acme.com/"), text("Try Ac"), stop_reason=stop_reason, searches=1,
    ))

    assert answer is None
    assert failure == f"the answer wasn't finished: {stop_reason}"
    assert searches["status"] == "failed"
    assert searches["queries"] == ["query"]  # what happened is still recorded


def test_a_search_with_no_answer_after_it_is_a_failure():
    answer, failure, *_ = _ask(response(text("I'll search."), query(), found("https://acme.com/"), searches=1))

    assert (answer, failure) == (None, "the model returned no text")


def test_a_paused_response_is_continued_and_read_as_one():
    paused = response(text("I'll search."), query(), stop_reason="pause_turn")
    finished = response(found("https://acme.com/"), text("Try Acme.", "https://acme.com/"), searches=1)

    answer, failure, searches, llm = _ask(paused, finished)

    assert (answer, failure) == ("Try Acme.", None)
    assert searches["status"] == "searched"
    assert searches["usage"] == {"requests": 2, "searches": 1, "input_tokens": 200, "output_tokens": 20}
    assert llm.invoke.call_args.args[0] == [{"role": "user", "content": QUESTION}, paused]


def test_a_response_that_keeps_pausing_is_given_up_on():
    paused = response(query(), found("https://acme.com/"), text("Try"), stop_reason="pause_turn", searches=1)

    answer, failure, searches, llm = _ask(*[paused] * 20)

    assert (answer, failure) == (None, "the answer wasn't finished: pause_turn")
    assert llm.invoke.call_count == web_search.MAX_REQUESTS


def test_an_error_while_continuing_keeps_what_was_already_searched():
    paused = response(query("one"), found("https://acme.com/"), stop_reason="pause_turn", searches=1)

    answer, failure, searches, _ = _ask(paused, RuntimeError("overloaded"))

    assert (answer, failure) == (None, "overloaded")
    assert searches["status"] == "failed"
    assert (searches["queries"], searches["usage"]["searches"]) == (["one"], 1)


def test_langchain_sends_a_paused_response_back_with_its_encrypted_content(monkeypatch):
    # The real langchain-anthropic, with only the API call replaced
    paused = real_response()
    replies = [
        {"content": paused.content[:3], "stop_reason": "pause_turn"},
        {"content": paused.content[3:], "stop_reason": "end_turn"},
    ]
    payloads = []

    def create(self, payload):
        payloads.append(payload)
        usage = {"input_tokens": 1, "output_tokens": 1}
        return Message.model_validate({
            "id": "msg", "type": "message", "role": "assistant", "model": "model-x", "stop_sequence": None,
            "usage": usage, **replies.pop(0),
        })
    monkeypatch.setattr(ChatAnthropic, "_create", create)
    llm = ChatAnthropic(model="claude-haiku-4-5-20251001", api_key="test").bind_tools([web_search_tool("GB")])

    answer, failure, searches = ask_with_web_search(llm, QUESTION)

    assert failure is None
    assert answer.startswith("Based on the search results")
    question, sent_back = payloads[1]["messages"]
    assert question == {"role": "user", "content": QUESTION}
    assert sent_back["role"] == "assistant"
    assert sent_back["content"][2]["content"] == paused.content[2]["content"]  # every page, encrypted content included
    assert payloads[1]["tools"] == [web_search_tool("GB")]

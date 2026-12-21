"""
Works out which websites the answers cite, and whether the searches found the prospect's
site at all, from the searches saved with an audit. It calls no API, so saved audits can be
re-scored. Both are kept apart from mentions and from the overall score.
"""
from collections import Counter
from typing import Any, Dict, Optional
from urllib.parse import urldefrag, urlsplit

from web_search import NOT_SEARCHED


def domain(url: str) -> str:
    """The URL's hostname in lower case, without "www."."""
    try:
        hostname = urlsplit(url).hostname or ""
    except ValueError:  # not a valid URL
        return ""
    return hostname.rstrip(".").removeprefix("www.")


def is_on_site(url: str, site_url: str) -> bool:
    """
    True if the URL is on the audited hostname or a subdomain of it. The dot matters:
    without it, notquickbooks.intuit.com would match quickbooks.intuit.com.
    """
    site = domain(site_url)
    return bool(site) and (domain(url) == site or domain(url).endswith(f".{site}"))


def is_under_path(url: str, site_url: str) -> bool:
    """True if the URL is on the audited hostname and at or below the audited path, e.g. /uk/."""
    path = urlsplit(site_url).path.rstrip("/")
    return domain(url) == domain(site_url) and f"{urlsplit(url).path}/".startswith(f"{path}/")


def score_citations(site_url: str, mentioned: Dict[str, int], web_searches: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    """
    Counts citations in the answered questions, which are the keys of `mentioned`. A
    question counts once however often its answer cites a site. If every question
    failed there is nothing to measure, so the percentage is None rather than 0.
    """
    cited_urls = {
        question: {urldefrag(citation["url"]).url for citation in web_searches[question]["citations"]}
        for question in mentioned
    }
    site_urls = {question: {url for url in urls if is_on_site(url, site_url)} for question, urls in cited_urls.items()}
    cited = {question: int(bool(urls)) for question, urls in site_urls.items()}
    pages = Counter(url for urls in site_urls.values() for url in urls)
    domains = Counter(name for urls in cited_urls.values() for name in {domain(url) for url in urls} if name)

    def ranked(counts):
        return sorted(counts.items(), key=lambda item: (-item[1], item[0]))

    return {
        "prospect_citation_rate": sum(cited.values()) / len(cited) * 100 if cited else None,
        "cited": cited,
        "mentioned_not_cited": [question for question in cited if mentioned[question] and not cited[question]],
        "cited_not_mentioned": [question for question in cited if cited[question] and not mentioned[question]],
        "answered_without_searching": [q for q in cited if web_searches[q]["status"] == NOT_SEARCHED],
        "prospect_pages": [
            {"url": url, "questions": count, "under_audited_path": is_under_path(url, site_url)}
            for url, count in ranked(pages)
        ],
        "cited_domains": [{"domain": name, "questions": count} for name, count in ranked(domains)],
    }


def score_found(site_url: str, cited: Dict[str, int], web_searches: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    """
    Counts the answered questions, which are the keys of `cited`, whose search results
    included the prospect's site. A site that was found but not cited is a different
    problem from one that was never found. A question that was answered without
    searching is in neither list.
    """
    found = {
        question: int(any(is_on_site(page["url"], site_url) for page in web_searches[question]["found"]))
        for question in cited
    }
    return {
        "prospect_found_rate": sum(found.values()) / len(found) * 100 if found else None,
        "found": found,
        "found_not_cited": [question for question in found if found[question] and not cited[question]],
        "searched_not_found": [
            question for question in found
            if not found[question] and web_searches[question]["status"] != NOT_SEARCHED
        ],
    }


def citation_evidence(state) -> Optional[Dict[str, Any]]:
    """
    The citation and search results as the report model and the reviewer both see them, so claims
    are checked against the data they were written from. None if web search was off.
    """
    citations = state.get("citations")
    if citations is None:
        return None
    found = state["found_in_search"]
    answers = len(citations["cited"])
    not_searched = citations["answered_without_searching"]
    return {
        "what_this_is": (
            "A mention is the business's name in an answer. A citation is a link to a website in an answer. A website "
            "was found if a search returned it, whether or not the answer cited it. The three are counted separately, "
            "and only mentions are part of the overall score."
        ),
        "country_search_results_were_localised_to": state["country"],
        "answers": answers,
        "answers_that_used_web_search": answers - len(not_searched),
        "answers_written_without_searching": not_searched,
        "business_website": domain(state["input_url"]),
        "business_website_found_in_search_for_percent_of_answers": found["prospect_found_rate"],
        "business_website_found_in_search_for_each_answer": found["found"],
        "business_website_found_but_not_cited": found["found_not_cited"],
        "searched_but_business_website_not_found": found["searched_not_found"],
        "business_website_cited_in_percent_of_answers": citations["prospect_citation_rate"],
        "business_website_cited_in_each_answer": citations["cited"],
        "business_mentioned_but_website_not_cited": citations["mentioned_not_cited"],
        "business_website_cited_but_business_not_mentioned": citations["cited_not_mentioned"],
        "business_pages_cited": [
            {"url": page["url"], "answers": page["questions"], "under_the_audited_path": page["under_audited_path"]}
            for page in citations["prospect_pages"]
        ],
        "domains_cited_by_number_of_answers": {
            item["domain"]: item["questions"] for item in citations["cited_domains"]
        },
        "domains_cited_in_each_answer": {
            question: sorted({domain(citation["url"]) for citation in state["web_searches"][question]["citations"]})
            for question in citations["cited"]
        },
    }

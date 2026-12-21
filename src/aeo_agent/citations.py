"""
Works out which websites the answers cite, from the searches saved with an audit. It
calls no API, so saved audits can be re-scored. Citations are kept apart from mentions
and from the overall score, and only pages cited in an answer count, not every page found.
"""
from collections import Counter
from typing import Any, Dict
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

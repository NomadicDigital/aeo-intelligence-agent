from typing import List


def web_search_limits(visibility_model: str) -> List[str]:
    """What answers with web search on can't show. The PDF prints these too."""
    return [
        f"The answers came from one model, {visibility_model}, through the Claude API with web search on. They are not "
        "answers from ChatGPT, Perplexity, Gemini, Google AI Overviews or the Claude app.",
        "Results can change from day to day and between runs, so one repeat of these questions can't prove a change "
        "worked.",
        "A citation shows which source an answer used, not why it was chosen. The audit also can't show why a website "
        "wasn't found in a search.",
    ]


def audit_limits(visibility_model: str, web_search: bool) -> List[str]:
    """
    What the audit didn't measure. The report agent writes within these limits and
    the reviewer checks against them, so both must get the same list.
    """
    if web_search:
        answer_limits = web_search_limits(visibility_model)
    else:
        answer_limits = [
            f"The answers came from one model's training data ({visibility_model}, web search off), not live AI search.",
            "New or changed website content can't affect these answers, so asking the same questions again can't show "
            "whether a change worked. That needs AI search with web search on.",
        ]
    return [
        *answer_limits,
        "Only the submitted page was read, not the whole site.",
        "Competitor websites weren't audited.",
        "The robots.txt check only looks for a block on the whole site. Some paths may still be blocked.",
        "A file that wasn't found may still exist: the server may have returned an error.",
    ]

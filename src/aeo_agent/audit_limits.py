from typing import List


def audit_limits(visibility_model: str, web_search: bool) -> List[str]:
    """
    What the audit didn't measure. The report agent writes within these limits and
    the reviewer checks against them, so both must get the same list.
    """
    if web_search:
        answer_source = f"The answers came from one model, {visibility_model}, with web search on."
        retest = "Answers can vary between runs, so one repeat of these questions can't prove a change worked."
    else:
        answer_source = (
            f"The answers came from one model's training data ({visibility_model}, web search off), not live AI search."
        )
        retest = (
            "New or changed website content can't affect these answers, so asking the same questions again can't show "
            "whether a change worked. That needs AI search with web search on."
        )
    return [
        answer_source,
        retest,
        "Only the submitted page was read, not the whole site.",
        "Competitor websites weren't audited.",
        "The robots.txt check only looks for a block on the whole site. Some paths may still be blocked.",
        "A file that wasn't found may still exist: the server may have returned an error.",
    ]

import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Optional

# On macOS, Homebrew installs pango/gobject under /opt/homebrew/lib which is not
# on the default dyld search path. Set it before WeasyPrint's cffi calls dlopen.
if sys.platform == "darwin":
    homebrew_lib = "/opt/homebrew/lib"
    existing = os.environ.get("DYLD_LIBRARY_PATH", "")
    if homebrew_lib not in existing:
        os.environ["DYLD_LIBRARY_PATH"] = f"{homebrew_lib}:{existing}".rstrip(":")

from jinja2 import Environment, FileSystemLoader
from weasyprint import HTML

from audit_limits import web_search_limits
from citations import domain, is_on_site

TEMPLATES_DIR = Path(__file__).parent / "templates"
REPORTS_DIR = Path(__file__).parent.parent.parent / "reports"
MAX_DOMAINS = 7  # the most that fit on the page if every name is long


def generate_pdf(
    business_name: str,
    input_url: str,
    overall_score: float,
    high_level_summary: str,
    key_improvements: list,
    visibility_insight: str,
    quick_win: str,
    robots_txt: dict,
    llms_txt: dict,
    llms_full_txt: dict,
    schema: dict,
    prospect_visibility: dict,
    competitor_visibility: dict,
    visibility_model: str,
    web_search: bool,
    country: Optional[str],
    citations: Optional[dict],
    found_in_search: Optional[dict],
    audit_date: str,
) -> str:
    """
    Render the Jinja2 HTML template and write a PDF. Returns the output file path.
    audit_date is in ISO 8601 format. It can be earlier than today: the PDF may be
    created days after the audit. citations and found_in_search are None if web search
    was off, and the page about them is then left out.
    """
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)

    prospect_score = round(prospect_visibility.get("total_prospect_score", 0))
    query_count = len(prospect_visibility.get("query_breakdown", {}))
    failed_count = len(prospect_visibility.get("failed_queries", {}))

    sorted_competitors = sorted(competitor_visibility.items(), key=lambda item: item[1], reverse=True)
    competitor_bars = [
        (name, round(score), max(round(score), 2) if round(score) == 0 else round(score))
        for name, score in sorted_competitors
    ]

    sources = None
    if citations:
        domains = citations["cited_domains"]
        sources = {
            "country": country or "not set",
            "searched_count": query_count - len(citations["answered_without_searching"]),
            "site": domain(input_url),
            "found_rate": round(found_in_search["prospect_found_rate"]),
            "citation_rate": round(citations["prospect_citation_rate"]),
            "domains": [
                (item["domain"], item["questions"], round(item["questions"] / query_count * 100),
                 is_on_site(f"https://{item['domain']}", input_url))
                for item in domains[:MAX_DOMAINS]
            ],
            "domain_count": len(domains),
            "limits": web_search_limits(visibility_model),
        }

    # The score mixes technical checks and visibility, so the label can't describe just one
    if overall_score >= 7:
        score_verdict = "Strong result on the checks in this audit"
    elif overall_score >= 4:
        score_verdict = "Mixed result on the checks in this audit"
    else:
        score_verdict = "Weak result on the checks in this audit"

    env = Environment(loader=FileSystemLoader(str(TEMPLATES_DIR)))
    template = env.get_template("report.html")
    html_content = template.render(
        business_name=business_name,
        input_url=input_url,
        overall_score=overall_score,
        score_percent=round(overall_score / 10 * 100),
        score_verdict=score_verdict,
        high_level_summary=high_level_summary,
        improvements=key_improvements,
        visibility_insight=visibility_insight,
        quick_win=quick_win,
        robots_txt=robots_txt,
        llms_txt=llms_txt,
        llms_full_txt=llms_full_txt,
        schema=schema,
        prospect_score=prospect_score,
        query_count=query_count,
        failed_count=failed_count,
        competitor_bars=competitor_bars,
        visibility_model=visibility_model,
        web_search=web_search,
        sources=sources,
        audit_date=datetime.fromisoformat(audit_date).strftime("%d %B %Y"),
    )

    safe_name = "".join(c if c.isalnum() else "_" for c in business_name).strip("_")
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    output_path = REPORTS_DIR / f"{safe_name}_{timestamp}.pdf"

    HTML(string=html_content, base_url=str(TEMPLATES_DIR)).write_pdf(str(output_path))
    return str(output_path)
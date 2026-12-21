"""
Runs audits from the command line and saves each one, so audits can be compared
and re-scored. The API doesn't save anything.

    python src/aeo_agent/audit.py run URL [--questions FILE]
    python src/aeo_agent/audit.py rescore outputs/FILE.json
"""
import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

from pydantic import HttpUrl, TypeAdapter, ValidationError

from agents.report import calculate_score
from agents.reviewer import flagged_claims
from agents.visibility_analysis import score_answers
from graph import local_app
from state import initial_state

OUTPUTS_DIR = Path(__file__).parent.parent.parent / "outputs"


def load_questions(path) -> List[str]:
    """Reads one question per line, skipping blank lines and # comments."""
    lines = [line.strip() for line in Path(path).read_text(encoding="utf-8").splitlines()]
    questions = list(dict.fromkeys(line for line in lines if line and not line.startswith("#")))
    if not questions:
        raise ValueError(f"{path} contains no questions")
    return questions


def score_audit(audit: Dict[str, Any]) -> Dict[str, Any]:
    """
    Scores a saved audit from its raw answers, with the same code as a live run
    and no API calls. The scores are None if every question failed.
    """
    visibility = score_answers(
        audit["business_name"],
        audit["brand_aliases"],
        audit["competitors"],
        audit["answers"],
        audit["failures"],
    )
    prospect_score = visibility["prospect_visibility"]["total_prospect_score"]
    technical = audit["technical_audit"]
    overall_score = None
    if prospect_score is not None:
        overall_score = calculate_score(
            technical["llms_txt"],
            technical["llms_full_txt"],
            technical["schema"],
            technical["robots_txt"],
            prospect_score,
            len(technical["blocked_ai_crawlers"]),
        )
    return {
        "overall_score": overall_score,
        "prospect_visibility": prospect_score,
        "competitor_visibility": visibility["competitor_visibility"],
        "mentioned": visibility["prospect_visibility"]["query_breakdown"],
    }


def build_audit(result: Dict[str, Any]) -> Dict[str, Any]:
    """Picks out what is saved from the pipeline's final state."""
    audit = {
        "url": result["input_url"],
        "date": result["audit_date"],
        "model": result["visibility_model"],
        "web_search": result["web_search"],
        "business_name": result["business_name"],
        "brand_aliases": result["brand_aliases"],
        "competitors": result["competitors"],
        "questions": result["core_queries"],
        "answers": result["raw_answers"],
        "failures": result["prospect_visibility"].get("failed_queries", {}),
        # The technical results that count towards the overall score
        "technical_audit": {
            "llms_txt": result["llms_txt"].get("exists", False),
            "llms_full_txt": result["llms_full_txt"].get("exists", False),
            "schema": result["schema"].get("exists", False),
            "robots_txt": result["robots_txt"].get("exists", False),
            "blocked_ai_crawlers": result["robots_txt"].get("blocked_ai_crawlers", []),
        },
    }
    audit["scores"] = score_audit(audit)
    return audit


def save_audit(audit: Dict[str, Any]) -> Path:
    OUTPUTS_DIR.mkdir(parents=True, exist_ok=True)
    safe_name = "".join(c if c.isalnum() else "_" for c in audit["business_name"]).strip("_")
    path = OUTPUTS_DIR / f"{safe_name}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    path.write_text(json.dumps(audit, indent=2, ensure_ascii=False), encoding="utf-8")
    return path


def print_scores(audit: Dict[str, Any], scores: Dict[str, Any]) -> None:
    def percent(value):
        return "not measured" if value is None else f"{value:.1f}%"

    overall = scores["overall_score"]
    print(f"{audit['business_name']} ({audit['url']}), audited {audit['date']}")
    print(f"Model: {audit['model']}, web search {'on' if audit['web_search'] else 'off'}")
    print(f"Questions answered: {len(audit['answers'])} of {len(audit['questions'])}")
    print(f"Overall score: {'not scored' if overall is None else f'{overall}/10'}")
    print(f"Visibility: {percent(scores['prospect_visibility'])}")
    for name, score in scores["competitor_visibility"].items():
        print(f"  {name}: {percent(score)}")


def print_review(review: Dict[str, Any]) -> None:
    if review["status"] != "reviewed":
        print(f"NOT REVIEWED: {review['error']}")
        return
    flagged = flagged_claims(review)
    print(f"Reviewer checked {len(review['claims'])} claims and flagged {len(flagged)}.")
    for claim in flagged:
        print(f"\n  {claim['verdict'].upper()}: \"{claim['quote']}\"")
        if not claim["quote_in_draft"]:
            print("  These exact words are not in the draft, so check this one yourself.")
        print(f"  {claim['evidence']}")


def run(url: str, questions: List[str]) -> int:
    result = local_app.invoke(initial_state(url, questions))

    if result["prospect_visibility"]:  # empty if research failed and no questions were asked
        audit = build_audit(result)
        print_scores(audit, audit["scores"])
        print(f"Audit saved to: {save_audit(audit)}")
    if result["review"]:
        print_review(result["review"])
    if result["pdf_path"]:
        print(f"PDF saved to: {result['pdf_path']}")
    for error in result["errors"]:
        print(f"Error: {error}", file=sys.stderr)
    return 0 if result["pdf_path"] else 1


def rescore(path) -> int:
    audit = json.loads(Path(path).read_text(encoding="utf-8"))
    scores = score_audit(audit)
    print_scores(audit, scores)
    if scores == audit["scores"]:
        print("Same as the saved scores.")
    else:
        print(f"Changed. Saved scores were: {json.dumps(audit['scores'], ensure_ascii=False)}")
    return 0


def _url(value: str) -> str:
    try:
        return str(TypeAdapter(HttpUrl).validate_python(value))
    except ValidationError:
        raise argparse.ArgumentTypeError(f"not a valid http(s) URL: {value}")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Run and re-score AI visibility audits.")
    commands = parser.add_subparsers(dest="command", required=True)
    run_parser = commands.add_parser("run", help="audit a URL (calls paid APIs)")
    run_parser.add_argument("url", type=_url)
    run_parser.add_argument("--questions", help="file with one question per line, used instead of generated questions")
    rescore_parser = commands.add_parser("rescore", help="re-score a saved audit without calling any API")
    rescore_parser.add_argument("file")
    args = parser.parse_args(argv)

    if args.command == "rescore":
        return rescore(args.file)
    return run(args.url, load_questions(args.questions) if args.questions else [])


if __name__ == "__main__":
    sys.exit(main())

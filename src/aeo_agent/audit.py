"""
Runs audits from the command line and saves each one, so audits can be compared,
re-scored and approved. A PDF is only created once a person approves the draft.
The API doesn't save anything.

    python src/aeo_agent/audit.py run URL [--questions FILE] [--competitors FILE] [--web-search [--country GB]]
    python src/aeo_agent/audit.py review outputs/FILE.json
    python src/aeo_agent/audit.py rescore outputs/FILE.json
"""
import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from pydantic import HttpUrl, TypeAdapter, ValidationError

from agents.render_pdf import render_pdf
from agents.report import SCORE_DECIMALS, ReportOutput, calculate_score
from agents.reviewer import REVIEW_MODEL, draft_fields, flagged_claims, format_draft, reviewer, unchecked_text
from agents.visibility_analysis import score_answers
from citations import domain, score_citations, score_found
from graph import local_app
from state import initial_state

OUTPUTS_DIR = Path(__file__).parent.parent.parent / "outputs"

# --------------------------------------------------
# Scoring and saving
# --------------------------------------------------

def load_lines(path, kind: str) -> List[str]:
    """Reads one question or competitor per line, skipping blank lines, # comments and repeats."""
    lines = [line.strip() for line in Path(path).read_text(encoding="utf-8").splitlines()]
    items = list(dict.fromkeys(line for line in lines if line and not line.startswith("#")))
    if not items:
        raise ValueError(f"{path} contains no {kind}")
    return items


def score_audit(audit: Dict[str, Any]) -> Dict[str, Any]:
    """
    Scores a saved audit from its raw answers, with the same code as a live run
    and no API calls. The scores are None if every question failed. Citations are
    and search results are only added if web search was on.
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
            # Audits saved before this was recorded have whole-number scores, and their drafts quote them
            decimals=audit.get("score_decimals", 0),
        )
    mentioned = visibility["prospect_visibility"]["query_breakdown"]
    scores = {
        "overall_score": overall_score,
        "prospect_visibility": prospect_score,
        "competitor_visibility": visibility["competitor_visibility"],
        "mentioned": mentioned,
    }
    if audit["web_search"]:
        scores["citations"] = score_citations(audit["url"], mentioned, audit["web_searches"])
        scores["found_in_search"] = score_found(audit["url"], scores["citations"]["cited"], audit["web_searches"])
    return scores


def saved_scores(audit: Dict[str, Any]) -> Dict[str, Any]:
    """The scores saved with an audit, plus any measurement that was added to the code since."""
    return {**score_audit(audit), **audit["scores"]}


def scores_changed(audit: Dict[str, Any]) -> bool:
    """
    True if the current code gives any saved score a different value. A measurement
    that didn't exist when the audit was saved isn't a change: the draft can't be about it.
    """
    return saved_scores(audit) != score_audit(audit)


def build_audit(result: Dict[str, Any]) -> Dict[str, Any]:
    """
    Picks out what is saved from the pipeline's final state: enough to re-score the
    audit, review it again and create its PDF later without repeating the audit.
    """
    audit = {
        "status": "pending" if result["draft"] else "no draft",
        "url": result["input_url"],
        "date": result["audit_date"],
        "model": result["visibility_model"],
        "web_search": result["web_search"],
        "country": result["country"],
        "business_name": result["business_name"],
        "brand_aliases": result["brand_aliases"],
        "description": result["description"],
        "competitors": result["competitors"],
        "questions": result["core_queries"],
        "answers": result["raw_answers"],
        "web_searches": result["web_searches"],
        "failures": result["prospect_visibility"].get("failed_queries", {}),
        "technical_audit": {
            "llms_txt": result["llms_txt"].get("exists", False),
            "llms_full_txt": result["llms_full_txt"].get("exists", False),
            "schema": result["schema"].get("exists", False),
            "robots_txt": result["robots_txt"].get("exists", False),
            "blocked_ai_crawlers": result["robots_txt"].get("blocked_ai_crawlers", []),
            # Not used in the score, but the reviewer checks claims against them
            "allowed_ai_crawlers": result["robots_txt"].get("allowed_ai_crawlers", []),
            "unmentioned_ai_crawlers": result["robots_txt"].get("unmentioned_ai_crawlers", []),
            "schema_types": result["schema"].get("schema_type", []),
        },
        "errors": result["errors"],
        "original_draft": result["draft"],  # what the model wrote; never changed
        "draft": result["draft"],  # the current text, including any edits
        "review": result["review"],
        "decision": None,
        "score_decimals": SCORE_DECIMALS,
    }
    audit["scores"] = score_audit(audit)
    return audit


def state_from_audit(audit: Dict[str, Any]) -> Dict[str, Any]:
    """The reverse of build_audit, so the reviewer and render_pdf work the same on a saved audit as on a live one."""
    technical = audit["technical_audit"]
    scores = saved_scores(audit)
    return {
        "input_url": audit["url"],
        "audit_date": audit["date"],
        "business_name": audit["business_name"],
        "brand_aliases": audit["brand_aliases"],
        "description": audit["description"],
        "competitors": audit["competitors"],
        "core_queries": audit["questions"],
        "llms_txt": {"exists": technical["llms_txt"]},
        "llms_full_txt": {"exists": technical["llms_full_txt"]},
        "robots_txt": {
            "exists": technical["robots_txt"],
            "blocked_ai_crawlers": technical["blocked_ai_crawlers"],
            "allowed_ai_crawlers": technical["allowed_ai_crawlers"],
            "unmentioned_ai_crawlers": technical["unmentioned_ai_crawlers"],
        },
        "schema": {"exists": technical["schema"], "schema_type": technical["schema_types"]},
        "prospect_visibility": {
            "total_prospect_score": scores["prospect_visibility"],
            "query_breakdown": scores["mentioned"],
            "failed_queries": audit["failures"],
        },
        "competitor_visibility": scores["competitor_visibility"],
        "raw_answers": audit["answers"],
        "web_searches": audit.get("web_searches", {}),  # not in audits saved before web search was added
        "citations": scores.get("citations"),
        "found_in_search": scores.get("found_in_search"),
        "visibility_model": audit["model"],
        "web_search": audit["web_search"],
        "country": audit.get("country"),
        "overall_score": scores["overall_score"],
        "draft": audit["draft"],
    }


def read_audit(path) -> Dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_audit(path, audit: Dict[str, Any]) -> None:
    """Writes a new file and swaps it in, so an interrupted save can't damage a saved audit."""
    temporary = Path(path).with_suffix(".tmp")
    temporary.write_text(json.dumps(audit, indent=2, ensure_ascii=False), encoding="utf-8")
    temporary.replace(path)


def save_audit(audit: Dict[str, Any]) -> Path:
    OUTPUTS_DIR.mkdir(parents=True, exist_ok=True)
    safe_name = "".join(c if c.isalnum() else "_" for c in audit["business_name"]).strip("_")
    path = OUTPUTS_DIR / f"{safe_name}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    write_audit(path, audit)
    return path

# --------------------------------------------------
# What is shown
# --------------------------------------------------

def web_search_status(audit: Dict[str, Any]) -> str:
    if not audit["web_search"]:
        return "web search off"
    return f"web search on ({audit['country'] or 'no country set'})"


def percent(value: Optional[float]) -> str:
    return "not measured" if value is None else f"{value:.1f}%"


def print_citations(audit: Dict[str, Any], citations: Dict[str, Any], found: Dict[str, Any]) -> None:
    """
    Shows whether searches found the prospect's site and which websites the answers
    cite. A mention is the brand's name in an answer; a citation is a link.
    """
    def questions(title, items):
        print(f"{title}: {len(items) or 'none'}")
        for question in items:
            print(f"  {question}")

    print(f"\nThe site is {domain(audit['url'])} and its subdomains.")
    print(f"Answers whose searches found it: {percent(found['prospect_found_rate'])}")
    print(f"Answers that cite it: {percent(citations['prospect_citation_rate'])}")
    questions("Answered without searching the web", citations["answered_without_searching"])
    questions("Searched, but the site wasn't found", found["searched_not_found"])
    questions("Found but not cited", found["found_not_cited"])
    questions("Mentioned but not cited", citations["mentioned_not_cited"])
    questions("Cited but not mentioned", citations["cited_not_mentioned"])
    print(f"Pages it was cited for: {len(citations['prospect_pages']) or 'none'}")
    for page in citations["prospect_pages"]:
        place = "under" if page["under_audited_path"] else "outside"
        print(f"  {page['url']} ({place} the audited path, answers: {page['questions']})")
    print("Domains cited, by number of answers:")
    for item in citations["cited_domains"]:
        print(f"  {item['questions']}  {item['domain']}")


def print_scores(audit: Dict[str, Any], scores: Dict[str, Any]) -> None:
    overall = scores["overall_score"]
    print(f"{audit['business_name']} ({audit['url']}), audited {audit['date']}")
    print(f"Model: {audit['model']}, {web_search_status(audit)}")
    print(f"Questions answered: {len(audit['answers'])} of {len(audit['questions'])}")
    print(f"Overall score: {'not scored' if overall is None else f'{overall}/10'}")
    print(f"Visibility: {percent(scores['prospect_visibility'])}")
    for name, score in scores["competitor_visibility"].items():
        print(f"  {name}: {percent(score)}")
    if "citations" in scores:
        print_citations(audit, scores["citations"], scores["found_in_search"])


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


def print_unchecked(audit: Dict[str, Any]) -> None:
    """For information only: it includes titles and suggested tests, which the reviewer isn't asked to quote."""
    unchecked = unchecked_text(audit["draft"], audit["review"]["claims"])
    if not unchecked:
        print("Nothing: the reviewer's quotes cover the whole draft.")
    for label, text in unchecked:
        print(f'  {label}: "{text}"')


def print_for_decision(audit: Dict[str, Any]) -> None:
    """Shows everything a person needs to decide, including what the reviewer has no way to check."""
    def heading(text):
        print(f"\n--- {text} ---\n")

    heading("AUDIT")
    print_scores(audit, saved_scores(audit))
    if scores_changed(audit):
        print(SCORES_CHANGED)
    heading("DRAFT" if audit["draft"] == audit["original_draft"] else "DRAFT (EDITED)")
    print(format_draft(audit["draft"]))
    heading("REVIEW")
    print_review(audit["review"])
    if audit["review"]["status"] == "reviewed":  # otherwise none of the draft was checked
        heading("NOT CHECKED BY THE REVIEWER")
        print_unchecked(audit)
    heading("CHECK THESE YOURSELF: the reviewer assumes they are right")
    print(f"Brand name: {audit['business_name']}")
    print(f"Also counted as the brand: {', '.join(audit['brand_aliases']) or 'nothing else'}")
    print(f"Competitors: {', '.join(audit['competitors'])}")
    print(f"Model: {audit['model']}, asked directly with {web_search_status(audit)}")
    print(f"Failed questions: {len(audit['failures']) or 'none'}")
    for question, error in audit["failures"].items():
        print(f"  {question} ({error})")

# --------------------------------------------------
# Approval
# --------------------------------------------------

SCORES_CHANGED = (
    "The current code gives this audit different scores, so the text is out of date. "
    "It can't be approved or edited: reject it and run a new audit."
)


class EditedDraft(ReportOutput, extra="forbid"):
    """The same fields as the model's draft. There is no score field, and adding one is an error."""


def discard_old_review(audit: Dict[str, Any]) -> None:
    """A review only counts for the exact text it checked, however that text was changed."""
    if audit["review"]["reviewed_draft"] != audit["draft"]:
        audit["review"] = {
            "status": "not reviewed", "model": None, "claims": [],
            "error": "the draft has changed since it was reviewed", "reviewed_draft": None,
        }


def save_changes(path, audit: Dict[str, Any]) -> None:
    """Saves an edit or decision, unless the audit was decided in another window in the meantime."""
    if read_audit(path)["status"] != "pending":
        raise SystemExit("This audit was decided somewhere else while it was open here. Nothing was changed.")
    write_audit(path, audit)


def record_decision(path, audit: Dict[str, Any], outcome: str, reason: Optional[str]) -> None:
    audit["status"] = outcome
    audit["decision"] = {
        "outcome": outcome,
        "time": datetime.now().astimezone().isoformat(timespec="seconds"),
        "reason": reason,
        "pdf_path": None,
    }
    save_changes(path, audit)


def ask_reason(question: str) -> str:
    while True:
        reason = input(f"{question} ").strip()
        if reason:
            return reason
        print("A reason is required.")


def approve(path, audit: Dict[str, Any]) -> Optional[int]:
    """Records the approval, then creates the PDF. Returns None if the draft can't be approved as it is."""
    reviewed = audit["review"]["status"] == "reviewed"
    if scores_changed(audit):
        print(SCORES_CHANGED)
        return None
    if not reviewed and audit["draft"] != audit["original_draft"]:
        print("An edited draft must be reviewed before it can be approved. Type edit to review it again.")
        return None

    reason = None
    if not reviewed:
        reason = ask_reason("This draft was not reviewed. Why are you approving it?")
    elif flagged_claims(audit["review"]):
        reason = ask_reason("Some claims are flagged. Why are you approving it?")

    # The approval is saved first, so a PDF never exists without one. If the PDF
    # fails or is interrupted, the audit goes back to pending.
    record_decision(path, audit, "approved", reason)
    result = {}
    try:
        result = render_pdf(state_from_audit(audit))
    finally:
        if "pdf_path" in result:
            audit["decision"]["pdf_path"] = result["pdf_path"]
        else:
            audit["status"], audit["decision"] = "pending", None
        write_audit(path, audit)
    if "pdf_path" not in result:
        print(f"{'; '.join(result['errors'])}. The audit is still pending.", file=sys.stderr)
        return 1
    print(f"Approved. PDF saved to: {result['pdf_path']}")
    return 0


def reject(path, audit: Dict[str, Any]) -> int:
    record_decision(path, audit, "rejected", ask_reason("Why are you rejecting it?"))
    print("Rejected. No PDF was created.")
    return 0


def parse_edit(text: str, draft: Dict[str, Any]) -> Dict[str, Any]:
    """Checks an edited draft. Raises ValueError if it can't be used."""
    edited = EditedDraft.model_validate_json(text).model_dump()
    if len(edited["key_improvements"]) != len(draft["key_improvements"]):
        raise ValueError(f"Keep all {len(draft['key_improvements'])} changes to test: they can be reworded or reordered.")
    if not all(text.strip() for _, text in draft_fields(edited)):
        raise ValueError("No text can be left empty.")
    return {field: edited[field] for field in draft}


def open_editor(draft: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Opens the draft in the person's text editor. Returns None if they cancel."""
    editor = shlex.split(os.environ.get("VISUAL") or os.environ.get("EDITOR") or "nano")
    with tempfile.TemporaryDirectory() as folder:
        file = Path(folder) / "draft.json"
        file.write_text(json.dumps(draft, indent=2, ensure_ascii=False), encoding="utf-8")
        while True:
            try:
                subprocess.run([*editor, str(file)], check=True)
            except (OSError, subprocess.CalledProcessError) as e:
                print(f"The editor didn't work ({e}). Set EDITOR to one that does, e.g. EDITOR='code --wait'.")
                return None
            try:
                return parse_edit(file.read_text(encoding="utf-8"), draft)
            except ValueError as e:
                print(f"This edit can't be used: {e}")
                if input("Press Enter to fix it, or type cancel to drop it: ").strip().lower() == "cancel":
                    return None


def edit(path, audit: Dict[str, Any]) -> bool:
    """Edits the draft and has it reviewed again. Returns False if nothing changed."""
    if scores_changed(audit):
        print(SCORES_CHANGED)
        return False
    print(f"An edited draft must be reviewed again before you can approve it. That makes a paid API call to {REVIEW_MODEL}.")
    if input("Type yes to continue: ").strip().lower() != "yes":
        print("Nothing was changed.")
        return False
    draft = open_editor(audit["draft"])
    # A draft that hasn't been reviewed can be saved unchanged, to try the review again
    if draft is None or (draft == audit["draft"] and audit["review"]["status"] == "reviewed"):
        print("Nothing was changed, so there was no API call.")
        return False

    audit["draft"] = draft
    discard_old_review(audit)
    save_changes(path, audit)  # before the call, so the edit isn't lost if it fails
    print("Reviewing the draft...")
    audit.update(reviewer(state_from_audit(audit)))
    save_changes(path, audit)
    return True


def review(path) -> int:
    """Shows a pending audit to a person, who must type a decision."""
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print("review needs a person at an interactive terminal.", file=sys.stderr)
        return 1

    audit = read_audit(path)
    status = audit.get("status")
    if status != "pending":
        print({
            None: "This audit was saved before drafts were kept, so there is nothing to approve.",
            "no draft": f"No draft was written, so there is nothing to approve: {'; '.join(audit.get('errors', []))}",
        }.get(status) or f"This audit was already {status} on {audit['decision']['time']}.", file=sys.stderr)
        return 1

    discard_old_review(audit)
    print_for_decision(audit)
    try:
        while True:
            choice = input("\nType approve, edit or reject (Ctrl+C to decide later): ").strip().lower()
            if choice == "approve":
                exit_code = approve(path, audit)
                if exit_code is not None:
                    return exit_code
            elif choice == "reject":
                return reject(path, audit)
            elif choice == "edit" and edit(path, audit):
                print_for_decision(audit)
    except (KeyboardInterrupt, EOFError):
        print("\nNo decision was made. The audit is still pending.")
        return 1

# --------------------------------------------------
# Commands
# --------------------------------------------------

def run(
    url: str,
    questions: List[str],
    web_search: bool = False,
    country: Optional[str] = None,
    competitors: Optional[List[str]] = None,
) -> int:
    result = local_app.invoke(initial_state(url, questions, web_search, country, competitors))

    if result["prospect_visibility"]:  # empty if research failed and no questions were asked
        audit = build_audit(result)
        print_scores(audit, audit["scores"])
        if audit["review"]:
            print_review(audit["review"])
            if audit["review"]["status"] == "reviewed":
                count = len(unchecked_text(audit["draft"], audit["review"]["claims"]))
                print(f"\nParts of the draft the reviewer didn't check: {count}. The review command shows them.")
        path = save_audit(audit)
        print(f"\nAudit saved to: {path}")
        if audit["status"] == "pending":
            print(f"No PDF has been created. To decide: python src/aeo_agent/audit.py review {shlex.quote(str(path))}")
    for error in result["errors"]:
        print(f"Error: {error}", file=sys.stderr)
    return 0 if result["draft"] else 1


def rescore(path) -> int:
    audit = read_audit(path)
    scores = score_audit(audit)
    print_scores(audit, scores)
    if not scores_changed(audit):
        print("Same as the saved scores.")
    else:
        print(f"Changed. Saved scores were: {json.dumps(audit['scores'], ensure_ascii=False)}")
    return 0


def _url(value: str) -> str:
    try:
        return str(TypeAdapter(HttpUrl).validate_python(value))
    except ValidationError:
        raise argparse.ArgumentTypeError(f"not a valid http(s) URL: {value}")


def _country(value: str) -> str:
    code = value.upper()
    if not re.fullmatch("[A-Z]{2}", code) or code == "UK":
        raise argparse.ArgumentTypeError(f"not a two-letter ISO country code: {value} (the United Kingdom is GB)")
    return code


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Run, approve and re-score AI visibility audits.")
    commands = parser.add_subparsers(dest="command", required=True)
    run_parser = commands.add_parser("run", help="audit a URL (calls paid APIs)")
    run_parser.add_argument("url", type=_url)
    run_parser.add_argument("--questions", help="file with one question per line, used instead of generated questions")
    run_parser.add_argument("--competitors", help="file with one brand name per line, used instead of generated competitors")
    run_parser.add_argument(
        "--web-search", action="store_true", help="let the model search the web before it answers (costs more)",
    )
    run_parser.add_argument("--country", type=_country, help="localise search results, e.g. GB (needs --web-search)")
    review_parser = commands.add_parser("review", help="approve, edit or reject a saved audit's draft")
    review_parser.add_argument("file")
    rescore_parser = commands.add_parser("rescore", help="re-score a saved audit without calling any API")
    rescore_parser.add_argument("file")
    args = parser.parse_args(argv)

    if args.command == "rescore":
        return rescore(args.file)
    if args.command == "review":
        return review(args.file)
    if args.country and not args.web_search:
        parser.error("--country needs --web-search")
    questions = load_lines(args.questions, "questions") if args.questions else []
    competitors = load_lines(args.competitors, "competitors") if args.competitors else []
    return run(args.url, questions, args.web_search, args.country, competitors)


if __name__ == "__main__":
    sys.exit(main())
